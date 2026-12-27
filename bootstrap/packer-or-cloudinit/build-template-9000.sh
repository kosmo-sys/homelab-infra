#!/usr/bin/env bash
set -euo pipefail

VMID=9000
STORAGE="local-lvm"
IMG_URL="https://cloud.debian.org/images/cloud/bookworm/latest/debian-12-generic-amd64.qcow2"
IMG="/tmp/debian-12-generic-amd64.qcow2"

apt-get update && apt-get install -y libguestfs-tools curl

curl -fL "$IMG_URL" -o "$IMG"

virt-customize -a "$IMG" \
  --install qemu-guest-agent,fail2ban,cloud-guest-utils,ca-certificates,curl,gnupg,jq \
  --run-command 'install -m 0755 -d /etc/apt/keyrings' \
  --run-command 'curl -fsSL https://download.docker.com/linux/debian/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg && chmod a+r /etc/apt/keyrings/docker.gpg' \
  --run-command 'echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/debian bookworm stable" > /etc/apt/sources.list.d/docker.list' \
  --run-command 'curl -fsSL https://apt.grafana.com/gpg.key | gpg --dearmor -o /etc/apt/keyrings/grafana.gpg && chmod a+r /etc/apt/keyrings/grafana.gpg' \
  --run-command 'echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list' \
  --run-command 'apt-get update && apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin alloy' \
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
  --truncate /etc/machine-id

qm destroy "$VMID" --purge 2>/dev/null || true
qm create "$VMID" --name debian12-homelab-template --memory 2048 --cores 2 --cpu host \
  --net0 virtio,bridge=vmbr0 --scsihw virtio-scsi-single --ostype l26
qm importdisk "$VMID" "$IMG" "$STORAGE"
qm set "$VMID" --scsi0 "${STORAGE}:vm-${VMID}-disk-0,discard=on,ssd=1" \
  --ide2 "${STORAGE}:cloudinit" --boot order=scsi0 \
  --serial0 socket --vga serial0 --agent enabled=1
qm template "$VMID"
rm -f "$IMG"

echo "Template $VMID listo en $(hostname)!"