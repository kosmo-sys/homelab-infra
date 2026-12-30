#!/usr/bin/env bash
set -euo pipefail

ENV_DIR=/opt/devops-core
ENV_FILE="$ENV_DIR/.env.notify-router"

[ "$(id -u)" -eq 0 ] || { echo "must run as root (use sudo)" >&2; exit 1; }
[ -d "$ENV_DIR" ] || { echo "missing $ENV_DIR; run this on the devops-core VM" >&2; exit 1; }

IFS= read -r -p "Infisical Client ID: " CLIENT_ID
IFS= read -r -s -p "Infisical Client Secret: " CLIENT_SECRET
printf '\n'

CLIENT_ID="$(printf '%s' "$CLIENT_ID" | tr -d '\r\n')"
CLIENT_SECRET="$(printf '%s' "$CLIENT_SECRET" | tr -d '\r\n')"
[ -n "$CLIENT_ID" ] && [ -n "$CLIENT_SECRET" ] || { echo "empty credentials" >&2; exit 1; }

umask 077
TMP_FILE="$(mktemp "$ENV_DIR/.env.notify-router.tmp.XXXXXX")"
trap 'rm -f -- "${TMP_FILE:-}"' EXIT

if [ -f "$ENV_FILE" ]; then
  awk '
    /^(INFISICAL_CLIENT_ID|INFISICAL_CLIENT_SECRET|TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|WEBHOOK_SHARED_SECRET|TELEGRAM_WEBHOOK_SHARED_SECRET|JENKINS_API_USER|JENKINS_API_TOKEN|TELEGRAM_ALLOWED_USER_IDS|NOTIFY_API_TOKENS|NOTIFY_API_TOKEN|PLANE_API_KEY)=/ { next }
    { print }
  ' "$ENV_FILE" > "$TMP_FILE"
fi

{
  printf 'INFISICAL_CLIENT_ID=%s\n' "$CLIENT_ID"
  printf 'INFISICAL_CLIENT_SECRET=%s\n' "$CLIENT_SECRET"
} >> "$TMP_FILE"

chown --reference="$ENV_DIR" "$TMP_FILE"
chmod 0600 "$TMP_FILE"
mv -f "$TMP_FILE" "$ENV_FILE"
trap - EXIT

unset CLIENT_ID CLIENT_SECRET TMP_FILE

echo "Installed Infisical bootstrap credentials in $ENV_FILE"
stat -c '%A %U:%G %n' "$ENV_FILE"

echo
echo "Recreate notify-router so Compose reloads env_file (restart alone does not):"
echo "  cd $ENV_DIR && docker compose up -d --force-recreate notify-router"
