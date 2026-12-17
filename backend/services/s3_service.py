"""
Xenon Storage Repository Service (DynamoDB-Backed)
====================================================
Maintains the clean domain repository interface used across all Xenon routers
and Lambda microservices, backed by `services/dynamo_service.py` (AWS DynamoDB
25 GB Free Tier single-table design + atomic JSON local emulator).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import time
from typing import Any, Dict, List, Optional

from services.auth_service import (
    DEFAULT_PERMISSIONS_BY_ROLE,
    hash_password,
    resolve_user_permissions,
)
from services.dynamo_service import (
    delete_item,
    get_item,
    ist_now,
    put_item,
    query_gsi1,
    query_pk,
    replace_partition,
    reset_dynamo_cache,
)
from services.seed_data import (
    get_seed_build_history,
    get_seed_extensions,
    get_seed_incidents,
    get_seed_infra_overrides,
    get_seed_jenkins_jobs,
    get_seed_logs,
    get_seed_pipelines,
    get_seed_servers,
    get_seed_settings,
    get_seed_workflows,
)

logger = logging.getLogger(__name__)

# Exported for router compatibility checks
S3_BUCKET = os.environ.get("S3_BUCKET_NAME", "")
AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")

TTL_7D_SECONDS = 7 * 86400
TTL_30D_SECONDS = 30 * 86400


def _ttl(seconds: int) -> int:
    return int(time.time()) + seconds


def _now_str() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def reset_storage_cache() -> None:
    reset_dynamo_cache()


def is_s3_backend() -> bool:
    """
    Backwards-compatible helper indicating whether cloud AWS persistence is active
    (now DynamoDB rather than raw JSON files in S3).
    """
    from services.dynamo_service import is_dynamodb_backend
    return is_dynamodb_backend()


def _should_seed_demo() -> bool:
    return os.environ.get("SEED_DEMO_DATA", "true").strip().lower() not in ("false", "0", "no")


def _strip_meta(item: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if item is None:
        return None
    return {k: v for k, v in item.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK", "ttl")}


# ─── Users (PK="USERS", SK="USER#<username>", GSI1PK="USER_ID", GSI1SK="<id>") ──

def _normalize_user_record(u: Dict[str, Any]) -> Dict[str, Any]:
    clean = dict(_strip_meta(u) or {})
    role = (clean.get("role") or "user").lower()
    if role not in ("owner", "admin", "user"):
        role = "user"
    clean["role"] = role
    if not clean.get("permissions"):
        clean["permissions"] = resolve_user_permissions({"role": role})
    else:
        clean["permissions"] = resolve_user_permissions(clean)
    clean.setdefault("assigned_servers", [])
    clean.setdefault("allowed_jobs", ["*"] if role in ("owner", "admin") else [])
    clean.setdefault("technology", "")
    clean.setdefault("emails", [clean["email"]] if clean.get("email") else [])
    clean.setdefault("is_active", True)
    return clean


def _build_seed_users() -> List[Dict[str, Any]]:
    now_str = "2026-10-01T09:00:00Z"
    owner_user = {
        "id": "usr-owner-01",
        "username": "owner",
        "display_name": "Rohith Kumar",
        "title": "Platform Owner · Principal SRE",
        "email": "owner@xenon.io",
        "emails": ["owner@xenon.io", "sre-alerts@xenon.io"],
        "password_hash": hash_password("owner123"),
        "role": "owner",
        "technology": "",
        "allowed_jobs": ["*"],
        "assigned_servers": [],
        "permissions": dict(DEFAULT_PERMISSIONS_BY_ROLE["owner"]),
        "created_at": now_str,
        "is_active": True,
    }
    admin_user = {
        "id": "13fe6db3-7815-42a3-bcb7-982cb0fe3983",
        "username": "admin",
        "display_name": "Alex Rivers",
        "title": "Staff DevOps",
        "email": "alex@xenon.io",
        "emails": ["alex@xenon.io"],
        "password_hash": hash_password("admin123"),
        "role": "admin",
        "technology": "",
        "allowed_jobs": ["*"],
        "assigned_servers": [],
        "permissions": dict(DEFAULT_PERMISSIONS_BY_ROLE["admin"]),
        "created_at": "2026-10-02T10:00:00Z",
        "is_active": True,
    }
    users = [owner_user, admin_user]
    if _should_seed_demo():
        users.append({
            "id": "usr-sarah-k",
            "username": "sarah.k",
            "display_name": "Sarah K.",
            "title": "Senior Platform Engineer",
            "email": "sarah@xenon.io",
            "emails": ["sarah@xenon.io"],
            "password_hash": hash_password("sarah1234"),
            "role": "user",
            "technology": "java",
            "allowed_jobs": ["checkout-api-java", "payment-gateway-java"],
            "assigned_servers": [
                "i-0a91e56b4d32091fa",
                "i-0b82d44c7f11902eb",
                "i-0f41b99d3c11220aa",
            ],
            "permissions": dict(DEFAULT_PERMISSIONS_BY_ROLE["user"]),
            "created_at": "2026-10-04T11:20:00Z",
            "is_active": True,
        })
    return users


def _persist_user(user_data: Dict[str, Any]) -> Dict[str, Any]:
    norm = _normalize_user_record(user_data)
    put_item(
        "USERS",
        f"USER#{norm['username']}",
        norm,
        gsi1_pk="USER_ID",
        gsi1_sk=norm["id"],
    )
    return norm


def get_all_users() -> List[Dict[str, Any]]:
    rows = query_pk("USERS", sk_prefix="USER#")
    if rows:
        return [_normalize_user_record(r) for r in rows]
    seed = _build_seed_users()
    for u in seed:
        _persist_user(u)
    return seed


def get_user_by_username(username: str) -> Optional[Dict[str, Any]]:
    if not username:
        return None
    item = get_item("USERS", f"USER#{username}")
    if item:
        return _normalize_user_record(item)
    # Trigger seed initialization if store is empty
    all_users = get_all_users()
    return next((u for u in all_users if u.get("username") == username), None)


def get_user_by_id(user_id: str) -> Optional[Dict[str, Any]]:
    if not user_id:
        return None
    hits = query_gsi1("USER_ID", sk_prefix=user_id)
    for h in hits:
        if h.get("id") == user_id:
            return _normalize_user_record(h)
    all_users = get_all_users()
    return next((u for u in all_users if u.get("id") == user_id), None)


def create_user(user_data: Dict[str, Any]) -> Dict[str, Any]:
    get_all_users()
    return _persist_user(user_data)


def update_user(user_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    user = get_user_by_id(user_id)
    if not user:
        return None
    old_username = user["username"]
    merged = dict(user)
    merged.update(updates)
    new_username = merged["username"]
    if new_username != old_username:
        delete_item("USERS", f"USER#{old_username}")
    return _persist_user(merged)


def rename_user_in_place(user_id: str, new_username: str, updates: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """
    In-place rename without duplicating accounts or losing credentials/id.
    Deletes the old USER#<old_username> partition key and persists under USER#<new_username>.
    """
    user = get_user_by_id(user_id)
    if not user:
        return None
    old_username = user["username"]
    merged = dict(user)
    if updates:
        merged.update(updates)
    merged["username"] = new_username
    if new_username != old_username:
        delete_item("USERS", f"USER#{old_username}")
    return _persist_user(merged)


def delete_user_record(user_id: str) -> Optional[Dict[str, Any]]:
    user = get_user_by_id(user_id)
    if not user:
        return None
    delete_item("USERS", f"USER#{user['username']}")
    return user


# ─── Servers ───────────────────────────────────────────────────────────────────

def get_all_servers() -> List[Dict[str, Any]]:
    rows = query_pk("SERVERS", sk_prefix="SRV#")
    if rows:
        return [_strip_meta(r) for r in rows]
    if get_item("META", "SERVERS_INIT") is None and _should_seed_demo():
        seeded = get_seed_servers()
        for idx, s in enumerate(seeded):
            put_item("SERVERS", f"SRV#{idx:04d}#{s['id']}", s, gsi1_pk="SERVER_ID", gsi1_sk=s["id"])
        put_item("META", "SERVERS_INIT", {"initialized": True})
        return seeded
    return []


def get_server_by_id(server_id: str) -> Optional[Dict[str, Any]]:
    hits = query_gsi1("SERVER_ID", sk_prefix=server_id)
    for h in hits:
        if h.get("id") == server_id:
            return _strip_meta(h)
    return next((s for s in get_all_servers() if s["id"] == server_id), None)


def get_server_by_instance_id(instance_id: str) -> Optional[Dict[str, Any]]:
    return next((s for s in get_all_servers() if s["instance_id"] == instance_id), None)


def create_server(server_data: Dict[str, Any]) -> Dict[str, Any]:
    servers = get_all_servers()
    sk = f"SRV#{len(servers):04d}#{server_data['id']}"
    put_item("SERVERS", sk, server_data, gsi1_pk="SERVER_ID", gsi1_sk=server_data["id"])
    put_item("META", "SERVERS_INIT", {"initialized": True})
    return server_data


def update_server(server_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rows = query_pk("SERVERS", sk_prefix="SRV#")
    for r in rows:
        if r.get("id") == server_id:
            clean = _strip_meta(r) or {}
            clean.update(updates)
            put_item("SERVERS", r["SK"], clean, gsi1_pk="SERVER_ID", gsi1_sk=server_id)
            return clean
    return None


# ─── Activity / Audit Log (7-day IST rolling window + TTL) ─────────────────────

def get_all_activity() -> List[Dict[str, Any]]:
    rows = query_pk("AUDIT", sk_prefix="AUD#", reverse=True)
    return [_strip_meta(r) for r in rows]


def log_activity(activity_data: Dict[str, Any]) -> None:
    rec = dict(activity_data)
    ts = rec.get("timestamp") or _now_str()
    rec["timestamp"] = ts
    sk = f"AUD#{ts}#{rec.get('id', '')}"
    put_item("AUDIT", sk, rec, ttl_epoch=_ttl(TTL_7D_SECONDS))


# ─── Extensions ────────────────────────────────────────────────────────────────

def get_all_extensions() -> List[Dict[str, Any]]:
    rows = query_pk("EXTENSIONS", sk_prefix="EXT#")
    if rows:
        return [_strip_meta(r) for r in rows]
    if get_item("META", "EXTENSIONS_INIT") is None and _should_seed_demo():
        seeded = get_seed_extensions()
        for idx, e in enumerate(seeded):
            put_item("EXTENSIONS", f"EXT#{idx:04d}#{e['id']}", e, gsi1_pk="EXT_ID", gsi1_sk=e["id"])
        put_item("META", "EXTENSIONS_INIT", {"initialized": True})
        return seeded
    return []


def get_active_extension_for_instance(instance_id: str) -> Optional[Dict[str, Any]]:
    return next(
        (e for e in get_all_extensions() if e["instance_id"] == instance_id and e["status"] == "active"),
        None,
    )


def create_extension(extension_data: Dict[str, Any]) -> Dict[str, Any]:
    existing = get_all_extensions()
    sk = f"EXT#{len(existing):04d}#{extension_data['id']}"
    put_item("EXTENSIONS", sk, extension_data, gsi1_pk="EXT_ID", gsi1_sk=extension_data["id"])
    put_item("META", "EXTENSIONS_INIT", {"initialized": True})
    return extension_data


def update_extension(extension_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    rows = query_pk("EXTENSIONS", sk_prefix="EXT#")
    for r in rows:
        if r.get("id") == extension_id:
            clean = _strip_meta(r) or {}
            clean.update(updates)
            put_item("EXTENSIONS", r["SK"], clean, gsi1_pk="EXT_ID", gsi1_sk=extension_id)
            return clean
    return None


# ─── Pipelines (CI/CD Runs) ────────────────────────────────────────────────────

def get_all_pipelines() -> List[Dict[str, Any]]:
    rows = query_pk("PIPELINES", sk_prefix="RUN#")
    if rows:
        return [_strip_meta(r) for r in rows]
    if get_item("META", "PIPELINES_INIT") is None and _should_seed_demo():
        seeded = get_seed_pipelines()
        save_all_pipelines(seeded)
        return seeded
    return []


def save_all_pipelines(pipelines: List[Dict[str, Any]]) -> None:
    replace_partition(
        "PIPELINES",
        pipelines,
        lambda rec, idx: f"RUN#{idx:04d}#{rec.get('id', idx)}",
    )
    put_item("META", "PIPELINES_INIT", {"initialized": True})


# ─── Jenkins Catalog & Infra Registry ─────────────────────────────────────────

def load_infra_overrides() -> Dict[str, Any]:
    item = get_item("CONFIG", "INFRA_OVERRIDES")
    if item and isinstance(item.get("data"), dict):
        return item["data"]
    if get_item("META", "INFRA_INIT") is None:
        seeded = get_seed_infra_overrides() if _should_seed_demo() else {}
        save_infra_overrides(seeded)
        return seeded
    return {}


def save_infra_overrides(data: Dict[str, Any]) -> None:
    put_item("CONFIG", "INFRA_OVERRIDES", {"data": data})
    put_item("META", "INFRA_INIT", {"initialized": True})


def load_jenkins_jobs() -> Dict[str, Any]:
    item = get_item("CONFIG", "JENKINS_JOBS")
    if item and isinstance(item.get("data"), dict):
        return item["data"]
    if get_item("META", "JENKINS_JOBS_INIT") is None:
        seeded = get_seed_jenkins_jobs() if _should_seed_demo() else {}
        save_jenkins_jobs(seeded)
        return seeded
    return {}


def save_jenkins_jobs(jobs: Dict[str, Any]) -> None:
    put_item("CONFIG", "JENKINS_JOBS", {"data": jobs})
    put_item("META", "JENKINS_JOBS_INIT", {"initialized": True})


# ─── Jenkins Build History & Bounded 5-Log-Per-Pipeline Storage ───────────────

def _ensure_build_history_seeded() -> None:
    if get_item("META", "BUILD_HISTORY_INIT") is not None:
        return
    if _should_seed_demo():
        for rec in get_seed_build_history():
            entry_id = rec["entry_id"]
            stages = rec.get("stages", [])
            summary = {k: v for k, v in rec.items() if k != "stages"}
            summary["stage_count"] = len(stages)
            summary["has_logs"] = True
            put_item(
                "BUILD_HISTORY",
                f"HIST#{rec['timestamp']}#{entry_id}",
                summary,
                ttl_epoch=_ttl(TTL_7D_SECONDS),
            )
            put_item(
                "BUILD_LOGS",
                f"PIPE#{rec['pipeline_key']}#{rec['timestamp']}#{entry_id}",
                {
                    "entry_id": entry_id,
                    "pipeline_key": rec["pipeline_key"],
                    "jenkins_job": rec.get("jenkins_job", ""),
                    "build_number": rec.get("build_number", 0),
                    "status": rec.get("status", "UNKNOWN"),
                    "triggered_by": rec.get("triggered_by", ""),
                    "svn_url": rec.get("svn_url", ""),
                    "timestamp": rec["timestamp"],
                    "stages": stages,
                },
                gsi1_pk="BUILD_LOG_ID",
                gsi1_sk=entry_id,
                ttl_epoch=_ttl(TTL_7D_SECONDS),
            )
    put_item("META", "BUILD_HISTORY_INIT", {"initialized": True})


def get_build_history_records() -> List[Dict[str, Any]]:
    _ensure_build_history_seeded()
    rows = query_pk("BUILD_HISTORY", sk_prefix="HIST#", reverse=True)
    return [_strip_meta(r) for r in rows]


def get_build_log_entry(entry_id: str) -> Optional[Dict[str, Any]]:
    _ensure_build_history_seeded()
    hits = query_gsi1("BUILD_LOG_ID", sk_prefix=entry_id)
    for h in hits:
        if h.get("entry_id") == entry_id:
            return _strip_meta(h)
    return None


# ─── Workflows / Jira ─────────────────────────────────────────────────────────

def get_workflows_state() -> Dict[str, Any]:
    item = get_item("STATE", "WORKFLOWS")
    if item and isinstance(item.get("data"), dict):
        return item["data"]
    if _should_seed_demo():
        seeded = get_seed_workflows()
        save_workflows_state(seeded)
        return seeded
    return {"sprint": {"name": "Sprint 24-B", "days_left": 4, "target_points": 48}, "issues": []}


def save_workflows_state(data: Dict[str, Any]) -> None:
    put_item("STATE", "WORKFLOWS", {"data": data})


# ─── AI Doctor Incidents ──────────────────────────────────────────────────────

def get_all_incidents() -> List[Dict[str, Any]]:
    rows = query_pk("INCIDENTS", sk_prefix="INC#")
    if rows:
        return [_strip_meta(r) for r in rows]
    if get_item("META", "INCIDENTS_INIT") is None and _should_seed_demo():
        seeded = get_seed_incidents()
        save_all_incidents(seeded)
        return seeded
    return []


def save_all_incidents(incidents: List[Dict[str, Any]]) -> None:
    replace_partition(
        "INCIDENTS",
        incidents,
        lambda rec, idx: f"INC#{idx:04d}#{rec.get('id', idx)}",
    )
    put_item("META", "INCIDENTS_INIT", {"initialized": True})


# ─── Live Stream Logs (7d TTL + 500 cap for 25 GB Free Tier safety) ───────────

def get_all_logs() -> List[Dict[str, Any]]:
    rows = query_pk("LOGS", sk_prefix="LOG#", reverse=True)
    if rows:
        return [_strip_meta(r) for r in rows]
    if get_item("META", "LOGS_INIT") is None and _should_seed_demo():
        seeded = get_seed_logs()
        save_all_logs(seeded)
        return seeded
    return []


def save_all_logs(logs: List[Dict[str, Any]]) -> None:
    trimmed = logs[:500]
    existing = query_pk("LOGS", sk_prefix="LOG#")
    new_keys = set()
    total = len(trimmed)
    for idx, rec in enumerate(trimmed):
        # Preserve descending order by assigning inverse padded index
        order = total - idx
        sk = f"LOG#{order:06d}#{rec.get('id', idx)}"
        new_keys.add(sk)
        put_item("LOGS", sk, rec, ttl_epoch=_ttl(TTL_7D_SECONDS))
    for old in existing:
        if old.get("SK") not in new_keys:
            delete_item("LOGS", old["SK"])
    put_item("META", "LOGS_INIT", {"initialized": True})


def append_log_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    logs = get_all_logs()
    logs.insert(0, entry)
    save_all_logs(logs[:500])
    return entry


# ─── Workspace Settings & Newsletter ──────────────────────────────────────────

def get_settings_state() -> Dict[str, Any]:
    item = get_item("STATE", "SETTINGS")
    if item and isinstance(item.get("data"), dict):
        return item["data"]
    seeded = get_seed_settings()
    save_settings_state(seeded)
    return seeded


def save_settings_state(data: Dict[str, Any]) -> None:
    put_item("STATE", "SETTINGS", {"data": data})


def get_newsletter_subscribers() -> List[Dict[str, Any]]:
    rows = query_pk("NEWSLETTER", sk_prefix="SUB#")
    return [_strip_meta(r) for r in rows]


def add_newsletter_subscriber(email: str) -> Dict[str, Any]:
    subs = get_newsletter_subscribers()
    existing = next((s for s in subs if s.get("email", "").lower() == email.lower()), None)
    if existing:
        return existing
    record = {
        "email": email,
        "subscribed_at": _now_str(),
    }
    put_item("NEWSLETTER", f"SUB#{email.lower()}", record)
    return record
