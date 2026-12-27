# Nombres de bovedas derivados de <nombre> = var.project_slug (SCAFFOLD-SPEC.md, seccion 3).
# Misma convencion que homelab-pipelines/scripts/app_names.py.
locals {
  vault_app    = "app-${var.project_slug}"
  vault_deploy = "app-${var.project_slug}-deploy"
}

# Per-project Infisical Vaults, least-privilege Machine Identity, and strict secret separation:
#   1. app-<project_slug> (qa y prod):
#        ONLY app runtime secrets (e.g. POSTGRES_PASSWORD). Rendered by infisical-agent into /run/app/.env.runtime.
#   2. <project_slug> (prod:/infra):
#        VM infrastructure secrets (TUNNEL_TOKEN, optional LOKI_PUSH_TOKEN). Rendered ONLY into
#        /run/cloudflared/token.env and /run/alloy/loki.token (never leaked into /run/app/.env.runtime).
#   3. app-<project_slug>-deploy (prod:/):
#        Deploy credentials (DEPLOY_SSH_KEY, CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET).
#        Readable ONLY by jenkins-infra (viewer), NEVER accessible to the Prod VM's own identity.
#        prod-provisioner needs no membership in platform-infra.

resource "infisical_project" "app" {
  name        = local.vault_app
  slug        = local.vault_app
  description = "Isolated runtime secret vault for ${var.project_slug} (dev/qa/prod, managed by OpenTofu)"
}

resource "infisical_project" "deploy" {
  name        = local.vault_deploy
  slug        = local.vault_deploy
  description = "Isolated deploy credentials vault for ${var.project_slug} (SSH key + CF Access token, managed by OpenTofu)"
}

# Dedicated Machine Identity scoped strictly to this Prod VM.
# Organization role is 'no-access' (NOT 'member', which can edit other identities' metadata).
resource "infisical_identity" "prod_vm" {
  name   = "prod-${var.project_slug}"
  role   = "no-access"
  org_id = var.infisical_organization_id
}

# Universal Auth without IP allowlisting (IP allowlist requires a paid Infisical license on CE v0.167.31;
# network isolation is enforced at L3/L4 by Proxmox Firewall VLAN 50 microsegmentation).
resource "infisical_identity_universal_auth" "prod_vm" {
  identity_id                 = infisical_identity.prod_vm.id
  access_token_ttl            = 2592000
  access_token_max_ttl        = 2592000
  access_token_num_uses_limit = 0
}

resource "infisical_identity_universal_auth_client_secret" "prod_vm" {
  identity_id = infisical_identity.prod_vm.id
  description = "Universal Auth secret for VM prod-${var.project_slug} (injected by Ansible)"
  depends_on  = [infisical_identity_universal_auth.prod_vm]
}

# Grant read-only viewer role to the Prod VM ONLY inside <project_slug> (NEVER <project_slug>-deploy).
resource "infisical_project_identity" "prod_vm" {
  project_id  = infisical_project.app.id
  identity_id = infisical_identity.prod_vm.id
  roles = [
    {
      role_slug = "viewer"
    }
  ]
}

# Grant read-only viewer role to jenkins-infra on <project_slug>-deploy so promote-prod can read deploy credentials.
resource "infisical_project_identity" "jenkins_deploy" {
  project_id  = infisical_project.deploy.id
  identity_id = var.jenkins_infra_identity_id
  roles = [
    {
      role_slug = "viewer"
    }
  ]
}

# Folder /infra inside <project_slug> for VM-level infra secrets (kept out of /run/app/.env.runtime).
resource "infisical_secret_folder" "infra" {
  name             = "infra"
  environment_slug = "prod"
  project_id       = infisical_project.app.id
  folder_path      = "/"
  description      = "VM infrastructure secrets for prod-${var.project_slug} (not injected into app container)"
}

# Generate POSTGRES_PASSWORD at provisioning time when db_engine == "postgres".
resource "random_password" "postgres_password" {
  count   = var.db_engine == "postgres" ? 1 : 0
  length  = 32
  special = false
}

# --- App runtime secrets (<project_slug>/prod:/) ---
resource "infisical_secret" "postgres_password" {
  count        = var.db_engine == "postgres" ? 1 : 0
  name         = "POSTGRES_PASSWORD"
  value        = random_password.postgres_password[0].result
  env_slug     = "prod"
  workspace_id = infisical_project.app.id
  folder_path  = "/"
}

# --- VM infrastructure secrets (<project_slug>/prod:/infra) ---
resource "infisical_secret" "tunnel_token" {
  name         = "TUNNEL_TOKEN"
  value        = data.cloudflare_zero_trust_tunnel_cloudflared_token.prod_app.token
  env_slug     = "prod"
  workspace_id = infisical_project.app.id
  folder_path  = "/infra"
  depends_on   = [infisical_secret_folder.infra]
}

resource "infisical_secret" "loki_push_token" {
  count        = var.loki_push_token != "" ? 1 : 0
  name         = "LOKI_PUSH_TOKEN"
  value        = var.loki_push_token
  env_slug     = "prod"
  workspace_id = infisical_project.app.id
  folder_path  = "/infra"
  depends_on   = [infisical_secret_folder.infra]
}

# --- Jenkins deploy credentials (<project_slug>-deploy/prod:/) ---
resource "infisical_secret" "cf_access_client_id" {
  name         = "CF_ACCESS_CLIENT_ID"
  value        = cloudflare_zero_trust_access_service_token.jenkins_ssh.client_id
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/"
}

resource "infisical_secret" "cf_access_client_secret" {
  name         = "CF_ACCESS_CLIENT_SECRET"
  value        = cloudflare_zero_trust_access_service_token.jenkins_ssh.client_secret
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/"
}

resource "infisical_secret" "vm_ssh_private_key" {
  name         = "DEPLOY_SSH_KEY"
  value        = tls_private_key.vm_ssh.private_key_openssh
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/"
}
