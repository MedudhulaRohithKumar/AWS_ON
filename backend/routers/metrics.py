"""
Xenon Dynamic AWS Metrics, DynamoDB Usage & Inbuilt Cost Router (`/api/metrics/*`)
"""

from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, Query

from middleware.auth_middleware import require_permission
from services.aws_metrics_service import (
    calculate_xenon_inbuilt_cost,
    compute_fleet_cost_and_savings,
    fetch_cloudwatch_fleet_metrics,
    fetch_cost_explorer_mtd,
    get_lambda_architecture_manifest,
)
from services.dynamo_service import get_dynamodb_storage_stats
from services.s3_service import get_all_pipelines, get_all_servers

router = APIRouter(prefix="/api/metrics", tags=["metrics"])


@router.get("/overview")
async def metrics_overview(current_user: dict = Depends(require_permission("metrics.cost"))):
    servers = [s for s in get_all_servers() if s.get("is_active", True)]
    cw = fetch_cloudwatch_fleet_metrics(servers)
    fleet = compute_fleet_cost_and_savings(servers)
    ce_mtd = fetch_cost_explorer_mtd()
    ddb = get_dynamodb_storage_stats()
    inbuilt = calculate_xenon_inbuilt_cost()
    pipelines = get_all_pipelines()

    return {
        "telemetry_source": cw["telemetry_source"],
        "cloudwatch": cw,
        "fleet_cost": fleet,
        "cost_explorer": ce_mtd,
        "dynamodb": ddb,
        "xenon_inbuilt_cost": {
            "monthly_usd": inbuilt["xenon_hosting_monthly_usd"],
            "net_monthly_benefit_usd": inbuilt["net_monthly_benefit_usd"],
            "roi_multiple": inbuilt["roi_multiple"],
        },
        "pipelines_count": len(pipelines),
    }


@router.get("/cost-summary")
async def cost_summary(
    users: Optional[int] = Query(default=None, ge=1, le=5000),
    deploys_per_month: int = Query(default=450, ge=0, le=50000),
    log_gb: float = Query(default=1.5, ge=0.0, le=500.0),
    use_cost_explorer: bool = Query(default=True),
    refresh_ce: bool = Query(default=False),
    current_user: dict = Depends(require_permission("metrics.cost")),
):
    inbuilt = calculate_xenon_inbuilt_cost(
        users=users,
        deploys_per_month=deploys_per_month,
        log_gb=log_gb,
        use_cost_explorer=use_cost_explorer,
    )
    ce_mtd = fetch_cost_explorer_mtd(force_refresh=refresh_ce)
    return {
        **inbuilt,
        "cost_explorer": ce_mtd,
    }


@router.get("/dynamodb-usage")
async def dynamodb_usage(current_user: dict = Depends(require_permission("metrics.cost"))):
    return get_dynamodb_storage_stats()


@router.get("/architecture")
async def lambda_architecture(current_user: dict = Depends(require_permission("metrics.cost"))):
    return get_lambda_architecture_manifest()
