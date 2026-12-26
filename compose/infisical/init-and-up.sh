#!/usr/bin/env bash
set -euo pipefail

cd /opt/infisical

if [ ! -f .env ]; then
  ENC_KEY=$(openssl rand -hex 16)
  AUTH_SEC=$(openssl rand -base64 32)
  PG_PASS=$(openssl rand -hex 24)

  cat > .env <<EOF
ENCRYPTION_KEY=${ENC_KEY}
AUTH_SECRET=${AUTH_SEC}
POSTGRES_USER=infisical
POSTGRES_PASSWORD=${PG_PASS}
POSTGRES_DB=infisical
DB_CONNECTION_URI=postgres://infisical:${PG_PASS}@db:5432/infisical
REDIS_URL=redis://redis:6379
SITE_URL=http://100.108.131.71:8080
EOF
  chmod 600 .env
  echo ".env generado en /opt/infisical/.env (chmod 600)."
else
  echo ".env ya existe, se conserva intacto."
fi

docker compose up -d
docker compose ps