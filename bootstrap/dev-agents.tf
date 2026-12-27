# ==============================================================================
# F2-01 — Workspace de Agentes de Código: dev-agents (Gamesys — 10.11.11.82)
#
# Propósito:
#   VM dedicada donde viven los agentes de código y la CLI inmutable devtools.
#   Aislada por Proxmox Firewall de Proxmox (Prodsys/Gamesys), pfSense UI y
#   Prod DMZ (VLAN 50) para mantener la frontera anti-cheat.
# ==============================================================================

resource "proxmox_virtual_environment_vm" "dev_agents" {
  provider    = proxmox.gamesys
  name        = "dev-agents"
  description = "Workspace de agentes de codigo y CLI devtools (Fase 2)"
  tags        = ["fase2", "dev", "dev-agents"]
  node_name   = var.gamesys_node
  vm_id       = 182
  on_boot     = true

  clone {
    vm_id = 9000
    full  = true
  }

  agent {
    enabled = true
  }

  cpu {
    cores = 4
    type  = "host"
  }

  memory {
    dedicated = 8192
  }

  scsi_hardware = "virtio-scsi-single"

  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    size         = 80
    discard      = "on"
    ssd          = true
  }

  network_device {
    bridge   = "vmbr0"
    model    = "virtio"
    firewall = true
  }

  serial_device {}

  vga {
    type = "serial0"
  }

  initialization {
    datastore_id = "local-lvm"

    ip_config {
      ipv4 {
        address = "10.11.11.82/24"
        gateway = var.gateway
      }
    }

    dns {
      servers = var.dns_servers
    }

    user_account {
      username = "ops"
      keys     = [local.ssh_public_key]
    }
  }
}

resource "proxmox_virtual_environment_firewall_options" "dev_agents" {
  provider      = proxmox.gamesys
  node_name     = var.gamesys_node
  vm_id         = proxmox_virtual_environment_vm.dev_agents.vm_id
  enabled       = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "dev_agents" {
  provider  = proxmox.gamesys
  node_name = var.gamesys_node
  vm_id     = proxmox_virtual_environment_vm.dev_agents.vm_id

  # --- Inbound ---
  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "icmp"
    comment = "Allow ping"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "22"
    source  = "10.11.11.0/24"
    comment = "Bootstrap SSH from LAN (se cerrara al activar Cloudflare Tunnel ssh-dev)"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "22"
    source  = "100.64.0.0/10"
    comment = "SSH via Tailscale"
  }

  # --- Outbound Anti-Cheat Drops ---
  rule {
    type    = "out"
    action  = "DROP"
    dest    = "10.11.11.19"
    comment = "Anti-cheat: block Prodsys hypervisor"
  }

  rule {
    type    = "out"
    action  = "DROP"
    dest    = "10.11.11.3"
    comment = "Anti-cheat: block Gamesys hypervisor"
  }

  rule {
    type    = "out"
    action  = "DROP"
    proto   = "tcp"
    dport   = "22,80,443"
    dest    = "10.11.11.1"
    comment = "Anti-cheat: block pfSense admin UI/SSH"
  }

  rule {
    type    = "out"
    action  = "DROP"
    dest    = "10.50.0.0/24"
    comment = "Anti-cheat: block Prod DMZ VLAN 50"
  }
}

output "dev_agents_vm" {
  value = {
    node  = var.gamesys_node
    vm_id = proxmox_virtual_environment_vm.dev_agents.vm_id
    ip    = "10.11.11.82"
    ssh   = "ssh ops@10.11.11.82"
  }
}