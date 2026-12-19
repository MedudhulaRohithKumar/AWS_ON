"""
Tests for new Xenon features:
  - Overview MTD Cost by DEV/UAT + Highest CPU Server
  - WAF & CloudFront Traffic URL lookup & saved monitors
  - CodeCommit MRs, dashboard approvers, DB-first gate, CodePipeline trigger
  - Super Admin / Owner-only Mail Config (403 for non-owner, CRUD + test send for owner)
  - 6-Team Workflows with DB gate, cross-team comments, approver build trigger & mail blast
  - Application-wise ELK Redirect URLs CRUD
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest

os.environ["STORAGE_MODE"] = "local"
os.environ["AWS_LIVE_MODE"] = "false"
os.environ["SEED_DEMO_DATA"] = "true"
os.environ["ENABLE_DEMO_MODE"] = "true"
_TMP = tempfile.mkdtemp(prefix="xenon_new_test_")
os.environ["LOCAL_DATA_DIR"] = _TMP

BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import main  # noqa: E402
from services.dynamo_service import reset_dynamo_cache  # noqa: E402


async def _req(method: str, path: str, body: dict | None = None, token: str | None = None):
    raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
    headers = [(b"content-type", b"application/json")]
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode("latin-1")))
    qs = b""
    if "?" in path:
        path, q = path.split("?", 1)
        qs = q.encode("latin-1")
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method.upper(),
        "path": path,
        "raw_path": path.encode("latin-1"),
        "query_string": qs,
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
        "scheme": "http",
    }
    sent = False
    status = 500
    chunks = []
    done = asyncio.Event()

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))
            if not msg.get("more_body", False):
                done.set()

    await main.app(scope, receive, send)
    raw = b"".join(chunks).decode("utf-8", errors="replace")
    try:
        data = json.loads(raw) if raw else {}
    except Exception:
        data = {"_raw": raw}
    return status, data


def req(method: str, path: str, body: dict | None = None, token: str | None = None):
    return asyncio.run(_req(method, path, body, token))


class TestNewXenonFeatures(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        reset_dynamo_cache()
        st, d = req("POST", "/api/auth/login", {"username": "owner", "password": "owner123", "force": True})
        assert st == 200, d
        cls.owner_token = d["access_token"]
        st, d = req("POST", "/api/auth/login", {"username": "sarah.k", "password": "sarah1234", "force": True})
        assert st == 200, d
        cls.dev_token = d["access_token"]

    def test_01_overview_dev_uat_cost_and_top_cpu(self):
        st, data = req("GET", "/api/metrics/overview", token=self.owner_token)
        self.assertEqual(st, 200)
        fc = data["fleet_cost"]
        self.assertIn("mtd_dev_usd", fc)
        self.assertIn("mtd_uat_usd", fc)
        self.assertIn("by_environment", fc)
        self.assertGreater(fc["mtd_uat_usd"], 0)
        self.assertGreater(fc["mtd_dev_usd"], 0)
        cw = data["cloudwatch"]
        self.assertIsNotNone(cw.get("top_cpu_server"))
        self.assertGreaterEqual(len(cw.get("cpu_leaderboard", [])), 1)

    def test_02_waf_and_cloudfront_traffic_by_url(self):
        st, mons = req("GET", "/api/traffic/monitors", token=self.dev_token)
        self.assertEqual(st, 200)
        self.assertGreaterEqual(len(mons["monitors"]), 1)

        st, t = req(
            "GET",
            "/api/traffic/query?url=https://builds-uat.shrituljabhavani.org&range=24h&waf_scope=CLOUDFRONT",
            token=self.dev_token,
        )
        self.assertEqual(st, 200)
        waf = t["waf"]
        for k in ("total_requests", "allowed_requests", "blocked_requests", "managed_rule_matches", "captcha_requests", "challenge_requests"):
            self.assertIn(k, waf)
        cf = t["cloudfront"]
        self.assertIn("cache_hit_ratio_pct", cf)
        self.assertIn("bytes_downloaded_gb", cf)
        self.assertGreaterEqual(len(t["timeline"]), 5)

    def test_03_owner_only_mail_config(self):
        st, _ = req("GET", "/api/owner/mail-config", token=self.dev_token)
        self.assertEqual(st, 403)
        st, mc = req("PUT", "/api/owner/mail-config", {
            "provider": "log_only",
            "sender_email": "ops@xenon.io",
            "recipients": ["all-builds@xenon.io"],
            "team_emails": {"db": ["dba@xenon.io"], "cybersec": ["sec@xenon.io"]},
        }, token=self.owner_token)
        self.assertEqual(st, 200)
        self.assertEqual(mc["config"]["sender_email"], "ops@xenon.io")
        st, sent = req("POST", "/api/owner/mail-config/test", {"subject": "Test Alert"}, token=self.owner_token)
        self.assertEqual(st, 200)
        self.assertTrue(sent["sent"])
        self.assertIn("all-builds@xenon.io", sent["recipients"])

    def test_04_codecommit_db_gate_and_pipeline_trigger(self):
        st, mr = req("POST", "/api/codecommit/mrs", {
            "title": "Add billing index migration",
            "repo_name": "xenon-payments-api",
            "source_branch": "feat/idx",
            "target_branch": "uat",
            "requires_db_change": True,
            "db_change_notes": "Apply idx_bill_01 first",
        }, token=self.dev_token)
        self.assertEqual(st, 200)
        mr_id = mr["id"]
        self.assertEqual(mr["status"], "awaiting_db")

        # Dev cannot approve
        st, _ = req("POST", f"/api/codecommit/mrs/{mr_id}/approve", {"comment": "self approve"}, token=self.dev_token)
        self.assertEqual(st, 403)

        # Owner approval MUST be blocked until DB team completes
        st, _ = req("POST", f"/api/codecommit/mrs/{mr_id}/approve", {"comment": "premature"}, token=self.owner_token)
        self.assertEqual(st, 409)

        # DB completes gate
        st, mr_db = req("POST", f"/api/codecommit/mrs/{mr_id}/db-complete", {"comment": "Index applied"}, token=self.owner_token)
        self.assertEqual(st, 200)
        self.assertEqual(mr_db["db_change_status"], "completed")

        # Now approval succeeds, triggers pipeline & mails
        st, approved = req("POST", f"/api/codecommit/mrs/{mr_id}/approve", {"comment": "Ship it"}, token=self.owner_token)
        self.assertEqual(st, 200)
        self.assertEqual(approved["status"], "merged")
        self.assertTrue(approved["pipeline_execution_id"])

    def test_05_workflows_six_teams_db_gate_and_comments(self):
        st, tk = req("POST", "/api/workflows/issues", {
            "title": "Deploy auth patch with DB column",
            "team": "DEV",
            "repo_name": "xenon-payments-api",
            "branch": "fix/auth-col",
            "requires_db_change": True,
            "db_change_notes": "Add mfa_enabled column",
        }, token=self.dev_token)
        self.assertEqual(st, 200)
        key = tk["key"]

        # Cyber security posts comment
        st, cm = req("POST", f"/api/workflows/issues/{key}/comments", {"team": "CYBER_SECURITY", "text": "Security scan passed"}, token=self.dev_token)
        self.assertEqual(st, 200)
        self.assertEqual(cm["comment"]["team"], "CYBER_SECURITY")

        # Approver blocked before DB gate
        st, _ = req("POST", f"/api/workflows/issues/{key}/approve-build", {"comment": "go"}, token=self.owner_token)
        self.assertEqual(st, 409)

        # DB marks complete -> approver triggers -> build result emails
        st, _ = req("POST", f"/api/workflows/issues/{key}/db-complete", {"comment": "Column added"}, token=self.owner_token)
        self.assertEqual(st, 200)
        st, b = req("POST", f"/api/workflows/issues/{key}/approve-build", {"comment": "Approved"}, token=self.owner_token)
        self.assertEqual(st, 200)
        self.assertEqual(b["status"], "building")
        st, done = req("POST", f"/api/workflows/issues/{key}/build-result", {"result": "SUCCESS", "summary": "All green"}, token=self.owner_token)
        self.assertEqual(st, 200)
        self.assertEqual(done["status"], "done")

    def test_06_elk_links_crud(self):
        st, created = req("POST", "/api/logs/elk-links", {
            "app_name": "Billing Service",
            "environment": "UAT",
            "elk_url": "https://elk.example.com/app/discover#/billing-uat",
            "index_pattern": "billing-uat-*",
        }, token=self.owner_token)
        self.assertEqual(st, 200)
        lid = created["id"]
        st, lst = req("GET", "/api/logs/elk-links", token=self.dev_token)
        self.assertEqual(st, 200)
        self.assertTrue(any(x["id"] == lid for x in lst["links"]))
        st, _ = req("DELETE", f"/api/logs/elk-links/{lid}", token=self.owner_token)
        self.assertEqual(st, 200)


if __name__ == "__main__":
    unittest.main()
