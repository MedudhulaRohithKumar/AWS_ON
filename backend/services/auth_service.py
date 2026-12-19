"""
Xenon Hardened Authentication & Granular RBAC Service
======================================================
Implements every security guarantee from the Xenon control plane spec:
  - PBKDF2-HMAC-SHA256 (260,000 iterations, stdlib only) with legacy auto-upgrade
  - Pure-stdlib HS256 JWT with float sub-second `iat` (avoids same-second
    revocation collisions immediately following password/username changes)
  - Per-token JTI revocation & per-user float-timestamp revocation in DynamoDB
  - Atomic single-session claim (`409 session_conflict` unless `force=True`)
  - Sliding session refresh past 50% lifetime WITHOUT revoking old `jti`
    (prevents parallel in-flight browser polling/action race logouts)
  - Granular 16-key permission matrix + role hierarchy (`owner` > `admin` > `user`)
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

try:
    import bcrypt  # type: ignore
except ImportError:
    bcrypt = None

from services.dynamo_service import delete_item, get_item, put_item

JWT_SECRET = os.environ.get("JWT_SECRET", "change-this-secret-key-in-prod-xenon")
JWT_ALGORITHM = "HS256"
PBKDF2_ITERATIONS = 260_000
SESSION_TIMEOUT_MINUTES = int(os.environ.get("SESSION_TIMEOUT_MINUTES", "20"))
SESSION_TTL_SECONDS = (SESSION_TIMEOUT_MINUTES + 15) * 60


# ─── Granular Permissions Catalog (16 keys across 7 groups) ───────────────────

PERMISSIONS_CATALOG: List[Dict[str, str]] = [
    {"key": "servers.view", "group": "Servers & Infra", "label": "View assigned servers & telemetry"},
    {"key": "servers.control", "group": "Servers & Infra", "label": "Start, stop, reboot & extend TTL"},
    {"key": "servers.manage_infra", "group": "Servers & Infra", "label": "Add, edit & remove custom EC2/RDS infra"},
    {"key": "pipelines.view", "group": "CI/CD & Jenkins", "label": "View pipeline status & stage progress"},
    {"key": "pipelines.deploy", "group": "CI/CD & Jenkins", "label": "Trigger Jenkins builds & canary actions"},
    {"key": "pipelines.manage", "group": "CI/CD & Jenkins", "label": "Manage pipeline catalog & release deploy lock"},
    {"key": "pipelines.view_all_logs", "group": "CI/CD & Jenkins", "label": "Inspect full logs across all build stages"},
    {"key": "workflows.view", "group": "Team Workflows", "label": "View cross-team workflow board & build tickets"},
    {"key": "workflows.manage", "group": "Team Workflows", "label": "Create tickets, post team updates & run DB/build gates"},
    {"key": "traffic.view", "group": "WAF & CloudFront", "label": "Inspect WAF rules, CAPTCHA/challenges & CloudFront traffic"},
    {"key": "codecommit.view", "group": "CodeCommit & Releases", "label": "View repos & raise merge requests (no AWS console needed)"},
    {"key": "codecommit.approve", "group": "CodeCommit & Releases", "label": "Approve merge requests & trigger AWS CodePipeline"},
    {"key": "ai_doctor.view", "group": "AI Log Doctor", "label": "Inspect AI RCA & chat diagnostics"},
    {"key": "ai_doctor.remediate", "group": "AI Log Doctor", "label": "Apply auto-remedies, PR rollbacks & escalate"},
    {"key": "logs.view", "group": "Logs & ELK", "label": "Query logs & open application ELK dashboards"},
    {"key": "logs.manage", "group": "Logs & ELK", "label": "Manage ELK URLs, ingest simulated logs & clear buffer"},
    {"key": "metrics.cost", "group": "FinOps & AWS Cost", "label": "View CloudWatch, Cost Explorer & DynamoDB usage"},
    {"key": "settings.manage", "group": "Workspace", "label": "Configure integrations, API keys & preferences"},
    {"key": "owner.portal", "group": "Owner Control", "label": "Full Owner Portal: users, RBAC, mail config, audit & sessions"},
]

ALL_PERMISSION_KEYS = [p["key"] for p in PERMISSIONS_CATALOG]

DEFAULT_PERMISSIONS_BY_ROLE: Dict[str, Dict[str, bool]] = {
    "owner": {k: True for k in ALL_PERMISSION_KEYS},
    "admin": {
        "servers.view": True,
        "servers.control": True,
        "servers.manage_infra": True,
        "pipelines.view": True,
        "pipelines.deploy": True,
        "pipelines.manage": True,
        "pipelines.view_all_logs": True,
        "workflows.view": True,
        "workflows.manage": True,
        "traffic.view": True,
        "codecommit.view": True,
        "codecommit.approve": True,
        "ai_doctor.view": True,
        "ai_doctor.remediate": True,
        "logs.view": True,
        "logs.manage": True,
        "metrics.cost": True,
        "settings.manage": True,
        "owner.portal": False,
    },
    "user": {
        "servers.view": True,
        "servers.control": True,
        "servers.manage_infra": False,
        "pipelines.view": True,
        "pipelines.deploy": True,
        "pipelines.manage": False,
        "pipelines.view_all_logs": False,
        "workflows.view": True,
        "workflows.manage": True,
        "traffic.view": True,
        "codecommit.view": True,
        "codecommit.approve": False,
        "ai_doctor.view": True,
        "ai_doctor.remediate": True,
        "logs.view": True,
        "logs.manage": False,
        "metrics.cost": True,
        "settings.manage": False,
        "owner.portal": False,
    },
}


def resolve_user_permissions(user: Dict[str, Any]) -> Dict[str, bool]:
    role = (user.get("role") or "user").lower()
    if role == "owner":
        return {k: True for k in ALL_PERMISSION_KEYS}
    base = dict(DEFAULT_PERMISSIONS_BY_ROLE.get(role, DEFAULT_PERMISSIONS_BY_ROLE["user"]))
    explicit = user.get("permissions")
    if isinstance(explicit, dict):
        for k in ALL_PERMISSION_KEYS:
            if k in explicit and k != "owner.portal":
                base[k] = bool(explicit[k])
    base["owner.portal"] = False
    return base


def has_permission(user: Optional[Dict[str, Any]], perm_key: str) -> bool:
    if not user:
        return False
    role = (user.get("role") or "user").lower()
    if role == "owner":
        return True
    if perm_key == "owner.portal":
        return False
    return bool(resolve_user_permissions(user).get(perm_key, False))


# ─── Client IP Extraction (CloudFront / ALB / Nginx) ──────────────────────────

def extract_client_ip(request_or_headers: Any) -> str:
    """
    Prefer CloudFront-Viewer-Address (real client IP before Edge) ->
    X-Forwarded-For -> X-Real-IP -> socket peer host.
    """
    headers = getattr(request_or_headers, "headers", request_or_headers) or {}
    # Case-insensitive lookup
    lower_map = {str(k).lower(): str(v) for k, v in dict(headers).items()}

    cf_addr = lower_map.get("cloudfront-viewer-address", "").strip()
    if cf_addr:
        # Format may be IPv4:port or [IPv6]:port
        if cf_addr.startswith("["):
            host_part = cf_addr.split("]")[0].lstrip("[")
            if host_part:
                return host_part
        elif cf_addr.count(":") == 1:
            return cf_addr.split(":")[0].strip()
        return cf_addr

    xff = lower_map.get("x-forwarded-for", "").strip()
    if xff:
        return xff.split(",")[0].strip()

    x_real = lower_map.get("x-real-ip", "").strip()
    if x_real:
        return x_real

    client = getattr(request_or_headers, "client", None)
    if client and getattr(client, "host", None):
        return str(client.host)
    return "unknown"


# ─── Password Hashing (PBKDF2-HMAC-SHA256, 260k iterations) ───────────────────

def _b64url_encode(data: bytes) -> str:
    return base64_urlsafe_b64encode(data)


def base64_urlsafe_b64encode(data: bytes) -> str:
    import base64
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    import base64
    pad = (4 - len(s) % 4) % 4
    return base64.urlsafe_b64decode(s + "=" * pad)


def hash_password(plain: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2:sha256:{PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def verify_password(plain: str, stored: str) -> bool:
    if not plain or not stored:
        return False
    try:
        # Standard Xenon / Lambda format: pbkdf2:sha256:260000$<salt_hex>$<hash_hex>
        if stored.startswith("pbkdf2:"):
            _, algo, rest = stored.split(":", 2)
            iters_s, salt_hex, hash_hex = rest.split("$")
            salt = bytes.fromhex(salt_hex)
            dk = hashlib.pbkdf2_hmac(algo, plain.encode("utf-8"), salt, int(iters_s))
            return hmac.compare_digest(dk.hex(), hash_hex)
        # Previous OpsPulse format: pbkdf2_sha256$<iters>$<salt>$<b64>
        if stored.startswith("pbkdf2_sha256$"):
            parts = stored.split("$")
            if len(parts) != 4:
                return False
            _, iter_str, salt, expected = parts
            dk = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt.encode("utf-8"), int(iter_str))
            return hmac.compare_digest(base64_urlsafe_b64encode(dk), expected)
        # Optional bcrypt format
        if bcrypt is not None and stored.startswith("$2"):
            return bcrypt.checkpw(plain.encode("utf-8"), stored.encode("utf-8"))
        # Legacy plain-text format — accepted so caller can immediately auto-upgrade
        return hmac.compare_digest(plain, stored)
    except Exception:
        return False


def password_needs_upgrade(stored: str) -> bool:
    return not (stored or "").startswith(f"pbkdf2:sha256:{PBKDF2_ITERATIONS}$")


# ─── Pure-Stdlib HS256 JWT (Float Sub-Second `iat`) ──────────────────────────

def jwt_create(
    username: str,
    role: str,
    ip: str = "",
    *,
    user_id: Optional[str] = None,
    timeout_minutes: int = SESSION_TIMEOUT_MINUTES,
) -> str:
    header = base64_urlsafe_b64encode(json.dumps({"alg": JWT_ALGORITHM, "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    # Deliberately float precision so immediate post-rename / post-password-change logins do NOT collide with int(ts)
    now = datetime.now(timezone.utc).timestamp()
    claims: Dict[str, Any] = {
        "sub": username,
        "username": username,
        "uid": user_id or username,
        "role": role,
        "ip": ip,
        "iat": now,
        "exp": now + timeout_minutes * 60,
        "jti": str(uuid.uuid4())[:12],
    }
    payload_b64 = base64_urlsafe_b64encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    sig_input = f"{header}.{payload_b64}".encode("ascii")
    sig = hmac.new(JWT_SECRET.encode("utf-8"), sig_input, hashlib.sha256).digest()
    return f"{header}.{payload_b64}.{base64_urlsafe_b64encode(sig)}"


def create_access_token(user_data: Dict[str, Any], ip: str = "") -> str:
    return jwt_create(
        user_data["username"],
        user_data.get("role", "user"),
        ip,
        user_id=user_data.get("id"),
    )


def jwt_verify(token: str, allow_expired: bool = False) -> Optional[Dict[str, Any]]:
    if not token:
        return None
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None
        header_b, payload_b, sig_b = parts
        header = json.loads(_b64url_decode(header_b).decode("utf-8"))
        if header.get("alg") != JWT_ALGORITHM:
            return None
        sig_input = f"{header_b}.{payload_b}".encode("ascii")
        expected = hmac.new(JWT_SECRET.encode("utf-8"), sig_input, hashlib.sha256).digest()
        if not hmac.compare_digest(_b64url_decode(sig_b), expected):
            return None
        payload = json.loads(_b64url_decode(payload_b).decode("utf-8"))
        if not allow_expired:
            exp = payload.get("exp")
            if exp is None or float(exp) < datetime.now(timezone.utc).timestamp():
                return None
        return payload
    except Exception:
        return None


# ─── Revocation & Single-Session Claims (DynamoDB-Backed with Auto-TTL) ───────

def revoke_token(jti: str) -> None:
    if not jti:
        return
    now = int(time.time())
    put_item(
        "REVOKED_TOKENS",
        f"JTI#{jti}",
        {"jti": jti, "revoked_at": now},
        ttl_epoch=now + SESSION_TTL_SECONDS,
    )


def is_token_revoked(jti: str) -> bool:
    if not jti:
        return False
    return get_item("REVOKED_TOKENS", f"JTI#{jti}") is not None


def revoke_user_sessions(username: str) -> float:
    """
    Record a sub-second float revocation watermark so every earlier token for `username`
    becomes immediately invalid, while a brand-new token issued in the same second stays valid.
    """
    ts = datetime.now(timezone.utc).timestamp()
    put_item(
        "USER_REVOCATIONS",
        f"USER#{username}",
        {"username": username, "revoked_at": ts},
        ttl_epoch=int(ts) + SESSION_TTL_SECONDS,
    )
    clear_session_claim(username)
    return ts


def get_user_revoked_at(username: str) -> float:
    rec = get_item("USER_REVOCATIONS", f"USER#{username}")
    if not rec:
        return 0.0
    try:
        return float(rec.get("revoked_at", 0.0))
    except (TypeError, ValueError):
        return 0.0


def _session_claim_is_live(rec: Optional[Dict[str, Any]]) -> bool:
    if not rec:
        return False
    now_ts = datetime.now(timezone.utc).timestamp()
    iat = float(rec.get("iat", 0.0))
    if now_ts - iat > SESSION_TIMEOUT_MINUTES * 60:
        return False
    jti = rec.get("jti", "")
    if jti and is_token_revoked(jti):
        return False
    revoked_at = get_user_revoked_at(rec.get("username", ""))
    if revoked_at and iat < revoked_at:
        return False
    return True


def get_active_session_claim(username: str) -> Optional[Dict[str, Any]]:
    rec = get_item("SESSION_CLAIMS", f"USER#{username}")
    return rec if _session_claim_is_live(rec) else None


def try_claim_session(username: str, jti: str, iat: float, ip: str = "") -> Tuple[bool, Optional[Dict[str, Any]]]:
    """
    Atomically claim active session for `username`.
    Returns (claimed: bool, existing_live_claim_or_None).
    """
    ttl_epoch = int(time.time()) + SESSION_TTL_SECONDS
    payload = {"username": username, "jti": jti, "iat": float(iat), "ip": ip}

    # Try strict conditional insert first
    ok = put_item(
        "SESSION_CLAIMS",
        f"USER#{username}",
        payload,
        ttl_epoch=ttl_epoch,
        if_not_exists=True,
    )
    if ok:
        return True, None

    existing = get_item("SESSION_CLAIMS", f"USER#{username}")
    if not _session_claim_is_live(existing):
        put_item("SESSION_CLAIMS", f"USER#{username}", payload, ttl_epoch=ttl_epoch)
        return True, None
    return False, existing


def force_claim_session(username: str, new_jti: str, new_iat: float, ip: str = "") -> Optional[str]:
    """Revoke ONLY the displaced old `jti` (preserving sub-second float semantics) and claim new session."""
    existing = get_item("SESSION_CLAIMS", f"USER#{username}")
    old_jti = existing.get("jti") if existing else None
    if old_jti:
        revoke_token(old_jti)
    put_item(
        "SESSION_CLAIMS",
        f"USER#{username}",
        {"username": username, "jti": new_jti, "iat": float(new_iat), "ip": ip},
        ttl_epoch=int(time.time()) + SESSION_TTL_SECONDS,
    )
    return old_jti


def update_session_claim(username: str, jti: str, iat: float, ip: str = "") -> None:
    put_item(
        "SESSION_CLAIMS",
        f"USER#{username}",
        {"username": username, "jti": jti, "iat": float(iat), "ip": ip},
        ttl_epoch=int(time.time()) + SESSION_TTL_SECONDS,
    )


def clear_session_claim(username: str) -> None:
    delete_item("SESSION_CLAIMS", f"USER#{username}")


# ─── Token Validation & Sliding Refresh ───────────────────────────────────────

def validate_token(token: str) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Returns (payload, reason):
      - (claims, None)      -> valid
      - (None, 'expired')   -> signature OK, own exp elapsed (true idle/timeout)
      - (None, 'revoked')   -> explicitly revoked (force-login elsewhere, logout, or admin/owner edit)
      - (None, 'invalid')   -> malformed or invalid HMAC signature
    """
    payload = jwt_verify(token)
    if not payload:
        expired_payload = jwt_verify(token, allow_expired=True)
        return None, ("expired" if expired_payload else "invalid")
    if is_token_revoked(payload.get("jti", "")):
        return None, "revoked"
    username = payload.get("sub", "")
    revoked_at = get_user_revoked_at(username)
    if revoked_at and float(payload.get("iat", 0.0)) < revoked_at:
        return None, "revoked"
    return payload, None


def decode_token(token: str) -> Optional[Dict[str, Any]]:
    payload, _ = validate_token(token)
    return payload


def maybe_refresh_token(session: Dict[str, Any], ip: str = "") -> Optional[str]:
    """
    Once a session passes 50% of SESSION_TIMEOUT_MINUTES, mint a fresh JWT on a real
    user action (NOT background status polling). Deliberately does NOT revoke old `jti`
    to prevent parallel in-flight request race logouts.
    """
    now = datetime.now(timezone.utc).timestamp()
    iat = float(session.get("iat", now))
    if (now - iat) < (SESSION_TIMEOUT_MINUTES * 60) / 2.0:
        return None

    new_token = jwt_create(
        session["sub"],
        session.get("role", "user"),
        ip,
        user_id=session.get("uid"),
    )
    new_claims = jwt_verify(new_token)
    if new_claims:
        update_session_claim(session["sub"], new_claims["jti"], new_claims["iat"], ip)
    return new_token
