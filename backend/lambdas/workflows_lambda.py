"""Lambda 4: Jira & Sprint Workflow Sync Microservice."""

from lambdas.factory import create_service_app, make_lambda_handler
from routers import workflows

app = create_service_app(
    "workflows",
    [workflows.router],
    description="Xenon Jira Sprint & Kanban Workflow Sync Lambda",
)

lambda_handler = make_lambda_handler(app)
