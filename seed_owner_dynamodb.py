#!/usr/bin/env python3
"""
Xenon — DynamoDB Owner Account Bootstrap Script
===============================================
Creates the initial `owner` (Super Admin) account directly in your existing
AWS DynamoDB table using the exact single-table schema expected by Xenon:
  PK     = "USERS"
  SK     = "USER#<username>"
  GSI1PK = "USER_ID"
  GSI1SK = "<user_id>"

Password hashing uses Python stdlib PBKDF2-HMAC-SHA256 (260,000 iterations),
matching `backend/services/auth_service.py` — no bcrypt dependency required.

Usage (interactive):
    export DYNAMODB_TABLE_NAME=your-existing-table
    export AWS_REGION=ap-south-1
    python3 seed_owner_dynamodb.py

Usage (non-interactive):
    python3 seed_owner_dynamodb.py \
      --table your-existing-table \
      --region ap-south-1 \
      --username owner \
      --email you@company.com \
      --display-name "Rohith Kumar" \
      --password "YourStrongPassword!"

Add `--dry-run` to preview the exact item without writing to AWS.
Add `--overwrite` to replace an existing user with the same username.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from getpass import getpass
import hashlib
import json
import os
import sys
import uuid

PBKDF2_ITERATIONS = 260_000

ALL_PERMISSION_KEYS = [
    "servers.view",
    "servers.control",
    "servers.manage_infra",
    "pipelines.view",
    "pipelines.deploy",
    "pipelines.manage",
    "pipelines.view_all_logs",
    "workflows.view",
    "workflows.manage",
    "traffic.view",
    "codecommit.view",
    "codecommit.approve",
    "ai_doctor.view",
    "ai_doctor.remediate",
    "logs.view",
    "logs.manage",
    "metrics.cost",
    "settings.manage",
    "owner.portal",
]


def hash_password(plain: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", plain.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return f"pbkdf2:sha256:{PBKDF2_ITERATIONS}${salt.hex()}${dk.hex()}"


def build_owner_item(username: str, display_name: str, email: str, password: str) -> dict:
    user_id = f"usr-owner-{uuid.uuid4().hex[:8]}"
    now_iso = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    return {
        "PK": "USERS",
        "SK": f"USER#{username}",
        "GSI1PK": "USER_ID",
        "GSI1SK": user_id,
        "id": user_id,
        "username": username,
        "display_name": display_name or username,
        "title": "Platform Owner · Super Admin",
        "email": email,
        "emails": [email] if email else [],
        "password_hash": hash_password(password),
        "role": "owner",
        "technology": "",
        "allowed_jobs": ["*"],
        "assigned_servers": [],
        "permissions": {k: True for k in ALL_PERMISSION_KEYS},
        "created_at": now_iso,
        "is_active": True,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Bootstrap initial Xenon Owner account in DynamoDB.")
    parser.add_argument("--table", default=os.environ.get("DYNAMODB_TABLE_NAME", ""), help="Existing DynamoDB table name")
    parser.add_argument("--region", default=os.environ.get("AWS_REGION", "ap-south-1"), help="AWS region (default: ap-south-1)")
    parser.add_argument("--username", default="", help="Owner username")
    parser.add_argument("--display-name", default="", help="Display name")
    parser.add_argument("--email", default="", help="Owner email")
    parser.add_argument("--password", default="", help="Owner password (omit to prompt securely)")
    parser.add_argument("--overwrite", action="store_true", help="Overwrite if username already exists")
    parser.add_argument("--dry-run", action="store_true", help="Print item JSON without writing to DynamoDB")
    args = parser.parse_args()

    table_name = args.table.strip() or input("Existing DynamoDB table name [xenon-production]: ").strip() or "xenon-production"
    region = args.region.strip() or "ap-south-1"
    username = args.username.strip() or input("Owner username [owner]: ").strip() or "owner"
    display_name = args.display_name.strip() or input(f"Display name [{username}]: ").strip() or username
    email = args.email.strip() or input("Owner email [owner@xenon.io]: ").strip() or "owner@xenon.io"

    password = args.password
    if not password:
        password = getpass("Owner password (min 6 chars): ")
        confirm = getpass("Confirm password: ")
        if password != confirm:
            print("Error: passwords do not match.", file=sys.stderr)
            return 1
    if len(password) < 6:
        print("Error: password must be at least 6 characters.", file=sys.stderr)
        return 1

    item = build_owner_item(username, display_name, email, password)

    if args.dry_run:
        preview = dict(item)
        preview["password_hash"] = preview["password_hash"][:28] + "...<redacted>"
        print(f"[DRY RUN] Table={table_name} Region={region}")
        print(json.dumps(preview, indent=2))
        return 0

    try:
        import boto3  # type: ignore
        from botocore.exceptions import ClientError  # type: ignore
    except ImportError:
        print("Error: boto3 is required. Run: pip install boto3", file=sys.stderr)
        return 1

    table = boto3.resource("dynamodb", region_name=region).Table(table_name)
    kwargs: dict = {"Item": item}
    if not args.overwrite:
        kwargs["ConditionExpression"] = "attribute_not_exists(PK) AND attribute_not_exists(SK)"

    try:
        table.put_item(**kwargs)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        if code == "ConditionalCheckFailedException":
            print(
                f"User '{username}' already exists in table '{table_name}'. "
                "Re-run with --overwrite to replace it.",
                file=sys.stderr,
            )
            return 1
        print(f"DynamoDB error ({code}): {exc}", file=sys.stderr)
        return 1

    print(f"Created Owner account '{username}' in DynamoDB table '{table_name}' ({region}).")
    print(f"  User ID : {item['id']}")
    print(f"  Role    : owner (all {len(ALL_PERMISSION_KEYS)} permissions enabled)")
    print(f"  Email   : {email}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
