from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class UserRole(str, Enum):
    owner = "owner"
    admin = "admin"
    user = "user"


class ResourceType(str, Enum):
    EC2 = "EC2"
    RDS = "RDS"


class ExtensionStatus(str, Enum):
    active = "active"
    expired = "expired"
    manually_stopped = "manually_stopped"


# ─── Auth & User Models ────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str
    force: bool = False


class DemoSessionRequest(BaseModel):
    role: Optional[UserRole] = UserRole.owner


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(..., min_length=6)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=2, max_length=64)
    email: str = "dev@xenon.io"
    emails: Optional[List[str]] = None
    password: str = Field(..., min_length=4)
    role: UserRole = UserRole.user
    technology: str = ""
    allowed_jobs: List[str] = []
    assigned_servers: List[str] = []
    permissions: Optional[Dict[str, bool]] = None
    display_name: Optional[str] = None
    title: Optional[str] = None


class UpdateUserRequest(BaseModel):
    new_username: Optional[str] = None
    email: Optional[str] = None
    emails: Optional[List[str]] = None
    role: Optional[UserRole] = None
    is_active: Optional[bool] = None
    password: Optional[str] = None
    technology: Optional[str] = None
    allowed_jobs: Optional[List[str]] = None
    assigned_servers: Optional[List[str]] = None
    permissions: Optional[Dict[str, bool]] = None
    display_name: Optional[str] = None
    title: Optional[str] = None


class UserResponse(BaseModel):
    id: str
    username: str
    email: str
    emails: List[str] = []
    role: str
    technology: str = ""
    allowed_jobs: List[str] = []
    assigned_servers: List[str] = []
    permissions: Dict[str, bool] = {}
    is_active: bool
    created_at: str
    display_name: Optional[str] = None
    title: Optional[str] = None
    avatar_url: Optional[str] = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserResponse


# ─── Infra Registry & Server Models ────────────────────────────────────────

class InfraUpsertRequest(BaseModel):
    key: str = Field(..., min_length=2, max_length=64)
    display_name: str
    type: str = "instance"  # instance | db
    technology: str = "both"  # java | dotnet | both
    value: str = ""
    region: str = "ap-south-1"
    env_key: Optional[str] = None


class ExtendRequest(BaseModel):
    extended_until: Optional[str] = None
    hours: Optional[float] = None
    reason: Optional[str] = None


class AddServerRequest(BaseModel):
    instance_id: str
    type: ResourceType = ResourceType.EC2
    display_name: str
    region: str = "ap-south-1"
    environment: str = "UAT"
    env_scope: str = "Staging-UAT"
    cluster: str = "us-east-k8s-staging"
    instance_class: str = "t4g.medium"
    branch: str = "main"
    owner: Optional[str] = None
    squad: str = "Core Platform & API"
    internal_url: Optional[str] = None
    schedule_preset: str = "Auto-sleep 19:00 UTC"


class BulkServerActionRequest(BaseModel):
    hours: float = 2.0
    environment: Optional[str] = None
    cluster: Optional[str] = None
    server_ids: Optional[List[str]] = None


class ShellCommandRequest(BaseModel):
    command: str


class ServerResponse(BaseModel):
    id: str
    instance_id: str
    type: str
    display_name: str
    region: str
    is_active: bool
    added_at: str
    status: Optional[str] = None


class ExtensionResponse(BaseModel):
    id: str
    user_id: str
    username: str
    instance_id: str
    instance_type: str
    display_name: str
    extended_until: str
    requested_at: str
    status: str


# ─── CI/CD & Jenkins Pipeline Models ───────────────────────────────────────

class TriggerPipelineRequest(BaseModel):
    name: str = "main → prod-deploy"
    branch: str = "main"
    target_env: str = "Staging-UAT"
    commit_message: str = "chore: manual xenon trigger"


class CreatePipelineConfigRequest(BaseModel):
    name: str
    branch: str = "main"
    target_env: str = "Staging-UAT"
    canary_enabled: bool = True


class CanarySettingsRequest(BaseModel):
    canary_default_step_pct: Optional[int] = None
    canary_error_threshold_pct: Optional[float] = None
    canary_auto_rollback: Optional[bool] = None


class JenkinsDeployRequest(BaseModel):
    pipeline_key: str
    svn_url: str


class JenkinsJobRequest(BaseModel):
    pipeline_key: str
    jenkins_job: str
    label: str
    technology: str = "Java"
    application: str = "Core Platform"
    required_infra: List[str] = ["jenkins", "uat", "db"]
    default_svn_url: str = ""
    description: str = ""


class PipelineCheckinRequest(BaseModel):
    secret: str = ""
    checkin_secret: Optional[str] = None
    pipeline_key: str = ""
    jenkins_job: str = ""
    build_number: int = 0
    action: Optional[str] = None


class LegacyActionRequest(BaseModel):
    action: str
    username: Optional[str] = None
    password: Optional[str] = None
    force: Optional[bool] = False
    target: Optional[str] = None
    service: Optional[str] = None
    pipeline_key: Optional[str] = None
    svn_url: Optional[str] = None
    entry_id: Optional[str] = None
    secret: Optional[str] = None
    build_number: Optional[int] = None
    data: Optional[Dict[str, Any]] = None


# ─── Workflows / Jira Models ───────────────────────────────────────────────

class CreateIssueRequest(BaseModel):
    title: str
    epic: str = "CORE API"
    priority: str = "P2 MEDIUM"
    status: str = "ready"
    points: int = 3
    assignee: str = "Unassigned"
    branch: str = ""
    linked_sandbox: str = ""


class UpdateIssueRequest(BaseModel):
    title: Optional[str] = None
    epic: Optional[str] = None
    priority: Optional[str] = None
    status: Optional[str] = None
    points: Optional[int] = None
    assignee: Optional[str] = None
    branch: Optional[str] = None
    linked_sandbox: Optional[str] = None
    badge_text: Optional[str] = None


# ─── AI Log Doctor & Logs Models ───────────────────────────────────────────

class ChatRequest(BaseModel):
    message: str


class AnalyzeLogsRequest(BaseModel):
    query: str = ""
    service: str = "uat-payment-gateway-03"
    log_ids: List[str] = []


class AlertRulesRequest(BaseModel):
    ai_auto_remediate_uat: Optional[bool] = None
    ai_require_prod_approval: Optional[bool] = None
    ai_confidence_threshold: Optional[int] = None
    ai_slack_critical_alerts: Optional[bool] = None


class IngestLogRequest(BaseModel):
    simulate: bool = False
    level: str = "INFO"
    service: str = "uat-api-core"
    message: str = ""
    http_status: int = 200
    duration_ms: int = 18


# ─── Settings, Search & Public Models ──────────────────────────────────────

class UpdateIntegrationRequest(BaseModel):
    enabled: Optional[bool] = None
    config: Optional[Dict[str, Any]] = None


class UpdatePreferencesRequest(BaseModel):
    active_environment: Optional[str] = None
    active_cluster: Optional[str] = None
    auto_sleep_utc: Optional[str] = None
    default_ttl_hours: Optional[int] = None
    max_extension_hours: Optional[int] = None
    finops_monthly_goal: Optional[int] = None
    canary_default_step_pct: Optional[int] = None
    canary_error_threshold_pct: Optional[float] = None
    canary_auto_rollback: Optional[bool] = None
    ai_auto_remediate_uat: Optional[bool] = None
    ai_require_prod_approval: Optional[bool] = None
    ai_confidence_threshold: Optional[int] = None
    ai_slack_critical_alerts: Optional[bool] = None


class CreateApiKeyRequest(BaseModel):
    name: str
    scope: str = "read:all, servers:extend"


class NewsletterRequest(BaseModel):
    email: str
