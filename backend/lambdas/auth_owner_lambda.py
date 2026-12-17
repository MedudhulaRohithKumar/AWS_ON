"""Lambda 1: Auth, Owner Portal (`/api/owner/*`), Admin Users, and Weekly IST Log Rotation."""

from services.dynamo_service import maybe_rotate_logs
from lambdas.factory import create_service_app, make_lambda_handler
from routers import admin, auth, owner

app = create_service_app(
    "auth-owner",
    [auth.router, owner.router, admin.router],
    description="Xenon Auth, RBAC, Owner Portal, and Audit Log Rotation Lambda",
)


def _dispatch_rotation(event: dict, context):
    action = event.get("action")
    if action == "rotate_logs" or (event.get("source") == "aws.events" and event.get("detail-type") == "XenonWeeklyLogRotation"):
        return {"statusCode": 200, "body": maybe_rotate_logs(force=bool(event.get("force", True)))}
    return None


lambda_handler = make_lambda_handler(app, pre_dispatch=_dispatch_rotation)
