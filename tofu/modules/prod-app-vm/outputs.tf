output "vm_id" {
  value = proxmox_virtual_environment_vm.prod_app.vm_id
}

output "vm_name" {
  value = proxmox_virtual_environment_vm.prod_app.name
}

output "vm_ip" {
  value = local.vm_ip_only
}

output "vm_ssh_user" {
  value = var.vm_ssh_user
}

output "prod_hostname" {
  value = var.expose_public_http ? var.prod_hostname : null
}

output "ssh_hostname" {
  value = var.ssh_hostname
}

output "cloudflare_tunnel_id" {
  value = cloudflare_zero_trust_tunnel_cloudflared.prod_app.id
}

output "infisical_project_id" {
  value = infisical_project.app.id
}

output "infisical_identity_id" {
  value = infisical_identity.prod_vm.id
}

output "infisical_deploy_project_id" {
  description = "Infisical Project ID of <slug>-deploy holding this VM's deploy credentials."
  value       = infisical_project.deploy.id
}

output "infisical_deploy_project_slug" {
  description = "Infisical Project slug (<slug>-deploy) holding this VM's deploy credentials."
  value       = infisical_project.deploy.slug
}

# Sensitive bootstrap outputs consumed ONLY in-memory by Jenkins -> Ansible (never logged).
output "infisical_universal_auth_client_id" {
  value     = infisical_identity_universal_auth_client_secret.prod_vm.client_id
  sensitive = true
}

output "infisical_universal_auth_client_secret" {
  value     = infisical_identity_universal_auth_client_secret.prod_vm.client_secret
  sensitive = true
}

output "vm_ssh_public_key" {
  value = trimspace(tls_private_key.vm_ssh.public_key_openssh)
}

output "vm_ssh_private_key" {
  value     = tls_private_key.vm_ssh.private_key_openssh
  sensitive = true
}

output "cf_access_client_id" {
  value     = cloudflare_zero_trust_access_service_token.jenkins_ssh.client_id
  sensitive = true
}

output "cf_access_client_secret" {
  value     = cloudflare_zero_trust_access_service_token.jenkins_ssh.client_secret
  sensitive = true
}

output "cloudflare_tunnel_token" {
  value     = data.cloudflare_zero_trust_tunnel_cloudflared_token.prod_app.token
  sensitive = true
}

output "qa_hostname" {
  value = local.qa_hostname
}
