#!/usr/bin/env python3
"""YAML configuration loader for the notify-client action mapper.

This intentionally uses only the Python standard library and supports the
subset needed by notify-client configs: nested mappings, block sequences,
flow string lists, quoted/plain scalars, comments and empty values. It rejects
tabs and invalid indentation instead of guessing.
"""
import os
import re
import ast


class ConfigError(ValueError):
    pass


def _strip_comment(line: str) -> str:
    quote = None
    escaped = False
    for index, char in enumerate(line):
        if escaped:
            escaped = False
            continue
        if quote == '"' and char == "\\":
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
            continue
        if char == "#" and (index == 0 or line[index - 1].isspace()):
            return line[:index]
    return line


def _split_flow(text: str):
    parts = []
    current = []
    quote = None
    escaped = False
    depth = 0
    for char in text:
        if escaped:
            current.append(char)
            escaped = False
            continue
        if quote == '"' and char == "\\":
            current.append(char)
            escaped = True
            continue
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            continue
        if char in ("'", '"'):
            quote = char
            current.append(char)
            continue
        if char in "[{":
            depth += 1
        elif char in "]}":
            depth -= 1
        if char == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    parts.append("".join(current).strip())
    return parts


def _parse_scalar(text: str):
    value = text.strip()
    if not value:
        return None
    if value[0] in ("'", '"'):
        if len(value) < 2 or value[-1] != value[0]:
            raise ConfigError(f"unterminated quoted scalar: {value!r}")
        try:
            return ast.literal_eval(value)
        except Exception:
            if value[0] == "'":
                return value[1:-1].replace("''", "'")
            return value[1:-1]
    lowered = value.lower()
    if lowered in ("null", "~"):
        return None
    if lowered in ("true", "yes", "on"):
        return True
    if lowered in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?[0-9]+", value):
        return int(value)
    if re.fullmatch(r"-?[0-9]+\.[0-9]+", value):
        return float(value)
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part) for part in _split_flow(inner)]
    return value


class _YamlLine:
    __slots__ = ("indent", "text", "lineno")

    def __init__(self, indent, text, lineno):
        self.indent = indent
        self.text = text
        self.lineno = lineno


def _parse_mapping(lines, index, indent):
    result = {}
    while index < len(lines):
        line = lines[index]
        if line.indent < indent:
            break
        if line.indent > indent:
            raise ConfigError(f"line {line.lineno}: unexpected indentation")
        if line.text.startswith("-"):
            break
        if ":" not in line.text:
            raise ConfigError(f"line {line.lineno}: expected key: value")
        key, rest = line.text.split(":", 1)
        key = key.strip()
        if not key:
            raise ConfigError(f"line {line.lineno}: empty key")
        rest = rest.strip()
        index += 1
        if rest:
            result[key] = _parse_scalar(rest)
            continue
        if index < len(lines) and lines[index].indent > indent:
            value, index = _parse_block(lines, index, lines[index].indent)
            result[key] = value
        else:
            result[key] = None
    return result, index


def _parse_sequence(lines, index, indent):
    result = []
    while index < len(lines):
        line = lines[index]
        if line.indent < indent:
            break
        if line.indent > indent:
            raise ConfigError(f"line {line.lineno}: unexpected indentation")
        if not line.text.startswith("-"):
            break
        rest = line.text[1:].strip()
        index += 1
        if rest:
            result.append(_parse_scalar(rest))
            continue
        if index < len(lines) and lines[index].indent > indent:
            value, index = _parse_block(lines, index, lines[index].indent)
            result.append(value)
        else:
            result.append(None)
    return result, index


def _parse_block(lines, index, indent):
    if index >= len(lines):
        return None, index
    if lines[index].text.startswith("-"):
        return _parse_sequence(lines, index, indent)
    return _parse_mapping(lines, index, indent)


def load_yaml_file(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw_lines = fh.readlines()
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from None
    lines = []
    for lineno, raw in enumerate(raw_lines, 1):
        raw = raw.rstrip("\r\n")
        if "\t" in raw[: len(raw) - len(raw.lstrip(" \t"))]:
            raise ConfigError(f"line {lineno}: tabs are not allowed in indentation")
        cleaned = _strip_comment(raw).rstrip()
        if not cleaned.strip():
            continue
        leading = len(cleaned) - len(cleaned.lstrip(" "))
        lines.append(_YamlLine(leading, cleaned[leading:], lineno))
    if not lines:
        return {}
    if lines[0].indent != 0:
        raise ConfigError("top-level keys must start at column 0")
    data, index = _parse_block(lines, 0, 0)
    if index != len(lines):
        raise ConfigError(f"line {lines[index].lineno}: unexpected content")
    return data


def _require_string(mapping: dict, key: str, where: str):
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{where}.{key} must be a non-empty string")
    return value.strip()


def load_agent_config(path: str):
    data = load_yaml_file(path)
    if not isinstance(data, dict):
        raise ConfigError("config root must be a mapping")
    client = data.get("client")
    if not isinstance(client, dict):
        raise ConfigError("config.client must be a mapping")
    name = _require_string(client, "name", "client")
    router_url = _require_string(client, "router_url", "client")
    state_path = client.get("state_path") or f"/var/lib/notify-client/{name}/client-id"
    if not isinstance(state_path, str):
        raise ConfigError("client.state_path must be a string")
    token_env = client.get("token_env") or "NOTIFY_API_TOKEN"
    if not isinstance(token_env, str):
        raise ConfigError("client.token_env must be a string")
    token_file = client.get("token_file")
    if token_file is not None and not isinstance(token_file, str):
        raise ConfigError("client.token_file must be a string")
    allowed_hosts = client.get("allowed_http_hosts") or []
    if not isinstance(allowed_hosts, list) or not all(isinstance(item, str) for item in allowed_hosts):
        raise ConfigError("client.allowed_http_hosts must be a list of strings")
    numbers = {}
    for key in ("poll_wait", "poll_fallback_seconds", "reconnect_seconds", "lease_seconds", "stream_timeout"):
        if key not in client:
            continue
        value = client[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"client.{key} must be a number")
        numbers[key] = float(value)
    actions = data.get("actions") or {}
    if not isinstance(actions, dict):
        raise ConfigError("config.actions must be a mapping")
    for action_id, spec in actions.items():
        if not isinstance(action_id, str) or not action_id:
            raise ConfigError("action id must be a non-empty string")
        if not isinstance(spec, dict):
            raise ConfigError(f"actions.{action_id} must be a mapping")
        if spec.get("type") not in ("webhook", "command"):
            raise ConfigError(f"actions.{action_id}.type must be webhook or command")
        if spec["type"] == "webhook":
            _require_string(spec, "url", f"actions.{action_id}")
            method = spec.get("method", "POST")
            if str(method).upper() not in ("POST", "PUT", "PATCH"):
                raise ConfigError(f"actions.{action_id}.method must be POST, PUT or PATCH")
        if spec["type"] == "command":
            argv = spec.get("argv")
            if not isinstance(argv, list) or not argv or not all(
                isinstance(item, str) and item for item in argv
            ):
                raise ConfigError(f"actions.{action_id}.argv must be a non-empty list of strings")
    return {
        "client": {
            "name": name,
            "router_url": router_url,
            "state_path": state_path,
            "token_env": token_env,
            "token_file": token_file,
            "allowed_http_hosts": allowed_hosts,
            **numbers,
        },
        "actions": actions,
    }


def load_agent_configs_dir(directory: str):
    try:
        names = sorted(
            name for name in os.listdir(directory)
            if name.endswith((".yaml", ".yml")) and not name.startswith(".")
        )
    except OSError as exc:
        raise ConfigError(f"cannot read config directory {directory}: {exc}") from None
    if not names:
        raise ConfigError(f"no *.yaml/*.yml configs found in {directory}")
    result = []
    seen_names = set()
    seen_states = set()
    for name in names:
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        config = load_agent_config(path)
        client = config["client"]
        stem = os.path.splitext(name)[0]
        if client["name"] != stem:
            raise ConfigError(
                f"{path}: client.name {client['name']!r} must match filename {stem!r}"
            )
        if client["name"] in seen_names:
            raise ConfigError(f"duplicate client name: {client['name']}")
        if client["state_path"] in seen_states:
            raise ConfigError(f"duplicate client.state_path: {client['state_path']}")
        seen_names.add(client["name"])
        seen_states.add(client["state_path"])
        result.append({"path": path, "config": config})
    if not result:
        raise ConfigError(f"no readable configs found in {directory}")
    return result


def resolve_token(client_config: dict, token=None) -> str:
    if token:
        return token
    env_name = client_config.get("token_env") or "NOTIFY_API_TOKEN"
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    token_file = client_config.get("token_file")
    if token_file:
        try:
            with open(token_file, "r", encoding="utf-8") as fh:
                value = fh.read().strip()
        except OSError as exc:
            raise ConfigError(f"cannot read token_file {token_file}: {exc}") from None
    if not value:
        raise ConfigError(
            f"missing notify API token: set {env_name}"
            + (f" or use token_file {token_file}" if token_file else "")
        )
    return value


def build_agent_from_config(path: str, callbacks=None, token=None):
    from notify_agent import NotifyAgent

    config = load_agent_config(path)
    client_config = config["client"]
    return NotifyAgent(
        client_config["router_url"],
        client_config["name"],
        resolve_token(client_config, token=token),
        state_path=client_config["state_path"],
        callbacks=callbacks,
        actions=config["actions"],
        allowed_http_hosts=client_config["allowed_http_hosts"],
        poll_wait=client_config.get("poll_wait", 25.0),
        poll_fallback_seconds=client_config.get("poll_fallback_seconds", 30.0),
        reconnect_seconds=client_config.get("reconnect_seconds", 2.0),
        lease_seconds=client_config.get("lease_seconds", 60.0),
        stream_timeout=client_config.get("stream_timeout", 20.0),
    )
