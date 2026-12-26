#!/usr/bin/env bash
set -euo pipefail

cd /opt/devops-core

if [ ! -f .env ]; then
  GF_PASS=$(openssl rand -hex 16)
  cat > .env <<EOF
GF_SECURITY_ADMIN_USER=admin
GF_SECURITY_ADMIN_PASSWORD=${GF_PASS}
GF_ANALYTICS_REPORTING_ENABLED=false
GF_ANALYTICS_CHECK_FOR_UPDATES=false
EOF
  chmod 600 .env
  echo ".env generado en /opt/devops-core/.env (chmod 600)."
  echo "Grafana admin password guardado en /opt/devops-core/.env"
else
  echo ".env ya existe, se conserva intacto."
fi

docker compose up -d
docker compose ps