#!/usr/bin/env python3
"""Client-side notify-router runtime embedded in a consumer container.

The first start registers the declared client name with notify-router using the
shared NOTIFY_API_TOKEN and persists the server-issued client_id in a volume
state file. Later starts reuse that identity. The tool registers local callbacks
or allowlisted actions by callback_id; responses are received over SSE with a
long-poll fallback and executed locally as the container's service user.
"""
import json
import os
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from notify_client import NotifyClient, NotifyClientError


class NotifyAgent:
    def __init__(
        self,
        base_url: str,
        client_name: str,
        token: str,
        state_path: str = "/var/lib/notify-client/client-id",
        callbacks=None,
        actions=None,
        default_handler=None,
        allowed_http_hosts=None,
        timeout: float = 10.0,
        poll_wait: float = 25.0,
        poll_fallback_seconds: float = 30.0,
        reconnect_seconds: float = 2.0,
        lease_seconds: float = 60.0,
        stream_timeout: float = 20.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.client_name = client_name
        self.token = token
        self.state_path = state_path
        self.default_handler = default_handler
        self.allowed_http_hosts = {
            str(host).strip().lower() for host in (allowed_http_hosts or []) if str(host).strip()
        }
        self.poll_wait = max(0.0, float(poll_wait))
        self.poll_fallback_seconds = max(1.0, float(poll_fallback_seconds))
        self.reconnect_seconds = max(0.1, float(reconnect_seconds))
        self.lease_seconds = max(5.0, float(lease_seconds))
        self.stream_timeout = max(5.0, float(stream_timeout))
        self._callbacks = {}
        self._actions = {}
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._stream_thread = None
        self._stream_connected = False
        self.last_stream_error = None
        self.last_event = None
        if callbacks:
            for callback_id, handler in callbacks.items():
                self.register_callback(callback_id, handler)
        if actions:
            for action_id, spec in actions.items():
                self.register_action(action_id, spec)
        self.client_id = self._load_or_register_client()
        self.client = NotifyClient(self.base_url, self.client_id, token, timeout=timeout)

    def _read_client_id(self):
        try:
            with open(self.state_path, "r", encoding="utf-8") as fh:
                value = fh.read().strip()
        except FileNotFoundError:
            return None
        if not value:
            raise RuntimeError(f"empty client identity file: {self.state_path}")
        return value

    def _persist_client_id(self, client_id: str):
        directory = os.path.dirname(self.state_path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".client-id.")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(client_id + "\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.state_path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _load_or_register_client(self) -> str:
        client_id = self._read_client_id()
        if client_id:
            return client_id
        try:
            result = NotifyClient.register(
                self.base_url,
                self.token,
                self.client_name,
                timeout=10.0,
            )
            client_id = result.get("client_id") if isinstance(result, dict) else None
        except NotifyClientError as exc:
            raise RuntimeError(f"notify-router client registration failed: {exc}") from None
        if not isinstance(client_id, str) or not client_id:
            raise RuntimeError("notify-router registration returned no client_id")
        try:
            self._persist_client_id(client_id)
        except OSError as exc:
            raise RuntimeError(
                "client_id is not provisioned; run notify_provision as root "
                f"(cannot write {self.state_path}: {type(exc).__name__})"
            ) from None
        return client_id

    def register_callback(self, callback_id: str, handler):
        if not isinstance(callback_id, str) or not callback_id:
            raise ValueError("callback_id must be a non-empty string")
        if not callable(handler):
            raise TypeError("callback handler must be callable")
        with self._lock:
            self._callbacks[callback_id] = handler

    def register_action(self, callback_id: str, spec: dict):
        if not isinstance(callback_id, str) or not callback_id:
            raise ValueError("callback_id must be a non-empty string")
        if not isinstance(spec, dict) or spec.get("type") not in ("webhook", "command"):
            raise ValueError("action spec must be type webhook or command")
        with self._lock:
            self._actions[callback_id] = dict(spec)

    def unregister_callback(self, callback_id: str):
        with self._lock:
            self._callbacks.pop(callback_id, None)
            self._actions.pop(callback_id, None)

    def create_interaction(
        self,
        message: dict,
        response=None,
        request_id: str = None,
        idempotency_key: str = None,
        callback_id: str = None,
    ):
        return self.client.create_interaction(
            message,
            response=response,
            request_id=request_id,
            idempotency_key=idempotency_key,
            callback_id=callback_id,
        )

    def is_stream_connected(self) -> bool:
        with self._lock:
            return self._stream_connected

    def _set_stream_state(self, connected: bool, error=None):
        with self._lock:
            self._stream_connected = connected
            self.last_stream_error = error

    def _execute_action(self, spec: dict, response: dict):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            raise PermissionError(
                "notify-client actions must run as the low-privilege notifier user, not root"
            )
        kind = spec.get("type")
        if kind == "webhook":
            parsed = urllib.parse.urlparse(str(spec.get("url") or ""))
            if parsed.scheme != "https" or not parsed.hostname:
                raise ValueError("webhook action requires an https URL")
            if not self.allowed_http_hosts or parsed.hostname.lower() not in self.allowed_http_hosts:
                raise PermissionError(f"webhook host not allowed: {parsed.hostname}")
            method = str(spec.get("method") or "POST").upper()
            if method not in ("POST", "PUT", "PATCH"):
                raise ValueError("webhook action method must be POST, PUT or PATCH")
            headers = {"Content-Type": "application/json", "Accept": "application/json"}
            extra_headers = spec.get("headers")
            if extra_headers is not None:
                if not isinstance(extra_headers, dict):
                    raise ValueError("webhook action headers must be a mapping")
                for key, value in extra_headers.items():
                    if not isinstance(key, str) or not key or not isinstance(value, str):
                        raise ValueError("webhook action headers must be string pairs")
                    headers[key] = value
            body = json.dumps(response, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                str(spec.get("url")),
                data=body,
                headers=headers,
                method=method,
            )
            with urllib.request.urlopen(req, timeout=float(spec.get("timeout", 10.0))) as resp:
                if not 200 <= resp.status < 300:
                    raise RuntimeError(f"webhook action HTTP {resp.status}")
                resp.read(65536)
            return True
        if kind == "command":
            argv = spec.get("argv")
            if not isinstance(argv, list) or not argv or not all(isinstance(item, str) and item for item in argv):
                raise ValueError("command action requires a non-empty argv list")
            timeout = max(1.0, min(float(spec.get("timeout", 30.0)), 300.0))
            env = dict(os.environ)
            env.update({
                "NOTIFY_CLIENT_ID": self.client_id,
                "NOTIFY_RESPONSE_ID": str(response.get("response_id") or ""),
                "NOTIFY_CALLBACK_ID": str(response.get("callback_id") or ""),
            })
            completed = subprocess.run(
                argv,
                input=json.dumps(response, ensure_ascii=False).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
                shell=False,
                env=env,
            )
            if completed.returncode != 0:
                raise RuntimeError(f"command action exited with status {completed.returncode}")
            return True
        raise ValueError(f"unsupported action type: {kind!r}")

    def _dispatch(self, response: dict):
        callback_id = response.get("callback_id") if isinstance(response, dict) else None
        with self._lock:
            handler = self._callbacks.get(callback_id) if callback_id else None
            action_spec = self._actions.get(callback_id) if callback_id else None
        if handler is not None:
            return handler(response)
        if action_spec is not None:
            return self._execute_action(action_spec, response)
        if self.default_handler is not None:
            return self.default_handler(response)
        raise LookupError(f"no callback or action registered for callback_id={callback_id!r}")

    def process_once(self, wait=None, lease_seconds=None, limit: int = 10):
        wait_value = self.poll_wait if wait is None else wait
        lease_value = self.lease_seconds if lease_seconds is None else lease_seconds
        return self.client.process_once(
            self._dispatch,
            wait=wait_value,
            lease_seconds=lease_value,
            limit=limit,
        )

    def _on_stream_event(self, event_name: str, payload: dict):
        with self._lock:
            self.last_event = payload
        self._wake.set()

    def _consume_stream(self):
        url = f"{self.base_url}/notify-api/v1/events"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "text/event-stream",
                "X-Notify-Client-Id": self.client_id,
            },
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=self.stream_timeout) as resp:
            if resp.status != 200:
                raise RuntimeError(f"events stream HTTP {resp.status}")
            self._set_stream_state(True, None)
            self._wake.set()
            event_name = "message"
            data_lines = []
            while not self._stop.is_set():
                raw = resp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line == "":
                    if data_lines:
                        data = "\n".join(data_lines)
                        try:
                            payload = json.loads(data)
                        except Exception:
                            payload = {"raw": data}
                        self._on_stream_event(event_name, payload if isinstance(payload, dict) else {})
                    event_name = "message"
                    data_lines = []
                elif line.startswith(":"):
                    continue
                elif line.startswith("event:"):
                    event_name = line[6:].strip() or "message"
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip(" "))

    def _stream_loop(self):
        while not self._stop.is_set():
            try:
                self._consume_stream()
                self._set_stream_state(False, None)
            except Exception as exc:
                self._set_stream_state(False, f"{type(exc).__name__}: {exc}")
            if self._stop.wait(self.reconnect_seconds):
                break

    def start(self):
        with self._lock:
            if self._stream_thread is not None and self._stream_thread.is_alive():
                return
            self._stop.clear()
            self._stream_thread = threading.Thread(
                target=self._stream_loop,
                name="notify-agent-stream",
                daemon=True,
            )
            self._stream_thread.start()

    def stop(self, timeout: float = 5.0):
        self._stop.set()
        self._wake.set()
        thread = self._stream_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout)

    def serve(self, stop_event=None, poll_fallback_seconds=None):
        fallback = (
            self.poll_fallback_seconds
            if poll_fallback_seconds is None
            else max(1.0, float(poll_fallback_seconds))
        )
        if stop_event is not None:
            def _forward_stop():
                stop_event.wait()
                self._wake.set()
            threading.Thread(
                target=_forward_stop,
                name=f"notify-agent-stop-{self.client_name}",
                daemon=True,
            ).start()
        self.start()
        try:
            while not self._stop.is_set() and not (
                stop_event is not None and stop_event.is_set()
            ):
                try:
                    if self.is_stream_connected():
                        self._wake.wait(timeout=fallback)
                        self._wake.clear()
                        results = self.process_once(wait=0, limit=10)
                    else:
                        results = self.process_once(wait=self.poll_wait, limit=10)
                    errors = [
                        item for item in results
                        if isinstance(item, dict) and item.get("status") == "error"
                    ]
                    if errors:
                        if self._stop.wait(min(5.0, self.reconnect_seconds)):
                            break
                except Exception:
                    if self._stop.wait(self.reconnect_seconds):
                        break
        finally:
            self.stop()


class LocalNotifyHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _reply(self, code: int, body: dict):
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            self._reply(200, {"ok": True, "clients": sorted(self.server.agents)})
            return
        self._reply(404, {"error": "not found"})

    def _parse_body(self):
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length < 0 or length > 262144:
                raise ValueError("bad length")
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8") or "{}")
        except Exception:
            self._reply(400, {"error": "invalid json"})
            return None
        if not isinstance(body, dict):
            self._reply(400, {"error": "invalid body"})
            return None
        return body

    def _select_agent(self, body):
        agents = self.server.agents
        name = body.get("client_name")
        if name:
            agent = agents.get(name)
        elif len(agents) == 1:
            agent = next(iter(agents.values()))
        else:
            agent = agents.get("devtools-ntfy-client")
        if agent is None:
            self._reply(404, {"error": "client not found"})
        return agent

    def _message_from_body(self, body):
        message = body.get("message")
        if not isinstance(message, dict):
            message = {
                key: body[key]
                for key in ("title", "summary", "status", "fields", "buttons")
                if key in body
            }
            if "message" in body and "summary" not in message:
                message["summary"] = body["message"]
        return message

    def _handle_request(self, body):
        agent = self._select_agent(body)
        if agent is None:
            return
        message = self._message_from_body(body)
        response_spec = body.get("response") or {"type": "choice", "options": []}
        try:
            timeout = float(body.get("timeout_seconds", 300))
        except (TypeError, ValueError):
            timeout = 300.0
        timeout = max(5.0, min(timeout, 3600.0))
        local_id = f"local-{uuid.uuid4().hex}"
        done = threading.Event()
        holder = {}

        def handler(response):
            holder["response"] = response
            done.set()
            return True

        agent.register_callback(local_id, handler)
        request_id = body.get("request_id")
        try:
            created = agent.create_interaction(
                message,
                response=response_spec,
                request_id=request_id,
                idempotency_key=body.get("idempotency_key"),
                callback_id=local_id,
            )
            request_id = created.get("request_id") or request_id
            if not done.wait(timeout):
                try:
                    if request_id:
                        agent.client.cancel_interaction(request_id)
                except Exception:
                    pass
                self._reply(408, {"ok": False, "error": "timeout", "request_id": request_id})
                return
            self._reply(200, {
                "ok": True,
                "request_id": request_id,
                "response": holder.get("response") or {},
            })
        except Exception as exc:
            self._reply(502, {"ok": False, "error": f"request failed: {type(exc).__name__}"})
        finally:
            agent.unregister_callback(local_id)

    def do_POST(self):
        if self.path == "/notify":
            body = self._parse_body()
            if body is None:
                return
            agent = self._select_agent(body)
            if agent is None:
                return
            message = self._message_from_body(body)
            response = body.get("response") or {"type": "none"}
            try:
                result = agent.create_interaction(
                    message,
                    response=response,
                    request_id=body.get("request_id"),
                    idempotency_key=body.get("idempotency_key"),
                    callback_id=body.get("callback_id"),
                )
            except Exception as exc:
                self._reply(502, {"error": f"notify-router request failed: {type(exc).__name__}"})
                return
            self._reply(202, result)
            return
        if self.path == "/request":
            body = self._parse_body()
            if body is None:
                return
            self._handle_request(body)
            return
        self._reply(404, {"error": "not found"})


def start_local_api(agents, host: str, port: int):
    server = ThreadingHTTPServer((host, int(port)), LocalNotifyHandler)
    server.agents = {agent.client_name: agent for agent in agents}
    thread = threading.Thread(target=server.serve_forever, name="notify-local-api", daemon=True)
    thread.start()
    return server


def run_agents(agents, local_port=None):
    local_server = None
    if local_port:
        local_server = start_local_api(agents, "0.0.0.0", int(local_port))
    stop = threading.Event()
    threads = []
    for agent in agents:
        thread = threading.Thread(
            target=agent.serve,
            kwargs={"stop_event": stop},
            name=f"notify-agent-{agent.client_name}",
            daemon=True,
        )
        thread.start()
        threads.append(thread)
    try:
        while any(thread.is_alive() for thread in threads):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for thread in threads:
            thread.join(timeout=10)
        if local_server is not None:
            local_server.shutdown()
            local_server.server_close()


if __name__ == "__main__":
    import argparse
    from notify_config import build_agent_from_config, load_agent_configs_dir

    parser = argparse.ArgumentParser(description="Run notify-client from YAML action mapper config(s)")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--config",
        default=None,
        help="path to one notify-client YAML config (default /etc/notify-client/notify-client.yaml)",
    )
    group.add_argument(
        "--config-dir",
        default=None,
        help="directory of <client-name>.yaml configs, one per client",
    )
    parser.add_argument(
        "--local-port",
        type=int,
        default=int(os.environ.get("NOTIFY_LOCAL_PORT", "0") or "0"),
        help="optional localhost-facing HTTP API port for outbound notifications",
    )
    args = parser.parse_args()
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        raise SystemExit("notify-client service must run as the low-privilege notifier user, not root")
    if args.config_dir:
        entries = load_agent_configs_dir(args.config_dir)
        agents = [build_agent_from_config(entry["path"]) for entry in entries]
    else:
        config_path = args.config or "/etc/notify-client/notify-client.yaml"
        agents = [build_agent_from_config(config_path)]
    run_agents(agents, local_port=args.local_port)
