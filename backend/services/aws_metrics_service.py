"""
Xenon Dynamic AWS Metrics & Inbuilt Cost Engine
===============================================
Dynamically fetches:
  1. CloudWatch EC2 & RDS telemetry (`cloudwatch:GetMetricData`) when live,
     falling back to deterministic fleet state telemetry when local/offline.
  2. AWS Cost Explorer MTD costs (`ce:GetCostAndUsage`) cached 6 hours in DynamoDB
     so frequent dashboard refreshes never multiply Cost Explorer API fees.
  3. Live fleet spend & auto-sleep FinOps savings calculated from active servers,
     on-demand AWS ap-south-1 instance/RDS rates, and non-prod hibernation hours.
  4. Inbuilt AWS hosting cost breakdown for Xenon itself (8 separate Lambda
     microservices + DynamoDB 25 GB Free Tier + HTTP API Gateway + CloudWatch +
     SES + S3/CloudFront).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import os
import time
from typing import Any, Dict, List, Optional

try:
    import boto3  # type: ignore
    from botocore.config import Config  # type: ignore
except ImportError:
    boto3 = None
    Config = None

from services.aws_service import _normalize_region, is_aws_live
from services.dynamo_service import get_dynamodb_storage_stats, get_item, put_item
from services.s3_service import get_all_pipelines, get_all_servers, get_all_users

logger = logging.getLogger(__name__)

_BOTO_CFG = (
    Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"})
    if Config is not None
    else None
)

COST_CACHE_TTL_SECONDS = 6 * 3600

# Representative AWS On-Demand Hourly Rates (USD/hr, ap-south-1 / us-east-1 normalized)
AWS_HOURLY_RATES: Dict[str, float] = {
    "t4g.micro": 0.0084,
    "t4g.small": 0.0168,
    "t4g.medium": 0.0336,
    "t4g.large": 0.0672,
    "t4g.xlarge": 0.1344,
    "t3.micro": 0.0104,
    "t3.small": 0.0208,
    "t3.medium": 0.0416,
    "t3.large": 0.0832,
    "t3.xlarge": 0.1664,
    "m6i.large": 0.0960,
    "c6g.xlarge": 0.1360,
    "c6g.2xlarge": 0.2720,
    "g5.xlarge": 1.0060,
    "db.t3.micro": 0.0180,
    "db.t3.medium": 0.0720,
    "db.t4g.medium": 0.0650,
    "db.t4g.large": 0.1300,
    "db.r6g.large": 0.2600,
}

LAMBDA_ARCHITECTURE_MANIFEST: List[Dict[str, Any]] = [
    {
        "function": "xenon-auth-owner-fn",
        "handler": "lambdas.auth_owner_lambda.lambda_handler",
        "routes": ["/api/auth/*", "/api/owner/*", "/api/admin/*"],
        "memory_mb": 256,
        "timeout_s": 15,
        "trigger": "HTTP API + Saturday IST EventBridge Rotation",
    },
    {
        "function": "xenon-servers-fn",
        "handler": "lambdas.servers_lambda.lambda_handler",
        "routes": ["/api/servers/*", "/api/extensions/*"],
        "memory_mb": 256,
        "timeout_s": 25,
        "trigger": "HTTP API + EventBridge Expiry Scheduler",
    },
    {
        "function": "xenon-pipelines-fn",
        "handler": "lambdas.pipelines_lambda.lambda_handler",
        "routes": ["/api/pipelines/*", "/api/jenkins-action"],
        "memory_mb": 512,
        "timeout_s": 30,
        "trigger": "HTTP API + Jenkinsfile HMAC Webhooks",
    },
    {
        "function": "xenon-workflows-fn",
        "handler": "lambdas.workflows_lambda.lambda_handler",
        "routes": ["/api/workflows/*"],
        "memory_mb": 256,
        "timeout_s": 15,
        "trigger": "HTTP API",
    },
    {
        "function": "xenon-ai-doctor-fn",
        "handler": "lambdas.ai_doctor_lambda.lambda_handler",
        "routes": ["/api/ai-doctor/*"],
        "memory_mb": 512,
        "timeout_s": 25,
        "trigger": "HTTP API",
    },
    {
        "function": "xenon-logs-fn",
        "handler": "lambdas.logs_lambda.lambda_handler",
        "routes": ["/api/logs/*"],
        "memory_mb": 256,
        "timeout_s": 15,
        "trigger": "HTTP API",
    },
    {
        "function": "xenon-metrics-cost-fn",
        "handler": "lambdas.metrics_cost_lambda.lambda_handler",
        "routes": ["/api/metrics/*"],
        "memory_mb": 256,
        "timeout_s": 20,
        "trigger": "HTTP API (CloudWatch + 6h Cached Cost Explorer)",
    },
    {
        "function": "xenon-traffic-fn",
        "handler": "lambdas.traffic_lambda.lambda_handler",
        "routes": ["/api/traffic/*"],
        "memory_mb": 256,
        "timeout_s": 20,
        "trigger": "HTTP API (AWS WAFv2 + CloudFront CloudWatch)",
    },
    {
        "function": "xenon-codecommit-fn",
        "handler": "lambdas.codecommit_lambda.lambda_handler",
        "routes": ["/api/codecommit/*"],
        "memory_mb": 256,
        "timeout_s": 25,
        "trigger": "HTTP API (CodeCommit PR + CodePipeline + SES)",
    },
    {
        "function": "xenon-settings-fn",
        "handler": "lambdas.settings_lambda.lambda_handler",
        "routes": ["/api/settings/*", "/api/search", "/api/public/*"],
        "memory_mb": 256,
        "timeout_s": 15,
        "trigger": "HTTP API",
    },
]


def _resolve_hourly_rate(server: Dict[str, Any]) -> float:
    explicit = server.get("hourly_cost")
    if explicit and float(explicit) > 0:
        return round(float(explicit), 4)
    cls_name = str(server.get("instance_class") or "").strip().lower()
    if cls_name in AWS_HOURLY_RATES:
        return AWS_HOURLY_RATES[cls_name]
    return 0.0720 if server.get("type") == "RDS" else 0.0672


def fetch_cloudwatch_fleet_metrics(servers: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Query CloudWatch CPUUtilization across EC2 & RDS resources when running with AWS IAM.
    """
    live = is_aws_live()
    per_instance_cpu: Dict[str, float] = {}
    source = "local_sandbox"

    if live and boto3 is not None and servers:
        end_dt = datetime.now(timezone.utc)
        start_dt = end_dt - timedelta(minutes=20)
        by_region: Dict[str, List[Dict[str, Any]]] = {}
        for s in servers:
            if not s.get("is_active", True):
                continue
            by_region.setdefault(_normalize_region(s.get("region")), []).append(s)

        for reg, group in by_region.items():
            queries = []
            id_map = {}
            for idx, srv in enumerate(group[:40]):
                qid = f"m_{idx}"
                id_map[qid] = srv["instance_id"]
                ns = "AWS/RDS" if srv.get("type") == "RDS" else "AWS/EC2"
                dim_name = "DBInstanceIdentifier" if srv.get("type") == "RDS" else "InstanceId"
                queries.append({
                    "Id": qid,
                    "MetricStat": {
                        "Metric": {
                            "Namespace": ns,
                            "MetricName": "CPUUtilization",
                            "Dimensions": [{"Name": dim_name, "Value": srv["instance_id"]}],
                        },
                        "Period": 300,
                        "Stat": "Average",
                    },
                    "ReturnData": True,
                })
            if not queries:
                continue
            try:
                cw = boto3.client("cloudwatch", region_name=reg, config=_BOTO_CFG)
                resp = cw.get_metric_data(MetricDataQueries=queries, StartTime=start_dt, EndTime=end_dt)
                for res in resp.get("MetricDataResults", []):
                    vals = res.get("Values") or []
                    if vals:
                        per_instance_cpu[id_map[res["Id"]]] = round(float(vals[0]), 1)
                source = "aws_cloudwatch_live"
            except Exception as exc:
                logger.warning("CloudWatch GetMetricData(%s) failed: %s", reg, exc)

    running_cpus = []
    ram_pcts = []
    total_vcpu = 0
    total_ram_gb = 0
    cpu_candidates: List[Dict[str, Any]] = []
    for s in servers:
        if not s.get("is_active", True):
            continue
        status = s.get("status_override") or ("available" if s.get("type") == "RDS" else "running")
        is_up = status in ("running", "available", "pending")
        total_vcpu += int(s.get("vcpu", 2))
        total_ram_gb += int(s.get("ram_gb", 8))
        if is_up:
            cpu_val = round(per_instance_cpu.get(s["instance_id"], float(s.get("cpu_pct", 24))), 1)
            ram_val = round(float(s.get("ram_pct", 42)), 1)
            running_cpus.append(cpu_val)
            ram_pcts.append(ram_val)
            cpu_candidates.append({
                "id": s.get("id", s["instance_id"]),
                "display_name": s.get("display_name", s["instance_id"]),
                "instance_id": s["instance_id"],
                "type": s.get("type", "EC2"),
                "environment": (s.get("environment") or "UAT").upper(),
                "region": s.get("region", "ap-south-1"),
                "instance_class": s.get("instance_class", ""),
                "cpu_pct": cpu_val,
                "ram_pct": ram_val,
                "status": status,
            })

    cpu_candidates.sort(key=lambda x: x["cpu_pct"], reverse=True)
    avg_cpu = round(sum(running_cpus) / len(running_cpus), 1) if running_cpus else 0.0
    avg_ram = round(sum(ram_pcts) / len(ram_pcts), 1) if ram_pcts else 0.0

    return {
        "telemetry_source": source,
        "region": os.environ.get("AWS_REGION", "ap-south-1"),
        "avg_cpu_pct": avg_cpu,
        "avg_ram_pct": avg_ram,
        "total_vcpu": total_vcpu,
        "total_ram_gb": total_ram_gb,
        "per_instance_cpu": per_instance_cpu,
        "top_cpu_server": cpu_candidates[0] if cpu_candidates else None,
        "cpu_leaderboard": cpu_candidates[:5],
    }


def fetch_cost_explorer_mtd(force_refresh: bool = False) -> Dict[str, Any]:
    """
    Fetch Month-To-Date AWS spend grouped by SERVICE from Cost Explorer (`ce:GetCostAndUsage`).
    Results are cached in DynamoDB for 6 hours (`COST_CACHE#MTD`) to prevent Cost Explorer's
    $0.01/request billing from compounding across dashboard polls.
    """
    if not force_refresh:
        cached = get_item("COST_CACHE", "MTD")
        if cached and isinstance(cached.get("payload"), dict):
            return {**cached["payload"], "cached": True}

    now = datetime.now(timezone.utc)
    month_start = now.strftime("%Y-%m-01")
    tomorrow = (now + timedelta(days=1)).strftime("%Y-%m-%d")

    payload: Optional[Dict[str, Any]] = None
    if is_aws_live() and boto3 is not None:
        try:
            ce = boto3.client("ce", region_name="us-east-1", config=_BOTO_CFG)
            resp = ce.get_cost_and_usage(
                TimePeriod={"Start": month_start, "End": tomorrow},
                Granularity="MONTHLY",
                Metrics=["UnblendedCost"],
                GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
            )
            services = []
            total = 0.0
            for period in resp.get("ResultsByTime", []):
                for grp in period.get("Groups", []):
                    amt = float(grp["Metrics"]["UnblendedCost"]["Amount"])
                    total += amt
                    if amt >= 0.005:
                        services.append({
                            "service": grp["Keys"][0],
                            "amount_usd": round(amt, 2),
                        })
            services.sort(key=lambda x: x["amount_usd"], reverse=True)
            payload = {
                "source": "aws_cost_explorer_live",
                "period_start": month_start,
                "period_end": now.strftime("%Y-%m-%d"),
                "mtd_total_usd": round(total, 2),
                "by_service": services[:10],
                "cached": False,
                "fetched_at": now.isoformat().replace("+00:00", "Z"),
            }
        except Exception as exc:
            logger.warning("AWS Cost Explorer failed (%s); falling back to EC2/RDS rate engine", exc)

    if payload is None:
        fleet = compute_fleet_cost_and_savings(get_all_servers())
        day_of_month = max(1, now.day)
        mtd_scale = day_of_month / 30.0
        payload = {
            "source": "xenon_rate_engine",
            "period_start": month_start,
            "period_end": now.strftime("%Y-%m-%d"),
            "mtd_total_usd": round(fleet["monthly_actual_spend_usd"] * mtd_scale, 2),
            "by_service": [
                {"service": "Amazon EC2 Compute (Fleet)", "amount_usd": round(fleet["ec2_monthly_usd"] * mtd_scale, 2)},
                {"service": "Amazon RDS Database", "amount_usd": round(fleet["rds_monthly_usd"] * mtd_scale, 2)},
                {"service": "AWS Lambda (8 Microservices)", "amount_usd": 0.00},
                {"service": "Amazon DynamoDB (25 GB Free Tier)", "amount_usd": 0.00},
                {"service": "Amazon CloudWatch & API Gateway", "amount_usd": 0.42},
            ],
            "cached": False,
            "fetched_at": now.isoformat().replace("+00:00", "Z"),
        }

    put_item("COST_CACHE", "MTD", {"payload": payload}, ttl_epoch=int(time.time()) + COST_CACHE_TTL_SECONDS)
    return payload


def compute_fleet_cost_and_savings(servers: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    active_list = [s for s in (servers if servers is not None else get_all_servers()) if s.get("is_active", True)]

    running_hr_burn = 0.0
    always_on_monthly = 0.0
    ec2_monthly = 0.0
    rds_monthly = 0.0
    env_monthly: Dict[str, float] = {"DEV": 0.0, "UAT": 0.0, "PREVIEW": 0.0, "PROD": 0.0}
    env_counts: Dict[str, int] = {"DEV": 0, "UAT": 0, "PREVIEW": 0, "PROD": 0}
    running_count = 0
    stopped_count = 0

    for srv in active_list:
        rate = _resolve_hourly_rate(srv)
        status = srv.get("status_override") or ("available" if srv.get("type") == "RDS" else "running")
        is_up = status in ("running", "available", "pending")
        is_prod = str(srv.get("env_scope", "")).lower() == "production"
        raw_env = str(srv.get("environment") or ("PROD" if is_prod else "UAT")).strip().upper()
        env_bucket = raw_env if raw_env in env_monthly else ("PROD" if "PROD" in raw_env else ("DEV" if "DEV" in raw_env else "UAT"))

        always_on_monthly += rate * 730.0
        # Non-prod nodes run ~11h/day Mon-Fri (~242h/mo) with auto-sleep; Prod runs 730h/mo
        active_hours_mo = 730.0 if is_prod else (242.0 if is_up else 110.0)
        node_monthly = rate * active_hours_mo

        env_monthly[env_bucket] += node_monthly
        env_counts[env_bucket] += 1

        if srv.get("type") == "RDS":
            rds_monthly += node_monthly
        else:
            ec2_monthly += node_monthly

        if is_up:
            running_count += 1
            running_hr_burn += rate
        else:
            stopped_count += 1

    actual_monthly = round(ec2_monthly + rds_monthly, 2)
    unoptimized_monthly = round(always_on_monthly, 2)
    monthly_savings = round(max(0.0, unoptimized_monthly - actual_monthly), 2)
    savings_pct = round((monthly_savings / max(1.0, unoptimized_monthly)) * 100, 1)

    now = datetime.now(timezone.utc)
    mtd_scale = max(1, now.day) / 30.0
    by_environment = {
        k: {
            "nodes": env_counts[k],
            "monthly_projected_usd": round(v, 2),
            "mtd_usd": round(v * mtd_scale, 2),
            "share_pct": round((v / max(0.01, actual_monthly)) * 100, 1) if actual_monthly > 0 else 0.0,
        }
        for k, v in env_monthly.items()
    }

    return {
        "total_nodes": len(active_list),
        "running_nodes": running_count,
        "hibernated_nodes": stopped_count,
        "running_hourly_burn_usd": round(running_hr_burn, 4),
        "ec2_monthly_usd": round(ec2_monthly, 2),
        "rds_monthly_usd": round(rds_monthly, 2),
        "mtd_estimated_usd": round(actual_monthly * mtd_scale, 2),
        "mtd_dev_usd": by_environment["DEV"]["mtd_usd"],
        "mtd_uat_usd": by_environment["UAT"]["mtd_usd"],
        "by_environment": by_environment,
        "monthly_unoptimized_usd": unoptimized_monthly,
        "monthly_actual_spend_usd": actual_monthly,
        "monthly_savings_usd": monthly_savings,
        "annual_savings_usd": round(monthly_savings * 12, 2),
        "savings_pct": savings_pct,
    }


def calculate_xenon_inbuilt_cost(
    *,
    users: Optional[int] = None,
    deploys_per_month: int = 450,
    log_gb: float = 1.5,
    use_cost_explorer: bool = True,
) -> Dict[str, Any]:
    """
    Exact inbuilt AWS running-cost model for Xenon's 8-Lambda serverless stack +
    DynamoDB 25 GB Free Tier + HTTP API Gateway + CloudWatch + SES + Cost Explorer.
    """
    user_count = users if users is not None else max(1, len(get_all_users()))
    # Dashboard polls + actions per user (~1,800 calls/user/mo + deploy webhook/status polls)
    api_requests = user_count * 1800 + deploys_per_month * 45
    # HTTP API Gateway: $1.00 / million requests (first 1M free first 12m, compute standard steady-state too)
    apigw_cost = round((api_requests / 1_000_000) * 1.00, 4)

    # 8 Separate AWS Lambdas: Always Free Tier includes 1,000,000 requests/mo & 400,000 GB-s/mo
    avg_gb_s = (api_requests * 0.14 * 0.25)  # 256MB avg x 140ms
    lambda_billable_req = max(0, api_requests - 1_000_000)
    lambda_billable_gbs = max(0.0, avg_gb_s - 400_000.0)
    lambda_cost = round((lambda_billable_req / 1_000_000) * 0.20 + lambda_billable_gbs * 0.0000166667, 4)

    # AWS DynamoDB Always Free Tier: 25 GB storage + 25 WCU + 25 RCU ($0.00/mo inside cap)
    ddb_stats = get_dynamodb_storage_stats()
    ddb_cost = float(ddb_stats["estimated_monthly_cost_usd"])

    # CloudWatch Metrics + Logs (First 10 custom metrics & 5 GB log ingestion free)
    cw_cost = round(max(0.0, log_gb - 5.0) * 0.50 + max(0.0, log_gb) * 0.03, 2)

    # Amazon SES email notifications: $0.10 per 1,000 emails
    ses_cost = round((deploys_per_month / 1000.0) * 0.10, 4)

    # AWS Cost Explorer API with 6h DynamoDB cache (~4 calls/day * 30 = 120 calls * $0.01 = $1.20)
    ce_cost = 1.20 if use_cost_explorer else 0.00

    # S3 static assets + archive rotation (< 5 GB)
    s3_cost = round(0.02 * log_gb, 2)

    items = [
        {
            "service": "AWS Lambda (8 Microservices)",
            "usage": f"{api_requests:,} req/mo · {round(avg_gb_s):,} GB-s",
            "free_tier": "1M req + 400k GB-s/mo Always Free",
            "monthly_usd": round(lambda_cost, 2),
        },
        {
            "service": "Amazon DynamoDB (XenonData)",
            "usage": f"{ddb_stats['used_mb']} MB / 25 GB · 25 RCU/WCU · TTL 7d",
            "free_tier": "25 GB + 25 RCU/WCU Always Free ($0.00)",
            "monthly_usd": round(ddb_cost, 2),
        },
        {
            "service": "API Gateway HTTP API",
            "usage": f"{api_requests:,} route invocations",
            "free_tier": "$1.00 / million after 12m tier",
            "monthly_usd": round(apigw_cost, 2),
        },
        {
            "service": "Amazon CloudWatch Metrics & Logs",
            "usage": f"{log_gb:.1f} GB/mo logs + EC2/RDS metrics",
            "free_tier": "5 GB ingest + 10 metrics free",
            "monthly_usd": round(cw_cost, 2),
        },
        {
            "service": "AWS Cost Explorer (6h Cached)",
            "usage": "120 API queries/mo (cached in DynamoDB)" if use_cost_explorer else "Disabled (uses local rate table)",
            "free_tier": "$0.01 per uncached request",
            "monthly_usd": round(ce_cost, 2),
        },
        {
            "service": "Amazon SES + S3 Archive",
            "usage": f"{deploys_per_month} deploy emails + Saturday IST archives",
            "free_tier": "Pay-as-you-go pennies/mo",
            "monthly_usd": round(ses_cost + s3_cost, 2),
        },
    ]

    xenon_monthly_total = round(sum(i["monthly_usd"] for i in items), 2)
    fleet = compute_fleet_cost_and_savings()
    roi_multiple = round(fleet["monthly_savings_usd"] / max(0.25, xenon_monthly_total), 1)

    return {
        "currency": "USD",
        "inputs": {
            "users": user_count,
            "deploys_per_month": deploys_per_month,
            "log_gb": round(log_gb, 2),
            "use_cost_explorer": use_cost_explorer,
        },
        "xenon_hosting_monthly_usd": xenon_monthly_total,
        "items": items,
        "fleet": fleet,
        "net_monthly_benefit_usd": round(fleet["monthly_savings_usd"] - xenon_monthly_total, 2),
        "roi_multiple": roi_multiple,
    }


def get_lambda_architecture_manifest() -> Dict[str, Any]:
    return {
        "region": os.environ.get("AWS_REGION", "ap-south-1"),
        "deployment_pattern": "AWS SAM Multi-Lambda Microservices + DynamoDB 25 GB Free Tier",
        "lambda_count": len(LAMBDA_ARCHITECTURE_MANIFEST),
        "functions": LAMBDA_ARCHITECTURE_MANIFEST,
    }
