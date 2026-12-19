"""
Xenon Owner Portal Router (`/api/owner/*`)
==========================================
Strictly restricted to users with `role == "owner"` via `require_owner`.
Both `admin` and `user` accounts receive HTTP 403 Forbidden on every route.

Capabilities:
  - Create, inspect, edit, rename (in-place without account duplication), and delete users
  - Assign role (`owner`, `admin`, `user`), technology (`java`, `dotnet`, `both`/``),
    `allowed_jobs` (pipelines), `assigned_servers`, SES notification `emails`, and
    granular 16-key permission overrides
  - Prevent accidental self-deletion or demoting/deleting the final active owner
  - Force-revoke live user sessions immediately (`_revoke_user_sessions`)
  - Inspect 7-day IST rolling Audit Log & manually trigger Saturday archive rotation
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from middleware.auth_middleware import require_owner
from models.schemas import CreateUserRequest, UpdateUserRequest
from services.auth_service import (
    DEFAULT_PERMISSIONS_BY_ROLE,
    PERMISSIONS_CATALOG,
    extract_client_ip,
    get_active_session_claim,
    hash_password,
    resolve_user_permissions,
    revoke_user_sessions,
)
from services.dynamo_service import (
    IST_OFFSET,
    LOG_RETENTION_DAYS,
    get_dynamodb_storage_stats,
    maybe_rotate_logs,
)
from services.s3_service import (
    create_user,
    delete_user_record,
    get_all_activity,
    get_all_servers,
    get_all_users,
    get_user_by_id,
    get_user_by_username,
    load_jenkins_jobs,
    log_activity,
    rename_user_in_place,
    update_user,
)

router = APIRouter(prefix="/api/owner", tags=["owner-portal"])


def _now_str() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_user(u: dict) -> dict:
    safe = {k: v for k, v in u.items() if k != "password_hash"}
    role = (safe.get("role") or "user").lower()
    safe["role"] = role
    safe["permissions"] = resolve_user_permissions(safe)
    safe.setdefault("assigned_servers", [])
    safe.setdefault("allowed_jobs", ["*"] if role in ("owner", "admin") else [])
    safe.setdefault("technology", "")
    safe.setdefault("emails", [safe["email"]] if safe.get("email") else [])
    claim = get_active_session_claim(safe["username"])
    safe["active_session"] = (
        {"ip": claim.get("ip", ""), "iat": claim.get("iat"), "jti": claim.get("jti", "")}
        if claim
        else None
    )
    return safe


def _count_active_owners(exclude_user_id: Optional[str] = None) -> int:
    return sum(
        1
        for u in get_all_users()
        if u.get("role") == "owner" and u.get("is_active", True) and u.get("id") != exclude_user_id
    )


@router.get("/permissions-catalog")
async def owner_permissions_catalog(current_user: dict = Depends(require_owner)):
    return {
        "catalog": PERMISSIONS_CATALOG,
        "role_defaults": DEFAULT_PERMISSIONS_BY_ROLE,
        "technologies": [
            {"value": "", "label": "All Technologies (Java & .NET)"},
            {"value": "java", "label": "Java Only"},
            {"value": "dotnet", "label": ".NET Only"},
        ],
    }


@router.get("/overview")
async def owner_overview(current_user: dict = Depends(require_owner)):
    users = get_all_users()
    servers = [s for s in get_all_servers() if s.get("is_active", True)]
    jobs = load_jenkins_jobs()
    storage = get_dynamodb_storage_stats()

    active_sessions = sum(1 for u in users if get_active_session_claim(u["username"]) is not None)
    role_counts = {
        "owner": sum(1 for u in users if u.get("role") == "owner"),
        "admin": sum(1 for u in users if u.get("role") == "admin"),
        "user": sum(1 for u in users if u.get("role") == "user"),
    }

    return {
        "owner": _safe_user(current_user),
        "total_users": len(users),
        "active_users": sum(1 for u in users if u.get("is_active", True)),
        "active_sessions": active_sessions,
        "role_counts": role_counts,
        "servers_count": len(servers),
        "jenkins_jobs_count": len(jobs),
        "dynamodb": storage,
    }


@router.get("/users")
async def owner_list_users(current_user: dict = Depends(require_owner)):
    return [_safe_user(u) for u in get_all_users()]


@router.post("/users")
async def owner_create_user(
    body: CreateUserRequest,
    request: Request,
    current_user: dict = Depends(require_owner),
):
    uname = body.username.strip()
    if get_user_by_username(uname):
        raise HTTPException(status_code=400, detail=f"Username '{uname}' already exists")

    role_val = body.role.value if hasattr(body.role, "value") else str(body.role).lower()
    if role_val not in ("owner", "admin", "user"):
        raise HTTPException(status_code=400, detail="Role must be owner, admin, or user")

    tech = (body.technology or "").strip().lower()
    if tech not in ("", "java", "dotnet"):
        raise HTTPException(status_code=400, detail="Technology must be '', 'java', or 'dotnet'")

    emails = [e.strip() for e in (body.emails if body.emails is not None else [body.email]) if e and e.strip()]
    perms = resolve_user_permissions({"role": role_val, "permissions": body.permissions or {}})

    default_titles = {
        "owner": "Platform Owner · Principal SRE",
        "admin": "Staff DevOps",
        "user": "Platform Engineer",
    }
    new_user = {
        "id": f"usr-{uuid.uuid4().hex[:10]}",
        "username": uname,
        "display_name": (body.display_name or uname).strip(),
        "title": (body.title or default_titles[role_val]).strip(),
        "email": emails[0] if emails else body.email,
        "emails": emails or [body.email],
        "password_hash": hash_password(body.password),
        "role": role_val,
        "technology": tech,
        "allowed_jobs": list(body.allowed_jobs) if body.allowed_jobs else (["*"] if role_val in ("owner", "admin") else []),
        "assigned_servers": list(body.assigned_servers),
        "permissions": perms,
        "created_at": _now_str(),
        "is_active": True,
    }
    created = create_user(new_user)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "OWNER_CREATE_USER",
        "resource_id": created["id"],
        "resource_type": "OWNER_PORTAL",
        "details": f"Created user '{uname}' (role={role_val}, tech={tech or 'all'}, jobs={len(created['allowed_jobs'])})",
        "timestamp": _now_str(),
        "ip_address": extract_client_ip(request),
    })
    return _safe_user(created)


@router.put("/users/{user_id}")
async def owner_update_user(
    user_id: str,
    body: UpdateUserRequest,
    request: Request,
    current_user: dict = Depends(require_owner),
):
    target = get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    old_username = target["username"]
    old_role = target.get("role", "user")

    new_role = body.role.value if body.role is not None and hasattr(body.role, "value") else (
        str(body.role).lower() if body.role is not None else old_role
    )
    if new_role not in ("owner", "admin", "user"):
        raise HTTPException(status_code=400, detail="Role must be owner, admin, or user")

    # Last-owner safety guard
    if old_role == "owner":
        demoting = new_role != "owner"
        deactivating = body.is_active is False
        if (demoting or deactivating) and _count_active_owners(exclude_user_id=user_id) == 0:
            raise HTTPException(status_code=400, detail="Cannot demote or deactivate the last active Owner")

    updates = {}
    if body.email is not None:
        updates["email"] = body.email.strip()
        if body.emails is None:
            updates["emails"] = [body.email.strip()]
    if body.emails is not None:
        clean_emails = [e.strip() for e in body.emails if e and e.strip()]
        updates["emails"] = clean_emails
        if clean_emails:
            updates["email"] = clean_emails[0]
    if body.role is not None:
        updates["role"] = new_role
    if body.is_active is not None:
        updates["is_active"] = bool(body.is_active)
    if body.password:
        updates["password_hash"] = hash_password(body.password)
    if body.technology is not None:
        tech = body.technology.strip().lower()
        if tech not in ("", "java", "dotnet"):
            raise HTTPException(status_code=400, detail="Technology must be '', 'java', or 'dotnet'")
        updates["technology"] = tech
    if body.allowed_jobs is not None:
        updates["allowed_jobs"] = list(body.allowed_jobs)
    if body.assigned_servers is not None:
        updates["assigned_servers"] = list(body.assigned_servers)
    if body.display_name is not None:
        updates["display_name"] = body.display_name.strip()
    if body.title is not None:
        updates["title"] = body.title.strip()
    if body.permissions is not None or body.role is not None:
        merged_perms_src = {
            "role": updates.get("role", old_role),
            "permissions": body.permissions if body.permissions is not None else target.get("permissions", {}),
        }
        # Preserve role defaults when role changes without explicit permissions override
        if body.role is not None and body.permissions is None:
            merged_perms_src["permissions"] = {}
        updates["permissions"] = resolve_user_permissions(merged_perms_src)

    # In-place username rename (revokes old sessions cleanly and avoids orphan account)
    renamed_to = None
    if body.new_username is not None and body.new_username.strip() != old_username:
        candidate = body.new_username.strip()
        if len(candidate) < 2:
            raise HTTPException(status_code=400, detail="Username must be at least 2 characters")
        existing_other = get_user_by_username(candidate)
        if existing_other and existing_other["id"] != user_id:
            raise HTTPException(status_code=400, detail=f"Username '{candidate}' already exists")
        updated = rename_user_in_place(user_id, candidate, updates)
        renamed_to = candidate
    else:
        updated = update_user(user_id, updates)

    if not updated:
        raise HTTPException(status_code=404, detail="User update failed")

    # Revoke live sessions when security-sensitive attributes change
    if any(k in updates for k in ("role", "password_hash", "is_active", "permissions", "allowed_jobs", "assigned_servers", "technology")) or renamed_to:
        revoke_user_sessions(old_username)
        if renamed_to:
            revoke_user_sessions(renamed_to)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "OWNER_UPDATE_USER",
        "resource_id": user_id,
        "resource_type": "OWNER_PORTAL",
        "details": (
            f"Updated user '{old_username}'"
            + (f" -> renamed to '{renamed_to}'" if renamed_to else "")
            + f" fields={list(updates.keys())}"
        ),
        "timestamp": _now_str(),
        "ip_address": extract_client_ip(request),
    })
    return _safe_user(updated)


@router.delete("/users/{user_id}")
async def owner_delete_user(
    user_id: str,
    request: Request,
    current_user: dict = Depends(require_owner),
):
    target = get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    if target["id"] == current_user["id"]:
        raise HTTPException(status_code=400, detail="Cannot delete your own active Owner account")
    if target.get("role") == "owner" and _count_active_owners(exclude_user_id=user_id) == 0:
        raise HTTPException(status_code=400, detail="Cannot delete the last remaining Owner account")

    deleted = delete_user_record(user_id)
    if deleted:
        revoke_user_sessions(deleted["username"])

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "OWNER_DELETE_USER",
        "resource_id": user_id,
        "resource_type": "OWNER_PORTAL",
        "details": f"Deleted user '{target['username']}' ({target.get('role')}) and revoked all sessions",
        "timestamp": _now_str(),
        "ip_address": extract_client_ip(request),
    })
    return {"message": f"User '{target['username']}' permanently deleted"}


@router.post("/users/{user_id}/revoke-session")
async def owner_revoke_user_session(
    user_id: str,
    request: Request,
    current_user: dict = Depends(require_owner),
):
    target = get_user_by_id(user_id)
    if not target:
        raise HTTPException(status_code=404, detail="User not found")
    ts = revoke_user_sessions(target["username"])

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "OWNER_REVOKE_SESSION",
        "resource_id": user_id,
        "resource_type": "OWNER_PORTAL",
        "details": f"Revoked all active sessions for '{target['username']}'",
        "timestamp": _now_str(),
        "ip_address": extract_client_ip(request),
    })
    return {"message": f"All sessions revoked for {target['username']}", "revoked_at": ts}


@router.get("/audit")
async def owner_audit_log(
    q: Optional[str] = Query(default=None),
    action: Optional[str] = Query(default=None),
    limit: int = Query(default=150, ge=1, le=500),
    current_user: dict = Depends(require_owner),
):
    """Return 7-day IST rolling window audit events (matches retention policy)."""
    now_ist = datetime.now(timezone.utc) + IST_OFFSET
    cutoff_ist = (now_ist - timedelta(days=LOG_RETENTION_DAYS)).replace(tzinfo=None)

    rows = get_all_activity()
    windowed = []
    for r in rows:
        ts_raw = r.get("timestamp", "")
        try:
            dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            ts_ist = dt + IST_OFFSET
            if ts_ist >= cutoff_ist:
                windowed.append(r)
        except Exception:
            windowed.append(r)

    if action and action.upper() != "ALL":
        act_up = action.upper()
        windowed = [r for r in windowed if act_up in str(r.get("action", "")).upper()]
    if q:
        needle = q.strip().lower()
        windowed = [
            r for r in windowed
            if needle in str(r.get("username", "")).lower()
            or needle in str(r.get("action", "")).lower()
            or needle in str(r.get("details", "")).lower()
            or needle in str(r.get("detail", "")).lower()
            or needle in str(r.get("ip_address", "")).lower()
        ]

    windowed.sort(key=lambda x: x.get("timestamp", ""), reverse=True)
    return {
        "retention_days": LOG_RETENTION_DAYS,
        "total_in_window": len(windowed),
        "events": windowed[:limit],
    }


@router.post("/audit/rotate")
async def owner_rotate_logs_now(
    request: Request,
    current_user: dict = Depends(require_owner),
):
    res = maybe_rotate_logs(force=True)
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "OWNER_ROTATE_LOGS",
        "resource_id": "log-rotation",
        "resource_type": "OWNER_PORTAL",
        "details": f"Triggered log rotation: audit={res.get('audit_archived', 0)}, history={res.get('history_archived', 0)}",
        "timestamp": _now_str(),
        "ip_address": extract_client_ip(request),
    })
    return res


# ─── Super Admin / Owner-Only Mail Configuration ─────────────────────────────

from pydantic import BaseModel as _BaseModel
from typing import Dict as _Dict, List as _List
from services.mail_service import (
    get_mail_config,
    list_mail_logs,
    save_mail_config,
    send_notification_email,
)


class MailConfigRequest(_BaseModel):
    enabled: Optional[bool] = None
    provider: Optional[str] = None
    sender_email: Optional[str] = None
    reply_to: Optional[str] = None
    smtp_host: Optional[str] = None
    smtp_port: Optional[int] = None
    smtp_use_tls: Optional[bool] = None
    smtp_user: Optional[str] = None
    smtp_password: Optional[str] = None
    recipients: Optional[_List[str]] = None
    team_emails: Optional[_Dict[str, _List[str]]] = None
    events: Optional[_Dict[str, bool]] = None


class TestMailRequest(_BaseModel):
    subject: str = "[Xenon] Super Admin Mail Configuration Test"
    recipient: Optional[str] = None


@router.get("/mail-config")
async def owner_get_mail_config(current_user: dict = Depends(require_owner)):
    return {
        "config": get_mail_config(mask_secrets=True),
        "recent_logs": list_mail_logs(limit=25),
    }


@router.put("/mail-config")
async def owner_update_mail_config(
    body: MailConfigRequest,
    request: Request,
    current_user: dict = Depends(require_owner),
):
    updated = save_mail_config(body.model_dump(exclude_none=True), updated_by=current_user["username"])
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "OWNER_UPDATE_MAIL_CONFIG",
        "resource_id": "mail-config",
        "resource_type": "OWNER_PORTAL",
        "details": f"Updated portal mail config (provider={updated.get('provider')}, recipients={len(updated.get('recipients', []))})",
        "timestamp": _now_str(),
        "ip_address": extract_client_ip(request),
    })
    return {"config": updated}


@router.post("/mail-config/test")
async def owner_test_mail_config(
    body: TestMailRequest,
    current_user: dict = Depends(require_owner),
):
    extras = [body.recipient.strip()] if body.recipient and body.recipient.strip() else None
    res = send_notification_email(
        "build_completed",
        body.subject,
        f"This is a test notification triggered from the Xenon Owner Portal by {current_user['username']} at {_now_str()}.\n\nIf you received this, portal mail alerts for CodeCommit approvals, DB gates, and builds are configured properly.",
        extra_recipients=extras,
        force=True,
    )
    return res


@router.get("/mail-logs")
async def owner_get_mail_logs(
    limit: int = Query(default=40, ge=1, le=200),
    current_user: dict = Depends(require_owner),
):
    return {"logs": list_mail_logs(limit=limit)}

