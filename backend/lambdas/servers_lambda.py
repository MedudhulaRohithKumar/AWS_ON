"""Lambda 2: Servers, Infra Registry, Extensions & EventBridge Auto-Stop Scheduler Callback."""

from services.scheduler_service import handle_scheduler_event
from lambdas.factory import create_service_app, make_lambda_handler
from routers import extensions, servers

app = create_service_app(
    "servers",
    [servers.router, extensions.router],
    description="Xenon UAT/Dev Servers, Infra Registry, Extensions, and Expiry Callback Lambda",
)


def _dispatch_scheduler(event: dict, context):
    if event.get("source") in ("csr-scheduler", "xenon-scheduler"):
        return handle_scheduler_event(event, context)
    return None


lambda_handler = make_lambda_handler(app, pre_dispatch=_dispatch_scheduler)
