#!/usr/bin/env python3
"""Infisical runtime secret loader for notify-router.

Secrets are fetched with a dedicated machine identity (Universal Auth) and kept
in memory only. Nothing is persisted to disk. The only local configuration is
the machine identity bootstrap (client id/secret) and non-secret settings.
"""
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

KNOWN_SECRET_KEYS = (
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_CHAT_ID",
    "TELEGRAM_WEBHOOK_SHARED_SECRET",
    "JENKINS_API_USER",
    "JENKINS_API_TOKEN",
    "TELEGRAM_ALLOWED_USER_IDS",
    "NOTIFY_API_TOKEN",
    "PLANE_BROKER_AGENT_TOKEN",
    "PLANE_BROKER_CI_TOKEN",
)

DEFAULT_INFISICAL_DOMAIN = "https://infisical.kosmosys.work"
DEFAULT_INFISICAL_PROJECT_ID = "2865228d-f2a2-4261-b6e7-cbce50edaeae"
DEFAULT_INFISICAL_ENV = "prod"
DEFAULT_INFISICAL_SECRET_PATH = "/"


class InfisicalError(RuntimeError):
    pass


def _http_json(method: str, url: str, headers: dict, payload=None, timeout: float = 10.0):
    data = None
    request_headers = dict(headers)
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        request_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            raw = resp.read(2 << 20)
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
        raise InfisicalError(f"Infisical HTTP {exc.code}") from None
    except Exception as exc:
        raise InfisicalError(f"Infisical request failed: {type(exc).__name__}") from None
    if status >= 300:
        raise InfisicalError(f"Infisical HTTP {status}")
    if not raw:
        return {}
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except Exception:
        raise InfisicalError("Infisical returned invalid JSON") from None


def _parse_secret_list(body) -> dict:
    values = {}
    items = None
    if isinstance(body, dict):
        items = body.get("secrets")
        if items is None and isinstance(body.get("secret"), list):
            items = body.get("secret")
    elif isinstance(body, list):
        items = body
    if not isinstance(items, list):
        return values
    for item in items:
        if not isinstance(item, dict):
            continue
        key = item.get("secretKey", item.get("key"))
        if not isinstance(key, str) or not key:
            continue
        if "secretValue" in item:
            value = item.get("secretValue")
        else:
            value = item.get("value")
        if value is None:
            continue
        values[key] = str(value)
    return values


def fetch_infisical_secrets(
    domain: str,
    client_id: str,
    client_secret: str,
    project_id: str,
    env_slug: str,
    secret_path: str,
    timeout: float = 10.0,
) -> dict:
    domain = (domain or DEFAULT_INFISICAL_DOMAIN).rstrip("/")
    if not client_id or not client_secret:
        raise InfisicalError("INFISICAL_CLIENT_ID/INFISICAL_CLIENT_SECRET not configured")
    if not project_id:
        raise InfisicalError("INFISICAL_PROJECT_ID not configured")
    login = _http_json(
        "POST",
        f"{domain}/api/v1/auth/universal-auth/login",
        {},
        payload={"clientId": client_id, "clientSecret": client_secret},
        timeout=timeout,
    )
    token = login.get("accessToken") if isinstance(login, dict) else None
    if not token:
        raise InfisicalError("Infisical login returned no accessToken")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    attempts = [
        (
            "v3",
            f"{domain}/api/v3/secrets/raw?"
            + urllib.parse.urlencode({
                "workspaceId": project_id,
                "environment": env_slug,
                "secretPath": secret_path,
            }),
        ),
        (
            "v4",
            f"{domain}/api/v4/secrets?"
            + urllib.parse.urlencode({
                "projectId": project_id,
                "environment": env_slug,
                "secretPath": secret_path,
            }),
        ),
    ]
    last_error = "Infisical secret list failed"
    for _name, url in attempts:
        try:
            body = _http_json("GET", url, headers, timeout=timeout)
        except InfisicalError as exc:
            last_error = str(exc)
            continue
        parsed = _parse_secret_list(body)
        if parsed:
            return parsed
        if isinstance(body, dict) and body.get("secrets") == []:
            return {}
    raise InfisicalError(last_error)


class SecretManager:
    def __init__(self, fetch=None, refresh_interval: float = 300.0, clock=None):
        self._fetch = fetch
        self.refresh_interval = max(5.0, float(refresh_interval))
        self.clock = clock or time.time
        self._lock = threading.RLock()
        self._values = {}
        self.loaded = False
        self.last_success_at = None
        self.last_error = None
        self._thread = None
        self._stop = threading.Event()
        self._failures = 0

    def _redact(self, text: str) -> str:
        value = str(text)
        for secret in list(self._values.values()) + [
            os.environ.get("INFISICAL_CLIENT_SECRET", ""),
        ]:
            if secret:
                value = value.replace(str(secret), "[redacted]")
        return value[:500]

    def _default_fetch(self) -> dict:
        return fetch_infisical_secrets(
            os.environ.get("INFISICAL_DOMAIN", DEFAULT_INFISICAL_DOMAIN),
            os.environ.get("INFISICAL_CLIENT_ID", "").strip(),
            os.environ.get("INFISICAL_CLIENT_SECRET", "").strip(),
            os.environ.get("INFISICAL_PROJECT_ID", DEFAULT_INFISICAL_PROJECT_ID).strip(),
            os.environ.get("INFISICAL_ENV", DEFAULT_INFISICAL_ENV).strip(),
            os.environ.get("INFISICAL_SECRET_PATH", DEFAULT_INFISICAL_SECRET_PATH).strip() or "/",
            timeout=float(os.environ.get("INFISICAL_TIMEOUT_SECONDS", "10")),
        )

    def load_once(self) -> bool:
        try:
            data = self._fetch() if self._fetch is not None else self._default_fetch()
            if not isinstance(data, dict):
                raise InfisicalError("Infisical secrets response is not a mapping")
            values = {}
            for key, value in data.items():
                if key in KNOWN_SECRET_KEYS and value is not None:
                    values[key] = str(value).strip()
            with self._lock:
                self._values = values
                self.loaded = True
                self.last_success_at = float(self.clock())
                self.last_error = None
            self._failures = 0
            return True
        except Exception as exc:
            error = self._redact(f"{type(exc).__name__}: {exc}")
            with self._lock:
                self.last_error = error
            print(
                f"[notify-router] Infisical secret refresh failed: {error}",
                flush=True,
            )
            return False

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="notify-secret-refresh",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def _run(self) -> None:
        while not self._stop.is_set():
            if self.loaded:
                if self._stop.wait(self.refresh_interval):
                    break
            ok = self.load_once()
            if not ok:
                wait = min(5.0 * (2 ** min(self._failures, 6)), 300.0)
                self._failures += 1
                if self._stop.wait(wait):
                    break

    def get(self, key: str, default: str = "") -> str:
        with self._lock:
            return self._values.get(key, default)

    def values(self):
        with self._lock:
            return list(self._values.values())

    def update(self, updates: dict) -> None:
        with self._lock:
            for key, value in updates.items():
                if key in KNOWN_SECRET_KEYS and value is not None:
                    self._values[key] = str(value).strip()
            self.loaded = True
            self.last_success_at = float(self.clock())
            self.last_error = None

    def snapshot(self):
        with self._lock:
            return self.loaded, self.last_success_at, self.last_error
