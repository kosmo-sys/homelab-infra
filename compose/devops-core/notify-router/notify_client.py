#!/usr/bin/env python3
"""Small stdlib client library for notify-router interactions API.

A registered client authenticates with the shared NOTIFY_API_TOKEN and its
server-issued X-Notify-Client-Id. Domain actions stay local to the caller.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


class NotifyClientError(RuntimeError):
    def __init__(self, message, status=None, body=None):
        super().__init__(message)
        self.status = status
        self.body = body


def _request_json(method, url, token, payload=None, timeout=10.0, client_id=None):
    data = None
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }
    if client_id:
        headers["X-Notify-Client-Id"] = client_id
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw.decode("utf-8")) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = b""
        try:
            raw = exc.read()
        except Exception:
            pass
        try:
            exc.close()
        except Exception:
            pass
        try:
            body = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            body = {"error": raw.decode("utf-8", errors="replace")[:200]}
        return exc.code, body


class NotifyClient:
    def __init__(self, base_url: str, client_id: str, token: str, timeout: float = 10.0):
        self.base_url = base_url.rstrip("/")
        self.client_id = client_id
        self.token = token
        self.timeout = timeout

    @staticmethod
    def register(base_url: str, token: str, name: str, timeout: float = 10.0):
        status, body = _request_json(
            "POST",
            base_url.rstrip("/") + "/notify-api/v1/clients/register",
            token,
            payload={"name": name},
            timeout=timeout,
        )
        if status >= 300:
            err = body.get("error") if isinstance(body, dict) else body
            raise NotifyClientError(f"register_client failed (HTTP {status}): {err}", status, body)
        return body

    def _request(self, method, path, payload=None, query=None, timeout=None):
        url = self.base_url + path
        if query:
            url += "?" + urllib.parse.urlencode(query)
        status, body = _request_json(
            method,
            url,
            self.token,
            payload=payload,
            timeout=timeout or self.timeout,
            client_id=self.client_id,
        )
        return status, body

    @staticmethod
    def _raise_on_error(status, body, action: str):
        if status >= 300:
            err = body.get("error") if isinstance(body, dict) else body
            raise NotifyClientError(f"{action} failed (HTTP {status}): {err}", status, body)

    def create_interaction(
        self,
        message: dict,
        response=None,
        request_id: str = None,
        idempotency_key: str = None,
        callback_id: str = None,
    ):
        req_id = request_id or idempotency_key or uuid.uuid4().hex
        payload = {
            "request_id": req_id,
            "message": message,
            "response": response or {"type": "none"},
        }
        if callback_id is not None:
            payload["callback_id"] = callback_id
        status, body = self._request("POST", "/notify-api/v1/interactions", payload=payload)
        self._raise_on_error(status, body, "create_interaction")
        return body

    def get_interaction(self, request_id: str):
        path = "/notify-api/v1/interactions/" + urllib.parse.quote(request_id, safe="")
        status, body = self._request("GET", path)
        self._raise_on_error(status, body, "get_interaction")
        return body

    def list_interactions(self, state: str = "open", limit: int = 100):
        query = {"state": state, "limit": str(limit)}
        status, body = self._request("GET", "/notify-api/v1/interactions", query=query)
        self._raise_on_error(status, body, "list_interactions")
        return body.get("interactions", [])

    def claim_next(self, wait: int = 0, lease_seconds: int = 60, limit: int = 1):
        query = {
            "wait": str(int(wait)),
            "lease_seconds": str(int(lease_seconds)),
            "limit": str(int(limit)),
        }
        timeout = max(self.timeout, int(wait) + 10)
        status, body = self._request(
            "GET",
            "/notify-api/v1/responses/next",
            query=query,
            timeout=timeout,
        )
        self._raise_on_error(status, body, "claim_next")
        return body.get("responses", [])

    def ack(self, response_id: str, lease_token: str):
        status, body = self._request(
            "POST",
            f"/notify-api/v1/responses/{response_id}/ack",
            payload={"lease_token": lease_token},
        )
        self._raise_on_error(status, body, "ack")
        return body

    def nack(self, response_id: str, lease_token: str):
        status, body = self._request(
            "POST",
            f"/notify-api/v1/responses/{response_id}/nack",
            payload={"lease_token": lease_token},
        )
        self._raise_on_error(status, body, "nack")
        return body

    def cancel_interaction(self, request_id: str):
        path = "/notify-api/v1/interactions/" + urllib.parse.quote(request_id, safe="") + "/cancel"
        status, body = self._request("POST", path, payload={})
        self._raise_on_error(status, body, "cancel_interaction")
        return body

    def process_once(self, handler, wait: int = 0, lease_seconds: int = 60, limit: int = 1):
        """Claim responses, invoke handler(response), ack on success, nack on failure.

        The handler must be idempotent by response_id: a crash after committing
        its domain action but before acking may cause redelivery.
        """
        claimed = self.claim_next(wait=wait, lease_seconds=lease_seconds, limit=limit)
        results = []
        for response in claimed:
            response_id = response["response_id"]
            lease_token = response.get("lease_token", "")
            try:
                result = handler(response)
            except Exception as exc:
                try:
                    self.nack(response_id, lease_token)
                except Exception:
                    pass
                results.append({
                    "response_id": response_id,
                    "status": "error",
                    "error": f"{type(exc).__name__}: {exc}",
                })
                continue
            if result is False:
                self.nack(response_id, lease_token)
                results.append({"response_id": response_id, "status": "nacked"})
            else:
                self.ack(response_id, lease_token)
                results.append({"response_id": response_id, "status": "acked"})
        return results

    def serve(self, handler, stop_event=None, wait: int = 25, lease_seconds: int = 60):
        """Continuously poll and handle responses. Caller owns domain logic."""
        while not (stop_event is not None and stop_event.is_set()):
            try:
                self.process_once(handler, wait=wait, lease_seconds=lease_seconds, limit=1)
            except Exception:
                if stop_event is not None:
                    stop_event.wait(2)
                else:
                    time.sleep(2)
