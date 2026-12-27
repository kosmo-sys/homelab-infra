# Proxmox provider for Prodsys (API token only -- no SSH to the Proxmox host).
provider "proxmox" {
  endpoint  = var.prodsys_endpoint
  api_token = var.prodsys_token
  insecure  = true # Self-signed Proxmox certificate on LAN/Tailscale
}

# Reads CLOUDFLARE_API_TOKEN from environment (injected by Jenkins withInfisical)
provider "cloudflare" {}

# Uses the organization-level prod-provisioner Admin identity (Universal Auth),
# NOT jenkins-infra's INFISICAL_TOKEN.
provider "infisical" {
  host = var.infisical_host
  auth = {
    universal = {
      client_id     = var.infisical_provisioner_client_id
      client_secret = var.infisical_provisioner_client_secret
    }
  }
}

module "prod_app_vm" {
  source = "../../modules/prod-app-vm"

  project_slug                      = var.project_slug
  node                              = var.node
  proxmox_pool_id                   = var.proxmox_pool_id
  template_vm_id                    = var.template_vm_id
  vm_id                             = var.vm_id
  vlan_tag                          = var.vlan_tag
  vm_bridge                         = var.vm_bridge
  vm_ip_cidr                        = var.vm_ip_cidr
  vm_gateway                        = var.vm_gateway
  vm_ssh_user                       = var.vm_ssh_user
  extra_ssh_authorized_keys         = var.extra_ssh_authorized_keys
  vm_cores                          = var.vm_cores
  vm_memory_mb                      = var.vm_memory_mb
  os_disk_gb                        = var.os_disk_gb
  data_disk_gb                      = var.data_disk_gb
  datastore_id                      = var.datastore_id
  app_port                          = var.app_port
  db_engine                         = var.db_engine
  expose_public_http                = var.expose_public_http
  prod_hostname                     = var.prod_hostname
  qa_hostname                       = var.qa_hostname
  qa_staging_tailscale_ip           = var.qa_staging_tailscale_ip
  ssh_hostname                      = var.ssh_hostname
  infisical_internal_ip             = var.infisical_internal_ip
  devops_core_internal_ip           = var.devops_core_internal_ip
  cloudflare_account_id             = var.cloudflare_account_id
  cloudflare_zone_id                = var.cloudflare_zone_id
  cloudflare_allow_humano_policy_id = var.cloudflare_allow_humano_policy_id
  infisical_organization_id         = var.infisical_organization_id
  infisical_admin_email             = var.infisical_admin_email
  jenkins_infra_identity_id         = var.jenkins_infra_identity_id
  loki_push_token                   = var.loki_push_token
}
