#!/usr/bin/env python3
"""Reads a project's infra.yaml, validates all invariants, and emits
deterministic OpenTofu .tfvars.json for tofu/stacks/prod-app/.

Zero external dependencies (uses PyYAML if installed, otherwise a safe minimal YAML parser).

Usage:
  render-project-tfvars.py <infra.yaml> \
    --vm-id 501 \
    --vm-ip 10.50.0.21/24 \
    [--output out.tfvars.json] \
    [--infisical-ip 10.11.11.80] \
    [--devops-core-ip 10.11.11.81] \
    [--cf-allow-humano-policy-id c47a0e53-c7e7-4a79-8d1c-8bdaae581eef] \
    [--vm-ssh-user opsbot]
"""

import argparse
import json
import re
import sys
from pathlib import Path


def strip_comment(line: str) -> str:
    out, q = [], None
    for i, c in enumerate(line):
        if q:
            if c == q:
                q = None
        elif c in "'\"":
            q = c
        elif c == "#" and (i == 0 or line[i - 1] == " "):
            break
        out.append(c)
    return "".join(out)


def parse_scalar(s: str):
    s = s.strip()
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        return [parse_scalar(x) for x in inner.split(",")] if inner else []
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1]
    if s[:1] in ("&", "*", "!", "|", ">", "{"):
        raise ValueError(f"unsupported YAML syntax: {s[:12]}")
    if s in ("true", "True"):
        return True
    if s in ("false", "False"):
        return False
    if s in ("null", "~"):
        return None
    if re.fullmatch(r"-?[0-9]+", s):
        return int(s)
    return s


def parse_block(lines, pos, indent):
    if lines[pos][1].startswith("- ") or lines[pos][1] == "-":
        items = []
        while pos < len(lines) and lines[pos][0] == indent and lines[pos][1].startswith("-"):
            items.append(parse_scalar(lines[pos][1][1:]))
            pos += 1
        return items, pos
    result = {}
    while pos < len(lines) and lines[pos][0] == indent:
        _, text, n = lines[pos]
        m = re.match(r"^([^:]+?)\s*:(?:\s+(.*))?$", text)
        if not m:
            raise ValueError(f"line {n}: unrecognized YAML line")
        key = m.group(1).strip().strip("'\"")
        if key in result:
            raise ValueError(f"line {n}: duplicate key {key}")
        rest = m.group(2)
        pos += 1
        if rest is None or rest.strip() == "":
            if pos < len(lines) and lines[pos][0] > indent:
                result[key], pos = parse_block(lines, pos, lines[pos][0])
            else:
                result[key] = None
        else:
            result[key] = parse_scalar(rest)
    return result, pos


def parse_yaml(text: str) -> dict:
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    except ImportError:
        pass
    lines = []
    for n, raw in enumerate(text.replace("\r\n", "\n").split("\n"), 1):
        if "\t" in raw:
            raise ValueError(f"line {n}: tabs are not allowed in YAML")
        s = strip_comment(raw)
        if not s.strip() or s.strip() == "---":
            continue
        indent = len(s) - len(s.lstrip(" "))
        lines.append((indent, s.strip(), n))
    if not lines:
        return {}
    value, pos = parse_block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise ValueError(f"line {lines[pos][2]}: unexpected indentation")
    if not isinstance(value, dict):
        raise ValueError("root YAML node must be a mapping")
    return value


def get_path(data: dict, dotted: str, default=None):
    cur = data
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return default
        cur = cur[part]
    return cur


def as_int(val):
    try:
        return int(str(val))
    except (TypeError, ValueError):
        return None


def validate_and_render(spec: dict, args: argparse.Namespace) -> dict:
    errors = []

    def check(cond: bool, msg: str):
        if not cond:
            errors.append(msg)

    # Reject shell metacharacters or leaked secrets anywhere in infra.yaml
    def walk(node, where):
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, f"{where}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{where}[{i}]")
        elif isinstance(node, str):
            if re.search(r"[;&|`$<>\\]|\$\(", node):
                errors.append(f"{where}: contains disallowed shell metacharacters")
            if re.search(r"-----BEGIN|glpat-|ghp_|AKIA[0-9A-Z]{16}", node):
                errors.append(f"{where}: appears to contain a secret")

    walk(spec, "infra")

    check(str(spec.get("schema_version")) == "1.0", "schema_version must be '1.0'")
    slug = get_path(spec, "project.name")
    check(isinstance(slug, str) and bool(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", slug or "")),
          "project.name must be a valid DNS-safe slug ([a-z0-9-], max 32 chars)")
    check(get_path(spec, "project.default_branch") == "master", "project.default_branch must be 'master'")

    node = get_path(spec, "proxmox.node")
    vlan = as_int(get_path(spec, "proxmox.vlan_tag"))
    fw = get_path(spec, "proxmox.firewall_profile")
    template_id = as_int(get_path(spec, "proxmox.template_id", 9000))
    cores = as_int(get_path(spec, "proxmox.vm_cores"))
    mem = as_int(get_path(spec, "proxmox.vm_memory_mb"))
    os_disk = as_int(get_path(spec, "proxmox.os_disk_gb"))
    data_disk = as_int(get_path(spec, "proxmox.data_disk_gb"))

    check(node == "prodsys", "proxmox.node must be 'prodsys'")
    check(vlan == 50, "proxmox.vlan_tag must be 50")
    check(fw == "prod-isolated", "proxmox.firewall_profile must be 'prod-isolated'")
    check(template_id is not None and template_id >= 100, "proxmox.template_id invalid")
    check(cores is not None and 1 <= cores <= 4, "proxmox.vm_cores must be 1..4")
    check(mem is not None and 1024 <= mem <= 4096, "proxmox.vm_memory_mb must be 1024..4096")
    check(os_disk is not None and 10 <= os_disk <= 60, "proxmox.os_disk_gb must be 10..60")
    check(data_disk == 0 or (data_disk is not None and 5 <= data_disk <= 500),
          "proxmox.data_disk_gb must be 0 (disabled) or 5..500")

    port = as_int(get_path(spec, "runtime.port"))
    check(port is not None and 1 <= port <= 65535, "runtime.port must be 1..65535")

    db_engine = str(get_path(spec, "database.engine", "none") or "none").lower()
    check(db_engine in ("postgres", "sqlite", "none"),
          "database.engine must be one of: postgres, sqlite, none")

    exposure = str(get_path(spec, "networking.exposure", "public") or "public").lower()
    check(exposure in ("public", "private", "tailscale-only"),
          "networking.exposure must be public, private, or tailscale-only")
    expose_public_http = (exposure == "public")

    prod_host = get_path(spec, "networking.prod_hostname")
    ssh_host = get_path(spec, "networking.ssh_hostname")
    check(isinstance(prod_host, str) and bool(re.fullmatch(r"[a-z0-9-]+\.kosmosys\.work", prod_host or "")),
          "networking.prod_hostname must be <sub>.kosmosys.work")
    check(ssh_host == f"ssh-prod-{slug}.kosmosys.work",
          f"networking.ssh_hostname must be ssh-prod-{slug}.kosmosys.work")
    check(get_path(spec, "networking.cloudflare_access_service_token") is True,
          "networking.cloudflare_access_service_token must be true")

    check(get_path(spec, "secrets.provider") == "infisical", "secrets.provider must be 'infisical'")
    hc = get_path(spec, "verification.healthcheck.url")
    check(isinstance(hc, str) and bool(re.fullmatch(r"http://(127\.0\.0\.1|localhost):[0-9]{2,5}/[A-Za-z0-9._/-]*", hc or "")),
          "verification.healthcheck.url must be a local HTTP endpoint")
    check(get_path(spec, "verification.rollback_on_failure") is True,
          "verification.rollback_on_failure must be true")

    check(500 <= args.vm_id <= 599, "--vm-id must be in 500..599")
    check(bool(re.fullmatch(r"10\.50\.0\.([2-9][0-9]|1[0-9]{2}|2[0-4][0-9])/24", args.vm_ip)),
          "--vm-ip must be in 10.50.0.20-249/24")
    check(bool(re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", args.vm_ssh_user)) and args.vm_ssh_user != "root",
          "--vm-ssh-user must be a valid non-root Linux username")

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        sys.exit(1)

    tfvars = {
        "project_slug": slug,
        "node": node,
        "template_vm_id": template_id,
        "vm_id": args.vm_id,
        "vm_ssh_user": args.vm_ssh_user,
        "vlan_tag": vlan,
        "vm_bridge": args.vm_bridge,
        "vm_ip_cidr": args.vm_ip,
        "vm_gateway": args.vm_gateway,
        "vm_cores": cores,
        "vm_memory_mb": mem,
        "os_disk_gb": os_disk,
        "data_disk_gb": data_disk,
        "datastore_id": args.datastore_id,
        "app_port": port,
        "db_engine": db_engine,
        "expose_public_http": expose_public_http,
        "prod_hostname": prod_host,
        "ssh_hostname": ssh_host,
        "infisical_internal_ip": args.infisical_ip,
        "devops_core_internal_ip": args.devops_core_ip,
        "cloudflare_allow_humano_policy_id": args.cf_allow_humano_policy_id,
    }
    return tfvars


def main():
    p = argparse.ArgumentParser(description="Validate infra.yaml and render prod-app-vm .tfvars.json")
    p.add_argument("infra_yaml", help="Path to project infra.yaml")
    p.add_argument("--vm-id", type=int, required=True, help="Unique Proxmox VMID (500-599)")
    p.add_argument("--vm-ip", required=True, help="Static VLAN 50 IPv4/CIDR (e.g. 10.50.0.21/24)")
    p.add_argument("--vm-ssh-user", default="ops")
    p.add_argument("--vm-bridge", default="vmbr0")
    p.add_argument("--vm-gateway", default="10.50.0.1")
    p.add_argument("--datastore-id", default="local-lvm")
    p.add_argument("--infisical-ip", default="10.11.11.80")
    p.add_argument("--devops-core-ip", default="10.11.11.81")
    p.add_argument("--cf-allow-humano-policy-id", default="c47a0e53-c7e7-4a79-8d1c-8bdaae581eef")
    p.add_argument("--output", "-o", help="Write JSON output to file instead of stdout")
    args = p.parse_args()

    text = Path(args.infra_yaml).read_text(encoding="utf-8")
    spec = parse_yaml(text)
    tfvars = validate_and_render(spec, args)

    rendered = json.dumps(tfvars, indent=2, sort_keys=True) + "\n"
    if args.output:
        Path(args.output).write_text(rendered, encoding="utf-8")
    else:
        sys.stdout.write(rendered)


if __name__ == "__main__":
    main()
