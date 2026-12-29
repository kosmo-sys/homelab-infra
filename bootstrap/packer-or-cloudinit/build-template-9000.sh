#!/usr/bin/env bash
set -euo pipefail

VMID=9000
STORAGE="local-lvm"
IMG_URL="https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-generic-amd64.qcow2"
IMG="/tmp/debian-12-generic-amd64.qcow2"
CLOUDFLARED_VERSION="${CLOUDFLARED_VERSION:-2026.12.2}"
CLOUDFLARED_DEB_URL="${CLOUDFLARED_DEB_URL:-https://github.com/cloudflare/cloudflared/releases/download/${CLOUDFLARED_VERSION}/cloudflared-linux-amd64.deb}"
CLOUDFLARED_DEB_SHA256="${CLOUDFLARED_DEB_SHA256:-a260a36f2ca67f64f71c8cdfda0e1c7a5c8bc32c6da0bb186f4a3e4481a11ac9}"
INFISICAL_VERSION="${INFISICAL_VERSION:-0.46.4}"
INFISICAL_DEB_URL="${INFISICAL_DEB_URL:-https://github.com/Infisical/cli/releases/download/v${INFISICAL_VERSION}/infisical_${INFISICAL_VERSION}_linux_amd64.deb}"
INFISICAL_DEB_SHA256="${INFISICAL_DEB_SHA256:-1b4acc884206522fffb5424383ac1a694ca6ee7c5bd6c1fb9f9519dabeb030d0}"
CLOUDFLARED_DEB="/tmp/cloudflared_${CLOUDFLARED_VERSION}_linux_amd64.deb"
INFISICAL_DEB="/tmp/infisical_${INFISICAL_VERSION}_linux_amd64.deb"

cleanup() {
  rm -f "$IMG" "$CLOUDFLARED_DEB" "$INFISICAL_DEB"
}
trap cleanup EXIT

apt-get update && apt-get install -y libguestfs-tools curl

curl -fL --retry 3 "$IMG_URL" -o "$IMG"
curl -fsSL --retry 3 "$CLOUDFLARED_DEB_URL" -o "$CLOUDFLARED_DEB"
printf '%s  %s\n' "$CLOUDFLARED_DEB_SHA256" "$CLOUDFLARED_DEB" | sha256sum -c -
curl -fsSL --retry 3 "$INFISICAL_DEB_URL" -o "$INFISICAL_DEB"
printf '%s  %s\n' "$INFISICAL_DEB_SHA256" "$INFISICAL_DEB" | sha256sum -c -

virt-customize -a "$IMG" \
  --install qemu-guest-agent,fail2ban,cloud-guest-utils,ca-certificates,curl,gnupg,jq,e2fsprogs,parted,age,sudo,python3 \
  --run-command 'install -m 0755 -d /etc/apt/keyrings' \
  --run-command 'curl -fsSL https://download.docker.com/linux/debian/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg && chmod a+r /etc/apt/keyrings/docker.gpg' \
  --run-command 'echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian bookworm stable" > /etc/apt/sources.list.d/docker.list' \
  --run-command 'curl -fsSL https://apt.grafana.com/gpg.key | gpg --dearmor -o /etc/apt/keyrings/grafana.gpg && chmod a+r /etc/apt/keyrings/grafana.gpg' \
  --run-command 'echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list' \
  --run-command 'apt-get update && apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin alloy' \
  --upload "$CLOUDFLARED_DEB:/tmp/cloudflared.deb" \
  --run-command 'dpkg -i /tmp/cloudflared.deb && rm -f /tmp/cloudflared.deb' \
  --upload "$INFISICAL_DEB:/tmp/infisical.deb" \
  --run-command 'dpkg -i /tmp/infisical.deb && rm -f /tmp/infisical.deb' \
  --run-command 'for b in cloudflared infisical age parted mkfs.ext4 e2fsck growpart jq python3 sudo; do command -v "$b" >/dev/null || { echo "Falta binario en plantilla: $b" >&2; exit 1; }; done' \
  --run-command 'cloudflared --version' \
  --run-command 'infisical --version' \
  --run-command 'systemctl enable qemu-guest-agent docker alloy fail2ban' \
  --write '/etc/ssh/sshd_config.d/99-homelab-hardening.conf:PermitRootLogin no
PasswordAuthentication no
PubkeyAuthentication yes
MaxAuthTries 3
X11Forwarding no
AllowAgentForwarding no
' \
  --write '/etc/ssh/sshd_config.d/99-localhost-only.conf.disabled:ListenAddress 127.0.0.1
' \
  --timezone America/Santiago \
  --run-command 'echo America/Santiago > /etc/timezone' \
  --write '/etc/fail2ban/jail.d/sshd-backend-systemd.local:[sshd]
# Las VMs no tienen rsyslog: sshd registra solo en el journal.
backend = systemd
' \
  --run-command 'apt-get clean && rm -rf /var/lib/apt/lists/*' \
  --truncate /etc/machine-id

qm destroy "$VMID" --purge 2>/dev/null || true
qm create "$VMID" --name debian12-homelab-template --memory 2048 --cores 2 --cpu host \
  --net0 virtio,bridge=vmbr0 --scsihw virtio-scsi-single --ostype l26
qm importdisk "$VMID" "$IMG" "$STORAGE"
qm set "$VMID" --scsi0 "${STORAGE}:vm-${VMID}-disk-0,discard=on,ssd=1" \
  --ide2 "${STORAGE}:cloudinit" --boot order=scsi0 \
  --serial0 socket --vga serial0 --agent enabled=1
qm template "$VMID"

echo "Template $VMID listo en $(hostname)!"