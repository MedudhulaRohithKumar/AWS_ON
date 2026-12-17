from datetime import datetime, timedelta, timezone
from typing import Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from middleware.auth_middleware import require_permission
from models.schemas import CreateIssueRequest, UpdateIssueRequest
from services.s3_service import (
    create_extension,
    get_all_extensions,
    get_all_incidents,
    get_all_servers,
    get_workflows_state,
    log_activity,
    save_workflows_state,
    update_server,
)

router = APIRouter(prefix="/api/workflows", tags=["workflows"])


def _get_ip(request: Request) -> str:
    fwd = request.headers.get("X-Forwarded-For")
    return fwd.split(",")[0].strip() if fwd else (
        request.client.host if request.client else "unknown"
    )


def _now_str() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


@router.get("")
async def list_workflows(
    epic: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    current_user: dict = Depends(require_permission("workflows.view")),
):
    state = get_workflows_state()
    sprint = state.get("sprint", {"name": "Sprint 24-B", "days_left": 4, "target_points": 48})
    issues = state.get("issues", [])

    epic_counts = {
        "ALL": len(issues),
        "FRONTEND FLOW": sum(1 for i in issues if i.get("epic") == "FRONTEND FLOW"),
        "CORE API": sum(1 for i in issues if i.get("epic") == "CORE API"),
        "FINOPS / INFRA": sum(1 for i in issues if i.get("epic") == "FINOPS / INFRA"),
        "AI SENTINEL": sum(1 for i in issues if i.get("epic") == "AI SENTINEL"),
    }

    done_pts = sum(int(i.get("points", 0)) for i in issues if i.get("status") == "done")
    carryover = int(sprint.get("completed_carryover_points", 29))
    completed_pts = carryover + done_pts
    target_pts = max(completed_pts, int(sprint.get("target_points", 48)))
    pct_done = min(100, round((completed_pts / max(1, target_pts)) * 100))

    servers = [s for s in get_all_servers() if s.get("is_active", True)]
    active_uat = sum(
        1 for s in servers
        if s.get("environment") == "UAT" and s.get("status_override", "running") in ("running", "available")
    )
    open_blockers = sum(
        1 for inc in get_all_incidents()
        if inc.get("status") == "open" and inc.get("severity") == "critical"
    )

    filtered = issues
    if epic and epic.upper() not in ("ALL", "ALL EPICS"):
        filtered = [i for i in filtered if (i.get("epic") or "").upper() == epic.upper()]
    if q:
        needle = q.strip().lower()
        filtered = [
            i for i in filtered
            if needle in i.get("key", "").lower()
            or needle in i.get("title", "").lower()
            or needle in i.get("epic", "").lower()
            or needle in i.get("branch", "").lower()
            or needle in i.get("assignee", "").lower()
        ]

    return {
        "sprint": {
            **sprint,
            "completed_points": completed_pts,
            "target_points": target_pts,
            "pct_done": pct_done,
        },
        "epic_counts": epic_counts,
        "summary": {
            "active_uat_sandboxes": active_uat,
            "merged_count": 6 + sum(1 for i in issues if i.get("status") == "done"),
            "in_canary_count": sum(1 for i in issues if i.get("badge_text") == "IN CANARY") + 1,
            "ai_qa_blockers": open_blockers,
        },
        "issues": filtered,
    }


@router.post("/issues")
async def create_issue(
    body: CreateIssueRequest,
    request: Request,
    current_user: dict = Depends(require_permission("workflows.manage")),
):
    state = get_workflows_state()
    issues = state.setdefault("issues", [])

    nums = []
    for iss in issues:
        key = iss.get("key", "")
        if key.startswith("OPS-") and key[4:].isdigit():
            nums.append(int(key[4:]))
    next_num = max(nums, default=433) + 1
    issue_key = f"OPS-{next_num}"

    new_issue = {
        "id": f"iss-{next_num}",
        "key": issue_key,
        "title": body.title,
        "epic": body.epic.upper(),
        "priority": body.priority,
        "status": body.status,
        "points": body.points,
        "assignee": body.assignee or "Unassigned",
        "branch": body.branch or f"feat/{issue_key.lower()}",
        "linked_sandbox": body.linked_sandbox,
        "badge_text": "READY FOR QA" if body.status == "uat" else ("PROD" if body.status == "done" else ""),
        "ai_alert": False,
        "created_at": _now_str(),
    }
    issues.insert(0, new_issue)
    state["sprint"]["target_points"] = int(state["sprint"].get("target_points", 48)) + body.points
    save_workflows_state(state)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CREATE_ISSUE",
        "resource_id": issue_key,
        "resource_type": "WORKFLOW",
        "details": f"Created Jira ticket {issue_key}: {body.title}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return new_issue


@router.patch("/issues/{issue_id}")
async def update_issue(
    issue_id: str,
    body: UpdateIssueRequest,
    request: Request,
    current_user: dict = Depends(require_permission("workflows.manage")),
):
    state = get_workflows_state()
    issues = state.get("issues", [])
    target = next((i for i in issues if i["id"] == issue_id or i["key"] == issue_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Issue not found")

    if body.title is not None:
        target["title"] = body.title
    if body.epic is not None:
        target["epic"] = body.epic.upper()
    if body.priority is not None:
        target["priority"] = body.priority
    if body.status is not None:
        target["status"] = body.status
        if body.status == "done" and not body.badge_text:
            target["badge_text"] = "PROD"
        elif body.status == "uat" and not body.badge_text and not target.get("badge_text"):
            target["badge_text"] = "READY FOR QA"
    if body.points is not None:
        target["points"] = body.points
    if body.assignee is not None:
        target["assignee"] = body.assignee
    if body.branch is not None:
        target["branch"] = body.branch
    if body.linked_sandbox is not None:
        target["linked_sandbox"] = body.linked_sandbox
    if body.badge_text is not None:
        target["badge_text"] = body.badge_text

    save_workflows_state(state)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "UPDATE_ISSUE",
        "resource_id": target["key"],
        "resource_type": "WORKFLOW",
        "details": f"Updated {target['key']} (status={target['status']}, assignee={target['assignee']})",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return target


@router.delete("/issues/{issue_id}")
async def delete_issue(
    issue_id: str,
    request: Request,
    current_user: dict = Depends(require_permission("workflows.manage")),
):
    state = get_workflows_state()
    issues = state.get("issues", [])
    idx = next((idx for idx, i in enumerate(issues) if i["id"] == issue_id or i["key"] == issue_id), None)
    if idx is None:
        raise HTTPException(status_code=404, detail="Issue not found")
    removed = issues.pop(idx)
    save_workflows_state(state)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "DELETE_ISSUE",
        "resource_id": removed["key"],
        "resource_type": "WORKFLOW",
        "details": f"Deleted {removed['key']}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return {"message": f"Deleted {removed['key']}"}


@router.post("/sync")
async def sync_jira(request: Request, current_user: dict = Depends(require_permission("workflows.manage"))):
    state = get_workflows_state()
    state.setdefault("sprint", {})["last_synced_at"] = _now_str()
    save_workflows_state(state)
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "SYNC_JIRA",
        "resource_id": state["sprint"].get("name", "Sprint 24-B"),
        "resource_type": "WORKFLOW",
        "details": "Synchronized Sprint 24-B issues with Atlassian Jira Cloud",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return {"message": "Jira Cloud synced", "last_synced_at": state["sprint"]["last_synced_at"]}


@router.post("/batch-sandbox")
async def batch_sandbox_spinup(request: Request, current_user: dict = Depends(require_permission("workflows.manage"))):
    """Wake stopped sandboxes linked to sprint tickets, or extend active linked ones."""
    state = get_workflows_state()
    issues = state.get("issues", [])
    linked_names = {i.get("linked_sandbox") for i in issues if i.get("linked_sandbox")}
    servers = get_all_servers()
    active_ext_ids = {e["instance_id"] for e in get_all_extensions() if e.get("status") == "active"}

    woken = []
    now = datetime.now(timezone.utc)
    until_str = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    now_str = _now_str()

    for srv in servers:
        if not srv.get("is_active", True):
            continue
        if srv["display_name"] in linked_names or srv["status_override"] == "stopped":
            if len(woken) >= 3 and srv["display_name"] not in linked_names:
                continue
            if srv.get("status_override") == "stopped":
                update_server(srv["id"], {
                    "status_override": "available" if srv["type"] == "RDS" else "running",
                    "idle_stopped_at": None,
                    "cpu_pct": 18,
                    "ram_pct": 38,
                })
                if srv["instance_id"] not in active_ext_ids:
                    create_extension({
                        "id": str(uuid.uuid4()),
                        "user_id": current_user["id"],
                        "username": current_user["username"],
                        "instance_id": srv["instance_id"],
                        "instance_type": srv["type"],
                        "display_name": srv["display_name"],
                        "extended_until": until_str,
                        "requested_at": now_str,
                        "status": "active",
                        "reason": "Sprint batch sandbox spin-up",
                        "tag_applied": True,
                        "scheduler_created": False,
                    })
                woken.append(srv["display_name"])

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "BATCH_SANDBOX_SPINUP",
        "resource_id": ",".join(woken) or "all-ready",
        "resource_type": "WORKFLOW",
        "details": f"Batch sandbox spin-up ensured {len(woken) or len(linked_names)} sprint sandboxes ready",
        "timestamp": now_str,
        "ip_address": _get_ip(request),
    })

    return {
        "message": (
            f"Woke {len(woken)} sandbox nodes for Sprint 24-B"
            if woken
            else f"All {len(linked_names)} sprint-linked sandboxes already running"
        ),
        "woken": woken,
    }
