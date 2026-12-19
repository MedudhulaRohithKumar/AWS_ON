"""
Xenon Portal Mail Configuration & Notification Dispatch Service
=============================================================
Strictly configurable ONLY by Super Admin (`role == "owner"`) via `/api/owner/mail-config`.
Persists configuration in DynamoDB (`PK="MAIL_CONFIG", SK="GLOBAL"`) and dispatch logs in
(`PK="MAIL_LOG", SK="TS#<ts>#<id>"`) with 7-day automatic TTL expiration.

Supports:
  - `ses`      : AWS SES (`ses:SendEmail`) when running with live IAM credentials
  - `smtp`     : Direct SMTP/TLS relay configured by Super Admin
  - `log_only` : Local/sandbox mode — records every dispatched email in DynamoDB mail log
"""

from __future__ import annotations

from datetime import datetime, timezone
from email.mime.text import MIMEText
import logging
import smtplib
import ssl
import time
from typing import Any, Dict, List, Optional
import uuid

try:
    import boto3  # type: ignore
    from botocore.config import Config  # type: ignore
except ImportError:
    boto3 = None
    Config = None

from services.aws_service import is_aws_live
from services.dynamo_service import get_item, put_item, query_pk

logger = logging.getLogger(__name__)

_BOTO_CFG = (
    Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"})
    if Config is not None
    else None
)

MAIL_TTL_7D = 7 * 86400

TEAMS = ["dev", "qa", "db", "devops", "ai", "cybersec"]

DEFAULT_MAIL_CONFIG: Dict[str, Any] = {
    "enabled": True,
    "provider": "ses",  # ses | smtp | log_only
    "sender_email": "noreply@xenon.io",
    "reply_to": "devops@xenon.io",
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_use_tls": True,
    "smtp_user": "",
    "smtp_password": "",
    "recipients": [
        "releases@xenon.io",
        "devops-alerts@xenon.io",
    ],
    "team_emails": {
        "dev": ["dev-team@xenon.io"],
        "qa": ["qa-team@xenon.io"],
        "db": ["dba-team@xenon.io"],
        "devops": ["devops-team@xenon.io"],
        "ai": ["ai-team@xenon.io"],
        "cybersec": ["cybersec@xenon.io"],
    },
    "events": {
        "mr_created": True,
        "mr_approved": True,
        "mr_rejected": True,
        "pipeline_started": True,
        "build_completed": True,
        "ticket_created": True,
        "db_change_requested": True,
        "db_change_completed": True,
    },
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean_email_list(raw: Any) -> List[str]:
    if not raw:
        return []
    if isinstance(raw, str):
        items = [x.strip() for x in raw.replace(";", ",").split(",")]
    elif isinstance(raw, list):
        items = [str(x).strip() for x in raw]
    else:
        return []
    seen = set()
    out: List[str] = []
    for em in items:
        low = em.lower()
        if em and "@" in em and low not in seen:
            seen.add(low)
            out.append(em)
    return out


def get_mail_config(mask_secrets: bool = False) -> Dict[str, Any]:
    stored = get_item("MAIL_CONFIG", "GLOBAL")
    cfg = {
        **DEFAULT_MAIL_CONFIG,
        "team_emails": {k: list(v) for k, v in DEFAULT_MAIL_CONFIG["team_emails"].items()},
        "events": dict(DEFAULT_MAIL_CONFIG["events"]),
    }
    if stored and isinstance(stored.get("config"), dict):
        s = stored["config"]
        for k in ("enabled", "provider", "sender_email", "reply_to", "smtp_host", "smtp_port", "smtp_use_tls", "smtp_user", "smtp_password"):
            if k in s:
                cfg[k] = s[k]
        if "recipients" in s:
            cfg["recipients"] = _clean_email_list(s["recipients"])
        if isinstance(s.get("team_emails"), dict):
            for t in TEAMS:
                if t in s["team_emails"]:
                    cfg["team_emails"][t] = _clean_email_list(s["team_emails"][t])
        if isinstance(s.get("events"), dict):
            for ek in DEFAULT_MAIL_CONFIG["events"]:
                if ek in s["events"]:
                    cfg["events"][ek] = bool(s["events"][ek])
        cfg["updated_at"] = s.get("updated_at")
        cfg["updated_by"] = s.get("updated_by")

    if mask_secrets:
        pw = cfg.get("smtp_password") or ""
        cfg["smtp_password_set"] = bool(pw)
        cfg["smtp_password"] = "••••••••" if pw else ""
    return cfg


def save_mail_config(updates: Dict[str, Any], updated_by: str) -> Dict[str, Any]:
    current = get_mail_config(mask_secrets=False)
    for k in ("enabled", "provider", "sender_email", "reply_to", "smtp_host", "smtp_port", "smtp_use_tls", "smtp_user"):
        if k in updates and updates[k] is not None:
            current[k] = updates[k]
    if updates.get("provider") and updates["provider"] not in ("ses", "smtp", "log_only"):
        current["provider"] = "ses"
    if "smtp_password" in updates and updates["smtp_password"] not in (None, "", "••••••••"):
        current["smtp_password"] = str(updates["smtp_password"])
    if "recipients" in updates and updates["recipients"] is not None:
        current["recipients"] = _clean_email_list(updates["recipients"])
    if isinstance(updates.get("team_emails"), dict):
        for t in TEAMS:
            if t in updates["team_emails"]:
                current["team_emails"][t] = _clean_email_list(updates["team_emails"][t])
    if isinstance(updates.get("events"), dict):
        for ek in DEFAULT_MAIL_CONFIG["events"]:
            if ek in updates["events"]:
                current["events"][ek] = bool(updates["events"][ek])

    current["updated_at"] = _now_iso()
    current["updated_by"] = updated_by
    put_item("MAIL_CONFIG", "GLOBAL", {"config": current})
    return get_mail_config(mask_secrets=True)


def list_mail_logs(limit: int = 50) -> List[Dict[str, Any]]:
    rows = query_pk("MAIL_LOG", sk_prefix="TS#") or []
    cleaned = [
        {k: v for k, v in r.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK", "ttl")}
        for r in rows
    ]
    cleaned.sort(key=lambda x: x.get("sent_at", ""), reverse=True)
    return cleaned[:limit]


def send_notification_email(
    event_type: str,
    subject: str,
    body_text: str,
    *,
    extra_recipients: Optional[List[str]] = None,
    teams: Optional[List[str]] = None,
    force: bool = False,
) -> Dict[str, Any]:
    cfg = get_mail_config(mask_secrets=False)
    now_iso = _now_iso()
    log_id = uuid.uuid4().hex[:10]

    if not force and not cfg.get("enabled", True):
        return {"sent": False, "status": "disabled", "recipients": [], "id": log_id}

    if not force and not cfg.get("events", {}).get(event_type, True):
        return {"sent": False, "status": "event_muted", "recipients": [], "id": log_id}

    raw_recipients: List[str] = list(cfg.get("recipients") or [])
    if teams:
        for t in teams:
            key = t.strip().lower().replace("cyber_security", "cybersec").replace("cyber security", "cybersec")
            raw_recipients.extend(cfg.get("team_emails", {}).get(key, []))
    if extra_recipients:
        raw_recipients.extend(extra_recipients)
    recipients = _clean_email_list(raw_recipients)

    if not recipients:
        return {"sent": False, "status": "no_recipients", "recipients": [], "id": log_id}

    provider = cfg.get("provider", "ses")
    sender = cfg.get("sender_email") or "noreply@xenon.io"
    delivery_status = "queued_local"
    delivery_detail = "Recorded in Xenon mail dispatch log (sandbox/local mode)"

    if provider == "ses" and is_aws_live() and boto3 is not None:
        try:
            ses = boto3.client("ses", config=_BOTO_CFG)
            ses.send_email(
                Source=sender,
                Destination={"ToAddresses": recipients},
                ReplyToAddresses=[cfg["reply_to"]] if cfg.get("reply_to") else [],
                Message={
                    "Subject": {"Data": subject, "Charset": "UTF-8"},
                    "Body": {"Text": {"Data": body_text, "Charset": "UTF-8"}},
                },
            )
            delivery_status = "sent_ses"
            delivery_detail = f"Delivered via AWS SES to {len(recipients)} recipient(s)"
        except Exception as exc:
            logger.warning("SES send_email failed: %s", exc)
            delivery_status = "ses_fallback_logged"
            delivery_detail = f"SES error ({exc}); logged in DynamoDB"
    elif provider == "smtp" and cfg.get("smtp_host"):
        try:
            msg = MIMEText(body_text, "plain", "utf-8")
            msg["Subject"] = subject
            msg["From"] = sender
            msg["To"] = ", ".join(recipients)
            if cfg.get("reply_to"):
                msg["Reply-To"] = cfg["reply_to"]
            port = int(cfg.get("smtp_port") or 587)
            with smtplib.SMTP(cfg["smtp_host"], port, timeout=8) as server:
                if cfg.get("smtp_use_tls", True):
                    server.starttls(context=ssl.create_default_context())
                if cfg.get("smtp_user"):
                    server.login(cfg["smtp_user"], cfg.get("smtp_password") or "")
                server.sendmail(sender, recipients, msg.as_string())
            delivery_status = "sent_smtp"
            delivery_detail = f"Delivered via SMTP ({cfg['smtp_host']}) to {len(recipients)} recipient(s)"
        except Exception as exc:
            logger.warning("SMTP send failed: %s", exc)
            delivery_status = "smtp_error"
            delivery_detail = f"SMTP error: {exc}"

    record = {
        "id": log_id,
        "event_type": event_type,
        "subject": subject,
        "body_preview": body_text[:280],
        "sender": sender,
        "recipients": recipients,
        "provider": provider,
        "status": delivery_status,
        "detail": delivery_detail,
        "sent_at": now_iso,
    }
    put_item(
        "MAIL_LOG",
        f"TS#{now_iso}#{log_id}",
        record,
        ttl_epoch=int(time.time()) + MAIL_TTL_7D,
    )
    return {"sent": delivery_status in ("sent_ses", "sent_smtp", "queued_local"), **record}
