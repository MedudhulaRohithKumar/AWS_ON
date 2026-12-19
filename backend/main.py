"""
Xenon — Infra, CI/CD, Owner Portal & AI Log Doctor
Unified local dev server (`uvicorn main:app`) & multi-purpose Lambda handler.

Architecture:
  - Production deploys as 8 separate AWS Lambda microservices (`backend/lambdas/*`)
    behind HTTP API Gateway sharing AWS DynamoDB (`XenonData`, 25 GB Free Tier).
  - Local dev mounts all 11 domain routers + static frontend in one process.
"""

from __future__ import annotations

import logging
import os
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles

try:
    from mangum import Mangum  # type: ignore
except ImportError:
    Mangum = None

from lambdas.factory import attach_sliding_refresh_middleware
from middleware.security_middleware import SecurityHeadersMiddleware
from models.schemas import LegacyActionRequest
from routers import (
    admin,
    ai_doctor,
    auth,
    codecommit,
    extensions,
    logs,
    metrics,
    owner,
    pipelines,
    servers,
    settings,
    traffic,
    workflows,
)
from services.auth_service import JWT_SECRET
from services.dynamo_service import maybe_rotate_logs

logger = logging.getLogger()
logger.setLevel(logging.INFO)

if JWT_SECRET.startswith("change-this"):
    logger.warning("⚠️ Using default JWT_SECRET. Configure a strong JWT_SECRET in production!")

enable_docs = os.environ.get("ENABLE_DOCS", "false").lower() in ("true", "1", "yes")

app = FastAPI(
    title="Xenon — Infra, CI/CD & AI Log Doctor",
    description="Infrastructure orchestration, UAT/Dev servers, Jenkins CI/CD, Owner Portal, Dynamic AWS Metrics & AI Log Doctor.",
    version="3.0.0",
    docs_url="/api/docs" if enable_docs else None,
    redoc_url="/api/redoc" if enable_docs else None,
    openapi_url="/api/openapi.json" if enable_docs else None,
)

attach_sliding_refresh_middleware(app)
app.add_middleware(SecurityHeadersMiddleware)

raw_origins = os.environ.get("ALLOWED_ORIGINS", "*").strip()
if raw_origins == "*":
    allowed_origins = ["*"]
    allow_credentials = False
else:
    allowed_origins = [o.strip() for o in raw_origins.split(",") if o.strip()]
    allow_credentials = True

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=allow_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "X-Requested-With"],
    expose_headers=["X-Refreshed-Token", "X-Auth-Reason"],
)


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.error("Internal unhandled error at %s %s: %s", request.method, request.url.path, exc, exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "An internal server error occurred. Please contact the administrator."},
    )


# ─── Unified Router Mounts (11 Routers across 8 Service Domains) ─────────────

app.include_router(auth.router)
app.include_router(owner.router)
app.include_router(servers.router)
app.include_router(extensions.router)
app.include_router(admin.router)
app.include_router(pipelines.router)
app.include_router(workflows.router)
app.include_router(traffic.router)
app.include_router(codecommit.router)
app.include_router(ai_doctor.router)
app.include_router(logs.router)
app.include_router(metrics.router)
app.include_router(settings.router)


@app.post("/api/jenkins-action")
async def legacy_jenkins_action(body: LegacyActionRequest, request: Request):
    return await pipelines.jenkins_action_dispatch(body, request)


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "service": "Xenon",
        "version": "3.0.0",
        "microservices": 10,
    }


def _read_favicon_svg() -> str:
    svg_path = os.path.join(os.path.dirname(__file__), "frontend", "favicon.svg")
    if os.path.exists(svg_path):
        with open(svg_path, "r", encoding="utf-8") as fh:
            return fh.read()
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none">'
        '<rect width="24" height="24" rx="6" fill="#272727"/>'
        '<g stroke="#ffffff" stroke-width="1.9" stroke-linecap="round">'
        '<path d="M6.8 6.8L10.3 10.3M17.2 6.8L13.7 10.3M6.8 17.2L10.3 13.7M17.2 17.2L13.7 13.7"/>'
        '<circle cx="5.8" cy="5.8" r="1.8" fill="#272727"/>'
        '<circle cx="18.2" cy="5.8" r="1.8" fill="#272727"/>'
        '<circle cx="5.8" cy="18.2" r="1.8" fill="#272727"/>'
        '<circle cx="18.2" cy="18.2" r="1.8" fill="#272727"/>'
        '</g><circle cx="12" cy="12" r="2.3" fill="#c8153d"/></svg>'
    )


@app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
@app.api_route("/favicon.svg", methods=["GET", "HEAD"], include_in_schema=False)
async def favicon():
    return Response(
        content=_read_favicon_svg(),
        media_type="image/svg+xml",
        headers={"Cache-Control": "public, max-age=86400"},
    )


frontend_dir = os.path.join(os.path.dirname(__file__), "frontend")
if os.path.exists(frontend_dir):
    app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")


mangum_handler = Mangum(app, lifespan="off") if Mangum is not None else None


from services.scheduler_service import handle_scheduler_event


def lambda_handler(event, context):
    if isinstance(event, dict) and (
        event.get("source") in ("csr-scheduler", "xenon-scheduler") or event.get("action") == "rotate_logs"
    ):
        return handle_scheduler_event(event, context)
    if mangum_handler is None:
        raise RuntimeError("mangum package is required to invoke lambda_handler")
    return mangum_handler(event, context)
