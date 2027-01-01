# Provider credentials (injected in-memory via TF_VAR_* from Infisical platform-infra/prod)
variable "prodsys_endpoint" {
  type        = string
  default     = "https://100.70.23.90:8006/"
  description = "Proxmox API endpoint for Prodsys (default matches bootstrap/seed-vms.tf)"
}

variable "prodsys_token" {
  type        = string
  sensitive   = true
  description = "Proxmox API token for Prodsys (format: user@realm!tokenid=secret)"
}

variable "infisical_host" {
  type        = string
  default     = "https://infisical.kosmosys.work"
  description = "Self-hosted Infisical URL"
}

variable "infisical_provisioner_client_id" {
  type        = string
  sensitive   = true
  description = "Universal Auth Client ID of the organization-level prod-provisioner Admin identity"
}

variable "infisical_provisioner_client_secret" {
  type        = string
  sensitive   = true
  description = "Universal Auth Client Secret of the organization-level prod-provisioner Admin identity"
}

variable "cloudflare_account_id" {
  type      = string
  sensitive = true
}

variable "cloudflare_zone_id" {
  type      = string
  sensitive = true
}

variable "cloudflare_allow_humano_policy_id" {
  type    = string
  default = "c47a0e53-c7e7-4a79-8d1c-8bdaae581eef"
}

variable "infisical_organization_id" {
  type      = string
  sensitive = true
}

variable "jenkins_infra_identity_id" {
  type        = string
  sensitive   = true
  description = "Infisical Machine Identity ID of jenkins-infra (granted viewer role on <slug>-deploy)"
}

variable "loki_push_token" {
  type      = string
  sensitive = true
  default   = ""
}

# Project specification variables (rendered from infra.yaml by scripts/render-project-tfvars.py)
variable "project_slug" { type = string }
variable "node" {
  type    = string
  default = "prodsys"
}
variable "template_vm_id" {
  type    = number
  default = 9000
}
variable "vm_id" { type = number }
variable "vlan_tag" {
  type    = number
  default = 50
}
variable "vm_bridge" {
  type    = string
  default = "vmbr0"
}
variable "vm_ip_cidr" { type = string }
variable "vm_gateway" {
  type    = string
  default = "10.50.0.1"
}
variable "vm_ssh_user" {
  type    = string
  default = "ops"
}
variable "extra_ssh_authorized_keys" {
  type    = list(string)
  default = []
}
variable "vm_cores" {
  type    = number
  default = 2
}
variable "vm_memory_mb" {
  type    = number
  default = 2048
}
variable "os_disk_gb" {
  type    = number
  default = 20
}
variable "data_disk_gb" {
  type        = number
  default     = 20
  description = "Optional dedicated scsi1 data disk size in GB; 0 disables the second disk."
}
variable "datastore_id" {
  type    = string
  default = "local-lvm"
}
variable "app_port" {
  type    = number
  default = 8080
}
variable "db_engine" {
  type    = string
  default = "none"
}
variable "expose_public_http" {
  type    = bool
  default = true
}
variable "prod_hostname" { type = string }
variable "ssh_hostname" { type = string }
variable "infisical_internal_ip" {
  type    = string
  default = "10.11.11.80"
}
variable "devops_core_internal_ip" {
  type    = string
  default = "10.11.11.81"
}

variable "proxmox_pool_id" {
  type    = string
  default = "apps"
}
variable "infisical_admin_email" {
  type    = string
  default = "kamal.fontirroig@gmail.com"
}
variable "qa_hostname" {
  type    = string
  default = ""
}
variable "qa_staging_tailscale_ip" {
  type    = string
  default = "100.91.79.110"
}
