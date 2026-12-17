"""
Xenon Authentication Router
===========================
Implements PBKDF2-260k verification (with legacy hash auto-upgrade),
float sub-second `iat` HS256 JWT issuance, atomic single-session claims
(`409 session_conflict` unless `force=True`), per-token & per-user revocation,
and sandbox demo sessions.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse

from middleware.auth_middleware import get_current_user
from models.schemas import (
    ChangePasswordRequest,
    DemoSessionRequest,
    LoginRequest,
    TokenResponse,
    UserResponse,
)
from services.auth_service import (
    clear_session_claim,
    extract_client_ip,
    force_claim_session,
    hash_password,
    jwt_create,
    jwt_verify,
    password_needs_upgrade,
    resolve_user_permissions,
    revoke_token,
    revoke_user_sessions,
    try_claim_session,
    verify_password,
)
from services.s3_service import (
    get_all_users,
    get_user_by_username,
    is_s3_backend,
    log_activity,
    update_user,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _now_str() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _to_user_response(user: dict) -> UserResponse:
    role = (user.get("role") or "user").lower()
    default_titles = {
        "owner": "Platform Owner · Principal SRE",
        "admin": "Staff DevOps",
        "user": "Platform Engineer",
    }
    return UserResponse(
        id=user["id"],
        username=user["username"],
        email=user.get("email", "user@xenon.io"),
        emails=user.get("emails") or ([user["email"]] if user.get("email") else []),
        role=role,
        technology=user.get("technology", ""),
        allowed_jobs=user.get("allowed_jobs", ["*"] if role in ("owner", "admin") else []),
        assigned_servers=user.get("assigned_servers", []),
        permissions=resolve_user_permissions(user),
        is_active=user.get("is_active", True),
        created_at=user.get("created_at", _now_str()),
        display_name=user.get("display_name") or user["username"],
        title=user.get("title") or default_titles.get(role, "Platform Engineer"),
        avatar_url=user.get("avatar_url"),
    )


def _is_demo_enabled() -> bool:
    flag = os.environ.get("ENABLE_DEMO_MODE", "").strip().lower()
    if flag in ("true", "1", "yes"):
        return True
    if flag in ("false", "0", "no"):
        return False
    return not is_s3_backend()


@router.post("/login", response_model=TokenResponse)
async def login(request: Request, body: LoginRequest):
    ip = extract_client_ip(request)
    user = get_user_by_username(body.username)

    is_valid = user is not None and verify_password(body.password, user.get("password_hash", ""))
    if not is_valid:
        log_activity({
            "id": str(uuid.uuid4()),
            "user_id": user["id"] if user else "unknown",
            "username": body.username,
            "action": "FAILED_LOGIN",
            "resource_id": None,
            "resource_type": "AUTH",
            "details": f"Failed login attempt for username '{body.username}'",
            "timestamp": _now_str(),
            "ip_address": ip,
        })
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )

    if not user.get("is_active", True):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Account is deactivated. Contact your Platform Owner.",
        )

    # Auto-upgrade legacy hashes to PBKDF2-HMAC-SHA256 (260k iterations)
    if password_needs_upgrade(user.get("password_hash", "")):
        updated = update_user(user["id"], {"password_hash": hash_password(body.password)})
        if updated:
            user = updated

    token = jwt_create(user["username"], user["role"], ip, user_id=user["id"])
    claims = jwt_verify(token) or {}
    jti = claims.get("jti", "")
    iat = claims.get("iat", datetime.now(timezone.utc).timestamp())

    if body.force:
        old_jti = force_claim_session(user["username"], jti, iat, ip)
        if old_jti:
            log_activity({
                "id": str(uuid.uuid4()),
                "user_id": user["id"],
                "username": user["username"],
                "action": "SESSION_TAKEOVER",
                "resource_id": old_jti,
                "resource_type": "AUTH",
                "details": f"Force signed in from {ip}; revoked prior session jti={old_jti}",
                "timestamp": _now_str(),
                "ip_address": ip,
            })
    else:
        claimed, existing = try_claim_session(user["username"], jti, iat, ip)
        if not claimed:
            return JSONResponse(
                status_code=status.HTTP_409_CONFLICT,
                content={
                    "code": "session_conflict",
                    "detail": (
                        f"Account '{user['username']}' already has an active session"
                        + (f" from {existing.get('ip')}" if existing and existing.get("ip") else "")
                        + ". Sign in here to disconnect the other session?"
                    ),
                    "username": user["username"],
                    "active_ip": (existing or {}).get("ip", ""),
                },
            )

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "username": user["username"],
        "action": "LOGIN",
        "resource_id": jti,
        "resource_type": "AUTH",
        "details": f"Successful login (role={user['role']})",
        "timestamp": _now_str(),
        "ip_address": ip,
    })

    return TokenResponse(access_token=token, user=_to_user_response(user))


@router.post("/demo-session", response_model=TokenResponse)
async def demo_session(
    request: Request,
    body: DemoSessionRequest | None = Body(default=None),
):
    """Issue an instant sandbox JWT session when demo mode is enabled."""
    if not _is_demo_enabled():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Instant sandbox login is disabled in production mode.",
        )

    desired_role = (body.role.value if body and body.role else "owner").lower()
    users = get_all_users()
    user = next((u for u in users if u.get("role") == desired_role and u.get("is_active", True)), None)
    if not user:
        user = next((u for u in users if u.get("role") in ("owner", "admin") and u.get("is_active", True)), None)
    if not user and users:
        user = next((u for u in users if u.get("is_active", True)), None)
    if not user:
        raise HTTPException(status_code=404, detail="No active sandbox user available")

    ip = extract_client_ip(request)
    token = jwt_create(user["username"], user["role"], ip, user_id=user["id"])
    claims = jwt_verify(token) or {}
    force_claim_session(user["username"], claims.get("jti", ""), claims.get("iat", 0.0), ip)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": user["id"],
        "username": user["username"],
        "action": "DEMO_LOGIN",
        "resource_id": user["id"],
        "resource_type": "AUTH",
        "details": f"Launched 14-day Xenon sandbox session as {user['username']} ({user['role']})",
        "timestamp": _now_str(),
        "ip_address": ip,
    })

    return TokenResponse(access_token=token, user=_to_user_response(user))


@router.post("/logout")
async def logout(request: Request, current_user: dict = Depends(get_current_user)):
    claims = getattr(request.state, "session_claims", {}) or {}
    jti = claims.get("jti", "")
    if jti:
        revoke_token(jti)
    clear_session_claim(current_user["username"])

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "LOGOUT",
        "resource_id": jti or None,
        "resource_type": "AUTH",
        "details": "User logged out and session claim cleared",
        "timestamp": _now_str(),
        "ip_address": extract_client_ip(request),
    })
    return {"message": "Logged out successfully"}


@router.get("/me", response_model=UserResponse)
async def me(current_user: dict = Depends(get_current_user)):
    return _to_user_response(current_user)


@router.put("/password")
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    current_user: dict = Depends(get_current_user),
):
    if not verify_password(body.current_password, current_user.get("password_hash", "")):
        raise HTTPException(status_code=400, detail="Current password is incorrect")

    update_user(current_user["id"], {"password_hash": hash_password(body.new_password)})
    # Revoke any previously issued tokens cleanly using float timestamp, then mint fresh token for this session
    revoke_user_sessions(current_user["username"])
    ip = extract_client_ip(request)
    new_token = jwt_create(current_user["username"], current_user["role"], ip, user_id=current_user["id"])
    new_claims = jwt_verify(new_token) or {}
    force_claim_session(current_user["username"], new_claims.get("jti", ""), new_claims.get("iat", 0.0), ip)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CHANGE_PASSWORD",
        "resource_id": current_user["id"],
        "resource_type": "AUTH",
        "details": "User updated account password; prior tokens revoked",
        "timestamp": _now_str(),
        "ip_address": ip,
    })
    return {"message": "Password updated successfully", "access_token": new_token}
