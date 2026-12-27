#!/usr/bin/env bash
# ============================================================================
# Resolvedor DNS local en dev-agents para las apps QA (qa-<nombre>.kosmosys.work)
#
# Por que:
#   El registro publico qa-<nombre>.kosmosys.work apunta a la IP Tailscale de
#   qa-staging (100.91.79.110), para que Mal entre desde su PC o Android solo
#   por Tailscale. dev-agents NO esta en Tailscale (a proposito), asi que ahi
#   ese nombre resolveria a una IP 100.x inalcanzable y los smoke tests de QA
#   fallarian.
#
# Por que un proxy DNS local delante de dnsmasq:
#   dnsmasq solo soporta comodines de sufijo (.dominio), no de prefijo
#   (qa-*.kosmosys.work). Por eso:
#     1. dnsmasq escucha en 127.0.0.1:5353 (lee /etc/hosts + reenvia a 1.1.1.1 y 9.9.9.9).
#     2. /usr/local/sbin/qa-dns-proxy.py (systemd qa-dns-proxy.service) escucha
#        en 127.0.0.1:53 (UDP y TCP):
#          - Si la consulta coincide con ^qa-[a-z0-9][a-z0-9-]{0,31}.kosmosys.work$:
#              * Tipo A    -> responde 10.11.11.83 (TTL 60)
#              * Tipo AAAA -> responde NOERROR vacio (evita espera IPv6)
#          - Todo lo demas (incluyendo <nombre>.kosmosys.work de Prod y
#            gitlab/jenkins/plane.kosmosys.work en /etc/hosts) se reenvia a
#            dnsmasq en 127.0.0.1:5353.
#     3. systemd-resolved usa 127.0.0.1 como unico upstream (Domains=~.).
#
# Uso (desde una copia del repo, como ops con sudo):
#   sudo bash bootstrap/dev-agents-qa-resolver.sh
# Paso obligatorio al recrear dev-agents (y al migrar desde *.qa.kosmosys.work).
# ============================================================================
set -euo pipefail

QA_LAN_IP="10.11.11.83"
UPSTREAMS="1.1.1.1 9.9.9.9"
DNSMASQ_PORT="5353"
DNSMASQ_CONF="/etc/dnsmasq.d/qa-local.conf"
PROXY_BIN="/usr/local/sbin/qa-dns-proxy.py"
PROXY_UNIT="/etc/systemd/system/qa-dns-proxy.service"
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
if ! command -v dnsmasq >/dev/null 2>&1 || ! command -v python3 >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y -qq dnsmasq python3
fi

# 1. dnsmasq en 127.0.0.1:5353 (upstream local para todo excepto qa-<nombre>.kosmosys.work)
install -d -m 755 /etc/dnsmasq.d
tmp="$(mktemp)"
{
  echo "# Gestionado por homelab-infra/bootstrap/dev-agents-qa-resolver.sh"
  echo "listen-address=127.0.0.1"
  echo "bind-interfaces"
  echo "port=${DNSMASQ_PORT}"
  echo "no-resolv"
  for s in $UPSTREAMS; do echo "server=$s"; done
  echo "domain-needed"
  echo "bogus-priv"
  echo "cache-size=1000"
} > "$tmp"
install -m 644 -o root -g root "$tmp" "$DNSMASQ_CONF"
rm -f "$tmp"

# 2. Proxy DNS minimo sin dependencias externas para qa-<nombre>.kosmosys.work
cat > "$PROXY_BIN" <<'PYEOF'
#!/usr/bin/env python3
"""Minimal local DNS proxy for dev-agents:
Answers qa-<nombre>.kosmosys.work with QA_LAN_IP (A) / empty NOERROR (AAAA),
and forwards everything else to local dnsmasq on 127.0.0.1:5353.
"""
import os
import re
import socket
import struct
import threading

QA_LAN_IP = os.environ.get("QA_LAN_IP", "10.11.11.83")
UPSTREAM_HOST = os.environ.get("UPSTREAM_HOST", "127.0.0.1")
UPSTREAM_PORT = int(os.environ.get("UPSTREAM_PORT", "5353"))
LISTEN_HOST = os.environ.get("LISTEN_HOST", "127.0.0.1")
LISTEN_PORT = int(os.environ.get("LISTEN_PORT", "53"))
QA_RE = re.compile(r"^qa-[a-z0-9][a-z0-9-]{0,31}\.kosmosys\.work$", re.IGNORECASE)


def parse_question(pkt: bytes):
    if len(pkt) < 12:
        return None
    qdcount = struct.unpack("!H", pkt[4:6])[0]
    if qdcount < 1:
        return None
    idx = 12
    labels = []
    while idx < len(pkt):
        length = pkt[idx]
        idx += 1
        if length == 0:
            break
        if length & 0xC0 or idx + length > len(pkt):
            return None
        labels.append(pkt[idx : idx + length].decode("ascii", errors="ignore"))
        idx += length
    if idx + 4 > len(pkt):
        return None
    qtype, qclass = struct.unpack("!HH", pkt[idx : idx + 4])
    qname = ".".join(labels)
    qend = idx + 4
    return qname, qtype, qclass, qend


def build_qa_response(pkt: bytes, qtype: int, qclass: int, qend: int) -> bytes:
    txid = pkt[0:2]
    req_flags = struct.unpack("!H", pkt[2:4])[0]
    rd = req_flags & 0x0100
    resp_flags = 0x8480 | rd
    question = pkt[12:qend]
    if qtype == 1 and qclass == 1:
        header = txid + struct.pack("!HHHHH", resp_flags, 1, 1, 0, 0)
        rdata = socket.inet_aton(QA_LAN_IP)
        answer = struct.pack("!HHHLH", 0xC00C, 1, 1, 60, 4) + rdata
        return header + question + answer
    header = txid + struct.pack("!HHHHH", resp_flags, 1, 0, 0, 0)
    return header + question


def forward_udp(pkt: bytes) -> bytes:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(3.0)
        s.sendto(pkt, (UPSTREAM_HOST, UPSTREAM_PORT))
        resp, _ = s.recvfrom(4096)
        return resp


def handle_packet(pkt: bytes) -> bytes:
    parsed = parse_question(pkt)
    if parsed is not None:
        qname, qtype, qclass, qend = parsed
        if QA_RE.fullmatch(qname):
            return build_qa_response(pkt, qtype, qclass, qend)
    return forward_udp(pkt)


def serve_udp():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((LISTEN_HOST, LISTEN_PORT))
    while True:
        pkt, addr = sock.recvfrom(4096)
        def _reply(p=pkt, a=addr):
            try:
                resp = handle_packet(p)
                sock.sendto(resp, a)
            except Exception:
                pass
        threading.Thread(target=_reply, daemon=True).start()


def serve_tcp():
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((LISTEN_HOST, LISTEN_PORT))
    sock.listen(32)
    while True:
        conn, _ = sock.accept()
        def _handle(c=conn):
            try:
                c.settimeout(3.0)
                hdr = c.recv(2)
                if len(hdr) < 2:
                    return
                size = struct.unpack("!H", hdr)[0]
                buf = b""
                while len(buf) < size:
                    chunk = c.recv(size - len(buf))
                    if not chunk:
                        return
                    buf += chunk
                resp = handle_packet(buf)
                c.sendall(struct.pack("!H", len(resp)) + resp)
            except Exception:
                pass
            finally:
                c.close()
        threading.Thread(target=_handle, daemon=True).start()


if __name__ == "__main__":
    threading.Thread(target=serve_tcp, daemon=True).start()
    serve_udp()
PYEOF
chmod 755 "$PROXY_BIN"
chown root:root "$PROXY_BIN"

cat > "$PROXY_UNIT" <<UNITEOF
[Unit]
Description=Local DNS proxy for qa-<nombre>.kosmosys.work -> ${QA_LAN_IP}
After=network.target dnsmasq.service
Requires=dnsmasq.service

[Service]
Type=simple
Environment=QA_LAN_IP=${QA_LAN_IP}
Environment=UPSTREAM_HOST=127.0.0.1
Environment=UPSTREAM_PORT=${DNSMASQ_PORT}
Environment=LISTEN_HOST=127.0.0.1
Environment=LISTEN_PORT=53
ExecStart=/usr/bin/python3 ${PROXY_BIN}
Restart=always
RestartSec=2

[Install]
WantedBy=multi-user.target
UNITEOF
chmod 644 "$PROXY_UNIT"

# 3. systemd-resolved -> 127.0.0.1
install -d -m 755 /etc/systemd/resolved.conf.d
cat > "$RESOLVED_CONF" <<'RESEOF'
# Gestionado por homelab-infra/bootstrap/dev-agents-qa-resolver.sh
[Resolve]
DNS=127.0.0.1
Domains=~.
DNSStubListener=yes
RESEOF
chmod 644 "$RESOLVED_CONF"

dnsmasq --test
systemctl daemon-reload
systemctl enable dnsmasq qa-dns-proxy
systemctl restart dnsmasq
systemctl restart qa-dns-proxy
systemctl restart systemd-resolved

echo "Verificando resolucion en dev-agents:"
getent ahosts qa-prueba.kosmosys.work | head -n 2
getent ahosts gitlab.kosmosys.work | head -n 2
