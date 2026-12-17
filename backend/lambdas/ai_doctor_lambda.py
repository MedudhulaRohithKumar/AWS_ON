"""Lambda 5: Proactive AI Log Doctor & Remediation Microservice."""

from lambdas.factory import create_service_app, make_lambda_handler
from routers import ai_doctor

app = create_service_app(
    "ai-doctor",
    [ai_doctor.router],
    description="Xenon Proactive AI Log Doctor RCA & Auto-Remediation Lambda",
)

lambda_handler = make_lambda_handler(app)
