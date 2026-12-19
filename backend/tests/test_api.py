import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


async def _asgi_request(app, method: str, path: str, body=None, headers=None):
    raw_headers = [(b"host", b"localhost:8000")]
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode("ascii"), v.encode("ascii")))

    payload = b""
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        raw_headers.append((b"content-type", b"application/json"))
        raw_headers.append((b"content-length", str(len(payload)).encode("ascii")))

    if "?" in path:
        route_path, query_str = path.split("?", 1)
    else:
        route_path, query_str = path, ""

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": route_path,
        "raw_path": route_path.encode("utf-8"),
        "query_string": query_str.encode("utf-8"),
        "headers": raw_headers,
        "client": ("127.0.0.1", 54321),
        "server": ("127.0.0.1", 8000),
    }

    sent_body = False
    response_done = asyncio.Event()

    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await response_done.wait()
        return {"type": "http.disconnect"}

    status_code = 500
    resp_headers = {}
    resp_chunks = []

    async def send(message):
        nonlocal status_code, resp_headers
        if message["type"] == "http.response.start":
            status_code = message["status"]
            resp_headers = {
                k.decode("latin1").lower(): v.decode("latin1")
                for k, v in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            resp_chunks.append(message.get("body", b""))
            if not message.get("more_body", False):
                response_done.set()

    await app(scope, receive, send)
    raw = b"".join(resp_chunks).decode("utf-8", errors="replace")
    try:
        parsed = json.loads(raw) if raw else None
    except json.JSONDecodeError:
        parsed = raw
    return status_code, resp_headers, parsed


class OpsPulseApiTestSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.mkdtemp(prefix="opspulse_test_")
        os.environ["STORAGE_MODE"] = "local"
        os.environ["LOCAL_DATA_DIR"] = cls.tmp_dir
        os.environ["SEED_DEMO_DATA"] = "true"
        os.environ["ENABLE_DEMO_MODE"] = "true"
        os.environ["JWT_SECRET"] = "opspulse-unit-test-secret-32chars!!"

        from services.s3_service import reset_storage_cache
        reset_storage_cache()

        import main
        cls.app = main.app

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def req(self, method: str, path: str, body=None, token: str | None = None):
        headers = {}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return asyncio.run(_asgi_request(self.app, method, path, body=body, headers=headers))

    def _login(self, username: str, password: str, force: bool = True) -> str:
        code, _, data = self.req("POST", "/api/auth/login", {"username": username, "password": password, "force": force})
        self.assertEqual(code, 200, f"Login failed for {username}: {data}")
        return data["access_token"]

    def test_01_health_public_and_csp_headers(self):
        code, headers, data = self.req("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertEqual(data["status"], "ok")
        self.assertIn("https://cdn.tailwindcss.com", headers.get("content-security-policy", ""))
        self.assertNotIn("upgrade-insecure-requests", headers.get("content-security-policy", ""))

        code, _, stats = self.req("GET", "/api/public/stats")
        self.assertEqual(code, 200)
        self.assertEqual(stats["fleet_nodes_count"], 14)

        code, _, sub = self.req("POST", "/api/public/newsletter", {"email": "sre@xenon.io"})
        self.assertEqual(code, 200)
        self.assertEqual(sub["email"], "sre@xenon.io")

    def test_02_auth_rbac_and_backdoor_removed(self):
        # Demo session defaults to owner in local mode
        code, _, owner_demo = self.req("POST", "/api/auth/demo-session", {})
        self.assertEqual(code, 200)
        owner_token = owner_demo["access_token"]

        code, _, owner_me = self.req("GET", "/api/auth/me", token=owner_token)
        self.assertEqual(code, 200)
        self.assertEqual(owner_me["role"], "owner")
        self.assertEqual(owner_me["display_name"], "Rohith Kumar")

        # Demo session also works with explicit admin role
        code, _, demo = self.req("POST", "/api/auth/demo-session", {"role": "admin"})
        self.assertEqual(code, 200)
        admin_token = demo["access_token"]

        # /api/auth/me includes assigned_servers and display_name
        code, _, me = self.req("GET", "/api/auth/me", token=admin_token)
        self.assertEqual(code, 200)
        self.assertEqual(me["display_name"], "Alex Rivers")
        self.assertIn("assigned_servers", me)

        # Non-admin RBAC enforcement
        user_token = self._login("sarah.k", "sarah1234")
        code, _, _ = self.req("GET", "/api/admin/users", token=user_token)
        self.assertEqual(code, 403)

        # Unassigned server extend must return 403 (IDOR fix)
        code, _, _ = self.req(
            "POST",
            "/api/servers/srv-uat-worker-async/extend",
            {"hours": 2},
            token=user_token,
        )
        self.assertEqual(code, 403)

        # Assigned server extend succeeds
        code, _, _ = self.req(
            "POST",
            "/api/servers/srv-uat-api-core/extend",
            {"hours": 1, "reason": "Sarah QA"},
            token=user_token,
        )
        self.assertEqual(code, 200)

        # Password change removes admin123 permanently (no backdoor)
        code, _, _ = self.req(
            "PUT",
            "/api/auth/password",
            {"current_password": "admin123", "new_password": "NewStrongPassword99"},
            token=admin_token,
        )
        self.assertEqual(code, 200)

        code, _, _ = self.req("POST", "/api/auth/login", {"username": "admin", "password": "admin123"})
        self.assertEqual(code, 401)

        # Restore admin123 for subsequent tests via admin login with new password
        new_admin_token = self._login("admin", "NewStrongPassword99")
        code, _, _ = self.req(
            "PUT",
            "/api/auth/password",
            {"current_password": "NewStrongPassword99", "new_password": "admin123"},
            token=new_admin_token,
        )
        self.assertEqual(code, 200)

    def test_03_servers_fleet_extend_sleep_wake_shell_and_bulk(self):
        token = self._login("admin", "admin123")

        code, _, summary = self.req("GET", "/api/servers/summary", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(summary["total_count"], 14)

        code, _, srvs = self.req("GET", "/api/servers?environment=PREVIEW", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(len(srvs), 1)

        # Shell command
        code, _, sh = self.req("POST", "/api/servers/srv-uat-api-core/shell", {"command": "uptime"}, token=token)
        self.assertEqual(code, 200)
        self.assertIn("load average", sh["output"])

        # Sleep then Wake
        code, _, _ = self.req("POST", "/api/servers/srv-uat-api-core/stop", {}, token=token)
        self.assertEqual(code, 200)
        code, _, _ = self.req("POST", "/api/servers/srv-uat-api-core/start", {}, token=token)
        self.assertEqual(code, 200)

        # Restart
        code, _, _ = self.req("POST", "/api/servers/srv-uat-api-core/restart", {}, token=token)
        self.assertEqual(code, 200)

        # Bulk extend
        code, _, bulk = self.req("POST", "/api/servers/bulk/extend", {"hours": 2}, token=token)
        self.assertEqual(code, 200)
        self.assertGreater(bulk["count"], 0)

        # Spin up new sandbox
        code, _, created = self.req(
            "POST",
            "/api/servers",
            {
                "display_name": "uat-test-sandbox",
                "instance_id": "i-0test99887766",
                "type": "EC2",
                "environment": "UAT",
                "region": "us-east-1a",
            },
            token=token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(created["display_name"], "uat-test-sandbox")

    def test_04_pipelines_canary_promote_rollback_logs_artifacts(self):
        token = self._login("admin", "admin123")

        code, _, data = self.req("GET", "/api/pipelines", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(data["counts"]["all"], 12)

        code, _, run = self.req(
            "POST",
            "/api/pipelines/trigger",
            {"name": "feat/test → uat", "branch": "feat/test", "target_env": "Staging-UAT", "commit_message": "test"},
            token=token,
        )
        self.assertEqual(code, 200)
        run_id = run["id"]

        code, _, logs = self.req("GET", f"/api/pipelines/{run_id}/logs", token=token)
        self.assertEqual(code, 200)
        self.assertTrue(len(logs["logs"]) >= 1)

        code, _, arts = self.req("GET", "/api/pipelines/run-1842/artifacts", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(len(arts["artifacts"]), 4)

        code, _, promoted = self.req("POST", f"/api/pipelines/{run_id}/promote", {}, token=token)
        self.assertEqual(code, 200)
        self.assertEqual(promoted["status"], "passed")

        code, _, rolled = self.req("POST", f"/api/pipelines/{run_id}/rollback", {}, token=token)
        self.assertEqual(code, 200)
        self.assertEqual(rolled["status"], "failed")

    def test_05_workflows_and_ai_doctor_cross_integration(self):
        token = self._login("admin", "admin123")

        code, _, wf = self.req("GET", "/api/workflows", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(wf["epic_counts"]["ALL"], 8)

        # Create & move Kanban issue
        code, _, iss = self.req(
            "POST",
            "/api/workflows/issues",
            {"title": "Verify Redis pool patch", "epic": "AI SENTINEL", "points": 3},
            token=token,
        )
        self.assertEqual(code, 200)
        code, _, moved = self.req("PATCH", f"/api/workflows/issues/{iss['id']}", {"status": "uat"}, token=token)
        self.assertEqual(code, 200)
        self.assertEqual(moved["status"], "uat")

        # AI Doctor chat, create Jira, remediate, export RCA
        code, _, inc_list = self.req("GET", "/api/ai-doctor/incidents", token=token)
        self.assertEqual(code, 200)
        self.assertGreaterEqual(len(inc_list["incidents"]), 3)

        code, _, chat = self.req(
            "POST",
            "/api/ai-doctor/incidents/RT-9918/chat",
            {"message": "Show stack trace root cause"},
            token=token,
        )
        self.assertEqual(code, 200)
        self.assertIn("Confidence", chat["reply"])

        code, _, jira_res = self.req("POST", "/api/ai-doctor/incidents/RT-9918/create-jira", {}, token=token)
        self.assertEqual(code, 200)
        self.assertTrue(jira_res["issue"]["key"].startswith("OPS-"))

        code, _, rem = self.req("POST", "/api/ai-doctor/incidents/RT-9921/remediate", {}, token=token)
        self.assertEqual(code, 200)
        self.assertEqual(rem["status"], "remediated")

        code, _, rca_md = self.req("GET", "/api/ai-doctor/incidents/RT-9921/export", token=token)
        self.assertEqual(code, 200)
        self.assertIn("# Xenon AI Log Doctor", rca_md)

    def test_06_logs_settings_search_and_early_stop_hours(self):
        token = self._login("admin", "admin123")

        # Structured log query
        q = 'service="uat-payment-gateway-03" AND level in ["error", "warn"] AND message: "connection timeout"'
        code, _, res = self.req("GET", f"/api/logs?q={q}", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(len(res["histogram"]), 14)
        self.assertGreaterEqual(res["matched_count"], 2)

        # Simulate live log ingest
        code, _, new_log = self.req("POST", "/api/logs", {"simulate": True}, token=token)
        self.assertEqual(code, 200)
        self.assertIn("timestamp", new_log)

        # Settings & Integrations
        code, _, settings = self.req("GET", "/api/settings", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(len(settings["integrations"]), 8)

        code, _, key_res = self.req("POST", "/api/settings/api-keys", {"name": "Test Runner"}, token=token)
        self.assertEqual(code, 200)
        self.assertTrue(key_res["token"].startswith("xn_live_"))

        # Search
        code, _, srch = self.req("GET", "/api/search?q=redis", token=token)
        self.assertEqual(code, 200)
        self.assertGreater(len(srch["results"]), 0)

        # Verify _extra_hours caps at stopped_at when stopped early
        from routers.admin import _extra_hours
        early = _extra_hours({
            "requested_at": "2026-12-16T13:00:00Z",
            "extended_until": "2026-12-16T23:00:00Z",
            "stopped_at": "2026-12-16T15:00:00Z",
        })
        self.assertEqual(early, 2.0)

    def test_07_all_eight_lambda_microservices_import_and_health(self):
        import importlib

        lambda_modules = [
            "lambdas.auth_owner_lambda",
            "lambdas.servers_lambda",
            "lambdas.pipelines_lambda",
            "lambdas.workflows_lambda",
            "lambdas.ai_doctor_lambda",
            "lambdas.logs_lambda",
            "lambdas.metrics_cost_lambda",
            "lambdas.settings_lambda",
        ]
        for mod_name in lambda_modules:
            mod = importlib.import_module(mod_name)
            self.assertTrue(callable(getattr(mod, "lambda_handler", None)), f"{mod_name} missing lambda_handler")
            code, _, data = asyncio.run(_asgi_request(mod.app, "GET", "/api/health"))
            self.assertEqual(code, 200, f"{mod_name} health failed: {data}")
            self.assertEqual(data["status"], "ok")
            self.assertIn("Xenon:", data["service"])

    def test_08_auth_single_session_conflict_force_revocation_and_poll_sliding(self):
        import hashlib
        import hmac as _hmac
        import json
        import uuid
        from datetime import datetime, timezone
        from services.auth_service import JWT_SECRET, base64_urlsafe_b64encode

        owner_tok = self._login("owner", "owner123")
        uname = f"sess.tester.{uuid.uuid4().hex[:6]}"
        code, _, created = self.req(
            "POST",
            "/api/owner/users",
            {
                "username": uname,
                "password": "Password@1",
                "role": "user",
                "email": f"{uname}@xenon.io",
            },
            token=owner_tok,
        )
        self.assertEqual(code, 200, f"Create temp user failed: {created}")
        uid = created["id"]

        try:
            # 1st login claims active session
            code, _, l1 = self.req("POST", "/api/auth/login", {"username": uname, "password": "Password@1", "force": False})
            self.assertEqual(code, 200)
            tok1 = l1["access_token"]

            # 2nd login without force triggers 409 session_conflict
            code, _, conflict = self.req("POST", "/api/auth/login", {"username": uname, "password": "Password@1", "force": False})
            self.assertEqual(code, 409)
            self.assertEqual(conflict.get("code"), "session_conflict")

            # Force takeover succeeds and revokes tok1
            code, _, l2 = self.req("POST", "/api/auth/login", {"username": uname, "password": "Password@1", "force": True})
            self.assertEqual(code, 200)
            tok2 = l2["access_token"]

            code, hdrs, _ = self.req("GET", "/api/auth/me", token=tok1)
            self.assertEqual(code, 401)
            self.assertEqual(hdrs.get("x-auth-reason"), "revoked")

            # Invalid & expired token reasons
            code, hdrs, _ = self.req("GET", "/api/auth/me", token="bad.jwt.sig")
            self.assertEqual(code, 401)
            self.assertEqual(hdrs.get("x-auth-reason"), "invalid")

            def _craft_jwt(iat_ts: float, exp_ts: float, jti_val: str) -> str:
                h = base64_urlsafe_b64encode(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
                p = base64_urlsafe_b64encode(
                    json.dumps(
                        {
                            "sub": uname,
                            "username": uname,
                            "uid": uid,
                            "role": "user",
                            "ip": "127.0.0.1",
                            "iat": iat_ts,
                            "exp": exp_ts,
                            "jti": jti_val,
                        },
                        separators=(",", ":"),
                    ).encode()
                )
                sig = _hmac.new(JWT_SECRET.encode("utf-8"), f"{h}.{p}".encode("ascii"), hashlib.sha256).digest()
                return f"{h}.{p}.{base64_urlsafe_b64encode(sig)}"

            now_ts = datetime.now(timezone.utc).timestamp()
            expired_tok = _craft_jwt(now_ts - 1600, now_ts - 60, "expjti01")
            code, hdrs, _ = self.req("GET", "/api/auth/me", token=expired_tok)
            self.assertEqual(code, 401)
            self.assertEqual(hdrs.get("x-auth-reason"), "expired")

            # Past-half-life token slides ONLY on user actions, NOT on ?poll=1 / jenkins polling
            aged_tok = _craft_jwt(now_ts - 720, now_ts + 480, "agedjti01")
            code, hdrs, _ = self.req("GET", "/api/pipelines/jenkins/status?poll=1", token=aged_tok)
            self.assertEqual(code, 200)
            self.assertNotIn("x-refreshed-token", hdrs)

            code, hdrs, _ = self.req("GET", "/api/auth/me", token=aged_tok)
            self.assertEqual(code, 200)
            self.assertIn("x-refreshed-token", hdrs)

            # Password change revokes tok2 cleanly while same-second tok3 succeeds (float iat)
            code, _, pw_res = self.req(
                "PUT",
                "/api/auth/password",
                {"current_password": "Password@1", "new_password": "Password@2"},
                token=tok2,
            )
            self.assertEqual(code, 200)
            tok3 = pw_res["access_token"]

            code, hdrs, _ = self.req("GET", "/api/auth/me", token=tok2)
            self.assertEqual(code, 401)
            self.assertEqual(hdrs.get("x-auth-reason"), "revoked")

            code, _, me3 = self.req("GET", "/api/auth/me", token=tok3)
            self.assertEqual(code, 200)
            self.assertEqual(me3["username"], uname)

            # Logout revokes tok3
            code, _, _ = self.req("POST", "/api/auth/logout", {}, token=tok3)
            self.assertEqual(code, 200)
            code, hdrs, _ = self.req("GET", "/api/auth/me", token=tok3)
            self.assertEqual(code, 401)
            self.assertEqual(hdrs.get("x-auth-reason"), "revoked")
        finally:
            self.req("DELETE", f"/api/owner/users/{uid}", token=owner_tok)

    def test_09_owner_portal_strict_rbac_rename_and_permissions(self):
        import uuid

        admin_tok = self._login("admin", "admin123")
        sarah_tok = self._login("sarah.k", "sarah1234")
        for route in ("/api/owner/overview", "/api/owner/users", "/api/owner/audit"):
            code_a, _, _ = self.req("GET", route, token=admin_tok)
            code_u, _, _ = self.req("GET", route, token=sarah_tok)
            self.assertEqual(code_a, 403, f"Admin must get 403 on {route}")
            self.assertEqual(code_u, 403, f"User must get 403 on {route}")

        owner_tok = self._login("owner", "owner123")
        code, _, cat = self.req("GET", "/api/owner/permissions-catalog", token=owner_tok)
        self.assertEqual(code, 200)
        self.assertEqual(len(cat["catalog"]), 19)

        code, _, ov = self.req("GET", "/api/owner/overview", token=owner_tok)
        self.assertEqual(code, 200)
        self.assertEqual(ov["owner"]["role"], "owner")
        owner_id = ov["owner"]["id"]

        # Last-owner delete/demote protection
        code, _, _ = self.req("DELETE", f"/api/owner/users/{owner_id}", token=owner_tok)
        self.assertEqual(code, 400)

        uname = f"rbac.dev.{uuid.uuid4().hex[:5]}"
        renamed = f"{uname}.v2"
        code, _, created = self.req(
            "POST",
            "/api/owner/users",
            {
                "username": uname,
                "password": "DevPass@1",
                "role": "user",
                "technology": "java",
                "allowed_jobs": ["checkout-api-java"],
                "emails": ["dev1@xenon.io", "dev2@xenon.io"],
                "permissions": {"pipelines.deploy": True, "pipelines.view_all_logs": False},
            },
            token=owner_tok,
        )
        self.assertEqual(code, 200)
        uid = created["id"]

        try:
            dev_tok = self._login(uname, "DevPass@1")
            code, _, jobs_res = self.req("GET", "/api/pipelines/jenkins/jobs", token=dev_tok)
            self.assertEqual(code, 200)
            self.assertEqual([j["pipeline_key"] for j in jobs_res["jobs"]], ["checkout-api-java"])

            # In-place username rename + technology + allowed_jobs update
            code, _, upd = self.req(
                "PUT",
                f"/api/owner/users/{uid}",
                {
                    "new_username": renamed,
                    "technology": "dotnet",
                    "allowed_jobs": ["portal-bff-dotnet"],
                },
                token=owner_tok,
            )
            self.assertEqual(code, 200)
            self.assertEqual(upd["username"], renamed)
            self.assertEqual(upd["id"], uid)

            # Old session is revoked immediately
            code, hdrs, _ = self.req("GET", "/api/auth/me", token=dev_tok)
            self.assertEqual(code, 401)
            self.assertEqual(hdrs.get("x-auth-reason"), "revoked")

            # New username logs in cleanly & sees only .NET job
            dev_tok2 = self._login(renamed, "DevPass@1")
            code, _, jobs_res2 = self.req("GET", "/api/pipelines/jenkins/jobs", token=dev_tok2)
            self.assertEqual(code, 200)
            self.assertEqual([j["pipeline_key"] for j in jobs_res2["jobs"]], ["portal-bff-dotnet"])

            # Manual session revocation from Owner Portal
            code, _, _ = self.req("POST", f"/api/owner/users/{uid}/revoke-session", {}, token=owner_tok)
            self.assertEqual(code, 200)
            code, hdrs, _ = self.req("GET", "/api/auth/me", token=dev_tok2)
            self.assertEqual(code, 401)
            self.assertEqual(hdrs.get("x-auth-reason"), "revoked")
        finally:
            self.req("DELETE", f"/api/owner/users/{uid}", token=owner_tok)

        code, _, audit_res = self.req("GET", "/api/owner/audit", token=owner_tok)
        self.assertEqual(code, 200)
        self.assertEqual(audit_res["retention_days"], 7)
        actions = {e.get("action") for e in audit_res["events"]}
        self.assertIn("OWNER_CREATE_USER", actions)
        self.assertIn("OWNER_UPDATE_USER", actions)
        self.assertIn("OWNER_DELETE_USER", actions)

    def test_10_jenkins_svn_lock_infra_webhooks_log_filtering_and_5_log_cap(self):
        owner_tok = self._login("owner", "owner123")
        sarah_tok = self._login("sarah.k", "sarah1234")

        # Release any active deploy lock before starting
        self.req("POST", "/api/pipelines/jenkins/release-lock", {}, token=owner_tok)

        # 1. Infra Registry guards & custom add/delete
        code, _, _ = self.req("DELETE", "/api/servers/infra/jenkins", token=owner_tok)
        self.assertEqual(code, 400)
        code, _, _ = self.req("DELETE", "/api/servers/infra/uat-dotnet-02", token=owner_tok)
        self.assertEqual(code, 409)

        code, _, _ = self.req(
            "POST",
            "/api/servers/infra",
            {
                "key": "uat-qa-09",
                "display_name": "QA Sandbox 09",
                "type": "instance",
                "technology": "java",
                "value": "i-0testqa09",
            },
            token=owner_tok,
        )
        self.assertEqual(code, 200)
        code, _, infra_list = self.req("GET", "/api/servers/infra", token=owner_tok)
        self.assertTrue(any(i["key"] == "uat-qa-09" for i in infra_list["infra"]))
        code, _, _ = self.req("DELETE", "/api/servers/infra/uat-qa-09", token=owner_tok)
        self.assertEqual(code, 200)

        # 2. SVN regex validation + DEPLOY_BLOCKED audit log
        code, _, _ = self.req(
            "POST",
            "/api/pipelines/jenkins/deploy",
            {"pipeline_key": "checkout-api-java", "svn_url": "https://svn.xenon.internal/bad;rm -rf /"},
            token=sarah_tok,
        )
        self.assertEqual(code, 400)
        code, _, blocked_audit = self.req("GET", "/api/owner/audit?action=DEPLOY_BLOCKED", token=owner_tok)
        self.assertEqual(code, 200)
        self.assertGreater(len(blocked_audit["events"]), 0)

        # 3. Trigger failing simulated Jenkins build as sarah.k & check atomic lock + webhook + role log filtering
        code, _, jobs_sarah = self.req("GET", "/api/pipelines/jenkins/jobs", token=sarah_tok)
        self.assertEqual(code, 200)
        job_key = jobs_sarah["jobs"][0]["pipeline_key"]
        fail_svn = f"{jobs_sarah['jobs'][0]['default_svn_url']}-fail-check"

        code, _, dep = self.req(
            "POST",
            "/api/pipelines/jenkins/deploy",
            {"pipeline_key": job_key, "svn_url": fail_svn},
            token=sarah_tok,
        )
        self.assertEqual(code, 200)
        bnum = dep["build_number"]

        # Concurrent deploy blocked by atomic lock (409)
        code, _, _ = self.req(
            "POST",
            "/api/pipelines/jenkins/deploy",
            {"pipeline_key": "reporting-worker-dotnet", "svn_url": "https://svn.xenon.internal/repos/reporting-worker/trunk"},
            token=owner_tok,
        )
        self.assertEqual(code, 409)

        # HMAC Checkin Webhook verification
        code, _, _ = self.req(
            "POST",
            "/api/pipelines/jenkins/checkin",
            {"secret": "wrong-secret", "pipeline_key": job_key, "build_number": bnum},
        )
        self.assertEqual(code, 403)
        code, _, chk = self.req(
            "POST",
            "/api/pipelines/jenkins/checkin",
            {"secret": "xenon-local-checkin-secret", "pipeline_key": job_key, "build_number": bnum},
        )
        self.assertEqual(code, 200)
        self.assertTrue(chk["authorized"])

        # Advance simulator to FAILED terminal state and verify role-filtered logs
        code, _, st_sarah = self.req("GET", "/api/pipelines/jenkins/stages?advance=true&poll=1", token=sarah_tok)
        self.assertEqual(code, 200)
        self.assertFalse(st_sarah["active"])
        self.assertEqual(st_sarah["build"]["status"], "FAILED")
        sarah_stages = st_sarah["build"]["stages"]
        self.assertEqual(sarah_stages[0]["log"], "")  # Checkout SVN log redacted for normal user
        self.assertIn("Compilation/Test failure", sarah_stages[1]["log"])  # First failed stage preserved

        entry_id = f"{job_key}__{bnum}"
        code, _, owner_logs = self.req("GET", f"/api/pipelines/jenkins/build-logs/{entry_id}", token=owner_tok)
        self.assertEqual(code, 200)
        self.assertIn("[SVN] Checked out", owner_logs["stages"][0]["log"])

        # Webhook lock release check
        code, _, rel = self.req(
            "POST",
            "/api/pipelines/jenkins/checkin-release",
            {"secret": "xenon-local-checkin-secret", "pipeline_key": job_key, "build_number": bnum},
        )
        self.assertEqual(code, 200)
        self.assertTrue(rel["released"])

        # 4. Enforce max 5 build logs per pipeline (KEEP_BUILD_LOGS_PER_PIPELINE == 5)
        created_entry_ids = []
        for idx in range(6):
            code, _, tr = self.req(
                "POST",
                "/api/pipelines/jenkins/deploy",
                {
                    "pipeline_key": "reporting-worker-dotnet",
                    "svn_url": f"https://svn.xenon.internal/repos/reporting-worker/trunk/cap-{idx}",
                },
                token=owner_tok,
            )
            self.assertEqual(code, 200, f"Build {idx} deploy failed: {tr}")
            created_entry_ids.append(f"reporting-worker-dotnet__{tr['build_number']}")
            code, _, adv = self.req("GET", "/api/pipelines/jenkins/stages?advance=true&poll=1", token=owner_tok)
            self.assertEqual(code, 200)
            self.assertFalse(adv["active"])

        code, _, hist = self.req("GET", "/api/pipelines/jenkins/history/reporting-worker-dotnet", token=owner_tok)
        self.assertEqual(code, 200)
        self.assertLessEqual(len(hist["builds"]), 5)

        code, _, _ = self.req("GET", f"/api/pipelines/jenkins/build-logs/{created_entry_ids[0]}", token=owner_tok)
        self.assertEqual(code, 404)
        code, _, newest_log = self.req("GET", f"/api/pipelines/jenkins/build-logs/{created_entry_ids[-1]}", token=owner_tok)
        self.assertEqual(code, 200)

    def test_11_dynamic_metrics_inbuilt_cost_and_dynamodb_25gb(self):
        tok = self._login("owner", "owner123")

        code, _, ov = self.req("GET", "/api/metrics/overview", token=tok)
        self.assertEqual(code, 200)
        for key in ("telemetry_source", "cloudwatch", "fleet_cost", "cost_explorer", "dynamodb", "xenon_inbuilt_cost", "pipelines_count"):
            self.assertIn(key, ov)

        code, _, ddb = self.req("GET", "/api/metrics/dynamodb-usage", token=tok)
        self.assertEqual(code, 200)
        self.assertEqual(ddb["free_tier_limit_gb"], 25.0)
        self.assertTrue(ddb["within_free_tier"])
        self.assertGreater(ddb["used_bytes"], 0)
        self.assertLess(ddb["free_tier_pct"], 100.0)

        code, _, cost = self.req("GET", "/api/metrics/cost-summary?users=25&deploys_per_month=450&log_gb=1.5", token=tok)
        self.assertEqual(code, 200)
        self.assertGreater(cost["xenon_hosting_monthly_usd"], 0)
        self.assertLess(cost["xenon_hosting_monthly_usd"], 20.0)
        self.assertGreater(len(cost["items"]), 0)
        self.assertGreaterEqual(cost["roi_multiple"], 1.0)

        code, _, arch = self.req("GET", "/api/metrics/architecture", token=tok)
        self.assertEqual(code, 200)
        self.assertEqual(arch["lambda_count"], 10)
        self.assertEqual(len(arch["functions"]), 10)

        code, _, pub_cost = self.req("GET", "/api/public/cost-estimate?users=30&deploys_per_month=600&log_gb=2.0")
        self.assertEqual(code, 200)
        self.assertIn("xenon_hosting_monthly_usd", pub_cost)

    def test_12_favicon_granular_permissions_and_new_endpoints(self):
        # 1. Favicon endpoints and <link rel="icon"> on all 12 pages
        code, headers, svg_body = self.req("GET", "/favicon.svg")
        self.assertEqual(code, 200)
        self.assertIn("image/svg+xml", headers.get("content-type", ""))
        self.assertIn("#c8153d", svg_body)

        code, _, ico_body = self.req("GET", "/favicon.ico")
        self.assertEqual(code, 200)
        self.assertTrue(len(ico_body) > 50)

        pages = (
            "index.html", "login.html", "dashboard.html", "servers.html",
            "pipelines.html", "workflows.html", "ai-doctor.html", "logs.html",
            "settings.html", "owner.html", "docs.html", "admin.html",
        )
        for p in pages:
            code, _, html = self.req("GET", f"/{p}")
            self.assertEqual(code, 200, f"Page {p} did not return 200")
            self.assertIn('href="favicon.svg"', html, f"{p} missing favicon.svg link")
            self.assertIn('href="/favicon.ico"', html, f"{p} missing /favicon.ico alternate link")

        # 2. Owner creates a restricted user with view-only granular permissions
        owner_tok = self._login("owner", "owner123")
        code, _, created = self.req(
            "POST",
            "/api/owner/users",
            body={
                "username": "perm_tester",
                "display_name": "Permission Tester",
                "email": "perm_tester@xenon.local",
                "password": "TestPass123!",
                "role": "user",
                "technology": "java",
                "assigned_servers": ["srv-uat-api-core"],
                "allowed_jobs": ["cart"],
                "permissions": {
                    "servers.view": True,
                    "servers.control": False,
                    "servers.manage_infra": False,
                    "pipelines.view": True,
                    "pipelines.deploy": False,
                    "pipelines.manage": False,
                    "workflows.view": True,
                    "workflows.manage": False,
                    "ai_doctor.view": False,
                    "ai_doctor.remediate": False,
                    "logs.view": True,
                    "logs.manage": False,
                    "metrics.cost": False,
                    "settings.manage": False,
                    "admin.manage_users": False,
                    "owner.portal": False,
                },
            },
            token=owner_tok,
        )
        self.assertEqual(code, 200, f"Failed creating perm_tester: {created}")
        perm_uid = created["id"]

        try:
            perm_tok = self._login("perm_tester", "TestPass123!")

            # Allowed read/view paths succeed
            for path in (
                "/api/servers",
                "/api/pipelines/jenkins/status",
                "/api/workflows",
                "/api/logs?bucket=11",
            ):
                c, _, d = self.req("GET", path, token=perm_tok)
                self.assertEqual(c, 200, f"Expected 200 on {path}, got {c}: {d}")

            # Live-tail simulate=True is permitted for logs.view
            c, _, _ = self.req("POST", "/api/logs", body={"simulate": True}, token=perm_tok)
            self.assertEqual(c, 200)

            # Denied granular mutations / restricted modules return 403
            denied_calls = [
                ("POST", "/api/servers/srv-uat-api-core/extend", {"hours": 1}),
                ("POST", "/api/servers/srv-uat-api-core/restart", {}),
                ("POST", "/api/servers/infra/jenkins/start", {}),
                ("PUT", "/api/servers/infra/jenkins", {"key": "jenkins", "display_name": "J", "value": "i-1", "type": "instance", "technology": "both"}),
                ("POST", "/api/pipelines/jenkins/deploy", {"pipeline_key": "cart", "svn_url": "https://svn.xenon.internal/repos/cart/trunk"}),
                ("GET", "/api/pipelines/jenkins/webhook-snippet", None),
                ("GET", "/api/pipelines/jenkins/email-logs", None),
                ("POST", "/api/workflows/issues", {"title": "Blocked", "epic": "E-1", "status": "backlog", "priority": "P2", "points": 2}),
                ("GET", "/api/ai-doctor/incidents", None),
                ("POST", "/api/ai-doctor/scan", {}),
                ("POST", "/api/logs", {"simulate": False, "level": "INFO", "service": "uat-api-core", "message": "denied"}),
                ("GET", "/api/metrics/overview", None),
                ("PUT", "/api/settings/preferences", {"finops_monthly_goal": 9999}),
            ]
            for method, path, body in denied_calls:
                c, _, d = self.req(method, path, body=body, token=perm_tok)
                self.assertEqual(c, 403, f"Expected 403 on {method} {path}, got {c}: {d}")

            # 3. Owner verifies new Jenkins, Logs bucket, JSON export, & Built-in Infra edit endpoints
            c, _, snip = self.req("GET", "/api/pipelines/jenkins/webhook-snippet", token=owner_tok)
            self.assertEqual(c, 200)
            self.assertIn("groovy_snippet", snip)
            self.assertIn("checkin_url", snip)

            c, _, mails = self.req("GET", "/api/pipelines/jenkins/email-logs?limit=10", token=owner_tok)
            self.assertEqual(c, 200)
            self.assertIsInstance(mails.get("emails"), list)

            c, _, inf_res = self.req("GET", "/api/servers/infra", token=owner_tok)
            self.assertEqual(c, 200)
            uat_inf = next((x for x in inf_res.get("infra", []) if x["key"] == "uat"), None)
            self.assertIsNotNone(uat_inf)
            c, _, upd_inf = self.req(
                "PUT",
                "/api/servers/infra/uat",
                body={
                    "key": "uat",
                    "display_name": "UAT Primary Node",
                    "value": uat_inf.get("value") or "i-0uatdemo0001",
                    "type": "instance",
                    "technology": "both",
                },
                token=owner_tok,
            )
            self.assertEqual(c, 200, f"Built-in infra PUT failed: {upd_inf}")

            c, _, inj = self.req(
                "POST",
                "/api/logs",
                body={"simulate": False, "level": "WARN", "service": "uat-api-core", "message": "Structured probe test_12"},
                token=owner_tok,
            )
            self.assertEqual(c, 200)

            c, _, buck = self.req("GET", "/api/logs?bucket=11", token=owner_tok)
            self.assertEqual(c, 200)
            self.assertIn("logs", buck)

            c, _, json_exp = self.req("GET", "/api/logs/export?format=json&bucket=11", token=owner_tok)
            self.assertEqual(c, 200)
            self.assertIsInstance(json_exp, list)
        finally:
            self.req("DELETE", f"/api/owner/users/{perm_uid}", token=owner_tok)


if __name__ == "__main__":
    unittest.main(verbosity=2)
