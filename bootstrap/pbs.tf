# ==============================================================================
# Respaldos con Proxmox Backup Server (PBS)
#
# Arquitectura:
#   - pbs-gamesys (VMID 184, 10.11.11.84 en Gamesys): recibe respaldos desde Prodsys.
#   - pbs-prodsys (VMID 185, 10.11.11.85 en Prodsys): sincroniza (pull) el datastore
#     "apps" desde pbs-gamesys con remove-vanished=true para mantener una copia idéntica.
#   - Pool "apps" en Prodsys + trabajo semanal nocturno en modo snapshot (sin apagar VMs),
#     conservando los últimos 4 respaldos (solo disco de datos scsi1; scsi0 excluido en
#     tofu/modules/prod-app-vm).
#
# Despliegue en dos pasos (por la dependencia circular del certificado/token PBS):
#   1. Aplicar con pbs_register_prodsys_storage = false (crea pool, VMs y firewall).
#   2. Unir ambas VMs a Tailscale y ejecutar ansible/playbooks/bootstrap-pbs.yml.
#   3. Aplicar con pbs_register_prodsys_storage = true + pbs_gamesys_fingerprint +
#      pbs_gamesys_backup_password (registra el storage PBS y el backup job en Prodsys).
# ==============================================================================

# --- Variables ----------------------------------------------------------------

variable "create_apps_pool" {
  type        = bool
  default     = true
  description = "Crear el pool Proxmox 'apps' en Prodsys. Poner en false si ya existe y no se importa."
}

variable "pbs_gamesys_vm_id" {
  type    = number
  default = 184
}

variable "pbs_gamesys_ip" {
  type        = string
  default     = "10.11.11.84/24"
  description = "IP LAN fija de pbs-gamesys (fuera del pool DHCP .100+)"
}

variable "pbs_gamesys_cores" {
  type    = number
  default = 2
}

variable "pbs_gamesys_memory_mb" {
  type        = number
  default     = 2048
  description = "RAM dedicada para pbs-gamesys (Gamesys tiene 32 GB totales; mantener liviano)"
}

variable "pbs_gamesys_os_datastore_id" {
  type    = string
  default = "local-lvm"
}

variable "pbs_gamesys_data_datastore_id" {
  type        = string
  default     = "local-lvm"
  description = "Storage Proxmox en Gamesys para el disco de datastore PBS (scsi1)"
}

variable "pbs_gamesys_data_disk_gb" {
  type        = number
  default     = 100
  description = "Tamaño en GB del disco de datastore PBS en Gamesys (scsi1)"
}

variable "pbs_prodsys_vm_id" {
  type    = number
  default = 185
}

variable "pbs_prodsys_ip" {
  type        = string
  default     = "10.11.11.85/24"
  description = "IP LAN fija de pbs-prodsys (fuera del pool DHCP .100+)"
}

variable "pbs_prodsys_cores" {
  type    = number
  default = 2
}

variable "pbs_prodsys_memory_mb" {
  type    = number
  default = 2048
}

variable "pbs_prodsys_os_datastore_id" {
  type    = string
  default = "local-lvm"
}

variable "pbs_prodsys_data_datastore_id" {
  type        = string
  default     = "local-lvm"
  description = "Storage Proxmox en Prodsys para el disco de datastore PBS (scsi1)"
}

variable "pbs_prodsys_data_disk_gb" {
  type        = number
  default     = 100
  description = "Tamaño en GB del disco de datastore PBS en Prodsys (scsi1)"
}

variable "pbs_datastore_name" {
  type        = string
  default     = "apps"
  description = "Nombre del datastore dentro de ambos servidores PBS"
}

variable "pbs_storage_id" {
  type        = string
  default     = "pbs-gamesys-apps"
  description = "Identificador del storage PBS registrado en Proxmox VE (Prodsys)"
}

variable "pbs_backup_schedule" {
  type        = string
  default     = "sun 03:00"
  description = "Horario systemd calendar del respaldo semanal nocturno (hora local del nodo)"
}

variable "pbs_backup_keep_last" {
  type        = number
  default     = 4
  description = "Cantidad de respaldos recientes a conservar por VM"
}

variable "pbs_register_prodsys_storage" {
  type        = bool
  default     = false
  description = "Habilitar tras ejecutar bootstrap-pbs.yml para registrar el storage PBS y el backup job en Prodsys"
}

variable "pbs_gamesys_fingerprint" {
  type        = string
  default     = ""
  description = "Huella SHA-256 del certificado TLS de pbs-gamesys (salida de bootstrap-pbs.yml)"
}

variable "pbs_gamesys_backup_username" {
  type        = string
  default     = "pve-backup@pbs!prodsys"
  description = "Token API en pbs-gamesys con rol DatastoreBackup sobre /datastore/apps"
}

variable "pbs_gamesys_backup_password" {
  type        = string
  sensitive   = true
  default     = ""
  description = "Secreto del token pve-backup@pbs!prodsys (guardar en Infisical platform-infra)"
}

variable "pbs_bootstrap_ssh_cidr" {
  type        = string
  default     = ""
  description = "CIDR temporal opcional (ej. 10.11.11.x/32) para SSH inicial antes de unir a Tailscale; dejar vacío en operación normal"
}

locals {
  pbs_gamesys_host_ip = split("/", var.pbs_gamesys_ip)[0]
  pbs_prodsys_host_ip = split("/", var.pbs_prodsys_ip)[0]
}

# --- 1. Pool 'apps' en Prodsys ------------------------------------------------

resource "proxmox_virtual_environment_pool" "apps" {
  count    = var.create_apps_pool ? 1 : 0
  provider = proxmox.prodsys

  pool_id = "apps"
  comment = "Production app VMs covered by weekly PBS backup job"
}

# --- 2. VM pbs-gamesys (Gamesys — 10.11.11.84) --------------------------------

resource "proxmox_virtual_environment_vm" "pbs_gamesys" {
  provider    = proxmox.gamesys
  name        = "pbs-gamesys"
  description = "Proxmox Backup Server primario (recibe respaldos del pool apps desde Prodsys)"
  tags        = ["platform", "backups", "pbs"]
  node_name   = var.gamesys_node
  vm_id       = var.pbs_gamesys_vm_id
  on_boot     = true

  clone {
    vm_id = 9000
    full  = true
  }

  agent {
    enabled = true
  }

  cpu {
    cores = var.pbs_gamesys_cores
    type  = "host"
  }

  memory {
    dedicated = var.pbs_gamesys_memory_mb
  }

  scsi_hardware = "virtio-scsi-single"

  # scsi0: SO Debian 12 + Proxmox Backup Server
  disk {
    datastore_id = var.pbs_gamesys_os_datastore_id
    interface    = "scsi0"
    size         = 20
    discard      = "on"
    ssd          = true
    backup       = false
  }

  # scsi1: Datastore PBS dedicado (/mnt/datastore/apps)
  disk {
    datastore_id = var.pbs_gamesys_data_datastore_id
    interface    = "scsi1"
    size         = var.pbs_gamesys_data_disk_gb
    discard      = "on"
    iothread     = true
    ssd          = true
    backup       = false
  }

  network_device {
    bridge   = "vmbr0"
    firewall = true
  }

  serial_device {}

  vga {
    type = "serial0"
  }

  initialization {
    datastore_id = var.pbs_gamesys_os_datastore_id

    dns {
      servers = var.dns_servers
    }

    ip_config {
      ipv4 {
        address = var.pbs_gamesys_ip
        gateway = var.gateway
      }
    }

    user_account {
      username = "ops"
      keys     = [local.ssh_public_key]
    }
  }
}

resource "proxmox_virtual_environment_firewall_options" "pbs_gamesys" {
  provider   = proxmox.gamesys
  depends_on = [proxmox_virtual_environment_vm.pbs_gamesys]

  node_name     = proxmox_virtual_environment_vm.pbs_gamesys.node_name
  vm_id         = proxmox_virtual_environment_vm.pbs_gamesys.vm_id
  enabled       = true
  dhcp          = false
  macfilter     = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "pbs_gamesys" {
  provider   = proxmox.gamesys
  depends_on = [proxmox_virtual_environment_firewall_options.pbs_gamesys]

  node_name = proxmox_virtual_environment_vm.pbs_gamesys.node_name
  vm_id     = proxmox_virtual_environment_vm.pbs_gamesys.vm_id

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
    dport   = "8007"
    source  = "10.11.11.19/32"
    comment = "Prodsys PVE host -> PBS backup API"
  }

  rule {
    type    = "in"
    action  = "ACCEPT"
    proto   = "tcp"
    dport   = "8007"
    source  = "${local.pbs_prodsys_host_ip}/32"
    comment = "pbs-prodsys -> pbs-gamesys pull sync"
  }

  dynamic "rule" {
    for_each = var.pbs_bootstrap_ssh_cidr != "" ? [var.pbs_bootstrap_ssh_cidr] : []
    content {
      type    = "in"
      action  = "ACCEPT"
      proto   = "tcp"
      dport   = "22"
      source  = rule.value
      comment = "SSH temporal de bootstrap antes de Tailscale"
    }
  }
}

# --- 3. VM pbs-prodsys (Prodsys — 10.11.11.85) --------------------------------

resource "proxmox_virtual_environment_vm" "pbs_prodsys" {
  provider    = proxmox.prodsys
  name        = "pbs-prodsys"
  description = "Proxmox Backup Server réplica (sincroniza datastore apps desde pbs-gamesys)"
  tags        = ["platform", "backups", "pbs"]
  node_name   = var.prodsys_node
  vm_id       = var.pbs_prodsys_vm_id
  on_boot     = true

  clone {
    vm_id = 9000
    full  = true
  }

  agent {
    enabled = true
  }

  cpu {
    cores = var.pbs_prodsys_cores
    type  = "host"
  }

  memory {
    dedicated = var.pbs_prodsys_memory_mb
  }

  scsi_hardware = "virtio-scsi-single"

  # scsi0: SO Debian 12 + Proxmox Backup Server
  disk {
    datastore_id = var.pbs_prodsys_os_datastore_id
    interface    = "scsi0"
    size         = 20
    discard      = "on"
    ssd          = true
    backup       = false
  }

  # scsi1: Datastore PBS dedicado (/mnt/datastore/apps)
  disk {
    datastore_id = var.pbs_prodsys_data_datastore_id
    interface    = "scsi1"
    size         = var.pbs_prodsys_data_disk_gb
    discard      = "on"
    iothread     = true
    ssd          = true
    backup       = false
  }

  network_device {
    bridge   = "vmbr0"
    firewall = true
  }

  serial_device {}

  vga {
    type = "serial0"
  }

  initialization {
    datastore_id = var.pbs_prodsys_os_datastore_id

    dns {
      servers = var.dns_servers
    }

    ip_config {
      ipv4 {
        address = var.pbs_prodsys_ip
        gateway = var.gateway
      }
    }

    user_account {
      username = "ops"
      keys     = [local.ssh_public_key]
    }
  }
}

resource "proxmox_virtual_environment_firewall_options" "pbs_prodsys" {
  provider   = proxmox.prodsys
  depends_on = [proxmox_virtual_environment_vm.pbs_prodsys]

  node_name     = proxmox_virtual_environment_vm.pbs_prodsys.node_name
  vm_id         = proxmox_virtual_environment_vm.pbs_prodsys.vm_id
  enabled       = true
  dhcp          = false
  macfilter     = true
  input_policy  = "DROP"
  output_policy = "ACCEPT"
}

resource "proxmox_virtual_environment_firewall_rules" "pbs_prodsys" {
  provider   = proxmox.prodsys
  depends_on = [proxmox_virtual_environment_firewall_options.pbs_prodsys]

  node_name = proxmox_virtual_environment_vm.pbs_prodsys.node_name
  vm_id     = proxmox_virtual_environment_vm.pbs_prodsys.vm_id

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
    dport   = "8007"
    source  = "10.11.11.19/32"
    comment = "Prodsys PVE host -> PBS replica (para restauracion si cae Gamesys)"
  }

  dynamic "rule" {
    for_each = var.pbs_bootstrap_ssh_cidr != "" ? [var.pbs_bootstrap_ssh_cidr] : []
    content {
      type    = "in"
      action  = "ACCEPT"
      proto   = "tcp"
      dport   = "22"
      source  = rule.value
      comment = "SSH temporal de bootstrap antes de Tailscale"
    }
  }
}

# --- 4. Registro de Storage PBS y Trabajo Semanal en Prodsys (Paso 2) ---------

resource "proxmox_storage_pbs" "apps_pbs" {
  count    = var.pbs_register_prodsys_storage ? 1 : 0
  provider = proxmox.prodsys

  id          = var.pbs_storage_id
  nodes       = [var.prodsys_node]
  server      = local.pbs_gamesys_host_ip
  datastore   = var.pbs_datastore_name
  username    = var.pbs_gamesys_backup_username
  password    = var.pbs_gamesys_backup_password
  fingerprint = var.pbs_gamesys_fingerprint
  content     = ["backup"]

  backups {
    keep_last = var.pbs_backup_keep_last
  }

  lifecycle {
    precondition {
      condition     = trimspace(var.pbs_gamesys_fingerprint) != "" && trimspace(var.pbs_gamesys_backup_password) != ""
      error_message = "pbs_gamesys_fingerprint y pbs_gamesys_backup_password son obligatorios cuando pbs_register_prodsys_storage = true."
    }
  }
}

resource "proxmox_backup_job" "apps_weekly" {
  count    = var.pbs_register_prodsys_storage ? 1 : 0
  provider = proxmox.prodsys

  depends_on = [
    proxmox_virtual_environment_pool.apps,
    proxmox_storage_pbs.apps_pbs,
  ]

  id            = "apps-weekly"
  node          = var.prodsys_node
  pool          = "apps"
  storage       = proxmox_storage_pbs.apps_pbs[0].id
  mode          = "snapshot"
  schedule      = var.pbs_backup_schedule
  repeat_missed = true
  enabled       = true
  comment       = "Respaldo semanal nocturno del pool apps (solo disco de datos scsi1)"

  prune_backups = {
    "keep-last" = tostring(var.pbs_backup_keep_last)
  }
}

# --- Outputs ------------------------------------------------------------------

output "pbs_backups" {
  value = {
    apps_pool = "apps"
    pbs_gamesys = {
      node         = var.gamesys_node
      vm_id        = proxmox_virtual_environment_vm.pbs_gamesys.vm_id
      ip           = local.pbs_gamesys_host_ip
      datastore    = var.pbs_datastore_name
      data_disk_gb = var.pbs_gamesys_data_disk_gb
    }
    pbs_prodsys = {
      node         = var.prodsys_node
      vm_id        = proxmox_virtual_environment_vm.pbs_prodsys.vm_id
      ip           = local.pbs_prodsys_host_ip
      datastore    = var.pbs_datastore_name
      data_disk_gb = var.pbs_prodsys_data_disk_gb
    }
    prodsys_storage_registered = var.pbs_register_prodsys_storage
    backup_job_schedule        = var.pbs_backup_schedule
    backup_keep_last           = var.pbs_backup_keep_last
  }
}
