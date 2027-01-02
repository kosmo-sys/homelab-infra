#!/usr/bin/env python3
import base64
import json
import os
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import app
import notify_agent
import notify_client
import notify_secrets


class QuietHandler(app.Handler):
    def log_message(self, fmt, *args):
        pass


class FakeTelegramHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        payload = json.loads(raw.decode("utf-8")) if raw else {}
        self.server.received.append((self.path, payload))
        if self.server.mode == "429":
            body = json.dumps({
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 17},
            }).encode("utf-8")
            self.send_response(429)
        else:
            body = json.dumps({
                "ok": True,
                "result": {"message_id": 555},
            }).encode("utf-8")
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeInfisicalHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length else b""
        self.server.requests.append({
            "method": "POST",
            "path": self.path,
            "body": json.loads(raw.decode("utf-8")) if raw else {},
        })
        if self.path == "/api/v1/auth/universal-auth/login":
            self._send_json(200, {"accessToken": "infisical-access-token", "expiresIn": 3600})
        else:
            self._send_json(404, {"error": "not found"})

    def do_GET(self):
        self.server.requests.append({
            "method": "GET",
            "path": self.path,
            "auth": self.headers.get("Authorization"),
        })
        if self.path.startswith("/api/v3/secrets/raw"):
            self._send_json(200, {"secrets": self.server.secrets})
        else:
            self._send_json(404, {"error": "not found"})


class FakeJenkinsHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, status, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.requests.append({
            "method": "GET",
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "crumb": self.headers.get("Jenkins-Crumb"),
        })
        responses = getattr(self.server, "responses", {})
        if self.path in responses:
            status, payload = responses[self.path]
            self._send_json(status, payload)
            return
        if self.path == "/crumbIssuer/api/json":
            self._send_json(200, {
                "crumbRequestField": "Jenkins-Crumb",
                "crumb": "crumb-123",
            })
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""
        self.server.requests.append({
            "method": "POST",
            "path": self.path,
            "auth": self.headers.get("Authorization"),
            "crumb": self.headers.get("Jenkins-Crumb"),
            "body": body.decode("utf-8", errors="replace"),
        })
        if self.server.mode == "403":
            self._send_json(403, {"error": "forbidden"})
        elif self.server.mode == "404":
            self._send_json(404, {"error": "missing"})
        else:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()


class NotifyRouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue_dir = os.path.join(self.tmp.name, "queue")
        self.queue = app.MessageQueue(self.queue_dir, max_messages=1000)
        self.actions_dir = os.path.join(self.tmp.name, "actions")
        self.actions = app.ActionStore(self.actions_dir)
        self.interactions_db = os.path.join(self.tmp.name, "interactions.db")
        self.interactions = app.InteractionStore(self.interactions_db)
        self.addCleanup(self.interactions.close)
        self.offset_path = os.path.join(self.tmp.name, "telegram_offset")
        self.secret = "test-webhook-shared-secret"
        self.bot_token = "test-bot-token-secret"
        self.chat_id = "test-chat-id-secret"
        self.allowed_user_id = "111"
        self.secrets = app.SecretManager(fetch=lambda: {})
        self.secrets.update({
            "TELEGRAM_BOT_TOKEN": self.bot_token,
            "TELEGRAM_CHAT_ID": self.chat_id,
            "TELEGRAM_WEBHOOK_SHARED_SECRET": self.secret,
            "TELEGRAM_ALLOWED_USER_IDS": self.allowed_user_id,
            "NOTIFY_API_TOKEN": "api-token-secret",
            "PLANE_BROKER_AGENT_TOKEN": "plane-agent-token-secret",
            "PLANE_BROKER_CI_TOKEN": "plane-ci-token-secret",
        })
        self.client, _ = self.interactions.register_client("plane-controller", 1000.0)
        self.client_id = self.client["client_id"]
        self.other_client, _ = self.interactions.register_client("other-client", 1000.0)
        self.other_client_id = self.other_client["client_id"]
        self.sent = []
        self.worker = app.RetryWorker(
            self.queue,
            sender=lambda text: self.sent.append(text),
            clock=lambda: 1000.0,
            initial_delay=5,
            max_delay=300,
            actions=self.actions,
            interactions=self.interactions,
        )
        self.poller = app.CallbackPoller(
            self.actions,
            api_call=lambda method, payload, timeout=10: [],
            allowed_ids_provider=lambda: {self.allowed_user_id},
            clock=lambda: 1000.0,
            offset_path=self.offset_path,
            interactions=self.interactions,
        )

        names = (
            "QUEUE",
            "WORKER",
            "SECRETS",
            "ACTIONS",
            "INTERACTIONS",
            "POLLER",
            "HUB",
            "JENKINS_INTERNAL_URL",
            "ALLOWED_URL_HOSTS",
            "PLANE_WORKSPACE",
            "PLANE_KEY_PATH",
            "PLANE_API_KEY",
            "TELEGRAM_API_BASE_URL",
        )
        self._saved = {name: getattr(app, name) for name in names}
        self.addCleanup(self._restore_globals)

        app.QUEUE = self.queue
        app.WORKER = self.worker
        app.SECRETS = self.secrets
        app.ACTIONS = self.actions
        app.INTERACTIONS = self.interactions
        app.POLLER = self.poller
        app.HUB = app.EventHub()
        app.JENKINS_INTERNAL_URL = "http://127.0.0.1:1"
        app.ALLOWED_URL_HOSTS = ("jenkins.kosmosys.work", "grafana.kosmosys.work", "plane.kosmosys.work")
        app.PLANE_WORKSPACE = "homelab"
        app.PLANE_KEY_PATH = os.path.join(self.tmp.name, "plane_api_key")
        app.PLANE_API_KEY = ""
        app.TELEGRAM_API_BASE_URL = "https://api.telegram.org"

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.port = self.server.server_address[1]
        self.server_thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.server_thread.start()
        self.addCleanup(self._stop_app_server)

    def _restore_globals(self):
        for name, value in self._saved.items():
            setattr(app, name, value)

    def _stop_app_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.server_thread.join(timeout=5)

    def http_request(self, method, path, body=None, headers=None):
        data = None
        if method in ("POST", "PUT", "PATCH") or body is not None:
            data = json.dumps(body if body is not None else {}).encode("utf-8")
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=data,
            headers=headers or {},
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                return resp.status, (json.loads(raw.decode("utf-8")) if raw else None)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            exc.close()
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except Exception:
                parsed = None
            return exc.code, parsed

    def webhook_headers(self, token=None):
        headers = {"Content-Type": "application/json"}
        if token is not None:
            headers["X-Webhook-Token"] = token
        return headers

    def api_headers(self, token="api-token-secret", client_id=None):
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        }
        if client_id is not False:
            headers["X-Notify-Client-Id"] = client_id or self.client_id
        return headers

    def test_enqueue_writes_persistent_json_file_and_returns_success(self):
        status, body = self.http_request(
            "POST",
            "/webhook/test",
            {"message": "hello queue"},
            self.webhook_headers(self.secret),
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["route"], "/webhook/test")
        self.assertTrue(body["queued"])
        self.assertTrue(body["id"])

        paths = self.queue.pending_paths()
        self.assertEqual(len(paths), 1)
        with open(paths[0], "r", encoding="utf-8") as fh:
            stored = json.load(fh)
        self.assertEqual(stored["id"], body["id"])
        self.assertEqual(stored["route"], "/webhook/test")
        self.assertEqual(stored["attempts"], 0)
        self.assertIn("Homelab Test", stored["text"])
        self.assertIn("hello queue", stored["text"])
        self.assertIsInstance(stored["created_at"], (int, float))
        self.assertIsInstance(stored["next_attempt_at"], (int, float))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(paths[0]).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(self.queue.directory).st_mode), 0o700)

    def test_all_webhook_routes_enqueue(self):
        routes = [
            ("/webhook/test", {"message": "test"}),
            ("/webhook/jenkins", {"job": "build", "status": "SUCCESS"}),
            ("/webhook/grafana", {"status": "FIRING", "alerts": []}),
            ("/webhook/plane", {"event": "issue", "action": "created", "data": {"name": "T"}}),
        ]
        for route, payload in routes:
            status, body = self.http_request(
                "POST", route, payload, self.webhook_headers(self.secret)
            )
            self.assertEqual(status, 200, route)
            self.assertTrue(body["queued"], route)
        self.assertEqual(self.queue.depth(), 4)

    def test_worker_sends_and_deletes_file_on_success(self):
        self.queue.enqueue("/webhook/test", "<b>hi</b>", created_at=1000.0)
        result = self.worker.process_one(now=1000.0)
        self.assertEqual(result, "sent")
        self.assertEqual(self.sent, ["<b>hi</b>"])
        self.assertEqual(self.queue.depth(), 0)
        last_success_at, last_error = self.worker.snapshot()
        self.assertEqual(last_success_at, 1000.0)
        self.assertIsNone(last_error)

    def test_failure_keeps_file_and_retries_until_success(self):
        calls = []

        def flaky(text):
            calls.append(text)
            if len(calls) == 1:
                raise OSError("connection reset by peer")
            if len(calls) == 2:
                raise app.TelegramError(
                    "bad gateway", status=502, description="Bad Gateway"
                )
            self.sent.append(text)

        worker = app.RetryWorker(
            self.queue,
            sender=flaky,
            clock=lambda: 1000.0,
            initial_delay=5,
            max_delay=300,
        )
        self.queue.enqueue("/webhook/jenkins", "rendered message", created_at=1000.0)

        self.assertEqual(worker.process_one(now=1000.0), "failed")
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.queue.depth(), 1)
        stored = self.queue.read(self.queue.pending_paths()[0])
        self.assertEqual(stored["attempts"], 1)
        self.assertAlmostEqual(stored["next_attempt_at"], 1005.0)
        self.assertIn("connection reset by peer", stored["last_error"])

        self.assertEqual(worker.process_one(now=1004.9), "not_due")
        self.assertEqual(len(calls), 1)

        self.assertEqual(worker.process_one(now=1005.0), "failed")
        self.assertEqual(len(calls), 2)
        stored = self.queue.read(self.queue.pending_paths()[0])
        self.assertEqual(stored["attempts"], 2)
        self.assertAlmostEqual(stored["next_attempt_at"], 1015.0)
        self.assertIn("status=502", stored["last_error"])

        self.assertEqual(worker.process_one(now=1015.0), "sent")
        self.assertEqual(len(calls), 3)
        self.assertEqual(self.sent, ["rendered message"])
        self.assertEqual(self.queue.depth(), 0)
        last_success_at, last_error = worker.snapshot()
        self.assertEqual(last_success_at, 1015.0)
        self.assertIsNone(last_error)

        self.assertEqual(worker._backoff_delay(1), 5.0)
        self.assertEqual(worker._backoff_delay(2), 10.0)
        self.assertEqual(worker._backoff_delay(20), 300.0)

    def test_telegram_429_honors_retry_after(self):
        calls = []

        def rate_limited(text):
            calls.append(text)
            if len(calls) == 1:
                raise app.TelegramError(
                    "Too Many Requests",
                    status=429,
                    description="Too Many Requests",
                    retry_after=42,
                )
            self.sent.append(text)

        worker = app.RetryWorker(
            self.queue,
            sender=rate_limited,
            clock=lambda: 1000.0,
            initial_delay=5,
            max_delay=300,
        )
        self.queue.enqueue("/webhook/grafana", "alert", created_at=1000.0)

        self.assertEqual(worker.process_one(now=1000.0), "failed")
        stored = self.queue.read(self.queue.pending_paths()[0])
        self.assertEqual(stored["attempts"], 1)
        self.assertAlmostEqual(stored["next_attempt_at"], 1042.0)
        self.assertIn("status=429", stored["last_error"])
        self.assertEqual(worker._backoff_delay(1, 400), 400.0)

        self.assertEqual(worker.process_one(now=1041.0), "not_due")
        self.assertEqual(len(calls), 1)
        self.assertEqual(worker.process_one(now=1042.0), "sent")
        self.assertEqual(len(calls), 2)
        self.assertEqual(self.queue.depth(), 0)

    def test_restart_recovery_sends_existing_pending_message(self):
        first_queue = app.MessageQueue(
            os.path.join(self.tmp.name, "restart-queue"), max_messages=10
        )
        first_queue.enqueue("/webhook/plane", "<b>survives restart</b>", created_at=500.0)

        second_queue = app.MessageQueue(
            os.path.join(self.tmp.name, "restart-queue"), max_messages=10
        )
        self.assertEqual(second_queue.depth(), 1)
        sent = []
        worker = app.RetryWorker(
            second_queue,
            sender=lambda text: sent.append(text),
            clock=lambda: 500.0,
        )
        self.assertEqual(worker.process_one(now=500.0), "sent")
        self.assertEqual(sent, ["<b>survives restart</b>"])
        self.assertEqual(second_queue.depth(), 0)

    def test_queue_full_returns_503_without_dropping_existing_message(self):
        small_queue = app.MessageQueue(
            os.path.join(self.tmp.name, "full-queue"), max_messages=1
        )
        app.QUEUE = small_queue

        status, body = self.http_request(
            "POST",
            "/webhook/test",
            {"message": "first message"},
            self.webhook_headers(self.secret),
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["queued"])

        status, body = self.http_request(
            "POST",
            "/webhook/test",
            {"message": "second message"},
            self.webhook_headers(self.secret),
        )
        self.assertEqual(status, 503)
        self.assertFalse(body.get("ok"))
        self.assertIn("error", body)

        paths = small_queue.pending_paths()
        self.assertEqual(len(paths), 1)
        stored = small_queue.read(paths[0])
        self.assertIn("first message", stored["text"])
        self.assertNotIn("second message", stored["text"])

    def test_auth_failure_401_and_unknown_route_404(self):
        status, body = self.http_request(
            "POST", "/webhook/test", {"message": "x"}, self.webhook_headers()
        )
        self.assertEqual(status, 401)
        self.assertEqual(body, {"error": "unauthorized"})

        status, body = self.http_request(
            "POST", "/webhook/test", {"message": "x"}, self.webhook_headers("wrong")
        )
        self.assertEqual(status, 401)

        status, body = self.http_request(
            "POST", "/webhook/unknown", {"message": "x"}, self.webhook_headers(self.secret)
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.queue.depth(), 0)

        status, body = self.http_request("GET", "/unknown")
        self.assertEqual(status, 404)

    def test_health_reports_queue_stats_without_secrets(self):
        self.queue.enqueue("/webhook/test", "pending", created_at=1000.0)
        self.worker.clock = lambda: 1010.0
        self.worker._record_error(
            f"previous failure token={self.bot_token} chat={self.chat_id}"
        )
        self.secrets.update({
            "JENKINS_API_USER": "health-jenkins-user",
            "JENKINS_API_TOKEN": "health-jenkins-token",
            "TELEGRAM_ALLOWED_USER_IDS": "111",
            "NOTIFY_API_TOKEN": "api-token-secret",
        })
        self.actions.create(
            "jenkins_input_proceed",
            {
                "job_full_name": "apps/demo/promote-prod",
                "build_number": 42,
                "input_id": "approve",
            },
            message_text="pending approval",
            now=1000.0,
        )
        self.interactions.create_interaction(
            self.client_id,
            "health-request",
            "pending interaction",
            {"type": "none"},
            self.chat_id,
            1000.0,
            2000.0,
        )
        status, body = self.http_request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["queue_depth"], 1)
        self.assertAlmostEqual(body["queue_oldest_age_seconds"], 10.0, places=2)
        self.assertIsNone(body["last_success_at"])
        self.assertFalse(body["worker_alive"])
        self.assertFalse(body["poller_alive"])
        self.assertTrue(body["approval_configured"])
        self.assertTrue(body["api_configured"])
        self.assertTrue(body["secrets_loaded"])
        self.assertEqual(body["pending_actions"], 1)
        self.assertEqual(body["pending_interactions"], 1)
        self.assertIn("[redacted]", body["last_error"])
        raw = json.dumps(body)
        self.assertNotIn(self.bot_token, raw)
        self.assertNotIn(self.chat_id, raw)
        self.assertNotIn(self.secret, raw)
        self.assertNotIn("health-jenkins-token", raw)
        self.assertNotIn("health-jenkins-user", raw)
        self.assertNotIn("health-api-token", raw)

    def test_health_worker_alive_true_when_started(self):
        worker = app.RetryWorker(
            self.queue,
            sender=lambda text: None,
            clock=lambda: 500.0,
        )
        app.WORKER = worker
        worker.start()
        try:
            status, body = self.http_request("GET", "/health")
            self.assertEqual(status, 200)
            self.assertTrue(body["worker_alive"])
            self.assertEqual(body["queue_depth"], 0)
            self.assertEqual(body["queue_oldest_age_seconds"], 0.0)
        finally:
            worker.stop()

    def test_corrupt_queue_file_is_quarantined(self):
        self.queue.enqueue("/webhook/test", "valid message", created_at=1000.0)
        bad_path = os.path.join(
            self.queue.directory, "00000000000000000000-corrupt.json"
        )
        with open(bad_path, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        result = self.worker.process_one(now=1000.0)
        self.assertEqual(result, "sent")
        self.assertEqual(self.sent, ["valid message"])
        self.assertEqual(self.queue.depth(), 0)
        quarantined = os.listdir(self.queue.corrupt_directory)
        self.assertEqual(len(quarantined), 1)

    def test_internal_plane_key_and_readonly_plane_behavior_unchanged(self):
        key = "plane-test-key-1234567890"
        status, body = self.http_request(
            "POST", "/internal/plane-key", {"plane_api_key": key}
        )
        self.assertEqual(status, 401)

        status, body = self.http_request(
            "POST",
            "/internal/plane-key",
            {"plane_api_key": key},
            {"Content-Type": "application/json", "X-Webhook-Token": self.secret},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(body["plane_key_configured"])
        with open(app.PLANE_KEY_PATH, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), key)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(app.PLANE_KEY_PATH).st_mode), 0o600)
        self.assertEqual(app.current_plane_key(), key)

        status, body = self.http_request(
            "POST", "/_ro/workspaces/homelab/issues/AB-1", {"x": 1}
        )
        self.assertEqual(status, 405)
        self.assertEqual(body, {"error": "read-only endpoint"})

        status, body = self.http_request("PUT", "/_ro/workspaces/homelab/issues/AB-1")
        self.assertEqual(status, 405)

        status, body = self.http_request("GET", "/_ro/workspaces/other/issues/AB-1")
        self.assertEqual(status, 403)
        self.assertEqual(body, {"error": "workspace not allowed"})

        original_plane_get = app.plane_get
        self.addCleanup(setattr, app, "plane_get", original_plane_get)

        def fake_plane_get(path):
            self.assertEqual(path, "/api/v1/workspaces/homelab/issues/AB-123/")
            return 200, {
                "id": "issue-id",
                "project": "project-id",
                "sequence_id": 7,
                "name": "Ticket name",
                "secret": "must-not-leak",
            }

        app.plane_get = fake_plane_get
        status, body = self.http_request("GET", "/_ro/workspaces/homelab/issues/AB-123")
        self.assertEqual(status, 200)
        self.assertEqual(
            body,
            {
                "id": "issue-id",
                "project": "project-id",
                "sequence_id": 7,
                "name": "Ticket name",
            },
        )

        app.plane_get = lambda path: (200, {})
        status, body = self.http_request("GET", "/_ro/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"ok": True, "workspace": "homelab"})

    def test_plane_broker_comments_with_role_auth_and_idempotency(self):
        original = app.plane_request
        self.addCleanup(setattr, app, "plane_request", original)
        calls = []
        comments = []

        def fake_plane_request(method, path, payload=None):
            calls.append((method, path, payload))
            if method == "GET" and path == "/api/v1/workspaces/homelab/issues/ABC-123/":
                return 200, {"id": "issue-uuid", "project": "project-uuid"}
            base = "/api/v1/workspaces/homelab/projects/project-uuid"
            if method == "GET" and path.startswith(base + "/work-items/issue-uuid/comments/"):
                return 404, {"error": "not found"}
            if method == "GET" and path == base + "/issues/issue-uuid/comments/":
                return 200, {"results": comments}
            if method == "POST" and path == base + "/work-items/issue-uuid/comments/":
                comments.append({"comment_html": (payload or {}).get("comment_html", "")})
                return 201, {"id": "comment-uuid"}
            return 404, {"error": "unexpected"}

        app.plane_request = fake_plane_request
        endpoint = "/plane-broker/v1/ci-alert/comment"
        payload = {
            "event": "claimed",
            "event_id": "claim:17:agent-1:2026-12-30T12:00:00Z",
            "plane_refs": ["abc-123"],
            "gitlab_project": "homelab/app-demo",
            "gitlab_issue_iid": 17,
            "gitlab_issue_url": "https://gitlab.kosmosys.work/homelab/app-demo/-/issues/17",
            "gitlab_issue_title": "CI-Fast fallo en dev",
            "branch": "dev",
            "agent": "agent-1",
            "ttl": "30m",
        }

        status, body = self.http_request("POST", endpoint, payload)
        self.assertEqual(status, 401)
        self.assertEqual(calls, [])

        status, body = self.http_request(
            "POST",
            endpoint,
            payload,
            {"Authorization": "Bearer plane-agent-token-secret"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["posted"][0]["plane_ref"], "ABC-123")
        self.assertEqual(len(comments), 1)
        comment = comments[0]["comment_html"]
        self.assertIn("[agent:agent-1] Reclamo alerta CI-Fast #17", comment)
        self.assertIn("TTL", comment)
        self.assertIn("plane-broker:claim:17:agent-1:2026-12-30T12:00:00Z", comment)
        self.assertNotIn("plane-agent-token-secret", json.dumps(body))

        status, body = self.http_request(
            "POST",
            endpoint,
            payload,
            {"Authorization": "Bearer plane-agent-token-secret"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(len(body["duplicates"]), 1)
        self.assertEqual(len(comments), 1)

        status, body = self.http_request(
            "POST",
            endpoint,
            dict(payload, event="failed", event_id="ci:17:failed:123"),
            {"Authorization": "Bearer plane-agent-token-secret"},
        )
        self.assertEqual(status, 403)

        status, body = self.http_request(
            "POST",
            endpoint,
            {
                "event": "failed",
                "event_id": "ci:17:failed:123",
                "plane_refs": ["ABC-123"],
                "gitlab_issue_iid": 17,
                "gitlab_issue_url": "https://gitlab.kosmosys.work/homelab/app-demo/-/issues/17",
                "build_number": 123,
                "build_url": "https://jenkins.kosmosys.work/job/apps/job/demo/job/ci-fast/123/",
                "branch": "dev",
                "commit": "abcdef123456",
                "stage": "Lint & Test",
            },
            {"Authorization": "Bearer plane-ci-token-secret"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(comments), 2)
        ci_comment = comments[1]["comment_html"]
        self.assertIn("[ci-fast] CI-Fast fallo en dev", ci_comment)
        self.assertIn("build", ci_comment.lower())
        self.assertIn("Lint &amp; Test", ci_comment)

        status, body = self.http_request(
            "POST",
            endpoint,
            {"event": "claimed", "event_id": "x", "plane_refs": ["bad"], "gitlab_issue_iid": 1},
            {"Authorization": "Bearer plane-agent-token-secret"},
        )
        self.assertEqual(status, 400)

    def test_plane_broker_ticket_ensure_start_lifecycle(self):
        original = app.plane_request
        self.addCleanup(setattr, app, "plane_request", original)
        pid = "11111111-1111-1111-1111-111111111111"
        other_pid = "22222222-2222-2222-2222-222222222222"
        issues = {
            "FIN-1": {
                "id": "33333333-3333-3333-3333-333333333333",
                "project": pid,
                "sequence_id": 1,
                "name": "Landing page",
                "state": "state-backlog",
            },
            "FIN-2": {
                "id": "44444444-4444-4444-4444-444444444444",
                "project": pid,
                "sequence_id": 2,
                "name": "Busy work",
                "state": "state-started",
            },
            "OTHER-1": {
                "id": "55555555-5555-5555-5555-555555555555",
                "project": other_pid,
                "sequence_id": 1,
                "name": "Other project",
                "state": "state-backlog",
            },
            "FIN-5": {
                "id": "77777777-7777-7777-7777-777777777777",
                "project": pid,
                "sequence_id": 5,
                "name": "Scaffolding",
                "state": "state-done",
            },
        }
        next_seq = {"value": 3}
        calls = []
        patch_payloads = []

        def fake_plane_request(method, path, payload=None):
            calls.append((method, path, payload))
            if method == "GET" and path == f"/api/v1/workspaces/homelab/projects/{pid}/":
                return 200, {"id": pid, "identifier": "FIN"}
            if method == "GET" and path == f"/api/v1/workspaces/homelab/projects/{other_pid}/":
                return 200, {"id": other_pid, "identifier": "OTHER"}
            if method == "GET" and path == f"/api/v1/workspaces/homelab/projects/{pid}/states/":
                return 200, [
                    {"id": "state-backlog", "group": "backlog", "name": "Backlog"},
                    {"id": "state-started", "group": "started", "name": "In Progress"},
                    {"id": "state-done", "group": "completed", "name": "Done"},
                ]
            if method == "GET" and path.startswith("/api/v1/workspaces/homelab/issues/"):
                ref = path.split("/")[-2]
                if ref in issues:
                    return 200, dict(issues[ref])
                return 404, {"error": "not found"}
            if method == "POST" and path == f"/api/v1/workspaces/homelab/projects/{pid}/work-items/":
                seq = next_seq["value"]
                created = {
                    "id": f"66666666-6666-6666-6666-66666666666{seq}",
                    "project": pid,
                    "sequence_id": seq,
                    "name": (payload or {}).get("name"),
                    "state": "state-backlog",
                }
                issues[f"FIN-{seq}"] = created
                next_seq["value"] += 1
                return 201, dict(created)
            if method == "PATCH" and path.startswith(
                f"/api/v1/workspaces/homelab/projects/{pid}/work-items/"
            ):
                issue_id = path.split("/")[-2]
                patch_payloads.append((issue_id, payload))
                for ref, issue in issues.items():
                    if issue["id"] == issue_id:
                        issue["state"] = (payload or {}).get("state")
                        return 200, dict(issue)
                return 404, {"error": "not found"}
            return 404, {"error": "unexpected"}

        app.plane_request = fake_plane_request
        ensure_url = "/plane-broker/v1/tickets/ensure"
        start_url = "/plane-broker/v1/tickets/start"
        agent_headers = {"Authorization": "Bearer plane-agent-token-secret"}
        ci_headers = {"Authorization": "Bearer plane-ci-token-secret"}

        status, _ = self.http_request("POST", ensure_url, {"project_id": pid})
        self.assertEqual(status, 401)

        status, _ = self.http_request(
            "POST",
            ensure_url,
            {"project_id": pid, "title": "x"},
            ci_headers,
        )
        self.assertEqual(status, 403)

        status, body = self.http_request(
            "POST",
            ensure_url,
            {"project_id": pid, "requested_ref": "fin-1", "title": "Landing page", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "exists")
        self.assertFalse(body["in_progress"])
        self.assertEqual(body["ticket"]["ref"], "FIN-1")

        status, body = self.http_request(
            "POST",
            ensure_url,
            {"project_id": pid, "requested_ref": "FIN-2", "title": "Busy work", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "exists")
        self.assertTrue(body["in_progress"])

        status, body = self.http_request(
            "POST",
            ensure_url,
            {"project_id": pid, "requested_ref": "FIN-5", "title": "Landing page", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "created")
        self.assertTrue(body["requested_exists"])
        self.assertEqual(body["requested_state_group"], "completed")
        self.assertEqual(body["ticket"]["ref"], "FIN-3")
        self.assertEqual(body["ticket"]["name"], "Landing page")

        status, body = self.http_request(
            "POST",
            ensure_url,
            {"project_id": pid, "requested_ref": "FIN-9", "title": "New feature", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "created")
        self.assertFalse(body["requested_exists"])
        self.assertEqual(body["requested_ref"], "FIN-9")
        self.assertEqual(body["ticket"]["ref"], "FIN-4")
        self.assertEqual(body["ticket"]["name"], "New feature")

        status, body = self.http_request(
            "POST",
            ensure_url,
            {"project_id": pid, "requested_ref": "OTHER-1", "title": "x", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 409)

        status, _ = self.http_request(
            "POST",
            ensure_url,
            {"project_id": "not-a-uuid", "title": "x", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 400)

        status, _ = self.http_request(
            "POST",
            ensure_url,
            {"project_id": pid, "title": "", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 400)

        status, body = self.http_request(
            "POST",
            start_url,
            {"project_id": pid, "ref": "FIN-1", "issue_id": issues["FIN-1"]["id"], "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "started")
        self.assertTrue(body["ticket"]["in_progress"])
        self.assertEqual(body["ticket"]["state_group"], "started")
        self.assertEqual(patch_payloads, [(issues["FIN-1"]["id"], {"state": "state-started"})])

        status, body = self.http_request(
            "POST",
            start_url,
            {"project_id": pid, "ref": "FIN-2", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "busy")
        self.assertEqual(len(patch_payloads), 1)

        status, body = self.http_request(
            "POST",
            start_url,
            {"project_id": pid, "ref": "FIN-3", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "started")
        self.assertEqual(len(patch_payloads), 2)

        status, body = self.http_request(
            "POST",
            start_url,
            {"project_id": pid, "ref": "FIN-4", "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "started")
        self.assertEqual(len(patch_payloads), 3)

        status, _ = self.http_request(
            "POST",
            start_url,
            {"project_id": pid, "ref": "FIN-1", "agent": "agent-1"},
            ci_headers,
        )
        self.assertEqual(status, 403)

        status, _ = self.http_request(
            "POST",
            start_url,
            {"project_id": pid, "agent": "agent-1"},
            agent_headers,
        )
        self.assertEqual(status, 400)
        self.assertNotIn("plane-agent-token-secret", json.dumps(calls))

    def test_send_telegram_fake_http_server_and_429_parsing(self):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegramHandler)
        fake.received = []
        fake.mode = "ok"
        fake_port = fake.server_address[1]
        fake_thread = threading.Thread(
            target=fake.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        fake_thread.start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake_thread.join, 5)
        self.addCleanup(fake.shutdown)

        app.TELEGRAM_API_BASE_URL = f"http://127.0.0.1:{fake_port}"
        self.secrets.update({
            "TELEGRAM_BOT_TOKEN": "tok123",
            "TELEGRAM_CHAT_ID": "chat456",
        })

        app.send_telegram("hello <b>world</b>")
        self.assertEqual(len(fake.received), 1)
        path, payload = fake.received[0]
        self.assertEqual(path, "/bottok123/sendMessage")
        self.assertEqual(payload["chat_id"], "chat456")
        self.assertEqual(payload["text"], "hello <b>world</b>")
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertTrue(payload["disable_web_page_preview"])

        result = app.send_telegram("with markup", reply_markup={"inline_keyboard": []})
        self.assertEqual(result, 555)

        fake.mode = "429"
        with self.assertRaises(app.TelegramError) as ctx:
            app.send_telegram("rate limited")
        exc = ctx.exception
        self.assertEqual(exc.status, 429)
        self.assertEqual(exc.retry_after, 17)
        self.assertIn("Too Many Requests", exc.description)
        self.assertNotIn("tok123", str(exc))
        self.assertNotIn("chat456", str(exc))

    def _approval_payload(self):
        return {
            "schema": "homelab.notify/v1",
            "source": "jenkins",
            "event": "approval",
            "status": "APPROVAL",
            "title": "Approval required: apps/demo/promote-prod",
            "summary": "Build #42 waiting for approval",
            "fields": [
                {"label": "Job", "value": "apps/demo/promote-prod"},
                {"label": "Build", "value": "#42"},
                {"label": "Note", "value": "<unsafe>"},
            ],
            "buttons": [
                {
                    "type": "callback",
                    "label": "✅ Proceed",
                    "action": "jenkins_input_proceed",
                    "params": {
                        "job_full_name": "apps/demo/promote-prod",
                        "build_number": 42,
                        "input_id": "approve",
                    },
                },
                {
                    "type": "url",
                    "label": "Open in Jenkins",
                    "url": "https://jenkins.kosmosys.work/job/apps/job/demo/job/promote-prod/42/input/",
                },
            ],
        }

    def test_structured_payload_enqueues_buttons_and_actions(self):
        status, body = self.http_request(
            "POST",
            "/webhook/jenkins",
            self._approval_payload(),
            self.webhook_headers(self.secret),
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["queued"])

        paths = self.queue.pending_paths()
        self.assertEqual(len(paths), 1)
        with open(paths[0], "r", encoding="utf-8") as fh:
            stored = json.load(fh)
        self.assertIn("Approval required", stored["text"])
        self.assertIn("Build #42 waiting", stored["text"])
        self.assertIn("&lt;unsafe&gt;", stored["text"])
        self.assertNotIn("<unsafe>", stored["text"])

        rows = stored["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(rows), 2)
        callback_button = rows[0][0]
        self.assertEqual(callback_button["text"], "✅ Proceed")
        match = app.CALLBACK_DATA_RE.fullmatch(callback_button["callback_data"])
        self.assertIsNotNone(match)
        action_id = match.group(1)
        self.assertEqual(stored["action_ids"], [action_id])
        self.assertEqual(
            rows[1][0],
            {
                "text": "Open in Jenkins",
                "url": "https://jenkins.kosmosys.work/job/apps/job/demo/job/promote-prod/42/input/",
            },
        )

        action = self.actions.get(action_id)
        self.assertEqual(action["status"], "pending")
        self.assertEqual(action["action"], "jenkins_input_proceed")
        self.assertEqual(
            action["params"],
            {
                "job_full_name": "apps/demo/promote-prod",
                "build_number": 42,
                "input_id": "approve",
            },
        )
        self.assertEqual(action["message_text"], stored["text"])

    def test_structured_payload_rejects_invalid_buttons(self):
        base = {
            "schema": "homelab.notify/v1",
            "title": "Bad payload",
        }
        bad_buttons = [
            {"type": "url", "label": "HTTP", "url": "http://jenkins.kosmosys.work/x"},
            {"type": "url", "label": "Evil", "url": "https://evil.example/x"},
            {
                "type": "callback",
                "label": "Traversal",
                "action": "jenkins_input_proceed",
                "params": {
                    "job_full_name": "../secret",
                    "build_number": 1,
                    "input_id": "approve",
                },
            },
            {
                "type": "callback",
                "label": "Unknown",
                "action": "run_shell",
                "params": {},
            },
        ]
        for button in bad_buttons:
            payload = dict(base)
            payload["buttons"] = [button]
            status, body = self.http_request(
                "POST",
                "/webhook/jenkins",
                payload,
                self.webhook_headers(self.secret),
            )
            self.assertEqual(status, 400, button)
            self.assertIn("error", body)
        self.assertEqual(self.queue.depth(), 0)
        self.assertEqual(self.actions.pending_count(), 0)

    def test_infisical_secret_manager_memory_only_and_rotation(self):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeInfisicalHandler)
        fake.requests = []
        fake.secrets = [
            {"secretKey": "TELEGRAM_BOT_TOKEN", "secretValue": "bot-from-infisical"},
            {"secretKey": "TELEGRAM_CHAT_ID", "secretValue": "chat-from-infisical"},
            {"secretKey": "JENKINS_API_USER", "secretValue": "notify-router"},
            {"secretKey": "JENKINS_API_TOKEN", "secretValue": "jenkins-token-1"},
            {"secretKey": "TELEGRAM_ALLOWED_USER_IDS", "secretValue": "111,222"},
            {"secretKey": "IGNORED_SECRET", "secretValue": "ignored"},
        ]
        fake_port = fake.server_address[1]
        fake_thread = threading.Thread(
            target=fake.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        fake_thread.start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake_thread.join, 5)
        self.addCleanup(fake.shutdown)

        domain = f"http://127.0.0.1:{fake_port}"
        fetched = notify_secrets.fetch_infisical_secrets(
            domain,
            "client-id",
            "client-secret",
            "project-123",
            "prod",
            "/",
            timeout=5,
        )
        self.assertEqual(fetched["JENKINS_API_TOKEN"], "jenkins-token-1")
        self.assertEqual(len(fake.requests), 2)
        login_req, list_req = fake.requests
        self.assertEqual(login_req["path"], "/api/v1/auth/universal-auth/login")
        self.assertEqual(
            login_req["body"],
            {"clientId": "client-id", "clientSecret": "client-secret"},
        )
        self.assertEqual(list_req["auth"], "Bearer infisical-access-token")
        self.assertIn("workspaceId=project-123", list_req["path"])
        self.assertIn("environment=prod", list_req["path"])

        current_values = {
            "TELEGRAM_BOT_TOKEN": "bot-from-infisical",
            "TELEGRAM_CHAT_ID": "chat-from-infisical",
            "TELEGRAM_WEBHOOK_SHARED_SECRET": "webhook-from-infisical",
            "JENKINS_API_USER": "notify-router",
            "JENKINS_API_TOKEN": "jenkins-token-1",
            "TELEGRAM_ALLOWED_USER_IDS": "111,222",
        }
        manager = app.SecretManager(
            fetch=lambda: dict(current_values),
            refresh_interval=300,
            clock=lambda: 1000.0,
        )
        self.assertTrue(manager.load_once())
        self.assertEqual(manager.get("JENKINS_API_TOKEN"), "jenkins-token-1")
        self.assertEqual(manager.get("TELEGRAM_WEBHOOK_SHARED_SECRET"), "webhook-from-infisical")
        self.assertEqual(manager.values().count("IGNORED_SECRET"), 0)
        loaded, last_success, last_error = manager.snapshot()
        self.assertTrue(loaded)
        self.assertEqual(last_success, 1000.0)
        self.assertIsNone(last_error)
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "notify_config.json")))

        current_values["JENKINS_API_TOKEN"] = "jenkins-token-2"
        current_values["TELEGRAM_ALLOWED_USER_IDS"] = "333"
        self.assertTrue(manager.load_once())
        self.assertEqual(manager.get("JENKINS_API_TOKEN"), "jenkins-token-2")
        app.SECRETS = manager
        self.assertEqual(app.current_setting("jenkins_api_token"), "jenkins-token-2")
        self.assertEqual(app.current_allowed_user_ids(), {"333"})
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "notify_config.json")))

    def test_worker_sends_reply_markup_and_marks_action_active(self):
        record = self.actions.create(
            "jenkins_input_proceed",
            {
                "job_full_name": "apps/demo/promote-prod",
                "build_number": 42,
                "input_id": "approve",
            },
            message_text="hello approval",
            now=1000.0,
            ttl=500,
        )
        markup = {
            "inline_keyboard": [[{
                "text": "✅ Proceed",
                "callback_data": f"nr1:{record['id']}",
            }]]
        }
        self.queue.enqueue(
            "/webhook/jenkins",
            "hello approval",
            created_at=1000.0,
            reply_markup=markup,
            action_ids=[record["id"]],
        )
        captured = []

        def sender(text, reply_markup=None):
            captured.append((text, reply_markup))
            return 777

        worker = app.RetryWorker(
            self.queue,
            sender=sender,
            clock=lambda: 1000.0,
            actions=self.actions,
        )
        self.assertEqual(worker.process_one(now=1000.0), "sent")
        self.assertEqual(captured, [("hello approval", markup)])
        active = self.actions.get(record["id"])
        self.assertEqual(active["status"], "active")
        self.assertEqual(active["message_id"], 777)
        reloaded = app.ActionStore(self.actions_dir).get(record["id"])
        self.assertEqual(reloaded["status"], "active")
        self.assertEqual(reloaded["message_id"], 777)
        self.assertEqual(self.queue.depth(), 0)

    def test_callback_poller_approves_once_and_edits_message(self):
        self.secrets.update({"TELEGRAM_CHAT_ID": "12345"})
        record = self.actions.create(
            "jenkins_input_proceed",
            {
                "job_full_name": "apps/demo/promote-prod",
                "build_number": 42,
                "input_id": "approve",
            },
            message_text="Approval body",
            now=1000.0,
            ttl=1000,
        )
        self.actions.mark_active(record["id"], 777)
        executed = []

        def executor(action_record):
            executed.append(action_record)
            return True, "Input aprobado"

        calls = []
        batches = [[{
            "update_id": 10,
            "callback_query": {
                "id": "cb1",
                "from": {"id": 111, "is_bot": False},
                "message": {"message_id": 777, "chat": {"id": 12345}},
                "data": f"nr1:{record['id']}",
            },
        }]]

        def api_call(method, payload, timeout=10):
            calls.append((method, payload))
            if method == "getUpdates":
                return batches.pop(0) if batches else []
            return True

        poller = app.CallbackPoller(
            self.actions,
            executor=executor,
            api_call=api_call,
            allowed_ids_provider=lambda: {"111"},
            clock=lambda: 1000.5,
            offset_path=self.offset_path,
        )
        self.assertEqual(poller.poll_once(timeout=0, now=1000.5), 1)
        self.assertEqual(len(executed), 1)
        done = self.actions.get(record["id"])
        self.assertEqual(done["status"], "done")
        self.assertIn("aprobado", done["result"].lower())
        with open(self.offset_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), "11")
        reloaded_poller = app.CallbackPoller(
            self.actions,
            api_call=lambda method, payload, timeout=10: [],
            allowed_ids_provider=lambda: {"111"},
            offset_path=self.offset_path,
        )
        self.assertEqual(reloaded_poller.offset, 11)

        answer_calls = [p for m, p in calls if m == "answerCallbackQuery"]
        self.assertTrue(answer_calls)
        self.assertIn("Input aprobado", answer_calls[-1]["text"])
        edit_calls = [p for m, p in calls if m == "editMessageText"]
        self.assertEqual(len(edit_calls), 1)
        self.assertEqual(edit_calls[0]["message_id"], 777)
        self.assertEqual(edit_calls[0]["chat_id"], "12345")
        self.assertIn("Aprobado", edit_calls[0]["text"])
        self.assertEqual(edit_calls[0]["reply_markup"], {"inline_keyboard": []})

        batches.append([{
            "update_id": 11,
            "callback_query": {
                "id": "cb2",
                "from": {"id": 111, "is_bot": False},
                "message": {"message_id": 777, "chat": {"id": 12345}},
                "data": f"nr1:{record['id']}",
            },
        }])
        self.assertEqual(poller.poll_once(timeout=0, now=1000.6), 1)
        self.assertEqual(len(executed), 1)
        answer_calls = [p for m, p in calls if m == "answerCallbackQuery"]
        self.assertIn("ya procesada", answer_calls[-1]["text"])
        with open(self.offset_path, "r", encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), "12")

    def test_callback_poller_rejects_unauthorized_and_chat_mismatch(self):
        self.secrets.update({"TELEGRAM_CHAT_ID": "12345"})
        record = self.actions.create(
            "jenkins_input_proceed",
            {
                "job_full_name": "apps/demo/promote-prod",
                "build_number": 42,
                "input_id": "approve",
            },
            message_text="Approval body",
            now=1000.0,
            ttl=1000,
        )
        self.actions.mark_active(record["id"], 777)
        executed = []
        calls = []
        batches = [[
            {
                "update_id": 1,
                "callback_query": {
                    "id": "cb1",
                    "from": {"id": 999, "is_bot": False},
                    "message": {"message_id": 777, "chat": {"id": 12345}},
                    "data": f"nr1:{record['id']}",
                },
            },
            {
                "update_id": 2,
                "callback_query": {
                    "id": "cb2",
                    "from": {"id": 111, "is_bot": False},
                    "message": {"message_id": 777, "chat": {"id": 99999}},
                    "data": f"nr1:{record['id']}",
                },
            },
        ]]

        def api_call(method, payload, timeout=10):
            calls.append((method, payload))
            if method == "getUpdates":
                return batches.pop(0) if batches else []
            return True

        poller = app.CallbackPoller(
            self.actions,
            executor=lambda action_record: executed.append(action_record) or (True, "ok"),
            api_call=api_call,
            allowed_ids_provider=lambda: {"111"},
            clock=lambda: 1000.5,
            offset_path=self.offset_path,
        )
        self.assertEqual(poller.poll_once(timeout=0, now=1000.5), 2)
        self.assertEqual(executed, [])
        action = self.actions.get(record["id"])
        self.assertEqual(action["status"], "active")
        answer_calls = [p for m, p in calls if m == "answerCallbackQuery"]
        self.assertEqual(len(answer_calls), 2)
        self.assertTrue(all(p["show_alert"] for p in answer_calls))
        self.assertTrue(all("No autorizado" in p["text"] for p in answer_calls))

    def test_callback_poller_failure_keeps_action_retryable(self):
        self.secrets.update({"TELEGRAM_CHAT_ID": "12345"})
        record = self.actions.create(
            "jenkins_input_proceed",
            {
                "job_full_name": "apps/demo/promote-prod",
                "build_number": 42,
                "input_id": "approve",
            },
            message_text="Approval body",
            now=1000.0,
            ttl=1000,
        )
        self.actions.mark_active(record["id"], 777)
        results = [(False, "Jenkins rechazo (HTTP 403)"), (True, "Input aprobado")]
        calls = []
        batches = [
            [{
                "update_id": 20,
                "callback_query": {
                    "id": "cb1",
                    "from": {"id": 111, "is_bot": False},
                    "message": {"message_id": 777, "chat": {"id": 12345}},
                    "data": f"nr1:{record['id']}",
                },
            }],
            [{
                "update_id": 21,
                "callback_query": {
                    "id": "cb2",
                    "from": {"id": 111, "is_bot": False},
                    "message": {"message_id": 777, "chat": {"id": 12345}},
                    "data": f"nr1:{record['id']}",
                },
            }],
        ]

        def api_call(method, payload, timeout=10):
            calls.append((method, payload))
            if method == "getUpdates":
                return batches.pop(0) if batches else []
            return True

        poller = app.CallbackPoller(
            self.actions,
            executor=lambda action_record: results.pop(0),
            api_call=api_call,
            allowed_ids_provider=lambda: {"111"},
            clock=lambda: 1000.5,
            offset_path=self.offset_path,
        )
        self.assertEqual(poller.poll_once(timeout=0, now=1000.5), 1)
        failed = self.actions.get(record["id"])
        self.assertEqual(failed["status"], "active")
        self.assertIn("HTTP 403", failed["last_error"])
        answer_calls = [p for m, p in calls if m == "answerCallbackQuery"]
        self.assertTrue(answer_calls[-1]["show_alert"])
        self.assertIn("HTTP 403", answer_calls[-1]["text"])

        self.assertEqual(poller.poll_once(timeout=0, now=1000.6), 1)
        done = self.actions.get(record["id"])
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["attempts"], 2)

    def test_jenkins_client_fake_server_approves_input(self):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeJenkinsHandler)
        fake.requests = []
        fake.mode = "ok"
        fake_port = fake.server_address[1]
        fake_thread = threading.Thread(
            target=fake.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        fake_thread.start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake_thread.join, 5)
        self.addCleanup(fake.shutdown)

        token = "jenkins-api-secret-token"
        self.secrets.update({
            "JENKINS_API_USER": "notify-router",
            "JENKINS_API_TOKEN": token,
        })
        app.JENKINS_INTERNAL_URL = f"http://127.0.0.1:{fake_port}"

        action_record = {
            "action": "jenkins_input_proceed",
            "params": {
                "job_full_name": "apps/demo/promote-prod",
                "build_number": 42,
                "input_id": "approve",
            },
        }
        ok, message = app.execute_jenkins_action(action_record)
        self.assertTrue(ok)
        self.assertEqual(message, "Input aprobado")
        self.assertNotIn(token, message)

        self.assertEqual(len(fake.requests), 2)
        crumb_req, post_req = fake.requests
        self.assertEqual(crumb_req["method"], "GET")
        self.assertEqual(crumb_req["path"], "/crumbIssuer/api/json")
        expected_auth = "Basic " + base64.b64encode(
            f"notify-router:{token}".encode("utf-8")
        ).decode("ascii")
        self.assertEqual(post_req["method"], "POST")
        self.assertEqual(
            post_req["path"],
            "/job/apps/job/demo/job/promote-prod/42/input/Approve/proceedEmpty",
        )
        self.assertEqual(app.jenkins_input_id_for_url("approve"), "Approve")
        self.assertEqual(app.jenkins_input_id_for_url("Approve"), "Approve")
        self.assertEqual(app.jenkins_input_id_for_url("approveNow"), "ApproveNow")
        self.assertEqual(app.jenkins_input_id_for_url("-approve"), "-approve")
        self.assertEqual(post_req["auth"], expected_auth)
        self.assertEqual(post_req["crumb"], "crumb-123")
        self.assertEqual(post_req["body"], "")

        fake.mode = "403"
        ok, message = app.execute_jenkins_action(action_record)
        self.assertFalse(ok)
        self.assertIn("HTTP 403", message)
        self.assertNotIn(token, message)

    def test_bootstrap_status_endpoint_maps_queue_and_build_states(self):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeJenkinsHandler)
        fake.requests = []
        fake.mode = "ok"
        fake.responses = {}
        fake_port = fake.server_address[1]
        fake_thread = threading.Thread(
            target=fake.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        fake_thread.start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake_thread.join, 5)
        self.addCleanup(fake.shutdown)

        self.secrets.update({
            "JENKINS_API_USER": "notify-router",
            "JENKINS_API_TOKEN": "jenkins-status-secret",
        })
        app.JENKINS_INTERNAL_URL = f"http://127.0.0.1:{fake_port}"
        queue_path = "/queue/item/786/api/json"
        build_path = "/job/infra-scaffold/41/api/json"
        task = {"url": "https://jenkins.kosmosys.work/job/infra-scaffold/"}
        build_url = "https://jenkins.kosmosys.work/job/infra-scaffold/41/"

        fake.responses[queue_path] = (200, {
            "id": 786,
            "task": task,
            "why": "In progress",
            "executable": None,
        })
        status, body = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "queued")
        self.assertEqual(body["phase"], "A")
        self.assertIn("In progress", body["message"])

        fake.responses[queue_path] = (200, {
            "id": 786,
            "task": task,
            "executable": {"number": 41, "url": build_url},
        })
        fake.responses[build_path] = (200, {
            "building": True,
            "description": "awaiting_approval",
            "result": None,
            "url": build_url,
        })
        status, body = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "awaiting_approval")
        self.assertEqual(body["build_url"], build_url)

        fake.responses[build_path] = (200, {
            "building": True,
            "description": "repo_ready",
            "result": None,
            "url": build_url,
        })
        status, body = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "phase_a_ready")
        self.assertEqual(body["phase"], "B")

        fake.responses[build_path] = (200, {
            "building": False,
            "description": "repo_ready",
            "result": "SUCCESS",
            "url": build_url,
        })
        status, body = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ready")
        self.assertEqual(body["phase"], "B")

        fake.responses[build_path] = (200, {
            "building": False,
            "description": "repo_ready",
            "result": "FAILURE",
            "url": build_url,
        })
        status, body = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "failed")
        self.assertEqual(body["phase"], "B")
        self.assertIn("VM Prod", body["message"])

        fake.responses[queue_path] = (200, {
            "id": 786,
            "task": {"url": "https://jenkins.kosmosys.work/job/other/"},
            "executable": {"number": 41, "url": build_url},
        })
        status, _ = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 404)

    def test_bootstrap_status_falls_back_to_recent_builds_by_queue_id(self):
        fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeJenkinsHandler)
        fake.requests = []
        fake.mode = "ok"
        fake.responses = {}
        fake_port = fake.server_address[1]
        fake_thread = threading.Thread(
            target=fake.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        fake_thread.start()
        self.addCleanup(fake.server_close)
        self.addCleanup(fake_thread.join, 5)
        self.addCleanup(fake.shutdown)

        self.secrets.update({
            "JENKINS_API_USER": "notify-router",
            "JENKINS_API_TOKEN": "jenkins-status-secret",
        })
        app.JENKINS_INTERNAL_URL = f"http://127.0.0.1:{fake_port}"
        tree = urllib.parse.quote(
            "builds[number,url,queueId,building,result,description]{0,30}", safe=""
        )
        fake.responses["/job/infra-scaffold/api/json?tree=" + tree] = (200, {
            "builds": [{
                "number": 41,
                "url": "https://jenkins.kosmosys.work/job/infra-scaffold/41/",
                "queueId": 786,
                "building": False,
                "result": "SUCCESS",
                "description": "repo_ready",
            }],
        })
        status, body = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ready")
        self.assertEqual(body["build_url"], "https://jenkins.kosmosys.work/job/infra-scaffold/41/")

        self.secrets.update({"JENKINS_API_USER": "", "JENKINS_API_TOKEN": ""})
        status, body = self.http_request("GET", "/plane-broker/v1/bootstrap/786")
        self.assertEqual(status, 503)
        self.assertIn("not configured", body["error"])

    def test_interactions_api_choice_flow_claim_ack_and_auth(self):
        payload = {
            "request_id": "plane:issue-123:choice",
            "message": {
                "title": "Choose an environment",
                "summary": "Which env should be used?",
                "fields": [{"label": "Ticket", "value": "PLN-123"}],
                "buttons": [{
                    "type": "url",
                    "label": "Open ticket",
                    "url": "https://plane.kosmosys.work/",
                }],
            },
            "response": {
                "type": "choice",
                "prompt": "Select one option",
                "ttl_seconds": 3600,
                "options": [
                    {"id": "staging", "label": "Staging"},
                    {"id": "prod", "label": "Production"},
                ],
            },
        }
        status, _ = self.http_request(
            "POST", "/notify-api/v1/interactions", payload
        )
        self.assertEqual(status, 401)
        status, _ = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            payload,
            self.api_headers("wrong-token"),
        )
        self.assertEqual(status, 401)
        status, _ = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            payload,
            self.api_headers(client_id=False),
        )
        self.assertEqual(status, 401)

        status, body = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            payload,
            self.api_headers(),
        )
        self.assertEqual(status, 201)
        self.assertTrue(body["created"])
        request_id = body["request_id"]
        interaction = self.interactions.get_interaction(request_id)
        self.assertEqual(interaction["status"], "queued")
        self.assertEqual(interaction["response_type"], "choice")

        paths = self.queue.pending_paths()
        self.assertEqual(len(paths), 1)
        with open(paths[0], "r", encoding="utf-8") as fh:
            queued = json.load(fh)
        self.assertEqual(queued["interaction_id"], request_id)
        rows = queued["reply_markup"]["inline_keyboard"]
        self.assertEqual(rows[0][0]["text"], "Staging")
        callback_data = rows[0][0]["callback_data"]
        self.assertRegex(callback_data, r"^ir1:[0-9a-f]{32}$")
        self.assertEqual(rows[2][0]["url"], "https://plane.kosmosys.work/")

        status, duplicate = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            payload,
            self.api_headers(),
        )
        self.assertEqual(status, 200)
        self.assertFalse(duplicate["created"])
        self.assertEqual(self.queue.depth(), 1)

        sent = []

        def sender(text, reply_markup=None):
            sent.append((text, reply_markup))
            return 42

        worker = app.RetryWorker(
            self.queue,
            sender=sender,
            clock=lambda: 1000.0,
            interactions=self.interactions,
        )
        self.assertEqual(worker.process_one(now=time.time() + 10), "sent")
        self.assertEqual(len(sent), 1)
        waiting = self.interactions.get_interaction(request_id)
        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual(waiting["message_id"], 42)

        calls = []
        batches = [[{
            "update_id": 1,
            "callback_query": {
                "id": "cb-choice",
                "from": {"id": 111, "is_bot": False},
                "message": {"message_id": 42, "chat": {"id": self.chat_id}},
                "data": callback_data,
            },
        }]]

        def api_call(method, payload, timeout=10):
            calls.append((method, payload))
            if method == "getUpdates":
                return batches.pop(0) if batches else []
            return True

        poller = app.CallbackPoller(
            self.actions,
            interactions=self.interactions,
            api_call=api_call,
            allowed_ids_provider=lambda: {"111"},
            clock=lambda: 1000.5,
            offset_path=os.path.join(self.tmp.name, "choice_offset"),
        )
        self.assertEqual(poller.poll_once(timeout=0, now=1000.5), 1)
        answered = self.interactions.get_interaction(request_id)
        self.assertEqual(answered["status"], "answered")
        answer_calls = [p for m, p in calls if m == "answerCallbackQuery"]
        self.assertIn("Respuesta recibida", answer_calls[-1]["text"])
        edit_calls = [p for m, p in calls if m == "editMessageText"]
        self.assertEqual(len(edit_calls), 1)
        self.assertIn("Staging", edit_calls[0]["text"])

        status, _ = self.http_request(
            "GET",
            "/notify-api/v1/responses/next?wait=0&limit=1",
        )
        self.assertEqual(status, 401)
        status, claimed = self.http_request(
            "GET",
            "/notify-api/v1/responses/next?wait=0&lease_seconds=30&limit=1",
            headers=self.api_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(claimed["responses"]), 1)
        response = claimed["responses"][0]
        self.assertEqual(response["request_id"], request_id)
        self.assertEqual(response["kind"], "choice")
        self.assertEqual(response["option_id"], "staging")
        self.assertEqual(response["option_label"], "Staging")
        lease_token = response["lease_token"]
        response_id = response["response_id"]

        status, _ = self.http_request(
            "POST",
            f"/notify-api/v1/responses/{response_id}/ack",
            {"lease_token": lease_token},
            self.api_headers(client_id=self.other_client_id),
        )
        self.assertEqual(status, 403)
        status, ack_body = self.http_request(
            "POST",
            f"/notify-api/v1/responses/{response_id}/ack",
            {"lease_token": "wrong-lease"},
            self.api_headers(),
        )
        self.assertEqual(status, 409)
        status, ack_body = self.http_request(
            "POST",
            f"/notify-api/v1/responses/{response_id}/ack",
            {"lease_token": lease_token},
            self.api_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(ack_body["status"], "ok")
        status, claimed_again = self.http_request(
            "GET",
            "/notify-api/v1/responses/next?wait=0&limit=1",
            headers=self.api_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed_again["responses"], [])

        status, detail = self.http_request(
            "GET",
            f"/notify-api/v1/interactions/{urllib.parse.quote(request_id, safe='')}",
            headers=self.api_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(detail["interaction"]["status"], "answered")
        self.assertEqual(len(detail["interaction"]["responses"]), 1)
        status, _ = self.http_request(
            "GET",
            f"/notify-api/v1/interactions/{urllib.parse.quote(request_id, safe='')}",
            headers=self.api_headers(client_id=self.other_client_id),
        )
        self.assertEqual(status, 403)
        status, other_list = self.http_request(
            "GET",
            "/notify-api/v1/interactions?state=open",
            headers=self.api_headers(client_id=self.other_client_id),
        )
        self.assertEqual(status, 200)
        self.assertEqual(other_list["interactions"], [])

        status, cancelled = self.http_request(
            "POST",
            "/notify-api/v1/interactions/cancel-me/cancel",
            {},
            self.api_headers(),
        )
        self.assertEqual(status, 404)

    def test_interactions_api_cancel_and_validation(self):
        status, body = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            {
                "request_id": "cancel-me",
                "message": {"title": "Cancel me"},
                "response": {"type": "none"},
            },
            self.api_headers(),
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["request_id"], "cancel-me")
        status, _ = self.http_request(
            "POST",
            "/notify-api/v1/interactions/cancel-me/cancel",
            {},
            self.api_headers(client_id=self.other_client_id),
        )
        self.assertEqual(status, 403)
        status, body = self.http_request(
            "POST",
            "/notify-api/v1/interactions/cancel-me/cancel",
            {},
            self.api_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["interaction"]["status"], "cancelled")

        status, _ = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            {
                "request_id": "bad-type",
                "message": {"title": "Bad"},
                "response": {"type": "form"},
            },
            self.api_headers(),
        )
        self.assertEqual(status, 400)
        status, _ = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            {
                "request_id": "bad-options",
                "message": {"title": "Bad"},
                "response": {
                    "type": "choice",
                    "options": [{"id": "only", "label": "Only"}],
                    "ttl_seconds": 1,
                },
            },
            self.api_headers(),
        )
        self.assertEqual(status, 400)

    def test_interaction_text_reply_flow_and_authorization(self):
        payload = {
            "request_id": "plane:issue-123:text",
            "message": {
                "title": "Ticket needs input",
                "summary": "A developer asked a question",
                "buttons": [{
                    "type": "url",
                    "label": "Open ticket",
                    "url": "https://plane.kosmosys.work/ticket/123",
                }],
            },
            "response": {
                "type": "text",
                "prompt": "Reply with your answer",
                "ttl_seconds": 3600,
            },
        }
        status, body = self.http_request(
            "POST",
            "/notify-api/v1/interactions",
            payload,
            self.api_headers(),
        )
        self.assertEqual(status, 201)
        request_id = body["request_id"]
        with open(self.queue.pending_paths()[0], "r", encoding="utf-8") as fh:
            queued = json.load(fh)
        self.assertEqual(queued["reply_markup"], {"force_reply": True, "selective": True})
        self.assertIn("Reply with your answer", queued["text"])
        self.assertIn("Open ticket", queued["text"])

        worker = app.RetryWorker(
            self.queue,
            sender=lambda text, reply_markup=None: 43,
            clock=lambda: 1000.0,
            interactions=self.interactions,
        )
        self.assertEqual(worker.process_one(now=time.time() + 10), "sent")
        waiting = self.interactions.get_interaction(request_id)
        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual(waiting["message_id"], 43)

        calls = []
        batches = [[
            {
                "update_id": 10,
                "message": {
                    "message_id": 90,
                    "from": {"id": 999, "is_bot": False},
                    "chat": {"id": self.chat_id},
                    "text": "unauthorized answer",
                    "reply_to_message": {"message_id": 43},
                },
            },
            {
                "update_id": 11,
                "message": {
                    "message_id": 91,
                    "from": {"id": 111, "is_bot": False},
                    "chat": {"id": self.chat_id},
                    "text": "Use staging and retry after 18:00",
                    "reply_to_message": {"message_id": 43},
                },
            },
        ]]

        def api_call(method, payload, timeout=10):
            calls.append((method, payload))
            if method == "getUpdates":
                return batches.pop(0) if batches else []
            return True

        poller = app.CallbackPoller(
            self.actions,
            interactions=self.interactions,
            api_call=api_call,
            allowed_ids_provider=lambda: {"111"},
            clock=lambda: 1000.5,
            offset_path=os.path.join(self.tmp.name, "text_offset"),
        )
        self.assertEqual(poller.poll_once(timeout=0, now=1000.5), 1)
        answered = self.interactions.get_interaction(request_id)
        self.assertEqual(answered["status"], "answered")
        edit_calls = [p for m, p in calls if m == "editMessageText"]
        self.assertEqual(len(edit_calls), 1)
        self.assertIn("Respuesta recibida", edit_calls[0]["text"])

        status, claimed = self.http_request(
            "GET",
            "/notify-api/v1/responses/next?wait=0&lease_seconds=30&limit=1",
            headers=self.api_headers(),
        )
        self.assertEqual(status, 200)
        response = claimed["responses"][0]
        self.assertEqual(response["kind"], "text")
        self.assertEqual(response["text"], "Use staging and retry after 18:00")
        self.assertEqual(response["request_id"], request_id)
        self.assertEqual(response["user_id"], "111")

    def test_interaction_store_lease_expiry_nack_and_ack(self):
        store = self.interactions
        record, created, _ = store.create_interaction(
            self.client_id,
            "lease-request",
            "message",
            {"type": "text"},
            self.chat_id,
            1000.0,
            2000.0,
        )
        self.assertTrue(created)
        store.mark_sent("lease-request", 55, 1000.0)
        event, reason, _ = store.submit_text_response(
            "lease-request", "human answer", 111, 1001.0
        )
        self.assertEqual(reason, "ok")

        claimed = store.claim_responses(self.client_id, 5.0, 1, 1001.0)
        self.assertEqual(len(claimed), 1)
        first_lease = claimed[0]["lease_token"]
        response_id = claimed[0]["response_id"]
        self.assertEqual(store.claim_responses(self.client_id, 5.0, 1, 1003.0), [])
        re_claimed = store.claim_responses(self.client_id, 5.0, 1, 1007.0)
        self.assertEqual(len(re_claimed), 1)
        second_lease = re_claimed[0]["lease_token"]
        self.assertNotEqual(first_lease, second_lease)
        self.assertEqual(
            store.ack_response(response_id, self.client_id, first_lease, 1007.0),
            "lease_mismatch",
        )
        self.assertEqual(
            store.nack_response(response_id, self.client_id, second_lease, 1007.0),
            "ok",
        )
        third = store.claim_responses(self.client_id, 5.0, 1, 1008.0)
        self.assertEqual(len(third), 1)
        third_lease = third[0]["lease_token"]
        self.assertEqual(
            store.ack_response(response_id, self.client_id, third_lease, 1008.0),
            "ok",
        )
        self.assertEqual(
            store.ack_response(response_id, self.client_id, third_lease, 1008.0),
            "acknowledged",
        )

    def test_notify_client_library_round_trip(self):
        client = notify_client.NotifyClient(
            f"http://127.0.0.1:{self.port}",
            self.client_id,
            "api-token-secret",
        )
        created = client.create_interaction(
            {"title": "Client test", "summary": "Reply please"},
            response={"type": "text"},
            request_id="client-request",
        )
        self.assertTrue(created["created"])
        self.assertEqual(created["request_id"], "client-request")
        open_items = client.list_interactions(state="open")
        self.assertEqual([item["request_id"] for item in open_items], ["client-request"])

        worker = app.RetryWorker(
            self.queue,
            sender=lambda text, reply_markup=None: 60,
            clock=lambda: 1000.0,
            interactions=self.interactions,
        )
        self.assertEqual(worker.process_one(now=time.time() + 10), "sent")
        event, reason, _ = self.interactions.submit_text_response(
            "client-request", "hola", 111, 1000.5
        )
        self.assertEqual(reason, "ok")
        seen = []
        results = client.process_once(
            lambda response: seen.append(response) or True,
            wait=0,
            lease_seconds=30,
        )
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "acked")
        self.assertEqual(seen[0]["text"], "hola")
        detail = client.get_interaction("client-request")
        self.assertEqual(detail["interaction"]["status"], "answered")

        dummy = client.create_interaction(
            {"title": "Cancel from client"},
            response={"type": "none"},
            request_id="client-cancel",
        )
        self.assertTrue(dummy["created"])
        cancelled = client.cancel_interaction("client-cancel")
        self.assertEqual(cancelled["interaction"]["status"], "cancelled")

    def test_callback_id_persists_and_response_wake_is_published(self):
        subscriber = app.get_hub().subscribe(self.client_id)
        self.addCleanup(app.get_hub().unsubscribe, self.client_id, subscriber)
        payload = {
            "request_id": "plane:issue-123:callback",
            "callback_id": "cb-123",
            "message": {"title": "Callback test", "summary": "Reply please"},
            "response": {"type": "text", "ttl_seconds": 3600},
        }
        status, body = self.http_request(
            "POST", "/notify-api/v1/interactions", payload, self.api_headers()
        )
        self.assertEqual(status, 201)
        self.assertEqual(body["interaction"]["callback_id"], "cb-123")
        request_id = body["request_id"]

        bad = dict(payload, request_id="bad-callback", callback_id="bad/id")
        status, _ = self.http_request(
            "POST", "/notify-api/v1/interactions", bad, self.api_headers()
        )
        self.assertEqual(status, 400)

        self.interactions.mark_sent(request_id, 42, 1000.0)
        batches = [[{
            "update_id": 12,
            "message": {
                "message_id": 91,
                "from": {"id": 111, "is_bot": False},
                "chat": {"id": self.chat_id},
                "text": "answer from telegram",
                "reply_to_message": {"message_id": 42},
            },
        }]]

        def api_call(method, update_payload, timeout=10):
            if method == "getUpdates":
                return batches.pop(0) if batches else []
            return True

        poller = app.CallbackPoller(
            self.actions,
            interactions=self.interactions,
            api_call=api_call,
            allowed_ids_provider=lambda: {"111"},
            clock=lambda: 1000.5,
            offset_path=os.path.join(self.tmp.name, "wake_offset"),
        )
        self.assertEqual(poller.poll_once(timeout=0, now=1000.5), 1)
        wake = subscriber.get(timeout=1)
        self.assertEqual(wake["type"], "response_available")
        self.assertEqual(wake["request_id"], request_id)
        self.assertEqual(wake["client_id"], self.client_id)
        self.assertEqual(wake["callback_id"], "cb-123")

        status, claimed = self.http_request(
            "GET",
            "/notify-api/v1/responses/next?wait=0&lease_seconds=30&limit=1",
            headers=self.api_headers(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(claimed["responses"][0]["callback_id"], "cb-123")

    def test_events_stream_auth_and_wake(self):
        status, _ = self.http_request(
            "GET", "/notify-api/v1/events"
        )
        self.assertEqual(status, 401)
        status, _ = self.http_request(
            "GET",
            "/notify-api/v1/events",
            headers=self.api_headers("wrong-token"),
        )
        self.assertEqual(status, 401)
        status, _ = self.http_request(
            "GET",
            "/notify-api/v1/events",
            headers=self.api_headers(client_id=False),
        )
        self.assertEqual(status, 401)

        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/notify-api/v1/events",
            headers=self.api_headers(),
            method="GET",
        )
        resp = urllib.request.urlopen(req, timeout=5)
        try:
            self.assertEqual(resp.readline().decode("utf-8").strip(), ": connected")
            self.assertEqual(resp.readline().decode("utf-8").strip(), "")
            app.get_hub().publish(
                self.client_id,
                {
                    "type": "response_available",
                    "response_id": "r1",
                    "request_id": "req-1",
                    "client_id": self.client_id,
                    "callback_id": "cb-sse",
                    "kind": "text",
                },
            )
            self.assertEqual(
                resp.readline().decode("utf-8").strip(),
                "event: response_available",
            )
            data_line = resp.readline().decode("utf-8").strip()
            self.assertTrue(data_line.startswith("data: "))
            event = json.loads(data_line[6:])
            self.assertEqual(event["callback_id"], "cb-sse")
        finally:
            resp.close()

    def test_notify_agent_dispatches_callbacks_and_acks(self):
        seen = []
        state_path = os.path.join(self.tmp.name, "agent-client-id")
        agent = notify_agent.NotifyAgent(
            f"http://127.0.0.1:{self.port}",
            "agent-tool",
            "api-token-secret",
            state_path=state_path,
            callbacks={"cb-agent": lambda response: seen.append(response) or True},
            poll_wait=0,
            reconnect_seconds=0.1,
        )
        self.assertTrue(os.path.isfile(state_path))
        self.assertTrue(agent.client_id.startswith("agent-tool-"))
        with open(state_path, encoding="utf-8") as fh:
            self.assertEqual(agent.client_id, fh.read().strip())
        agent_again = notify_agent.NotifyAgent(
            f"http://127.0.0.1:{self.port}",
            "agent-tool",
            "api-token-secret",
            state_path=state_path,
        )
        self.assertEqual(agent_again.client_id, agent.client_id)
        agent.register_action("cmd-ok", {
            "type": "command",
            "argv": [
                sys.executable,
                "-c",
                "import sys; sys.stdin.read(); sys.exit(0)",
            ],
        })
        self.assertTrue(agent._dispatch({"callback_id": "cmd-ok", "response_id": "r1"}))
        created = agent.create_interaction(
            {"title": "Agent test", "summary": "Reply please"},
            response={"type": "text"},
            request_id="agent-request",
            callback_id="cb-agent",
        )
        self.assertTrue(created["created"])
        self.assertEqual(created["interaction"]["callback_id"], "cb-agent")

        worker = app.RetryWorker(
            self.queue,
            sender=lambda text, reply_markup=None: 61,
            clock=lambda: 1000.0,
            interactions=self.interactions,
        )
        self.assertEqual(worker.process_one(now=time.time() + 10), "sent")
        event, reason, _ = self.interactions.submit_text_response(
            "agent-request", "agent answer", 111, 1000.5
        )
        self.assertEqual(reason, "ok")
        results = agent.process_once(wait=0)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "acked")
        self.assertEqual(seen[0]["callback_id"], "cb-agent")
        self.assertEqual(seen[0]["text"], "agent answer")
        with self.assertRaises(LookupError):
            agent._dispatch({"callback_id": "missing"})

    def test_interaction_store_migrates_old_schema_for_callback_id(self):
        path = os.path.join(self.tmp.name, "legacy.db")
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE interactions (
                request_id TEXT PRIMARY KEY,
                consumer TEXT NOT NULL,
                message_text TEXT NOT NULL,
                response_type TEXT NOT NULL,
                response_spec_json TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                sent_at REAL,
                answered_at REAL,
                chat_id TEXT,
                message_id INTEGER
            );
            CREATE TABLE callback_tokens (
                token TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                option_id TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE reply_prompts (
                chat_id TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                request_id TEXT NOT NULL,
                created_at REAL NOT NULL,
                PRIMARY KEY (chat_id, message_id)
            );
            CREATE TABLE response_events (
                response_id TEXT PRIMARY KEY,
                request_id TEXT NOT NULL,
                consumer TEXT NOT NULL,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                user_id TEXT NOT NULL,
                received_at REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                lease_owner TEXT,
                lease_until REAL,
                ack_at REAL,
                attempts INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        conn.commit()
        conn.close()

        store = app.InteractionStore(path)
        self.addCleanup(store.close)
        record, created, _ = store.create_interaction(
            "plane-controller",
            "legacy-request",
            "message",
            {"type": "text"},
            self.chat_id,
            1000.0,
            2000.0,
            callback_id="cb-migrated",
        )
        self.assertTrue(created)
        self.assertEqual(record["callback_id"], "cb-migrated")

    def test_grafana_webhook_rendering_is_concise_and_actionable(self):
        rendered = app.render_webhook(
            "/webhook/grafana",
            {
                "status": "firing",
                "title": "[FIRING:1] High CPU",
                "alerts": [{
                    "status": "firing",
                    "labels": {
                        "alertname": "HighCpu",
                        "severity": "warning",
                        "project": "tasks",
                        "env": "prod",
                    },
                    "annotations": {
                        "summary": "CPU usage above 90% for 5m",
                        "description": "node is hot",
                    },
                    "dashboardURL": "https://grafana.kosmosys.work/d/abc",
                }],
            },
        )
        text = rendered["text"]
        self.assertIn("HighCpu", text)
        self.assertIn("warning", text)
        self.assertIn("CPU usage above 90% for 5m", text)
        self.assertIn("project", text)
        self.assertIn("Abrir en Grafana", text)
        self.assertIn("https://grafana.kosmosys.work/d/abc", text)
        self.assertLess(len(text), 1500)

    def test_install_script_and_client_files_are_served(self):
        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}/install.sh", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            script = resp.read().decode("utf-8")
        self.assertIn("NOTIFY_API_TOKEN is required", script)
        self.assertIn("notify_provision", script)
        self.assertIn("/notify-api/v1/client/", script)

        with urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}/notify-api/v1/client/notify_client.py",
            timeout=5,
        ) as resp:
            self.assertEqual(resp.status, 200)
            client_src = resp.read().decode("utf-8")
        self.assertIn("class NotifyClient", client_src)

        with self.assertRaises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(
                f"http://127.0.0.1:{self.port}/notify-api/v1/client/../app.py",
                timeout=5,
            )
        self.assertEqual(caught.exception.code, 404)
        caught.exception.close()


if __name__ == "__main__":
    unittest.main()
