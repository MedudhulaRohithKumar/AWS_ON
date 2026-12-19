"""Dedicated AWS Lambda handler for CodeCommit & CodePipeline Governance (`/api/codecommit/*`)."""
from lambdas.factory import create_service_app, make_lambda_handler
from routers import codecommit

app = create_service_app(
    "CodeCommit Governance",
    [codecommit.router],
    description="Dedicated Lambda managing CodeCommit MRs, dashboard approvers, DB gates, and CodePipeline triggers.",
)
lambda_handler = make_lambda_handler(app)
