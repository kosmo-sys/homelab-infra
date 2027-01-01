#!/usr/bin/env bash
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "install.sh must run as root (sudo)" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "python3 is required" >&2; exit 1; }

NOTIFY_ROUTER_URL="${NOTIFY_ROUTER_URL:-https://plane.kosmosys.work}"
NOTIFY_ROUTER_URL="${NOTIFY_ROUTER_URL%/}"
NOTIFY_CLIENT_NAME="${NOTIFY_CLIENT_NAME:-$(hostname)}"
NOTIFY_CLIENT_NAME="$(printf '%s' "$NOTIFY_CLIENT_NAME" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9._-')"
[ -n "$NOTIFY_CLIENT_NAME" ] || { echo "invalid empty NOTIFY_CLIENT_NAME" >&2; exit 1; }
[ -n "${NOTIFY_API_TOKEN:-}" ] || { echo "NOTIFY_API_TOKEN is required (pass it via env, not in the URL)" >&2; exit 1; }

INSTALL_DIR=/usr/local/lib/notify-client
CONF_DIR=/etc/notify-client
CONFIG_FILE="$CONF_DIR/notify-client.yaml"
STATE_DIR=/var/lib/notify-client

if ! grep -qs " $STATE_DIR " /proc/mounts; then
  echo "WARNING: $STATE_DIR is not a separate mount; client_id will not survive container recreation." >&2
  echo "         Mount a persistent volume at $STATE_DIR (or bake this installer in the image and rerun it in the entrypoint)." >&2
fi

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

fetch() {
  python3 - "$1" "$2" <<'PY'
import sys
import urllib.request
with urllib.request.urlopen(sys.argv[1], timeout=30) as resp:
    data = resp.read()
with open(sys.argv[2], "wb") as fh:
    fh.write(data)
PY
}

for file in notify_client.py notify_agent.py notify_config.py notify_provision.py; do
  fetch "$NOTIFY_ROUTER_URL/notify-api/v1/client/$file" "$tmp/$file"
done

install -d -o root -g root -m 0755 "$INSTALL_DIR" "$CONF_DIR" "$STATE_DIR"
for file in notify_client.py notify_agent.py notify_config.py notify_provision.py; do
  install -o root -g root -m 0644 "$tmp/$file" "$INSTALL_DIR/$file"
done

SITE_DIR="$(python3 - <<'PY'
import site
paths = [p for p in site.getsitepackages() if p.startswith("/usr/local")]
print(paths[0] if paths else site.getsitepackages()[0])
PY
)"
install -d -o root -g root -m 0755 "$SITE_DIR"
printf '%s\n' "$INSTALL_DIR" > "$SITE_DIR/homelab-notify-client.pth"
chown root:root "$SITE_DIR/homelab-notify-client.pth"
chmod 0644 "$SITE_DIR/homelab-notify-client.pth"

if [ ! -f "$CONFIG_FILE" ]; then
  tmp_cfg="$tmp/notify-client.yaml"
  cat > "$tmp_cfg" <<EOF
client:
  name: $NOTIFY_CLIENT_NAME
  router_url: $NOTIFY_ROUTER_URL
  state_path: $STATE_DIR/$NOTIFY_CLIENT_NAME/client-id
  token_env: NOTIFY_API_TOKEN
  allowed_http_hosts: []

actions:
EOF
  install -o root -g root -m 0640 "$tmp_cfg" "$CONFIG_FILE"
  echo "Created default config $CONFIG_FILE; edit it as root to add allowed actions."
else
  echo "Keeping existing config $CONFIG_FILE"
fi

export NOTIFY_API_TOKEN
python3 -m notify_provision --config "$CONFIG_FILE"
echo "notify-client installed for client name $NOTIFY_CLIENT_NAME"
echo "Run the service as notifier: su -s /bin/sh notifier -c 'python3 -m notify_agent --config $CONFIG_FILE'"
