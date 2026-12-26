#!/usr/bin/env bash
set -euo pipefail

cd /opt/plane

if [ ! -f .env ]; then
  PG_PASS=$(openssl rand -hex 24)
  MQ_PASS=$(openssl rand -hex 24)
  MINIO_USER=$(openssl rand -hex 10)
  MINIO_PASS=$(openssl rand -hex 20)
  SECRET=$(openssl rand -hex 32)
  LIVE_SECRET=$(openssl rand -hex 32)

  umask 077
  cat > .env <<EOF
APP_DOMAIN=plane.kosmosys.work
APP_RELEASE=v1.5.3

WEB_URL=https://plane.kosmosys.work
CORS_ALLOWED_ORIGINS=https://plane.kosmosys.work
DEBUG=0

SITE_ADDRESS=:80
NUM_PROXIES=2
TRUSTED_PROXIES=private_ranges

PGHOST=plane-db
PGDATABASE=plane
POSTGRES_USER=plane
POSTGRES_PASSWORD=${PG_PASS}
POSTGRES_DB=plane
POSTGRES_PORT=5432

RABBITMQ_HOST=plane-mq
RABBITMQ_USER=plane
RABBITMQ_PASSWORD=${MQ_PASS}
RABBITMQ_VHOST=plane

USE_MINIO=1
AWS_ACCESS_KEY_ID=${MINIO_USER}
AWS_SECRET_ACCESS_KEY=${MINIO_PASS}
AWS_S3_ENDPOINT_URL=http://plane-minio:9000
AWS_S3_BUCKET_NAME=uploads

SECRET_KEY=${SECRET}
LIVE_SERVER_SECRET_KEY=${LIVE_SECRET}
EOF
  chmod 600 .env
  echo ".env generado en /opt/plane/.env (chmod 600)."
else
  echo ".env ya existe, se conserva intacto."
  chmod 600 .env
fi

docker compose up -d
docker compose ps -a
