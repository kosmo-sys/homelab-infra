#!/usr/bin/env python3
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import app


class QuietHandler(app.Handler):
    def log_message(self, fmt, *args):
        pass


class FakeTelegramHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        self.server.received.append((self.path, json.loads(raw.decode("utf-8"))))
        if self.server.mode == "429":
            payload = {
                "ok": False,
                "error_code": 429,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 17},
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(429)
        else:
            body = json.dumps({"ok": True, "result": {}}).encode("utf-8")
            self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class NotifyRouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue_dir = os.path.join(self.tmp.name, "queue")
        self.queue = app.MessageQueue(self.queue_dir, max_messages=1000)
        self.sent = []
        self.worker = app.RetryWorker(
            self.queue,
            sender=lambda text: self.sent.append(text),
            clock=lambda: 1000.0,
            initial_delay=5,
            max_delay=300,
        )
        self.secret = "test-webhook-shared-secret"
        self.bot_token = "test-bot-token-secret"
        self.chat_id = "test-chat-id-secret"

        names = (
            "SHARED_SECRET",
            "BOT_TOKEN",
            "CHAT_ID",
            "QUEUE",
            "WORKER",
            "PLANE_WORKSPACE",
            "PLANE_KEY_PATH",
            "PLANE_API_KEY",
            "TELEGRAM_API_BASE_URL",
        )
        self._saved = {name: getattr(app, name) for name in names}
        self.addCleanup(self._restore_globals)

        app.SHARED_SECRET = self.secret
        app.BOT_TOKEN = self.bot_token
        app.CHAT_ID = self.chat_id
        app.QUEUE = self.queue
        app.WORKER = self.worker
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
        status, body = self.http_request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "ok")
        self.assertEqual(body["queue_depth"], 1)
        self.assertAlmostEqual(body["queue_oldest_age_seconds"], 10.0, places=2)
        self.assertIsNone(body["last_success_at"])
        self.assertFalse(body["worker_alive"])
        self.assertIn("[redacted]", body["last_error"])
        raw = json.dumps(body)
        self.assertNotIn(self.bot_token, raw)
        self.assertNotIn(self.chat_id, raw)
        self.assertNotIn(self.secret, raw)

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
        app.BOT_TOKEN = "tok123"
        app.CHAT_ID = "chat456"

        app.send_telegram("hello <b>world</b>")
        self.assertEqual(len(fake.received), 1)
        path, payload = fake.received[0]
        self.assertEqual(path, "/bottok123/sendMessage")
        self.assertEqual(payload["chat_id"], "chat456")
        self.assertEqual(payload["text"], "hello <b>world</b>")
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertTrue(payload["disable_web_page_preview"])

        fake.mode = "429"
        with self.assertRaises(app.TelegramError) as ctx:
            app.send_telegram("rate limited")
        exc = ctx.exception
        self.assertEqual(exc.status, 429)
        self.assertEqual(exc.retry_after, 17)
        self.assertIn("Too Many Requests", exc.description)
        self.assertNotIn("tok123", str(exc))
        self.assertNotIn("chat456", str(exc))


if __name__ == "__main__":
    unittest.main()
