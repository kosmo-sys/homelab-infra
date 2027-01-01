#!/usr/bin/env bash
set -euo pipefail

: "${NOTIFY_ROUTER_URL:=http://notify-router:8085}"
: "${NOTIFY_CLIENT_NAME:=plane-ntfy-client}"
: "${NOTIFY_CONFIG_SRC:=/config/notify-client.yaml}"
: "${NOTIFY_API_TOKEN:?NOTIFY_API_TOKEN is required}"

NOTIFY_ROUTER_URL="${NOTIFY_ROUTER_URL%/}"

install -d -o root -g root -m 0755 /etc/notify-client /var/lib/notify-client
if [ -f "$NOTIFY_CONFIG_SRC" ]; then
  install -o root -g root -m 0640 "$NOTIFY_CONFIG_SRC" /etc/notify-client/notify-client.yaml
fi

export NOTIFY_API_TOKEN NOTIFY_CLIENT_NAME NOTIFY_ROUTER_URL
curl -fsSL "$NOTIFY_ROUTER_URL/install.sh" | bash

exec su-exec notifier python3 -m notify_agent --config /etc/notify-client/notify-client.yaml
