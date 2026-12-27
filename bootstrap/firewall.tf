# ==============================================================================
# F1-06 — Proxmox Firewall (Acceso administrativo solo por Tailscale)
#
# Política:
#   - LAN casera (10.11.11.0/24): BLOQUEADA en infisical y devops-core.
#   - Tailscale (UDP 41641 + tráfico saliente conntrack): PERMITIDO.
#   - Prod DMZ (VLAN 50 — 10.50.0.0/24): solo puertos puntuales:
#       * infisical:   TCP 8080 (Infisical Agent)
#       * devops-core: TCP 3100 (Loki) y TCP 5050 (GitLab Container Registry)
#   - Otras VMs sin firewall=true en su NIC (ej. gameservers) no se ven afectadas.
# ==============================================================================

# --- 1. Reglas de host (Prodsys y Gamesys) para asegurar acceso por Tailscale -

resource "proxmox_virtual_environment_firewall_rules" "prodsys_cluster" {
  provider = proxmox.prodsys

  rule {
    type    = "in"
    action  = "ACCEPT"
    iface   = "tailscale0"
    comment = "Permitir administracion por Tailscale en Prodsys"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "udp"
    dport   = "41641"
    comment = "Permitir Tailscale WireGuard directo en Prodsys"
  }
}

resource "proxmox_virtual_environment_cluster_firewall" "prodsys" {
  provider   = proxmox.prodsys
  depends_on = [proxmox_virtual_environment_firewall_rules.prodsys_cluster]

  enabled        = true
  input_policy   = "DROP"
  output_policy  = "ACCEPT"
  forward_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "gamesys_cluster" {
  provider = proxmox.gamesys

  rule {
    type    = "in"
    action  = "ACCEPT"
    iface   = "tailscale0"
    comment = "Permitir administracion por Tailscale en Gamesys"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "udp"
    dport   = "41641"
    comment = "Permitir Tailscale WireGuard directo en Gamesys"
  }
}

resource "proxmox_virtual_environment_cluster_firewall" "gamesys" {
  provider   = proxmox.gamesys
  depends_on = [proxmox_virtual_environment_firewall_rules.gamesys_cluster]

  enabled        = true
  input_policy   = "DROP"
  output_policy  = "ACCEPT"
  forward_policy = "ACCEPT"
}

# --- 2. Firewall de VM: infisical (VMID 180 en Prodsys) -----------------------

resource "proxmox_virtual_environment_firewall_options" "infisical" {
  provider   = proxmox.prodsys
  depends_on = [proxmox_virtual_environment_vm.infisical]

  node_name     = proxmox_virtual_environment_vm.infisical.node_name
  vm_id         = proxmox_virtual_environment_vm.infisical.vm_id
  enabled       = true
  dhcp          = false
  macfilter     = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "infisical" {
  provider   = proxmox.prodsys
  depends_on = [proxmox_virtual_environment_firewall_options.infisical]

  node_name = proxmox_virtual_environment_vm.infisical.node_name
  vm_id     = proxmox_virtual_environment_vm.infisical.vm_id

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "udp"
    dport   = "41641"
    comment = "Tailscale WireGuard directo"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "8080"
    source  = "10.50.0.0/24"
    comment = "Prod DMZ (VLAN 50) -> Infisical Agent"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "8080"
    source  = "10.11.11.83/32"
    comment = "qa-staging -> Infisical"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "8080"
    source  = "10.11.11.82/32"
    comment = "dev-agents -> Infisical (lectura de SAIL_API_KEY para OpenCode)"
  }
}

# --- 3. Firewall de VM: devops-core (VMID 181 en Gamesys) ---------------------

resource "proxmox_virtual_environment_firewall_options" "devops_core" {
  provider   = proxmox.gamesys
  depends_on = [proxmox_virtual_environment_vm.devops_core]

  node_name     = proxmox_virtual_environment_vm.devops_core.node_name
  vm_id         = proxmox_virtual_environment_vm.devops_core.vm_id
  enabled       = true
  dhcp          = false
  macfilter     = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "devops_core" {
  provider   = proxmox.gamesys
  depends_on = [proxmox_virtual_environment_firewall_options.devops_core]

  node_name = proxmox_virtual_environment_vm.devops_core.node_name
  vm_id     = proxmox_virtual_environment_vm.devops_core.vm_id

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "udp"
    dport   = "41641"
    comment = "Tailscale WireGuard directo"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "3100"
    source  = "10.50.0.0/24"
    comment = "Prod DMZ (VLAN 50) -> Loki logs"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "5050"
    source  = "10.50.0.0/24"
    comment = "Prod DMZ (VLAN 50) -> GitLab Container Registry"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "443"
    source  = "10.50.0.0/24"
    comment = "Prod DMZ (VLAN 50) -> GitLab HTTPS (Registry auth realm)"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "443"
    source  = "10.11.11.82/32"
    comment = "HTTPS (Caddy: GitLab/Jenkins/Plane) desde dev-agents"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "2222"
    source  = "10.11.11.82/32"
    comment = "GitLab SSH desde dev-agents (devtools-git-broker)"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "443"
    source  = "10.11.11.83/32"
    comment = "HTTPS (Caddy: GitLab/Jenkins) desde qa-staging"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "5050"
    source  = "10.11.11.83/32"
    comment = "GitLab Container Registry desde qa-staging"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "3100"
    source  = "10.11.11.83/32"
    comment = "Loki logs desde qa-staging"
  }
}
