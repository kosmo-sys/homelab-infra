locals {
  vm_name    = "prod-${var.project_slug}"
  vm_ip_only = split("/", var.vm_ip_cidr)[0]
  vm_disks = concat(
    [{
      interface = "scsi0"
      size      = var.os_disk_gb
      backup    = false
    }],
    var.data_disk_gb > 0 ? [{
      interface = "scsi1"
      size      = var.data_disk_gb
      backup    = true
    }] : []
  )
  authorized_ssh_keys = concat(
    [trimspace(tls_private_key.vm_ssh.public_key_openssh)],
    [for k in var.extra_ssh_authorized_keys : trimspace(k) if trimspace(k) != ""]
  )
}

# Unique ed25519 SSH keypair per Prod VM (never reused across projects).
# Private key is written into Infisical app-<slug>-deploy/prod:/ (infisical.tf), never into Git.
resource "tls_private_key" "vm_ssh" {
  algorithm = "ED25519"
}

# Provisioned purely via Proxmox HTTP API token (no SSH to Proxmox host, no snippets datastore,
# and no tunnel token written to the Proxmox host filesystem).
# Proxmox Firewall (firewall.tf) enforces IN: DROP ALL from creation; after apply, Jenkins
# bootstraps sshd loopback-only + cloudflared via Proxmox QEMU Guest Agent HTTP API, then
# runs Ansible exclusively through 'cloudflared access ssh', verifies SSH/tunnel, and stops
# the VM with onboot=0. promote-prod starts it and sets onboot=1 on successful promotion;
# ignore_changes = [started, on_boot] ensures later OpenTofu runs never power it off or
# revert autostart.
resource "proxmox_virtual_environment_vm" "prod_app" {
  name        = local.vm_name
  node_name   = var.node
  vm_id       = var.vm_id
  pool_id     = var.proxmox_pool_id
  description = "Isolated Prod VM for ${var.project_slug} (VLAN 50 / prod-isolated, managed by OpenTofu)"
  tags        = ["prod", "vlan50", "app-${var.project_slug}", "managed-by-tofu"]

  on_boot = false
  started = true

  agent {
    enabled = true
    timeout = "5m"
  }

  clone {
    vm_id = var.template_vm_id
    full  = true
  }

  cpu {
    cores = var.vm_cores
    type  = "host"
  }

  memory {
    dedicated = var.vm_memory_mb
  }

  scsi_hardware = "virtio-scsi-single"

  # scsi0: OS + Docker Engine + images (excluded from backups; recreatable from GitOps).
  # scsi1 (optional, data_disk_gb > 0): Dedicated local DB / persistent app data mounted
  # at /var/lib/app-data. Included in weekly Proxmox Backup Server job; online resize via
  # tofu apply + resize-db-disk.yml. data_disk_gb = 0 omits this second disk.
  dynamic "disk" {
    for_each = local.vm_disks
    content {
      datastore_id = var.datastore_id
      interface    = disk.value.interface
      size         = disk.value.size
      discard      = "on"
      iothread     = true
      ssd          = true
      backup       = disk.value.backup
    }
  }

  network_device {
    bridge   = var.vm_bridge
    vlan_id  = var.vlan_tag
    firewall = true
    model    = "virtio"
  }

  serial_device {}

  vga {
    type = "serial0"
  }

  initialization {
    datastore_id = var.datastore_id

    dns {
      # Public resolvers required because OUT to RFC1918 is DROPped.
      servers = ["1.1.1.1", "9.9.9.9"]
    }

    ip_config {
      ipv4 {
        address = var.vm_ip_cidr
        gateway = var.vm_gateway
      }
    }

    user_account {
      username = var.vm_ssh_user
      keys     = local.authorized_ssh_keys
    }
  }

  lifecycle {
    prevent_destroy = false
    ignore_changes  = [started, on_boot]
  }
}
