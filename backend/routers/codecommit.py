"""
Xenon CodeCommit & CodePipeline Governance Router (`/api/codecommit/*`)
=======================================================================
Developers raise Merge Requests here without AWS Console access.
Dashboard-managed Approvers accept MRs -> merges in CodeCommit -> triggers
AWS CodePipeline -> sends email notifications to Super Admin configured mails.
Enforces DB-Change Gate before merge/deploy when `requires_db_change` is set.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from middleware.auth_middleware import require_permission
from services.auth_service import extract_client_ip
from services.codecommit_service import (
    add_approver,
    aws_create_pr_if_live,
    aws_merge_and_start_pipeline,
    delete_repo,
    get_mr,
    is_user_approver,
    list_approvers,
    list_mrs,
    list_repos,
    next_mr_id,
    remove_approver,
    save_mr,
    upsert_repo,
)
from services.mail_service import send_notification_email
from services.s3_service import get_workflows_state, log_activity, save_workflows_state

router = APIRouter(prefix="/api/codecommit", tags=["codecommit"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class RepoRequest(BaseModel):
    repo_name: str = Field(..., min_length=2, max_length=120)
    description: str = ""
    default_branch: str = "main"
    branches: List[str] = ["main", "uat", "dev"]
    codepipeline_name: str = ""
    environment: str = "UAT"
    region: str = "ap-south-1"


class ApproverRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    display_name: str = ""
    email: str = ""
    role_label: str = "Build Approver"


class CreateMrRequest(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = ""
    repo_name: str
    source_branch: str
    target_branch: str = "uat"
    codepipeline_name: str = ""
    approvers: List[str] = []
    ticket_id: str = ""
    requires_db_change: bool = False
    db_change_notes: str = ""


class DecisionRequest(BaseModel):
    comment: str = ""


def _require_admin_or_owner(user: dict) -> None:
    if (user.get("role") or "").lower() not in ("owner", "admin"):
        raise HTTPException(status_code=403, detail="Only Owner or Admin can manage repositories and approvers")


@router.get("/repos")
async def get_repos(current_user: dict = Depends(require_permission("codecommit.view"))):
    return {"repos": list_repos()}


@router.post("/repos")
async def save_repo_route(body: RepoRequest, request: Request, current_user: dict = Depends(require_permission("codecommit.view"))):
    _require_admin_or_owner(current_user)
    item = upsert_repo(body.model_dump())
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CODECOMMIT_UPSERT_REPO",
        "resource_id": item["repo_name"],
        "resource_type": "CODECOMMIT",
        "details": f"Registered CodeCommit repo {item['repo_name']} -> pipeline {item['codepipeline_name'] or 'none'}",
        "timestamp": _now_iso(),
        "ip_address": extract_client_ip(request),
    })
    return item


@router.delete("/repos/{repo_name}")
async def remove_repo_route(repo_name: str, current_user: dict = Depends(require_permission("codecommit.view"))):
    _require_admin_or_owner(current_user)
    delete_repo(repo_name)
    return {"deleted": True, "repo_name": repo_name}


@router.get("/approvers")
async def get_approvers(current_user: dict = Depends(require_permission("codecommit.view"))):
    return {"approvers": list_approvers()}


@router.post("/approvers")
async def add_approver_route(body: ApproverRequest, request: Request, current_user: dict = Depends(require_permission("codecommit.view"))):
    _require_admin_or_owner(current_user)
    item = add_approver(body.model_dump(), added_by=current_user["username"])
    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CODECOMMIT_ADD_APPROVER",
        "resource_id": item["username"],
        "resource_type": "CODECOMMIT",
        "details": f"Added dashboard approver '{item['username']}' ({item.get('role_label')})",
        "timestamp": _now_iso(),
        "ip_address": extract_client_ip(request),
    })
    return item


@router.delete("/approvers/{username}")
async def delete_approver_route(username: str, current_user: dict = Depends(require_permission("codecommit.view"))):
    _require_admin_or_owner(current_user)
    remove_approver(username)
    return {"removed": True, "username": username}


@router.get("/mrs")
async def get_merge_requests(
    status: Optional[str] = None,
    current_user: dict = Depends(require_permission("codecommit.view")),
):
    mrs = list_mrs()
    if status and status.lower() != "all":
        mrs = [m for m in mrs if str(m.get("status", "")).lower() == status.lower()]
    return {
        "merge_requests": mrs,
        "can_approve": is_user_approver(current_user),
        "approvers": list_approvers(),
    }


@router.post("/mrs")
async def create_merge_request(
    body: CreateMrRequest,
    request: Request,
    current_user: dict = Depends(require_permission("codecommit.view")),
):
    repos = {r["repo_name"]: r for r in list_repos()}
    repo = repos.get(body.repo_name)
    pipeline_name = body.codepipeline_name.strip() or (repo.get("codepipeline_name", "") if repo else "")
    approvers = [a.strip() for a in body.approvers if a.strip()] or [a["username"] for a in list_approvers()]

    aws_res = aws_create_pr_if_live(body.repo_name, body.title, body.description, body.source_branch, body.target_branch)
    mr_id = next_mr_id()
    mr = {
        "id": mr_id,
        "title": body.title.strip(),
        "description": body.description.strip(),
        "repo_name": body.repo_name.strip(),
        "source_branch": body.source_branch.strip(),
        "target_branch": body.target_branch.strip(),
        "codepipeline_name": pipeline_name,
        "author": current_user["username"],
        "author_name": current_user.get("display_name") or current_user["username"],
        "approvers": approvers,
        "ticket_id": body.ticket_id.strip(),
        "requires_db_change": bool(body.requires_db_change),
        "db_change_notes": body.db_change_notes.strip(),
        "db_change_status": "pending" if body.requires_db_change else "not_required",
        "status": "awaiting_db" if body.requires_db_change else "open",
        "aws_pr_id": aws_res.get("aws_pr_id"),
        "aws_mode": aws_res.get("mode"),
        "pipeline_execution_id": None,
        "pipeline_status": "NOT_STARTED",
        "comments": [],
        "created_at": _now_iso(),
    }
    save_mr(mr)

    # Notify configured emails + DB team if DB change required
    teams = ["devops", "dev"] + (["db"] if mr["requires_db_change"] else [])
    extra_emails = [a["email"] for a in list_approvers() if a.get("email") and a["username"] in approvers]
    mail_event = "db_change_requested" if mr["requires_db_change"] else "mr_created"
    mail_res = send_notification_email(
        mail_event,
        f"[Xenon] Merge Request {mr_id} raised: {mr['title']}",
        (
            f"Merge Request: {mr_id}\n"
            f"Repository: {mr['repo_name']} ({mr['source_branch']} -> {mr['target_branch']})\n"
            f"Raised by: {mr['author_name']} ({mr['author']})\n"
            f"Linked Ticket: {mr['ticket_id'] or 'None'}\n"
            f"DB Change Required First: {'YES — DB Team must complete before approval' if mr['requires_db_change'] else 'No'}\n"
            f"Pipeline on Approval: {pipeline_name or 'None'}\n"
            f"Approvers: {', '.join(approvers)}\n\n"
            f"{mr['description']}"
        ),
        extra_recipients=extra_emails,
        teams=teams,
    )
    mr["last_mail_status"] = mail_res.get("status")
    save_mr(mr)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CODECOMMIT_CREATE_MR",
        "resource_id": mr_id,
        "resource_type": "CODECOMMIT",
        "details": f"Raised {mr_id} on {mr['repo_name']} ({mr['source_branch']} -> {mr['target_branch']})",
        "timestamp": _now_iso(),
        "ip_address": extract_client_ip(request),
    })
    return mr


@router.post("/mrs/{mr_id}/db-complete")
async def mark_mr_db_complete(
    mr_id: str,
    body: DecisionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("codecommit.view")),
):
    mr = get_mr(mr_id)
    if not mr:
        raise HTTPException(status_code=404, detail="Merge Request not found")
    mr["db_change_status"] = "completed"
    mr["db_completed_by"] = current_user["username"]
    mr["db_completed_at"] = _now_iso()
    if mr.get("status") == "awaiting_db":
        mr["status"] = "open"
    mr.setdefault("comments", []).append({
        "id": uuid.uuid4().hex[:8],
        "author": current_user["username"],
        "team": "DB",
        "text": body.comment.strip() or "DB changes completed & verified. Unblocking build approvers.",
        "created_at": _now_iso(),
    })
    save_mr(mr)

    send_notification_email(
        "db_change_completed",
        f"[Xenon] DB Change Completed for {mr_id} — Ready for Approval",
        (
            f"DB team ({current_user['username']}) completed DB changes for {mr_id} ({mr['repo_name']}).\n"
            f"Build approvers can now approve this merge request and trigger CodePipeline ({mr.get('codepipeline_name') or 'N/A'}).\n"
            f"Notes: {body.comment or 'Verified'}"
        ),
        teams=["db", "devops", "dev"],
    )
    return mr


@router.post("/mrs/{mr_id}/approve")
async def approve_merge_request(
    mr_id: str,
    body: DecisionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("codecommit.view")),
):
    mr = get_mr(mr_id)
    if not mr:
        raise HTTPException(status_code=404, detail="Merge Request not found")
    if not is_user_approver(current_user, mr.get("approvers")):
        raise HTTPException(status_code=403, detail="Only dashboard-configured Approvers or Owner can approve this Merge Request")
    if mr.get("status") == "merged":
        raise HTTPException(status_code=409, detail="Merge Request is already merged")

    # Enforce mandatory DB-Change Gate before approval/deploy
    if mr.get("requires_db_change") and mr.get("db_change_status") != "completed":
        raise HTTPException(
            status_code=409,
            detail="DB change gate is locked! The DB team must complete & approve the DB changes first before build approvers can merge and trigger CodePipeline.",
        )

    # Merge PR in CodeCommit + trigger linked AWS CodePipeline
    exec_res = aws_merge_and_start_pipeline(
        mr["repo_name"],
        mr.get("aws_pr_id"),
        mr["source_branch"],
        mr["target_branch"],
        mr.get("codepipeline_name", ""),
    )

    mr["status"] = "merged"
    mr["approved_by"] = current_user["username"]
    mr["approved_at"] = _now_iso()
    mr["approval_comment"] = body.comment.strip()
    mr["merge_note"] = exec_res.get("merge_note")
    mr["pipeline_execution_id"] = exec_res.get("pipeline_execution_id")
    mr["pipeline_status"] = exec_res.get("pipeline_status", "IN_PROGRESS")
    mr["pipeline_mode"] = exec_res.get("pipeline_mode")
    mr.setdefault("comments", []).append({
        "id": uuid.uuid4().hex[:8],
        "author": current_user["username"],
        "team": "DEVOPS",
        "text": body.comment.strip() or f"Approved & merged. Triggered CodePipeline {mr.get('codepipeline_name') or 'N/A'} ({mr['pipeline_execution_id']}).",
        "created_at": _now_iso(),
    })
    save_mr(mr)

    # Sync linked Team Workflow ticket if present
    if mr.get("ticket_id"):
        wf_state = get_workflows_state()
        for iss in wf_state.get("issues", []):
            if iss.get("key") == mr["ticket_id"] or iss.get("id") == mr["ticket_id"]:
                iss["status"] = "building"
                iss["pipeline_execution_id"] = mr["pipeline_execution_id"]
                iss["approved_by"] = current_user["username"]
                iss["approved_at"] = mr["approved_at"]
                iss.setdefault("comments", []).append({
                    "id": uuid.uuid4().hex[:8],
                    "author": current_user["username"],
                    "team": "DEVOPS",
                    "text": f"MR {mr_id} approved — CodePipeline '{mr.get('codepipeline_name')}' started (exec={mr['pipeline_execution_id']}).",
                    "created_at": _now_iso(),
                })
                save_workflows_state(wf_state)
                break

    mail_res = send_notification_email(
        "pipeline_started",
        f"[Xenon] {mr_id} Approved & CodePipeline Started: {mr['repo_name']}",
        (
            f"Merge Request {mr_id} has been APPROVED and merged.\n"
            f"Approved by: {current_user['username']}\n"
            f"Repository: {mr['repo_name']} ({mr['source_branch']} -> {mr['target_branch']})\n"
            f"CodePipeline: {mr.get('codepipeline_name') or 'N/A'}\n"
            f"Execution ID: {mr.get('pipeline_execution_id') or 'N/A'}\n"
            f"Status: {mr.get('pipeline_status')}\n"
            f"Comment: {body.comment or 'Approved for deployment'}"
        ),
        teams=["dev", "qa", "devops", "db", "ai", "cybersec"],
    )
    mr["mail_dispatch"] = {"status": mail_res.get("status"), "recipients": mail_res.get("recipients", [])}
    save_mr(mr)

    log_activity({
        "id": str(uuid.uuid4()),
        "user_id": current_user["id"],
        "username": current_user["username"],
        "action": "CODECOMMIT_APPROVE_MR",
        "resource_id": mr_id,
        "resource_type": "CODECOMMIT",
        "details": f"Approved {mr_id}, triggered CodePipeline {mr.get('codepipeline_name')} ({mr.get('pipeline_execution_id')}), notified {len(mail_res.get('recipients', []))} email(s)",
        "timestamp": _now_iso(),
        "ip_address": extract_client_ip(request),
    })
    return mr


@router.post("/mrs/{mr_id}/reject")
async def reject_merge_request(
    mr_id: str,
    body: DecisionRequest,
    request: Request,
    current_user: dict = Depends(require_permission("codecommit.view")),
):
    mr = get_mr(mr_id)
    if not mr:
        raise HTTPException(status_code=404, detail="Merge Request not found")
    if not is_user_approver(current_user, mr.get("approvers")):
        raise HTTPException(status_code=403, detail="Only dashboard-configured Approvers or Owner can reject this Merge Request")

    mr["status"] = "rejected"
    mr["rejected_by"] = current_user["username"]
    mr["rejected_at"] = _now_iso()
    mr["rejection_reason"] = body.comment.strip() or "Changes requested by approver"
    mr.setdefault("comments", []).append({
        "id": uuid.uuid4().hex[:8],
        "author": current_user["username"],
        "team": "DEVOPS",
        "text": f"Rejected: {mr['rejection_reason']}",
        "created_at": _now_iso(),
    })
    save_mr(mr)

    send_notification_email(
        "mr_rejected",
        f"[Xenon] Merge Request {mr_id} Rejected: {mr['title']}",
        f"MR {mr_id} on {mr['repo_name']} was rejected by {current_user['username']}.\nReason: {mr['rejection_reason']}",
        teams=["dev", "devops"],
    )
    return mr
