#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC_DIR="${NOTIFY_CLIENT_SRC:-$REPO_ROOT/compose/devops-core/notify-router}"
INSTALL_DIR=/usr/local/lib/notify-client
CONF_DIR=/etc/notify-client
CONF_FILE="$CONF_DIR/notify.env"
CONFIG_FILE="$CONF_DIR/notify-client.yaml"
NOTIFIER_USER=notifier
TOKEN_STDIN=0
CONFIG_STDIN=0

for arg in "$@"; do
  case "$arg" in
    --token-stdin) TOKEN_STDIN=1 ;;
    --config-stdin) CONFIG_STDIN=1 ;;
    *) echo "unknown argument: $arg" >&2; exit 1 ;;
  esac
done

[ "$(id -u)" -eq 0 ] || { echo "must run as root (use sudo)" >&2; exit 1; }
if [ "$(hostname)" != "dev-agents" ] && [ "${FORCE:-0}" != "1" ]; then
  echo "Este script es solo para dev-agents (hostname: $(hostname)). Usar FORCE=1 para forzar." >&2
  exit 1
fi
for file in notify_client.py notify_agent.py notify_config.py notify_provision.py; do
  [ -f "$SRC_DIR/$file" ] || { echo "missing $SRC_DIR/$file; run from the homelab-infra checkout or set NOTIFY_CLIENT_SRC" >&2; exit 1; }
done

if ! id "$NOTIFIER_USER" >/dev/null 2>&1; then
  if command -v useradd >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin --user-group "$NOTIFIER_USER" 2>/dev/null \
      || useradd --system --no-create-home --shell /usr/sbin/nologin "$NOTIFIER_USER"
  elif command -v adduser >/dev/null 2>&1; then
    adduser -S -D -H -s /sbin/nologin "$NOTIFIER_USER"
  fi
fi
id "$NOTIFIER_USER" >/dev/null 2>&1 || { echo "could not create $NOTIFIER_USER user" >&2; exit 1; }
NOTIFIER_GROUP="$(id -gn "$NOTIFIER_USER")"

if ! command -v python3 >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq python3
fi

install -d -o root -g root -m 0755 "$INSTALL_DIR"
install -o root -g root -m 0644 "$SRC_DIR/notify_client.py" "$INSTALL_DIR/notify_client.py"
install -o root -g root -m 0644 "$SRC_DIR/notify_agent.py" "$INSTALL_DIR/notify_agent.py"
install -o root -g root -m 0644 "$SRC_DIR/notify_config.py" "$INSTALL_DIR/notify_config.py"
install -o root -g root -m 0644 "$SRC_DIR/notify_provision.py" "$INSTALL_DIR/notify_provision.py"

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

install -d -o root -g root -m 0755 "$CONF_DIR"
if [ "$TOKEN_STDIN" -eq 1 ]; then
  umask 077
  tmp="$(mktemp "$CONF_DIR/.notify.env.XXXXXX")"
  cat > "$tmp"
  if ! grep -q '^NOTIFY_API_TOKEN=.' "$tmp"; then
    rm -f "$tmp"
    echo "stdin must contain NOTIFY_API_TOKEN=..." >&2
    exit 1
  fi
  if ! grep -q '^NOTIFY_CLIENT_NAME=.' "$tmp"; then
    printf 'NOTIFY_CLIENT_NAME=devops-ntfy-client\n' >> "$tmp"
  fi
  if ! grep -q '^NOTIFY_ROUTER_URL=.' "$tmp"; then
    printf 'NOTIFY_ROUTER_URL=https://plane.kosmosys.work\n' >> "$tmp"
  fi
  chown root:"$NOTIFIER_GROUP" "$tmp"
  chmod 0640 "$tmp"
  mv -f "$tmp" "$CONF_FILE"
fi

if [ "$CONFIG_STDIN" -eq 1 ]; then
  umask 077
  tmp_cfg="$(mktemp "$CONF_DIR/.notify-client.yaml.XXXXXX")"
  cat > "$tmp_cfg"
  chown root:"$NOTIFIER_GROUP" "$tmp_cfg"
  chmod 0640 "$tmp_cfg"
  mv -f "$tmp_cfg" "$CONFIG_FILE"
fi

python3 -c 'import notify_client, notify_agent, notify_config, notify_provision; print("notify-client import OK")'
install -d -o root -g root -m 0755 /var/lib/notify-client
echo "Installed notify-client in $INSTALL_DIR (importable via $SITE_DIR/homelab-notify-client.pth)"
echo "Run as root once with token available: python3 -m notify_provision --config $CONFIG_FILE"
if [ -f "$CONF_FILE" ]; then
  stat -c '%A %U:%G %n' "$CONF_FILE"
fi
if [ -f "$CONFIG_FILE" ]; then
  stat -c '%A %U:%G %n' "$CONFIG_FILE"
fi
