output "vm_id" {
  value = module.prod_app_vm.vm_id
}

output "vm_name" {
  value = module.prod_app_vm.vm_name
}

output "vm_ip" {
  value = module.prod_app_vm.vm_ip
}

output "vm_ssh_user" {
  value = module.prod_app_vm.vm_ssh_user
}

output "prod_hostname" {
  value = module.prod_app_vm.prod_hostname
}

output "ssh_hostname" {
  value = module.prod_app_vm.ssh_hostname
}

output "cloudflare_tunnel_id" {
  value = module.prod_app_vm.cloudflare_tunnel_id
}

output "infisical_project_id" {
  value = module.prod_app_vm.infisical_project_id
}

output "infisical_identity_id" {
  value = module.prod_app_vm.infisical_identity_id
}

output "infisical_deploy_project_id" {
  value = module.prod_app_vm.infisical_deploy_project_id
}

output "infisical_deploy_project_slug" {
  value = module.prod_app_vm.infisical_deploy_project_slug
}

output "infisical_universal_auth_client_id" {
  value     = module.prod_app_vm.infisical_universal_auth_client_id
  sensitive = true
}

output "infisical_universal_auth_client_secret" {
  value     = module.prod_app_vm.infisical_universal_auth_client_secret
  sensitive = true
}

output "vm_ssh_public_key" {
  value = module.prod_app_vm.vm_ssh_public_key
}

output "vm_ssh_private_key" {
  value     = module.prod_app_vm.vm_ssh_private_key
  sensitive = true
}

output "cf_access_client_id" {
  value     = module.prod_app_vm.cf_access_client_id
  sensitive = true
}

output "cf_access_client_secret" {
  value     = module.prod_app_vm.cf_access_client_secret
  sensitive = true
}

output "cloudflare_tunnel_token" {
  value     = module.prod_app_vm.cloudflare_tunnel_token
  sensitive = true
}

output "qa_hostname" {
  value = module.prod_app_vm.qa_hostname
}
