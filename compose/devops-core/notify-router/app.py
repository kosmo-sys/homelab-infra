#!/usr/bin/env python3
"""
notify-router: stateless webhook-to-Telegram router + read-only Plane CE lookup proxy for dev-agents.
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
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
SHARED_SECRET = os.environ.get("WEBHOOK_SHARED_SECRET", "").strip()
PORT = int(os.environ.get("PORT", "8085"))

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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Never follow redirects: urllib would resend X-Api-Key to the redirect target.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_PLANE_OPENER = urllib.request.build_opener(_NoRedirect)


def send_telegram(text: str) -> None:
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set")
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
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
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"Telegram API returned {resp.status}")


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

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/health":
            self._reply(200, {"status": "ok"})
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
            if route == "/webhook/test":
                msg = esc(data.get("message", "notify-router is live on devops-core"))
                send_telegram(f"🔔 <b>Homelab Test</b>\n{msg}")
            elif route == "/webhook/jenkins":
                send_telegram(format_jenkins(data))
            elif route == "/webhook/grafana":
                send_telegram(format_grafana(data))
            elif route == "/webhook/plane":
                send_telegram(format_plane(data))
            else:
                self._reply(404, {"error": "unknown route"})
                return
        except Exception as exc:
            self.log_message("ERROR sending notification: %s", exc)
            self._reply(502, {"error": str(exc)})
            return

        self._reply(200, {"ok": True, "route": route})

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
    print(f"[notify-router] listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
