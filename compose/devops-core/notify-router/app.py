#!/usr/bin/env python3
"""
notify-router: webhook-to-Telegram router with a durable retry queue, Telegram
inline buttons / approval callbacks, generic interaction/response API, and
read-only Plane CE lookup proxy. Secrets come from Infisical in memory only.
Routes:
  GET  /health
  GET  /_ro/health
  GET  /_ro/workspaces/<ws>/issues/<IDENT>-<seq>/
  GET  /_ro/workspaces/<ws>/projects/<project_uuid>/issues/<issue_uuid>/comments/
  POST /internal/plane-key      (internal devops network only; delivers PLANE_API_KEY from Jenkins)
  POST /plane-broker/v1/ci-alert/comment  (policy-controlled Plane comments for agents/CI-Fast)
  POST /plane-broker/v1/tickets/ensure    (agent ticket lookup/create in the project's Plane project)
  POST /plane-broker/v1/tickets/start     (agent ticket claim: unstarted -> In Progress)
  GET  /plane-broker/v1/bootstrap/<queue_id> (devtools create-project status from Jenkins)
  GET  /notify-api/v1/interactions
  GET  /notify-api/v1/interactions/<request_id>
  GET  /notify-api/v1/events
  GET  /notify-api/v1/responses/next
  POST /notify-api/v1/clients/register
  POST /notify-api/v1/interactions
  POST /notify-api/v1/interactions/<request_id>/cancel
  POST /notify-api/v1/responses/<response_id>/ack
  POST /notify-api/v1/responses/<response_id>/nack
  POST /webhook/test
  POST /webhook/jenkins
  POST /webhook/grafana
  POST /webhook/plane
"""
import base64
import hmac
import html
import http.cookiejar
import inspect
import json
import os
import queue
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from interaction_store import InteractionConflict, InteractionStore
from notify_secrets import SecretManager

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

STATE_DIR = os.environ.get("NOTIFY_STATE_DIR", "/var/lib/notify-router").strip() or "/var/lib/notify-router"
ACTIONS_DIR = os.environ.get("NOTIFY_ACTIONS_DIR", os.path.join(STATE_DIR, "actions")).strip()
INTERACTIONS_DB = os.environ.get(
    "NOTIFY_INTERACTIONS_DB", os.path.join(STATE_DIR, "interactions.db")
).strip()
TELEGRAM_OFFSET_PATH = os.environ.get(
    "TELEGRAM_OFFSET_PATH", os.path.join(STATE_DIR, "telegram_offset")
).strip()
JENKINS_INTERNAL_URL = (
    os.environ.get("JENKINS_INTERNAL_URL", "http://jenkins:8080").strip().rstrip("/")
    or "http://jenkins:8080"
)
ALLOWED_URL_HOSTS = tuple(
    host.strip().lower()
    for host in os.environ.get(
        "NOTIFY_ALLOWED_URL_HOSTS",
        "jenkins.kosmosys.work,grafana.kosmosys.work,plane.kosmosys.work",
    ).split(",")
    if host.strip()
)
ACTION_TTL_SECONDS = max(60, _env_int("NOTIFY_ACTION_TTL_SECONDS", 172800))
TELEGRAM_POLL_TIMEOUT = max(0, _env_int("TELEGRAM_POLL_TIMEOUT_SECONDS", 25))
TELEGRAM_POLLING_ENABLED = os.environ.get("TELEGRAM_POLLING_ENABLED", "1").strip().lower() not in (
    "0",
    "false",
    "no",
    "off",
)

SECRETS = None
INTERACTIONS = None
ACTIONS = None
POLLER = None
HUB = None

# Only these exact shapes are proxied. The character classes exclude "/", ".", "%"
# and "?", so no request path can escape the intended Plane API route.
RO_ISSUE_RE = re.compile(r"^/_ro/workspaces/([a-z0-9-]{1,40})/issues/([A-Z0-9]{2,12}-[0-9]{1,8})/?$")
RO_COMMENTS_RE = re.compile(
    r"^/_ro/workspaces/([a-z0-9-]{1,40})/projects/"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/issues/"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})/comments/?$"
)
PLANE_KEY_RE = re.compile(r"^[!-~]{16,200}$")
PLANE_REF_RE = re.compile(r"^[A-Z0-9]{2,12}-[0-9]{1,8}$")
PLANE_BROKER_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9_.:@/-]{1,180}$")
PLANE_BROKER_AGENT_RE = re.compile(r"^[A-Za-z0-9_.@/-]{1,80}$")
PLANE_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
PLANE_BROKER_COMMENT_PATH = "/plane-broker/v1/ci-alert/comment"
PLANE_BROKER_PATH = PLANE_BROKER_COMMENT_PATH
PLANE_BROKER_TICKET_ENSURE_PATH = "/plane-broker/v1/tickets/ensure"
PLANE_BROKER_TICKET_START_PATH = "/plane-broker/v1/tickets/start"
BOOTSTRAP_STATUS_RE = re.compile(r"^/plane-broker/v1/bootstrap/([0-9]{1,12})/?$")
BOOTSTRAP_JOB_NAME = "infra-scaffold"
PLANE_TICKET_TITLE_MAX = 200
PLANE_TICKET_DESCRIPTION_MAX = 2000
PLANE_BROKER_TICKET_LOCK = threading.Lock()
PLANE_BROKER_EVENTS = {
    "claimed": "agent",
    "released": "agent",
    "fix_released": "agent",
    "failed": "ci",
    "updated": "ci",
    "green": "ci",
}
INSTALL_SCRIPT_PATH = os.path.join(os.path.dirname(__file__), "install-client.sh")
CLIENT_FILES = {
    "notify_client.py": "notify_client.py",
    "notify_agent.py": "notify_agent.py",
    "notify_config.py": "notify_config.py",
    "notify_provision.py": "notify_provision.py",
}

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


def _secret_values():
    values = [PLANE_API_KEY]
    if SECRETS is not None:
        try:
            values.extend(SECRETS.values())
        except Exception:
            pass
    for env_name in ("INFISICAL_CLIENT_SECRET",):
        value = os.environ.get(env_name, "").strip()
        if value:
            values.append(value)
    return values


def secret_value(key: str, default: str = "") -> str:
    if SECRETS is not None:
        value = SECRETS.get(key, default)
        if value:
            return value
    return default


def _redact(text) -> str:
    value = str(text)
    for secret in _secret_values():
        if secret:
            value = value.replace(secret, "[redacted]")
    return value


def _log(message: str) -> None:
    sys.stdout.write(f"[notify-router] {message}\n")
    sys.stdout.flush()


def _ensure_private_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _fsync_directory(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_bytes(directory: str, path: str, raw: bytes, mode: int = 0o600) -> None:
    _ensure_private_dir(directory)
    tmp = os.path.join(
        directory,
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
    _fsync_directory(directory)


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


def telegram_api_call(method: str, payload: dict, timeout: float = 10):
    bot_token = secret_value("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        raise TelegramError("TELEGRAM_BOT_TOKEN not configured")
    url = f"{TELEGRAM_API_BASE_URL}/bot{bot_token}/{method}"
    body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read(1 << 20)
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read(65536)
        except Exception:
            pass
        try:
            exc.close()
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
    if isinstance(body, dict):
        return body.get("result")
    return None


def send_telegram(text: str, reply_markup=None):
    bot_token = secret_value("TELEGRAM_BOT_TOKEN")
    chat_id = secret_value("TELEGRAM_CHAT_ID")
    if not bot_token or not chat_id:
        raise TelegramError("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not configured")
    payload = {
        "chat_id": chat_id,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    result = telegram_api_call("sendMessage", payload, timeout=10)
    if isinstance(result, dict):
        message_id = result.get("message_id")
        if isinstance(message_id, int) and not isinstance(message_id, bool):
            return message_id
    return None


def plane_request(method: str, path: str, payload=None):
    key = current_plane_key()
    if not key:
        return 503, {"ok": False, "error": "PLANE_API_KEY not configured on devops-core"}
    headers = {
        "X-Api-Key": key,
        "Accept": "application/json",
        "Host": "plane.kosmosys.work",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        PLANE_INTERNAL_URL + path,
        data=data,
        headers=headers,
        method=method,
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


def plane_get(path: str):
    return plane_request("GET", path)


def _broker_clean_text(value, limit: int = 300) -> str:
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    if len(text) > limit:
        text = text[: max(0, limit - 3)].rstrip() + "..."
    return text


def _broker_safe_url(value, hosts=None) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return ""
    allowed = tuple(hosts) if hosts is not None else tuple(ALLOWED_URL_HOSTS)
    if allowed and parsed.hostname and parsed.hostname.lower() not in allowed:
        return ""
    return url


def _broker_refs(data: dict):
    raw = data.get("plane_refs")
    if isinstance(raw, str):
        raw = re.split(r"[,\s]+", raw.strip())
    if not isinstance(raw, list):
        raise ValueError("plane_refs must be a list")
    refs = []
    seen = set()
    for item in raw:
        ref = str(item or "").strip().upper()
        if not PLANE_REF_RE.fullmatch(ref):
            raise ValueError("invalid plane_ref")
        if ref not in seen:
            seen.add(ref)
            refs.append(ref)
    if not refs:
        raise ValueError("at least one plane_ref is required")
    if len(refs) > 10:
        raise ValueError("too many plane_refs")
    return refs


def _format_plane_broker_comment(event: str, data: dict, role: str):
    refs = _broker_refs(data)
    event_id = str(data.get("event_id") or "").strip()
    if not PLANE_BROKER_EVENT_ID_RE.fullmatch(event_id):
        raise ValueError("invalid event_id")
    expected_role = PLANE_BROKER_EVENTS.get(event)
    if expected_role is None:
        raise ValueError("invalid event")
    if role != expected_role:
        raise PermissionError("event not allowed for token role")

    agent = _broker_clean_text(data.get("agent") or data.get("agent_id") or "agent", 80)
    if not PLANE_BROKER_AGENT_RE.fullmatch(agent):
        raise ValueError("invalid agent")

    iid_raw = data.get("gitlab_issue_iid")
    iid = None
    if iid_raw not in (None, ""):
        if isinstance(iid_raw, bool):
            raise ValueError("invalid gitlab_issue_iid")
        try:
            iid = int(iid_raw)
        except (TypeError, ValueError):
            raise ValueError("invalid gitlab_issue_iid")
        if iid <= 0 or iid > 100000000:
            raise ValueError("invalid gitlab_issue_iid")
    if event in ("claimed", "fix_released", "failed", "updated", "green") and iid is None:
        raise ValueError("gitlab_issue_iid is required")

    branch = _broker_clean_text(data.get("branch"), 120)
    commit = _broker_clean_text(data.get("commit"), 80)
    stage = _broker_clean_text(data.get("stage"), 120)
    ttl = _broker_clean_text(data.get("ttl"), 40)
    title = _broker_clean_text(data.get("gitlab_issue_title"), 200)
    build_number = _broker_clean_text(data.get("build_number"), 24)
    issue_url = _broker_safe_url(data.get("gitlab_issue_url"), ("gitlab.kosmosys.work",))
    build_url = _broker_safe_url(data.get("build_url"), ALLOWED_URL_HOSTS)

    marker = f"plane-broker:{event_id}"
    if event == "claimed":
        head = f"[agent:{agent}] Reclamo alerta CI-Fast #{iid}"
    elif event == "released":
        head = f"[agent:{agent}] Release mergeado a {branch or 'la rama'}"
    elif event == "fix_released":
        head = f"[agent:{agent}] Fix liberado para alerta CI-Fast #{iid}"
    elif event == "failed":
        head = f"[ci-fast] CI-Fast fallo en {branch or 'la rama'}"
    elif event == "updated":
        head = f"[ci-fast] CI-Fast volvio a fallar en {branch or 'la rama'}"
    else:
        head = f"[ci-fast] CI-Fast verde en {branch or 'la rama'}; alerta #{iid} cerrada"

    parts = [f"<p><strong>{esc(head)}</strong></p>"]
    details = []

    def add(label: str, value: str):
        if value:
            details.append(f"<strong>{esc(label)}:</strong> {esc(value)}")

    def add_html(label: str, html_value: str):
        if html_value:
            details.append(f"<strong>{esc(label)}:</strong> {html_value}")

    if iid is not None:
        alert_html = f"#{iid}"
        if issue_url:
            alert_html = f'<a href="{esc(issue_url)}">#{iid}</a>'
        if title:
            alert_html += f" - {esc(title)}"
        add_html("Alerta GitLab", alert_html)
    add("Rama", branch)
    add("Commit", commit)
    if event in ("failed", "updated"):
        add("Etapa", stage)
    if build_number or build_url:
        build_html = esc(build_number or "build")
        if build_url:
            build_html = f'<a href="{esc(build_url)}">{build_html}</a>'
        add_html("Build Jenkins", build_html)
    if event == "claimed":
        add("Agente", agent)
        add("TTL", ttl)
    if event == "released":
        add("Agente", agent)
        add("CI-Fast", "pendiente")
    if event == "fix_released":
        add("Agente", agent)
        add("CI-Fast", "pendiente")
    if event == "green":
        add("Resultado", "alerta cerrada")

    for line in details:
        parts.append(f"<p>{line}</p>")
    parts.append(f"<p><sub>{esc(marker)}</sub></p>")
    return refs, marker, "".join(parts)


def _plane_broker_post_comments(event: str, data: dict, role: str):
    refs, marker, html_doc = _format_plane_broker_comment(event, data, role)
    ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
    posted, duplicates, errors = [], [], []
    for ref in refs:
        st, issue = plane_request("GET", f"/api/v1/workspaces/{ws}/issues/{ref}/")
        if st != 200 or not isinstance(issue, dict):
            errors.append({"plane_ref": ref, "error": f"plane resolve HTTP {st}"})
            continue
        issue_id = str(issue.get("id") or "").strip()
        project_id = str(issue.get("project") or "").strip()
        if not issue_id or not project_id:
            errors.append({"plane_ref": ref, "error": "plane issue missing id/project"})
            continue
        issue_q = urllib.parse.quote(issue_id, safe="")
        project_q = urllib.parse.quote(project_id, safe="")
        base = f"/api/v1/workspaces/{ws}/projects/{project_q}"

        duplicate = False
        comments_ok = False
        comment_status = None
        for resource in ("work-items", "issues"):
            st, body = plane_request("GET", f"{base}/{resource}/{issue_q}/comments/")
            if st == 200:
                comments_ok = True
                if marker in json.dumps(body, ensure_ascii=False):
                    duplicate = True
                break
            comment_status = st
        if duplicate:
            duplicates.append({"plane_ref": ref, "issue_id": issue_id})
            continue
        if not comments_ok:
            errors.append({"plane_ref": ref, "error": f"plane comments HTTP {comment_status}"})
            continue

        posted_ok = False
        last_status = None
        for resource in ("work-items", "issues"):
            st, _ = plane_request(
                "POST",
                f"{base}/{resource}/{issue_q}/comments/",
                {"comment_html": html_doc},
            )
            last_status = st
            if st in (200, 201):
                posted_ok = True
                break
        if posted_ok:
            posted.append({"plane_ref": ref, "issue_id": issue_id})
        else:
            errors.append({"plane_ref": ref, "error": f"plane comment HTTP {last_status}"})
    body = {
        "ok": not errors,
        "event": event,
        "event_id": str(data.get("event_id") or "").strip(),
        "posted": posted,
        "duplicates": duplicates,
        "errors": errors,
    }
    return (200 if not errors else 502), body


class PlaneBrokerError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _plane_results(body):
    if isinstance(body, list):
        return [item for item in body if isinstance(item, dict)]
    if isinstance(body, dict):
        rows = body.get("results")
        if isinstance(rows, list):
            return [item for item in rows if isinstance(item, dict)]
        if body.get("id"):
            return [body]
    return []


def _plane_project_identifier(project_id: str) -> str:
    ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
    pid = urllib.parse.quote(project_id, safe="")
    st, body = plane_request("GET", f"/api/v1/workspaces/{ws}/projects/{pid}/")
    if st == 200 and isinstance(body, dict):
        identifier = str(body.get("identifier") or "").strip()
        if identifier:
            return identifier
    if st not in (200, 404):
        raise PlaneBrokerError(502, f"plane project lookup HTTP {st}")
    st, body = plane_request("GET", f"/api/v1/workspaces/{ws}/projects/?per_page=100")
    if st != 200:
        raise PlaneBrokerError(502, f"plane projects HTTP {st}")
    for item in _plane_results(body):
        if str(item.get("id") or "").strip() == project_id:
            identifier = str(item.get("identifier") or "").strip()
            if identifier:
                return identifier
            raise PlaneBrokerError(502, "plane project missing identifier")
    raise PlaneBrokerError(404, "plane project not found")


def _plane_project_states(project_id: str):
    ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
    pid = urllib.parse.quote(project_id, safe="")
    st, body = plane_request("GET", f"/api/v1/workspaces/{ws}/projects/{pid}/states/")
    if st != 200:
        raise PlaneBrokerError(502, f"plane states HTTP {st}")
    return _plane_results(body)


def _plane_state_group(issue: dict, states) -> str:
    issue = issue if isinstance(issue, dict) else {}
    field = issue.get("state")
    if isinstance(field, dict):
        group = str(field.get("group") or "").strip().lower()
        if group:
            return group
    direct = str(issue.get("state_group") or "").strip().lower()
    if direct:
        return direct
    detail = issue.get("state_detail")
    if isinstance(detail, dict):
        group = str(detail.get("group") or "").strip().lower()
        if group:
            return group
    state_id = str(field.get("id") if isinstance(field, dict) else field or "").strip()
    for state in states:
        if str(state.get("id") or "").strip() == state_id:
            return str(state.get("group") or "").strip().lower()
    return ""


def _plane_started_state(states) -> str:
    started = [s for s in states if str(s.get("group") or "").strip().lower() == "started"]
    for state in started:
        name = str(state.get("name") or "").strip().lower()
        if name in ("in progress", "in-progress", "started", "doing"):
            return str(state.get("id") or "").strip()
    return str(started[0].get("id") or "").strip() if started else ""


def _plane_ticket_view(issue: dict, identifier: str, states, fallback_ref: str = ""):
    issue = issue if isinstance(issue, dict) else {}
    sequence = issue.get("sequence_id")
    sequence_id = 0
    if sequence not in (None, ""):
        try:
            sequence_id = int(sequence)
        except (TypeError, ValueError):
            sequence_id = 0
    ref = ""
    if sequence_id > 0 and identifier:
        ref = f"{identifier}-{sequence_id}"
    if not ref:
        ref = fallback_ref
    state_field = issue.get("state")
    state_id = str(state_field.get("id") if isinstance(state_field, dict) else state_field or "").strip()
    group = _plane_state_group(issue, states)
    return {
        "id": str(issue.get("id") or ""),
        "ref": ref,
        "name": str(issue.get("name") or ""),
        "project": str(issue.get("project") or ""),
        "sequence_id": sequence_id,
        "state": state_id,
        "state_group": group,
        "in_progress": group == "started",
    }


def _plane_get_issue_by_id(project_id: str, issue_id: str) -> dict:
    ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
    pid = urllib.parse.quote(project_id, safe="")
    iid = urllib.parse.quote(issue_id, safe="")
    base = f"/api/v1/workspaces/{ws}/projects/{pid}"
    last_status = 0
    for resource in ("work-items", "issues"):
        st, body = plane_request("GET", f"{base}/{resource}/{iid}/")
        last_status = st
        if st == 200 and isinstance(body, dict) and str(body.get("id") or "").strip():
            return body
        if st not in (200, 404):
            break
    if last_status == 404:
        raise PlaneBrokerError(404, "plane ticket not found")
    raise PlaneBrokerError(502, f"plane ticket lookup HTTP {last_status}")


def _plane_create_ticket(project_id: str, title: str, description: str) -> dict:
    ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
    pid = urllib.parse.quote(project_id, safe="")
    base = f"/api/v1/workspaces/{ws}/projects/{pid}"
    payload = {"name": title}
    if description:
        description_html = esc(description.replace("\r\n", "\n")).replace("\n", "<br>")
        payload["description_html"] = f"<p>{description_html}</p>"
    last_status = 0
    for resource in ("work-items", "issues"):
        st, body = plane_request("POST", f"{base}/{resource}/", payload)
        last_status = st
        if st in (200, 201) and isinstance(body, dict) and str(body.get("id") or "").strip():
            issue = dict(body)
            if not issue.get("sequence_id"):
                iid = urllib.parse.quote(str(issue.get("id")), safe="")
                for detail_resource in ("work-items", "issues"):
                    dst, detail = plane_request("GET", f"{base}/{detail_resource}/{iid}/")
                    if dst == 200 and isinstance(detail, dict):
                        issue = {**issue, **detail}
                        if issue.get("sequence_id"):
                            break
            return issue
    raise PlaneBrokerError(502, f"plane create ticket HTTP {last_status}")


def _plane_update_issue_state(project_id: str, issue_id: str, state_id: str) -> dict:
    ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
    pid = urllib.parse.quote(project_id, safe="")
    iid = urllib.parse.quote(issue_id, safe="")
    base = f"/api/v1/workspaces/{ws}/projects/{pid}"
    last_status = 0
    for resource in ("work-items", "issues"):
        st, body = plane_request("PATCH", f"{base}/{resource}/{iid}/", {"state": state_id})
        last_status = st
        if st in (200, 201):
            return body if isinstance(body, dict) else {}
    raise PlaneBrokerError(502, f"plane update ticket HTTP {last_status}")


def _plane_ticket_common(data: dict):
    project_id = str(data.get("project_id") or "").strip()
    if not PLANE_UUID_RE.fullmatch(project_id):
        raise ValueError("invalid project_id")
    raw_agent = str(data.get("agent") or "agent").strip()
    agent = _broker_clean_text(raw_agent, 80)
    if not PLANE_BROKER_AGENT_RE.fullmatch(agent):
        raise ValueError("invalid agent")
    return project_id, agent


def _plane_broker_ticket_ensure(data: dict, role: str):
    if role != "agent":
        raise PermissionError("ticket operation not allowed for token role")
    project_id, _ = _plane_ticket_common(data)
    requested_ref = str(data.get("requested_ref") or "").strip().upper()
    if requested_ref and not PLANE_REF_RE.fullmatch(requested_ref):
        raise ValueError("invalid requested_ref")
    title = re.sub(r"\s+", " ", str(data.get("title") or "")).strip()
    if not title:
        raise ValueError("title is required")
    if len(title) > PLANE_TICKET_TITLE_MAX:
        raise ValueError("title too long")
    description = str(data.get("description") or "").strip()
    if len(description) > PLANE_TICKET_DESCRIPTION_MAX:
        raise ValueError("description too long")
    with PLANE_BROKER_TICKET_LOCK:
        identifier = _plane_project_identifier(project_id)
        states = _plane_project_states(project_id)
        ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
        requested_exists = False
        requested_state_group = ""
        if requested_ref:
            st, body = plane_request(
                "GET", f"/api/v1/workspaces/{ws}/issues/{urllib.parse.quote(requested_ref, safe='')}/"
            )
            if st == 200 and isinstance(body, dict) and str(body.get("id") or "").strip():
                issue = body
                issue_project = str(issue.get("project") or "").strip()
                if issue_project != project_id:
                    raise PlaneBrokerError(409, f"ticket {requested_ref} belongs to another project")
                view = _plane_ticket_view(issue, identifier, states, fallback_ref=requested_ref)
                requested_exists = True
                requested_state_group = view["state_group"]
                if requested_state_group not in ("completed", "cancelled"):
                    return 200, {
                        "ok": True,
                        "status": "exists",
                        "requested_ref": requested_ref,
                        "requested_exists": True,
                        "requested_state_group": requested_state_group,
                        "in_progress": view["in_progress"],
                        "ticket": view,
                    }
            elif st != 404:
                raise PlaneBrokerError(502, f"plane resolve ticket HTTP {st}")
        created = _plane_create_ticket(project_id, title, description)
        view = _plane_ticket_view(created, identifier, states)
        return 200, {
            "ok": True,
            "status": "created",
            "requested_ref": requested_ref,
            "requested_exists": requested_exists,
            "requested_state_group": requested_state_group,
            "in_progress": view["in_progress"],
            "ticket": view,
        }


def _plane_broker_ticket_start(data: dict, role: str):
    if role != "agent":
        raise PermissionError("ticket operation not allowed for token role")
    project_id, _ = _plane_ticket_common(data)
    ref = str(data.get("ref") or "").strip().upper()
    if ref and not PLANE_REF_RE.fullmatch(ref):
        raise ValueError("invalid ref")
    issue_id = str(data.get("issue_id") or "").strip()
    if issue_id and not PLANE_UUID_RE.fullmatch(issue_id):
        raise ValueError("invalid issue_id")
    if not ref and not issue_id:
        raise ValueError("ref or issue_id is required")
    with PLANE_BROKER_TICKET_LOCK:
        identifier = _plane_project_identifier(project_id)
        states = _plane_project_states(project_id)
        ws = urllib.parse.quote(PLANE_WORKSPACE, safe="")
        if ref:
            st, body = plane_request(
                "GET", f"/api/v1/workspaces/{ws}/issues/{urllib.parse.quote(ref, safe='')}/"
            )
            if st == 404:
                raise PlaneBrokerError(404, f"ticket {ref} not found")
            if st != 200 or not isinstance(body, dict) or not str(body.get("id") or "").strip():
                raise PlaneBrokerError(502, f"plane resolve ticket HTTP {st}")
            issue = body
        else:
            issue = _plane_get_issue_by_id(project_id, issue_id)
        issue_uuid = str(issue.get("id") or "").strip()
        if issue_id and issue_uuid != issue_id:
            raise PlaneBrokerError(409, "ticket id does not match ref")
        issue_project = str(issue.get("project") or "").strip()
        if issue_project != project_id:
            raise PlaneBrokerError(409, "ticket belongs to another project")
        view = _plane_ticket_view(issue, identifier, states, fallback_ref=ref)
        if view["in_progress"]:
            return 200, {"ok": True, "status": "busy", "ticket": view}
        started_state_id = _plane_started_state(states)
        if not started_state_id:
            raise PlaneBrokerError(502, "plane project has no started state")
        _plane_update_issue_state(project_id, issue_uuid, started_state_id)
        updated = dict(issue)
        updated["state"] = started_state_id
        updated.pop("state_detail", None)
        updated.pop("state_group", None)
        updated_view = _plane_ticket_view(updated, identifier, states, fallback_ref=ref)
        return 200, {"ok": True, "status": "started", "ticket": updated_view}


def esc(val) -> str:
    return html.escape(str(val if val is not None else ""))


STATUS_ICONS = {
    "SUCCESS": "✅",
    "FAILURE": "❌",
    "ERROR": "❌",
    "APPROVAL": "⏳",
    "UNSTABLE": "⚠️",
    "WARNING": "⚠️",
    "FIRING": "🔴",
    "RESOLVED": "✅",
}


def _status_icon(status: str) -> str:
    return STATUS_ICONS.get(str(status or "").upper(), "🔔")


def _compact_text(value, limit: int = 1400) -> str:
    text = str(value if value is not None else "").strip()
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    if len(text) > limit:
        return text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _field_lines(fields, limit: int = 12):
    lines = []
    for label, value in fields[:limit]:
        lines.append(f"• <b>{esc(label)}</b>: {esc(value)}")
    omitted = len(fields) - limit
    if omitted > 0:
        lines.append(f"… +{omitted} campos")
    return lines


def format_jenkins(data: dict) -> str:
    job = esc(data.get("job", data.get("name", "jenkins-job")))
    status = str(data.get("status", "INFO")).upper()
    url = esc(data.get("url", "https://jenkins.kosmosys.work"))
    msg = _compact_text(data.get("message", ""), 1400)
    build = data.get("build_number", data.get("build"))
    lines = [f"{_status_icon(status)} <b>Jenkins · {esc(status)}</b>"]
    meta = f"<code>{job}</code>"
    if build is not None and str(build).strip():
        meta += f" · build <b>#{esc(build)}</b>"
    lines.append(meta)
    if msg:
        lines.append(msg)
    lines.append(f'<a href="{url}">Abrir en Jenkins</a>')
    return "\n".join(lines)


def format_grafana(data: dict) -> str:
    status = str(data.get("status", "firing")).upper()
    alerts = data.get("alerts") if isinstance(data.get("alerts"), list) else []
    first = alerts[0] if alerts and isinstance(alerts[0], dict) else {}
    labels = first.get("labels") if isinstance(first.get("labels"), dict) else {}
    annotations = first.get("annotations") if isinstance(first.get("annotations"), dict) else {}
    title = data.get("title") or labels.get("alertname") or "Alerta Grafana"
    alert_name = labels.get("alertname") or title
    severity = labels.get("severity") or data.get("severity") or ""
    summary = _compact_text(
        annotations.get("summary")
        or annotations.get("description")
        or data.get("message", ""),
        900,
    )
    meta = []
    if severity:
        meta.append(str(severity))
    meta.append("resuelta" if status == "RESOLVED" else "disparada")
    if len(alerts) > 1:
        meta.append(f"{len(alerts)} alertas")
    lines = [f"{_status_icon(status)} <b>{esc(alert_name)}</b>"]
    if meta:
        lines.append(" · ".join(esc(item) for item in meta))
    if summary:
        lines.append(summary)
    for alert in alerts[:3]:
        if not isinstance(alert, dict) or len(alerts) <= 1:
            continue
        alert_labels = alert.get("labels") if isinstance(alert.get("labels"), dict) else {}
        alert_ann = alert.get("annotations") if isinstance(alert.get("annotations"), dict) else {}
        name = alert_labels.get("alertname", "Alerta")
        detail = _compact_text(
            alert_ann.get("summary") or alert_ann.get("description") or "", 220
        )
        lines.append(f"• <b>{esc(name)}</b>" + (f" — {esc(detail)}" if detail else ""))
    if first:
        key_bits = []
        for key in ("project", "env", "job", "service", "instance"):
            value = labels.get(key)
            if value is not None and str(value).strip():
                key_bits.append(f"<b>{esc(key)}</b>: {esc(value)}")
        if key_bits:
            lines.append(" · ".join(key_bits[:4]))
    url = (
        first.get("dashboardURL")
        or first.get("panelURL")
        or first.get("generatorURL")
        or data.get("externalURL")
        or "https://grafana.kosmosys.work"
    )
    lines.append(f'<a href="{esc(url)}">Abrir en Grafana</a>')
    return "\n".join(lines)[:4000]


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


HOMELAB_NOTIFY_SCHEMA = "homelab.notify/v1"
CALLBACK_DATA_PREFIX = "nr1:"
CALLBACK_DATA_RE = re.compile(r"^nr1:([0-9a-f]{32})$")
INTERACTION_CALLBACK_RE = re.compile(r"^ir1:([0-9a-f]{32})$")
JENKINS_JOB_SEGMENT_RE = re.compile(r"^[^\x00-\x1f\x7f/\\]{1,200}$")
JENKINS_INPUT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
ALLOWED_CALLBACK_ACTIONS = ("jenkins_input_proceed",)
KNOWN_WEBHOOK_ROUTES = (
    "/webhook/test",
    "/webhook/jenkins",
    "/webhook/grafana",
    "/webhook/plane",
)


class PayloadError(ValueError):
    pass


def _button_label(value) -> str:
    if not isinstance(value, str):
        raise PayloadError("button label must be a string")
    label = value.strip()
    if not label or len(label) > 64 or any(ord(ch) < 32 or ord(ch) == 127 for ch in label):
        raise PayloadError("invalid button label")
    return label


def _validate_button_url(value) -> str:
    if not isinstance(value, str) or len(value) > 2000:
        raise PayloadError("invalid button url")
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme != "https":
        raise PayloadError("button url must use https")
    if parsed.username or parsed.password:
        raise PayloadError("button url must not contain credentials")
    hostname = (parsed.hostname or "").lower()
    if not hostname or hostname not in ALLOWED_URL_HOSTS:
        raise PayloadError("button url host not allowed")
    return value


def validate_jenkins_proceed_params(params: dict) -> dict:
    if not isinstance(params, dict):
        raise PayloadError("invalid jenkins_input_proceed params")
    expected = {"job_full_name", "build_number", "input_id"}
    if set(params.keys()) != expected:
        raise PayloadError("invalid jenkins_input_proceed params keys")
    job_full_name = params.get("job_full_name")
    if not isinstance(job_full_name, str) or not job_full_name or len(job_full_name) > 1000:
        raise PayloadError("invalid job_full_name")
    segments = job_full_name.split("/")
    if not segments or len(segments) > 12:
        raise PayloadError("invalid job_full_name")
    for segment in segments:
        if segment in (".", "..") or not JENKINS_JOB_SEGMENT_RE.fullmatch(segment):
            raise PayloadError("invalid job_full_name segment")

    build_raw = params.get("build_number")
    if isinstance(build_raw, bool):
        raise PayloadError("invalid build_number")
    if isinstance(build_raw, int):
        build_number = build_raw
    elif isinstance(build_raw, str) and build_raw.isdigit():
        build_number = int(build_raw)
    else:
        raise PayloadError("invalid build_number")
    if build_number <= 0 or build_number > 10 ** 12:
        raise PayloadError("invalid build_number")

    input_id = params.get("input_id")
    if not isinstance(input_id, str) or not JENKINS_INPUT_ID_RE.fullmatch(input_id):
        raise PayloadError("invalid input_id")

    return {
        "job_full_name": job_full_name,
        "build_number": build_number,
        "input_id": input_id,
    }


def _validate_structured_button(button: dict) -> dict:
    if not isinstance(button, dict):
        raise PayloadError("button must be an object")
    kind = button.get("type")
    if kind == "url":
        label = _button_label(button.get("label"))
        url = _validate_button_url(button.get("url"))
        return {"type": "url", "label": label, "url": url}
    if kind == "callback":
        label = _button_label(button.get("label"))
        action = button.get("action")
        if action not in ALLOWED_CALLBACK_ACTIONS:
            raise PayloadError("callback action not allowed")
        params = validate_jenkins_proceed_params(button.get("params"))
        return {
            "type": "callback",
            "label": label,
            "action": action,
            "params": params,
        }
    raise PayloadError("unsupported button type")


def _render_structured(data: dict):
    if data.get("schema") != HOMELAB_NOTIFY_SCHEMA:
        raise PayloadError("unsupported schema")
    source = data.get("source") or "jenkins"
    event = data.get("event") or ""
    status = data.get("status") or ("APPROVAL" if event == "approval" else "INFO")
    if not isinstance(source, str) or not isinstance(event, str):
        raise PayloadError("invalid source or event")
    if not isinstance(status, str):
        raise PayloadError("invalid status")
    source = source.strip()[:64] or "jenkins"
    event = event.strip()[:64]
    status = status.strip()[:64] or "INFO"
    title_raw = data.get("title")
    if title_raw is None:
        title = f"{source} · {status}"
    elif isinstance(title_raw, str):
        title = title_raw.strip()[:300]
    else:
        raise PayloadError("invalid title")
    if not title:
        raise PayloadError("invalid title")

    summary_raw = data.get("summary", data.get("message", ""))
    if summary_raw is None:
        summary = ""
    elif isinstance(summary_raw, str):
        summary = summary_raw
    else:
        summary = str(summary_raw)
    if len(summary) > 3000:
        raise PayloadError("summary too long")

    fields = data.get("fields") or []
    if not isinstance(fields, list) or len(fields) > 20:
        raise PayloadError("invalid fields")
    rendered_fields = []
    for field in fields:
        if not isinstance(field, dict):
            raise PayloadError("invalid field")
        label = field.get("label")
        value = field.get("value", "")
        if not isinstance(label, str):
            raise PayloadError("invalid field label")
        label = label.strip()
        if not label or len(label) > 100:
            raise PayloadError("invalid field label")
        if value is None:
            value = ""
        elif not isinstance(value, str):
            value = str(value)
        if len(value) > 1000:
            raise PayloadError("field value too long")
        rendered_fields.append((label, value))

    buttons = data.get("buttons") or []
    if not isinstance(buttons, list) or len(buttons) > 8:
        raise PayloadError("invalid buttons")
    rendered_buttons = [_validate_structured_button(button) for button in buttons]
    if sum(1 for button in rendered_buttons if button["type"] == "callback") > 1:
        raise PayloadError("at most one callback button is allowed")

    lines = [f"{_status_icon(status)} <b>{esc(title)}</b>"]
    if summary:
        lines.append(_compact_text(summary, 1400))
    lines.extend(_field_lines(rendered_fields, limit=12))
    text = "\n".join(lines)[:4000]
    return text, rendered_buttons


def render_webhook(route: str, data):
    if isinstance(data, dict) and "schema" in data:
        text, buttons = _render_structured(data)
        return {"text": text, "buttons": buttons}
    text = render_message(route, data)
    if text is None:
        return None
    return {"text": text[:4000], "buttons": []}


INTERACTION_CONSUMER_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
INTERACTION_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:@-]{1,200}$")
INTERACTION_OPTION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
INTERACTION_CALLBACK_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
CLIENT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")
CLIENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}-[0-9a-f]{32}$")


class EventHub:
    def __init__(self):
        self._lock = threading.Lock()
        self._subscribers = {}

    def subscribe(self, consumer: str):
        q = queue.Queue(maxsize=64)
        with self._lock:
            self._subscribers.setdefault(consumer, set()).add(q)
        return q

    def unsubscribe(self, consumer: str, q) -> None:
        with self._lock:
            subscribers = self._subscribers.get(consumer)
            if subscribers is not None:
                subscribers.discard(q)
                if not subscribers:
                    self._subscribers.pop(consumer, None)

    def publish(self, consumer: str, event: dict) -> None:
        with self._lock:
            subscribers = list(self._subscribers.get(consumer, ()))
        for q in subscribers:
            try:
                q.put_nowait(event)
            except queue.Full:
                pass


def get_hub() -> EventHub:
    global HUB
    if HUB is None:
        with _init_lock:
            if HUB is None:
                HUB = EventHub()
    return HUB


def _publish_response_wake(event, interaction) -> None:
    if not isinstance(event, dict) or not isinstance(interaction, dict):
        return
    client_id = interaction.get("client_id") or interaction.get("consumer")
    if not client_id:
        return
    try:
        get_hub().publish(
            client_id,
            {
                "type": "response_available",
                "response_id": event.get("response_id"),
                "request_id": event.get("request_id"),
                "client_id": client_id,
                "callback_id": event.get("callback_id"),
                "kind": event.get("kind"),
            },
        )
    except Exception:
        pass


def _render_interaction_message(message: dict):
    if not isinstance(message, dict):
        raise PayloadError("message must be an object")
    title_raw = message.get("title")
    if title_raw is None:
        title = "Notificacion"
    elif isinstance(title_raw, str):
        title = title_raw.strip()[:300]
    else:
        raise PayloadError("invalid message title")
    if not title:
        raise PayloadError("invalid message title")
    status_raw = message.get("status") or "INFO"
    if not isinstance(status_raw, str):
        raise PayloadError("invalid message status")
    status = status_raw.strip()[:64] or "INFO"
    summary_raw = message.get("summary", message.get("message", ""))
    if summary_raw is None:
        summary = ""
    elif isinstance(summary_raw, str):
        summary = summary_raw
    else:
        summary = str(summary_raw)
    if len(summary) > 3000:
        raise PayloadError("message summary too long")
    fields = message.get("fields") or []
    if not isinstance(fields, list) or len(fields) > 20:
        raise PayloadError("invalid message fields")
    rendered_fields = []
    for field in fields:
        if not isinstance(field, dict):
            raise PayloadError("invalid field")
        label = field.get("label")
        value = field.get("value", "")
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 100:
            raise PayloadError("invalid field label")
        if value is None:
            value = ""
        elif not isinstance(value, str):
            value = str(value)
        if len(value) > 1000:
            raise PayloadError("field value too long")
        rendered_fields.append((label.strip(), value))
    buttons = message.get("buttons") or []
    if not isinstance(buttons, list) or len(buttons) > 8:
        raise PayloadError("invalid message buttons")
    url_buttons = []
    for button in buttons:
        if not isinstance(button, dict):
            raise PayloadError("invalid button")
        if button.get("type") not in (None, "url"):
            raise PayloadError("interaction message only supports url buttons")
        label = _button_label(button.get("label"))
        url = _validate_button_url(button.get("url"))
        url_buttons.append((label, url))
    lines = [f"{_status_icon(status)} <b>{esc(title)}</b>"]
    if summary:
        lines.append(_compact_text(summary, 1400))
    lines.extend(_field_lines(rendered_fields, limit=12))
    return "\n".join(lines)[:4000], url_buttons


def validate_interaction_response(response) -> dict:
    if response is None:
        response = {"type": "none"}
    if not isinstance(response, dict):
        raise PayloadError("response must be an object")
    response_type = response.get("type") or "none"
    if not isinstance(response_type, str) or response_type not in ("none", "text", "choice"):
        raise PayloadError("unsupported response type")
    ttl_raw = response.get("ttl_seconds", 86400)
    if isinstance(ttl_raw, bool) or not isinstance(ttl_raw, (int, float)):
        raise PayloadError("invalid ttl_seconds")
    ttl = float(ttl_raw)
    if ttl < 60 or ttl > 30 * 86400:
        raise PayloadError("ttl_seconds out of range")
    if response.get("single_use") is False:
        raise PayloadError("multi-response interactions are not supported")
    prompt_raw = response.get("prompt", "")
    if prompt_raw is None:
        prompt = ""
    elif isinstance(prompt_raw, str):
        prompt = prompt_raw.strip()
    else:
        raise PayloadError("invalid response prompt")
    if len(prompt) > 500:
        raise PayloadError("response prompt too long")
    spec = {
        "type": response_type,
        "ttl_seconds": ttl,
        "single_use": True,
        "prompt": prompt,
    }
    if response_type == "choice":
        options_raw = response.get("options")
        if not isinstance(options_raw, list) or not options_raw or len(options_raw) > 10:
            raise PayloadError("choice response requires 1..10 options")
        options = []
        seen_ids = set()
        for option in options_raw:
            if not isinstance(option, dict):
                raise PayloadError("invalid option")
            option_id = option.get("id")
            if not isinstance(option_id, str) or not INTERACTION_OPTION_ID_RE.fullmatch(option_id):
                raise PayloadError("invalid option id")
            if option_id in seen_ids:
                raise PayloadError("duplicate option id")
            seen_ids.add(option_id)
            label = _button_label(option.get("label"))
            options.append({"id": option_id, "label": label})
        spec["options"] = options
    if response_type == "text":
        max_raw = response.get("max_length", 4000)
        if isinstance(max_raw, bool) or not isinstance(max_raw, int) or max_raw < 1 or max_raw > 4000:
            raise PayloadError("invalid max_length")
        spec["max_length"] = max_raw
    return spec


def api_token_configured() -> bool:
    return bool(secret_value("NOTIFY_API_TOKEN"))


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

    def enqueue(
        self,
        route: str,
        text: str,
        created_at=None,
        reply_markup=None,
        action_ids=None,
        interaction_id=None,
    ) -> dict:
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
            if reply_markup:
                payload["reply_markup"] = reply_markup
            if action_ids:
                payload["action_ids"] = list(action_ids)
            if interaction_id:
                payload["interaction_id"] = str(interaction_id)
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
        if (
            "reply_markup" in data
            and data["reply_markup"] is not None
            and not isinstance(data["reply_markup"], dict)
        ):
            raise QueueCorrupt("invalid reply_markup")
        if "action_ids" in data:
            action_ids = data["action_ids"]
            if not isinstance(action_ids, list) or not all(
                isinstance(item, str) and CALLBACK_DATA_RE.fullmatch(f"{CALLBACK_DATA_PREFIX}{item}")
                for item in action_ids
            ):
                raise QueueCorrupt("invalid action_ids")
        if "interaction_id" in data and data["interaction_id"] is not None and not isinstance(data["interaction_id"], str):
            raise QueueCorrupt("invalid interaction_id")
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
        actions=None,
        interactions=None,
    ):
        self.queue = queue
        self.sender = sender
        self.clock = clock or time.time
        self.initial_delay = (
            RETRY_INITIAL_SECONDS if initial_delay is None else float(initial_delay)
        )
        self.max_delay = RETRY_MAX_SECONDS if max_delay is None else float(max_delay)
        self.actions = actions
        self.interactions = interactions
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

    @staticmethod
    def _invoke_sender(sender, text: str, reply_markup):
        try:
            signature = inspect.signature(sender)
        except (TypeError, ValueError):
            try:
                return sender(text, reply_markup=reply_markup)
            except TypeError:
                return sender(text)
        params = signature.parameters
        if "reply_markup" in params:
            return sender(text, reply_markup=reply_markup)
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return sender(text, reply_markup=reply_markup)
        positional = [
            p
            for p in params.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        if len(positional) >= 2:
            return sender(text, reply_markup)
        return sender(text)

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

        interaction_id = msg.get("interaction_id")
        if interaction_id and self.interactions is not None:
            interaction = self.interactions.get_interaction(interaction_id, now=now_f)
            if interaction is None or interaction["status"] in ("expired", "cancelled", "answered"):
                try:
                    self.queue.delete(path)
                except OSError:
                    pass
                _log(f"skipped interaction message id={msg_id} request_id={interaction_id}")
                return "sent"

        sender = self.sender if self.sender is not None else send_telegram
        reply_markup = msg.get("reply_markup")
        try:
            send_result = self._invoke_sender(sender, msg["text"], reply_markup)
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

        message_id = None
        if isinstance(send_result, int) and not isinstance(send_result, bool):
            message_id = send_result
        elif isinstance(send_result, dict):
            value = send_result.get("message_id")
            if isinstance(value, int) and not isinstance(value, bool):
                message_id = value
        if self.actions is not None:
            for action_id in msg.get("action_ids") or []:
                try:
                    self.actions.mark_active(action_id, message_id)
                except Exception as action_exc:
                    _log(
                        f"failed to activate action id={action_id}: "
                        f"{_redact(type(action_exc).__name__)}"
                    )
        if interaction_id and self.interactions is not None:
            try:
                self.interactions.mark_sent(interaction_id, message_id, now_f)
            except Exception as interaction_exc:
                _log(
                    f"failed to mark interaction sent id={interaction_id}: "
                    f"{_redact(type(interaction_exc).__name__)}"
                )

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


CONFIG_KEY_ENV = {
    "jenkins_api_user": "JENKINS_API_USER",
    "jenkins_api_token": "JENKINS_API_TOKEN",
    "telegram_allowed_user_ids": "TELEGRAM_ALLOWED_USER_IDS",
}


def current_setting(key: str) -> str:
    env_name = CONFIG_KEY_ENV.get(key)
    if not env_name:
        return ""
    return secret_value(env_name)


def current_allowed_user_ids():
    raw = current_setting("telegram_allowed_user_ids")
    return {part.strip() for part in raw.split(",") if part.strip()}


class ActionStore:
    ACTION_ID_RE = re.compile(r"^[0-9a-f]{32}$")

    def __init__(self, directory: str):
        self.directory = directory
        self._lock = threading.RLock()
        _ensure_private_dir(self.directory)

    def _path(self, action_id: str):
        if not isinstance(action_id, str) or not self.ACTION_ID_RE.fullmatch(action_id):
            return None
        return os.path.join(self.directory, f"{action_id}.json")

    def _read_unlocked(self, action_id: str):
        path = self._path(action_id)
        if path is None:
            return None
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("id") != action_id:
            return None
        return data

    def _write_unlocked(self, action_id: str, data: dict) -> None:
        path = self._path(action_id)
        if path is None:
            raise ValueError("invalid action id")
        raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
        _atomic_write_bytes(self.directory, path, raw, mode=0o600)

    def create(
        self,
        action: str,
        params: dict,
        message_text: str = "",
        now=None,
        ttl=None,
    ) -> dict:
        if action not in ALLOWED_CALLBACK_ACTIONS:
            raise ValueError("callback action not allowed")
        if action == "jenkins_input_proceed":
            params = validate_jenkins_proceed_params(params)
        created = time.time() if now is None else float(now)
        ttl_value = ACTION_TTL_SECONDS if ttl is None else float(ttl)
        action_id = uuid.uuid4().hex
        record = {
            "id": action_id,
            "action": action,
            "params": params,
            "status": "pending",
            "created_at": created,
            "updated_at": created,
            "expires_at": created + ttl_value,
            "chat_id": secret_value("TELEGRAM_CHAT_ID"),
            "message_id": None,
            "message_text": str(message_text)[:4000],
            "attempts": 0,
        }
        with self._lock:
            self._write_unlocked(action_id, record)
        return record

    def get(self, action_id: str):
        with self._lock:
            return self._read_unlocked(action_id)

    def delete(self, action_id: str) -> bool:
        path = self._path(action_id)
        if path is None:
            return False
        with self._lock:
            try:
                os.remove(path)
                return True
            except OSError:
                return False

    def mark_active(self, action_id: str, message_id=None):
        with self._lock:
            data = self._read_unlocked(action_id)
            if data is None:
                return None
            changed = False
            if data.get("status") == "pending":
                data["status"] = "active"
                changed = True
            if message_id is not None and data.get("message_id") is None:
                data["message_id"] = message_id
                changed = True
            if changed:
                data["updated_at"] = time.time()
                self._write_unlocked(action_id, data)
            return data

    def claim(self, action_id: str, user_id, message_id, now: float):
        with self._lock:
            data = self._read_unlocked(action_id)
            if data is None:
                return None, "unknown"
            if data.get("status") == "expired":
                return data, "expired"
            try:
                expires_at = float(data.get("expires_at", 0))
            except (TypeError, ValueError):
                expires_at = 0.0
            if now > expires_at:
                if data.get("status") in ("pending", "active"):
                    data["status"] = "expired"
                    data["updated_at"] = now
                    self._write_unlocked(action_id, data)
                return data, "expired"
            status = data.get("status")
            if status not in ("pending", "active"):
                return data, str(status or "unavailable")
            data["status"] = "executing"
            data["telegram_user_id"] = str(user_id)
            if message_id is not None:
                data["message_id"] = message_id
            data["attempts"] = int(data.get("attempts", 0)) + 1
            data["started_at"] = now
            data["updated_at"] = now
            data.pop("last_error", None)
            self._write_unlocked(action_id, data)
            return data, "claimed"

    def mark_done(self, action_id: str, result: str, now: float) -> None:
        with self._lock:
            data = self._read_unlocked(action_id)
            if data is None or data.get("status") != "executing":
                return
            data["status"] = "done"
            data["result"] = _redact(result)[:300]
            data["updated_at"] = now
            self._write_unlocked(action_id, data)

    def mark_failed(self, action_id: str, error: str, now: float) -> None:
        with self._lock:
            data = self._read_unlocked(action_id)
            if data is None or data.get("status") != "executing":
                return
            try:
                expired = now > float(data.get("expires_at", 0))
            except (TypeError, ValueError):
                expired = True
            data["status"] = "expired" if expired else "active"
            data["last_error"] = _redact(error)[:300]
            data["updated_at"] = now
            self._write_unlocked(action_id, data)

    def prune(self, now=None, retention_seconds: float = 86400.0) -> None:
        if now is None:
            now = time.time()
        now_f = float(now)
        with self._lock:
            try:
                names = os.listdir(self.directory)
            except OSError:
                return
            for name in names:
                if not name.endswith(".json") or name.startswith("."):
                    continue
                action_id = name[:-5]
                if not self.ACTION_ID_RE.fullmatch(action_id):
                    continue
                data = self._read_unlocked(action_id)
                if data is None:
                    continue
                try:
                    expires_at = float(data.get("expires_at", 0))
                except (TypeError, ValueError):
                    expires_at = 0.0
                if now_f > expires_at + retention_seconds:
                    path = self._path(action_id)
                    if path:
                        try:
                            os.remove(path)
                        except OSError:
                            pass

    def pending_count(self) -> int:
        with self._lock:
            try:
                names = os.listdir(self.directory)
            except OSError:
                return 0
            count = 0
            for name in names:
                if not name.endswith(".json") or name.startswith("."):
                    continue
                action_id = name[:-5]
                data = self._read_unlocked(action_id)
                if data and data.get("status") in ("pending", "active"):
                    count += 1
            return count


def _load_offset(path: str) -> int:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            value = int(fh.read().strip())
        return max(0, value)
    except (OSError, ValueError):
        return 0


def _save_offset(path: str, offset: int) -> None:
    directory = os.path.dirname(path) or "."
    _atomic_write_bytes(
        directory,
        path,
        str(max(0, int(offset))).encode("ascii"),
        mode=0o600,
    )


class JenkinsError(RuntimeError):
    pass


def jenkins_input_id_for_url(input_id: str) -> str:
    # Pipeline InputStep.setId capitalizes the first ASCII lowercase letter.
    if input_id and "a" <= input_id[0] <= "z":
        return input_id[0].upper() + input_id[1:]
    return input_id


class JenkinsClient:
    def __init__(self, base_url: str, user: str, token: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        creds = base64.b64encode(f"{user}:{token}".encode("utf-8")).decode("ascii")
        self.auth_header = f"Basic {creds}"
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cookies),
            _NoRedirect,
        )
        self.crumb_field = None
        self.crumb_value = None

    def _request(self, method: str, path: str, body=None):
        headers = {
            "Authorization": self.auth_header,
            "Accept": "application/json",
        }
        if method != "GET" and self.crumb_field and self.crumb_value:
            headers[self.crumb_field] = self.crumb_value
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(65536).decode("utf-8", errors="replace")
                return resp.status, raw
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read(65536).decode("utf-8", errors="replace")
            except Exception:
                raw = ""
            try:
                exc.close()
            except Exception:
                pass
            return exc.code, raw
        except Exception as exc:
            raise JenkinsError(_redact(f"{type(exc).__name__}: {exc}")[:300]) from None

    def get_json(self, path: str):
        status, body = self._request("GET", path)
        if status != 200:
            return status, None
        try:
            data = json.loads(body)
        except Exception:
            raise JenkinsError("Jenkins returned invalid JSON")
        if not isinstance(data, dict):
            raise JenkinsError("Jenkins returned unexpected JSON")
        return 200, data

    def fetch_crumb(self) -> None:
        status, body = self._request("GET", "/crumbIssuer/api/json")
        if status == 200:
            try:
                data = json.loads(body)
                field = data.get("crumbRequestField")
                value = data.get("crumb")
            except Exception:
                raise JenkinsError("Jenkins crumb response invalid")
            if field and value:
                self.crumb_field = str(field)
                self.crumb_value = str(value)
            return
        if status in (401, 403):
            raise JenkinsError(f"Jenkins authentication rejected (HTTP {status})")
        if status == 404:
            return
        raise JenkinsError(f"Jenkins crumb request failed (HTTP {status})")

    def proceed_empty(self, params: dict):
        job_full_name = params["job_full_name"]
        build_number = params["build_number"]
        input_id = params["input_id"]
        segments = job_full_name.split("/")
        if not segments or any(
            segment in ("", ".", "..") or not JENKINS_JOB_SEGMENT_RE.fullmatch(segment)
            for segment in segments
        ):
            return False, "Invalid Jenkins job path"
        job_path = "/job/" + "/job/".join(
            urllib.parse.quote(segment, safe="") for segment in segments
        )
        path = (
            f"{job_path}/{build_number}/input/"
            f"{urllib.parse.quote(jenkins_input_id_for_url(input_id), safe='')}/proceedEmpty"
        )
        status, body = self._request("POST", path, b"")
        if status == 200:
            return True, "Input aprobado"
        if status in (401, 403):
            return False, f"Jenkins rechazo autenticacion/permisos (HTTP {status})"
        if status == 404:
            return False, "El pipeline ya no esta esperando (detenido o finalizado); no se ejecuto ninguna instruccion"
        excerpt = _redact(body.strip())[:200]
        message = f"Jenkins rechazo la aprobacion (HTTP {status})"
        if excerpt:
            message += f": {excerpt}"
        return False, message


def _bootstrap_status_from_build(build: dict) -> tuple[int, dict]:
    if not isinstance(build, dict):
        return 502, {"error": "Jenkins returned invalid build data"}
    building = bool(build.get("building"))
    result = str(build.get("result") or "").strip().upper()
    description = str(build.get("description") or "").strip()
    desc = description.lower()
    build_url = str(build.get("url") or "").strip()
    body = {"status": "running", "phase": "A", "message": "infra-scaffold en ejecucion"}
    if build_url:
        body["build_url"] = build_url

    if building:
        if desc == "awaiting_approval":
            body.update({
                "status": "awaiting_approval",
                "phase": "A",
                "message": "Esperando aprobacion humana en Jenkins/Telegram",
            })
        elif desc == "repo_ready":
            body.update({
                "status": "phase_a_ready",
                "phase": "B",
                "message": "Plane, repositorio y jobs listos; VM Prod en aprovisionamiento",
            })
        elif desc == "scaffolding":
            body.update({
                "status": "running",
                "phase": "A",
                "message": "Creando proyecto Plane, repositorio GitLab y jobs de Jenkins",
            })
        return 200, body

    if result == "SUCCESS":
        body.update({
            "status": "ready",
            "phase": "B",
            "message": "Proyecto, repositorio y VM Prod listos",
        })
        return 200, body
    if result in ("FAILURE", "UNSTABLE", "ABORTED", "NOT_BUILT"):
        phase = "B" if desc == "repo_ready" else "A"
        body.update({
            "status": "failed",
            "phase": phase,
            "message": f"infra-scaffold termino con resultado {result}",
        })
        if desc == "repo_ready":
            body["message"] = (
                "Repositorio listo, pero el aprovisionamiento de la VM Prod fallo "
                f"({result}); revisa el build"
            )
        return 200, body
    return 200, body


def _jenkins_task_is_scaffold(task: dict) -> bool:
    if not isinstance(task, dict):
        return True
    raw_url = str(task.get("url") or "").strip()
    if not raw_url:
        return True
    path = urllib.parse.urlparse(raw_url).path.strip("/")
    return path == f"job/{BOOTSTRAP_JOB_NAME}"


def _find_bootstrap_build_by_queue(client: "JenkinsClient", queue_id: str):
    tree = urllib.parse.quote(
        "builds[number,url,queueId,building,result,description]{0,30}", safe=""
    )
    status, data = client.get_json(
        f"/job/{BOOTSTRAP_JOB_NAME}/api/json?tree={tree}"
    )
    if status != 200 or not isinstance(data, dict):
        return None
    builds = data.get("builds")
    if not isinstance(builds, list):
        return None
    for build in builds:
        if isinstance(build, dict) and str(build.get("queueId") or "") == str(queue_id):
            return build
    return None


def bootstrap_status_for_queue(queue_id: str) -> tuple[int, dict]:
    """Return devtools create-project status for a Jenkins queue id.

    The GET route is exposed only to dev-agents by Caddy (remote_ip 10.11.11.82).
    It never returns Jenkins credentials or arbitrary job data.
    """
    user = current_setting("jenkins_api_user")
    token = current_setting("jenkins_api_token")
    if not user or not token:
        return 503, {"error": "Jenkins credentials not configured"}
    try:
        client = JenkinsClient(JENKINS_INTERNAL_URL, user, token, timeout=10.0)
        status, item = client.get_json(f"/queue/item/{queue_id}/api/json")
        if status in (401, 403):
            return 502, {"error": "Jenkins authentication rejected"}
        if status == 404:
            build = _find_bootstrap_build_by_queue(client, queue_id)
            if build is None:
                return 404, {"error": "bootstrap job not found"}
            return _bootstrap_status_from_build(build)
        if status != 200 or not isinstance(item, dict):
            return 502, {"error": f"Jenkins queue lookup HTTP {status}"}
        if not _jenkins_task_is_scaffold(item.get("task") or {}):
            return 404, {"error": "queue item does not belong to infra-scaffold"}
        if item.get("cancelled"):
            return 200, {
                "status": "failed",
                "phase": "A",
                "message": "Solicitud cancelada antes de ejecutarse",
            }
        executable = item.get("executable")
        build_number = None
        if isinstance(executable, dict) and executable.get("number") is not None:
            raw_number = str(executable.get("number")).strip()
            if raw_number.isdigit():
                build_number = raw_number
        if build_number:
            bstatus, build = client.get_json(
                f"/job/{BOOTSTRAP_JOB_NAME}/{build_number}/api/json"
            )
            if bstatus == 200 and isinstance(build, dict):
                return _bootstrap_status_from_build(build)
            if bstatus in (401, 403):
                return 502, {"error": "Jenkins authentication rejected"}
            if bstatus != 404:
                return 502, {"error": f"Jenkins build lookup HTTP {bstatus}"}
        why = str(item.get("why") or "").strip()
        message = why[:300] if why else "En cola de Jenkins"
        return 200, {
            "status": "queued",
            "phase": "A",
            "message": message,
        }
    except JenkinsError as exc:
        return 502, {"error": _redact(str(exc))[:300]}


def execute_jenkins_action(action_record: dict):
    if not isinstance(action_record, dict):
        return False, "Accion invalida"
    if action_record.get("action") != "jenkins_input_proceed":
        return False, "Accion no soportada"
    user = current_setting("jenkins_api_user")
    token = current_setting("jenkins_api_token")
    if not user or not token:
        return False, "Credenciales Jenkins no configuradas"
    try:
        params = validate_jenkins_proceed_params(action_record.get("params"))
    except PayloadError:
        return False, "Parametros de accion Jenkins invalidos"
    try:
        client = JenkinsClient(JENKINS_INTERNAL_URL, user, token, timeout=10.0)
        client.fetch_crumb()
        return client.proceed_empty(params)
    except JenkinsError as exc:
        return False, _redact(str(exc))[:300]
    except Exception as exc:
        return False, _redact(f"Jenkins request failed: {type(exc).__name__}")[:300]


class CallbackPoller:
    def __init__(
        self,
        actions: ActionStore,
        executor=None,
        api_call=None,
        allowed_ids_provider=None,
        clock=None,
        offset_path=None,
        poll_timeout=None,
        initial_delay=None,
        max_delay=None,
        interactions=None,
    ):
        self.actions = actions
        self.interactions = interactions
        self.executor = executor or execute_jenkins_action
        self.api_call = api_call or telegram_api_call
        if allowed_ids_provider is None:
            self._allowed_ids_provider = current_allowed_user_ids
        elif callable(allowed_ids_provider):
            self._allowed_ids_provider = allowed_ids_provider
        else:
            static_ids = {str(item) for item in allowed_ids_provider}
            self._allowed_ids_provider = lambda: static_ids
        self.clock = clock or time.time
        self.offset_path = offset_path or TELEGRAM_OFFSET_PATH
        self.poll_timeout = (
            TELEGRAM_POLL_TIMEOUT if poll_timeout is None else max(0, int(poll_timeout))
        )
        self.initial_delay = (
            RETRY_INITIAL_SECONDS if initial_delay is None else float(initial_delay)
        )
        self.max_delay = RETRY_MAX_SECONDS if max_delay is None else float(max_delay)
        self.offset = _load_offset(self.offset_path)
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
        self._thread = threading.Thread(
            target=self._run,
            name="notify-callback-poller",
            daemon=True,
        )
        self._thread.start()
        _log(f"callback poller started offset={self.offset}")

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

    def _record_error(self, error: str) -> None:
        with self._state_lock:
            self.last_error = error

    def _backoff_delay(self) -> float:
        delay = self.initial_delay * (2 ** max(0, min(int(self._last_delay), 10)))
        return min(delay, self.max_delay)

    def _answer(self, callback_id, text: str, show_alert: bool = False) -> None:
        if not callback_id:
            return
        try:
            self.api_call(
                "answerCallbackQuery",
                {
                    "callback_query_id": callback_id,
                    "text": str(text)[:200],
                    "show_alert": bool(show_alert),
                },
                timeout=10,
            )
        except Exception as exc:
            _log(
                "answerCallbackQuery failed: "
                + _redact(f"{type(exc).__name__}: {exc}")[:200]
            )

    def _edit_approved(self, record: dict, result_text: str) -> None:
        chat_id = record.get("chat_id") or secret_value("TELEGRAM_CHAT_ID")
        message_id = record.get("message_id")
        if not chat_id or message_id is None:
            return
        suffix = f"✅ <b>Aprobado</b>: {esc(result_text)}"
        base_text = record.get("message_text") or ""
        text = f"{base_text}\n\n{suffix}" if base_text else suffix
        try:
            self.api_call(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": text[:4000],
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": {"inline_keyboard": []},
                },
                timeout=10,
            )
        except Exception as exc:
            _log(
                "editMessageText failed: "
                + _redact(f"{type(exc).__name__}: {exc}")[:200]
            )

    def _handle_callback_query(self, cq: dict, now: float) -> None:
        callback_id = cq.get("id")
        if not callback_id:
            return
        from_data = cq.get("from") if isinstance(cq.get("from"), dict) else {}
        user_id = str(from_data.get("id", ""))
        if from_data.get("is_bot"):
            self._answer(callback_id, "No autorizado", True)
            return
        try:
            allowed_ids = set(str(item) for item in self._allowed_ids_provider())
        except Exception:
            allowed_ids = set()
        if not allowed_ids or user_id not in allowed_ids:
            _log("callback rejected: user not allowed")
            self._answer(callback_id, "No autorizado", True)
            return

        data = cq.get("data")
        if not isinstance(data, str):
            self._answer(callback_id, "Accion invalida", True)
            return

        message = cq.get("message") if isinstance(cq.get("message"), dict) else {}
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        chat_id = str(chat.get("id", ""))
        message_id = message.get("message_id")
        expected_chat_id = secret_value("TELEGRAM_CHAT_ID")
        if not expected_chat_id or chat_id != str(expected_chat_id):
            _log("callback rejected: chat mismatch")
            self._answer(callback_id, "No autorizado", True)
            return

        interaction_match = INTERACTION_CALLBACK_RE.fullmatch(data)
        if interaction_match:
            self._handle_interaction_callback(
                interaction_match.group(1), callback_id, user_id, message_id, now
            )
            return

        match = CALLBACK_DATA_RE.fullmatch(data)
        if not match:
            self._answer(callback_id, "Accion invalida", True)
            return
        action_id = match.group(1)
        if self.actions is None:
            self._answer(callback_id, "Accion no disponible", True)
            return

        record, outcome = self.actions.claim(action_id, user_id, message_id, now)
        if outcome == "unknown":
            self._answer(callback_id, "Accion desconocida o expirada", True)
            return
        if outcome == "expired":
            self._answer(callback_id, "Accion expirada", True)
            return
        if outcome == "done":
            self._answer(callback_id, "Accion ya procesada", False)
            return
        if outcome == "executing":
            self._answer(callback_id, "Accion en proceso", False)
            return
        if outcome != "claimed":
            self._answer(callback_id, "Accion no disponible", True)
            return

        try:
            ok, result = self.executor(record)
        except Exception as exc:
            ok = False
            result = _redact(f"{type(exc).__name__}: {exc}")[:300]
        if not isinstance(ok, bool):
            ok = bool(ok)
        result_text = _redact(str(result))[:300]
        params = record.get("params") if isinstance(record.get("params"), dict) else {}
        job_name = str(params.get("job_full_name", ""))
        build_number = params.get("build_number", "")
        if ok:
            self.actions.mark_done(action_id, result_text, now)
            self._edit_approved(record, result_text)
            _log(
                f"approval succeeded action={action_id} job={job_name} "
                f"build={build_number} result={result_text}"
            )
            self._answer(callback_id, "✅ " + result_text[:180], False)
        else:
            self.actions.mark_failed(action_id, result_text, now)
            _log(
                f"approval failed action={action_id} job={job_name} "
                f"build={build_number} error={result_text}"
            )
            self._answer(callback_id, "❌ " + result_text[:180], True)

    def _edit_interaction_answered(self, interaction: dict, suffix: str) -> None:
        if not isinstance(interaction, dict):
            return
        chat_id = interaction.get("chat_id") or secret_value("TELEGRAM_CHAT_ID")
        message_id = interaction.get("message_id")
        if not chat_id or message_id is None:
            return
        base_text = interaction.get("message_text") or ""
        text = f"{base_text}\n\n{suffix}" if base_text else suffix
        try:
            self.api_call(
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": message_id,
                    "text": text[:4000],
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": {"inline_keyboard": []},
                },
                timeout=10,
            )
        except Exception as exc:
            _log(
                "editMessageText failed: "
                + _redact(f"{type(exc).__name__}: {exc}")[:200]
            )

    def _handle_interaction_callback(
        self, token: str, callback_id, user_id: str, message_id, now: float
    ) -> None:
        if self.interactions is None:
            self._answer(callback_id, "Interacciones no disponibles", True)
            return
        event, reason, interaction = self.interactions.submit_choice_response(token, user_id, now)
        if reason == "ok":
            _publish_response_wake(event, interaction)
            label = event.get("option_label") or event.get("option_id") if event else ""
            self._edit_interaction_answered(
                interaction, f"✅ <b>Respuesta:</b> {esc(label)}"
            )
            _log(
                f"interaction answered request_id={interaction.get('request_id', '')} "
                "kind=choice"
            )
            self._answer(callback_id, "✅ Respuesta recibida", False)
            return
        if reason == "answered":
            self._answer(callback_id, "Esta solicitud ya fue respondida", False)
            return
        if reason == "expired":
            self._answer(callback_id, "Esta solicitud expiro", True)
            return
        if reason == "cancelled":
            self._answer(callback_id, "Esta solicitud fue cancelada", True)
            return
        if reason == "unknown":
            self._answer(callback_id, "Accion desconocida o expirada", True)
            return
        self._answer(callback_id, "Accion no disponible", True)

    def _handle_message(self, message: dict, now: float) -> bool:
        if self.interactions is None:
            return False
        from_data = message.get("from") if isinstance(message.get("from"), dict) else {}
        if from_data.get("is_bot"):
            return False
        user_id = str(from_data.get("id", ""))
        try:
            allowed_ids = set(str(item) for item in self._allowed_ids_provider())
        except Exception:
            allowed_ids = set()
        if not allowed_ids or user_id not in allowed_ids:
            return False
        chat = message.get("chat") if isinstance(message.get("chat"), dict) else {}
        chat_id = str(chat.get("id", ""))
        expected_chat_id = secret_value("TELEGRAM_CHAT_ID")
        if not expected_chat_id or chat_id != str(expected_chat_id):
            return False
        text = message.get("text")
        if not isinstance(text, str) or not text.strip():
            return False
        reply_to = message.get("reply_to_message")
        if not isinstance(reply_to, dict):
            return False
        reply_to_id = reply_to.get("message_id")
        if not isinstance(reply_to_id, int) or isinstance(reply_to_id, bool):
            return False
        request_id = self.interactions.resolve_reply_prompt(chat_id, reply_to_id)
        if not request_id:
            return False
        event, reason, interaction = self.interactions.submit_text_response(
            request_id, text, user_id, now
        )
        if reason == "ok":
            _publish_response_wake(event, interaction)
            self._edit_interaction_answered(interaction, "✅ <b>Respuesta recibida</b>")
            _log(f"interaction answered request_id={request_id} kind=text")
            return True
        _log(f"interaction reply rejected request_id={request_id} reason={reason}")
        return False

    def poll_once(self, timeout=None, now=None) -> int:
        poll_timeout = self.poll_timeout if timeout is None else max(0, int(timeout))
        now_f = self.clock() if now is None else float(now)
        result = self.api_call(
            "getUpdates",
            {
                "offset": self.offset,
                "timeout": poll_timeout,
                "allowed_updates": ["callback_query", "message"],
            },
            timeout=max(5, poll_timeout + 10),
        )
        updates = result if isinstance(result, list) else []
        handled = 0
        for update in updates:
            if not isinstance(update, dict):
                continue
            callback_query = update.get("callback_query")
            if isinstance(callback_query, dict):
                try:
                    self._handle_callback_query(callback_query, now_f)
                except Exception as exc:
                    _log(
                        "callback handler error: "
                        + _redact(f"{type(exc).__name__}: {exc}")[:200]
                    )
                handled += 1
            message = update.get("message")
            if isinstance(message, dict):
                try:
                    if self._handle_message(message, now_f):
                        handled += 1
                except Exception as exc:
                    _log(
                        "message handler error: "
                        + _redact(f"{type(exc).__name__}: {exc}")[:200]
                    )
            update_id = update.get("update_id")
            if isinstance(update_id, int) and not isinstance(update_id, bool):
                next_offset = update_id + 1
                if next_offset > self.offset:
                    self.offset = next_offset
                    try:
                        _save_offset(self.offset_path, self.offset)
                    except OSError as exc:
                        _log(
                            "failed to persist telegram offset: "
                            + type(exc).__name__
                        )
        try:
            self.actions.prune(now_f)
        except Exception:
            pass
        if self.interactions is not None:
            try:
                self.interactions.expire_interactions(now_f)
                self.interactions.prune(now_f)
            except Exception:
                pass
        self._record_success(now_f)
        return handled

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.poll_once(timeout=self.poll_timeout)
                self._last_delay = 0.0
                continue
            except Exception as exc:
                error_text = _redact(f"{type(exc).__name__}: {exc}")[:300]
                self._record_error(error_text)
                delay = self._backoff_delay()
                if delay < 0.05:
                    delay = 0.05
                self._last_delay = min(self._last_delay + 1, 60)
                _log(
                    f"callback poller failed next_retry_in={delay:g}s error={error_text}"
                )
                self._wake.wait(delay)
                self._wake.clear()
                if self._stop.is_set():
                    break


QUEUE = None
WORKER = None
_init_lock = threading.RLock()


def get_secrets() -> SecretManager:
    global SECRETS
    if SECRETS is None:
        with _init_lock:
            if SECRETS is None:
                SECRETS = SecretManager(
                    refresh_interval=_env_int("INFISICAL_REFRESH_SECONDS", 300)
                )
    return SECRETS


def get_interactions() -> InteractionStore:
    global INTERACTIONS
    if INTERACTIONS is None:
        with _init_lock:
            if INTERACTIONS is None:
                INTERACTIONS = InteractionStore(INTERACTIONS_DB)
    return INTERACTIONS


def get_actions() -> ActionStore:
    global ACTIONS
    if ACTIONS is None:
        with _init_lock:
            if ACTIONS is None:
                ACTIONS = ActionStore(ACTIONS_DIR)
    return ACTIONS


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
                WORKER = RetryWorker(
                    get_queue(),
                    actions=ACTIONS,
                    interactions=INTERACTIONS,
                )
    return WORKER


def get_poller() -> CallbackPoller:
    global POLLER
    if POLLER is None:
        with _init_lock:
            if POLLER is None:
                POLLER = CallbackPoller(get_actions(), interactions=get_interactions())
    return POLLER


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
        shared = secret_value("TELEGRAM_WEBHOOK_SHARED_SECRET")
        if not shared:
            return False
        qs = urllib.parse.parse_qs(parsed.query)
        token = self.headers.get("X-Webhook-Token") or (qs.get("token", [""])[0])
        return hmac.compare_digest(token or "", shared)

    def _header_authorized(self) -> bool:
        # Header only (never a query string, which proxies may log). Fails closed if unset.
        shared = secret_value("TELEGRAM_WEBHOOK_SHARED_SECRET")
        if not shared:
            return False
        token = self.headers.get("X-Webhook-Token") or ""
        return hmac.compare_digest(token.encode("utf-8"), shared.encode("utf-8"))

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
            poller = POLLER
            if poller is not None:
                poller_last_success_at, poller_last_error = poller.snapshot()
                poller_alive = poller.is_alive()
            else:
                poller_last_success_at, poller_last_error = None, None
                poller_alive = False
            pending_actions = ACTIONS.pending_count() if ACTIONS is not None else 0
            pending_interactions = INTERACTIONS.open_count() if INTERACTIONS is not None else 0
            if SECRETS is not None:
                secrets_loaded, secrets_last_success_at, secrets_last_error = SECRETS.snapshot()
            else:
                secrets_loaded, secrets_last_success_at, secrets_last_error = False, None, None
            approval_configured = bool(
                current_setting("jenkins_api_user")
                and current_setting("jenkins_api_token")
            )
            api_configured = api_token_configured()
            plane_broker_configured = bool(
                secret_value("PLANE_BROKER_AGENT_TOKEN")
                and secret_value("PLANE_BROKER_CI_TOKEN")
            )
            body = {
                "status": "ok",
                "queue_depth": depth,
                "queue_oldest_age_seconds": round(float(oldest), 3),
                "last_success_at": last_success_at,
                "last_error": _redact(last_error) if last_error else None,
                "worker_alive": w.is_alive(),
                "poller_alive": poller_alive,
                "poller_last_success_at": poller_last_success_at,
                "poller_last_error": _redact(poller_last_error) if poller_last_error else None,
                "approval_configured": approval_configured,
                "api_configured": api_configured,
                "plane_broker_configured": plane_broker_configured,
                "pending_actions": pending_actions,
                "pending_interactions": pending_interactions,
                "secrets_loaded": bool(secrets_loaded),
                "secrets_last_success_at": secrets_last_success_at,
                "secrets_last_error": _redact(secrets_last_error) if secrets_last_error else None,
            }
        except Exception as exc:
            body = {
                "status": "ok",
                "queue_depth": 0,
                "queue_oldest_age_seconds": 0.0,
                "last_success_at": None,
                "last_error": _redact(type(exc).__name__),
                "worker_alive": False,
                "poller_alive": False,
                "poller_last_success_at": None,
                "poller_last_error": None,
                "approval_configured": False,
                "api_configured": False,
                "plane_broker_configured": False,
                "pending_actions": 0,
                "pending_interactions": 0,
                "secrets_loaded": False,
                "secrets_last_success_at": None,
                "secrets_last_error": _redact(type(exc).__name__),
            }
        self._reply(200, body)

    def _api_token_ok(self) -> bool:
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return False
        token = header[7:].strip()
        expected = secret_value("NOTIFY_API_TOKEN")
        if not token or not expected:
            return False
        return hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8"))

    def _require_api_client(self):
        if not self._api_token_ok():
            self._reply(401, {"error": "unauthorized"})
            return None
        client_id = (self.headers.get("X-Notify-Client-Id") or "").strip()
        if not CLIENT_ID_RE.fullmatch(client_id):
            self._reply(401, {"error": "client identity required"})
            return None
        client = get_interactions().get_client(client_id)
        if not client or client.get("status") != "active":
            self._reply(401, {"error": "invalid client"})
            return None
        return client

    def _read_api_json(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._reply(400, {"error": "invalid body"})
            return None
        if length < 0 or length > 262144:
            self._reply(400, {"error": "invalid body"})
            return None
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            self._reply(400, {"error": "invalid json"})
            return None
        if not isinstance(data, dict):
            self._reply(400, {"error": "invalid body"})
            return None
        return data

    def _plane_broker_role(self) -> str:
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return ""
        token = header[7:].strip()
        if not token:
            return ""
        for role, secret_name in (
            ("agent", "PLANE_BROKER_AGENT_TOKEN"),
            ("ci", "PLANE_BROKER_CI_TOKEN"),
        ):
            expected = secret_value(secret_name)
            if expected and hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
                return role
        return ""

    def _handle_plane_broker_post(self, parsed):
        if parsed.path not in (
            PLANE_BROKER_COMMENT_PATH,
            PLANE_BROKER_TICKET_ENSURE_PATH,
            PLANE_BROKER_TICKET_START_PATH,
        ):
            self._drain_api_body()
            self._reply(404, {"error": "not found"})
            return
        role = self._plane_broker_role()
        if not role:
            self._drain_api_body()
            self._reply(401, {"error": "unauthorized"})
            return
        data = self._read_api_json()
        if data is None:
            return
        try:
            if parsed.path == PLANE_BROKER_COMMENT_PATH:
                event = str(data.get("event") or "").strip().lower()
                status, body = _plane_broker_post_comments(event, data, role)
            elif parsed.path == PLANE_BROKER_TICKET_ENSURE_PATH:
                status, body = _plane_broker_ticket_ensure(data, role)
            else:
                status, body = _plane_broker_ticket_start(data, role)
        except PlaneBrokerError as exc:
            self._reply(exc.status, {"error": exc.message})
            return
        except PermissionError:
            self._reply(403, {"error": "event not allowed for token role"})
            return
        except ValueError as exc:
            self._reply(400, {"error": str(exc)})
            return
        except Exception as exc:
            self.log_message("ERROR plane broker: %s", _redact(exc))
            self._reply(502, {"error": "plane broker error"})
            return
        self._reply(status, body)

    def _drain_api_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if 0 < length <= 262144:
            self.rfile.read(length)

    def _api_register_client(self):
        if not self._api_token_ok():
            self._drain_api_body()
            self._reply(401, {"error": "unauthorized"})
            return
        body = self._read_api_json()
        if body is None:
            return
        name = body.get("name")
        if not isinstance(name, str) or not CLIENT_NAME_RE.fullmatch(name):
            self._reply(400, {"error": "invalid client name"})
            return
        try:
            client, created = get_interactions().register_client(name, time.time())
        except Exception:
            self._reply(503, {"error": "client store unavailable"})
            return
        self._reply(201 if created else 200, {
            "ok": True,
            "created": bool(created),
            "client_id": client["client_id"],
            "client": client,
        })

    def _api_create_interaction(self):
        client = self._require_api_client()
        if client is None:
            self._drain_api_body()
            return
        body = self._read_api_json()
        if body is None:
            return
        client_id = client["client_id"]
        chat_id = secret_value("TELEGRAM_CHAT_ID")
        if not secret_value("TELEGRAM_BOT_TOKEN") or not chat_id:
            self._reply(503, {"error": "telegram not configured"})
            return
        try:
            text, url_buttons = _render_interaction_message(body.get("message"))
            spec = validate_interaction_response(body.get("response"))
        except PayloadError as exc:
            self._reply(400, {"error": str(exc)})
            return
        request_id = body.get("request_id") or self.headers.get("Idempotency-Key")
        if not request_id:
            request_id = uuid.uuid4().hex
        if not isinstance(request_id, str) or not INTERACTION_REQUEST_ID_RE.fullmatch(request_id):
            self._reply(400, {"error": "invalid request_id"})
            return
        callback_id = body.get("callback_id")
        if callback_id is not None:
            if not isinstance(callback_id, str) or not INTERACTION_CALLBACK_ID_RE.fullmatch(callback_id):
                self._reply(400, {"error": "invalid callback_id"})
                return
        prompt = spec.get("prompt") or ""
        if prompt:
            text = (text + "\n" + esc(prompt))[:4000]
        if spec["type"] == "text" and url_buttons:
            links = "\n".join(
                f'<a href="{esc(url)}">{esc(label)}</a>' for label, url in url_buttons
            )
            text = (text + "\n" + links)[:4000]
        now = time.time()
        expires_at = now + float(spec["ttl_seconds"])
        store = get_interactions()
        try:
            record, created, tokens = store.create_interaction(
                client_id,
                request_id,
                text,
                spec,
                chat_id,
                now,
                expires_at,
                callback_id=callback_id,
            )
        except InteractionConflict:
            self._reply(409, {"error": "request_id owned by another client"})
            return
        except Exception as exc:
            self._reply(503, {"error": "interaction store unavailable"})
            return
        if not created:
            self._reply(200, {"ok": True, "created": False, "interaction": record})
            return

        if spec["type"] == "text":
            reply_markup = {"force_reply": True, "selective": True}
        elif spec["type"] == "choice":
            rows = []
            for option in spec.get("options") or []:
                token = tokens.get(option["id"])
                if not token:
                    continue
                rows.append([{
                    "text": option["label"],
                    "callback_data": f"ir1:{token}",
                }])
            for label, url in url_buttons:
                rows.append([{"text": label, "url": url}])
            reply_markup = {"inline_keyboard": rows} if rows else None
        else:
            rows = [[{"text": label, "url": url}] for label, url in url_buttons]
            reply_markup = {"inline_keyboard": rows} if rows else None

        try:
            entry = get_queue().enqueue(
                "/notify-api/v1/interactions",
                text,
                reply_markup=reply_markup,
                interaction_id=request_id,
            )
        except QueueFull:
            store.delete_interaction(request_id)
            self._reply(503, {"ok": False, "error": "queue full"})
            return
        except Exception as exc:
            store.delete_interaction(request_id)
            self.log_message(
                "ERROR interaction enqueue failed request_id=%s error=%s",
                request_id,
                _redact(f"{type(exc).__name__}: {exc}")[:200],
            )
            self._reply(503, {"ok": False, "error": "queue unavailable"})
            return
        try:
            get_worker().wake()
        except Exception:
            pass
        self.log_message(
            "interaction queued request_id=%s client_id=%s type=%s text_len=%d",
            request_id,
            client_id,
            spec["type"],
            len(text),
        )
        self._reply(201, {
            "ok": True,
            "created": True,
            "request_id": request_id,
            "status": record["status"],
            "interaction": record,
            "queue_id": entry["id"],
        })

    def _api_cancel_interaction(self, request_id: str):
        client = self._require_api_client()
        if client is None:
            self._drain_api_body()
            return
        client_id = client["client_id"]
        store = get_interactions()
        record = store.get_interaction(request_id, now=time.time())
        if record is None:
            self._reply(404, {"error": "not found"})
            return
        if record["client_id"] != client_id:
            self._reply(403, {"error": "forbidden"})
            return
        updated, result = store.cancel_interaction(request_id, client_id, time.time())
        if updated is None:
            self._reply(404, {"error": "not found"})
            return
        if result in ("unknown",):
            self._reply(404, {"error": "not found"})
            return
        self._reply(200, {"ok": True, "interaction": updated})
        return

    def _api_ack_response(self, response_id: str, action: str):
        client = self._require_api_client()
        if client is None:
            self._drain_api_body()
            return
        client_id = client["client_id"]
        body = self._read_api_json()
        if body is None:
            return
        lease_token = body.get("lease_token")
        if not isinstance(lease_token, str) or not lease_token:
            self._reply(400, {"error": "lease_token required"})
            return
        store = get_interactions()
        response = store.get_response(response_id)
        if response is None:
            self._reply(404, {"error": "not found"})
            return
        if response["client_id"] != client_id:
            self._reply(403, {"error": "forbidden"})
            return
        if action == "ack":
            result = store.ack_response(
                response_id, client_id, lease_token, time.time()
            )
        else:
            result = store.nack_response(
                response_id, client_id, lease_token, time.time()
            )
        if result in ("ok", "acknowledged"):
            self._reply(200, {"ok": True, "response_id": response_id, "status": result})
            return
        if result == "unknown":
            self._reply(404, {"error": "not found"})
            return
        if result == "forbidden":
            self._reply(403, {"error": "forbidden"})
            return
        if result == "lease_mismatch":
            self._reply(409, {"error": "lease mismatch"})
            return
        self._reply(409, {"error": result})

    def _handle_notify_api_post(self, parsed) -> bool:
        path = parsed.path
        if path == "/notify-api/v1/clients/register":
            self._api_register_client()
            return True
        if path == "/notify-api/v1/interactions":
            self._api_create_interaction()
            return True
        match = re.fullmatch(r"/notify-api/v1/interactions/([^/]+)/cancel", path)
        if match:
            self._api_cancel_interaction(urllib.parse.unquote(match.group(1)))
            return True
        match = re.fullmatch(r"/notify-api/v1/responses/([0-9a-f]{32})/(ack|nack)", path)
        if match:
            self._api_ack_response(match.group(1), match.group(2))
            return True
        self._drain_api_body()
        self._reply(404, {"error": "not found"})
        return True

    def _stream_notify_events(self, client_id: str):
        hub = get_hub()
        subscriber = hub.subscribe(client_id)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    event = subscriber.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    continue
                if not isinstance(event, dict):
                    continue
                data = json.dumps(event, separators=(",", ":")).encode("utf-8")
                name = str(event.get("type") or "message").encode("ascii", errors="ignore")
                self.wfile.write(b"event: " + name + b"\ndata: " + data + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            hub.unsubscribe(client_id, subscriber)

    def _handle_notify_api_get(self, parsed):
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)
        client = self._require_api_client()
        if client is None:
            return
        client_id = client["client_id"]
        if path == "/notify-api/v1/events":
            self._stream_notify_events(client_id)
            return
        if path == "/notify-api/v1/interactions":
            state = (query.get("state") or ["open"])[0]
            try:
                limit = int((query.get("limit") or ["100"])[0])
            except ValueError:
                limit = 100
            items = get_interactions().list_interactions(
                client_id, state, limit, now=time.time()
            )
            self._reply(200, {"ok": True, "interactions": items})
            return

        match = re.fullmatch(r"/notify-api/v1/interactions/([^/]+)", path)
        if match:
            request_id = urllib.parse.unquote(match.group(1))
            record = get_interactions().get_interaction(
                request_id, include_responses=True, now=time.time()
            )
            if record is None:
                self._reply(404, {"error": "not found"})
                return
            if record["client_id"] != client_id:
                self._reply(403, {"error": "forbidden"})
                return
            self._reply(200, {"ok": True, "interaction": record})
            return

        if path == "/notify-api/v1/responses/next":
            try:
                wait = max(0.0, min(float((query.get("wait") or ["0"])[0]), 30.0))
            except ValueError:
                wait = 0.0
            try:
                lease_seconds = max(5.0, min(float((query.get("lease_seconds") or ["60"])[0]), 3600.0))
            except ValueError:
                lease_seconds = 60.0
            try:
                limit = max(1, min(int((query.get("limit") or ["1"])[0]), 50))
            except ValueError:
                limit = 1
            store = get_interactions()
            deadline = time.time() + wait
            events = []
            while True:
                events = store.claim_responses(
                    client_id, lease_seconds, limit, time.time()
                )
                if events or time.time() >= deadline or wait <= 0:
                    break
                time.sleep(min(0.25, max(0.0, deadline - time.time())))
            self._reply(200, {"ok": True, "responses": events})
            return

        self._reply(404, {"error": "not found"})

    def _serve_file_bytes(self, path: str, content_type: str):
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError:
            self._reply(404, {"error": "not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _serve_install_script(self):
        self._serve_file_bytes(INSTALL_SCRIPT_PATH, "text/x-shellscript; charset=utf-8")

    def _serve_client_file(self, name: str):
        filename = CLIENT_FILES.get(name)
        if filename is None:
            self._reply(404, {"error": "not found"})
            return
        self._serve_file_bytes(os.path.join(os.path.dirname(__file__), filename), "text/plain; charset=utf-8")

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/install.sh":
            self._serve_install_script()
            return
        if path.startswith("/notify-api/v1/client/"):
            self._serve_client_file(path[len("/notify-api/v1/client/"):])
            return
        if path.startswith("/notify-api/v1/"):
            self._handle_notify_api_get(parsed)
            return
        if path == "/health":
            self._health()
            return

        m = BOOTSTRAP_STATUS_RE.fullmatch(path)
        if m:
            status, body = bootstrap_status_for_queue(m.group(1))
            self._reply(status, body)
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
            self._drain_api_body()
            self._reply(405, {"error": "read-only endpoint"})
            return

        if parsed.path == "/internal/plane-key":
            self._deliver_plane_key()
            return

        if parsed.path.startswith("/plane-broker/"):
            self._handle_plane_broker_post(parsed)
            return

        if parsed.path.startswith("/notify-api/v1/") and self._handle_notify_api_post(parsed):
            return

        if not self._authorized(parsed):
            self._drain_api_body()
            self._reply(401, {"error": "unauthorized"})
            return

        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(min(length, 262144)) if length > 0 else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            data = {"message": raw.decode("utf-8", errors="replace")}

        route = parsed.path
        if route not in KNOWN_WEBHOOK_ROUTES:
            self._reply(404, {"error": "unknown route"})
            return
        try:
            rendered = render_webhook(route, data)
        except Exception as exc:
            self.log_message("ERROR rendering notification: %s", _redact(exc))
            self._reply(400, {"error": "invalid payload"})
            return
        text = rendered["text"]

        created_action_ids = []
        buttons = []
        try:
            for spec in rendered["buttons"]:
                if spec["type"] == "url":
                    buttons.append({"text": spec["label"], "url": spec["url"]})
                elif spec["type"] == "callback":
                    action_record = get_actions().create(
                        action=spec["action"],
                        params=spec["params"],
                        message_text=text,
                    )
                    action_id = action_record["id"]
                    created_action_ids.append(action_id)
                    buttons.append({
                        "text": spec["label"],
                        "callback_data": f"{CALLBACK_DATA_PREFIX}{action_id}",
                    })
            reply_markup = (
                {"inline_keyboard": [[button] for button in buttons]}
                if buttons
                else None
            )
            queue = get_queue()
            entry = queue.enqueue(
                route,
                text,
                reply_markup=reply_markup,
                action_ids=created_action_ids or None,
            )
        except QueueFull:
            for action_id in created_action_ids:
                try:
                    get_actions().delete(action_id)
                except Exception:
                    pass
            self.log_message("ERROR queue full route=%s", route)
            self._reply(503, {"ok": False, "error": "queue full"})
            return
        except Exception as exc:
            for action_id in created_action_ids:
                try:
                    get_actions().delete(action_id)
                except Exception:
                    pass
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
            "enqueued id=%s route=%s text_len=%d buttons=%d",
            entry["id"],
            route,
            len(text),
            len(buttons),
        )
        self._reply(200, {
            "ok": True,
            "route": route,
            "queued": True,
            "id": entry["id"],
        })

    def _deliver_plane_key(self):
        if not self._header_authorized():
            self._drain_api_body()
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
    _secrets = get_secrets()
    if not _secrets.load_once():
        _log("starting with empty secrets; background refresh will retry")
    _secrets.start()
    _queue = get_queue()
    _actions = get_actions()
    _interactions = get_interactions()
    _worker = get_worker()
    _poller = get_poller()
    _worker.start()
    if TELEGRAM_POLLING_ENABLED:
        _poller.start()
    print(f"[notify-router] listening on :{PORT}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
