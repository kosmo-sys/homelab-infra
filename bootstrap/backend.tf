# ==============================================================================
# OpenTofu HTTP State Backend — GitLab CE (homelab/homelab-infra, Project ID 1)
# La contraseña (GITLAB_TF_STATE_TOKEN de Infisical) nunca se escribe aquí:
# se pasa en memoria con la variable de entorno TF_HTTP_PASSWORD.
# ==============================================================================

terraform {
  backend "http" {
    address        = "https://gitlab.kosmosys.work/api/v4/projects/1/terraform/state/bootstrap-seed-vms"
    lock_address   = "https://gitlab.kosmosys.work/api/v4/projects/1/terraform/state/bootstrap-seed-vms/lock"
    unlock_address = "https://gitlab.kosmosys.work/api/v4/projects/1/terraform/state/bootstrap-seed-vms/lock"
    username       = "opentofu-state"
    lock_method    = "POST"
    unlock_method  = "DELETE"
    retry_wait_min = 5
  }
}
