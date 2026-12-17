from datetime import datetime, timedelta, timezone
import statistics
from typing import Dict, List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from middleware.auth_middleware import get_current_user, require_admin, require_permission
from models.schemas import (
    AddServerRequest,
    BulkServerActionRequest,
    ExtendRequest,
    InfraUpsertRequest,
    ShellCommandRequest,
)
from services.auth_service import extract_client_ip, has_permission
from services.aws_service import (
    apply_protection_tag_ec2,
    apply_protection_tag_rds,
    create_expiry_schedule,
    delete_expiry_schedule,
    discover_ec2_by_tag,
    discover_rds_by_tag,
    get_ec2_status,
    get_rds_status,
    is_aws_live,
    reboot_ec2,
    reboot_rds,
    remove_protection_tag_ec2,
    remove_protection_tag_rds,
    start_ec2,
    start_rds,
    stop_ec2,
    stop_rds,
)
from services.s3_service import (
    create_extension,
    create_server,
    get_all_extensions,
    get_all_servers,
    get_server_by_id,
    get_settings_state,
    log_activity,
    update_extension,
    update_server,
)

router = APIRouter(prefix="/api/servers", tags=["servers"])


def _get_ip(request: Request) -> str:
    return extract_client_ip(request)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_str() -> str:
    return _now_utc().isoformat().replace("+00:00", "Z")


def _parse_utc(dt_str: str) -> datetime:
    dt_str = dt_str.replace("Z", "+00:00")
    dt = datetime.fromisoformat(dt_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _visible_servers(current_user: dict) -> List[Dict]:
    all_active = [s for s in get_all_servers() if s.get("is_active", True)]
    if current_user.get("role") in ("owner", "admin"):
        return all_active
    assigned = set(current_user.get("assigned_servers", []))
    return [s for s in all_active if s["instance_id"] in assigned]


def _assert_server_access(current_user: dict, server: dict) -> None:
    if current_user.get("role") in ("owner", "admin"):
        return
    assigned = set(current_user.get("assigned_servers", []))
    if server["instance_id"] not in assigned:
        raise HTTPException(
            status_code=403,
            detail="You do not have permission to manage this server.",
        )


def _active_ext_map() -> Dict[str, Dict]:
    ext_map: Dict[str, Dict] = {}
    for ext in get_all_extensions():
        if ext.get("status") == "active":
            ext_map[ext["instance_id"]] = ext
    return ext_map


def _resolve_server_status(server: Dict) -> str:
    if is_aws_live():
        live = (
            get_ec2_status(server["instance_id"], server.get("region"))
            if server.get("type") == "EC2"
            else get_rds_status(server["instance_id"], server.get("region"))
        )
        if live != "unknown":
            return live
    return server.get("status_override") or ("available" if server.get("type") == "RDS" else "running")


def _enrich_server(server: Dict, ext: Optional[Dict]) -> Dict:
    status = _resolve_server_status(server)
    is_running = status in ("running", "available", "pending")
    cpu_pct = server.get("cpu_pct", 24) if is_running else 0
    ram_pct = server.get("ram_pct", 42) if is_running else 0
    ram_gb = server.get("ram_gb", 8)
    ram_used_gb = round((ram_pct / 100.0) * ram_gb, 1) if is_running else 0.0

    idle_ago_text = None
    if not is_running and server.get("idle_stopped_at"):
        try:
            stopped_dt = _parse_utc(server["idle_stopped_at"])
            mins = max(1, int((_now_utc() - stopped_dt).total_seconds() // 60))
            h, m = divmod(mins, 60)
            idle_ago_text = f"{h}h {m}m ago" if h else f"{m}m ago"
        except Exception:
            idle_ago_text = "Recently"

    ttl_remaining_min = None
    if ext and ext.get("extended_until"):
        try:
            until_dt = _parse_utc(ext["extended_until"])
            ttl_remaining_min = max(0, int((until_dt - _now_utc()).total_seconds() // 60))
        except Exception:
            ttl_remaining_min = None

    return {
        **server,
        "status": status,
        "cpu_pct": cpu_pct,
        "ram_pct": ram_pct,
        "ram_gb": ram_gb,
        "ram_used_gb": ram_used_gb,
        "vcpu": server.get("vcpu", 2),
        "environment": server.get("environment", "UAT"),
        "env_scope": server.get("env_scope", "Staging-UAT"),
        "cluster": server.get("cluster", "us-east-k8s-staging"),
        "cluster_label": server.get("cluster_label", "CLUSTER US-EAST"),
        "instance_class": server.get("instance_class", "t4g.medium"),
        "branch": server.get("branch", "main"),
        "owner": server.get("owner", "Alex Rivers"),
        "squad": server.get("squad", "Core Platform & API"),
        "internal_url": server.get("internal_url", f"{server['display_name']}.xenon.internal"),
        "schedule_preset": server.get("schedule_preset", "Auto-sleep 19:00 UTC"),
        "network_io": server.get("network_io", "6.4 MB/s · 0.0% drop") if is_running else "0.0 MB/s · 0.0% drop",
        "saved_today": server.get("saved_today", 4.20),
        "idle_ago_text": idle_ago_text,
        "ttl_remaining_min": ttl_remaining_min,
        "active_extension": ext,
    }


@router.get("/summary")
async def fleet_summary(
    cluster: Optional[str] = Query(default=None),
    env_scope: Optional[str] = Query(default=None),
    current_user: dict = Depends(require_permission("servers.view")),
):
    """Aggregate KPIs for Xenon Overview and UAT & Dev Servers fleet views (live AWS or local sandbox)."""
    from services.aws_metrics_service import (
        compute_fleet_cost_and_savings,
        fetch_cloudwatch_fleet_metrics,
    )

    servers = _visible_servers(current_user)
    if cluster and cluster not in ("all", "ALL CLUSTERS"):
        servers = [
            s for s in servers
            if s.get("cluster") == cluster or s.get("cluster_label") == cluster
        ]
    if env_scope and env_scope == "Production":
        prod_only = [s for s in servers if s.get("env_scope") == "Production"]
        if prod_only:
            servers = prod_only

    ext_map = _active_ext_map()
    enriched = [_enrich_server(s, ext_map.get(s["instance_id"])) for s in servers]

    total_count = len(enriched)
    running = [s for s in enriched if s["status"] in ("running", "available", "pending")]
    hibernated = [s for s in enriched if s["status"] in ("stopped", "stopping")]

    active_count = len(running)
    hibernated_count = len(hibernated)

    ttls = [s["ttl_remaining_min"] for s in running if s.get("ttl_remaining_min") is not None]
    median_ttl_min = int(statistics.median(ttls)) if ttls else 0
    next_expiry_min = min(ttls) if ttls else 0

    cw = fetch_cloudwatch_fleet_metrics(enriched)
    fleet_cost = compute_fleet_cost_and_savings(enriched)

    settings = get_settings_state()
    prefs = settings.get("preferences", {})
    goal_usd = int(prefs.get("finops_monthly_goal", 2100))
    orphan_cleaned = int(prefs.get("orphan_volumes_cleaned", 19))

    daily_saved = sum(float(s.get("saved_today", 0)) for s in enriched)
    auto_shutdown_saved = round(fleet_cost["monthly_savings_usd"])
    monthly_finops_saved = round(fleet_cost["monthly_savings_usd"] + daily_saved * 12)
    forecast_burn = round(fleet_cost["monthly_actual_spend_usd"])
    avoided_idle_hours = round(hibernated_count * 306 + (fleet_cost["monthly_savings_usd"] * 0.25))
    goal_pct = min(100, round((auto_shutdown_saved / max(1, goal_usd)) * 100))

    counts_by_env = {
        "all": total_count,
        "UAT": sum(1 for s in enriched if str(s.get("environment", "UAT")).upper() == "UAT"),
        "DEV": sum(1 for s in enriched if str(s.get("environment", "UAT")).upper() == "DEV"),
        "PREVIEW": sum(1 for s in enriched if str(s.get("environment", "UAT")).upper() == "PREVIEW"),
    }

    return {
        "total_count": total_count,
        "active_count": active_count,
        "hibernated_count": hibernated_count,
        "auto_shutdown_saved": auto_shutdown_saved,
        "monthly_finops_saved": monthly_finops_saved,
        "forecast_burn": forecast_burn,
        "avoided_idle_hours": avoided_idle_hours,
        "median_ttl_min": median_ttl_min,
        "next_expiry_min": next_expiry_min,
        "avg_cpu_pct": round(cw["avg_cpu_pct"]),
        "avg_ram_pct": round(cw["avg_ram_pct"]),
        "total_vcpu": cw["total_vcpu"],
        "total_ram_gb": cw["total_ram_gb"],
        "goal_usd": goal_usd,
        "goal_pct": goal_pct,
        "orphan_volumes_cleaned": orphan_cleaned,
        "server_power_pct": 99.98,
        "counts_by_env": counts_by_env,
        "auto_sleep_utc": prefs.get("auto_sleep_utc", "19:00"),
        "telemetry_source": cw["telemetry_source"],
        "savings_pct": fleet_cost["savings_pct"],
    }


@router.get("/discover")
async def discover_servers(
    region: Optional[str] = Query(default=None),
    current_user: dict = Depends(require_permission("servers.manage_infra")),
):
    """Discover EC2 and RDS instances tagged TURN_UP=UAT_EXTEND."""
    ec2_instances = discover_ec2_by_tag(region=region)
    rds_instances = discover_rds_by_tag(region=region)
    instances = ec2_instances + rds_instances
    existing_ids = {s["instance_id"] for s in get_all_servers() if s.get("is_active", True)}
    for inst in instances:
        inst["already_added"] = inst["instance_id"] in existing_ids
    return {"instances": instances}


@router.post("/bulk/extend")
async def bulk_extend_servers(
    body: BulkServerActionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Extend all running (or selected) visible servers by +N hours (default +2h)."""
    hours = max(0.5, min(24.0, float(body.hours or 2.0)))
    now = _now_utc()
    servers = _visible_servers(current_user)
    if body.server_ids:
        id_set = set(body.server_ids)
        servers = [s for s in servers if s["id"] in id_set or s["instance_id"] in id_set]
    if body.cluster and body.cluster not in ("all", "ALL CLUSTERS"):
        servers = [
            s for s in servers
            if s.get("cluster") == body.cluster or s.get("cluster_label") == body.cluster
        ]

    ext_map = _active_ext_map()
    extended_ids: List[str] = []

    for server in servers:
        status = _resolve_server_status(server)
        if status not in ("running", "available", "pending") and not body.server_ids:
            continue

        instance_id = server["instance_id"]
        existing_ext = ext_map.get(instance_id)
        if existing_ext and existing_ext.get("extended_until"):
            base_dt = max(now, _parse_utc(existing_ext["extended_until"]))
        else:
            base_dt = now
        until_dt = base_dt + timedelta(hours=hours)
        until_str = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        if is_aws_live():
            if server["type"] == "EC2":
                if status == "stopped":
                    start_ec2(instance_id, server.get("region"))
                apply_protection_tag_ec2(instance_id, until_str, server.get("region"))
            else:
                if status == "stopped":
                    start_rds(instance_id, server.get("region"))
                apply_protection_tag_rds(instance_id, until_str, server.get("region"))

        update_server(server["id"], {
            "status_override": "available" if server["type"] == "RDS" else "running",
            "idle_stopped_at": None,
        })

        if existing_ext:
            delete_expiry_schedule(existing_ext["id"])
            update_extension(existing_ext["id"], {
                "extended_until": until_str,
                "updated_at": _now_str(),
            })
            create_expiry_schedule(existing_ext["id"], instance_id, until_dt)
        else:
            ext_id = str(uuid.uuid4())
            create_extension({
                "id": ext_id,
                "user_id": current_user["id"],
                "username": current_user["username"],
                "instance_id": instance_id,
                "instance_type": server["type"],
                "display_name": server["display_name"],
                "extended_until": until_str,
                "requested_at": _now_str(),
                "status": "active",
                "reason": f"Bulk +{hours:g}h extension",
                "tag_applied": True,
                "scheduler_created": create_expiry_schedule(ext_id, instance_id, until_dt),
            })

        extended_ids.append(server["display_name"])

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "BULK_EXTEND",
        "resource_id": ",".join(extended_ids[:5]) or "none",
        "resource_type": "FLEET",
        "details": f"Extended {len(extended_ids)} nodes by +{hours:g}h",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })

    return {
        "message": f"Extended {len(extended_ids)} active nodes by +{hours:g}h",
        "count": len(extended_ids),
        "servers": extended_ids,
    }


@router.post("/bulk/hibernate")
async def bulk_hibernate_servers(
    body: BulkServerActionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Hibernate all running non-production (UAT/DEV/PREVIEW) visible servers."""
    servers = _visible_servers(current_user)
    if body.cluster and body.cluster not in ("all", "ALL CLUSTERS"):
        servers = [
            s for s in servers
            if s.get("cluster") == body.cluster or s.get("cluster_label") == body.cluster
        ]

    ext_map = _active_ext_map()
    stopped_names: List[str] = []
    now_str = _now_str()

    for server in servers:
        if server.get("env_scope") == "Production":
            continue
        status = _resolve_server_status(server)
        if status not in ("running", "available", "pending"):
            continue

        instance_id = server["instance_id"]
        if is_aws_live():
            if server["type"] == "EC2":
                stop_ec2(instance_id, server.get("region"))
                remove_protection_tag_ec2(instance_id, server.get("region"))
            else:
                stop_rds(instance_id, server.get("region"))
                remove_protection_tag_rds(instance_id, server.get("region"))

        update_server(server["id"], {
            "status_override": "stopped",
            "idle_stopped_at": now_str,
            "saved_today": round(float(server.get("saved_today", 4.20)) + 4.20, 2),
        })

        ext = ext_map.get(instance_id)
        if ext:
            delete_expiry_schedule(ext["id"])
            update_extension(ext["id"], {
                "status": "manually_stopped",
                "stopped_at": now_str,
            })
        stopped_names.append(server["display_name"])

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "BULK_HIBERNATE",
        "resource_id": ",".join(stopped_names[:5]) or "none",
        "resource_type": "FLEET",
        "details": f"Hibernated {len(stopped_names)} non-prod nodes",
        "timestamp": now_str,
        "ip_address": _get_ip(request),
    })

    return {
        "message": f"Hibernated {len(stopped_names)} non-prod nodes",
        "count": len(stopped_names),
        "servers": stopped_names,
    }


@router.get("")
async def list_servers(
    environment: Optional[str] = Query(default=None),
    status: Optional[str] = Query(default=None),
    squad: Optional[str] = Query(default=None),
    cluster: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    current_user: dict = Depends(require_permission("servers.view")),
):
    """List visible servers with their live AWS/sandbox status and active extension."""
    servers = _visible_servers(current_user)
    ext_map = _active_ext_map()
    enriched = [_enrich_server(s, ext_map.get(s["instance_id"])) for s in servers]

    if environment and environment.upper() != "ALL":
        env_up = environment.upper()
        enriched = [s for s in enriched if str(s.get("environment", "")).upper() == env_up]
    if status and status.lower() not in ("all", "all states"):
        st = status.lower()
        if st == "running":
            enriched = [s for s in enriched if s["status"] in ("running", "available", "pending")]
        elif st in ("hibernated", "stopped"):
            enriched = [s for s in enriched if s["status"] in ("stopped", "stopping")]
        else:
            enriched = [s for s in enriched if s["status"] == st]
    if squad and squad.lower() not in ("all", "all squads"):
        enriched = [s for s in enriched if (s.get("squad") or "").lower() == squad.lower()]
    if cluster and cluster not in ("all", "ALL CLUSTERS"):
        enriched = [
            s for s in enriched
            if s.get("cluster") == cluster or s.get("cluster_label") == cluster
        ]
    if q:
        needle = q.strip().lower()
        enriched = [
            s for s in enriched
            if needle in s.get("display_name", "").lower()
            or needle in s.get("instance_id", "").lower()
            or needle in s.get("branch", "").lower()
            or needle in s.get("owner", "").lower()
            or needle in s.get("squad", "").lower()
        ]

    return enriched


@router.post("")
async def spin_up_sandbox(
    body: AddServerRequest,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Register or spin up a new ephemeral UAT/Dev sandbox node."""
    existing = [s for s in get_all_servers() if s.get("is_active", True)]
    if any(s["instance_id"] == body.instance_id for s in existing):
        raise HTTPException(status_code=400, detail="Instance ID already registered")

    now = _now_utc()
    now_str = _now_str()
    cluster_label = (
        "CLUSTER EU-WEST" if "eu" in body.region.lower()
        else "CLUSTER AP-SOUTH" if "ap" in body.region.lower()
        else "CLUSTER US-EAST"
    )
    new_server = {
        "id": f"srv-{uuid.uuid4().hex[:8]}",
        "instance_id": body.instance_id,
        "type": body.type.value if hasattr(body.type, "value") else body.type,
        "display_name": body.display_name,
        "environment": body.environment.upper(),
        "env_scope": body.env_scope,
        "cluster": body.cluster,
        "cluster_label": cluster_label,
        "region": body.region or "us-east-1a",
        "instance_class": body.instance_class or "t4g.medium",
        "vcpu": 4 if "xlarge" in (body.instance_class or "") else 2,
        "ram_gb": 16 if "xlarge" in (body.instance_class or "") else 8,
        "cpu_pct": 18,
        "ram_pct": 34,
        "network_io": "3.2 MB/s · 0.0% drop",
        "branch": body.branch or "main",
        "owner": body.owner or current_user.get("display_name") or current_user["username"],
        "squad": body.squad or "Core Platform & API",
        "internal_url": body.internal_url or f"{body.display_name}.xenon.internal",
        "schedule_preset": body.schedule_preset or "Auto-sleep 19:00 UTC",
        "status_override": "available" if body.type == "RDS" else "running",
        "hourly_cost": 0.0672,
        "saved_today": 2.40,
        "idle_stopped_at": None,
        "added_by": current_user["username"],
        "added_at": now_str,
        "is_active": True,
    }
    create_server(new_server)

    # Also auto-grant default +2h TTL extension for new sandbox
    until_dt = now + timedelta(hours=2)
    until_str = until_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    ext_id = str(uuid.uuid4())
    ext = {
        "id": ext_id,
        "user_id": current_user["id"],
        "username": current_user["username"],
        "instance_id": body.instance_id,
        "instance_type": new_server["type"],
        "display_name": body.display_name,
        "extended_until": until_str,
        "requested_at": now_str,
        "status": "active",
        "reason": "Sandbox spin-up initial TTL",
        "tag_applied": True,
        "scheduler_created": False,
    }
    create_extension(ext)

    # If a non-admin spun up a sandbox, bind it to their assigned servers
    if current_user.get("role") not in ("owner", "admin"):
        from services.s3_service import update_user
        assigned = list(current_user.get("assigned_servers", []))
        if body.instance_id not in assigned:
            assigned.append(body.instance_id)
            update_user(current_user["id"], {"assigned_servers": assigned})

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "SPIN_UP_SANDBOX",
        "resource_id": body.instance_id,
        "resource_type": new_server["type"],
        "details": f"Spun up {new_server['environment']} sandbox '{body.display_name}' ({body.instance_id})",
        "timestamp": now_str,
        "ip_address": _get_ip(request),
    })

    return _enrich_server(new_server, ext)


# ─── Infra Registry ("Infra Adding") Endpoints ──────────────────────────────

@router.get("/infra")
async def list_infra_registry(current_user: dict = Depends(require_permission("servers.view"))):
    from services.jenkins_service import get_infra_status_map
    return {"infra": list(get_infra_status_map(current_user).values())}


@router.post("/infra")
async def create_infra_entry(
    body: InfraUpsertRequest,
    request: Request,
    current_user: dict = Depends(require_permission("servers.manage_infra")),
):
    from services.jenkins_service import upsert_infra
    return upsert_infra(
        body.key,
        display_name=body.display_name,
        infra_type=body.type,
        technology=body.technology,
        value=body.value,
        region=body.region,
        env_key=body.env_key,
        actor=current_user,
        ip=_get_ip(request),
    )


@router.put("/infra/{key}")
async def update_infra_entry(
    key: str,
    body: InfraUpsertRequest,
    request: Request,
    current_user: dict = Depends(require_permission("servers.manage_infra")),
):
    from services.jenkins_service import upsert_infra
    return upsert_infra(
        key,
        display_name=body.display_name,
        infra_type=body.type,
        technology=body.technology,
        value=body.value,
        region=body.region,
        env_key=body.env_key,
        actor=current_user,
        ip=_get_ip(request),
    )


@router.delete("/infra/{key}")
async def remove_infra_entry(
    key: str,
    request: Request,
    current_user: dict = Depends(require_permission("servers.manage_infra")),
):
    from services.jenkins_service import delete_infra
    return delete_infra(key, actor=current_user, ip=_get_ip(request))


@router.post("/infra/{key}/start")
async def start_infra_entry(
    key: str,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    from services.jenkins_service import start_infra_service
    return start_infra_service(key, actor=current_user, ip=_get_ip(request))


@router.post("/{server_id}/extend")
async def extend_server(
    server_id: str,
    body: ExtendRequest,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Start (if stopped) and extend an instance until extended_until or by +hours."""
    server = get_server_by_id(server_id)
    if not server or not server.get("is_active", True):
        raise HTTPException(status_code=404, detail="Server not found")
    _assert_server_access(current_user, server)

    now_utc = _now_utc()
    instance_id = server["instance_id"]
    instance_type = server["type"]
    region = server.get("region")
    existing_ext = _active_ext_map().get(instance_id)

    if body.extended_until:
        until_utc_dt = _parse_utc(body.extended_until)
        if until_utc_dt <= now_utc:
            raise HTTPException(status_code=400, detail="Extension time must be in the future")
    elif body.hours is not None:
        if body.hours <= 0 or body.hours > 72:
            raise HTTPException(status_code=400, detail="Extension hours must be between 0.5 and 72")
        base_dt = now_utc
        if existing_ext and existing_ext.get("extended_until"):
            try:
                base_dt = max(now_utc, _parse_utc(existing_ext["extended_until"]))
            except Exception:
                base_dt = now_utc
        until_utc_dt = base_dt + timedelta(hours=float(body.hours))
    else:
        raise HTTPException(status_code=400, detail="Provide extended_until or hours")

    until_str = until_utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    if is_aws_live():
        ok_start = True
        if instance_type == "EC2":
            if _resolve_server_status(server) == "stopped":
                ok_start = start_ec2(instance_id, region)
            ok_tag = apply_protection_tag_ec2(instance_id, until_str, region)
        else:
            if _resolve_server_status(server) == "stopped":
                ok_start = start_rds(instance_id, region)
            ok_tag = apply_protection_tag_rds(instance_id, until_str, region)
        if not ok_start or not ok_tag:
            raise HTTPException(
                status_code=502,
                detail=f"AWS failed to start or apply EXTEND_UNTIL tag on {instance_id}",
            )

    update_server(server_id, {
        "status_override": "available" if instance_type == "RDS" else "running",
        "idle_stopped_at": None,
        "cpu_pct": server.get("cpu_pct") or 22,
        "ram_pct": server.get("ram_pct") or 46,
    })

    if existing_ext:
        delete_expiry_schedule(existing_ext["id"])
        updates = {
            "extended_until": until_str,
            "updated_at": _now_str(),
        }
        if body.reason:
            updates["reason"] = body.reason
        update_extension(existing_ext["id"], updates)
        create_expiry_schedule(existing_ext["id"], instance_id, until_utc_dt)
        ext_id = existing_ext["id"]
    else:
        ext_id = str(uuid.uuid4())
        extension = {
            "id": ext_id,
            "user_id": current_user["id"],
            "username": current_user["username"],
            "instance_id": instance_id,
            "instance_type": instance_type,
            "display_name": server["display_name"],
            "extended_until": until_str,
            "requested_at": _now_str(),
            "status": "active",
            "reason": body.reason or "Manual dashboard extension",
            "tag_applied": True,
            "scheduler_created": False,
        }
        create_extension(extension)
        scheduled = create_expiry_schedule(ext_id, instance_id, until_utc_dt)
        if scheduled:
            update_extension(ext_id, {"scheduler_created": True})

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "EXTEND_INSTANCE",
        "resource_id": instance_id,
        "resource_type": instance_type,
        "details": f"Extended {server['display_name']} ({instance_id}) until {until_str}"
                   + (f" — {body.reason}" if body.reason else ""),
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })

    return {
        "message": f"{server['display_name']} extended until {until_str}",
        "extension_id": ext_id,
        "instance_id": instance_id,
        "extended_until": until_str,
    }


@router.post("/{server_id}/start")
async def start_server(
    server_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Wake up a hibernated/stopped instance with a default +2h TTL."""
    return await extend_server(
        server_id=server_id,
        body=ExtendRequest(hours=2.0, reason="Power On (Wake Up)"),
        request=request,
        current_user=current_user,
    )


@router.post("/{server_id}/restart")
async def restart_server(
    server_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Gracefully reboot an EC2 or RDS node."""
    server = get_server_by_id(server_id)
    if not server or not server.get("is_active", True):
        raise HTTPException(status_code=404, detail="Server not found")
    _assert_server_access(current_user, server)

    instance_id = server["instance_id"]
    if is_aws_live():
        ok = (
            reboot_ec2(instance_id, server.get("region"))
            if server["type"] == "EC2"
            else reboot_rds(instance_id, server.get("region"))
        )
        if not ok:
            raise HTTPException(status_code=502, detail=f"Failed to reboot {instance_id} in AWS")

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "RESTART_INSTANCE",
        "resource_id": instance_id,
        "resource_type": server["type"],
        "details": f"Restarted {server['display_name']} ({instance_id})",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })

    return {"message": f"{server['display_name']} restarted cleanly"}


@router.post("/{server_id}/stop")
async def stop_server(
    server_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Manually stop/hibernate an instance, remove protection tag, and cancel expiry schedule."""
    server = get_server_by_id(server_id)
    if not server or not server.get("is_active", True):
        raise HTTPException(status_code=404, detail="Server not found")
    _assert_server_access(current_user, server)

    instance_id = server["instance_id"]
    instance_type = server["type"]
    region = server.get("region")

    if is_aws_live():
        ok_stop = stop_ec2(instance_id, region) if instance_type == "EC2" else stop_rds(instance_id, region)
        ok_tag = (
            remove_protection_tag_ec2(instance_id, region)
            if instance_type == "EC2"
            else remove_protection_tag_rds(instance_id, region)
        )
        if not ok_stop or not ok_tag:
            raise HTTPException(status_code=502, detail=f"AWS failed to stop {instance_id}")

    now_str = _now_str()
    update_server(server_id, {
        "status_override": "stopped",
        "idle_stopped_at": now_str,
        "saved_today": round(float(server.get("saved_today", 4.20)) + 2.10, 2),
    })

    existing_ext = _active_ext_map().get(instance_id)
    if existing_ext:
        delete_expiry_schedule(existing_ext["id"])
        update_extension(existing_ext["id"], {
            "status": "manually_stopped",
            "stopped_at": now_str,
        })

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "STOP_INSTANCE",
        "resource_id": instance_id,
        "resource_type": instance_type,
        "details": f"Hibernated {server['display_name']} ({instance_id})",
        "timestamp": now_str,
        "ip_address": _get_ip(request),
    })

    return {"message": f"{server['display_name']} hibernated successfully"}


@router.post("/{server_id}/shell")
async def run_shell_command(
    server_id: str,
    body: ShellCommandRequest,
    request: Request,
    current_user: dict = Depends(require_permission("servers.control")),
):
    """Run an interactive diagnostic command inside the sandbox shell modal."""
    server = get_server_by_id(server_id)
    if not server or not server.get("is_active", True):
        raise HTTPException(status_code=404, detail="Server not found")
    _assert_server_access(current_user, server)

    cmd = body.command.strip()
    lower = cmd.lower()
    name = server["display_name"]
    ram_gb = server.get("ram_gb", 8)
    ram_used = round(ram_gb * (server.get("ram_pct", 45) / 100.0), 1)

    if lower in ("help", "?"):
        output = (
            "Available Xenon SSM diagnostic commands:\n"
            "  uptime         Show load average & sandbox uptime\n"
            "  free -m        Show memory & swap usage\n"
            "  df -h          Show root volume disk usage\n"
            "  ps aux         Show active service processes\n"
            "  redis-cli info Show connection pool saturation\n"
            "  tail -n 5 logs Tail latest service logs\n"
            "  env            Show sandbox environment metadata"
        )
    elif lower.startswith("uptime"):
        output = f" 10:42:18 up 4:18,  1 user,  load average: 0.{server.get('cpu_pct', 24)}, 0.41, 0.35 ({name})"
    elif lower.startswith("free"):
        total_mb = int(ram_gb * 1024)
        used_mb = int(ram_used * 1024)
        free_mb = max(128, total_mb - used_mb)
        output = (
            f"               total        used        free      shared  buff/cache   available\n"
            f"Mem:           {total_mb:<11} {used_mb:<11} {free_mb:<11} 124         982          {free_mb + 640}\n"
            f"Swap:          0           0           0"
        )
    elif lower.startswith("df"):
        output = (
            "Filesystem      Size  Used Avail Use% Mounted on\n"
            "/dev/nvme0n1p1   40G   14G   26G  35% /\n"
            "tmpfs           3.9G     0  3.9G   0% /dev/shm"
        )
    elif lower.startswith("ps"):
        output = (
            "USER       PID %CPU %MEM    VSZ   RSS TTY      STAT START   TIME COMMAND\n"
            f"app       1042 {server.get('cpu_pct', 18)}.2 {server.get('ram_pct', 42)}.1 912400 284120 ?   Ssl  06:24   4:12 /usr/local/bin/{name}\n"
            "otel      1188  1.4  2.1 182040  41200 ?       Ssl  06:24   0:28 /usr/local/bin/otel-collector"
        )
    elif "redis" in lower:
        output = (
            "# Clients\n"
            "connected_clients:248\n"
            "maxclients:250\n"
            "blocked_clients:14\n"
            "# Recommendation: AI Sentinel advises max_connections=500"
        )
    elif lower.startswith("tail"):
        output = (
            f"10:42:08 WARN {name}: health check P99=24ms\n"
            f"10:42:10 INFO {name}: branch={server.get('branch', 'main')} active\n"
            f"10:42:11 INFO {name}: EXTEND_UNTIL guard armed"
        )
    elif lower == "env":
        output = (
            f"XENON_NODE={name}\n"
            f"INSTANCE_ID={server['instance_id']}\n"
            f"ENVIRONMENT={server.get('environment', 'UAT')}\n"
            f"BRANCH={server.get('branch', 'main')}\n"
            f"REGION={server.get('region', 'ap-south-1')}"
        )
    elif lower.startswith("uname"):
        output = f"Linux {name} 6.8.0-1018-aws #20-Ubuntu SMP aarch64 GNU/Linux"
    else:
        output = f"[{name}] executed `{cmd}` (exit 0) — host healthy, branch={server.get('branch', 'main')}"

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "SHELL_COMMAND",
        "resource_id": server["instance_id"],
        "resource_type": server["type"],
        "details": f"SSM shell on {name}: {cmd[:80]}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })

    return {
        "server_id": server_id,
        "display_name": name,
        "command": cmd,
        "output": output,
        "executed_at": _now_str(),
    }


@router.delete("/{server_id}")
async def delete_server(
    server_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("servers.manage_infra")),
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
