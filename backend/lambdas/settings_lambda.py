"""Lambda 8: Workspace Settings, Global Search, Notifications & Public Stats Microservice."""

from lambdas.factory import create_service_app, make_lambda_handler
from routers import settings

app = create_service_app(
    "settings",
    [settings.router],
    description="Xenon Workspace Settings, Integrations, Cross-Search & Public Landing Stats Lambda",
)

lambda_handler = make_lambda_handler(app)
