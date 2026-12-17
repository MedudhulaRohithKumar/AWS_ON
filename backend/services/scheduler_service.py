"""
Xenon EventBridge Scheduler Callback Handler
============================================
Shared cleanly between the isolated `lambdas.servers_lambda` microservice and
the unified local `main.py` server without cross-importing all routers.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging

from services.aws_service import (
    remove_protection_tag_ec2,
    remove_protection_tag_rds,
    stop_ec2,
    stop_rds,
)
from services.dynamo_service import maybe_rotate_logs
from services.s3_service import (
    get_active_extension_for_instance,
    get_server_by_instance_id,
    update_extension,
    update_server,
)

logger = logging.getLogger(__name__)


def handle_scheduler_event(event: dict, context) -> dict:
    """Handle one-time EventBridge extension expiry and weekly log rotation."""
    if event.get("action") == "rotate_logs":
        return {"statusCode": 200, "body": maybe_rotate_logs(force=bool(event.get("force", True)))}

    extension_id = event.get("extension_id")
    instance_id = event.get("instance_id")

    logger.info(
        "Scheduler event: action=%s extension_id=%s instance_id=%s",
        event.get("action"),
        extension_id,
        instance_id,
    )
    if event.get("action") != "expire_extension" or not extension_id or not instance_id:
        return {"statusCode": 400, "body": "Unknown action"}

    extension = get_active_extension_for_instance(instance_id)
    if not extension or extension["id"] != extension_id:
        return {"statusCode": 200, "body": "Already handled"}

    server = get_server_by_instance_id(instance_id)
    region = server.get("region") if server else None
    instance_type = extension.get("instance_type", "EC2")

    if instance_type == "EC2":
        stop_ec2(instance_id, region)
        remove_protection_tag_ec2(instance_id, region)
    else:
        stop_rds(instance_id, region)
        remove_protection_tag_rds(instance_id, region)

    now_str = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    if server:
        update_server(server["id"], {"status_override": "stopped", "idle_stopped_at": now_str})

    update_extension(extension_id, {"status": "expired", "expired_at": now_str})
    return {"statusCode": 200, "body": "Extension expired and instance stopped"}
