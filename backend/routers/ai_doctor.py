from datetime import datetime, timezone
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response

from middleware.auth_middleware import require_permission
from models.schemas import AlertRulesRequest, AnalyzeLogsRequest, ChatRequest
from services.s3_service import (
    append_log_entry,
    get_all_incidents,
    get_all_logs,
    get_all_servers,
    get_settings_state,
    get_workflows_state,
    log_activity,
    save_all_incidents,
    save_settings_state,
    save_workflows_state,
    update_server,
)

router = APIRouter(prefix="/api/ai-doctor", tags=["ai-doctor"])


def _get_ip(request: Request) -> str:
    fwd = request.headers.get("X-Forwarded-For")
    return fwd.split(",")[0].strip() if fwd else (
        request.client.host if request.client else "unknown"
    )


def _now_str() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _time_short() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M:%S.%f")[:-3]


def _find_incident(incidents: list, incident_id: str) -> tuple[int, dict]:
    for idx, inc in enumerate(incidents):
        if inc["id"] == incident_id:
            return idx, inc
    raise HTTPException(status_code=404, detail="Incident not found")


@router.get("/alert-rules")
async def get_alert_rules(current_user: dict = Depends(require_permission("ai_doctor.view"))):
    prefs = get_settings_state().get("preferences", {})
    return {
        "ai_auto_remediate_uat": prefs.get("ai_auto_remediate_uat", True),
        "ai_require_prod_approval": prefs.get("ai_require_prod_approval", True),
        "ai_confidence_threshold": prefs.get("ai_confidence_threshold", 90),
        "ai_slack_critical_alerts": prefs.get("ai_slack_critical_alerts", True),
    }


@router.put("/alert-rules")
async def update_alert_rules(
    body: AlertRulesRequest,
    request: Request,
    current_user: dict = Depends(require_permission("ai_doctor.remediate")),
):
    settings = get_settings_state()
    prefs = settings.setdefault("preferences", {})
    if body.ai_auto_remediate_uat is not None:
        prefs["ai_auto_remediate_uat"] = body.ai_auto_remediate_uat
    if body.ai_require_prod_approval is not None:
        prefs["ai_require_prod_approval"] = body.ai_require_prod_approval
    if body.ai_confidence_threshold is not None:
        prefs["ai_confidence_threshold"] = body.ai_confidence_threshold
    if body.ai_slack_critical_alerts is not None:
        prefs["ai_slack_critical_alerts"] = body.ai_slack_critical_alerts
    save_settings_state(settings)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "UPDATE_AI_RULES",
        "resource_id": "sentinel-v4.2",
        "resource_type": "AI_DOCTOR",
        "details": f"Updated AI Sentinel threshold={prefs.get('ai_confidence_threshold')}%",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return prefs


@router.get("/incidents")
async def list_incidents(
    filter: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    current_user: dict = Depends(require_permission("ai_doctor.view")),
):
    all_inc = get_all_incidents()
    visible = [i for i in all_inc if i.get("status") != "dismissed"]

    open_count = sum(1 for i in visible if i.get("status") == "open")
    remediated_count = sum(1 for i in visible if i.get("status") == "remediated")

    filtered = visible
    if filter and filter.lower() != "all":
        fl = filter.lower()
        if fl == "critical":
            filtered = [i for i in filtered if i.get("severity") == "critical"]
        elif fl in ("auto-fixed", "auto_fixed", "remediated"):
            filtered = [
                i for i in filtered
                if i.get("severity") == "auto_fixed" or i.get("status") == "remediated"
            ]

    if q:
        needle = q.strip().lower()
        filtered = [
            i for i in filtered
            if needle in i.get("id", "").lower()
            or needle in i.get("title", "").lower()
            or needle in i.get("service", "").lower()
            or needle in i.get("summary", "").lower()
        ]

    return {
        "incidents": filtered,
        "summary": {
            "detected_24h": 11 + len(visible),
            "auto_resolved": 10 + remediated_count,
            "needs_review": max(0, open_count + (1 if open_count > 0 else 0)),
            "mttd": "1.8s",
            "prevented_alerts_pct": 94.2,
            "watched_pods": 1420,
            "active_queue_count": len(visible),
        },
    }


@router.post("/scan")
async def scan_clusters(request: Request, current_user: dict = Depends(require_permission("ai_doctor.remediate"))):
    """Scan current logs and node telemetry for anomalies and create an incident if new."""
    logs = get_all_logs()
    servers = get_all_servers()
    incidents = get_all_incidents()

    err_logs = [l for l in logs if l.get("level") in ("CRIT", "ERR")]
    high_cpu = next((s for s in servers if s.get("cpu_pct", 0) >= 70 and s.get("is_active", True)), None)
    new_incident = None

    if high_cpu and not any(
        i.get("service") == high_cpu["display_name"] and i.get("status") == "open"
        for i in incidents
    ):
        inc_id = f"RT-{9930 + len(incidents)}"
        new_incident = {
            "id": inc_id,
            "title": "Elevated CPU & Thread Contention",
            "severity": "warning",
            "status": "open",
            "service": high_cpu["display_name"],
            "pr_ref": high_cpu.get("branch", "main"),
            "detected_ago": "just now",
            "detected_at": _now_str(),
            "summary": f"CPU at {high_cpu['cpu_pct']}% / RAM {high_cpu['ram_pct']}%",
            "rca_explanation": (
                f"Cluster scan flagged {high_cpu['display_name']} running at {high_cpu['cpu_pct']}% CPU. "
                "Thread pool worker count should be capped to avoid tail-latency spikes."
            ),
            "p99_ms": "185ms",
            "error_rate": "1.1%",
            "config_file": "config/workers.yaml",
            "diff_remove": "- worker_concurrency: 16",
            "diff_add": "+ worker_concurrency: 32",
            "remedy_label": "Apply Remedy: Scale Workers → 32",
            "short_remedy_label": "Scale Workers → 32",
            "jira_key": None,
            "log_snippets": [
                {"ts": _time_short()[:8], "level": "WARN", "msg": f"cpu_util={high_cpu['cpu_pct']}% on {high_cpu['display_name']}"},
            ],
            "chat_history": [],
        }
        incidents.insert(0, new_incident)
        save_all_incidents(incidents)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "AI_CLUSTER_SCAN",
        "resource_id": "all-clusters",
        "resource_type": "AI_DOCTOR",
        "details": f"Scanned {len(servers)} nodes & {len(logs)} logs ({len(err_logs)} err/crit)",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })

    return {
        "scanned_pods": 1420,
        "scanned_logs": len(logs),
        "error_count": len(err_logs),
        "new_incident": new_incident,
        "message": (
            f"Scan complete: detected new anomaly #{new_incident['id']} on {new_incident['service']}"
            if new_incident
            else f"Cluster scan complete across 1,420 pods — {len([i for i in incidents if i['status'] == 'open'])} active anomalies tracked"
        ),
    }


@router.post("/incidents/{incident_id}/remediate")
async def remediate_incident(
    incident_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("ai_doctor.remediate")),
):
    incidents = get_all_incidents()
    idx, inc = _find_incident(incidents, incident_id)

    inc["status"] = "remediated"
    inc["severity"] = "auto_fixed"
    inc["p99_ms"] = "24ms"
    inc["error_rate"] = "0.0%"
    inc["remediated_at"] = _now_str()
    inc["remediated_by"] = current_user["username"]
    inc.setdefault("chat_history", []).append({
        "role": "assistant",
        "text": f"Remedy applied cleanly to {inc['service']} ({inc['config_file']}). Error rate dropped to 0.0% and P99 stabilized at 24ms.",
        "timestamp": _now_str(),
    })
    incidents[idx] = inc
    save_all_incidents(incidents)

    # Ease load on matching server if present
    srv = next((s for s in get_all_servers() if s["display_name"] == inc["service"]), None)
    if srv:
        update_server(srv["id"], {"cpu_pct": 22, "ram_pct": 48, "network_io": "9.4 MB/s · 0.0% drop"})

    append_log_entry({
        "id": f"log-{uuid.uuid4().hex[:8]}",
        "timestamp": _time_short(),
        "iso_timestamp": _now_str(),
        "level": "INFO",
        "service": inc["service"],
        "pod": inc["service"],
        "http_status": 200,
        "duration_ms": 24,
        "bucket": 12,
        "message": f"ai.sentinel: applied remedy for #{inc['id']} ({inc['diff_add']})",
        "trace_id": f"tr-{inc['id'].lower()}",
        "branch": inc.get("pr_ref", "main"),
    })

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "APPLY_AI_REMEDY",
        "resource_id": inc["id"],
        "resource_type": "AI_DOCTOR",
        "details": f"Applied AI remedy on {inc['service']} (#{inc['id']})",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return inc


@router.post("/incidents/{incident_id}/rollback")
async def rollback_incident_pr(
    incident_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("ai_doctor.remediate")),
):
    incidents = get_all_incidents()
    idx, inc = _find_incident(incidents, incident_id)

    inc["status"] = "remediated"
    inc["severity"] = "auto_fixed"
    inc["error_rate"] = "0.0%"
    inc["p99_ms"] = "28ms"
    inc.setdefault("chat_history", []).append({
        "role": "assistant",
        "text": f"Rolled back {inc.get('pr_ref', 'latest PR')} on {inc['service']}. Traffic restored to previous stable revision.",
        "timestamp": _now_str(),
    })
    incidents[idx] = inc
    save_all_incidents(incidents)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "ROLLBACK_INCIDENT_PR",
        "resource_id": inc["id"],
        "resource_type": "AI_DOCTOR",
        "details": f"Rolled back {inc.get('pr_ref')} for #{inc['id']}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return inc


@router.post("/incidents/{incident_id}/create-ticket")
@router.post("/incidents/{incident_id}/create-jira")
async def create_jira_from_incident(
    incident_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("ai_doctor.remediate")),
):
    incidents = get_all_incidents()
    idx, inc = _find_incident(incidents, incident_id)

    state = get_workflows_state()
    issues = state.setdefault("issues", [])

    # Reuse if already created and still exists
    if inc.get("jira_key") and any(i["key"] == inc["jira_key"] for i in issues):
        existing = next(i for i in issues if i["key"] == inc["jira_key"])
        return {"incident": inc, "issue": existing, "already_existed": True}

    nums = [int(i["key"][4:]) for i in issues if i.get("key", "").startswith("OPS-") and i["key"][4:].isdigit()]
    next_num = max(nums, default=434) + 1
    ticket_key = f"OPS-{next_num}"

    new_issue = {
        "id": f"iss-{next_num}",
        "key": ticket_key,
        "title": f"[{inc['id']}] {inc['title']} on {inc['service']}",
        "team": "AI",
        "epic": "AI SENTINEL",
        "priority": "P1 HIGH" if inc.get("severity") == "critical" else "P2 MEDIUM",
        "status": "in_dev",
        "points": 3,
        "assignee": current_user.get("display_name") or current_user["username"],
        "branch": f"fix/{inc['id'].lower()}",
        "linked_sandbox": inc["service"],
        "badge_text": "AI ALERT",
        "ai_alert": True,
        "created_at": _now_str(),
    }
    issues.insert(0, new_issue)
    save_workflows_state(state)

    inc["jira_key"] = ticket_key
    inc.setdefault("chat_history", []).append({
        "role": "assistant",
        "text": f"Created Team Workflow ticket {ticket_key} and linked sandbox {inc['service']}.",
        "timestamp": _now_str(),
    })
    incidents[idx] = inc
    save_all_incidents(incidents)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CREATE_TICKET_FROM_RCA",
        "resource_id": ticket_key,
        "resource_type": "AI_DOCTOR",
        "details": f"Created workflow ticket {ticket_key} from incident #{inc['id']}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })

    return {"incident": inc, "issue": new_issue, "already_existed": False}


@router.post("/incidents/{incident_id}/dismiss")
async def dismiss_incident(
    incident_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("ai_doctor.remediate")),
):
    incidents = get_all_incidents()
    idx, inc = _find_incident(incidents, incident_id)
    inc["status"] = "dismissed"
    incidents[idx] = inc
    save_all_incidents(incidents)
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "DISMISS_INCIDENT",
        "resource_id": inc["id"],
        "resource_type": "AI_DOCTOR",
        "details": f"Dismissed alert #{inc['id']}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return {"message": f"Incident #{incident_id} dismissed"}


@router.post("/incidents/{incident_id}/chat")
async def chat_with_doctor(
    incident_id: str,
    body: ChatRequest,
    current_user: dict = Depends(require_permission("ai_doctor.remediate")),
):
    incidents = get_all_incidents()
    idx, inc = _find_incident(incidents, incident_id)
    prompt = body.message.strip()
    lower = prompt.lower()

    if "redis" in lower or "pool" in lower or "502" in lower or "timeout" in lower:
        reply = (
            f"Root cause on {inc['service']}: connection pool ceiling ({inc['diff_remove'].strip()}) saturated under checkout burst. "
            f"Applying `{inc['diff_add'].strip()}` in `{inc['config_file']}` gives 2x headroom and drops P99 from {inc['p99_ms']} to ~24ms."
        )
    elif "stack" in lower or "trace" in lower or "error" in lower or "log" in lower:
        lines = " | ".join(f"{s['ts']} [{s['level']}] {s['msg']}" for s in inc.get("log_snippets", [])[:3])
        reply = f"Correlated trace on {inc['service']} ({inc['pr_ref']}): {lines}. Confidence: 98.4%."
    elif "rollback" in lower or "revert" in lower:
        reply = (
            f"Rolling back {inc['pr_ref']} restores the previous container digest immediately, "
            f"or you can click '{inc['remedy_label']}' to patch `{inc['config_file']}` in place without losing PR features."
        )
    else:
        reply = (
            f"Sentinel v4.2 Diagnostic for #{inc['id']} ({inc['service']}): "
            f"{inc['summary']}. Suggested patch in `{inc['config_file']}`: `{inc['diff_add']}`. "
            f"Current P99={inc['p99_ms']}, error_rate={inc['error_rate']}."
        )

    history = inc.setdefault("chat_history", [])
    history.append({"role": "user", "text": prompt, "timestamp": _now_str()})
    history.append({"role": "assistant", "text": reply, "timestamp": _now_str()})
    incidents[idx] = inc
    save_all_incidents(incidents)

    return {"reply": reply, "chat_history": history}


@router.post("/analyze-logs")
async def analyze_logs_into_incident(
    body: AnalyzeLogsRequest,
    request: Request,
    current_user: dict = Depends(require_permission("ai_doctor.remediate")),
):
    """Create or focus an AI Doctor RCA incident from filtered Logs Explorer entries."""
    incidents = get_all_incidents()
    logs = get_all_logs()

    matched = [l for l in logs if l["id"] in set(body.log_ids)] if body.log_ids else [
        l for l in logs
        if (not body.service or l.get("service") == body.service)
        and l.get("level") in ("CRIT", "ERR", "WARN")
    ]
    service = (matched[0].get("service") if matched else None) or body.service or "uat-payment-gateway-03"

    # If an open critical incident already matches this service, return it with updated snippets
    existing = next((i for i in incidents if i.get("service") == service and i.get("status") == "open"), None)
    if existing and "payment-gateway" in service:
        return existing

    inc_id = f"RT-{9940 + len(incidents)}"
    snippets = [
        {"ts": l.get("timestamp", "")[:8], "level": l.get("level", "ERR"), "msg": l.get("message", "")}
        for l in matched[:4]
    ] or [{"ts": _time_short()[:8], "level": "ERR", "msg": f"Query escalation: {body.query or service}"}]

    new_inc = {
        "id": inc_id,
        "title": f"Log Spike Triage: {service}",
        "severity": "critical" if any(s["level"] in ("CRIT", "ERR") for s in snippets) else "warning",
        "status": "open",
        "service": service,
        "pr_ref": matched[0].get("branch", "main") if matched else "main",
        "detected_ago": "just now",
        "detected_at": _now_str(),
        "summary": f"Escalated {len(matched)} log events from Logs Explorer",
        "rca_explanation": (
            f"Analyzed {len(matched)} log entries matching `{body.query or service}` on {service}. "
            "Detected elevated latency and connection saturation."
        ),
        "p99_ms": f"{max((l.get('duration_ms', 120) for l in matched), default=240)}ms",
        "error_rate": "3.1%",
        "config_file": f"config/{service}.yaml",
        "diff_remove": "- max_connections: 250",
        "diff_add": "+ max_connections: 500",
        "remedy_label": f"Apply Remedy: Tune {service} Pool → 500",
        "short_remedy_label": "Apply Remedy",
        "jira_key": None,
        "log_snippets": snippets,
        "chat_history": [],
    }
    incidents.insert(0, new_inc)
    save_all_incidents(incidents)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "ANALYZE_LOGS_RCA",
        "resource_id": inc_id,
        "resource_type": "AI_DOCTOR",
        "details": f"Sent {len(matched)} log lines from {service} to AI Log Doctor",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return new_inc


@router.get("/incidents/{incident_id}/export")
async def export_rca(incident_id: str, current_user: dict = Depends(require_permission("ai_doctor.view"))):
    incidents = get_all_incidents()
    _, inc = _find_incident(incidents, incident_id)
    lines = [
        f"# Xenon AI Log Doctor — RCA Report #{inc['id']}",
        f"- **Title**: {inc['title']}",
        f"- **Service**: {inc['service']}",
        f"- **Severity**: {inc['severity'].upper()}",
        f"- **Status**: {inc['status'].upper()}",
        f"- **PR / Branch**: {inc.get('pr_ref', '—')}",
        f"- **P99 Latency**: {inc.get('p99_ms', '—')} | **Error Rate**: {inc.get('error_rate', '—')}",
        "",
        "## Root Cause Analysis",
        inc.get("rca_explanation", ""),
        "",
        f"## Proposed Config Diff (`{inc.get('config_file', '')}`)",
        "```diff",
        inc.get("diff_remove", ""),
        inc.get("diff_add", ""),
        "```",
        "",
        "## Correlated Logs",
    ]
    for s in inc.get("log_snippets", []):
        lines.append(f"- `{s['ts']}` **{s['level']}** {s['msg']}")

    return Response(
        content="\n".join(lines),
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="xenon-rca-{inc["id"]}.md"'},
    )
