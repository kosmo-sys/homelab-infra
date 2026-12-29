#!/usr/bin/env python3
"""
notify-router: webhook-to-Telegram router with a durable retry queue + read-only Plane CE lookup proxy.
Routes:
  GET  /health
  GET  /_ro/health
  GET  /_ro/workspaces/<ws>/issues/<IDENT>-<seq>/
  GET  /_ro/workspaces/<ws>/projects/<project_uuid>/issues/<issue_uuid>/comments/
  POST /internal/plane-key   (internal devops network only; delivers PLANE_API_KEY from Jenkins)
  POST /webhook/test
  POST /webhook/jenkins
  POST /webhook/grafana
  POST /webhook/plane
"""
import hmac
import html
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
SHARED_SECRET = os.environ.get("WEBHOOK_SHARED_SECRET", "").strip()
PORT = int(os.environ.get("PORT", "8085"))


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


QUEUE_DIR = os.environ.get("NOTIFY_QUEUE_DIR", "/var/lib/notify-router/queue").strip()
QUEUE_MAX = max(1, _env_int("NOTIFY_QUEUE_MAX", 1000))
RETRY_INITIAL_SECONDS = max(0.0, _env_float("NOTIFY_RETRY_INITIAL_SECONDS", 5.0))
RETRY_MAX_SECONDS = max(0.0, _env_float("NOTIFY_RETRY_MAX_SECONDS", 300.0))
TELEGRAM_API_BASE_URL = (
    os.environ.get("TELEGRAM_API_BASE_URL", "https://api.telegram.org").strip().rstrip("/")
    or "https://api.telegram.org"
)

PLANE_INTERNAL_URL = os.environ.get("PLANE_INTERNAL_URL", "http://plane-proxy:80").strip().rstrip("/")
PLANE_WORKSPACE = os.environ.get("PLANE_WORKSPACE", "homelab").strip()
PLANE_KEY_PATH = os.environ.get("PLANE_KEY_PATH", "/var/lib/notify-router/plane_api_key").strip()

# Only these exact shapes are proxied. The character classes exclude "/", ".", "%"
# and "?", so no request path can escape the intended Plane API route.
RO_ISSUE_RE = re.compile(r"^/_ro/workspaces/([a-z0-9-]{1,40})/issues/([A-Z0-9]{2,12}-[0-9]{1,8})/?$")
RO_COMMENTS_RE = re.compile(
    r"^/_ro/workspaces/([a-z0-9-]{1,40})/projects/"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/issues/"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/comments/?$"
)
PLANE_KEY_RE = re.compile(r"^[!-~]{16,200}$")

_key_lock = threading.Lock()


def _load_plane_key() -> str:
    env_key = os.environ.get("PLANE_API_KEY", "").strip()
    if env_key:
        return env_key
    try:
        with open(PLANE_KEY_PATH, "r", encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


PLANE_API_KEY = _load_plane_key()


def current_plane_key() -> str:
    with _key_lock:
        return PLANE_API_KEY


def store_plane_key(key: str) -> None:
    """Persist the key 0600 in the state volume, then activate it in memory."""
    global PLANE_API_KEY
    directory = os.path.dirname(PLANE_KEY_PATH) or "."
    tmp = PLANE_KEY_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, key.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, PLANE_KEY_PATH)
    with _key_lock:
        PLANE_API_KEY = key
    _ = directory


def _redact(text) -> str:
    value = str(text)
    for secret in (BOT_TOKEN, CHAT_ID, SHARED_SECRET, PLANE_API_KEY):
        if secret:
            value = value.replace(secret, "[redacted]")
    return value


def _log(message: str) -> None:
    sys.stdout.write(f"[notify-router] {message}\n")
    sys.stdout.flush()


class TelegramError(RuntimeError):
    def __init__(self, message: str, status=None, description=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.description = description
        self.retry_after = retry_after


def _parse_telegram_response(raw: bytes, default_description: str):
    description = default_description
    retry_after = None
    if not raw:
        return description, retry_after
    try:
        body = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        return description, retry_after
    if isinstance(body, dict):
        if body.get("description"):
            description = str(body["description"])
        params = body.get("parameters")
        if isinstance(params, dict):
            value = params.get("retry_after")
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                retry_after = value
            elif isinstance(value, str):
                try:
                    parsed = float(value)
                    if parsed > 0:
                        retry_after = parsed
                except ValueError:
                    pass
    return description, retry_after


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Never follow redirects: urllib would resend X-Api-Key to the redirect target.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_PLANE_OPENER = urllib.request.build_opener(_NoRedirect)


def send_telegram(text: str) -> None:
    if not BOT_TOKEN or not CHAT_ID:
        raise TelegramError("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set")
    url = f"{TELEGRAM_API_BASE_URL}/bot{BOT_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": CHAT_ID,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            status = resp.status
            raw = resp.read(65536)
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read(65536)
        except Exception:
            pass
        description, retry_after = _parse_telegram_response(
            raw, f"Telegram API returned HTTP {exc.code}"
        )
        description = _redact(description)
        raise TelegramError(
            f"Telegram HTTP {exc.code}: {description}",
            status=exc.code,
            description=description,
            retry_after=retry_after,
        ) from None
    except Exception as exc:
        description = _redact(f"{type(exc).__name__}: {exc}")
        raise TelegramError(
            f"Telegram request failed: {description}",
            status=0,
            description=description,
        ) from None

    body = None
    if raw:
        try:
            body = json.loads(raw.decode("utf-8", errors="replace"))
        except Exception:
            body = None
    if status >= 300 or (isinstance(body, dict) and body.get("ok") is False):
        description, retry_after = _parse_telegram_response(
            raw, f"Telegram API returned {status}"
        )
        description = _redact(description)
        raise TelegramError(
            f"Telegram HTTP {status}: {description}",
            status=status,
            description=description,
            retry_after=retry_after,
        )


def plane_get(path: str):
    key = current_plane_key()
    if not key:
        return 503, {"ok": False, "error": "PLANE_API_KEY not configured on devops-core"}
    req = urllib.request.Request(
        PLANE_INTERNAL_URL + path,
        headers={
            "X-Api-Key": key,
            "Accept": "application/json",
            "Host": "plane.kosmosys.work",
        },
        method="GET",
    )
    try:
        with _PLANE_OPENER.open(req, timeout=10) as resp:
            raw = resp.read(4 << 20).decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:
            return 502, {"error": "plane upstream redirect refused"}
        raw = exc.read(65536).decode("utf-8", errors="replace")
        try:
            body = json.loads(raw) if raw.strip() else {}
        except Exception:
            body = {"error": f"plane HTTP {exc.code}"}
        return exc.code, body
    except Exception:
        # Do not echo exception text: keep upstream details and headers out of responses.
        return 502, {"error": "plane upstream error"}


def esc(val) -> str:
    return html.escape(str(val if val is not None else ""))


def format_jenkins(data: dict) -> str:
    job = esc(data.get("job", data.get("name", "jenkins-job")))
    status = esc(data.get("status", "INFO")).upper()
    url = esc(data.get("url", "https://jenkins.kosmosys.work"))
    msg = esc(data.get("message", ""))
    icon = {"SUCCESS": "✅", "FAILURE": "🚨", "APPROVAL": "⏳", "UNSTABLE": "⚠️"}.get(status, "🔔")
    lines = [f"{icon} <b>Jenkins · {status}</b>", f"Job: <code>{job}</code>"]
    if msg:
        lines.append(msg)
    lines.append(f'<a href="{url}">Open in Jenkins</a>')
    return "\n".join(lines)


def format_grafana(data: dict) -> str:
    status = esc(data.get("status", "firing")).upper()
    icon = "🚨" if status == "FIRING" else "✅"
    alerts = data.get("alerts") or []
    lines = [f"{icon} <b>Grafana · {status}</b>"]
    if not alerts:
        lines.append(esc(data.get("message", data.get("title", "Alert notification"))))
    for a in alerts[:5]:
        labels = a.get("labels") or {}
        ann = a.get("annotations") or {}
        name = esc(labels.get("alertname", "Alert"))
        summary = esc(ann.get("summary", ann.get("description", "")))
        lines.append(f"• <b>{name}</b>{(': ' + summary) if summary else ''}")
    lines.append('<a href="https://grafana.kosmosys.work">Open Grafana</a>')
    return "\n".join(lines)


def format_plane(data: dict) -> str:
    event = esc(data.get("event", "issue"))
    action = esc(data.get("action", "updated"))
    payload = data.get("data") or {}
    title = esc(payload.get("name", payload.get("title", "Plane item")))
    lines = [
        f"📋 <b>Plane · {event} {action}</b>",
        title,
        '<a href="https://plane.kosmosys.work">Open Plane</a>',
    ]
    return "\n".join(lines)


def render_message(route: str, data: dict):
    if route == "/webhook/test":
        msg = esc(data.get("message", "notify-router is live on devops-core"))
        return f"🔔 <b>Homelab Test</b>\n{msg}"
    if route == "/webhook/jenkins":
        return format_jenkins(data)
    if route == "/webhook/grafana":
        return format_grafana(data)
    if route == "/webhook/plane":
        return format_plane(data)
    return None


class QueueFull(Exception):
    pass


class QueueCorrupt(Exception):
    pass


class MessageQueue:
    def __init__(self, directory: str, max_messages: int = 1000):
        self.directory = directory
        self.corrupt_directory = os.path.join(directory, "corrupt")
        self.max_messages = max(1, int(max_messages))
        self._lock = threading.Lock()
        self._last_ns = 0
        self._ensure_dir(self.directory)
        self._ensure_dir(self.corrupt_directory)

    @staticmethod
    def _ensure_dir(path: str) -> None:
        os.makedirs(path, exist_ok=True)
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass

    def _fsync_dir(self) -> None:
        try:
            fd = os.open(self.directory, os.O_RDONLY)
        except OSError:
            return
        try:
            os.fsync(fd)
        except OSError:
            pass
        finally:
            os.close(fd)

    def _atomic_write(self, path: str, payload: dict, mode: int = 0o600) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        tmp = os.path.join(
            self.directory,
            f".{os.path.basename(path)}.{uuid.uuid4().hex}.tmp",
        )
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        try:
            os.write(fd, raw)
            os.fsync(fd)
        except Exception:
            try:
                os.close(fd)
            finally:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
            raise
        os.close(fd)
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, path)
        self._fsync_dir()

    def pending_paths(self):
        try:
            names = os.listdir(self.directory)
        except OSError:
            return []
        files = []
        for name in names:
            if not name.endswith(".json") or name.startswith("."):
                continue
            if os.path.isfile(os.path.join(self.directory, name)):
                files.append(name)
        files.sort()
        return [os.path.join(self.directory, name) for name in files]

    def depth(self) -> int:
        return len(self.pending_paths())

    def stats(self, now=None):
        if now is None:
            now = time.time()
        paths = self.pending_paths()
        if not paths:
            return 0, 0.0
        oldest_ns = None
        for path in paths:
            prefix = os.path.basename(path).split("-", 1)[0]
            try:
                ns = int(prefix)
            except ValueError:
                continue
            if oldest_ns is None or ns < oldest_ns:
                oldest_ns = ns
        if oldest_ns is None:
            return len(paths), 0.0
        age = float(now) - (oldest_ns / 1_000_000_000)
        return len(paths), max(0.0, age)

    def enqueue(self, route: str, text: str, created_at=None) -> dict:
        now = time.time() if created_at is None else float(created_at)
        with self._lock:
            if len(self.pending_paths()) >= self.max_messages:
                raise QueueFull("queue is full")
            if created_at is None:
                ns = time.time_ns()
            else:
                ns = int(now * 1_000_000_000)
            if ns <= self._last_ns:
                ns = self._last_ns + 1
            self._last_ns = ns
            msg_id = uuid.uuid4().hex
            path = os.path.join(self.directory, f"{ns:020d}-{msg_id}.json")
            while os.path.exists(path):
                ns += 1
                self._last_ns = ns
                path = os.path.join(self.directory, f"{ns:020d}-{msg_id}.json")
            payload = {
                "id": msg_id,
                "created_at": now,
                "route": route,
                "text": text,
                "attempts": 0,
                "next_attempt_at": now,
            }
            self._atomic_write(path, payload)
            return payload

    def read(self, path: str) -> dict:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise QueueCorrupt(f"invalid JSON: {exc}")
        if not isinstance(data, dict):
            raise QueueCorrupt("not a JSON object")
        if not isinstance(data.get("id"), str) or not data.get("id"):
            raise QueueCorrupt("missing id")
        if not isinstance(data.get("route"), str):
            raise QueueCorrupt("missing route")
        if not isinstance(data.get("text"), str):
            raise QueueCorrupt("missing text")
        for key in ("created_at", "next_attempt_at"):
            value = data.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                raise QueueCorrupt(f"invalid {key}")
        attempts = data.get("attempts")
        if not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 0:
            raise QueueCorrupt("invalid attempts")
        if "last_error" in data and data["last_error"] is not None and not isinstance(data["last_error"], str):
            raise QueueCorrupt("invalid last_error")
        return data

    def update(self, path: str, payload: dict) -> None:
        self._atomic_write(path, payload)

    def delete(self, path: str) -> bool:
        with self._lock:
            try:
                os.remove(path)
            except FileNotFoundError:
                return False
            self._fsync_dir()
            return True

    def quarantine(self, path: str) -> str:
        self._ensure_dir(self.corrupt_directory)
        name = os.path.basename(path)
        dest = os.path.join(self.corrupt_directory, name)
        if os.path.exists(dest):
            dest = os.path.join(
                self.corrupt_directory,
                f"{name}.{uuid.uuid4().hex}.corrupt",
            )
        os.replace(path, dest)
        self._fsync_dir()
        return dest


class RetryWorker:
    def __init__(
        self,
        queue: MessageQueue,
        sender=None,
        clock=None,
        initial_delay=None,
        max_delay=None,
    ):
        self.queue = queue
        self.sender = sender
        self.clock = clock or time.time
        self.initial_delay = (
            RETRY_INITIAL_SECONDS if initial_delay is None else float(initial_delay)
        )
        self.max_delay = RETRY_MAX_SECONDS if max_delay is None else float(max_delay)
        self._state_lock = threading.Lock()
        self.last_success_at = None
        self.last_error = None
        self._thread = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._last_delay = 0.0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        pending = self.queue.depth()
        self._thread = threading.Thread(
            target=self._run,
            name="notify-worker",
            daemon=True,
        )
        self._thread.start()
        _log(f"worker started pending={pending}")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        self._wake.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def wake(self) -> None:
        self._wake.set()

    def is_alive(self) -> bool:
        return bool(self._thread is not None and self._thread.is_alive())

    def snapshot(self):
        with self._state_lock:
            return self.last_success_at, self.last_error

    def _record_success(self, now: float) -> None:
        with self._state_lock:
            self.last_success_at = now
            self.last_error = None

    def _record_error(self, error_text: str) -> None:
        with self._state_lock:
            self.last_error = error_text

    def _backoff_delay(self, attempts: int, retry_after=None) -> float:
        exponent = max(0, min(attempts - 1, 60))
        delay = self.initial_delay * (2 ** exponent)
        if delay > self.max_delay:
            delay = self.max_delay
        if delay < 0:
            delay = 0.0
        if retry_after is not None:
            try:
                retry_value = float(retry_after)
            except (TypeError, ValueError):
                retry_value = None
            if retry_value is not None and retry_value > delay:
                delay = retry_value
        return delay

    @staticmethod
    def _error_text(exc: Exception) -> str:
        status = getattr(exc, "status", None)
        description = getattr(exc, "description", None)
        if isinstance(exc, TelegramError) or status is not None or description is not None:
            parts = []
            if status is not None:
                parts.append(f"status={status}")
            if description:
                parts.append(f"description={description}")
            if not parts:
                parts.append(str(exc))
            text = "TelegramError: " + " ".join(parts)
        else:
            text = f"{type(exc).__name__}: {exc}"
        return _redact(text)[:500]

    def process_one(self, now=None) -> str:
        if now is None:
            now = self.clock()
        now_f = float(now)

        while True:
            paths = self.queue.pending_paths()
            if not paths:
                self._last_delay = 0.0
                return "empty"
            path = paths[0]
            try:
                msg = self.queue.read(path)
            except QueueCorrupt as exc:
                reason = _redact(str(exc))[:200]
                try:
                    dest = self.queue.quarantine(path)
                    _log(
                        "quarantined corrupt queue file "
                        f"{os.path.basename(path)} -> {os.path.basename(dest)}: {reason}"
                    )
                except OSError as move_exc:
                    _log(
                        "failed to quarantine corrupt queue file "
                        f"{os.path.basename(path)}: {type(move_exc).__name__}"
                    )
                    self._last_delay = 1.0
                    return "error"
                continue
            break

        msg_id = msg.get("id", "")
        route = msg.get("route", "")
        try:
            next_attempt_at = float(msg.get("next_attempt_at", 0))
        except (TypeError, ValueError):
            next_attempt_at = 0.0
        if next_attempt_at > now_f:
            self._last_delay = next_attempt_at - now_f
            return "not_due"

        sender = self.sender if self.sender is not None else send_telegram
        try:
            sender(msg["text"])
        except Exception as exc:
            attempts = int(msg.get("attempts", 0)) + 1
            status = getattr(exc, "status", None)
            retry_after = getattr(exc, "retry_after", None) if status == 429 else None
            delay = self._backoff_delay(attempts, retry_after)
            error_text = self._error_text(exc)
            updated = dict(msg)
            updated["attempts"] = attempts
            updated["next_attempt_at"] = now_f + delay
            updated["last_error"] = error_text
            try:
                self.queue.update(path, updated)
            except OSError as write_exc:
                _log(
                    f"failed to persist retry state id={msg_id}: "
                    f"{type(write_exc).__name__}"
                )
            self._record_error(error_text)
            self._last_delay = delay
            _log(
                f"delivery failed id={msg_id} route={route} attempt={attempts} "
                f"next_retry_in={delay:g}s error={error_text}"
            )
            return "failed"

        try:
            self.queue.delete(path)
        except OSError as exc:
            _log(
                f"failed to delete delivered queue file id={msg_id}: "
                f"{type(exc).__name__}"
            )
        self._record_success(now_f)
        _log(
            f"delivered id={msg_id} route={route} "
            f"text_len={len(msg.get('text', ''))} attempt={int(msg.get('attempts', 0)) + 1}"
        )
        return "sent"

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                result = self.process_one()
            except Exception as exc:
                _log(
                    "worker loop error: "
                    + _redact(f"{type(exc).__name__}: {exc}")[:200]
                )
                result = "error"
                self._last_delay = 1.0
            if self._stop.is_set():
                break
            if result == "sent":
                continue
            if result == "empty":
                wait = 1.0
            elif result in ("failed", "not_due"):
                wait = self._last_delay
                if wait < 0.05:
                    wait = 0.05
            else:
                wait = self._last_delay if self._last_delay > 0 else 1.0
            self._wake.wait(wait)
            self._wake.clear()


QUEUE = None
WORKER = None
_init_lock = threading.RLock()


def get_queue() -> MessageQueue:
    global QUEUE
    if QUEUE is None:
        with _init_lock:
            if QUEUE is None:
                QUEUE = MessageQueue(QUEUE_DIR, QUEUE_MAX)
    return QUEUE


def get_worker() -> RetryWorker:
    global WORKER
    if WORKER is None:
        with _init_lock:
            if WORKER is None:
                WORKER = RetryWorker(get_queue())
    return WORKER


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stdout.write(f"[notify-router] {self.address_string()} - {fmt % args}\n")
        sys.stdout.flush()

    def _reply(self, code: int, body):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self, parsed) -> bool:
        if not SHARED_SECRET:
            return True
        qs = urllib.parse.parse_qs(parsed.query)
        token = self.headers.get("X-Webhook-Token") or (qs.get("token", [""])[0])
        return hmac.compare_digest(token or "", SHARED_SECRET)

    def _header_authorized(self) -> bool:
        # Header only (never a query string, which proxies may log). Fails closed if unset.
        if not SHARED_SECRET:
            return False
        token = self.headers.get("X-Webhook-Token") or ""
        return hmac.compare_digest(token.encode("utf-8"), SHARED_SECRET.encode("utf-8"))

    def _reject_ro_write(self) -> bool:
        path = urllib.parse.urlparse(self.path).path
        if path.startswith("/_ro/") or path == "/_ro":
            self._reply(405, {"error": "read-only endpoint"})
            return True
        return False

    def _health(self):
        try:
            q = get_queue()
            w = get_worker()
            depth, oldest = q.stats(now=w.clock())
            last_success_at, last_error = w.snapshot()
            body = {
                "status": "ok",
                "queue_depth": depth,
                "queue_oldest_age_seconds": round(float(oldest), 3),
                "last_success_at": last_success_at,
                "last_error": _redact(last_error) if last_error else None,
                "worker_alive": w.is_alive(),
            }
        except Exception as exc:
            body = {
                "status": "ok",
                "queue_depth": 0,
                "queue_oldest_age_seconds": 0.0,
                "last_success_at": None,
                "last_error": _redact(type(exc).__name__),
                "worker_alive": False,
            }
        self._reply(200, body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/health":
            self._health()
            return

        if path == "/_ro/health":
            ws_q = urllib.parse.quote(PLANE_WORKSPACE, safe="")
            st, body = plane_get(f"/api/v1/workspaces/{ws_q}/projects/")
            if st == 200:
                self._reply(200, {"ok": True, "workspace": PLANE_WORKSPACE})
            else:
                self._reply(st if st >= 400 else 502, {"ok": False, "error": f"plane HTTP {st}"})
            return

        m = RO_ISSUE_RE.fullmatch(path)
        if m:
            ws, ident = m.group(1), m.group(2)
            if ws != PLANE_WORKSPACE:
                self._reply(403, {"error": "workspace not allowed"})
                return
            st, body = plane_get(f"/api/v1/workspaces/{ws}/issues/{ident}/")
            if st == 200 and isinstance(body, dict):
                self._reply(200, {
                    "id": body.get("id", ""),
                    "project": body.get("project", ""),
                    "sequence_id": body.get("sequence_id"),
                    "name": body.get("name", ""),
                })
            else:
                self._reply(st if st >= 400 else 502, {"error": f"plane HTTP {st}"})
            return

        m = RO_COMMENTS_RE.fullmatch(path)
        if m:
            ws, proj_id, issue_id = m.group(1), m.group(2), m.group(3)
            if ws != PLANE_WORKSPACE:
                self._reply(403, {"error": "workspace not allowed"})
                return
            st, body = plane_get(f"/api/v1/workspaces/{ws}/projects/{proj_id}/issues/{issue_id}/comments/")
            if st == 200:
                self._reply(200, body)
            else:
                self._reply(st if st >= 400 else 502, {"error": f"plane HTTP {st}"})
            return

        self._reply(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/_ro/"):
            self._reply(405, {"error": "read-only endpoint"})
            return

        if parsed.path == "/internal/plane-key":
            self._deliver_plane_key()
            return

        if not self._authorized(parsed):
            self._reply(401, {"error": "unauthorized"})
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(min(length, 262144)) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            data = {"message": raw.decode("utf-8", errors="replace")}

        route = parsed.path
        try:
            text = render_message(route, data)
        except Exception as exc:
            self.log_message("ERROR rendering notification: %s", _redact(exc))
            self._reply(400, {"error": "invalid payload"})
            return
        if text is None:
            self._reply(404, {"error": "unknown route"})
            return
        text = text[:4000]

        try:
            queue = get_queue()
            entry = queue.enqueue(route, text)
        except QueueFull:
            self.log_message("ERROR queue full route=%s", route)
            self._reply(503, {"ok": False, "error": "queue full"})
            return
        except Exception as exc:
            self.log_message(
                "ERROR enqueue failed route=%s error=%s",
                route,
                _redact(f"{type(exc).__name__}: {exc}")[:200],
            )
            self._reply(503, {"ok": False, "error": "queue unavailable"})
            return

        try:
            get_worker().wake()
        except Exception:
            pass
        self.log_message(
            "enqueued id=%s route=%s text_len=%d",
            entry["id"],
            route,
            len(text),
        )
        self._reply(200, {
            "ok": True,
            "route": route,
            "queued": True,
            "id": entry["id"],
        })

    def _deliver_plane_key(self):
        if not self._header_authorized():
            self._reply(401, {"error": "unauthorized"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0 or length > 4096:
            self._reply(400, {"error": "invalid body"})
            return
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            key = str(data.get("plane_api_key", "")).strip() if isinstance(data, dict) else ""
        except Exception:
            key = ""
        if not PLANE_KEY_RE.fullmatch(key):
            self._reply(400, {"error": "invalid plane_api_key"})
            return
        try:
            store_plane_key(key)
        except OSError:
            self._reply(500, {"error": "could not persist plane key"})
            return
        self.log_message("plane read-only key updated")
        self._reply(200, {"ok": True, "plane_key_configured": True})

    def do_PUT(self):
        if not self._reject_ro_write():
            self._reply(405, {"error": "method not allowed"})

    def do_PATCH(self):
        self.do_PUT()

    def do_DELETE(self):
        self.do_PUT()

    def do_HEAD(self):
        if not self._reject_ro_write():
            self._reply(405, {"error": "method not allowed"})


if __name__ == "__main__":
    _queue = get_queue()
    _worker = get_worker()
    _worker.start()
    print(f"[notify-router] listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
