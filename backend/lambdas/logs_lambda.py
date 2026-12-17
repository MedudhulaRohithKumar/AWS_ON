"""Lambda 6: Structured Logs Explorer & Export Microservice."""

from lambdas.factory import create_service_app, make_lambda_handler
from routers import logs

app = create_service_app(
    "logs",
    [logs.router],
    description="Xenon Logs Explorer Structured Query & Stream Export Lambda",
)

lambda_handler = make_lambda_handler(app)
