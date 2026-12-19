"""Dedicated AWS Lambda handler for WAF & CloudFront Traffic (`/api/traffic/*`)."""
from lambdas.factory import create_service_app, make_lambda_handler
from routers import traffic

app = create_service_app(
    "WAF & CloudFront Traffic",
    [traffic.router],
    description="Dedicated Lambda fetching AWS WAFv2 & CloudFront traffic metrics per URL.",
)
lambda_handler = make_lambda_handler(app)
