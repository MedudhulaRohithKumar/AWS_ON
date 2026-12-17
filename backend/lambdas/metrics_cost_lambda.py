"""Lambda 7: Dynamic AWS CloudWatch Metrics, Cost Explorer Cache, DynamoDB 25 GB Telemetry & Inbuilt Cost."""

from lambdas.factory import create_service_app, make_lambda_handler
from routers import metrics

app = create_service_app(
    "metrics-cost",
    [metrics.router],
    description="Xenon CloudWatch Telemetry, AWS Cost Explorer, DynamoDB Free Tier & Cost Engine Lambda",
)

lambda_handler = make_lambda_handler(app)
