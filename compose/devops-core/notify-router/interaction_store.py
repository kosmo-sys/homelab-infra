#!/usr/bin/env python3
"""Durable SQLite store for notify-router interactions and response events."""
import json
import os
import sqlite3
import threading
import time
import uuid


class InteractionConflict(Exception):
    pass


def _ensure_private_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _chmod_private(path: str) -> None:
    try:
        if os.path.exists(path):
            os.chmod(path, 0o600)
    except OSError:
        pass


class InteractionStore:
    def __init__(self, path: str):
        self.path = path
        self.directory = os.path.dirname(path) or "."
        _ensure_private_dir(self.directory)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA journal_mode=DELETE")
        self._init_schema()
        _chmod_private(path)

    def _ensure_column(self, table: str, column: str, decl: str) -> None:
        columns = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in columns:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS clients (
                    client_id TEXT PRIMARY KEY,
                    name TEXT UNIQUE NOT NULL,
                    uuid TEXT UNIQUE NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS interactions (
                    request_id TEXT PRIMARY KEY,
                    consumer TEXT NOT NULL,
                    client_id TEXT,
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
                    message_id INTEGER,
                    callback_id TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_interactions_consumer_status
                    ON interactions(consumer, status);
                CREATE TABLE IF NOT EXISTS callback_tokens (
                    token TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    option_id TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_callback_tokens_request
                    ON callback_tokens(request_id);
                CREATE TABLE IF NOT EXISTS reply_prompts (
                    chat_id TEXT NOT NULL,
                    message_id INTEGER NOT NULL,
                    request_id TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (chat_id, message_id)
                );
                CREATE INDEX IF NOT EXISTS idx_reply_prompts_request
                    ON reply_prompts(request_id);
                CREATE TABLE IF NOT EXISTS response_events (
                    response_id TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL,
                    consumer TEXT NOT NULL,
                    client_id TEXT,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    received_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    lease_owner TEXT,
                    lease_until REAL,
                    ack_at REAL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    callback_id TEXT
                );
                CREATE INDEX IF NOT EXISTS idx_response_events_consumer_status
                    ON response_events(consumer, status, received_at);
                CREATE INDEX IF NOT EXISTS idx_response_events_request
                    ON response_events(request_id);
                """
            )
            self._ensure_column("interactions", "callback_id", "TEXT")
            self._ensure_column("interactions", "client_id", "TEXT")
            self._ensure_column("response_events", "callback_id", "TEXT")
            self._ensure_column("response_events", "client_id", "TEXT")
            self._conn.execute("UPDATE interactions SET client_id = consumer WHERE client_id IS NULL")
            self._conn.execute("UPDATE response_events SET client_id = consumer WHERE client_id IS NULL")
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_interactions_client_status "
                "ON interactions(client_id, status)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_response_events_client_status "
                "ON response_events(client_id, status, received_at)"
            )
            self._conn.commit()

    def _client_row(self, row) -> dict:
        if row is None:
            return None
        return {
            "client_id": row["client_id"],
            "name": row["name"],
            "uuid": row["uuid"],
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def register_client(self, name: str, now: float):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM clients WHERE name=?", (name,)
            ).fetchone()
            if row is not None:
                return self._client_row(row), False
            uuid_hex = uuid.uuid4().hex
            client_id = f"{name}-{uuid_hex}"
            self._conn.execute(
                "INSERT INTO clients (client_id, name, uuid, status, created_at, updated_at) "
                "VALUES (?, ?, ?, 'active', ?, ?)",
                (client_id, name, uuid_hex, float(now), float(now)),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM clients WHERE client_id=?", (client_id,)
            ).fetchone()
            return self._client_row(row), True

    def get_client(self, client_id: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM clients WHERE client_id=?", (client_id,)
            ).fetchone()
            return self._client_row(row) if row else None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _interaction_row(self, row) -> dict:
        if row is None:
            return None
        try:
            spec = json.loads(row["response_spec_json"])
        except Exception:
            spec = {}
        client_id = row["client_id"] or row["consumer"]
        return {
            "request_id": row["request_id"],
            "client_id": client_id,
            "consumer": client_id,
            "message_text": row["message_text"],
            "response_type": row["response_type"],
            "response": spec,
            "status": row["status"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "expires_at": row["expires_at"],
            "sent_at": row["sent_at"],
            "answered_at": row["answered_at"],
            "chat_id": row["chat_id"],
            "message_id": row["message_id"],
            "callback_id": row["callback_id"],
        }

    def _event_row(self, row, lease_token=None) -> dict:
        if row is None:
            return None
        try:
            payload = json.loads(row["payload_json"])
        except Exception:
            payload = {}
        client_id = row["client_id"] or row["consumer"]
        data = {
            "response_id": row["response_id"],
            "request_id": row["request_id"],
            "client_id": client_id,
            "consumer": client_id,
            "kind": row["kind"],
            "payload": payload,
            "user_id": row["user_id"],
            "received_at": row["received_at"],
            "status": row["status"],
            "attempts": row["attempts"],
            "callback_id": row["callback_id"],
        }
        if row["kind"] == "text":
            data["text"] = payload.get("text", "")
        elif row["kind"] == "choice":
            data["option_id"] = payload.get("option_id")
            data["option_label"] = payload.get("option_label")
        if lease_token is not None:
            data["lease_token"] = lease_token
            data["lease_until"] = row["lease_until"]
        return data

    def get_interaction(self, request_id: str, include_responses: bool = False, now=None) -> dict:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id = ?", (request_id,)
            ).fetchone()
            if row is None:
                return None
            if now is not None and row["status"] in ("queued", "waiting") and float(now) > float(row["expires_at"]):
                self._conn.execute(
                    "UPDATE interactions SET status='expired', updated_at=? WHERE request_id=?",
                    (float(now), request_id),
                )
                self._conn.commit()
                row = self._conn.execute(
                    "SELECT * FROM interactions WHERE request_id = ?", (request_id,)
                ).fetchone()
            record = self._interaction_row(row)
            if include_responses:
                event_rows = self._conn.execute(
                    "SELECT * FROM response_events WHERE request_id = ? ORDER BY received_at ASC",
                    (request_id,),
                ).fetchall()
                responses = []
                for event_row in event_rows:
                    event = self._event_row(event_row)
                    event.pop("status", None)
                    responses.append(event)
                record["responses"] = responses
            return record

    def list_interactions(self, client_id: str, state: str = "open", limit: int = 100, now=None) -> list:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            if now is not None:
                self._conn.execute(
                    "UPDATE interactions SET status='expired', updated_at=? "
                    "WHERE status IN ('queued','waiting') AND expires_at < ?",
                    (float(now), float(now)),
                )
                self._conn.commit()
            if state == "open":
                rows = self._conn.execute(
                    "SELECT * FROM interactions WHERE client_id=? AND status IN ('queued','waiting') "
                    "ORDER BY created_at ASC LIMIT ?",
                    (client_id, limit),
                ).fetchall()
            elif state in ("queued", "sent", "waiting", "answered", "expired", "cancelled"):
                rows = self._conn.execute(
                    "SELECT * FROM interactions WHERE client_id=? AND status=? "
                    "ORDER BY created_at ASC LIMIT ?",
                    (client_id, state, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM interactions WHERE client_id=? ORDER BY created_at ASC LIMIT ?",
                    (client_id, limit),
                ).fetchall()
            return [self._interaction_row(row) for row in rows]

    def create_interaction(
        self,
        client_id: str,
        request_id: str,
        message_text: str,
        response_spec: dict,
        chat_id: str,
        now: float,
        expires_at: float,
        callback_id=None,
    ):
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id = ?", (request_id,)
            ).fetchone()
            if existing is not None:
                existing_client = existing["client_id"] or existing["consumer"]
                if existing_client != client_id:
                    raise InteractionConflict("request_id owned by another client")
                return self._interaction_row(existing), False, {}
            response_type = str(response_spec.get("type") or "none")
            self._conn.execute(
                """
                INSERT INTO interactions (
                    request_id, consumer, client_id, message_text, response_type, response_spec_json,
                    status, created_at, updated_at, expires_at, chat_id, callback_id
                ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)
                """,
                (
                    request_id,
                    client_id,
                    client_id,
                    message_text,
                    response_type,
                    json.dumps(response_spec, ensure_ascii=False, sort_keys=True),
                    float(now),
                    float(now),
                    float(expires_at),
                    str(chat_id),
                    callback_id,
                ),
            )
            tokens = {}
            if response_type == "choice":
                for option in response_spec.get("options") or []:
                    token = uuid.uuid4().hex
                    self._conn.execute(
                        "INSERT INTO callback_tokens (token, request_id, option_id, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        (token, request_id, option["id"], float(now)),
                    )
                    tokens[option["id"]] = token
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id = ?", (request_id,)
            ).fetchone()
            return self._interaction_row(row), True, tokens

    def delete_interaction(self, request_id: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM callback_tokens WHERE request_id=?", (request_id,))
            self._conn.execute("DELETE FROM reply_prompts WHERE request_id=?", (request_id,))
            self._conn.execute("DELETE FROM response_events WHERE request_id=?", (request_id,))
            self._conn.execute("DELETE FROM interactions WHERE request_id=?", (request_id,))
            self._conn.commit()

    def mark_sent(self, request_id: str, message_id, now=None) -> dict:
        now_f = time.time() if now is None else float(now)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id = ?", (request_id,)
            ).fetchone()
            if row is None:
                return None
            if row["status"] != "queued":
                return self._interaction_row(row)
            new_status = "sent" if row["response_type"] == "none" else "waiting"
            self._conn.execute(
                "UPDATE interactions SET status=?, message_id=?, sent_at=?, updated_at=? "
                "WHERE request_id=?",
                (new_status, message_id, now_f, now_f, request_id),
            )
            if row["response_type"] == "text" and message_id is not None and row["chat_id"]:
                self._conn.execute(
                    "INSERT OR REPLACE INTO reply_prompts (chat_id, message_id, request_id, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    (str(row["chat_id"]), int(message_id), request_id, now_f),
                )
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id = ?", (request_id,)
            ).fetchone()
            return self._interaction_row(updated)

    def resolve_reply_prompt(self, chat_id: str, message_id: int):
        with self._lock:
            row = self._conn.execute(
                "SELECT request_id FROM reply_prompts WHERE chat_id=? AND message_id=?",
                (str(chat_id), int(message_id)),
            ).fetchone()
            return row["request_id"] if row else None

    def resolve_callback_token(self, token: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT request_id, option_id FROM callback_tokens WHERE token=?", (token,)
            ).fetchone()
            return dict(row) if row else None

    def get_response(self, response_id: str):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM response_events WHERE response_id=?", (response_id,)
            ).fetchone()
            return self._event_row(row) if row else None

    def _check_available(self, row, now: float):
        if row["status"] == "answered":
            return "answered"
        if row["status"] == "cancelled":
            return "cancelled"
        if row["status"] == "expired":
            return "expired"
        if now > float(row["expires_at"]):
            self._conn.execute(
                "UPDATE interactions SET status='expired', updated_at=? WHERE request_id=?",
                (now, row["request_id"]),
            )
            self._conn.commit()
            return "expired"
        if row["status"] != "waiting":
            return f"status_{row['status']}"
        return None

    def submit_text_response(self, request_id: str, text: str, user_id, now: float):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id=?", (request_id,)
            ).fetchone()
            if row is None:
                return None, "unknown", None
            reason = self._check_available(row, now)
            if reason:
                return None, reason, self._interaction_row(row)
            if row["response_type"] != "text":
                return None, "wrong_response_type", self._interaction_row(row)
            clean = str(text or "").strip()
            if not clean:
                return None, "empty", self._interaction_row(row)
            clean = clean[:4000]
            response_id = uuid.uuid4().hex
            payload = {"text": clean}
            client_id = row["client_id"] or row["consumer"]
            self._conn.execute(
                "INSERT INTO response_events (response_id, request_id, consumer, client_id, callback_id, kind, "
                "payload_json, user_id, received_at, status) "
                "VALUES (?, ?, ?, ?, ?, 'text', ?, ?, ?, 'pending')",
                (
                    response_id,
                    request_id,
                    client_id,
                    client_id,
                    row["callback_id"],
                    json.dumps(payload, ensure_ascii=False),
                    str(user_id),
                    float(now),
                ),
            )
            self._conn.execute(
                "UPDATE interactions SET status='answered', answered_at=?, updated_at=? "
                "WHERE request_id=?",
                (float(now), float(now), request_id),
            )
            self._conn.execute(
                "DELETE FROM reply_prompts WHERE request_id=?", (request_id,)
            )
            self._conn.commit()
            event_row = self._conn.execute(
                "SELECT * FROM response_events WHERE response_id=?", (response_id,)
            ).fetchone()
            updated = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id=?", (request_id,)
            ).fetchone()
            return self._event_row(event_row), "ok", self._interaction_row(updated)

    def submit_choice_response(self, token: str, user_id, now: float):
        with self._lock:
            token_row = self._conn.execute(
                "SELECT request_id, option_id FROM callback_tokens WHERE token=?", (token,)
            ).fetchone()
            if token_row is None:
                return None, "unknown", None
            request_id = token_row["request_id"]
            option_id = token_row["option_id"]
            row = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id=?", (request_id,)
            ).fetchone()
            if row is None:
                return None, "unknown", None
            reason = self._check_available(row, now)
            if reason:
                return None, reason, self._interaction_row(row)
            if row["response_type"] != "choice":
                return None, "wrong_response_type", self._interaction_row(row)
            try:
                spec = json.loads(row["response_spec_json"])
            except Exception:
                spec = {}
            option_label = option_id
            for option in spec.get("options") or []:
                if option.get("id") == option_id:
                    option_label = option.get("label", option_id)
                    break
            response_id = uuid.uuid4().hex
            payload = {"option_id": option_id, "option_label": option_label}
            client_id = row["client_id"] or row["consumer"]
            self._conn.execute(
                "INSERT INTO response_events (response_id, request_id, consumer, client_id, callback_id, kind, "
                "payload_json, user_id, received_at, status) "
                "VALUES (?, ?, ?, ?, ?, 'choice', ?, ?, ?, 'pending')",
                (
                    response_id,
                    request_id,
                    client_id,
                    client_id,
                    row["callback_id"],
                    json.dumps(payload, ensure_ascii=False),
                    str(user_id),
                    float(now),
                ),
            )
            self._conn.execute(
                "UPDATE interactions SET status='answered', answered_at=?, updated_at=? "
                "WHERE request_id=?",
                (float(now), float(now), request_id),
            )
            self._conn.commit()
            event_row = self._conn.execute(
                "SELECT * FROM response_events WHERE response_id=?", (response_id,)
            ).fetchone()
            updated = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id=?", (request_id,)
            ).fetchone()
            return self._event_row(event_row), "ok", self._interaction_row(updated)

    def claim_responses(self, client_id: str, lease_seconds: float, limit: int, now: float):
        lease_seconds = max(5.0, min(float(lease_seconds), 3600.0))
        limit = max(1, min(int(limit), 50))
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM response_events WHERE client_id=? AND "
                "(status='pending' OR (status='leased' AND (lease_until IS NULL OR lease_until <= ?))) "
                "ORDER BY received_at ASC, rowid ASC LIMIT ?",
                (client_id, float(now), limit),
            ).fetchall()
            claimed = []
            for row in rows:
                lease_token = uuid.uuid4().hex
                lease_until = float(now) + lease_seconds
                self._conn.execute(
                    "UPDATE response_events SET status='leased', lease_owner=?, lease_until=?, "
                    "attempts=attempts+1 WHERE response_id=?",
                    (lease_token, lease_until, row["response_id"]),
                )
                updated_row = self._conn.execute(
                    "SELECT * FROM response_events WHERE response_id=?",
                    (row["response_id"],),
                ).fetchone()
                claimed.append(self._event_row(updated_row, lease_token=lease_token))
            self._conn.commit()
            return claimed

    def ack_response(self, response_id: str, client_id: str, lease_token: str, now: float):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM response_events WHERE response_id=?", (response_id,)
            ).fetchone()
            if row is None:
                return "unknown"
            if (row["client_id"] or row["consumer"]) != client_id:
                return "forbidden"
            if row["status"] == "acked":
                return "acknowledged"
            if row["status"] != "leased" or row["lease_owner"] != lease_token:
                return "lease_mismatch"
            self._conn.execute(
                "UPDATE response_events SET status='acked', ack_at=?, lease_until=NULL WHERE response_id=?",
                (float(now), response_id),
            )
            self._conn.commit()
            return "ok"

    def nack_response(self, response_id: str, client_id: str, lease_token: str, now: float):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM response_events WHERE response_id=?", (response_id,)
            ).fetchone()
            if row is None:
                return "unknown"
            if (row["client_id"] or row["consumer"]) != client_id:
                return "forbidden"
            if row["status"] == "acked":
                return "acknowledged"
            if row["status"] != "leased" or row["lease_owner"] != lease_token:
                return "lease_mismatch"
            self._conn.execute(
                "UPDATE response_events SET status='pending', lease_owner=NULL, lease_until=NULL "
                "WHERE response_id=?",
                (response_id,),
            )
            self._conn.commit()
            return "ok"

    def cancel_interaction(self, request_id: str, client_id: str, now: float):
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id=?", (request_id,)
            ).fetchone()
            if row is None:
                return None, "unknown"
            if (row["client_id"] or row["consumer"]) != client_id:
                return None, "forbidden"
            if row["status"] in ("answered", "expired", "cancelled"):
                return self._interaction_row(row), row["status"]
            self._conn.execute(
                "UPDATE interactions SET status='cancelled', updated_at=? WHERE request_id=?",
                (float(now), request_id),
            )
            self._conn.execute("DELETE FROM reply_prompts WHERE request_id=?", (request_id,))
            self._conn.commit()
            updated = self._conn.execute(
                "SELECT * FROM interactions WHERE request_id=?", (request_id,)
            ).fetchone()
            return self._interaction_row(updated), "ok"

    def expire_interactions(self, now: float) -> int:
        with self._lock:
            cursor = self._conn.execute(
                "UPDATE interactions SET status='expired', updated_at=? "
                "WHERE status IN ('queued','waiting') AND expires_at < ?",
                (float(now), float(now)),
            )
            self._conn.execute(
                "DELETE FROM reply_prompts WHERE request_id IN "
                "(SELECT request_id FROM interactions WHERE status IN ('answered','expired','cancelled'))"
            )
            self._conn.commit()
            return cursor.rowcount

    def prune(self, now: float, retention_seconds: float = 86400.0) -> None:
        cutoff = float(now) - float(retention_seconds)
        with self._lock:
            rows = self._conn.execute(
                "SELECT request_id FROM interactions WHERE status IN ('answered','expired','cancelled','sent') "
                "AND updated_at < ? AND NOT EXISTS ("
                "SELECT 1 FROM response_events e WHERE e.request_id=interactions.request_id "
                "AND e.status IN ('pending','leased'))",
                (cutoff,),
            ).fetchall()
            for row in rows:
                request_id = row["request_id"]
                self._conn.execute("DELETE FROM callback_tokens WHERE request_id=?", (request_id,))
                self._conn.execute("DELETE FROM reply_prompts WHERE request_id=?", (request_id,))
                self._conn.execute("DELETE FROM response_events WHERE request_id=?", (request_id,))
                self._conn.execute("DELETE FROM interactions WHERE request_id=?", (request_id,))
            self._conn.execute(
                "DELETE FROM response_events WHERE status='acked' AND ack_at IS NOT NULL AND ack_at < ?",
                (cutoff,),
            )
            self._conn.commit()

    def open_count(self, client_id: str = None) -> int:
        with self._lock:
            if client_id:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS c FROM interactions WHERE client_id=? "
                    "AND status IN ('queued','waiting')",
                    (client_id,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS c FROM interactions WHERE status IN ('queued','waiting')"
                ).fetchone()
            return int(row["c"]) if row else 0
