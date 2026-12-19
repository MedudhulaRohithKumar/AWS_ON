"""
Xenon Cross-Team Workflow & Release Gate Router (`/api/workflows/*`)
====================================================================
Unified collaboration & build-approval flow across 6 teams:
  DEV · QA · DB · DEVOPS · AI · CYBER_SECURITY

End-to-End Release Gate Flow:
  1. Dev creates a Build Ticket (optionally flagging `requires_db_change=True`).
  2. Teams discuss directly on the ticket thread (tagging their team).
  3. If DB change is required -> DB team completes & signs off FIRST (`db-complete`).
     Approvers are BLOCKED (HTTP 409) until DB gate passes.
  4. Build Approvers accept the merge request / ticket (`approve-build`) ->
     triggers linked CodePipeline / Jenkins build.
  5. Build result (`build-result`) automatically dispatches email to ALL
     Super Admin configured mail recipients.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from middleware.auth_middleware import require_permission
from services.codecommit_service import (
    aws_merge_and_start_pipeline,
    get_mr,
    is_user_approver,
    list_approvers,
    save_mr,
)
from services.mail_service import send_notification_email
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

router = APIRouter(prefix="/api/workflows", tags=["team-workflows"])

TEAMS_LIST = [
    {"id": "DEV", "label": "Dev", "color": "blue"},
    {"id": "QA", "label": "QA", "color": "emerald"},
    {"id": "DB", "label": "DB", "color": "amber"},
    {"id": "DEVOPS", "label": "DevOps", "color": "slate"},
    {"id": "AI", "label": "AI", "color": "violet"},
    {"id": "CYBER_SECURITY", "label": "Cyber Security", "color": "rose"},
]


def _get_ip(request: Request) -> str:
    fwd = request.headers.get("X-Forwarded-For")
    return fwd.split(",")[0].strip() if fwd else (
        request.client.host if request.client else "unknown"
    )


def _now_str() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class CreateTicketRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = ""
    team: str = "DEV"
    epic: str = "CORE API"
    priority: str = "P2 MEDIUM"
    status: str = "ready"
    points: int = 3
    assignee: str = "Unassigned"
    branch: str = ""
    repo_name: str = ""
    codepipeline_name: str = ""
    mr_id: str = ""
    linked_sandbox: str = ""
    requires_db_change: bool = False
    db_change_notes: str = ""
    approvers: List[str] = []


class UpdateTicketRequest(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    team: Optional[str] = None
    epic: Optional[str] = None
    priority: Optional[str] = None
    status: Optional[str] = None
    points: Optional[int] = None
    assignee: Optional[str] = None
    branch: Optional[str] = None
    repo_name: Optional[str] = None
    codepipeline_name: Optional[str] = None
    mr_id: Optional[str] = None
    linked_sandbox: Optional[str] = None
    badge_text: Optional[str] = None
    requires_db_change: Optional[bool] = None
    db_change_notes: Optional[str] = None


class CommentRequest(BaseModel):
    team: str = "DEV"
    text: str = Field(..., min_length=1, max_length=2000)


class GateActionRequest(BaseModel):
    comment: str = ""
    team: str = "DB"


class BuildResultRequest(BaseModel):
    result: str = "SUCCESS"  # SUCCESS | FAILED
    summary: str = ""
    build_number: Optional[int] = None


def _normalize_team(raw: Optional[str]) -> str:
    t = (raw or "DEV").strip().upper().replace(" ", "_").replace("-", "_")
    if t in ("CYBERSEC", "SECURITY", "CYBERSECURITY"):
        return "CYBER_SECURITY"
    valid = {x["id"] for x in TEAMS_LIST}
    return t if t in valid else "DEV"


def _normalize_issue(iss: dict) -> dict:
    """Enrich legacy seeded issues cleanly with team, DB gate & comments."""
    out = dict(iss)
    out.setdefault("description", f"Release workflow ticket linked to branch {out.get('branch') or 'main'}.")
    if "team" not in out:
        epic_u = (out.get("epic") or "").upper()
        if "AI" in epic_u:
            out["team"] = "AI"
        elif "INFRA" in epic_u or "FINOPS" in epic_u:
            out["team"] = "DEVOPS"
        elif "SEC" in epic_u:
            out["team"] = "CYBER_SECURITY"
        elif "DB" in epic_u:
            out["team"] = "DB"
        elif out.get("status") == "uat":
            out["team"] = "QA"
        else:
            out["team"] = "DEV"
    out.setdefault("requires_db_change", False)
    out.setdefault("db_change_status", "completed" if not out["requires_db_change"] else "pending")
    if not out["requires_db_change"]:
        out["db_change_status"] = "not_required"
    out.setdefault("db_change_notes", "")
    out.setdefault("repo_name", "xenon-payments-api")
    out.setdefault("codepipeline_name", "xenon-payments-uat-pipeline")
    out.setdefault("mr_id", "")
    out.setdefault("approvers", [a["username"] for a in list_approvers()])
    out.setdefault("comments", [])
    out.setdefault("build_status", "SUCCEEDED" if out.get("status") == "done" else "NOT_STARTED")
    return out


@router.get("")
async def list_workflows(
    epic: Optional[str] = Query(default=None),
    team: Optional[str] = Query(default=None),
    q: Optional[str] = Query(default=None),
    current_user: dict = Depends(require_permission("workflows.view")),
):
    state = get_workflows_state()
    sprint = state.get("sprint", {"name": "Release Cycle 24-B", "days_left": 4, "target_points": 48})
    raw_issues = state.get("issues", [])
    issues = [_normalize_issue(i) for i in raw_issues]

    team_counts = {"ALL": len(issues)}
    for t in TEAMS_LIST:
        team_counts[t["id"]] = sum(1 for i in issues if i.get("team") == t["id"])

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
    pending_db_gates = sum(
        1 for i in issues
        if i.get("requires_db_change") and i.get("db_change_status") != "completed" and i.get("status") != "done"
    )

    filtered = issues
    if epic and epic.upper() not in ("ALL", "ALL EPICS"):
        filtered = [i for i in filtered if (i.get("epic") or "").upper() == epic.upper()]
    if team and team.upper() not in ("ALL", "ALL TEAMS"):
        norm_t = _normalize_team(team)
        filtered = [i for i in filtered if i.get("team") == norm_t]
    if q:
        needle = q.strip().lower()
        filtered = [
            i for i in filtered
            if needle in i.get("key", "").lower()
            or needle in i.get("title", "").lower()
            or needle in i.get("team", "").lower()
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
        "teams": TEAMS_LIST,
        "team_counts": team_counts,
        "epic_counts": epic_counts,
        "approvers": list_approvers(),
        "can_approve": is_user_approver(current_user),
        "summary": {
            "active_uat_sandboxes": active_uat,
            "pending_db_gates": pending_db_gates,
            "merged_count": 6 + sum(1 for i in issues if i.get("status") == "done"),
            "in_canary_count": sum(1 for i in issues if i.get("badge_text") == "IN CANARY") + 1,
            "ai_qa_blockers": open_blockers,
        },
        "issues": filtered,
    }


@router.post("/issues")
async def create_issue(
    body: CreateTicketRequest,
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
    team_norm = _normalize_team(body.team)
    approvers = [a.strip() for a in body.approvers if a.strip()] or [a["username"] for a in list_approvers()]

    initial_status = "db_review" if body.requires_db_change and body.status == "ready" else body.status
    new_issue = {
        "id": f"iss-{next_num}",
        "key": issue_key,
        "title": body.title.strip(),
        "description": body.description.strip(),
        "team": team_norm,
        "epic": body.epic.upper(),
        "priority": body.priority,
        "status": initial_status,
        "points": body.points,
        "assignee": body.assignee or current_user["username"],
        "created_by": current_user["username"],
        "branch": body.branch or f"feat/{issue_key.lower()}",
        "repo_name": body.repo_name.strip() or "xenon-payments-api",
        "codepipeline_name": body.codepipeline_name.strip() or "xenon-payments-uat-pipeline",
        "mr_id": body.mr_id.strip(),
        "linked_sandbox": body.linked_sandbox,
        "requires_db_change": bool(body.requires_db_change),
        "db_change_status": "pending" if body.requires_db_change else "not_required",
        "db_change_notes": body.db_change_notes.strip(),
        "approvers": approvers,
        "build_status": "NOT_STARTED",
        "comments": [{
            "id": uuid.uuid4().hex[:8],
            "author": current_user["username"],
            "team": team_norm,
            "text": (
                f"Ticket created. DB Team gate required FIRST before build approval."
                if body.requires_db_change
                else "Ticket created and routed to Build Approvers."
            ),
            "created_at": _now_str(),
        }],
        "badge_text": "DB GATE FIRST" if body.requires_db_change else ("READY FOR QA" if initial_status == "uat" else ""),
        "ai_alert": False,
        "created_at": _now_str(),
    }
    issues.insert(0, new_issue)
    state.setdefault("sprint", {})["target_points"] = int(state["sprint"].get("target_points", 48)) + body.points
    save_workflows_state(state)

    send_notification_email(
        "db_change_requested" if body.requires_db_change else "ticket_created",
        f"[Xenon] Build Ticket {issue_key} ({team_norm}): {new_issue['title']}",
        (
            f"Ticket: {issue_key}\n"
            f"Team: {team_norm} | Created by: {current_user['username']}\n"
            f"Repository / Branch: {new_issue['repo_name']} ({new_issue['branch']})\n"
            f"DB Change First?: {'YES — DB Team action required first' if body.requires_db_change else 'No'}\n"
            f"DB Notes: {new_issue['db_change_notes'] or 'None'}\n"
            f"Approvers: {', '.join(approvers)}\n\n"
            f"{new_issue['description']}"
        ),
        teams=[team_norm.lower(), "devops"] + (["db"] if body.requires_db_change else []),
    )

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CREATE_TICKET",
        "resource_id": issue_key,
        "resource_type": "WORKFLOW",
        "details": f"Created build ticket {issue_key} (team={team_norm}, db_gate={body.requires_db_change}): {body.title}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return new_issue


@router.patch("/issues/{issue_id}")
async def update_issue(
    issue_id: str,
    body: UpdateTicketRequest,
    request: Request,
    current_user: dict = Depends(require_permission("workflows.manage")),
):
    state = get_workflows_state()
    issues = state.get("issues", [])
    target = next((i for i in issues if i["id"] == issue_id or i["key"] == issue_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Ticket not found")

    if body.title is not None:
        target["title"] = body.title
    if body.description is not None:
        target["description"] = body.description
    if body.team is not None:
        target["team"] = _normalize_team(body.team)
    if body.epic is not None:
        target["epic"] = body.epic.upper()
    if body.priority is not None:
        target["priority"] = body.priority
    if body.status is not None:
        target["status"] = body.status
        if body.status == "done" and not body.badge_text:
            target["badge_text"] = "DEPLOYED"
        elif body.status == "uat" and not body.badge_text and not target.get("badge_text"):
            target["badge_text"] = "READY FOR QA"
    if body.points is not None:
        target["points"] = body.points
    if body.assignee is not None:
        target["assignee"] = body.assignee
    if body.branch is not None:
        target["branch"] = body.branch
    if body.repo_name is not None:
        target["repo_name"] = body.repo_name
    if body.codepipeline_name is not None:
        target["codepipeline_name"] = body.codepipeline_name
    if body.mr_id is not None:
        target["mr_id"] = body.mr_id
    if body.linked_sandbox is not None:
        target["linked_sandbox"] = body.linked_sandbox
    if body.badge_text is not None:
        target["badge_text"] = body.badge_text
    if body.requires_db_change is not None:
        target["requires_db_change"] = bool(body.requires_db_change)
        target["db_change_status"] = "pending" if body.requires_db_change else "not_required"
    if body.db_change_notes is not None:
        target["db_change_notes"] = body.db_change_notes

    save_workflows_state(state)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "UPDATE_TICKET",
        "resource_id": target["key"],
        "resource_type": "WORKFLOW",
        "details": f"Updated {target['key']} (status={target['status']}, team={target.get('team', 'DEV')})",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return _normalize_issue(target)


@router.post("/issues/{issue_id}/comments")
async def add_ticket_comment(
    issue_id: str,
    body: CommentRequest,
    current_user: dict = Depends(require_permission("workflows.view")),
):
    state = get_workflows_state()
    target = next((i for i in state.get("issues", []) if i["id"] == issue_id or i["key"] == issue_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Ticket not found")
    team_norm = _normalize_team(body.team)
    comment = {
        "id": uuid.uuid4().hex[:8],
        "author": current_user["username"],
        "author_name": current_user.get("display_name") or current_user["username"],
        "team": team_norm,
        "text": body.text.strip(),
        "created_at": _now_str(),
    }
    target.setdefault("comments", []).append(comment)
    save_workflows_state(state)
    return {"comment": comment, "issue": _normalize_issue(target)}


@router.post("/issues/{issue_id}/db-complete")
async def complete_db_gate(
    issue_id: str,
    body: GateActionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("workflows.manage")),
):
    """DB team marks database changes complete — unlocks Build Approvers gate."""
    state = get_workflows_state()
    target = next((i for i in state.get("issues", []) if i["id"] == issue_id or i["key"] == issue_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Ticket not found")

    target["db_change_status"] = "completed"
    target["db_completed_by"] = current_user["username"]
    target["db_completed_at"] = _now_str()
    if target.get("status") in ("db_review", "ready", "open"):
        target["status"] = "awaiting_approval"
    target["badge_text"] = "DB DONE · READY"
    target.setdefault("comments", []).append({
        "id": uuid.uuid4().hex[:8],
        "author": current_user["username"],
        "team": "DB",
        "text": body.comment.strip() or "DB changes executed & verified. Build Approvers may now accept & trigger deploy.",
        "created_at": _now_str(),
    })
    save_workflows_state(state)

    # Sync linked CodeCommit MR if present
    if target.get("mr_id"):
        mr = get_mr(target["mr_id"])
        if mr:
            mr["db_change_status"] = "completed"
            mr["db_completed_by"] = current_user["username"]
            mr["db_completed_at"] = target["db_completed_at"]
            if mr.get("status") == "awaiting_db":
                mr["status"] = "open"
            save_mr(mr)

    send_notification_email(
        "db_change_completed",
        f"[Xenon] DB Gate Passed for {target['key']} — Ready for Approvers",
        (
            f"Ticket: {target['key']} — {target['title']}\n"
            f"DB Completed By: {current_user['username']}\n"
            f"Notes: {body.comment or 'Schema verified'}\n\n"
            f"Build Approvers can now accept and trigger the build."
        ),
        teams=["db", "dev", "devops", "qa"],
    )
    return _normalize_issue(target)


@router.post("/issues/{issue_id}/approve-build")
async def approve_ticket_and_trigger_build(
    issue_id: str,
    body: GateActionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("workflows.manage")),
):
    """Build Approver accepts merge request / ticket and triggers CodePipeline/build."""
    state = get_workflows_state()
    target = next((i for i in state.get("issues", []) if i["id"] == issue_id or i["key"] == issue_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Ticket not found")

    if not is_user_approver(current_user, target.get("approvers")):
        raise HTTPException(status_code=403, detail="Only configured Build Approvers or Owner can accept & trigger builds")

    if target.get("requires_db_change") and target.get("db_change_status") != "completed":
        raise HTTPException(
            status_code=409,
            detail="DB change gate is still pending! Complete the DB team step first before approvers can accept and deploy this build.",
        )

    exec_res = aws_merge_and_start_pipeline(
        target.get("repo_name") or "xenon-payments-api",
        None,
        target.get("branch") or "feat/main",
        "uat",
        target.get("codepipeline_name") or "xenon-payments-uat-pipeline",
    )

    target["status"] = "building"
    target["badge_text"] = "BUILD RUNNING"
    target["approved_by"] = current_user["username"]
    target["approved_at"] = _now_str()
    target["pipeline_execution_id"] = exec_res.get("pipeline_execution_id")
    target["build_status"] = exec_res.get("pipeline_status", "IN_PROGRESS")
    target.setdefault("comments", []).append({
        "id": uuid.uuid4().hex[:8],
        "author": current_user["username"],
        "team": _normalize_team(body.team or "DEVOPS"),
        "text": body.comment.strip() or f"Approved! Triggered build pipeline '{target.get('codepipeline_name')}' (exec={target['pipeline_execution_id']}).",
        "created_at": _now_str(),
    })
    save_workflows_state(state)

    mail_res = send_notification_email(
        "pipeline_started",
        f"[Xenon] Build Triggered for {target['key']}: {target['title']}",
        (
            f"Ticket: {target['key']}\n"
            f"Approved by: {current_user['username']}\n"
            f"Repository / Branch: {target.get('repo_name')} ({target.get('branch')})\n"
            f"Pipeline: {target.get('codepipeline_name')}\n"
            f"Execution ID: {target.get('pipeline_execution_id')}\n"
            f"DB Gate: {target.get('db_change_status')}\n"
            f"Comment: {body.comment or 'Approved for build & deploy'}"
        ),
        teams=["dev", "qa", "db", "devops", "ai", "cybersec"],
    )
    target["last_mail_status"] = mail_res.get("status")
    save_workflows_state(state)
    return _normalize_issue(target)


@router.post("/issues/{issue_id}/build-result")
async def record_ticket_build_result(
    issue_id: str,
    body: BuildResultRequest,
    current_user: dict = Depends(require_permission("workflows.manage")),
):
    """Records build outcome and emails ALL configured recipients."""
    state = get_workflows_state()
    target = next((i for i in state.get("issues", []) if i["id"] == issue_id or i["key"] == issue_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Ticket not found")

    res_up = body.result.strip().upper()
    target["build_status"] = "SUCCEEDED" if res_up in ("SUCCESS", "SUCCEEDED") else "FAILED"
    if target["build_status"] == "SUCCEEDED":
        target["status"] = "done"
        target["badge_text"] = "DEPLOYED"
    else:
        target["status"] = "uat"
        target["badge_text"] = "BUILD FAILED"
    target.setdefault("comments", []).append({
        "id": uuid.uuid4().hex[:8],
        "author": current_user["username"],
        "team": "DEVOPS",
        "text": f"Build {target['build_status']}" + (f" (#{body.build_number})" if body.build_number else "") + (f": {body.summary}" if body.summary else ""),
        "created_at": _now_str(),
    })
    save_workflows_state(state)

    send_notification_email(
        "build_completed",
        f"[Xenon] Build {target['build_status']} — {target['key']}: {target['title']}",
        (
            f"Build Outcome: {target['build_status']}\n"
            f"Ticket: {target['key']} — {target['title']}\n"
            f"Repository / Branch: {target.get('repo_name')} ({target.get('branch')})\n"
            f"Pipeline: {target.get('codepipeline_name')}\n"
            f"Summary: {body.summary or 'Build completed and notifications dispatched to all configured teams.'}"
        ),
        teams=["dev", "qa", "db", "devops", "ai", "cybersec"],
    )
    return _normalize_issue(target)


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
        raise HTTPException(status_code=404, detail="Ticket not found")
    removed = issues.pop(idx)
    save_workflows_state(state)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "DELETE_TICKET",
        "resource_id": removed["key"],
        "resource_type": "WORKFLOW",
        "details": f"Deleted {removed['key']}",
        "timestamp": _now_str(),
        "ip_address": _get_ip(request),
    })
    return {"message": f"Deleted {removed['key']}"}


@router.post("/sync")
async def sync_board(request: Request, current_user: dict = Depends(require_permission("workflows.manage"))):
    state = get_workflows_state()
    state.setdefault("sprint", {})["last_synced_at"] = _now_str()
    save_workflows_state(state)
    return {"message": "Team workflow board synced", "last_synced_at": state["sprint"]["last_synced_at"]}


@router.post("/batch-sandbox")
async def batch_sandbox_spinup(request: Request, current_user: dict = Depends(require_permission("workflows.manage"))):
    """Wake stopped sandboxes linked to workflow tickets, or extend active linked ones."""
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
                        "reason": "Release batch sandbox spin-up",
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
        "details": f"Batch sandbox spin-up ensured {len(woken) or len(linked_names)} release sandboxes ready",
        "timestamp": now_str,
        "ip_address": _get_ip(request),
    })

    return {
        "message": (
            f"Woke {len(woken)} sandbox nodes for current release cycle"
            if woken
            else f"All {len(linked_names)} linked sandboxes already running"
        ),
        "woken": woken,
    }
