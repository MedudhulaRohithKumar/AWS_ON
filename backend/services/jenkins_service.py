"""
Xenon Jenkins Orchestration & Infra Registry Engine
===================================================
Implements every feature of the production AWS Lambda Jenkins deployer:
  - Infra Registry ("Infra Adding"): built-ins `jenkins`/`uat`/`db` (editable,
    never deletable) + custom EC2/RDS entries + Lambda env var sync + batched EC2/RDS
    checks + friendly 409 on IncorrectInstanceState / InvalidDBInstanceState
  - Pipeline catalog (`pipeline_key`, `jenkins_job`, `label`, `technology`,
    `application`, `required_infra`) filtered per user `allowed_jobs` & technology
  - Strict SVN path validation (`^[A-Za-z0-9_\\-./:@ ]{1,500}$`) auditing `DEPLOY_BLOCKED`
  - Atomic deployment lock (conditional DynamoDB item, 30m TTL, 35m stale takeover)
  - Jenkins global busy check (`/computer/api/json`, blocks external builds with 409)
  - Non-redirecting `POST /job/{jenkins_job}/buildWithParameters` trigger with
    `BUILD_USER="{user} (via Xenon Console)"` + async `_resolve_queue`
  - 3-strategy terminal-stage log fetcher with 15s deadline & unchanged-stage cache
  - Role-based `filter_stages` (owner/admin all logs; normal user first-failed-stage
    log on own build, per-user idle last build, masked other-user active build)
  - Mid-deploy Jenkins infra crash / 3-minute unreachable synthetic failure abort
  - HMAC-verified `pipeline_checkin` & `pipeline_checkin_release` webhooks
  - Bounded `KEEP_BUILD_LOGS_PER_PIPELINE = 5` pruning + 7d IST retention
  - Race-proof SES HTML/plain-text stage notification sent ONLY to triggering user's `emails`
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hmac
import html
import json
import logging
import os
import re
import ssl
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request
import uuid

from fastapi import HTTPException

try:
    import boto3  # type: ignore
    from botocore.config import Config  # type: ignore
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError  # type: ignore
except ImportError:
    boto3 = None
    Config = None

    class ClientError(Exception):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.response = {"Error": {"Code": "NoBoto3"}}

    class BotoCoreError(Exception):
        pass

    class NoCredentialsError(Exception):
        pass

from services.auth_service import has_permission
from services.dynamo_service import (
    Attr,
    IST_OFFSET,
    KEEP_BUILD_LOGS_PER_PIPELINE,
    LOG_RETENTION_DAYS,
    TTL_7D_SECONDS,
    delete_item,
    get_item,
    put_item,
    query_pk,
)
from services.s3_service import (
    get_all_servers,
    get_build_history_records,
    get_build_log_entry,
    get_user_by_username,
    is_s3_backend,
    load_infra_overrides,
    load_jenkins_jobs,
    log_activity,
    save_infra_overrides,
    save_jenkins_jobs,
    update_server,
)

logger = logging.getLogger(__name__)

TARGET_REGION = os.environ.get("AWS_REGION", "ap-south-1")
_BOTO_CFG = (
    Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"})
    if Config is not None
    else None
)

LOCK_TTL_MINUTES = 30
LOCK_STALE_MINUTES = 35
LOG_FETCH_BUDGET_SECONDS = 15.0
JENKINS_UNREACHABLE_ABORT_SECONDS = 180
MAX_STAGE_LOG_CHARS = 10_000
TERMINAL_STAGE_STATUSES = {"SUCCESS", "FAILED", "ABORTED", "UNSTABLE"}

SVN_URL_RE = re.compile(r"^[A-Za-z0-9_\-./:@ ]{1,500}$")
SENSITIVE_LOG_PREFIX = "[REDACTED] "

BUILTIN_INFRA_ENV = {
    "jenkins": "JENKINS_INSTANCE",
    "uat": "UAT_INSTANCE",
    "db": "DB_IDENTIFIER",
}
BUILTIN_INFRA_DEFAULTS = {
    "jenkins": {"display_name": "Jenkins CI Runner", "type": "instance", "fallback_id": "i-0a91e56b4d32091fa"},
    "uat": {"display_name": "UAT Java App Server", "type": "instance", "fallback_id": "i-0d54a88b2e77319fa"},
    "db": {"display_name": "UAT Primary RDS", "type": "db", "fallback_id": "uat-db"},
}


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_utc().isoformat().replace("+00:00", "Z")


def _fmt_ist_12h(dt: Optional[datetime] = None) -> str:
    ist_dt = (dt or _now_utc()) + IST_OFFSET
    return ist_dt.strftime("%d %b %Y, %I:%M:%S %p IST")


def _fmt_ms(ms: Any) -> str:
    if not ms:
        return ""
    s = int(ms) // 1000
    return f"{s // 60}m {s % 60}s" if s >= 60 else f"{s}s"


def _map_result(result: Optional[str], building: bool) -> str:
    if building or result is None:
        return "IN_PROGRESS"
    r = (result or "").upper()
    if r == "SUCCESS":
        return "SUCCESS"
    if r in ("FAILURE", "FAILED"):
        return "FAILED"
    if r == "ABORTED":
        return "ABORTED"
    if r == "UNSTABLE":
        return "UNSTABLE"
    return r


def _ec2_client():
    if boto3 is None:
        return None
    return boto3.client("ec2", region_name=TARGET_REGION, config=_BOTO_CFG)


def _rds_client():
    if boto3 is None:
        return None
    return boto3.client("rds", region_name=TARGET_REGION, config=_BOTO_CFG)


def _ses_client():
    if boto3 is None:
        return None
    return boto3.client("ses", region_name=TARGET_REGION, config=_BOTO_CFG)


def _lambda_client():
    if boto3 is None:
        return None
    return boto3.client("lambda", region_name=TARGET_REGION, config=_BOTO_CFG)


def _is_aws_infra_live() -> bool:
    if boto3 is None:
        return False
    flag = os.environ.get("AWS_LIVE_MODE", "").strip().lower()
    if flag in ("true", "1", "yes"):
        return True
    if flag in ("false", "0", "no"):
        return False
    return is_s3_backend()


# ═════════════════════════════════════════════════════════════════════════════
# INFRA REGISTRY — "Infra Adding"
# ═════════════════════════════════════════════════════════════════════════════

def get_infra_registry() -> Dict[str, Dict[str, Any]]:
    """
    Combine built-in `jenkins`, `uat`, `db` entries (env-var backed on Lambda,
    seed-backed locally) with Admin/Owner-registered custom EC2/RDS targets.
    """
    overrides = load_infra_overrides()
    reg: Dict[str, Dict[str, Any]] = {}

    for key, env_key in BUILTIN_INFRA_ENV.items():
        meta = overrides.get(key, {})
        defaults = BUILTIN_INFRA_DEFAULTS[key]
        val = os.environ.get(env_key, "").strip() or meta.get("value") or defaults["fallback_id"]
        reg[key] = {
            "key": key,
            "display_name": meta.get("display_name") or defaults["display_name"],
            "type": defaults["type"],  # Built-in type never mutates
            "technology": (meta.get("technology") or ("java" if key == "uat" else "both")).lower(),
            "value": val,
            "env_key": env_key,
            "region": meta.get("region") or TARGET_REGION,
            "builtin": True,
            "custom": False,
        }

    for key, meta in overrides.items():
        if key in BUILTIN_INFRA_ENV:
            continue
        env_key = meta.get("env_key") or key.upper().replace("-", "_")
        val = os.environ.get(env_key, "").strip() or meta.get("value", "")
        reg[key] = {
            "key": key,
            "display_name": meta.get("display_name") or key,
            "type": meta.get("type", "instance"),
            "technology": (meta.get("technology") or "both").lower(),
            "value": val,
            "env_key": env_key,
            "region": meta.get("region") or TARGET_REGION,
            "builtin": False,
            "custom": True,
        }
    return reg


def user_can_see_infra(user_tech: str, infra_tech: str) -> bool:
    utech = (user_tech or "").strip().lower()
    itech = (infra_tech or "both").strip().lower()
    if not utech or itech == "both":
        return True
    return itech == utech


def _batch_instance_states(instance_ids: List[str]) -> Dict[str, str]:
    ids = list({i for i in instance_ids if i})
    if not ids:
        return {}
    if _is_aws_infra_live():
        client = _ec2_client()
        if client is not None:
            try:
                out: Dict[str, str] = {}
                r = client.describe_instances(InstanceIds=ids)
                for res in r.get("Reservations", []):
                    for inst in res.get("Instances", []):
                        out[inst["InstanceId"]] = inst["State"]["Name"]
                if out:
                    return out
            except Exception as exc:
                logger.warning("Batched describe_instances failed: %s", exc)
    # Local fallback synced with Fleet Servers state
    servers_by_iid = {s["instance_id"]: s for s in get_all_servers()}
    overrides = load_infra_overrides()
    out = {}
    for iid in ids:
        srv = servers_by_iid.get(iid)
        if srv:
            out[iid] = srv.get("status_override") or "running"
        else:
            meta_state = next(
                (m.get("local_state") for m in overrides.values() if m.get("value") == iid and m.get("local_state")),
                "running",
            )
            out[iid] = meta_state
    return out


def _batch_db_states(db_ids: List[str]) -> Dict[str, str]:
    ids = {i for i in db_ids if i}
    if not ids:
        return {}
    if _is_aws_infra_live():
        client = _rds_client()
        if client is not None:
            try:
                out: Dict[str, str] = {}
                r = client.describe_db_instances()
                for db in r.get("DBInstances", []):
                    if db["DBInstanceIdentifier"] in ids:
                        out[db["DBInstanceIdentifier"]] = db["DBInstanceStatus"]
                if out:
                    return out
            except Exception as exc:
                logger.warning("Batched describe_db_instances failed: %s", exc)
    servers_by_iid = {s["instance_id"]: s for s in get_all_servers()}
    overrides = load_infra_overrides()
    out = {}
    for did in ids:
        srv = servers_by_iid.get(did)
        if srv:
            out[did] = srv.get("status_override") or "available"
        else:
            meta_state = next(
                (m.get("local_state") for m in overrides.values() if m.get("value") == did and m.get("local_state")),
                "available",
            )
            out[did] = meta_state
    return out


def get_infra_status_map(user: Optional[Dict[str, Any]] = None) -> Dict[str, Dict[str, Any]]:
    reg = get_infra_registry()
    inst_ids = [m["value"] for m in reg.values() if m["type"] == "instance"]
    db_ids = [m["value"] for m in reg.values() if m["type"] == "db"]
    inst_states = _batch_instance_states(inst_ids)
    db_states = _batch_db_states(db_ids)

    user_tech = (user or {}).get("technology", "")
    is_priv = (user or {}).get("role") in ("owner", "admin")

    out: Dict[str, Dict[str, Any]] = {}
    for key, meta in reg.items():
        if user and not is_priv and not user_can_see_infra(user_tech, meta["technology"]):
            continue
        if not meta["value"]:
            raw = "unknown"
        elif meta["type"] == "db":
            raw = db_states.get(meta["value"], "unknown")
        else:
            raw = inst_states.get(meta["value"], "unknown")
        ready = (raw in {"available", "backing-up"}) if meta["type"] == "db" else (raw == "running")
        out[key] = {
            "key": key,
            "display_name": meta["display_name"],
            "type": meta["type"],
            "technology": meta["technology"],
            "value": meta["value"],
            "env_key": meta["env_key"],
            "region": meta["region"],
            "raw": raw,
            "ready": ready,
            "builtin": meta["builtin"],
            "custom": meta["custom"],
        }
    return out


def _sync_lambda_env_var(env_key: str, value: str) -> None:
    fn_name = os.environ.get("AWS_LAMBDA_FUNCTION_NAME", "")
    client = _lambda_client()
    if not fn_name or client is None:
        return
    try:
        cfg = client.get_function_configuration(FunctionName=fn_name)
        env_vars = dict(cfg.get("Environment", {}).get("Variables", {}))
        env_vars[env_key] = value
        client.update_function_configuration(FunctionName=fn_name, Environment={"Variables": env_vars})
    except Exception as exc:
        logger.warning("Lambda env var sync skipped (%s): %s", env_key, exc)


def upsert_infra(
    key: str,
    *,
    display_name: str,
    infra_type: str,
    technology: str,
    value: str,
    region: str = TARGET_REGION,
    env_key: Optional[str] = None,
    actor: Optional[Dict[str, Any]] = None,
    ip: str = "",
) -> Dict[str, Any]:
    clean_key = re.sub(r"[^a-zA-Z0-9_\-]", "", key.strip().lower())
    if not clean_key:
        raise HTTPException(status_code=400, detail="Invalid infra key")
    tech = (technology or "both").strip().lower()
    if tech not in ("java", "dotnet", "both"):
        raise HTTPException(status_code=400, detail="Technology must be java, dotnet, or both")
    itype = "db" if infra_type == "db" else "instance"

    overrides = load_infra_overrides()
    is_builtin = clean_key in BUILTIN_INFRA_ENV
    resolved_env_key = BUILTIN_INFRA_ENV[clean_key] if is_builtin else (env_key or clean_key.upper().replace("-", "_"))
    resolved_type = BUILTIN_INFRA_DEFAULTS[clean_key]["type"] if is_builtin else itype

    overrides[clean_key] = {
        "display_name": display_name.strip() or clean_key,
        "type": resolved_type,
        "technology": tech,
        "value": value.strip(),
        "env_key": resolved_env_key,
        "region": region or TARGET_REGION,
        "builtin": is_builtin,
        "local_state": "available" if resolved_type == "db" else "running",
    }
    save_infra_overrides(overrides)
    if value.strip():
        _sync_lambda_env_var(resolved_env_key, value.strip())

    if actor:
        log_activity({
            "id": str(uuid.uuid4()),
            "user_id": actor["id"],
            "username": actor["username"],
            "action": "UPSERT_INFRA",
            "resource_id": clean_key,
            "resource_type": "INFRA",
            "details": f"Saved infra '{clean_key}' ({resolved_type}, tech={tech}, value={value.strip()})",
            "timestamp": _now_iso(),
            "ip_address": ip,
        })
    return get_infra_status_map()[clean_key]


def delete_infra(key: str, *, actor: Optional[Dict[str, Any]] = None, ip: str = "") -> Dict[str, Any]:
    clean_key = key.strip().lower()
    if clean_key in BUILTIN_INFRA_ENV:
        raise HTTPException(
            status_code=400,
            detail=f"Built-in infrastructure '{clean_key}' cannot be deleted (edit its target ID instead).",
        )
    overrides = load_infra_overrides()
    if clean_key not in overrides:
        raise HTTPException(status_code=404, detail=f"Infra '{clean_key}' not found")

    jobs = load_jenkins_jobs()
    referencing = [
        j.get("label") or k
        for k, j in jobs.items()
        if clean_key in (j.get("required_infra") or [])
    ]
    if referencing:
        raise HTTPException(
            status_code=409,
            detail=f"Cannot delete infra '{clean_key}': referenced by pipeline(s): {', '.join(referencing)}",
        )

    removed = overrides.pop(clean_key)
    save_infra_overrides(overrides)
    if actor:
        log_activity({
            "id": str(uuid.uuid4()),
            "user_id": actor["id"],
            "username": actor["username"],
            "action": "DELETE_INFRA",
            "resource_id": clean_key,
            "resource_type": "INFRA",
            "details": f"Deleted custom infra '{clean_key}' ({removed.get('display_name')})",
            "timestamp": _now_iso(),
            "ip_address": ip,
        })
    return {"message": f"Deleted custom infra '{clean_key}'"}


def start_infra_service(key: str, *, actor: Dict[str, Any], ip: str = "") -> Dict[str, Any]:
    clean_key = key.strip().lower()
    reg = get_infra_registry()
    if clean_key not in reg:
        raise HTTPException(status_code=404, detail=f"Unknown infra service '{clean_key}'")
    meta = reg[clean_key]
    target_id = meta["value"]

    if _is_aws_infra_live() and target_id:
        try:
            if meta["type"] == "db":
                client = _rds_client()
                if client is not None:
                    client.start_db_instance(DBInstanceIdentifier=target_id)
            else:
                client = _ec2_client()
                if client is not None:
                    client.start_instances(InstanceIds=[target_id])
        except ClientError as exc:
            err_code = exc.response.get("Error", {}).get("Code", "")
            if err_code in ("IncorrectInstanceState", "InvalidDBInstanceState"):
                raise HTTPException(
                    status_code=409,
                    detail=f"{meta['display_name']} ({target_id}) is currently transitioning state ({err_code}). Wait a moment and retry.",
                )
            raise HTTPException(status_code=502, detail=f"AWS failed to start {target_id}: {exc}")

    # Sync local fleet server + infra override state cleanly
    for srv in get_all_servers():
        if srv.get("instance_id") == target_id:
            update_server(
                srv["id"],
                {
                    "status_override": "available" if meta["type"] == "db" else "running",
                    "idle_stopped_at": None,
                },
            )
    overrides = load_infra_overrides()
    if clean_key in overrides:
        overrides[clean_key]["local_state"] = "available" if meta["type"] == "db" else "running"
        save_infra_overrides(overrides)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": actor["id"],
        "username": actor["username"],
        "action": "START_INFRA",
        "resource_id": clean_key,
        "resource_type": "INFRA",
        "details": f"Started {meta['display_name']} ({target_id})",
        "timestamp": _now_iso(),
        "ip_address": ip,
    })
    return get_infra_status_map()[clean_key]


# ═════════════════════════════════════════════════════════════════════════════
# JENKINS PIPELINE CATALOG & SVN VALIDATION
# ═════════════════════════════════════════════════════════════════════════════

def list_jobs_for_user(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    jobs = load_jenkins_jobs()
    role = (user.get("role") or "user").lower()
    allowed = user.get("allowed_jobs", [])
    user_tech = (user.get("technology") or "").strip().lower()
    is_priv = role in ("owner", "admin") or ("*" in allowed)

    result = []
    for key, j in jobs.items():
        if not is_priv and key not in allowed:
            continue
        job_tech = (j.get("technology") or "").strip().lower()
        if not is_priv and user_tech:
            norm_j = "dotnet" if "net" in job_tech else ("java" if "java" in job_tech else job_tech)
            if norm_j and norm_j != user_tech:
                continue
        result.append({
            "pipeline_key": key,
            "jenkins_job": j.get("jenkins_job", key),
            "label": j.get("label", key),
            "technology": j.get("technology", "Java"),
            "application": j.get("application", "Core"),
            "required_infra": j.get("required_infra") or ["jenkins", "uat", "db"],
            "default_svn_url": j.get("default_svn_url", ""),
            "description": j.get("description", ""),
        })
    return result


def upsert_jenkins_job(payload: Dict[str, Any], *, actor: Dict[str, Any], ip: str = "") -> Dict[str, Any]:
    pkey = re.sub(r"[^a-zA-Z0-9_\-]", "", payload["pipeline_key"].strip().lower())
    if not pkey:
        raise HTTPException(status_code=400, detail="Invalid pipeline_key")
    reg = get_infra_registry()
    req_infra = [k.strip().lower() for k in (payload.get("required_infra") or ["jenkins", "uat", "db"]) if k.strip()]
    unknown = [k for k in req_infra if k not in reg]
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown required_infra key(s): {', '.join(unknown)}")

    jobs = load_jenkins_jobs()
    jobs[pkey] = {
        "pipeline_key": pkey,
        "jenkins_job": payload["jenkins_job"].strip(),
        "label": payload["label"].strip(),
        "technology": payload.get("technology", "Java").strip(),
        "application": payload.get("application", "Core Platform").strip(),
        "required_infra": req_infra,
        "default_svn_url": payload.get("default_svn_url", "").strip(),
        "description": payload.get("description", "").strip(),
    }
    save_jenkins_jobs(jobs)
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": actor["id"],
        "username": actor["username"],
        "action": "UPSERT_PIPELINE_JOB",
        "resource_id": pkey,
        "resource_type": "JENKINS_JOB",
        "details": f"Saved Jenkins pipeline '{pkey}' -> {jobs[pkey]['jenkins_job']}",
        "timestamp": _now_iso(),
        "ip_address": ip,
    })
    return jobs[pkey]


def delete_jenkins_job(pipeline_key: str, *, actor: Dict[str, Any], ip: str = "") -> Dict[str, Any]:
    jobs = load_jenkins_jobs()
    if pipeline_key not in jobs:
        raise HTTPException(status_code=404, detail=f"Pipeline '{pipeline_key}' not found")
    removed = jobs.pop(pipeline_key)
    save_jenkins_jobs(jobs)
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": actor["id"],
        "username": actor["username"],
        "action": "DELETE_PIPELINE_JOB",
        "resource_id": pipeline_key,
        "resource_type": "JENKINS_JOB",
        "details": f"Deleted Jenkins pipeline '{removed.get('label', pipeline_key)}'",
        "timestamp": _now_iso(),
        "ip_address": ip,
    })
    return {"message": f"Deleted pipeline '{pipeline_key}'"}


def validate_svn_url(svn_url: str, *, actor: Optional[Dict[str, Any]] = None, ip: str = "") -> str:
    clean = (svn_url or "").strip()
    if (
        not clean
        or not SVN_URL_RE.match(clean)
        or ".." in clean
        or any(ch in clean for ch in ("<", ">", '"', "'", ";", "|", "&", "$", "`"))
    ):
        if actor:
            log_activity({
                "id": str(uuid.uuid4()),
                "user_id": actor["id"],
                "username": actor["username"],
                "action": "DEPLOY_BLOCKED",
                "resource_id": clean[:80] or "empty-svn",
                "resource_type": "SECURITY",
                "details": f"Rejected invalid SVN URL / unsafe characters: {clean[:120]!r}",
                "timestamp": _now_iso(),
                "ip_address": ip,
            })
        raise HTTPException(
            status_code=400,
            detail="Invalid SVN path or URL. Allowed: letters, digits, _ - . / : @ and spaces (max 500 chars, no '..' or shell/HTML characters).",
        )
    return clean


# ═════════════════════════════════════════════════════════════════════════════
# JENKINS HTTP HELPERS & GLOBAL BUSY CHECK
# ═════════════════════════════════════════════════════════════════════════════

def _jenkins_cfg() -> Tuple[str, str, str, str]:
    return (
        os.environ.get("JENKINS_URL", "").rstrip("/"),
        os.environ.get("JENKINS_USER", ""),
        os.environ.get("JENKINS_API_TOKEN", ""),
        os.environ.get("JENKINS_JOB_TOKEN", ""),
    )


def _ssl_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _j_auth() -> str:
    _, j_user, j_token, _ = _jenkins_cfg()
    return "Basic " + base64.b64encode(f"{j_user}:{j_token}".encode("utf-8")).decode("ascii")


def _jget(path: str, timeout: float = 10.0) -> Optional[Any]:
    j_url, _, _, _ = _jenkins_cfg()
    if not j_url:
        return None
    try:
        req = urllib.request.Request(f"{j_url}{path}")
        req.add_header("Authorization", _j_auth())
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as exc:
        logger.warning("Jenkins GET %s: %s", path, exc)
        return None


def _jget_text(path: str, timeout: float = 10.0) -> Optional[str]:
    j_url, _, _, _ = _jenkins_cfg()
    if not j_url:
        return None
    try:
        req = urllib.request.Request(f"{j_url}{path}")
        req.add_header("Authorization", _j_auth())
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx()) as r:
            return r.read().decode("utf-8", errors="replace")
    except Exception as exc:
        logger.warning("Jenkins GET TEXT %s: %s", path, exc)
        return None


def check_jenkins_global_busy() -> Optional[Dict[str, Any]]:
    """
    Query `/computer/api/json?tree=computer[executors[currentExecutable[url]],oneOffExecutors[currentExecutable[url]]]`.
    Returns details if an executor is running (notably external Jenkins console builds).
    """
    j_url, _, _, _ = _jenkins_cfg()
    if not j_url:
        return None
    data = _jget("/computer/api/json?tree=computer[executors[currentExecutable[url]],oneOffExecutors[currentExecutable[url]]]", timeout=6.0)
    if not data:
        return None
    for comp in data.get("computer", []):
        for ex_group in (comp.get("executors", []), comp.get("oneOffExecutors", [])):
            for ex in ex_group:
                cur = ex.get("currentExecutable")
                if cur and cur.get("url"):
                    return {
                        "busy": True,
                        "url": cur["url"],
                        "label": "External Build (Jenkins console)",
                    }
    return None


def _trigger_build(jenkins_job: str, svn_url: str, build_user: str) -> Tuple[Optional[str], Optional[str]]:
    j_url, _, _, job_token = _jenkins_cfg()
    form = urllib.parse.urlencode({
        "token": job_token,
        "SVN_URL": svn_url,
        "BUILD_USER": f"{build_user} (via Xenon Console)",
    }).encode("utf-8")

    url = f"{j_url}/job/{urllib.parse.quote(jenkins_job)}/buildWithParameters"
    req = urllib.request.Request(url, data=form, method="POST")
    req.add_header("Authorization", _j_auth())
    req.add_header("Content-Type", "application/x-www-form-urlencoded")

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=_ssl_ctx()))
    try:
        with opener.open(req, timeout=12) as r:
            loc = r.headers.get("Location", "")
            if "queue" in loc:
                return loc, None
            return None, f"Jenkins returned HTTP {r.status} without a queue Location header."
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location", "")
        if "queue" in loc:
            return loc, None
        if e.code in (401, 403):
            return None, f"Jenkins rejected credentials/token (HTTP {e.code} {e.reason})."
        if e.code == 404:
            return None, f"Jenkins job '{jenkins_job}' was not found (HTTP 404)."
        return None, f"Jenkins rejected trigger (HTTP {e.code} {e.reason})."
    except Exception as exc:
        return None, f"Failed to reach Jenkins: {exc}"


# ═════════════════════════════════════════════════════════════════════════════
# ATOMIC DEPLOY LOCK & BUILD STATE
# ═════════════════════════════════════════════════════════════════════════════

def _is_lock_expired_or_stale(lock: Optional[Dict[str, Any]]) -> bool:
    if not lock or not lock.get("active"):
        return True
    try:
        started = datetime.fromisoformat(str(lock.get("started_at", "")).replace("Z", "+00:00"))
        age_min = (_now_utc() - started).total_seconds() / 60.0
        return age_min > LOCK_STALE_MINUTES
    except Exception:
        return False


def get_deploy_lock() -> Optional[Dict[str, Any]]:
    rec = get_item("DEPLOY_LOCK", "ACTIVE")
    if not rec:
        return None
    if not rec.get("active"):
        return None
    if _is_lock_expired_or_stale(rec):
        delete_item("DEPLOY_LOCK", "ACTIVE")
        return None
    return {k: v for k, v in rec.items() if k not in ("PK", "SK", "ttl")}


def _save_lock(lock_data: Dict[str, Any]) -> None:
    ttl_ep = int(time.time()) + (LOCK_TTL_MINUTES + 10) * 60
    put_item("DEPLOY_LOCK", "ACTIVE", lock_data, ttl_epoch=ttl_ep)


def acquire_deploy_lock(lock_data: Dict[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]]]:
    ttl_ep = int(time.time()) + (LOCK_TTL_MINUTES + 10) * 60
    stale_cutoff = time.time() - LOCK_STALE_MINUTES * 60

    def _cond(existing: Optional[Dict[str, Any]]) -> bool:
        return _is_lock_expired_or_stale(existing)

    aws_cond = None
    if Attr is not None:
        from decimal import Decimal
        aws_cond = (
            Attr("PK").not_exists()
            | Attr("active").eq(False)
            | Attr("started_epoch").lt(Decimal(str(stale_cutoff)))
        )

    ok = put_item(
        "DEPLOY_LOCK",
        "ACTIVE",
        lock_data,
        ttl_epoch=ttl_ep,
        condition_fn=_cond,
        aws_condition_expression=aws_cond,
    )
    if ok:
        return True, None
    return False, get_deploy_lock()


def release_deploy_lock(
    *,
    actor: Optional[Dict[str, Any]] = None,
    ip: str = "",
    reason: str = "manual_release",
) -> Dict[str, Any]:
    existing = get_deploy_lock()
    delete_item("DEPLOY_LOCK", "ACTIVE")
    if actor:
        log_activity({
            "id": str(uuid.uuid4()),
            "user_id": actor["id"],
            "username": actor["username"],
            "action": "RELEASE_DEPLOY_LOCK",
            "resource_id": (existing or {}).get("pipeline_key", "deploy-lock"),
            "resource_type": "PIPELINE",
            "details": f"Released deploy lock ({reason})",
            "timestamp": _now_iso(),
            "ip_address": ip,
        })
    return {"released": True, "previous": existing}


# ═════════════════════════════════════════════════════════════════════════════
# ROLE-BASED STAGE & LOG VISIBILITY FILTER
# ═════════════════════════════════════════════════════════════════════════════

def filter_stages_for_user(
    stages: List[Dict[str, Any]],
    user: Dict[str, Any],
    build_owner: str,
    is_active_build: bool = False,
) -> List[Dict[str, Any]]:
    """
    Visibility contract from the production Jenkins Lambda:
      - Owner / Admin (or `pipelines.view_all_logs`): sees every stage & full logs.
      - Normal User:
          * Sees ALL stage names, statuses, and durations.
          * For their OWN build (never for someone else's): receives logs ONLY for
            the FIRST failed stage; all other stages have logs stripped (`""`).
          * For another user's build: all logs are redacted (`""`).
    """
    if user.get("role") in ("owner", "admin") or has_permission(user, "pipelines.view_all_logs"):
        return [dict(st) for st in stages]

    is_own = bool(build_owner and build_owner == user.get("username"))
    first_failed_seen = False
    filtered = []
    for st in stages:
        copy = dict(st)
        st_status = str(copy.get("status", "")).upper()
        if is_own and not first_failed_seen and st_status in ("FAILED", "FAILURE", "ABORTED"):
            first_failed_seen = True
            # Keep exact log for the first failed stage on own build
        else:
            copy["log"] = ""
        filtered.append(copy)
    return filtered


# ═════════════════════════════════════════════════════════════════════════════
# 3-STRATEGY STAGE LOG FETCHER (15s DEADLINE + TERMINAL STAGE CACHING)
# ═════════════════════════════════════════════════════════════════════════════

def _slice_console_stage(console_text: str, stage_name: str) -> str:
    if not console_text or not stage_name:
        return ""
    marker = f"[Pipeline] {{ ({stage_name})"
    idx = console_text.find(marker)
    if idx < 0:
        return ""
    sub = console_text[idx:]
    # Stop at the next sibling stage block if present
    next_idx = sub.find("\n[Pipeline] { (", len(marker))
    if next_idx > 0:
        sub = sub[:next_idx]
    return sub[-MAX_STAGE_LOG_CHARS:]


def _fetch_stage_log_3_strategy(
    jenkins_job: str,
    build_number: int,
    stage: Dict[str, Any],
    console_cache: Dict[str, Optional[str]],
    deadline: float,
) -> str:
    if time.monotonic() > deadline:
        return ""
    stage_id = stage.get("id", "")
    stage_name = stage.get("name", "")
    j_job_q = urllib.parse.quote(jenkins_job)

    # Strategy 1 & 2: Blue Ocean / Workflow stageFlowNodes -> wfapi/log or /execution/node/{nid}/log
    stage_detail = _jget(f"/job/{j_job_q}/{build_number}/wfapi/stage/{stage_id}", timeout=4.0)
    if stage_detail and isinstance(stage_detail.get("stageFlowNodes"), list):
        chunks = []
        for node in stage_detail["stageFlowNodes"]:
            if time.monotonic() > deadline:
                break
            nid = node.get("id")
            if not nid:
                continue
            # Strategy 1
            node_log = _jget(f"/job/{j_job_q}/{build_number}/execution/node/{nid}/wfapi/log", timeout=3.0)
            txt = (node_log or {}).get("text", "") if isinstance(node_log, dict) else ""
            if not txt:
                # Strategy 2
                txt = _jget_text(f"/job/{j_job_q}/{build_number}/execution/node/{nid}/log", timeout=3.0) or ""
            if txt:
                chunks.append(txt.strip())
        combined = "\n".join(c for c in chunks if c)
        if combined:
            return combined[-MAX_STAGE_LOG_CHARS:]

    # Strategy 3: Full consoleText sliced at [Pipeline] { (Stage Name)
    if time.monotonic() <= deadline:
        if "text" not in console_cache:
            console_cache["text"] = _jget_text(f"/job/{j_job_q}/{build_number}/consoleText", timeout=6.0)
        sliced = _slice_console_stage(console_cache.get("text") or "", stage_name)
        if sliced:
            return sliced
    return ""


# ═════════════════════════════════════════════════════════════════════════════
# HISTORY (7D IST WINDOW), LAST BUILD TRACKING & 5-LOG-PER-PIPELINE PRUNING
# ═════════════════════════════════════════════════════════════════════════════

def _claim_history_record(pipeline_key: str, build_number: int) -> bool:
    return put_item(
        "HISTORY_CLAIMS",
        f"PIPE#{pipeline_key}#{build_number}",
        {"pipeline_key": pipeline_key, "build_number": build_number, "claimed_at": _now_iso()},
        ttl_epoch=int(time.time()) + TTL_7D_SECONDS,
        if_not_exists=True,
    )


def _prune_build_logs_for_pipeline(pipeline_key: str) -> None:
    items = query_pk("BUILD_LOGS", sk_prefix=f"PIPE#{pipeline_key}#")
    if len(items) <= KEEP_BUILD_LOGS_PER_PIPELINE:
        return
    # SK contains ISO timestamp ascending, so oldest are at the start
    to_remove = items[: len(items) - KEEP_BUILD_LOGS_PER_PIPELINE]
    for old in to_remove:
        delete_item("BUILD_LOGS", old["SK"])


def _record_completed_build(lock_or_build: Dict[str, Any], stages: List[Dict[str, Any]], final_status: str) -> None:
    pipeline_key = lock_or_build.get("pipeline_key", "unknown")
    build_number = int(lock_or_build.get("build_number") or 0)
    owner_user = lock_or_build.get("triggered_by", "unknown")
    now_iso = _now_iso()

    jobs = load_jenkins_jobs()
    jmeta = jobs.get(pipeline_key, {})

    total_ms = sum(int(st.get("duration_ms") or 0) for st in stages)
    duration_str = lock_or_build.get("duration") or _fmt_ms(total_ms) or "1m 05s"

    last_summary = {
        "pipeline_key": pipeline_key,
        "jenkins_job": lock_or_build.get("jenkins_job", jmeta.get("jenkins_job", pipeline_key)),
        "label": lock_or_build.get("label", jmeta.get("label", pipeline_key)),
        "technology": lock_or_build.get("technology", jmeta.get("technology", "")),
        "application": lock_or_build.get("application", jmeta.get("application", "")),
        "build_number": build_number,
        "status": final_status,
        "triggered_by": owner_user,
        "svn_url": lock_or_build.get("svn_url", ""),
        "duration": duration_str,
        "duration_ms": total_ms,
        "timestamp": now_iso,
        "stages": stages,
    }

    put_item("LAST_BUILD", "GLOBAL", last_summary, ttl_epoch=int(time.time()) + TTL_7D_SECONDS)
    if owner_user:
        put_item("LAST_BUILD", f"USER#{owner_user}", last_summary, ttl_epoch=int(time.time()) + TTL_7D_SECONDS)

    if build_number and not _claim_history_record(pipeline_key, build_number):
        return

    entry_id = f"{pipeline_key}__{build_number or int(time.time())}"
    hist_summary = {k: v for k, v in last_summary.items() if k != "stages"}
    hist_summary["entry_id"] = entry_id
    hist_summary["stage_count"] = len(stages)
    hist_summary["has_logs"] = True

    put_item(
        "BUILD_HISTORY",
        f"HIST#{now_iso}#{entry_id}",
        hist_summary,
        ttl_epoch=int(time.time()) + TTL_7D_SECONDS,
    )
    put_item(
        "BUILD_LOGS",
        f"PIPE#{pipeline_key}#{now_iso}#{entry_id}",
        {
            "entry_id": entry_id,
            **hist_summary,
            "stages": [
                {**st, "log": (st.get("log") or "")[-MAX_STAGE_LOG_CHARS:]}
                for st in stages
            ],
        },
        gsi1_pk="BUILD_LOG_ID",
        gsi1_sk=entry_id,
        ttl_epoch=int(time.time()) + TTL_7D_SECONDS,
    )
    _prune_build_logs_for_pipeline(pipeline_key)


# ═════════════════════════════════════════════════════════════════════════════
# RACE-PROOF SES NOTIFICATIONS (TRIGGERING USER'S EMAILS ONLY)
# ═════════════════════════════════════════════════════════════════════════════

def _claim_email_send(jenkins_job: str, build_number: int) -> bool:
    return put_item(
        "EMAIL_CLAIMS",
        f"EMAIL#{jenkins_job}#{build_number}",
        {"jenkins_job": jenkins_job, "build_number": build_number, "sent_at": _now_iso()},
        ttl_epoch=int(time.time()) + TTL_7D_SECONDS,
        if_not_exists=True,
    )


def _send_build_notification_email(build_meta: Dict[str, Any], stages: List[Dict[str, Any]], final_status: str) -> Optional[Dict[str, Any]]:
    jenkins_job = build_meta.get("jenkins_job", build_meta.get("pipeline_key", "job"))
    build_number = int(build_meta.get("build_number") or 0)
    if build_number and not _claim_email_send(jenkins_job, build_number):
        return None

    username = build_meta.get("triggered_by", "")
    user = get_user_by_username(username) or {}
    recipients = [e for e in (user.get("emails") or ([user["email"]] if user.get("email") else [])) if e]
    if not recipients:
        return None

    status_color = "#0f7a36" if final_status == "SUCCESS" else "#c8153d"
    subject = f"[Xenon CI/CD] {build_meta.get('label', jenkins_job)} #{build_number} — {final_status}"
    ist_ts = _fmt_ist_12h()

    stage_rows_html = "".join(
        f"<tr><td style='padding:6px 10px;border:1px solid #e8e8ea;font-family:monospace;'>{html.escape(str(s.get('name', '')))}</td>"
        f"<td style='padding:6px 10px;border:1px solid #e8e8ea;'>{html.escape(str(s.get('status', '')))}</td>"
        f"<td style='padding:6px 10px;border:1px solid #e8e8ea;'>{html.escape(str(s.get('duration', '—')))}</td></tr>"
        for s in stages
    )
    html_body = f"""
    <html><body style="font-family:Inter,Arial,sans-serif;background:#f7f7f8;color:#272727;padding:20px;">
      <div style="max-width:620px;margin:0 auto;background:#ffffff;border:1px solid #e8e8ea;border-radius:10px;padding:20px;">
        <div style="font-family:monospace;font-size:11px;color:#6d6d6d;">XENON DEPLOYMENT REPORT</div>
        <h2 style="margin:6px 0 12px 0;color:{status_color};">{html.escape(build_meta.get('label', jenkins_job))} #{build_number} — {html.escape(final_status)}</h2>
        <p style="font-size:13px;color:#59595e;">
          Triggered by: <strong>{html.escape(username)}</strong> · Time: {html.escape(ist_ts)}<br/>
          SVN: <code>{html.escape(build_meta.get('svn_url', ''))}</code>
        </p>
        <table style="width:100%;border-collapse:collapse;font-size:13px;margin-top:12px;">
          <thead><tr style="background:#f7f7f8;"><th align="left" style="padding:6px 10px;border:1px solid #e8e8ea;">Stage</th><th align="left" style="padding:6px 10px;border:1px solid #e8e8ea;">Status</th><th align="left" style="padding:6px 10px;border:1px solid #e8e8ea;">Duration</th></tr></thead>
          <tbody>{stage_rows_html}</tbody>
        </table>
      </div>
    </body></html>
    """
    text_body = (
        f"Xenon Deployment Report\nPipeline: {build_meta.get('label', jenkins_job)} #{build_number}\n"
        f"Status: {final_status}\nTriggered By: {username}\nTime: {ist_ts}\nSVN: {build_meta.get('svn_url', '')}\n\n"
        + "\n".join(f"- {s.get('name')}: {s.get('status')} ({s.get('duration', '')})" for s in stages)
    )

    sender = os.environ.get("SENDER_EMAIL", "noreply@xenon.io")
    delivered_via = "simulated_local_ses"
    ses = _ses_client()
    if ses is not None and os.environ.get("SENDER_EMAIL"):
        try:
            ses.send_email(
                Source=sender,
                Destination={"ToAddresses": recipients},
                Message={
                    "Subject": {"Data": subject},
                    "Body": {"Text": {"Data": text_body}, "Html": {"Data": html_body}},
                },
            )
            delivered_via = "aws_ses"
        except Exception as exc:
            logger.warning("SES send_email failed: %s", exc)
            delivered_via = f"ses_error:{exc}"

    email_rec = {
        "id": str(uuid.uuid4())[:10],
        "jenkins_job": jenkins_job,
        "build_number": build_number,
        "recipients": recipients,
        "subject": subject,
        "status": final_status,
        "delivered_via": delivered_via,
        "timestamp": _now_iso(),
    }
    put_item("EMAIL_LOG", f"MAIL#{email_rec['timestamp']}#{email_rec['id']}", email_rec, ttl_epoch=int(time.time()) + TTL_7D_SECONDS)
    return email_rec


# ═════════════════════════════════════════════════════════════════════════════
# DEPLOY & STAGE PROGRESS (REAL JENKINS + LOCAL SANDBOX SIMULATOR)
# ═════════════════════════════════════════════════════════════════════════════

def _build_local_sim_stages(svn_url: str, elapsed_sec: float) -> Tuple[str, List[Dict[str, Any]]]:
    will_fail = any(tok in svn_url.lower() for tok in ("fail", "broken", "error"))
    step1_done = elapsed_sec >= 0.4
    step2_done = elapsed_sec >= 1.0
    step3_done = elapsed_sec >= 1.6
    step4_done = elapsed_sec >= 2.2

    if will_fail and step2_done:
        stages = [
            {
                "id": "1",
                "name": "Checkout SVN",
                "status": "SUCCESS",
                "duration": "4s",
                "duration_ms": 4000,
                "log": f"[SVN] Checked out {svn_url} (rev 48219)\n[SVN] Workspace clean.",
            },
            {
                "id": "2",
                "name": "Compile & Unit Tests",
                "status": "FAILED",
                "duration": "12s",
                "duration_ms": 12000,
                "log": (
                    "[ERROR] Compilation/Test failure detected in CheckoutServiceTest.java:142\n"
                    "[ERROR] AssertionError: expected <200 OK> but was <502 BAD_GATEWAY>\n"
                    "[ERROR] Stage 'Compile & Unit Tests' failed — aborting rollout."
                ),
            },
            {
                "id": "3",
                "name": "Artifact & Quality Gate",
                "status": "NOT_EXECUTED",
                "duration": "",
                "duration_ms": 0,
                "log": "",
            },
            {
                "id": "4",
                "name": "Deploy to UAT",
                "status": "NOT_EXECUTED",
                "duration": "",
                "duration_ms": 0,
                "log": "",
            },
        ]
        return "FAILED", stages

    s1_status = "SUCCESS" if step1_done else "IN_PROGRESS"
    s2_status = "SUCCESS" if step2_done else ("IN_PROGRESS" if step1_done else "NOT_EXECUTED")
    s3_status = "SUCCESS" if step3_done else ("IN_PROGRESS" if step2_done else "NOT_EXECUTED")
    s4_status = "SUCCESS" if step4_done else ("IN_PROGRESS" if step3_done else "NOT_EXECUTED")
    overall = "SUCCESS" if step4_done else "IN_PROGRESS"

    stages = [
        {
            "id": "1",
            "name": "Checkout SVN",
            "status": s1_status,
            "duration": "4s" if s1_status == "SUCCESS" else "running",
            "duration_ms": 4000 if s1_status == "SUCCESS" else 0,
            "log": f"[SVN] Checked out {svn_url}\n[SVN] Updated working copy cleanly." if s1_status in TERMINAL_STAGE_STATUSES else "",
        },
        {
            "id": "2",
            "name": "Compile & Unit Tests",
            "status": s2_status,
            "duration": "18s" if s2_status == "SUCCESS" else ("running" if s2_status == "IN_PROGRESS" else ""),
            "duration_ms": 18000 if s2_status == "SUCCESS" else 0,
            "log": "[BUILD] 148 tests passed · 0 failures · SonarQube Gate A+" if s2_status in TERMINAL_STAGE_STATUSES else "",
        },
        {
            "id": "3",
            "name": "Artifact & Security Scan",
            "status": s3_status,
            "duration": "14s" if s3_status == "SUCCESS" else ("running" if s3_status == "IN_PROGRESS" else ""),
            "duration_ms": 14000 if s3_status == "SUCCESS" else 0,
            "log": "[SCAN] Container SBOM clean (0 critical CVEs). Pushed digest sha256:9f2c11ab." if s3_status in TERMINAL_STAGE_STATUSES else "",
        },
        {
            "id": "4",
            "name": "Deploy to UAT",
            "status": s4_status,
            "duration": "9s" if s4_status == "SUCCESS" else ("running" if s4_status == "IN_PROGRESS" else ""),
            "duration_ms": 9000 if s4_status == "SUCCESS" else 0,
            "log": "[DEPLOY] Rolled out artifact to target UAT nodes · Health check HTTP 200 OK." if s4_status in TERMINAL_STAGE_STATUSES else "",
        },
    ]
    return overall, stages


def _next_local_build_number(pipeline_key: str) -> int:
    records = [r for r in get_build_history_records() if r.get("pipeline_key") == pipeline_key]
    return max((int(r.get("build_number") or 0) for r in records), default=100) + 1


def deploy_jenkins_app(
    pipeline_key: str,
    svn_url: str,
    *,
    user: Dict[str, Any],
    ip: str = "",
) -> Dict[str, Any]:
    clean_svn = validate_svn_url(svn_url, actor=user, ip=ip)
    jobs = load_jenkins_jobs()
    if pipeline_key not in jobs:
        raise HTTPException(status_code=404, detail=f"Unknown pipeline '{pipeline_key}'")

    allowed_jobs = user.get("allowed_jobs", [])
    is_priv = user.get("role") in ("owner", "admin") or ("*" in allowed_jobs)
    if not is_priv and pipeline_key not in allowed_jobs:
        raise HTTPException(status_code=403, detail=f"You are not permitted to deploy pipeline '{pipeline_key}'")

    job_meta = jobs[pipeline_key]
    req_infra = job_meta.get("required_infra") or ["jenkins", "uat", "db"]
    infra_map = get_infra_status_map()
    not_ready = [
        infra_map[k]["display_name"]
        for k in req_infra
        if k in infra_map and not infra_map[k]["ready"]
    ]
    if not_ready:
        raise HTTPException(
            status_code=409,
            detail=f"Required infrastructure not ready: {', '.join(not_ready)}. Start them first.",
        )

    ext_busy = check_jenkins_global_busy()
    if ext_busy:
        raise HTTPException(
            status_code=409,
            detail=f"Jenkins is currently running an {ext_busy['label']}. Wait for completion before triggering a new deploy.",
        )

    now_iso = _now_iso()
    j_url, _, _, _ = _jenkins_cfg()
    build_number = _next_local_build_number(pipeline_key) if not j_url else 0

    lock_payload = {
        "active": True,
        "pipeline_key": pipeline_key,
        "jenkins_job": job_meta["jenkins_job"],
        "label": job_meta["label"],
        "technology": job_meta["technology"],
        "application": job_meta["application"],
        "svn_url": clean_svn,
        "triggered_by": user["username"],
        "started_at": now_iso,
        "started_epoch": time.time(),
        "queue_url": "",
        "build_number": build_number,
        "cached_stages": {},
        "last_jenkins_ok_epoch": time.time(),
        "mode": "real" if j_url else "local_sim",
    }

    acquired, existing_lock = acquire_deploy_lock(lock_payload)
    if not acquired:
        owner_name = (existing_lock or {}).get("triggered_by", "another user")
        owner_label = owner_name if user.get("role") in ("owner", "admin") else "another engineer"
        raise HTTPException(
            status_code=409,
            detail=f"Deployment already in progress for {(existing_lock or {}).get('label', 'another pipeline')} by {owner_label}.",
        )

    if j_url:
        q_url, err = _trigger_build(job_meta["jenkins_job"], clean_svn, user["username"])
        if err:
            release_deploy_lock()
            raise HTTPException(status_code=502, detail=err)
        lock_payload["queue_url"] = q_url or ""
        _save_lock(lock_payload)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "username": user["username"],
        "action": "TRIGGER_JENKINS_DEPLOY",
        "resource_id": pipeline_key,
        "resource_type": "PIPELINE",
        "details": f"Triggered {job_meta['label']} ({job_meta['jenkins_job']}) on {clean_svn}",
        "timestamp": now_iso,
        "ip_address": ip,
    })

    return {
        "message": f"Triggered {job_meta['label']} deployment",
        "pipeline_key": pipeline_key,
        "jenkins_job": job_meta["jenkins_job"],
        "build_number": build_number,
        "svn_url": clean_svn,
        "triggered_by": user["username"],
        "started_at": now_iso,
    }


def _resolve_queue_item(queue_url: str, jenkins_job: str) -> Optional[int]:
    if queue_url:
        parsed = urllib.parse.urlparse(queue_url)
        q_path = parsed.path.rstrip("/") + "/api/json"
        qdata = _jget(q_path, timeout=5.0)
        if qdata and isinstance(qdata.get("executable"), dict):
            num = qdata["executable"].get("number")
            if num:
                return int(num)
    job_info = _jget(f"/job/{urllib.parse.quote(jenkins_job)}/api/json?tree=lastBuild[number,building]", timeout=5.0)
    if job_info and isinstance(job_info.get("lastBuild"), dict):
        return int(job_info["lastBuild"].get("number") or 0) or None
    return None


def get_pipeline_stages_for_user(user: Dict[str, Any], advance_sim: bool = False) -> Dict[str, Any]:
    lock = get_item("DEPLOY_LOCK", "ACTIVE")
    if lock and lock.get("active") and _is_lock_expired_or_stale(lock):
        delete_item("DEPLOY_LOCK", "ACTIVE")
        lock = None

    if not lock or not lock.get("active"):
        # Return idle last build scoped by role (Owner/Admin -> global; User -> own last build)
        is_priv = user.get("role") in ("owner", "admin")
        lb = get_item("LAST_BUILD", "GLOBAL" if is_priv else f"USER#{user['username']}")
        if not lb and not is_priv:
            lb = None
        if lb:
            clean_lb = {k: v for k, v in lb.items() if k not in ("PK", "SK", "ttl")}
            clean_lb["stages"] = filter_stages_for_user(
                clean_lb.get("stages", []),
                user,
                clean_lb.get("triggered_by", ""),
                is_active_build=False,
            )
            return {"active": False, "build": clean_lb}
        return {"active": False, "build": None}

    build_owner = lock.get("triggered_by", "")
    is_priv = user.get("role") in ("owner", "admin")
    mask_owner = (not is_priv) and (build_owner != user.get("username"))

    if lock.get("mode") == "local_sim":
        elapsed = time.time() - float(lock.get("started_epoch") or time.time())
        if advance_sim:
            elapsed = max(elapsed, 3.0)
        status_str, stages = _build_local_sim_stages(lock.get("svn_url", ""), elapsed)
        if status_str in TERMINAL_STAGE_STATUSES:
            lock["active"] = False
            delete_item("DEPLOY_LOCK", "ACTIVE")
            _record_completed_build(lock, stages, status_str)
            _send_build_notification_email(lock, stages, status_str)
        else:
            _save_lock(lock)

        payload_build = {
            "pipeline_key": lock["pipeline_key"],
            "jenkins_job": lock["jenkins_job"],
            "label": lock["label"],
            "technology": lock.get("technology", ""),
            "build_number": None if mask_owner else lock.get("build_number"),
            "status": status_str,
            "triggered_by": "Hidden (Active Build)" if mask_owner else build_owner,
            "svn_url": lock["svn_url"],
            "started_at": lock["started_at"],
            "stages": filter_stages_for_user(stages, user, build_owner, is_active_build=True),
        }
        return {"active": status_str == "IN_PROGRESS", "build": payload_build}

    # Real Jenkins mode
    infra_map = get_infra_status_map()
    jenkins_infra = infra_map.get("jenkins", {})
    jenkins_stopped = jenkins_infra.get("raw") in ("stopped", "stopping", "terminated")

    jenkins_job = lock["jenkins_job"]
    bnum = int(lock.get("build_number") or 0)
    if not bnum:
        resolved = _resolve_queue_item(lock.get("queue_url", ""), jenkins_job)
        if resolved:
            bnum = resolved
            lock["build_number"] = bnum
            _save_lock(lock)

    build_info = _jget(f"/job/{urllib.parse.quote(jenkins_job)}/{bnum}/api/json", timeout=6.0) if bnum else None
    wf_info = _jget(f"/job/{urllib.parse.quote(jenkins_job)}/{bnum}/wfapi/describe", timeout=6.0) if bnum else None

    if build_info or wf_info:
        lock["last_jenkins_ok_epoch"] = time.time()
    elif jenkins_stopped or (time.time() - float(lock.get("last_jenkins_ok_epoch") or time.time())) > JENKINS_UNREACHABLE_ABORT_SECONDS:
        # Mid-deploy Jenkins infra crash / unreachable abort
        abort_stage = {
            "id": "infra-abort",
            "name": "Infrastructure Check",
            "status": "FAILED",
            "duration": _fmt_ms((time.time() - float(lock.get("started_epoch") or time.time())) * 1000),
            "duration_ms": 0,
            "log": (
                "Jenkins EC2 runner stopped mid-deployment or remained unreachable for >3 minutes. "
                "Aborted safely and released deployment lock."
            ),
        }
        delete_item("DEPLOY_LOCK", "ACTIVE")
        _record_completed_build(lock, [abort_stage], "FAILED")
        _send_build_notification_email(lock, [abort_stage], "FAILED")
        return {
            "active": False,
            "build": {
                "pipeline_key": lock["pipeline_key"],
                "jenkins_job": jenkins_job,
                "label": lock["label"],
                "build_number": None if mask_owner else bnum,
                "status": "FAILED",
                "triggered_by": "Hidden (Active Build)" if mask_owner else build_owner,
                "svn_url": lock["svn_url"],
                "started_at": lock["started_at"],
                "stages": filter_stages_for_user([abort_stage], user, build_owner, is_active_build=False),
            },
        }

    overall_status = _map_result((build_info or {}).get("result"), bool((build_info or {}).get("building", True)))
    raw_stages = (wf_info or {}).get("stages", [])
    cached = dict(lock.get("cached_stages") or {})
    console_cache: Dict[str, Optional[str]] = {}
    deadline = time.monotonic() + LOG_FETCH_BUDGET_SECONDS

    stages_out: List[Dict[str, Any]] = []
    for st in raw_stages:
        sid = str(st.get("id", ""))
        st_status = str(st.get("status", "IN_PROGRESS")).upper()
        cached_entry = cached.get(sid)
        if cached_entry and cached_entry.get("status") == st_status and "log" in cached_entry:
            log_text = cached_entry["log"]
        elif st_status in TERMINAL_STAGE_STATUSES and bnum:
            log_text = _fetch_stage_log_3_strategy(jenkins_job, bnum, st, console_cache, deadline)
            # Cache empty result too so completed stages with no logs aren't re-fetched on every poll
            cached[sid] = {"status": st_status, "log": log_text}
        else:
            log_text = ""

        stages_out.append({
            "id": sid,
            "name": st.get("name", f"Stage {sid}"),
            "status": st_status,
            "duration": _fmt_ms(st.get("durationMillis")),
            "duration_ms": int(st.get("durationMillis") or 0),
            "log": log_text,
        })

    lock["cached_stages"] = cached
    if overall_status in TERMINAL_STAGE_STATUSES and bnum:
        delete_item("DEPLOY_LOCK", "ACTIVE")
        _record_completed_build(lock, stages_out, overall_status)
        _send_build_notification_email(lock, stages_out, overall_status)
    else:
        _save_lock(lock)

    return {
        "active": overall_status == "IN_PROGRESS",
        "build": {
            "pipeline_key": lock["pipeline_key"],
            "jenkins_job": jenkins_job,
            "label": lock["label"],
            "technology": lock.get("technology", ""),
            "build_number": None if mask_owner else (bnum or None),
            "status": overall_status,
            "triggered_by": "Hidden (Active Build)" if mask_owner else build_owner,
            "svn_url": lock["svn_url"],
            "started_at": lock["started_at"],
            "stages": filter_stages_for_user(stages_out, user, build_owner, is_active_build=True),
        },
    }


def get_jenkins_dashboard_status(user: Dict[str, Any]) -> Dict[str, Any]:
    infra = get_infra_status_map(user)
    jobs = list_jobs_for_user(user)
    lock = get_deploy_lock()
    ext_busy = check_jenkins_global_busy()
    is_priv = user.get("role") in ("owner", "admin")

    lock_view = None
    if lock:
        same_user = lock.get("triggered_by") == user.get("username")
        lock_view = {
            "active": True,
            "pipeline_key": lock.get("pipeline_key"),
            "label": lock.get("label"),
            "jenkins_job": lock.get("jenkins_job"),
            "build_number": lock.get("build_number") if (is_priv or same_user) else None,
            "triggered_by": lock.get("triggered_by") if (is_priv or same_user) else "Another Engineer",
            "started_at": lock.get("started_at"),
            "svn_url": lock.get("svn_url") if (is_priv or same_user) else "[masked]",
        }
    elif ext_busy:
        lock_view = {
            "active": True,
            "external": True,
            "label": ext_busy["label"],
            "triggered_by": ext_busy["label"],
            "started_at": _now_iso(),
        }

    stages_state = get_pipeline_stages_for_user(user)
    return {
        "infra": infra,
        "jobs": jobs,
        "lock": lock_view,
        "external_busy": ext_busy,
        "active_build": stages_state.get("build") if stages_state.get("active") else None,
        "last_build": stages_state.get("build") if not stages_state.get("active") else None,
    }


# ═════════════════════════════════════════════════════════════════════════════
# BIDIRECTIONAL JENKINSFILE HMAC WEBHOOKS
# ═════════════════════════════════════════════════════════════════════════════

def _verify_checkin_secret(provided: str) -> None:
    expected = os.environ.get("PIPELINE_CHECKIN_SECRET", "")
    # Allow configurable local sandbox default ONLY if JENKINS_URL is unset and secret explicitly set or sandbox test default
    if not expected:
        if _jenkins_cfg()[0]:
            raise HTTPException(status_code=403, detail="PIPELINE_CHECKIN_SECRET is not configured")
        expected = "xenon-local-checkin-secret"
    if not provided or not hmac.compare_digest(provided, expected):
        raise HTTPException(status_code=403, detail="Invalid pipeline check-in secret")


def handle_pipeline_checkin(secret: str, pipeline_key: str = "", jenkins_job: str = "", build_number: int = 0) -> Dict[str, Any]:
    _verify_checkin_secret(secret)
    lock = get_deploy_lock()
    if lock and build_number and not lock.get("build_number"):
        lock["build_number"] = build_number
        _save_lock(lock)
    return {
        "authorized": True,
        "lock_active": bool(lock),
        "pipeline_key": (lock or {}).get("pipeline_key") or pipeline_key,
        "jenkins_job": (lock or {}).get("jenkins_job") or jenkins_job,
        "build_number": (lock or {}).get("build_number") or build_number,
        "checked_in_at": _now_iso(),
    }


def handle_pipeline_checkin_release(secret: str, pipeline_key: str = "", build_number: int = 0) -> Dict[str, Any]:
    _verify_checkin_secret(secret)
    lock = get_deploy_lock()
    delete_item("DEPLOY_LOCK", "ACTIVE")
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": "jenkins-webhook",
        "username": "jenkinsfile",
        "action": "PIPELINE_CHECKIN_RELEASE",
        "resource_id": (lock or {}).get("pipeline_key") or pipeline_key or "lock",
        "resource_type": "PIPELINE",
        "details": f"Jenkinsfile check-in released deploy lock (build #{build_number or (lock or {}).get('build_number', 0)})",
        "timestamp": _now_iso(),
        "ip_address": "jenkins-runner",
    })
    return {"released": True, "pipeline_key": pipeline_key or (lock or {}).get("pipeline_key", "")}


# ═════════════════════════════════════════════════════════════════════════════
# HISTORY & LOG VIEWER QUERIES (ROLE-GATED + 7D IST + MAX 5 LOGS)
# ═════════════════════════════════════════════════════════════════════════════

def _within_7d_ist(ts_raw: str) -> bool:
    if not ts_raw:
        return True
    try:
        dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        ts_ist = dt + IST_OFFSET
        cutoff = (datetime.now(timezone.utc) + IST_OFFSET - timedelta(days=LOG_RETENTION_DAYS)).replace(tzinfo=None)
        return ts_ist >= cutoff
    except Exception:
        return True


def get_pipeline_history_for_user(user: Dict[str, Any], pipeline_key: str) -> List[Dict[str, Any]]:
    is_priv = user.get("role") in ("owner", "admin")
    allowed = user.get("allowed_jobs", [])
    if not is_priv and "*" not in allowed and pipeline_key not in allowed:
        raise HTTPException(status_code=403, detail=f"You do not have access to pipeline '{pipeline_key}'")

    records = [
        r
        for r in get_build_history_records()
        if r.get("pipeline_key") == pipeline_key and _within_7d_ist(r.get("timestamp", ""))
    ]
    if not is_priv:
        records = [r for r in records if r.get("triggered_by") == user.get("username")]
    records.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
    return records[:KEEP_BUILD_LOGS_PER_PIPELINE]


def get_build_history_for_user(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    is_priv = user.get("role") in ("owner", "admin")
    records = [r for r in get_build_history_records() if _within_7d_ist(r.get("timestamp", ""))]
    if not is_priv:
        records = [r for r in records if r.get("triggered_by") == user.get("username")]
    records.sort(key=lambda r: r.get("timestamp", ""), reverse=True)
    return records


def get_build_logs_for_user(user: Dict[str, Any], entry_id: str) -> Dict[str, Any]:
    rec = get_build_log_entry(entry_id)
    if not rec:
        raise HTTPException(status_code=404, detail=f"Stored build logs not found for '{entry_id}' (note: max {KEEP_BUILD_LOGS_PER_PIPELINE} logs/pipeline retained)")

    is_priv = user.get("role") in ("owner", "admin") or has_permission(user, "pipelines.view_all_logs")
    if not is_priv:
        if rec.get("triggered_by") != user.get("username"):
            raise HTTPException(status_code=403, detail="You can only inspect logs from your own failed deployments")
        if str(rec.get("status", "")).upper() == "SUCCESS":
            raise HTTPException(status_code=403, detail="Stage logs for successful builds are restricted to Admin/Owner")

    filtered_stages = filter_stages_for_user(
        rec.get("stages", []),
        user,
        rec.get("triggered_by", ""),
        is_active_build=False,
    )
    return {**rec, "stages": filtered_stages}


def get_email_logs(limit: int = 25) -> List[Dict[str, Any]]:
    records = query_pk("EMAIL_LOG", reverse=True, limit=max(1, min(100, limit)))
    cleaned = []
    for r in records:
        cleaned.append({k: v for k, v in r.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK", "ttl")})
    cleaned.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return cleaned


def get_jenkinsfile_webhook_snippet(base_url: str = "") -> Dict[str, Any]:
    api_base = (base_url or "https://xenon.example.org").rstrip("/")
    configured = bool(os.environ.get("PIPELINE_CHECKIN_SECRET", ""))
    sample_secret = "${XENON_CHECKIN_SECRET}" if configured else "xenon-local-checkin-secret"
    groovy = f"""// Xenon Bidirectional Jenkinsfile Lock Integration
stage('Xenon Lock Check-In') {{
  steps {{
    sh '''
      curl -fsS -X POST "{api_base}/api/pipelines/jenkins/checkin" \\
        -H "Content-Type: application/json" \\
        -d '{{"secret":"{sample_secret}","pipeline_key":"'"$JOB_BASE_NAME"'","build_number":'"$BUILD_NUMBER"'}}'
    '''
  }}
}}

post {{
  always {{
    sh '''
      curl -fsS -X POST "{api_base}/api/pipelines/jenkins/checkin-release" \\
        -H "Content-Type: application/json" \\
        -d '{{"secret":"{sample_secret}","pipeline_key":"'"$JOB_BASE_NAME"'","build_number":'"$BUILD_NUMBER"'}}'
    '''
  }}
}}"""
    return {
        "checkin_url": f"{api_base}/api/pipelines/jenkins/checkin",
        "release_url": f"{api_base}/api/pipelines/jenkins/checkin-release",
        "secret_configured_in_env": configured,
        "local_sandbox_default_secret": None if configured else "xenon-local-checkin-secret",
        "groovy_snippet": groovy,
    }
