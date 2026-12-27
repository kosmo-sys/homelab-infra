# ==============================================================================
# F3-01 — Ambiente QA: qa-staging (Gamesys — 10.11.11.83)
#
# Propósito:
#   VM dedicada al ambiente QA, separada de dev-agents para que los agentes de
#   código no puedan modificar ni hacer trampa en QA.
#   - Inbound (DROP por defecto):
#       * SSH TCP 22 solo desde devops-core (10.11.11.81, deploy de Jenkins)
#         y Tailscale (100.64.0.0/10, administración). dev-agents NUNCA entra por SSH.
#       * HTTP/HTTPS TCP 80,443 desde dev-agents (10.11.11.82, smoke tests de
#         solo lectura) y Tailscale (100.64.0.0/10).
#       * ICMP (ping).
#   - Outbound (ACCEPT por defecto): drops anti-cheat hacia Proxmox
#     (Prodsys/Gamesys), pfSense UI/SSH y Prod DMZ (VLAN 50).
#   Las reglas puntuales de entrada desde qa-staging hacia infisical (8080) y
#   devops-core (443, 5050, 3100) están en firewall.tf.
# ==============================================================================

resource "proxmox_virtual_environment_vm" "qa_staging" {
  provider    = proxmox.gamesys
  name        = "qa-staging"
  description = "Ambiente QA (Fase 3)"
  tags        = ["fase3", "qa", "qa-staging"]
  node_name   = var.gamesys_node
  vm_id       = 183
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
    dedicated = 4096
    floating  = 2048 # ballooning: minimo 2048 MB, maximo 4096 MB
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
        address = "10.11.11.83/24"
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

resource "proxmox_virtual_environment_firewall_options" "qa_staging" {
  provider      = proxmox.gamesys
  node_name     = var.gamesys_node
  vm_id         = proxmox_virtual_environment_vm.qa_staging.vm_id
  enabled       = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "qa_staging" {
  provider  = proxmox.gamesys
  node_name = var.gamesys_node
  vm_id     = proxmox_virtual_environment_vm.qa_staging.vm_id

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
    source  = "10.11.11.81/32"
    comment = "SSH deploy solo desde devops-core (Jenkins)"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "22"
    source  = "100.64.0.0/10"
    comment = "SSH admin solo desde Tailscale"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "80,443"
    source  = "10.11.11.82/32"
    comment = "HTTP/HTTPS smoke tests desde dev-agents (sin SSH)"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "80,443"
    source  = "100.64.0.0/10"
    comment = "HTTP/HTTPS admin desde Tailscale"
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

output "qa_staging_vm" {
  value = {
    node  = var.gamesys_node
    vm_id = proxmox_virtual_environment_vm.qa_staging.vm_id
    ip    = "10.11.11.83"
    ssh   = "ssh ops@10.11.11.83 (solo desde devops-core o Tailscale)"
  }
}
