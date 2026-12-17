"""Lambda 3: CI/CD Fleet Pipelines, Jenkins Triggering, HMAC Check-ins, History & Stage Logs."""

from fastapi import Request
from lambdas.factory import create_service_app, make_lambda_handler
from models.schemas import LegacyActionRequest
from routers import pipelines

app = create_service_app(
    "pipelines",
    [pipelines.router],
    description="Xenon CI/CD Canary Tracks & Jenkins Pipeline Orchestration Lambda",
)


@app.post("/api/jenkins-action")
async def legacy_jenkins_action(body: LegacyActionRequest, request: Request):
    return await pipelines.jenkins_action_dispatch(body, request)


lambda_handler = make_lambda_handler(app)
