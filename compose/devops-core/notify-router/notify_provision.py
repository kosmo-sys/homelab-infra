#!/usr/bin/env python3
"""Root-only provisioning for a notify-client installation.

Creates the low-privilege `notifier` system user, locks the client YAML config
to root-owned read-only for that user, registers the client with notify-router
if needed, and writes the server-issued client_id root-owned read-only.
"""
import argparse
import os
import pwd
import shutil
import subprocess
import sys
import tempfile

from notify_client import NotifyClient, NotifyClientError
from notify_config import ConfigError, load_agent_config, load_agent_configs_dir, resolve_token

NOTIFIER_USER = "notifier"


def _run(argv):
    return subprocess.run(argv, check=False).returncode


def ensure_notifier_user():
    try:
        return pwd.getpwnam(NOTIFIER_USER)
    except KeyError:
        pass
    if os.geteuid() != 0:
        raise RuntimeError("must run as root to create the notifier user")
    if shutil.which("useradd"):
        if _run([
            "useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin",
            "--user-group", NOTIFIER_USER,
        ]) != 0:
            if _run([
                "useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin",
                NOTIFIER_USER,
            ]) != 0:
                raise RuntimeError("could not create notifier user with useradd")
    elif shutil.which("adduser"):
        if _run(["adduser", "-S", "-D", "-H", "-s", "/sbin/nologin", NOTIFIER_USER]) != 0:
            raise RuntimeError("could not create notifier user with adduser")
    else:
        raise RuntimeError("neither useradd nor adduser is available")
    try:
        return pwd.getpwnam(NOTIFIER_USER)
    except KeyError:
        raise RuntimeError("notifier user was not created") from None


def _read_state(path: str):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            value = fh.read().strip()
    except FileNotFoundError:
        return None
    if not value:
        raise RuntimeError(f"empty client_id file: {path}")
    return value


def _write_state(path: str, client_id: str):
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".client-id.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(client_id + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o444)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def provision(config_path: str, skip_user: bool = False, _user_ready: bool = False):
    if os.geteuid() != 0:
        raise RuntimeError("notify_provision must run as root")
    config = load_agent_config(config_path)
    client_config = config["client"]
    if _user_ready:
        notifier = pwd.getpwnam(NOTIFIER_USER)
    else:
        notifier = pwd.getpwnam(NOTIFIER_USER) if skip_user else ensure_notifier_user()

    config_dir = os.path.dirname(config_path) or "."
    if os.path.isdir(config_dir):
        os.chown(config_dir, 0, 0)
        os.chmod(config_dir, 0o755)
    os.chown(config_path, 0, notifier.pw_gid)
    os.chmod(config_path, 0o640)

    state_path = client_config["state_path"]
    state_dir = os.path.dirname(state_path) or "."
    os.makedirs(state_dir, exist_ok=True)
    os.chown(state_dir, 0, 0)
    os.chmod(state_dir, 0o755)

    client_id = _read_state(state_path)
    if not client_id:
        token = resolve_token(client_config)
        try:
            result = NotifyClient.register(
                client_config["router_url"],
                token,
                client_config["name"],
            )
        except NotifyClientError as exc:
            raise RuntimeError(f"client registration failed: {exc}") from None
        client_id = result.get("client_id") if isinstance(result, dict) else None
        if not isinstance(client_id, str) or not client_id:
            raise RuntimeError("notify-router registration returned no client_id")
        _write_state(state_path, client_id)
    else:
        os.chown(state_path, 0, 0)
        os.chmod(state_path, 0o444)

    token_file = client_config.get("token_file")
    if token_file and os.path.isfile(token_file):
        os.chown(token_file, 0, notifier.pw_gid)
        os.chmod(token_file, 0o640)
    return {
        "client_id": client_id,
        "config": config_path,
        "state_path": state_path,
        "notifier_uid": notifier.pw_uid,
        "notifier_gid": notifier.pw_gid,
    }


def provision_dir(config_dir: str, skip_user: bool = False):
    if os.geteuid() != 0:
        raise RuntimeError("notify_provision must run as root")
    entries = load_agent_configs_dir(config_dir)
    if skip_user:
        pwd.getpwnam(NOTIFIER_USER)
    else:
        ensure_notifier_user()
    return [
        provision(entry["path"], skip_user=skip_user, _user_ready=True)
        for entry in entries
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Provision notify-client as root")
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--config",
        default=None,
        help="path to root-owned notify-client YAML config (default /etc/notify-client/notify-client.yaml)",
    )
    group.add_argument(
        "--config-dir",
        default=None,
        help="directory of <client-name>.yaml configs to provision",
    )
    parser.add_argument(
        "--skip-user",
        action="store_true",
        help="do not create the notifier user; it must already exist",
    )
    args = parser.parse_args(argv)
    try:
        if args.config_dir:
            results = provision_dir(args.config_dir, skip_user=args.skip_user)
        else:
            results = [provision(
                args.config or "/etc/notify-client/notify-client.yaml",
                skip_user=args.skip_user,
            )]
    except (ConfigError, RuntimeError, OSError) as exc:
        print(f"notify_provision: {exc}", file=sys.stderr)
        return 1
    for result in results:
        print(f"client_id={result['client_id']}")
        print(f"config={result['config']} (root:notifier 0640)")
        print(f"state={result['state_path']} (root:root 0444)")
    if results:
        print(f"notifier_uid={results[0]['notifier_uid']}")
        print(f"notifier_gid={results[0]['notifier_gid']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
