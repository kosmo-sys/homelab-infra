#!/usr/bin/env python3
"""
notify-router: stateless webhook-to-Telegram router for devops-core.
Routes:
  GET  /health
  POST /webhook/test
  POST /webhook/jenkins
  POST /webhook/grafana
  POST /webhook/plane
"""
import hmac
import html
import json
import os
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
SHARED_SECRET = os.environ.get("WEBHOOK_SHARED_SECRET", "").strip()
PORT = int(os.environ.get("PORT", "8085"))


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

    def _reply(self, code: int, body: dict):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self, parsed) -> bool:
        if not SHARED_SECRET:
            return True
        qs = urllib.parse.parse_qs(parsed.query)
        token = self.headers.get("X-Webhook-Token") or (qs.get("token", [""])[0])
        return hmac.compare_digest(token or "", SHARED_SECRET)

    def do_GET(self):
        if self.path == "/health":
            self._reply(200, {"status": "ok"})
            return
        self._reply(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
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


if __name__ == "__main__":
    print(f"[notify-router] listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()