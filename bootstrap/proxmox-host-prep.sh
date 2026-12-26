#!/usr/bin/env bash
# Reproducible Day-0 preparation for Proxmox VE 9 (Debian trixie) hosts.
# Usage:
#   ./proxmox-host-prep.sh --role prodsys
#   ./proxmox-host-prep.sh --role gamesys
set -euo pipefail

ROLE="${2:-}"
if [[ "${1:-}" != "--role" || ( "$ROLE" != "prodsys" && "$ROLE" != "gamesys" ) ]]; then
  echo "Usage: $0 --role <prodsys|gamesys>" >&2
  exit 1
fi

echo "==> [1/4] Configuring Proxmox VE 9 no-subscription repositories..."
for f in /etc/apt/sources.list.d/pve-enterprise.sources /etc/apt/sources.list.d/ceph.sources; do
  if [[ -f "$f" ]]; then
    if grep -q '^Enabled:' "$f"; then
      sed -i 's/^Enabled:.*/Enabled: false/' "$f"
    else
      echo "Enabled: false" >> "$f"
    fi
  fi
done

cat <<'REPO' > /etc/apt/sources.list.d/pve-no-subscription.sources
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
REPO

echo "==> [2/4] Installing avahi-daemon (mDNS .local) and Tailscale..."
apt-get update
apt-get install -y avahi-daemon curl
systemctl enable --now avahi-daemon

if ! command -v tailscale >/dev/null 2>&1; then
  curl -fsSL https://tailscale.com/install.sh | sh
fi

if [[ "$ROLE" == "prodsys" ]]; then
  echo "==> [3/4] Enabling bridge-vlan-aware (VLAN 50 DMZ) on vmbr0..."
  if ! grep -q 'bridge-vlan-aware yes' /etc/network/interfaces; then
    cp /etc/network/interfaces /etc/network/interfaces.bak
    sed -i '/bridge-fd 0/a \        bridge-vlan-aware yes\n        bridge-vids 2-4094' /etc/network/interfaces
  fi

  echo "==> [4/4] Enabling Intel IOMMU & VFIO modules for QuickSync passthrough..."
  if ! grep -q 'intel_iommu=on' /etc/default/grub; then
    cp /etc/default/grub /etc/default/grub.bak
    sed -i 's/GRUB_CMDLINE_LINUX_DEFAULT="quiet"/GRUB_CMDLINE_LINUX_DEFAULT="quiet intel_iommu=on iommu=pt"/' /etc/default/grub
    update-grub
  fi
  for mod in vfio vfio_iommu_type1 vfio_pci; do
    grep -qxF "$mod" /etc/modules || echo "$mod" >> /etc/modules
  done
  update-initramfs -u -k all
  echo "Done! Run 'tailscale up --ssh=false' (disable key expiry in Tailscale Admin) and then 'reboot'."
else
  echo "==> [3/4] Skipping VLAN 50 & Intel IOMMU (Gamesys role)."
  echo "Done! Run 'tailscale up --ssh=false' (disable key expiry in Tailscale Admin)."
fi