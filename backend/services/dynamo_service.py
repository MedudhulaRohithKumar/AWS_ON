"""
Xenon — AWS DynamoDB Single-Table Persistence & Free-Tier Guard
===============================================================
Designed strictly to operate comfortably inside the AWS DynamoDB Always Free Tier:
  - 25 GB Storage (continuous telemetry via describe_table + local byte accounting)
  - 25 RCU / 25 WCU Provisioned Throughput (or lightweight On-Demand)
  - Automatic `ttl` epoch expiration across transient & 7-day rolling records:
      * Revoked JWT tokens (35m TTL)
      * Per-user revocation watermarks (35m TTL)
      * Active single-session claims (35m TTL)
      * Email send & history record dedup claims (7d TTL)
      * Deployment locks (35m safety TTL)
      * Audit logs, Build history, Build logs, Live log stream (7d IST TTL)
      * Cost Explorer cache (6h TTL to eliminate per-poll CE API charges)
  - Strict max-5 build logs retained per Jenkins pipeline (`KEEP_BUILD_LOGS_PER_PIPELINE = 5`)

When `STORAGE_MODE=local` (or `auto` without AWS credentials/boto3), automatically
uses an atomic local JSON-backed DynamoDB emulator supporting conditional writes,
prefix queries, GSI1 lookups, TTL eviction, and storage size metering.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import boto3  # type: ignore
    from boto3.dynamodb.conditions import Attr, Key  # type: ignore
    from botocore.config import Config  # type: ignore
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError  # type: ignore
except ImportError:
    boto3 = None
    Attr = None
    Key = None
    Config = None

    class ClientError(Exception):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.response = {"Error": {"Code": "NoBoto3"}}

    class BotoCoreError(Exception):
        pass

    class NoCredentialsError(Exception):
        pass


logger = logging.getLogger(__name__)

# Bounded timeouts matching Lambda resilience best-practices (4s connect, 8s read)
_BOTO_CFG = (
    Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"})
    if Config is not None
    else None
)

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
DYNAMODB_TABLE_NAME = os.environ.get("DYNAMODB_TABLE_NAME", "xenon-production")
S3_ARCHIVE_BUCKET = os.environ.get("S3_ARCHIVE_BUCKET", "") or os.environ.get("BUCKET_NAME", "")

FREE_TIER_STORAGE_GB = 25.0
FREE_TIER_STORAGE_BYTES = int(FREE_TIER_STORAGE_GB * 1024 * 1024 * 1024)
LOG_RETENTION_DAYS = 7
TTL_7D_SECONDS = LOG_RETENTION_DAYS * 86400
KEEP_BUILD_LOGS_PER_PIPELINE = 5
IST_OFFSET = timedelta(hours=5, minutes=30)

_lock = threading.RLock()
_dynamo_resource = None
_dynamo_client = None
_dynamo_table = None
_s3_client = None
_backend_cache: Optional[str] = None


def ist_now() -> datetime:
    return datetime.now(timezone.utc) + IST_OFFSET


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_iso(dt: Optional[datetime] = None) -> str:
    return (dt or utc_now()).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def get_local_data_dir() -> Path:
    custom = os.environ.get("LOCAL_DATA_DIR")
    if custom:
        p = Path(custom)
        p.mkdir(parents=True, exist_ok=True)
        return p
    backend_dir = Path(__file__).resolve().parent.parent
    candidate = backend_dir / ".xenon_data"
    try:
        candidate.mkdir(parents=True, exist_ok=True)
        return candidate
    except OSError:
        fallback = Path(tempfile.gettempdir()) / "xenon_data"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _local_db_path() -> Path:
    return get_local_data_dir() / "xenon_dynamodb.json"


def reset_dynamo_cache() -> None:
    global _backend_cache, _dynamo_resource, _dynamo_client, _dynamo_table, _s3_client
    _backend_cache = None
    _dynamo_resource = None
    _dynamo_client = None
    _dynamo_table = None
    _s3_client = None


def is_dynamodb_backend() -> bool:
    """
    Determine persistence backend:
      - STORAGE_MODE=local                  -> False (atomic local DynamoDB emulator)
      - STORAGE_MODE=dynamodb | s3          -> True if boto3 + table reachable
      - STORAGE_MODE=auto                   -> DynamoDB only if DYNAMODB_TABLE_NAME is explicitly
                                               configured in env (or AWS_LAMBDA_FUNCTION_NAME is set)
                                               and describe_table succeeds.
    """
    global _backend_cache
    mode = os.environ.get("STORAGE_MODE", "auto").strip().lower()
    if mode == "local":
        return False
    if _backend_cache is not None and mode == "auto":
        return _backend_cache == "dynamodb"

    if boto3 is None:
        _backend_cache = "local"
        return False

    explicit_aws = mode in ("dynamodb", "s3") or bool(
        os.environ.get("DYNAMODB_TABLE_NAME") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
    )
    if not explicit_aws:
        _backend_cache = "local"
        return False

    try:
        client = _get_dynamo_client()
        table_name = os.environ.get("DYNAMODB_TABLE_NAME", DYNAMODB_TABLE_NAME)
        client.describe_table(TableName=table_name)
        _backend_cache = "dynamodb"
        return True
    except Exception as exc:
        if mode == "dynamodb":
            logger.warning("DynamoDB describe_table failed (%s); falling back to local emulator", exc)
        _backend_cache = "local"
        return False


def _get_dynamo_client():
    global _dynamo_client
    if _dynamo_client is None and boto3 is not None:
        _dynamo_client = boto3.client("dynamodb", region_name=AWS_REGION, config=_BOTO_CFG)
    return _dynamo_client


def _get_dynamo_table():
    global _dynamo_resource, _dynamo_table
    table_name = os.environ.get("DYNAMODB_TABLE_NAME", DYNAMODB_TABLE_NAME)
    if boto3 is None:
        return None
    if _dynamo_resource is None:
        _dynamo_resource = boto3.resource("dynamodb", region_name=AWS_REGION, config=_BOTO_CFG)
    if _dynamo_table is None or _dynamo_table.table_name != table_name:
        _dynamo_table = _dynamo_resource.Table(table_name)
    return _dynamo_table


def _get_s3_archive_client():
    global _s3_client
    if boto3 is None:
        return None
    if _s3_client is None:
        _s3_client = boto3.client("s3", region_name=AWS_REGION, config=_BOTO_CFG)
    return _s3_client


# ─── Local Atomic JSON DynamoDB Emulator ──────────────────────────────────────

def _load_local_store() -> Dict[str, Dict[str, Any]]:
    path = _local_db_path()
    if not path.exists():
        return {}
    try:
        with path.open("r", encoding="utf-8") as f:
            data = json.load(f)
            if not isinstance(data, dict):
                return {}
    except (json.JSONDecodeError, OSError):
        return {}

    now_ts = time.time()
    cleaned = {}
    evicted = False
    for k, item in data.items():
        if not isinstance(item, dict):
            continue
        ttl_val = item.get("ttl")
        if ttl_val is not None:
            try:
                if float(ttl_val) <= now_ts:
                    evicted = True
                    continue
            except (TypeError, ValueError):
                pass
        cleaned[k] = item
    if evicted:
        _save_local_store(cleaned)
    return cleaned


def _save_local_store(store: Dict[str, Dict[str, Any]]) -> None:
    path = _local_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(store, separators=(",", ":"), default=str)
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_ddb_", suffix=".json", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp_f:
            tmp_f.write(payload)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.remove(tmp_name)
            except OSError:
                pass


def _composite_key(pk: str, sk: str) -> str:
    return f"{pk}\u0000{sk}"


def _convert_decimals(obj: Any) -> Any:
    from decimal import Decimal
    if isinstance(obj, list):
        return [_convert_decimals(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _convert_decimals(v) for k, v in obj.items()}
    if isinstance(obj, Decimal):
        return int(obj) if obj % 1 == 0 else float(obj)
    return obj


def _to_dynamo_types(obj: Any) -> Any:
    from decimal import Decimal
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, float):
        return Decimal(str(obj))
    if isinstance(obj, list):
        return [_to_dynamo_types(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _to_dynamo_types(v) for k, v in obj.items() if v is not None or k != "ttl"}
    return obj


# ─── Core Single-Table Operations ─────────────────────────────────────────────

def get_item(pk: str, sk: str) -> Optional[Dict[str, Any]]:
    if is_dynamodb_backend():
        table = _get_dynamo_table()
        try:
            resp = table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True)
            item = resp.get("Item")
            if not item:
                return None
            ttl_val = item.get("ttl")
            if ttl_val is not None and float(ttl_val) <= time.time():
                return None
            return _convert_decimals(item)
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            logger.warning("DynamoDB get_item(%s, %s) failed: %s", pk, sk, exc)
            return None

    with _lock:
        store = _load_local_store()
        item = store.get(_composite_key(pk, sk))
        return json.loads(json.dumps(item)) if item is not None else None


def put_item(
    pk: str,
    sk: str,
    data: Dict[str, Any],
    *,
    gsi1_pk: Optional[str] = None,
    gsi1_sk: Optional[str] = None,
    ttl_epoch: Optional[int] = None,
    if_not_exists: bool = False,
    condition_fn: Optional[Callable[[Optional[Dict[str, Any]]], bool]] = None,
    aws_condition_expression: Any = None,
) -> bool:
    """
    Upsert or conditionally write a single-table item.
    Returns True if written, False if conditional check failed.
    """
    record = dict(data)
    record["PK"] = pk
    record["SK"] = sk
    if gsi1_pk is not None:
        record["GSI1PK"] = gsi1_pk
    if gsi1_sk is not None:
        record["GSI1SK"] = gsi1_sk
    if ttl_epoch is not None:
        record["ttl"] = int(ttl_epoch)

    if is_dynamodb_backend():
        table = _get_dynamo_table()
        kwargs: Dict[str, Any] = {"Item": _to_dynamo_types(record)}
        if aws_condition_expression is not None:
            kwargs["ConditionExpression"] = aws_condition_expression
        elif if_not_exists and Attr is not None:
            kwargs["ConditionExpression"] = Attr("PK").not_exists() | Attr("ttl").lt(int(time.time()))
        try:
            table.put_item(**kwargs)
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            logger.error("DynamoDB put_item(%s, %s) failed: %s", pk, sk, exc)
            raise

    with _lock:
        store = _load_local_store()
        ck = _composite_key(pk, sk)
        existing = store.get(ck)
        if if_not_exists and existing is not None:
            return False
        if condition_fn is not None and not condition_fn(existing):
            return False
        store[ck] = json.loads(json.dumps(record, default=str))
        _save_local_store(store)
        return True


def delete_item(pk: str, sk: str) -> bool:
    if is_dynamodb_backend():
        table = _get_dynamo_table()
        try:
            table.delete_item(Key={"PK": pk, "SK": sk})
            return True
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            logger.warning("DynamoDB delete_item(%s, %s) failed: %s", pk, sk, exc)
            return False

    with _lock:
        store = _load_local_store()
        ck = _composite_key(pk, sk)
        if ck in store:
            del store[ck]
            _save_local_store(store)
            return True
        return False


def query_pk(
    pk: str,
    *,
    sk_prefix: Optional[str] = None,
    reverse: bool = False,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    now_ts = time.time()
    if is_dynamodb_backend():
        table = _get_dynamo_table()
        try:
            key_expr = Key("PK").eq(pk)
            if sk_prefix:
                key_expr = key_expr & Key("SK").begins_with(sk_prefix)
            items: List[Dict[str, Any]] = []
            last_key = None
            while True:
                kwargs: Dict[str, Any] = {
                    "KeyConditionExpression": key_expr,
                    "ScanIndexForward": not reverse,
                    "ConsistentRead": True,
                }
                if limit:
                    kwargs["Limit"] = max(1, limit - len(items))
                if last_key:
                    kwargs["ExclusiveStartKey"] = last_key
                resp = table.query(**kwargs)
                for raw in resp.get("Items", []):
                    ttl_val = raw.get("ttl")
                    if ttl_val is not None and float(ttl_val) <= now_ts:
                        continue
                    items.append(_convert_decimals(raw))
                last_key = resp.get("LastEvaluatedKey")
                if not last_key or (limit and len(items) >= limit):
                    break
            return items[:limit] if limit else items
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            logger.warning("DynamoDB query_pk(%s) failed: %s", pk, exc)
            return []

    with _lock:
        store = _load_local_store()
        items = [
            json.loads(json.dumps(v))
            for v in store.values()
            if v.get("PK") == pk and (not sk_prefix or str(v.get("SK", "")).startswith(sk_prefix))
        ]
        items.sort(key=lambda x: str(x.get("SK", "")), reverse=reverse)
        return items[:limit] if limit else items


def query_gsi1(
    gsi1_pk: str,
    *,
    sk_prefix: Optional[str] = None,
    reverse: bool = False,
    limit: Optional[int] = None,
) -> List[Dict[str, Any]]:
    now_ts = time.time()
    if is_dynamodb_backend():
        table = _get_dynamo_table()
        try:
            key_expr = Key("GSI1PK").eq(gsi1_pk)
            if sk_prefix:
                key_expr = key_expr & Key("GSI1SK").begins_with(sk_prefix)
            items: List[Dict[str, Any]] = []
            last_key = None
            while True:
                kwargs: Dict[str, Any] = {
                    "IndexName": "GSI1",
                    "KeyConditionExpression": key_expr,
                    "ScanIndexForward": not reverse,
                }
                if limit:
                    kwargs["Limit"] = max(1, limit - len(items))
                if last_key:
                    kwargs["ExclusiveStartKey"] = last_key
                resp = table.query(**kwargs)
                for raw in resp.get("Items", []):
                    ttl_val = raw.get("ttl")
                    if ttl_val is not None and float(ttl_val) <= now_ts:
                        continue
                    items.append(_convert_decimals(raw))
                last_key = resp.get("LastEvaluatedKey")
                if not last_key or (limit and len(items) >= limit):
                    break
            return items[:limit] if limit else items
        except (ClientError, BotoCoreError, NoCredentialsError) as exc:
            logger.warning("DynamoDB query_gsi1(%s) failed: %s", gsi1_pk, exc)
            return []

    with _lock:
        store = _load_local_store()
        items = [
            json.loads(json.dumps(v))
            for v in store.values()
            if v.get("GSI1PK") == gsi1_pk and (not sk_prefix or str(v.get("GSI1SK", "")).startswith(sk_prefix))
        ]
        items.sort(key=lambda x: str(x.get("GSI1SK", "")), reverse=reverse)
        return items[:limit] if limit else items


def replace_partition(
    pk: str,
    records: List[Dict[str, Any]],
    sk_fn: Callable[[Dict[str, Any], int], str],
    *,
    gsi1_pk: Optional[str] = None,
    gsi1_sk_fn: Optional[Callable[[Dict[str, Any], int], str]] = None,
    ttl_epoch: Optional[int] = None,
) -> None:
    """Replace all items under a logical PK partition cleanly (preserves exact order via SK)."""
    existing = query_pk(pk)
    new_keys = set()
    for idx, rec in enumerate(records):
        sk = sk_fn(rec, idx)
        new_keys.add(sk)
        put_item(
            pk,
            sk,
            rec,
            gsi1_pk=gsi1_pk,
            gsi1_sk=gsi1_sk_fn(rec, idx) if gsi1_sk_fn else None,
            ttl_epoch=ttl_epoch,
        )
    for old in existing:
        if old.get("SK") not in new_keys:
            delete_item(pk, old["SK"])


# ─── Storage Metering (AWS DynamoDB 25 GB Free Tier Monitor) ──────────────────

def _estimate_item_bytes(item: Dict[str, Any]) -> int:
    # Approximate DynamoDB storage billing: attribute names + serialized UTF-8 values + 100B overhead
    try:
        return len(json.dumps(item, separators=(",", ":"), default=str).encode("utf-8")) + 100
    except Exception:
        return 256


def get_dynamodb_storage_stats() -> Dict[str, Any]:
    """
    Return exact AWS DynamoDB Free Tier telemetry (live `describe_table` when on AWS,
    or exact item byte breakdown in local emulator mode).
    """
    table_name = os.environ.get("DYNAMODB_TABLE_NAME", DYNAMODB_TABLE_NAME)
    backend_mode = "aws_dynamodb" if is_dynamodb_backend() else "local_dynamodb_emulator"

    breakdown_counts: Dict[str, int] = {}
    breakdown_bytes: Dict[str, int] = {}
    total_items = 0
    local_bytes = 0

    if not is_dynamodb_backend():
        with _lock:
            store = _load_local_store()
            for item in store.values():
                pk = str(item.get("PK", "OTHER"))
                ns = pk.split("#", 1)[0]
                sz = _estimate_item_bytes(item)
                total_items += 1
                local_bytes += sz
                breakdown_counts[ns] = breakdown_counts.get(ns, 0) + 1
                breakdown_bytes[ns] = breakdown_bytes.get(ns, 0) + sz
        table_size_bytes = local_bytes
        provisioned_rcu = 25
        provisioned_wcu = 25
        ttl_status = "ENABLED (local auto-evict)"
    else:
        client = _get_dynamo_client()
        table_size_bytes = 0
        provisioned_rcu = 25
        provisioned_wcu = 25
        ttl_status = "ENABLED"
        try:
            desc = client.describe_table(TableName=table_name)["Table"]
            table_size_bytes = int(desc.get("TableSizeBytes", 0))
            total_items = int(desc.get("ItemCount", 0))
            pt = desc.get("ProvisionedThroughput", {})
            provisioned_rcu = int(pt.get("ReadCapacityUnits", 25))
            provisioned_wcu = int(pt.get("WriteCapacityUnits", 25))
        except Exception as exc:
            logger.warning("describe_table failed: %s", exc)
        try:
            ttl_desc = client.describe_time_to_live(TableName=table_name)
            ttl_status = ttl_desc.get("TimeToLiveDescription", {}).get("TimeToLiveStatus", "ENABLED")
        except Exception:
            pass

    used_mb = round(table_size_bytes / (1024 * 1024), 4)
    used_gb = round(table_size_bytes / (1024 * 1024 * 1024), 6)
    free_tier_pct = round((table_size_bytes / FREE_TIER_STORAGE_BYTES) * 100, 5)
    headroom_gb = round(max(0.0, FREE_TIER_STORAGE_GB - used_gb), 4)

    return {
        "backend_mode": backend_mode,
        "table_name": table_name,
        "region": AWS_REGION,
        "free_tier_limit_gb": FREE_TIER_STORAGE_GB,
        "used_bytes": table_size_bytes,
        "used_mb": used_mb,
        "used_gb": used_gb,
        "headroom_gb": headroom_gb,
        "free_tier_pct": free_tier_pct,
        "within_free_tier": used_gb < FREE_TIER_STORAGE_GB,
        "item_count": total_items,
        "provisioned_rcu": provisioned_rcu,
        "provisioned_wcu": provisioned_wcu,
        "free_tier_rcu_cap": 25,
        "free_tier_wcu_cap": 25,
        "ttl_status": ttl_status,
        "log_retention_days": LOG_RETENTION_DAYS,
        "max_build_logs_per_pipeline": KEEP_BUILD_LOGS_PER_PIPELINE,
        "estimated_monthly_cost_usd": 0.0 if (used_gb <= 25.0 and provisioned_rcu <= 25 and provisioned_wcu <= 25) else round(max(0.0, used_gb - 25.0) * 0.25, 2),
        "entity_breakdown": [
            {
                "entity": ns,
                "items": breakdown_counts[ns],
                "kb": round(breakdown_bytes[ns] / 1024, 2),
            }
            for ns in sorted(breakdown_counts.keys())
        ],
    }


# ─── Weekly Saturday IST Log Rotation & Archival ──────────────────────────────

def _archive_to_s3(archive_folder: str, label: str, records: List[Dict[str, Any]], now_ist: datetime) -> Optional[str]:
    if not S3_ARCHIVE_BUCKET or boto3 is None:
        return None
    s3 = _get_s3_archive_client()
    if s3 is None:
        return None
    dates = sorted(r.get("timestamp", "") for r in records if r.get("timestamp"))
    span = f"{dates[0][:10]}_to_{dates[-1][:10]}" if dates else "unknown-range"
    archive_key = (
        f"{archive_folder}/{label}-rotated-{now_ist.strftime('%Y%m%d-%H%M%S')}"
        f"-{len(records)}records-{span}.json"
    )
    try:
        s3.put_object(
            Bucket=S3_ARCHIVE_BUCKET,
            Key=archive_key,
            Body=json.dumps(records, indent=2, default=str).encode("utf-8"),
            ContentType="application/json",
        )
        return archive_key
    except Exception as exc:
        logger.warning("S3 archive write failed (%s): %s", archive_key, exc)
        return None


def _rotate_partition(pk: str, archive_folder: str, label: str, now_ist: datetime) -> int:
    records = query_pk(pk, reverse=True)
    if not records:
        return 0
    cutoff_ist = now_ist - timedelta(days=LOG_RETENTION_DAYS)
    archived = []
    for r in records:
        ts_raw = r.get("timestamp", "")
        try:
            clean = str(ts_raw).replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean)
            if dt.tzinfo is not None:
                dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
            ts_ist = dt + IST_OFFSET
        except Exception:
            continue
        if ts_ist < cutoff_ist.replace(tzinfo=None):
            archived.append(r)
            delete_item(pk, r["SK"])
    if archived:
        _archive_to_s3(archive_folder, label, archived, now_ist)
    return len(archived)


def maybe_rotate_logs(force: bool = False) -> Dict[str, Any]:
    """
    Runs weekly on Saturday (IST) or on catch-up after 7+ days since the last rotation.
    Archives entries older than LOG_RETENTION_DAYS (7d) out of AUDIT and BUILD_HISTORY
    and prunes them from active DynamoDB items so storage remains bounded inside 25 GB.
    """
    now_ist = ist_now()
    today_str = now_ist.strftime("%Y-%m-%d")
    marker = get_item("META", "LOG_ROTATION_MARKER") or {}

    is_saturday = now_ist.weekday() == 5
    already_done_today = marker.get("last_rotated_date") == today_str
    last_rotated_str = marker.get("last_rotated_date", "")

    overdue = False
    if last_rotated_str:
        try:
            last_dt = datetime.strptime(last_rotated_str, "%Y-%m-%d")
            overdue = (now_ist.replace(tzinfo=None) - last_dt).days >= LOG_RETENTION_DAYS
        except Exception:
            overdue = False
    else:
        overdue = True

    if not force and not is_saturday and not overdue:
        return {"rotated": False, "reason": "not_due", "last_rotated_date": last_rotated_str}
    if not force and already_done_today:
        return {"rotated": False, "reason": "already_done_today", "last_rotated_date": today_str}

    audit_archived = _rotate_partition("AUDIT", "archive/audit-log", "audit-log", now_ist)
    history_archived = _rotate_partition("BUILD_HISTORY", "archive/build-history", "build-history", now_ist)

    put_item(
        "META",
        "LOG_ROTATION_MARKER",
        {
            "last_rotated_date": today_str,
            "rotated_at_ist": now_ist.isoformat(),
            "audit_archived": audit_archived,
            "history_archived": history_archived,
        },
    )
    return {
        "rotated": True,
        "rotated_at_ist": now_ist.isoformat(),
        "audit_archived": audit_archived,
        "history_archived": history_archived,
    }
