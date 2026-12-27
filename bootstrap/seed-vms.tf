# ==============================================================================
# F0-04 — Seed VMs de Día 0 (infisical en Prodsys + devops-core en Gamesys)
# Uso:
#   1. Copia day0.tfvars.example -> day0.tfvars y pega tus 2 tokens
#   2. tofu init
#   3. tofu plan  -var-file=day0.tfvars
#   4. tofu apply -var-file=day0.tfvars
# ==============================================================================

terraform {
  required_version = ">= 1.6.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.70"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.13"
    }
    infisical = {
      source  = "infisical/infisical"
      version = "~> 0.20"
    }
  }
}

# --- Variables ----------------------------------------------------------------

variable "prodsys_endpoint" {
  type    = string
  default = "https://100.70.23.90:8006/"
}

variable "prodsys_node" {
  type    = string
  default = "prodsys"
}

variable "prodsys_token" {
  type        = string
  sensitive   = true
  description = "API token en formato tofu@pve!jenkins=<UUID> creado en Prodsys"
}

variable "gamesys_endpoint" {
  type    = string
  default = "https://100.122.195.13:8006/"
}

variable "gamesys_node" {
  type    = string
  default = "gamesys"
}

variable "gamesys_token" {
  type        = string
  sensitive   = true
  description = "API token en formato tofu@pve!jenkins=<UUID> creado en Gamesys"
}

variable "ssh_public_key_path" {
  type        = string
  default     = "./ops_id_ed25519.pub"
  description = "Llave pública SSH que Cloud-Init inyectará al usuario ops"
}

variable "gateway" {
  type    = string
  default = "10.11.11.1"
}

variable "dns_servers" {
  type    = list(string)
  default = ["1.1.1.1", "9.9.9.9"]
}

locals {
  ssh_public_key = trimspace(file(pathexpand(var.ssh_public_key_path)))
}

# --- Providers (1 por cada nodo Proxmox independiente) ------------------------

provider "proxmox" {
  alias     = "prodsys"
  endpoint  = var.prodsys_endpoint
  api_token = var.prodsys_token
  insecure  = true # Certificado autofirmado de Proxmox en LAN
}

provider "proxmox" {
  alias     = "gamesys"
  endpoint  = var.gamesys_endpoint
  api_token = var.gamesys_token
  insecure  = true # Certificado autofirmado de Proxmox en LAN
}

# --- Seed VM 1: infisical (Prodsys — 10.11.11.80) -----------------------------

resource "proxmox_virtual_environment_vm" "infisical" {
  provider    = proxmox.prodsys
  name        = "infisical"
  description = "Vault centralizado de secretos (Seed VM Dia 0)"
  tags        = ["seed", "core", "infisical"]
  node_name   = var.prodsys_node
  vm_id       = 180
  on_boot     = true

  clone {
    vm_id = 9000
    full  = true
  }

  agent {
    enabled = true
  }

  cpu {
    cores = 2
    type  = "host"
  }

  memory {
    dedicated = 2048
  }

  scsi_hardware = "virtio-scsi-single"

  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    size         = 20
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
        address = "10.11.11.80/24"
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

# --- Seed VM 2: devops-core (Gamesys — 10.11.11.81) ---------------------------

resource "proxmox_virtual_environment_vm" "devops_core" {
  provider    = proxmox.gamesys
  name        = "devops-core"
  description = "Control Plane: GitLab CE, Jenkins, Plane CE, Grafana, Loki, notify-router"
  tags        = ["seed", "core", "devops-core"]
  node_name   = var.gamesys_node
  vm_id       = 181
  on_boot     = true

  clone {
    vm_id = 9000
    full  = true
  }

  agent {
    enabled = true
  }

  cpu {
    cores = 6
    type  = "host"
  }

  memory {
    dedicated = 12288
  }

  scsi_hardware = "virtio-scsi-single"

  disk {
    datastore_id = "local-lvm"
    interface    = "scsi0"
    size         = 140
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
        address = "10.11.11.81/24"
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

# --- Outputs ------------------------------------------------------------------

output "seed_vms" {
  value = {
    infisical   = { node = var.prodsys_node, vm_id = proxmox_virtual_environment_vm.infisical.vm_id, ip = "10.11.11.80", ssh = "ssh ops@100.108.131.71" }
    devops_core = { node = var.gamesys_node, vm_id = proxmox_virtual_environment_vm.devops_core.vm_id, ip = "10.11.11.81", ssh = "ssh ops@100.83.196.69" }
  }
}