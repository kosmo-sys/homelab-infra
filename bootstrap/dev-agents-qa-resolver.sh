#!/usr/bin/env bash
# ============================================================================
# Resolvedor DNS local en dev-agents para las apps QA (*.qa.kosmosys.work)
#
# Por que:
#   El registro publico *.qa.kosmosys.work apunta a la IP Tailscale de
#   qa-staging, para que Mal entre desde su PC o Android solo por Tailscale.
#   dev-agents NO esta en Tailscale (a proposito), asi que ahi ese nombre
#   resolveria a una IP 100.x inalcanzable y los smoke tests de QA fallarian.
#
# Que hace (idempotente, se puede volver a ejecutar):
#   1. Instala dnsmasq y lo deja escuchando SOLO en 127.0.0.1:53.
#   2. /etc/dnsmasq.d/qa-local.conf:
#        - address=/.qa.kosmosys.work/10.11.11.83  (comodin -> IP LAN de qa-staging)
#        - reenvia todo lo demas a 1.1.1.1 y 9.9.9.9 (los mismos DNS de la VM)
#        - lee /etc/hosts, asi que se mantienen las entradas de cloud-init
#          (gitlab/jenkins/plane.kosmosys.work -> 10.11.11.81)
#   3. /etc/systemd/resolved.conf.d/qa-local-dnsmasq.conf: systemd-resolved usa
#      127.0.0.1 como unico upstream (Domains=~.), sin tocar el symlink
#      /etc/resolv.conf ni la plantilla de hosts de cloud-init.
#
# Uso (desde una copia del repo, como ops con sudo):
#   sudo bash bootstrap/dev-agents-qa-resolver.sh
# Paso obligatorio al recrear dev-agents.
# ============================================================================
set -euo pipefail

QA_LAN_IP="10.11.11.83"
UPSTREAMS="1.1.1.1 9.9.9.9"
DNSMASQ_CONF="/etc/dnsmasq.d/qa-local.conf"
RESOLVED_CONF="/etc/systemd/resolved.conf.d/qa-local-dnsmasq.conf"

if [ "$(id -u)" -ne 0 ]; then
  echo "Ejecutar con sudo" >&2
  exit 1
fi

if [ "$(hostname)" != "dev-agents" ] && [ "${FORCE:-0}" != "1" ]; then
  echo "Este script es solo para dev-agents (hostname: $(hostname)). Usar FORCE=1 para forzar." >&2
  exit 1
fi

export DEBIAN_FRONTEND=noninteractive
if ! command -v dnsmasq >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y -qq dnsmasq
fi

# dnsmasq no debe usar los DNS del sistema (seria un bucle si apuntan a el).
install -d -m 755 /etc/dnsmasq.d
tmp="$(mktemp)"
{
  echo "# Gestionado por homelab-infra/bootstrap/dev-agents-qa-resolver.sh"
  echo "listen-address=127.0.0.1"
  echo "bind-interfaces"
  echo "port=53"
  echo "no-resolv"
  for s in $UPSTREAMS; do echo "server=$s"; done
  echo "domain-needed"
  echo "bogus-priv"
  echo "cache-size=1000"
  echo "# Apps QA: <slug>.qa.kosmosys.work -> qa-staging por LAN (dev-agents no esta en Tailscale)"
  echo "address=/.qa.kosmosys.work/$QA_LAN_IP"
} >"$tmp"
install -m 644 "$tmp" "$DNSMASQ_CONF"
rm -f "$tmp"

# El paquete trae un resolvconf hook que reescribiria DNS; no se usa aqui.
if [ -f /etc/default/dnsmasq ]; then
  if grep -q '^#\?IGNORE_RESOLVCONF=' /etc/default/dnsmasq; then
    sed -i 's/^#\?IGNORE_RESOLVCONF=.*/IGNORE_RESOLVCONF=yes/' /etc/default/dnsmasq
  else
    echo "IGNORE_RESOLVCONF=yes" >>/etc/default/dnsmasq
  fi
fi

dnsmasq --test

install -d -m 755 /etc/systemd/resolved.conf.d
tmp="$(mktemp)"
{
  echo "# Gestionado por homelab-infra/bootstrap/dev-agents-qa-resolver.sh"
  echo "[Resolve]"
  echo "DNS=127.0.0.1"
  echo "Domains=~."
} >"$tmp"
install -m 644 "$tmp" "$RESOLVED_CONF"
rm -f "$tmp"

systemctl enable dnsmasq >/dev/null 2>&1 || true
systemctl restart dnsmasq
systemctl restart systemd-resolved
sleep 2

echo "== Verificacion =="
fail=0
check() { # nombre esperado
  got="$(getent ahostsv4 "$1" | awk 'NR==1{print $1}')"
  if [ "$got" = "$2" ]; then echo "OK   $1 -> $got"; else echo "FAIL $1 -> ${got:-sin respuesta} (esperado $2)"; fail=1; fi
}
check prueba.qa.kosmosys.work "$QA_LAN_IP"
check otro-slug.qa.kosmosys.work "$QA_LAN_IP"
check gitlab.kosmosys.work 10.11.11.81
check jenkins.kosmosys.work 10.11.11.81
check plane.kosmosys.work 10.11.11.81
for h in github.com deb.debian.org registry-1.docker.io; do
  got="$(getent ahostsv4 "$h" | awk 'NR==1{print $1}')"
  if [ -n "$got" ]; then echo "OK   $h -> $got"; else echo "FAIL $h sin respuesta"; fail=1; fi
done
ls -la /etc/resolv.conf
systemctl is-active dnsmasq systemd-resolved
exit $fail
