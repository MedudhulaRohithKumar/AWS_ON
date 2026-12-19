"""
Xenon AWS WAFv2 & CloudFront Traffic Telemetry Service
======================================================
Fetches per-URL traffic counts & security metrics from:
  - AWS CloudFront (`AWS/CloudFront` in `us-east-1`):
      Requests, BytesDownloaded, BytesUploaded, 4xxErrorRate, 5xxErrorRate, TotalErrorRate
  - AWS WAFv2 (`AWS/WAFV2` — CLOUDFRONT scope in `us-east-1`, REGIONAL in target region):
      AllowedRequests, BlockedRequests, CountedRequests,
      CaptchaRequests / Passed / Failed, ChallengeRequests / Passed / Failed,
      and per-Managed Rule Group breakdown.

Caches fetched snapshots in DynamoDB (`PK="TRAFFIC_CACHE"`) for 5 minutes to protect
CloudWatch API quotas and AWS free-tier budgets. Falls back to deterministic URL-seeded
telemetry in local/sandbox mode clearly tagged as `local_sandbox`.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import logging
import os
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
import uuid

try:
    import boto3  # type: ignore
    from botocore.config import Config  # type: ignore
except ImportError:
    boto3 = None
    Config = None

from services.aws_service import is_aws_live
from services.dynamo_service import delete_item, get_item, put_item, query_pk

logger = logging.getLogger(__name__)

_BOTO_CFG = (
    Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"})
    if Config is not None
    else None
)

TRAFFIC_CACHE_TTL_SECONDS = 300  # 5 minutes

RANGE_CONFIG = {
    "1h": {"hours": 1, "period": 300, "buckets": 12, "label": "Last 1 Hour"},
    "6h": {"hours": 6, "period": 1800, "buckets": 12, "label": "Last 6 Hours"},
    "24h": {"hours": 24, "period": 3600, "buckets": 24, "label": "Last 24 Hours"},
    "7d": {"hours": 168, "period": 21600, "buckets": 14, "label": "Last 7 Days"},
}

DEFAULT_MONITORS: List[Dict[str, Any]] = [
    {
        "id": "mon-builds-uat",
        "label": "UAT Builds Console",
        "url": "https://builds-uat.shrituljabhavani.org",
        "environment": "UAT",
        "waf_scope": "CLOUDFRONT",
        "web_acl_name": "xenon-uat-cloudfront-acl",
        "distribution_id": "",
        "region": "us-east-1",
    },
    {
        "id": "mon-api-uat",
        "label": "Core Payments API (UAT)",
        "url": "https://api-uat.xenon.internal",
        "environment": "UAT",
        "waf_scope": "REGIONAL",
        "web_acl_name": "xenon-api-regional-acl",
        "distribution_id": "",
        "region": "ap-south-1",
    },
    {
        "id": "mon-web-dev",
        "label": "Dev Frontend Sandbox",
        "url": "https://dev-web.xenon.internal",
        "environment": "DEV",
        "waf_scope": "CLOUDFRONT",
        "web_acl_name": "xenon-dev-edge-acl",
        "distribution_id": "",
        "region": "us-east-1",
    },
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_url(raw_url: str) -> str:
    val = (raw_url or "").strip()
    if not val:
        return ""
    if not val.startswith(("http://", "https://")):
        val = "https://" + val
    return val


def extract_host(url: str) -> str:
    try:
        parsed = urlparse(normalize_url(url))
        return (parsed.hostname or url).lower()
    except Exception:
        return url.lower()


def list_monitors() -> List[Dict[str, Any]]:
    rows = query_pk("TRAFFIC_MONITORS", sk_prefix="URL#") or []
    cleaned = [
        {k: v for k, v in r.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK", "ttl")}
        for r in rows
    ]
    if not cleaned:
        for m in DEFAULT_MONITORS:
            item = {**m, "created_at": _now_iso(), "created_by": "system"}
            put_item("TRAFFIC_MONITORS", f"URL#{m['id']}", item)
            cleaned.append(item)
    cleaned.sort(key=lambda x: x.get("created_at", ""))
    return cleaned


def save_monitor(data: Dict[str, Any], created_by: str) -> Dict[str, Any]:
    url = normalize_url(data.get("url", ""))
    host = extract_host(url)
    mon_id = data.get("id") or f"mon-{uuid.uuid4().hex[:8]}"
    item = {
        "id": mon_id,
        "label": (data.get("label") or host).strip(),
        "url": url,
        "host": host,
        "environment": (data.get("environment") or "UAT").upper(),
        "waf_scope": (data.get("waf_scope") or "CLOUDFRONT").upper(),
        "web_acl_name": (data.get("web_acl_name") or "").strip(),
        "distribution_id": (data.get("distribution_id") or "").strip(),
        "region": (data.get("region") or ("us-east-1" if str(data.get("waf_scope", "CLOUDFRONT")).upper() == "CLOUDFRONT" else os.environ.get("AWS_REGION", "ap-south-1"))).strip(),
        "created_at": _now_iso(),
        "created_by": created_by,
    }
    put_item("TRAFFIC_MONITORS", f"URL#{mon_id}", item)
    return item


def delete_monitor(monitor_id: str) -> bool:
    return delete_item("TRAFFIC_MONITORS", f"URL#{monitor_id}")


def _resolve_cloudfront_dist_id(host: str, explicit_id: str = "") -> Optional[str]:
    if explicit_id:
        return explicit_id
    if not is_aws_live() or boto3 is None:
        return None
    try:
        cf = boto3.client("cloudfront", config=_BOTO_CFG)
        paginator = cf.get_paginator("list_distributions")
        for page in paginator.paginate():
            dist_list = page.get("DistributionList", {}).get("Items", [])
            for d in dist_list:
                domain = (d.get("DomainName") or "").lower()
                aliases = [str(a).lower() for a in (d.get("Aliases", {}).get("Items") or [])]
                if host == domain or host in aliases:
                    return d.get("Id")
    except Exception as exc:
        logger.warning("CloudFront list_distributions failed for %s: %s", host, exc)
    return None


def _build_sandbox_metrics(url: str, host: str, range_key: str, web_acl_name: str, dist_id: str, waf_scope: str) -> Dict[str, Any]:
    cfg = RANGE_CONFIG.get(range_key, RANGE_CONFIG["24h"])
    hours = cfg["hours"]
    seed_int = int(hashlib.sha256(f"{host}:{range_key}".encode("utf-8")).hexdigest()[:8], 16)
    base_rps = 8 + (seed_int % 42)
    scale = hours * 3600
    total_req = int(base_rps * (scale / (6 if hours >= 24 else 4)))
    if total_req < 1200:
        total_req = 1200 + (seed_int % 2400)

    blocked = int(total_req * (0.045 + (seed_int % 35) / 1000.0))
    counted = int(total_req * (0.018 + (seed_int % 15) / 1000.0))
    captcha_total = int(total_req * (0.014 + (seed_int % 12) / 1000.0))
    captcha_passed = int(captcha_total * 0.78)
    captcha_failed = max(0, captcha_total - captcha_passed)
    challenge_total = int(total_req * (0.021 + (seed_int % 10) / 1000.0))
    challenge_passed = int(challenge_total * 0.86)
    challenge_failed = max(0, challenge_total - challenge_passed)
    allowed = max(0, total_req - blocked)

    # Managed Rule Group hits
    rule_shares = [
        ("AWSManagedRulesCommonRuleSet", "Block", 0.34),
        ("AWSManagedRulesBotControlRuleSet", "CAPTCHA", 0.24),
        ("AWSManagedRulesKnownBadInputsRuleSet", "Block", 0.16),
        ("AWSManagedRulesSQLiRuleSet", "Block", 0.10),
        ("AWSManagedRulesAmazonIpReputationList", "Block", 0.09),
        ("XenonRateLimitRule-2000req5m", "Challenge", 0.07),
    ]
    waf_incidents = blocked + captcha_failed + challenge_failed + counted
    managed_rules = []
    for name, action, share in rule_shares:
        hits = max(1, int(waf_incidents * share))
        managed_rules.append({
            "rule_name": name,
            "action": action,
            "hits": hits,
            "pct_of_events": round(share * 100, 1),
        })

    # CloudFront status distribution & bandwidth
    err_4xx_rate = round(1.2 + (seed_int % 21) / 10.0, 2)
    err_5xx_rate = round(0.08 + (seed_int % 9) / 25.0, 2)
    cf_4xx = int(total_req * (err_4xx_rate / 100.0))
    cf_5xx = int(total_req * (err_5xx_rate / 100.0))
    cf_3xx = int(total_req * 0.064)
    cf_2xx = max(0, total_req - cf_4xx - cf_5xx - cf_3xx)
    bytes_down_gb = round((total_req * (38 + (seed_int % 30))) / (1024 * 1024), 2)
    bytes_up_gb = round(bytes_down_gb * 0.09, 2)
    cache_hit_pct = round(79.4 + (seed_int % 160) / 10.0, 1)

    now = datetime.now(timezone.utc)
    timeline = []
    bucket_count = cfg["buckets"]
    step = timedelta(seconds=cfg["period"])
    for idx in range(bucket_count):
        ts = now - step * (bucket_count - 1 - idx)
        wave = 0.72 + ((idx * 3 + seed_int) % 9) * 0.085
        b_req = int((total_req / bucket_count) * wave)
        b_blk = int((blocked / bucket_count) * (0.65 + ((idx * 5 + seed_int) % 7) * 0.14))
        b_chal = int(((captcha_total + challenge_total) / bucket_count) * wave)
        timeline.append({
            "label": ts.strftime("%H:%M") if hours <= 24 else ts.strftime("%b %d"),
            "requests": b_req,
            "allowed": max(0, b_req - b_blk),
            "blocked": b_blk,
            "challenges": b_chal,
        })

    return {
        "source": "local_sandbox",
        "source_note": "Simulated URL telemetry (enable AWS_LIVE_MODE=true with IAM permissions for live AWS/WAFV2 & AWS/CloudFront metrics)",
        "url": url,
        "host": host,
        "range": range_key,
        "range_label": cfg["label"],
        "fetched_at": _now_iso(),
        "cached": False,
        "waf": {
            "scope": waf_scope,
            "web_acl_name": web_acl_name or f"xenon-{host.split('.')[0]}-acl",
            "total_requests": total_req,
            "allowed_requests": allowed,
            "blocked_requests": blocked,
            "counted_requests": counted,
            "managed_rule_matches": sum(r["hits"] for r in managed_rules),
            "captcha_requests": captcha_total,
            "captcha_passed": captcha_passed,
            "captcha_failed": captcha_failed,
            "challenge_requests": challenge_total,
            "challenge_passed": challenge_passed,
            "challenge_failed": challenge_failed,
            "block_rate_pct": round((blocked / max(1, total_req)) * 100, 2),
            "managed_rules": managed_rules,
        },
        "cloudfront": {
            "distribution_id": dist_id or f"E{hashlib.md5(host.encode()).hexdigest()[:12].upper()}",
            "total_requests": total_req,
            "requests_2xx": cf_2xx,
            "requests_3xx": cf_3xx,
            "requests_4xx": cf_4xx,
            "requests_5xx": cf_5xx,
            "error_4xx_rate_pct": err_4xx_rate,
            "error_5xx_rate_pct": err_5xx_rate,
            "total_error_rate_pct": round(err_4xx_rate + err_5xx_rate, 2),
            "bytes_downloaded_gb": bytes_down_gb,
            "bytes_uploaded_gb": bytes_up_gb,
            "cache_hit_ratio_pct": cache_hit_pct,
        },
        "timeline": timeline,
    }


def fetch_url_traffic(
    url: str,
    *,
    range_key: str = "24h",
    web_acl_name: str = "",
    distribution_id: str = "",
    waf_scope: str = "CLOUDFRONT",
    region: str = "us-east-1",
    force_refresh: bool = False,
) -> Dict[str, Any]:
    norm_url = normalize_url(url)
    host = extract_host(norm_url)
    rng = range_key if range_key in RANGE_CONFIG else "24h"
    scope = waf_scope.upper() if waf_scope.upper() in ("CLOUDFRONT", "REGIONAL") else "CLOUDFRONT"

    cache_sk = hashlib.sha256(f"{host}|{rng}|{web_acl_name}|{distribution_id}|{scope}".encode()).hexdigest()[:20]
    if not force_refresh:
        cached = get_item("TRAFFIC_CACHE", cache_sk)
        if cached and isinstance(cached.get("payload"), dict):
            return {**cached["payload"], "cached": True}

    payload: Optional[Dict[str, Any]] = None
    live_error: Optional[str] = None

    if is_aws_live() and boto3 is not None:
        cfg = RANGE_CONFIG[rng]
        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(hours=cfg["hours"])
        period = cfg["period"]
        cf_dist_id = _resolve_cloudfront_dist_id(host, distribution_id)
        cw_region = "us-east-1" if scope == "CLOUDFRONT" else (region or os.environ.get("AWS_REGION", "ap-south-1"))

        try:
            cw_cf = boto3.client("cloudwatch", region_name="us-east-1", config=_BOTO_CFG)
            cf_data = {
                "distribution_id": cf_dist_id or "Not matched",
                "total_requests": 0,
                "requests_2xx": 0,
                "requests_3xx": 0,
                "requests_4xx": 0,
                "requests_5xx": 0,
                "error_4xx_rate_pct": 0.0,
                "error_5xx_rate_pct": 0.0,
                "total_error_rate_pct": 0.0,
                "bytes_downloaded_gb": 0.0,
                "bytes_uploaded_gb": 0.0,
                "cache_hit_ratio_pct": 0.0,
            }
            if cf_dist_id:
                dims = [
                    {"Name": "DistributionId", "Value": cf_dist_id},
                    {"Name": "Region", "Value": "Global"},
                ]
                cf_queries = [
                    ("req", "Requests", "Sum"),
                    ("bdown", "BytesDownloaded", "Sum"),
                    ("bup", "BytesUploaded", "Sum"),
                    ("e4", "4xxErrorRate", "Average"),
                    ("e5", "5xxErrorRate", "Average"),
                    ("etot", "TotalErrorRate", "Average"),
                ]
                resp_cf = cw_cf.get_metric_data(
                    MetricDataQueries=[
                        {
                            "Id": qid,
                            "MetricStat": {
                                "Metric": {"Namespace": "AWS/CloudFront", "MetricName": mname, "Dimensions": dims},
                                "Period": period,
                                "Stat": stat,
                            },
                            "ReturnData": True,
                        }
                        for qid, mname, stat in cf_queries
                    ],
                    StartTime=start_dt,
                    EndTime=end_dt,
                )
                cf_map = {r["Id"]: (r.get("Values") or []) for r in resp_cf.get("MetricDataResults", [])}
                tot_req = int(sum(cf_map.get("req", [])))
                e4 = round(sum(cf_map["e4"]) / len(cf_map["e4"]), 2) if cf_map.get("e4") else 0.0
                e5 = round(sum(cf_map["e5"]) / len(cf_map["e5"]), 2) if cf_map.get("e5") else 0.0
                et = round(sum(cf_map["etot"]) / len(cf_map["etot"]), 2) if cf_map.get("etot") else round(e4 + e5, 2)
                cf_4xx = int(tot_req * (e4 / 100.0))
                cf_5xx = int(tot_req * (e5 / 100.0))
                cf_data.update({
                    "total_requests": tot_req,
                    "requests_2xx": max(0, tot_req - cf_4xx - cf_5xx),
                    "requests_4xx": cf_4xx,
                    "requests_5xx": cf_5xx,
                    "error_4xx_rate_pct": e4,
                    "error_5xx_rate_pct": e5,
                    "total_error_rate_pct": et,
                    "bytes_downloaded_gb": round(sum(cf_map.get("bdown", [])) / (1024 ** 3), 3),
                    "bytes_uploaded_gb": round(sum(cf_map.get("bup", [])) / (1024 ** 3), 3),
                })

            cw_waf = boto3.client("cloudwatch", region_name=cw_region, config=_BOTO_CFG)
            waf_dims = [{"Name": "WebACL", "Value": web_acl_name}, {"Name": "Rule", "Value": "ALL"}]
            if scope == "REGIONAL":
                waf_dims.append({"Name": "Region", "Value": cw_region})
            waf_metrics = [
                ("allowed", "AllowedRequests"),
                ("blocked", "BlockedRequests"),
                ("counted", "CountedRequests"),
                ("cap_req", "CaptchaRequests"),
                ("cap_ok", "CaptchaPassed"),
                ("cap_fail", "CaptchaFailed"),
                ("ch_req", "ChallengeRequests"),
                ("ch_ok", "ChallengePassed"),
                ("ch_fail", "ChallengeFailed"),
            ]
            waf_vals: Dict[str, List[float]] = {k: [] for k, _ in waf_metrics}
            waf_ts: List[datetime] = []
            if web_acl_name:
                resp_w = cw_waf.get_metric_data(
                    MetricDataQueries=[
                        {
                            "Id": qid,
                            "MetricStat": {
                                "Metric": {"Namespace": "AWS/WAFV2", "MetricName": mname, "Dimensions": waf_dims},
                                "Period": period,
                                "Stat": "Sum",
                            },
                            "ReturnData": True,
                        }
                        for qid, mname in waf_metrics
                    ],
                    StartTime=start_dt,
                    EndTime=end_dt,
                )
                for r in resp_w.get("MetricDataResults", []):
                    waf_vals[r["Id"]] = list(r.get("Values") or [])
                    if r["Id"] == "allowed" and r.get("Timestamps"):
                        waf_ts = list(r["Timestamps"])

            allowed = int(sum(waf_vals["allowed"]))
            blocked = int(sum(waf_vals["blocked"]))
            counted = int(sum(waf_vals["counted"]))
            tot_waf = allowed + blocked
            timeline = []
            if waf_ts:
                pairs = sorted(zip(waf_ts, waf_vals["allowed"]), key=lambda x: x[0])
                for idx, (ts, a_val) in enumerate(pairs):
                    b_val = int(waf_vals["blocked"][idx]) if idx < len(waf_vals["blocked"]) else 0
                    c_val = int((waf_vals["cap_req"][idx] if idx < len(waf_vals["cap_req"]) else 0) + (waf_vals["ch_req"][idx] if idx < len(waf_vals["ch_req"]) else 0))
                    timeline.append({
                        "label": ts.strftime("%H:%M") if cfg["hours"] <= 24 else ts.strftime("%b %d"),
                        "requests": int(a_val) + b_val,
                        "allowed": int(a_val),
                        "blocked": b_val,
                        "challenges": c_val,
                    })

            if cf_dist_id or web_acl_name:
                payload = {
                    "source": "aws_waf_cloudfront_live",
                    "source_note": f"Live CloudWatch telemetry from AWS/WAFV2 ({cw_region}) & AWS/CloudFront (us-east-1)",
                    "url": norm_url,
                    "host": host,
                    "range": rng,
                    "range_label": cfg["label"],
                    "fetched_at": _now_iso(),
                    "cached": False,
                    "waf": {
                        "scope": scope,
                        "web_acl_name": web_acl_name or "Not specified",
                        "total_requests": tot_waf,
                        "allowed_requests": allowed,
                        "blocked_requests": blocked,
                        "counted_requests": counted,
                        "managed_rule_matches": blocked + counted,
                        "captcha_requests": int(sum(waf_vals["cap_req"])),
                        "captcha_passed": int(sum(waf_vals["cap_ok"])),
                        "captcha_failed": int(sum(waf_vals["cap_fail"])),
                        "challenge_requests": int(sum(waf_vals["ch_req"])),
                        "challenge_passed": int(sum(waf_vals["ch_ok"])),
                        "challenge_failed": int(sum(waf_vals["ch_fail"])),
                        "block_rate_pct": round((blocked / max(1, tot_waf)) * 100, 2),
                        "managed_rules": [],
                    },
                    "cloudfront": cf_data,
                    "timeline": timeline,
                }
        except Exception as exc:
            live_error = str(exc)
            logger.warning("Live WAF/CloudFront query failed for %s: %s", host, exc)

    if payload is None:
        payload = _build_sandbox_metrics(norm_url, host, rng, web_acl_name, distribution_id, scope)
        if live_error:
            payload["source_note"] = f"AWS live fetch failed ({live_error}); showing local sandbox view."

    put_item("TRAFFIC_CACHE", cache_sk, {"payload": payload}, ttl_epoch=int(time.time()) + TRAFFIC_CACHE_TTL_SECONDS)
    return payload
