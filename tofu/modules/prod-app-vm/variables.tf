variable "project_slug" {
  description = "DNS-safe project slug (lowercase alphanumeric + hyphens, max 32 chars)."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{0,31}$", var.project_slug))
    error_message = "project_slug must match ^[a-z0-9][a-z0-9-]{0,31}$."
  }
}

variable "node" {
  description = "Target Proxmox node name for Prod VMs."
  type        = string
  default     = "prodsys"
}

variable "template_vm_id" {
  description = "Debian 12 golden template VMID on Proxmox."
  type        = number
  default     = 9000
}

variable "vm_id" {
  description = "Unique Proxmox VMID for this Prod VM (recommended range: 500-599)."
  type        = number
  validation {
    condition     = var.vm_id >= 500 && var.vm_id <= 599
    error_message = "Prod app VMIDs must be allocated in the 500-599 range."
  }
}

variable "vlan_tag" {
  description = "Isolated Prod DMZ VLAN tag."
  type        = number
  default     = 50
  validation {
    condition     = var.vlan_tag == 50
    error_message = "Prod VMs must be placed on VLAN 50 (prod-isolated)."
  }
}

variable "vm_bridge" {
  description = "VLAN-aware Proxmox bridge on Prodsys."
  type        = string
  default     = "vmbr0"
}

variable "vm_ip_cidr" {
  description = "Static IPv4/CIDR inside VLAN 50 (e.g., 10.50.0.21/24)."
  type        = string
  validation {
    condition     = can(regex("^10\\.50\\.0\\.([2-9]|[1-9][0-9]|1[0-9]{2}|2[0-4][0-9]|25[0-4])/24$", var.vm_ip_cidr))
    error_message = "vm_ip_cidr must be a valid host address inside 10.50.0.0/24."
  }
}

variable "vm_gateway" {
  description = "VLAN 50 default gateway (pfSense)."
  type        = string
  default     = "10.50.0.1"
}

variable "vm_ssh_user" {
  description = "Non-root SSH/deploy user inside the Prod VM (aligned with Template 9000 and other VMs)."
  type        = string
  default     = "ops"
  validation {
    condition     = can(regex("^[a-z_][a-z0-9_-]{0,31}$", var.vm_ssh_user))
    error_message = "vm_ssh_user must be a valid Linux username."
  }
}

variable "extra_ssh_authorized_keys" {
  description = "Optional extra SSH public keys (e.g. operator human keys) added alongside the per-VM deploy key."
  type        = list(string)
  default     = []
}

variable "vm_cores" {
  description = "vCPU count for the Prod VM."
  type        = number
  default     = 2
  validation {
    condition     = var.vm_cores >= 1 && var.vm_cores <= 8
    error_message = "vm_cores must be between 1 and 8."
  }
}

variable "vm_memory_mb" {
  description = "Dedicated RAM in MB for the Prod VM."
  type        = number
  default     = 2048
  validation {
    condition     = var.vm_memory_mb >= 512 && var.vm_memory_mb <= 16384
    error_message = "vm_memory_mb must be between 512 and 16384."
  }
}

variable "os_disk_gb" {
  description = "OS disk (scsi0) size in GB."
  type        = number
  default     = 20
  validation {
    condition     = var.os_disk_gb >= 10 && var.os_disk_gb <= 100
    error_message = "os_disk_gb must be between 10 and 100."
  }
}

variable "data_disk_gb" {
  description = "Optional dedicated DB/app data disk (scsi1, mounted at /var/lib/app-data) size in GB; 0 disables scsi1. Supports online expansion."
  type        = number
  default     = 20
  validation {
    condition     = var.data_disk_gb == 0 || (var.data_disk_gb >= 5 && var.data_disk_gb <= 500)
    error_message = "data_disk_gb must be 0 (disabled) or between 5 and 500."
  }
}

variable "datastore_id" {
  description = "Proxmox datastore ID for VM disks and cloud-init drive."
  type        = string
  default     = "local-lvm"
}

variable "app_port" {
  description = "Internal HTTP port bound to 127.0.0.1 inside the Prod VM."
  type        = number
  default     = 8080
  validation {
    condition     = var.app_port >= 1 && var.app_port <= 65535
    error_message = "app_port must be a valid TCP port (1-65535)."
  }
}

variable "db_engine" {
  description = "Database engine from infra.yaml (postgres|sqlite|none). Seeds POSTGRES_PASSWORD when postgres."
  type        = string
  default     = "none"
  validation {
    condition     = contains(["postgres", "sqlite", "none"], var.db_engine)
    error_message = "db_engine must be one of: postgres, sqlite, none."
  }
}

variable "expose_public_http" {
  description = "Whether to expose prod_hostname publicly via Cloudflare Tunnel HTTP ingress."
  type        = bool
  default     = true
}

variable "prod_hostname" {
  description = "Public production hostname under kosmosys.work (e.g., <slug>.kosmosys.work)."
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9-]+\\.kosmosys\\.work$", var.prod_hostname))
    error_message = "prod_hostname must be a single-label subdomain under .kosmosys.work."
  }
}

variable "ssh_hostname" {
  description = "Cloudflare Zero Trust SSH hostname (must equal ssh-prod-<project_slug>.kosmosys.work)."
  type        = string
  validation {
    condition     = can(regex("^ssh-prod-[a-z0-9-]+\\.kosmosys\\.work$", var.ssh_hostname))
    error_message = "ssh_hostname must match ssh-prod-<project_slug>.kosmosys.work."
  }
}

variable "infisical_internal_ip" {
  description = "Internal LAN IP of Infisical VM on Prodsys (TCP 8080 allowed from VLAN 50)."
  type        = string
  default     = "10.11.11.80"
}

variable "devops_core_internal_ip" {
  description = "Internal LAN IP of devops-core VM on Gamesys (TCP 3100 Loki, 5050 Registry, 443 GitLab auth realm)."
  type        = string
  default     = "10.11.11.81"
}

variable "cloudflare_account_id" {
  description = "Cloudflare Account ID (injected from Infisical platform-infra at runtime)."
  type        = string
  sensitive   = true
}

variable "cloudflare_zone_id" {
  description = "Cloudflare Zone ID for kosmosys.work (injected from Infisical platform-infra at runtime)."
  type        = string
  sensitive   = true
}

variable "cloudflare_allow_humano_policy_id" {
  description = "Reusable Cloudflare Access policy ID for human OTP/2FA login (from homelab-infra/bootstrap/cloudflare-access.tf)."
  type        = string
  default     = "c47a0e53-c7e7-4a79-8d1c-8bdaae581eef"
}

variable "infisical_organization_id" {
  description = "Infisical Organization ID (injected from Infisical platform-infra at runtime)."
  type        = string
  sensitive   = true
}

variable "jenkins_infra_identity_id" {
  description = "Infisical Machine Identity ID of jenkins-infra, granted read-only viewer access on <slug>-deploy for promote-prod."
  type        = string
  sensitive   = true
}

variable "loki_push_token" {
  description = "Optional Loki push bearer token. Leave empty when Loki runs with auth_enabled: false."
  type        = string
  sensitive   = true
  default     = ""
}

variable "proxmox_pool_id" {
  description = "Proxmox resource pool for Prod app VMs."
  type        = string
  default     = "apps"
}

variable "infisical_admin_email" {
  description = "Infisical user email added as admin of both app-<slug> and app-<slug>-deploy."
  type        = string
  default     = "kamal.fontirroig@gmail.com"
}


variable "qa_hostname" {
  description = "Optional QA hostname override (defaults to qa-<project_slug>.kosmosys.work)."
  type        = string
  default     = ""
  validation {
    condition     = var.qa_hostname == "" || can(regex("^qa-[a-z0-9-]+\\.kosmosys\\.work$", var.qa_hostname))
    error_message = "qa_hostname must be empty or match qa-<slug>.kosmosys.work."
  }
}

variable "qa_staging_tailscale_ip" {
  description = "Tailscale IPv4 of qa-staging for DNS-only QA A records."
  type        = string
  default     = "100.91.79.110"
}
