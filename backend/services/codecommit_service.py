"""
Xenon CodeCommit & CodePipeline Governance Service
==================================================
Lets developers raise Merge/Pull Requests WITHOUT AWS Console access.
Dashboard-managed Approvers review and approve MRs -> merges in CodeCommit
-> triggers linked AWS CodePipeline -> emails all configured recipients.

Enforces the DB-Change Gate when `requires_db_change` is enabled on a linked
Team Workflow ticket or on the MR itself: DB team must mark DB changes complete
before approvers can merge & trigger the build.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import os
from typing import Any, Dict, List, Optional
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

DEFAULT_REPOS: List[Dict[str, Any]] = [
    {
        "id": "repo-payments-api",
        "repo_name": "xenon-payments-api",
        "description": "Core checkout & payment settlement API",
        "default_branch": "main",
        "branches": ["main", "uat", "dev", "feat/checkout-v2", "hotfix/redis-pool"],
        "codepipeline_name": "xenon-payments-uat-pipeline",
        "environment": "UAT",
        "region": "ap-south-1",
    },
    {
        "id": "repo-web-portal",
        "repo_name": "xenon-web-portal",
        "description": "Customer storefront & UAT frontend portal",
        "default_branch": "main",
        "branches": ["main", "uat", "dev", "feat/ui-refresh", "feat/apple-pay"],
        "codepipeline_name": "xenon-web-dev-pipeline",
        "environment": "DEV",
        "region": "ap-south-1",
    },
    {
        "id": "repo-db-migrations",
        "repo_name": "xenon-db-migrations",
        "description": "SQL schema migrations & RDS seed scripts",
        "default_branch": "main",
        "branches": ["main", "uat", "schema/v4.13-indexes"],
        "codepipeline_name": "xenon-db-migration-pipeline",
        "environment": "UAT",
        "region": "ap-south-1",
    },
]

DEFAULT_APPROVERS: List[Dict[str, Any]] = [
    {"username": "owner", "display_name": "Rohith Kumar", "email": "owner@xenon.io", "role_label": "Principal Approver"},
    {"username": "admin", "display_name": "Alex Rivera", "email": "admin@xenon.io", "role_label": "Release Manager"},
]

DEFAULT_MRS: List[Dict[str, Any]] = [
    {
        "id": "MR-104",
        "title": "Fix Redis pool timeout on checkout endpoint",
        "description": "Bumps max pool size to 400 and adds graceful retry backoff.",
        "repo_name": "xenon-payments-api",
        "source_branch": "hotfix/redis-pool",
        "target_branch": "uat",
        "codepipeline_name": "xenon-payments-uat-pipeline",
        "author": "sarah.k",
        "author_name": "Sarah K.",
        "approvers": ["owner", "admin"],
        "ticket_id": "OPS-434",
        "requires_db_change": True,
        "db_change_status": "completed",
        "db_completed_by": "dba-lead",
        "db_completed_at": "2026-12-18T11:20:00Z",
        "status": "open",  # open | approved | merged | rejected
        "aws_pr_id": None,
        "pipeline_execution_id": None,
        "pipeline_status": "NOT_STARTED",
        "comments": [],
        "created_at": "2026-12-18T10:15:00Z",
    },
    {
        "id": "MR-105",
        "title": "Add Apple Pay express button in UAT storefront",
        "description": "UI flow update behind feature flag apple_pay_v2.",
        "repo_name": "xenon-web-portal",
        "source_branch": "feat/apple-pay",
        "target_branch": "dev",
        "codepipeline_name": "xenon-web-dev-pipeline",
        "author": "sarah.k",
        "author_name": "Sarah K.",
        "approvers": ["admin"],
        "ticket_id": "OPS-436",
        "requires_db_change": False,
        "db_change_status": "not_required",
        "status": "merged",
        "approved_by": "admin",
        "approved_at": "2026-12-17T16:40:00Z",
        "aws_pr_id": None,
        "pipeline_execution_id": "exec-7f9a21bc",
        "pipeline_status": "SUCCEEDED",
        "comments": [],
        "created_at": "2026-12-17T14:05:00Z",
    },
]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _strip(row: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not row:
        return None
    return {k: v for k, v in row.items() if k not in ("PK", "SK", "GSI1PK", "GSI1SK", "ttl")}


def list_repos() -> List[Dict[str, Any]]:
    rows = query_pk("CODECOMMIT_REPOS", sk_prefix="REPO#") or []
    cleaned = [_strip(r) for r in rows if r]
    if not cleaned:
        # Attempt live AWS discovery first
        if is_aws_live() and boto3 is not None:
            try:
                cc = boto3.client("codecommit", region_name=os.environ.get("AWS_REGION", "ap-south-1"), config=_BOTO_CFG)
                aws_repos = cc.list_repositories().get("repositories", [])
                for ar in aws_repos[:25]:
                    rn = ar.get("repositoryName", "")
                    if not rn:
                        continue
                    item = {
                        "id": f"repo-{rn}",
                        "repo_name": rn,
                        "description": "Synced from AWS CodeCommit",
                        "default_branch": "main",
                        "branches": ["main", "uat", "dev"],
                        "codepipeline_name": f"{rn}-pipeline",
                        "environment": "UAT",
                        "region": os.environ.get("AWS_REGION", "ap-south-1"),
                        "source": "aws_codecommit_live",
                    }
                    put_item("CODECOMMIT_REPOS", f"REPO#{rn}", item)
                    cleaned.append(item)
            except Exception as exc:
                logger.warning("AWS CodeCommit list_repositories failed: %s", exc)
        if not cleaned:
            for r in DEFAULT_REPOS:
                put_item("CODECOMMIT_REPOS", f"REPO#{r['repo_name']}", r)
                cleaned.append(dict(r))
    return cleaned


def upsert_repo(data: Dict[str, Any]) -> Dict[str, Any]:
    repo_name = data["repo_name"].strip()
    item = {
        "id": f"repo-{repo_name}",
        "repo_name": repo_name,
        "description": (data.get("description") or "").strip(),
        "default_branch": (data.get("default_branch") or "main").strip(),
        "branches": [b.strip() for b in (data.get("branches") or ["main", "uat", "dev"]) if b.strip()],
        "codepipeline_name": (data.get("codepipeline_name") or "").strip(),
        "environment": (data.get("environment") or "UAT").upper(),
        "region": (data.get("region") or os.environ.get("AWS_REGION", "ap-south-1")).strip(),
        "updated_at": _now_iso(),
    }
    put_item("CODECOMMIT_REPOS", f"REPO#{repo_name}", item)
    return item


def delete_repo(repo_name: str) -> bool:
    return delete_item("CODECOMMIT_REPOS", f"REPO#{repo_name}")


def list_approvers() -> List[Dict[str, Any]]:
    rows = query_pk("CODECOMMIT_APPROVERS", sk_prefix="USER#") or []
    cleaned = [_strip(r) for r in rows if r]
    if not cleaned:
        for a in DEFAULT_APPROVERS:
            put_item("CODECOMMIT_APPROVERS", f"USER#{a['username']}", {**a, "added_at": _now_iso()})
            cleaned.append(dict(a))
    return cleaned


def add_approver(data: Dict[str, Any], added_by: str) -> Dict[str, Any]:
    uname = data["username"].strip()
    item = {
        "username": uname,
        "display_name": (data.get("display_name") or uname).strip(),
        "email": (data.get("email") or "").strip(),
        "role_label": (data.get("role_label") or "Build Approver").strip(),
        "added_by": added_by,
        "added_at": _now_iso(),
    }
    put_item("CODECOMMIT_APPROVERS", f"USER#{uname}", item)
    return item


def remove_approver(username: str) -> bool:
    return delete_item("CODECOMMIT_APPROVERS", f"USER#{username}")


def is_user_approver(user: Dict[str, Any], mr_approvers: Optional[List[str]] = None) -> bool:
    if (user.get("role") or "").lower() == "owner":
        return True
    perms = user.get("permissions") or {}
    if perms.get("codecommit.approve"):
        return True
    uname = user.get("username", "")
    global_approvers = {a["username"] for a in list_approvers()}
    if uname in global_approvers:
        return True
    if mr_approvers and uname in set(mr_approvers):
        return True
    return False


def list_mrs() -> List[Dict[str, Any]]:
    rows = query_pk("CODECOMMIT_MRS", sk_prefix="MR#") or []
    cleaned = [_strip(r) for r in rows if r]
    if not cleaned:
        for m in DEFAULT_MRS:
            put_item("CODECOMMIT_MRS", f"MR#{m['id']}", m)
            cleaned.append(dict(m))
    cleaned.sort(key=lambda x: x.get("created_at", ""), reverse=True)
    return cleaned


def get_mr(mr_id: str) -> Optional[Dict[str, Any]]:
    return _strip(get_item("CODECOMMIT_MRS", f"MR#{mr_id}"))


def save_mr(mr: Dict[str, Any]) -> Dict[str, Any]:
    put_item("CODECOMMIT_MRS", f"MR#{mr['id']}", mr)
    return mr


def next_mr_id() -> str:
    mrs = list_mrs()
    nums = []
    for m in mrs:
        mid = str(m.get("id", ""))
        if mid.startswith("MR-") and mid[3:].isdigit():
            nums.append(int(mid[3:]))
    return f"MR-{max(nums, default=105) + 1}"


def aws_create_pr_if_live(repo_name: str, title: str, description: str, source_branch: str, target_branch: str) -> Dict[str, Any]:
    if not is_aws_live() or boto3 is None:
        return {"mode": "local_sandbox", "aws_pr_id": None}
    try:
        cc = boto3.client("codecommit", region_name=os.environ.get("AWS_REGION", "ap-south-1"), config=_BOTO_CFG)
        resp = cc.create_pull_request(
            title=title,
            description=description,
            targets=[{
                "repositoryName": repo_name,
                "sourceReference": source_branch,
                "destinationReference": target_branch,
            }],
        )
        pr = resp.get("pullRequest", {})
        return {"mode": "aws_codecommit_live", "aws_pr_id": pr.get("pullRequestId")}
    except Exception as exc:
        logger.warning("CodeCommit create_pull_request failed: %s", exc)
        return {"mode": "local_fallback", "aws_pr_id": None, "error": str(exc)}


def aws_merge_and_start_pipeline(repo_name: str, aws_pr_id: Optional[str], source_branch: str, target_branch: str, pipeline_name: str) -> Dict[str, Any]:
    merge_result = {"merged_mode": "local_sandbox", "merge_note": "Simulated merge (local mode)"}
    pipe_result = {"pipeline_mode": "local_sandbox", "pipeline_execution_id": f"exec-{uuid.uuid4().hex[:8]}", "pipeline_status": "IN_PROGRESS"}

    if is_aws_live() and boto3 is not None:
        reg = os.environ.get("AWS_REGION", "ap-south-1")
        if aws_pr_id:
            try:
                cc = boto3.client("codecommit", region_name=reg, config=_BOTO_CFG)
                cc.merge_pull_request_by_fast_forward(
                    pullRequestId=aws_pr_id,
                    repositoryName=repo_name,
                )
                merge_result = {"merged_mode": "aws_codecommit_live", "merge_note": f"Merged PR #{aws_pr_id} via Fast-Forward"}
            except Exception as exc:
                logger.warning("CodeCommit merge failed: %s", exc)
                merge_result = {"merged_mode": "aws_codecommit_warning", "merge_note": f"AWS merge warning: {exc}"}

        if pipeline_name:
            try:
                cp = boto3.client("codepipeline", region_name=reg, config=_BOTO_CFG)
                resp = cp.start_pipeline_execution(name=pipeline_name)
                pipe_result = {
                    "pipeline_mode": "aws_codepipeline_live",
                    "pipeline_execution_id": resp.get("pipelineExecutionId"),
                    "pipeline_status": "IN_PROGRESS",
                }
            except Exception as exc:
                logger.warning("CodePipeline start failed: %s", exc)
                pipe_result = {
                    "pipeline_mode": "aws_codepipeline_error",
                    "pipeline_execution_id": None,
                    "pipeline_status": "FAILED_TO_START",
                    "pipeline_error": str(exc),
                }

    return {**merge_result, **pipe_result}
