#!/usr/bin/env bash
set -euo pipefail

HOST="${DEVOPS_CORE_HOST:-ops@100.83.196.69}"
REMOTE_DIR="${DEVOPS_CORE_DIR:-/opt/devops-core}"
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
COMPOSE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

ssh -o BatchMode=yes "$HOST" "cd '$REMOTE_DIR' && ts=\$(date +%Y%m%d-%H%M%S) && cp -a Caddyfile Caddyfile.bak-pre-notify-router-\$ts && cp -a notify-router notify-router.bak-pre-notify-router-\$ts && echo backup=\$ts"

scp -o BatchMode=yes "$COMPOSE_DIR/Caddyfile" "$HOST:$REMOTE_DIR/Caddyfile"
scp -o BatchMode=yes \
  "$SCRIPT_DIR/app.py" \
  "$SCRIPT_DIR/notify_secrets.py" \
  "$SCRIPT_DIR/interaction_store.py" \
  "$SCRIPT_DIR/Dockerfile" \
  "$SCRIPT_DIR/install-infisical-credentials.sh" \
  "$HOST:$REMOTE_DIR/notify-router/"

ssh -o BatchMode=yes "$HOST" "cd '$REMOTE_DIR' && docker compose up -d --build --force-recreate notify-router"
ssh -o BatchMode=yes "$HOST" "docker exec devops-caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile && docker exec devops-caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile"
ssh -o BatchMode=yes "$HOST" 'for i in $(seq 1 15); do if body=$(docker exec notify-router wget -qO- http://127.0.0.1:8085/health 2>/dev/null); then printf "%s\n" "$body"; exit 0; fi; sleep 1; done; echo "notify-router health check failed" >&2; exit 1'
