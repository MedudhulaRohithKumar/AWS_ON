"""
Xenon WAF & CloudFront Traffic Router (`/api/traffic/*`)
========================================================
Fetches URL-based traffic metrics from AWS WAFv2 and AWS CloudFront:
  - Total requests, Allowed, Blocked, Counted
  - Managed Rules matched & rule-group breakdown
  - CAPTCHA requests (passed / failed) & Challenge requests (passed / failed)
  - CloudFront 2xx/3xx/4xx/5xx, error rates, cache hit ratio & bandwidth
"""

from __future__ import annotations

from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from middleware.auth_middleware import require_permission
from services.aws_traffic_service import (
    delete_monitor,
    fetch_url_traffic,
    list_monitors,
    save_monitor,
)

router = APIRouter(prefix="/api/traffic", tags=["waf-cloudfront-traffic"])


class MonitorRequest(BaseModel):
    label: str = ""
    url: str = Field(..., min_length=4, max_length=500)
    environment: str = "UAT"
    waf_scope: str = "CLOUDFRONT"  # CLOUDFRONT | REGIONAL
    web_acl_name: str = ""
    distribution_id: str = ""
    region: str = "us-east-1"


@router.get("/monitors")
async def get_monitors(current_user: dict = Depends(require_permission("traffic.view"))):
    return {"monitors": list_monitors()}


@router.post("/monitors")
async def add_monitor(body: MonitorRequest, current_user: dict = Depends(require_permission("traffic.view"))):
    if not body.url.strip():
        raise HTTPException(status_code=400, detail="Application URL is required")
    item = save_monitor(body.model_dump(), created_by=current_user.get("username", "user"))
    return item


@router.delete("/monitors/{monitor_id}")
async def remove_monitor(monitor_id: str, current_user: dict = Depends(require_permission("traffic.view"))):
    ok = delete_monitor(monitor_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Monitor not found")
    return {"deleted": True, "id": monitor_id}


@router.get("/query")
async def query_traffic(
    url: str = Query(..., min_length=3),
    range_key: str = Query(default="24h", alias="range"),
    web_acl_name: str = Query(default=""),
    distribution_id: str = Query(default=""),
    waf_scope: str = Query(default="CLOUDFRONT"),
    region: str = Query(default="us-east-1"),
    refresh: bool = Query(default=False),
    current_user: dict = Depends(require_permission("traffic.view")),
):
    return fetch_url_traffic(
        url,
        range_key=range_key,
        web_acl_name=web_acl_name,
        distribution_id=distribution_id,
        waf_scope=waf_scope,
        region=region,
        force_refresh=refresh,
    )
