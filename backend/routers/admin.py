import csv
from datetime import datetime, timezone
import io
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response

from middleware.auth_middleware import require_admin
from models.schemas import AddServerRequest, CreateUserRequest, UpdateUserRequest
from services.auth_service import (
    extract_client_ip,
    hash_password,
    resolve_user_permissions,
    revoke_user_sessions,
)
from services.s3_service import (
    create_server,
    create_user,
    get_all_activity,
    get_all_extensions,
    get_all_servers,
    get_all_users,
    get_server_by_id,
    get_user_by_id,
    log_activity,
    update_server,
    update_user,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

SHUTDOWN_HOUR = 18
STARTUP_HOUR = 9


def _get_ip(request: Request) -> str:
    return extract_client_ip(request)


def _now_str() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_user(u: dict) -> dict:
    safe = {k: v for k, v in u.items() if k != "password_hash"}
    if "assigned_servers" not in safe:
        safe["assigned_servers"] = []
    safe.setdefault("allowed_jobs", [])
    safe.setdefault("technology", "")
    safe.setdefault("emails", [safe["email"]] if safe.get("email") else [])
    safe["permissions"] = resolve_user_permissions(safe)
    return safe


# ─── User Management ───────────────────────────────────────────────────────

@router.get("/users")
async def list_users(current_user: dict = Depends(require_admin)):
    return [_safe_user(u) for u in get_all_users()]


@router.post("/users")
async def add_user(
    body: CreateUserRequest,
    request: Request,
    current_user: dict = Depends(require_admin),
):
    if any(u["username"] == body.username for u in get_all_users()):
        raise HTTPException(status_code=400, detail="Username already exists")

    role_val = body.role.value if hasattr(body.role, "value") else str(body.role).lower()
    if role_val == "owner" and current_user.get("role") != "owner":
        raise HTTPException(status_code=403, detail="Only an Owner can create another Owner account")

    emails = [e.strip() for e in (body.emails if body.emails is not None else [body.email]) if e and e.strip()]
    new_user = {
        "id": str(uuid.uuid4()),
        "username": body.username,
        "display_name": body.display_name or body.username,
        "title": body.title or ("Staff DevOps" if role_val == "admin" else "Platform Engineer"),
        "email": emails[0] if emails else body.email,
        "emails": emails or [body.email],
        "password_hash": hash_password(body.password),
        "role": role_val,
        "technology": (body.technology or "").strip().lower(),
        "allowed_jobs": list(body.allowed_jobs) if body.allowed_jobs else (["*"] if role_val in ("owner", "admin") else []),
        "assigned_servers": body.assigned_servers,
        "permissions": resolve_user_permissions({"role": role_val, "permissions": body.permissions or {}}),
        "created_at": _now_str(),
        "is_active": True,
    }
    create_user(new_user)
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "ADD_USER",
        "resource_id": new_user["id"],
        "resource_type": "USER",
        "details": f"Created user '{body.username}' with role '{new_user['role']}'",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return _safe_user(new_user)


@router.put("/users/{user_id}")
async def update_user_endpoint(
    user_id: str,
    body: UpdateUserRequest,
    request: Request,
    current_user: dict = Depends(require_admin),
):
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    if user.get("role") == "owner" and current_user.get("role") != "owner":
        raise HTTPException(status_code=403, detail="Only an Owner can modify an Owner account")

    updates = {}
    if body.email is not None:
        updates["email"] = body.email
    if body.emails is not None:
        updates["emails"] = body.emails
    if body.role is not None:
        role_val = body.role.value if hasattr(body.role, "value") else str(body.role).lower()
        if role_val == "owner" and current_user.get("role") != "owner":
            raise HTTPException(status_code=403, detail="Only an Owner can promote to Owner")
        updates["role"] = role_val
    if body.is_active is not None:
        updates["is_active"] = body.is_active
    if body.password is not None:
        updates["password_hash"] = hash_password(body.password)
    if body.assigned_servers is not None:
        updates["assigned_servers"] = body.assigned_servers
    if body.allowed_jobs is not None:
        updates["allowed_jobs"] = body.allowed_jobs
    if body.technology is not None:
        updates["technology"] = body.technology.strip().lower()
    if body.display_name is not None:
        updates["display_name"] = body.display_name
    if body.title is not None:
        updates["title"] = body.title

    updated = update_user(user_id, updates)
    if any(k in updates for k in ("role", "password_hash", "is_active")):
        revoke_user_sessions(user["username"])
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "UPDATE_USER",
        "resource_id": user_id,
        "resource_type": "USER",
        "details": f"Updated user '{user['username']}': fields={list(updates.keys())}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return _safe_user(updated)


@router.delete("/users/{user_id}")
async def deactivate_user(
    user_id: str,
    request: Request,
    current_user: dict = Depends(require_admin),
):
    user = get_user_by_id(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user_id == current_user["id"]:
        raise HTTPException(status_code=400, detail="Cannot deactivate your own account")
    if user.get("role") == "owner" and current_user.get("role") != "owner":
        raise HTTPException(status_code=403, detail="Only an Owner can deactivate an Owner account")

    update_user(user_id, {"is_active": False})
    revoke_user_sessions(user["username"])
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "REMOVE_USER",
        "resource_id": user_id,
        "resource_type": "USER",
        "details": f"Deactivated user '{user['username']}'",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return {"message": f"User '{user['username']}' deactivated"}


# ─── Server Management ─────────────────────────────────────────────────────

@router.post("/servers")
async def add_server(
    body: AddServerRequest,
    request: Request,
    current_user: dict = Depends(require_admin),
):
    if any(s["instance_id"] == body.instance_id and s.get("is_active", True) for s in get_all_servers()):
        raise HTTPException(status_code=400, detail="Instance ID already registered")

    srv_type = body.type.value if hasattr(body.type, "value") else body.type
    new_server = {
        "id": str(uuid.uuid4()),
        "instance_id": body.instance_id,
        "type": srv_type,
        "display_name": body.display_name,
        "environment": body.environment.upper(),
        "env_scope": body.env_scope,
        "cluster": body.cluster,
        "cluster_label": "CLUSTER US-EAST" if "us-east" in (body.region or "") else "CLUSTER AP-SOUTH",
        "region": body.region or "ap-south-1",
        "instance_class": body.instance_class or "t4g.medium",
        "vcpu": 2,
        "ram_gb": 8,
        "cpu_pct": 16,
        "ram_pct": 38,
        "branch": body.branch or "main",
        "owner": body.owner or current_user.get("display_name") or current_user["username"],
        "squad": body.squad or "Core Platform & API",
        "internal_url": body.internal_url or f"{body.display_name}.xenon.internal",
        "schedule_preset": body.schedule_preset or "Auto-sleep 19:00 UTC",
        "status_override": "available" if srv_type == "RDS" else "running",
        "hourly_cost": 0.0672,
        "saved_today": 2.40,
        "added_by": current_user["username"],
        "added_at": _now_str(),
        "is_active": True,
    }
    create_server(new_server)
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "ADD_SERVER",
        "resource_id": body.instance_id,
        "resource_type": srv_type,
        "details": f"Added {srv_type} '{body.display_name}' ({body.instance_id})",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return new_server


@router.delete("/servers/{server_id}")
async def remove_server(
    server_id: str,
    request: Request,
    current_user: dict = Depends(require_admin),
):
    server = get_server_by_id(server_id)
    if not server:
        raise HTTPException(status_code=404, detail="Server not found")

    update_server(server_id, {"is_active": False})
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "REMOVE_SERVER",
        "resource_id": server["instance_id"],
        "resource_type": server["type"],
        "details": f"Removed '{server['display_name']}' ({server['instance_id']})",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return {"message": f"Server '{server['display_name']}' removed"}


# ─── Activity Log ──────────────────────────────────────────────────────────

@router.get("/activity")
async def activity_log(current_user: dict = Depends(require_admin)):
    activities = get_all_activity()
    return sorted(activities, key=lambda x: x.get("timestamp", ""), reverse=True)


# ─── Reports ───────────────────────────────────────────────────────────────

def _extra_hours(ext: dict) -> float:
    """
    Calculate hours the instance ran outside normal working time.
    Uses min(extended_until, stopped_at) when stopped early, and falls back to
    duration from max(requested_at, 6PM IST / 12:30 UTC) — or total active window
    if requested inside the overnight window.
    """
    try:
        req_str = ext.get("requested_at", "")
        end_str = ext.get("extended_until", "")
        if not req_str or not end_str:
            return 0.0

        start = datetime.fromisoformat(req_str.replace("Z", "+00:00"))
        end = datetime.fromisoformat(end_str.replace("Z", "+00:00"))

        stopped_str = ext.get("stopped_at")
        if stopped_str:
            stopped_dt = datetime.fromisoformat(stopped_str.replace("Z", "+00:00"))
            end = min(end, stopped_dt)

        shutdown_utc = start.replace(hour=12, minute=30, second=0, microsecond=0)
        # If requested before 12:30 UTC (6 PM IST), extra hours start at 12:30 UTC;
        # if requested after 12:30 UTC or on a later day window, start from request time.
        if start.hour < 12 or (start.hour == 12 and start.minute < 30):
            effective_start = max(start, shutdown_utc)
        else:
            effective_start = start

        if effective_start >= end:
            return 0.0

        return round((end - effective_start).total_seconds() / 3600, 2)
    except Exception:
        return 0.0


@router.get("/reports/extra-hours")
async def extra_hours_report(current_user: dict = Depends(require_admin)):
    extensions = get_all_extensions()
    servers_map = {s["instance_id"]: s["display_name"] for s in get_all_servers()}

    report = []
    for ext in extensions:
        report.append({
            "instance_id": ext["instance_id"],
            "display_name": ext.get("display_name") or servers_map.get(ext["instance_id"], ext["instance_id"]),
            "instance_type": ext.get("instance_type", "EC2"),
            "username": ext["username"],
            "extended_until": ext["extended_until"],
            "requested_at": ext["requested_at"],
            "stopped_at": ext.get("stopped_at"),
            "status": ext["status"],
            "extra_hours": _extra_hours(ext),
        })

    return sorted(report, key=lambda x: x["extra_hours"], reverse=True)


@router.get("/reports/export")
async def export_extra_hours_csv(current_user: dict = Depends(require_admin)):
    rows = await extra_hours_report(current_user=current_user)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Display Name", "Instance ID", "Type", "Username", "Requested At", "Extended Until", "Stopped At", "Status", "Extra Hours"])
    for r in rows:
        writer.writerow([
            r["display_name"],
            r["instance_id"],
            r["instance_type"],
            r["username"],
            r["requested_at"],
            r["extended_until"],
            r.get("stopped_at") or "",
            r["status"],
            r["extra_hours"],
        ])
    return Response(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="xenon-extra-hours-report.csv"'},
    )


@router.get("/reports/leaderboard")
async def leaderboard(current_user: dict = Depends(require_admin)):
    extensions = get_all_extensions()

    stats: dict = {}
    for ext in extensions:
        uname = ext["username"]
        if uname not in stats:
            stats[uname] = {
                "username": uname,
                "total_extensions": 0,
                "total_extra_hours": 0.0,
                "active_extensions": 0,
            }
        stats[uname]["total_extensions"] += 1
        stats[uname]["total_extra_hours"] += _extra_hours(ext)
        if ext["status"] == "active":
            stats[uname]["active_extensions"] += 1

    board = sorted(stats.values(), key=lambda x: x["total_extra_hours"], reverse=True)
    for i, entry in enumerate(board):
        entry["rank"] = i + 1
        entry["total_extra_hours"] = round(entry["total_extra_hours"], 2)

    return board
