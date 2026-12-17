import json
import logging
import os
import re
from datetime import datetime
from typing import Dict, List, Optional

try:
    import boto3  # type: ignore
    from botocore.config import Config  # type: ignore
    from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError  # type: ignore
except ImportError:
    boto3 = None
    Config = None

    class ClientError(Exception):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.response = {"Error": {"Code": "NoBoto3"}}

    class BotoCoreError(Exception):
        pass

    class NoCredentialsError(Exception):
        pass

logger = logging.getLogger(__name__)

_BOTO_CFG = (
    Config(connect_timeout=4, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"})
    if Config is not None
    else None
)

AWS_REGION = os.environ.get("AWS_REGION", "ap-south-1")
UAT_TAG_KEY = os.environ.get("UAT_TAG_KEY", "TURN_UP")
UAT_TAG_VALUE = os.environ.get("UAT_TAG_VALUE", "UAT_EXTEND")
CSR_PROTECTED_TAG = "EXTEND_UNTIL"
CSR_LAMBDA_ARN = os.environ.get("CSR_LAMBDA_ARN", "")
SCHEDULER_ROLE_ARN = os.environ.get("SCHEDULER_ROLE_ARN", "")

_ec2_clients: Dict[str, object] = {}
_rds_clients: Dict[str, object] = {}
_scheduler = None


def _normalize_region(region: Optional[str]) -> str:
    reg = (region or AWS_REGION or "ap-south-1").strip()
    # Convert availability zone (e.g., us-east-1a -> us-east-1) to region name
    m = re.match(r"^([a-z]{2}-[a-z]+-\d+)[a-z]$", reg)
    return m.group(1) if m else reg


def is_aws_live() -> bool:
    """
    Returns True only when boto3 is available and AWS_LIVE_MODE is enabled or
    DynamoDB/S3 cloud backend is active.
    """
    if boto3 is None:
        return False
    flag = os.environ.get("AWS_LIVE_MODE", "").strip().lower()
    if flag in ("true", "1", "yes"):
        return True
    if flag in ("false", "0", "no"):
        return False
    from services.dynamo_service import is_dynamodb_backend
    return is_dynamodb_backend()


def _ec2_client(region: Optional[str] = None):
    if boto3 is None:
        return None
    reg = _normalize_region(region)
    if reg not in _ec2_clients:
        _ec2_clients[reg] = boto3.client("ec2", region_name=reg, config=_BOTO_CFG)
    return _ec2_clients[reg]


def _rds_client(region: Optional[str] = None):
    if boto3 is None:
        return None
    reg = _normalize_region(region)
    if reg not in _rds_clients:
        _rds_clients[reg] = boto3.client("rds", region_name=reg, config=_BOTO_CFG)
    return _rds_clients[reg]


def _scheduler_client():
    global _scheduler
    if boto3 is None:
        return None
    if _scheduler is None:
        _scheduler = boto3.client("scheduler", region_name=AWS_REGION, config=_BOTO_CFG)
    return _scheduler


# ─── EC2 ───────────────────────────────────────────────────────────────────

def discover_ec2_by_tag(region: Optional[str] = None) -> List[Dict]:
    """Find EC2 instances tagged TURN_UP=UAT_EXTEND in the target region."""
    ec2 = _ec2_client(region)
    if ec2 is None:
        return []
    reg = _normalize_region(region)
    try:
        response = ec2.describe_instances(
            Filters=[
                {"Name": f"tag:{UAT_TAG_KEY}", "Values": [UAT_TAG_VALUE]},
                {
                    "Name": "instance-state-name",
                    "Values": ["running", "stopped", "stopping", "pending"],
                },
            ]
        )
        result = []
        for res in response.get("Reservations", []):
            for inst in res.get("Instances", []):
                tags = {t["Key"]: t["Value"] for t in inst.get("Tags", [])}
                result.append({
                    "instance_id": inst["InstanceId"],
                    "type": "EC2",
                    "display_name": tags.get("Name", inst["InstanceId"]),
                    "state": inst["State"]["Name"],
                    "region": reg,
                    "instance_class": inst.get("InstanceType", "t3.medium"),
                    "protected_until": tags.get(CSR_PROTECTED_TAG),
                })
        return result
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.warning("discover_ec2_by_tag(%s) error: %s", reg, e)
        return []


def get_ec2_status(instance_id: str, region: Optional[str] = None) -> str:
    ec2 = _ec2_client(region)
    if ec2 is None:
        return "unknown"
    try:
        r = ec2.describe_instances(InstanceIds=[instance_id])
        for res in r.get("Reservations", []):
            for inst in res.get("Instances", []):
                return inst["State"]["Name"]
    except (ClientError, NoCredentialsError, BotoCoreError):
        pass
    return "unknown"


def start_ec2(instance_id: str, region: Optional[str] = None) -> bool:
    ec2 = _ec2_client(region)
    if ec2 is None:
        return False
    try:
        ec2.start_instances(InstanceIds=[instance_id])
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("start_ec2 %s: %s", instance_id, e)
        return False


def stop_ec2(instance_id: str, region: Optional[str] = None) -> bool:
    ec2 = _ec2_client(region)
    if ec2 is None:
        return False
    try:
        ec2.stop_instances(InstanceIds=[instance_id])
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("stop_ec2 %s: %s", instance_id, e)
        return False


def reboot_ec2(instance_id: str, region: Optional[str] = None) -> bool:
    ec2 = _ec2_client(region)
    if ec2 is None:
        return False
    try:
        ec2.reboot_instances(InstanceIds=[instance_id])
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("reboot_ec2 %s: %s", instance_id, e)
        return False


def apply_protection_tag_ec2(instance_id: str, until_utc: str, region: Optional[str] = None) -> bool:
    ec2 = _ec2_client(region)
    if ec2 is None:
        return False
    try:
        ec2.create_tags(
            Resources=[instance_id],
            Tags=[{"Key": CSR_PROTECTED_TAG, "Value": until_utc}],
        )
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("apply_protection_tag_ec2 %s: %s", instance_id, e)
        return False


def remove_protection_tag_ec2(instance_id: str, region: Optional[str] = None) -> bool:
    ec2 = _ec2_client(region)
    if ec2 is None:
        return False
    try:
        ec2.delete_tags(
            Resources=[instance_id],
            Tags=[{"Key": CSR_PROTECTED_TAG}],
        )
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("remove_protection_tag_ec2 %s: %s", instance_id, e)
        return False


# ─── RDS ───────────────────────────────────────────────────────────────────

def discover_rds_by_tag(region: Optional[str] = None) -> List[Dict]:
    """Find RDS instances tagged TURN_UP=UAT_EXTEND in the target region."""
    rds = _rds_client(region)
    if rds is None:
        return []
    reg = _normalize_region(region)
    try:
        response = rds.describe_db_instances()
        result = []
        for db in response.get("DBInstances", []):
            arn = db.get("DBInstanceArn")
            if not arn:
                continue
            tags_resp = rds.list_tags_for_resource(ResourceName=arn)
            tags = {t["Key"]: t["Value"] for t in tags_resp.get("TagList", [])}
            if tags.get(UAT_TAG_KEY) == UAT_TAG_VALUE:
                result.append({
                    "instance_id": db["DBInstanceIdentifier"],
                    "type": "RDS",
                    "display_name": tags.get("Name", db["DBInstanceIdentifier"]),
                    "state": db.get("DBInstanceStatus", "unknown"),
                    "region": reg,
                    "instance_class": db.get("DBInstanceClass", "db.t3.medium"),
                    "protected_until": tags.get(CSR_PROTECTED_TAG),
                })
        return result
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.warning("discover_rds_by_tag(%s) error: %s", reg, e)
        return []


def get_rds_status(db_id: str, region: Optional[str] = None) -> str:
    rds = _rds_client(region)
    if rds is None:
        return "unknown"
    try:
        r = rds.describe_db_instances(DBInstanceIdentifier=db_id)
        instances = r.get("DBInstances", [])
        return instances[0].get("DBInstanceStatus", "unknown") if instances else "unknown"
    except (ClientError, NoCredentialsError, BotoCoreError):
        return "unknown"


def _get_rds_arn(db_id: str, region: Optional[str] = None) -> Optional[str]:
    rds = _rds_client(region)
    if rds is None:
        return None
    try:
        r = rds.describe_db_instances(DBInstanceIdentifier=db_id)
        instances = r.get("DBInstances", [])
        return instances[0].get("DBInstanceArn") if instances else None
    except (ClientError, NoCredentialsError, BotoCoreError):
        return None


def start_rds(db_id: str, region: Optional[str] = None) -> bool:
    rds = _rds_client(region)
    if rds is None:
        return False
    try:
        rds.start_db_instance(DBInstanceIdentifier=db_id)
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("start_rds %s: %s", db_id, e)
        return False


def stop_rds(db_id: str, region: Optional[str] = None) -> bool:
    rds = _rds_client(region)
    if rds is None:
        return False
    try:
        rds.stop_db_instance(DBInstanceIdentifier=db_id)
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("stop_rds %s: %s", db_id, e)
        return False


def reboot_rds(db_id: str, region: Optional[str] = None) -> bool:
    rds = _rds_client(region)
    if rds is None:
        return False
    try:
        rds.reboot_db_instance(DBInstanceIdentifier=db_id)
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("reboot_rds %s: %s", db_id, e)
        return False


def apply_protection_tag_rds(db_id: str, until_utc: str, region: Optional[str] = None) -> bool:
    rds = _rds_client(region)
    if rds is None:
        return False
    arn = _get_rds_arn(db_id, region)
    if not arn:
        return False
    try:
        rds.add_tags_to_resource(
            ResourceName=arn,
            Tags=[{"Key": CSR_PROTECTED_TAG, "Value": until_utc}],
        )
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("apply_protection_tag_rds %s: %s", db_id, e)
        return False


def remove_protection_tag_rds(db_id: str, region: Optional[str] = None) -> bool:
    rds = _rds_client(region)
    if rds is None:
        return False
    arn = _get_rds_arn(db_id, region)
    if not arn:
        return False
    try:
        rds.remove_tags_from_resource(
            ResourceName=arn, TagKeys=[CSR_PROTECTED_TAG]
        )
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("remove_protection_tag_rds %s: %s", db_id, e)
        return False


# ─── EventBridge Scheduler (one-time per extension) ───────────────────────

def create_expiry_schedule(
    extension_id: str,
    instance_id: str,
    expire_at_utc: datetime,
) -> bool:
    """
    Creates a one-time EventBridge Scheduler that fires at expire_at_utc
    and invokes the CSR Lambda to stop the instance and clean up.
    The schedule auto-deletes after firing (ActionAfterCompletion=DELETE).
    """
    if not CSR_LAMBDA_ARN or not SCHEDULER_ROLE_ARN:
        logger.info(
            "CSR_LAMBDA_ARN or SCHEDULER_ROLE_ARN not configured — "
            "expiry scheduler skipped (local/manual mode)."
        )
        return False

    scheduler = _scheduler_client()
    if scheduler is None:
        return False

    schedule_name = f"csr-expire-{extension_id[:8]}"
    at_expr = expire_at_utc.strftime("at(%Y-%m-%dT%H:%M:%S)")

    payload = {
        "source": "csr-scheduler",
        "action": "expire_extension",
        "extension_id": extension_id,
        "instance_id": instance_id,
    }

    try:
        scheduler.create_schedule(
            Name=schedule_name,
            ScheduleExpression=at_expr,
            ScheduleExpressionTimezone="UTC",
            Target={
                "Arn": CSR_LAMBDA_ARN,
                "RoleArn": SCHEDULER_ROLE_ARN,
                "Input": json.dumps(payload),
            },
            FlexibleTimeWindow={"Mode": "OFF"},
            ActionAfterCompletion="DELETE",
        )
        logger.info("Created expiry schedule %s at %s", schedule_name, at_expr)
        return True
    except (ClientError, NoCredentialsError, BotoCoreError) as e:
        logger.error("create_expiry_schedule error: %s", e)
        return False


def delete_expiry_schedule(extension_id: str) -> bool:
    """Cancel a pending expiry schedule (called on manual stop or time update)."""
    scheduler = _scheduler_client()
    if scheduler is None:
        return True
    schedule_name = f"csr-expire-{extension_id[:8]}"
    try:
        scheduler.delete_schedule(Name=schedule_name)
        return True
    except ClientError as e:
        err_code = e.response.get("Error", {}).get("Code")
        if err_code in ("ResourceNotFoundException", "404"):
            return True
        logger.error("delete_expiry_schedule error: %s", e)
        return False
    except (NoCredentialsError, BotoCoreError):
        return True
