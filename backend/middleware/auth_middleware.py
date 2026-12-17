"""
Xenon Authentication & RBAC Dependencies
=======================================
Supports:
  - Strict token validation returning exact reason headers (`expired` vs `revoked` vs `invalid`)
  - Sliding session refresh EXCEPT on background polling (`?poll=1` or polling status endpoints)
  - Role guards: `require_admin` (`owner` | `admin`) and strict `require_owner` (`owner` ONLY)
  - Granular permission guards: `require_permission(perm_key)`
"""

from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from services.auth_service import (
    extract_client_ip,
    has_permission,
    maybe_refresh_token,
    validate_token,
)
from services.s3_service import get_user_by_id, get_user_by_username

security = HTTPBearer(auto_error=False)

_POLL_PATH_SUFFIXES = (
    "/jenkins/status",
    "/jenkins/stages",
    "/check_status",
    "/check-status",
)


def _is_background_poll(request: Request) -> bool:
    if request.query_params.get("poll") in ("1", "true", "yes"):
        return True
    path = request.url.path.rstrip("/")
    return any(path.endswith(suffix) for suffix in _POLL_PATH_SUFFIXES)


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(security),
) -> dict:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication token required",
            headers={"X-Auth-Reason": "invalid"},
        )

    token = credentials.credentials
    payload, reason = validate_token(token)
    if not payload:
        msg_map = {
            "expired": "Session expired due to inactivity. Please sign in again.",
            "revoked": "Your session was revoked (signed in elsewhere or updated by an Owner).",
            "invalid": "Invalid authentication token.",
        }
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=msg_map.get(reason or "invalid", "Invalid or expired token"),
            headers={"X-Auth-Reason": reason or "invalid"},
        )

    user = get_user_by_username(payload.get("sub", "")) or get_user_by_id(payload.get("uid", ""))
    if not user or not user.get("is_active", True):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found or account deactivated",
            headers={"X-Auth-Reason": "revoked"},
        )

    request.state.session_claims = payload
    request.state.refreshed_token = None
    if not _is_background_poll(request):
        refreshed = maybe_refresh_token(payload, extract_client_ip(request))
        if refreshed:
            request.state.refreshed_token = refreshed

    return user


async def require_admin(
    current_user: dict = Depends(get_current_user),
) -> dict:
    if current_user.get("role") not in ("owner", "admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Admin or Owner access required",
        )
    return current_user


async def require_owner(
    current_user: dict = Depends(get_current_user),
) -> dict:
    if current_user.get("role") != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Owner privilege required to access the Owner Portal",
        )
    return current_user


def require_permission(perm_key: str):
    async def _checker(current_user: dict = Depends(get_current_user)) -> dict:
        if not has_permission(current_user, perm_key):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission: {perm_key}",
            )
        return current_user

    return _checker
