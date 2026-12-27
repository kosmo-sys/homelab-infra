# Nombres de bovedas derivados de <nombre> = var.project_slug (SCAFFOLD-SPEC.md, seccion 3 y 8).
# Misma convencion que homelab-pipelines/scripts/app_names.py.
locals {
  vault_app    = "app-${var.project_slug}"
  vault_deploy = "app-${var.project_slug}-deploy"
}

# Per-project Infisical Vaults, least-privilege Machine Identity, and strict secret separation:
#   1. app-<project_slug> (entornos: qa y prod):
#        ONLY app runtime secrets (e.g. POSTGRES_PASSWORD and any secret Mal adds in qa or prod).
#        Rendered by infisical-agent into /run/app/.env.runtime (Prod) and
#        /run/qa-secrets/<slug>/.env.runtime (QA). Zero infrastructure secrets live here.
#   2. app-<project_slug>-deploy (entorno: prod):
#        - prod:/      Deploy credentials (DEPLOY_SSH_KEY, CF_ACCESS_CLIENT_ID, CF_ACCESS_CLIENT_SECRET)
#                      used by Jenkins (jenkins-infra).
#        - prod:/infra VM infrastructure secrets (TUNNEL_TOKEN, optional LOKI_PUSH_TOKEN)
#                      rendered ONLY by root-owned infisical-agent into /run/cloudflared/token.env
#                      and /run/alloy/loki.token (0600 root:root; NEVER injected into app container).
#   Mal (var.infisical_admin_email) is added as admin of both vaults.

resource "infisical_project" "app" {
  name                       = local.vault_app
  slug                       = local.vault_app
  description                = "Isolated runtime secret vault for ${var.project_slug} (qa/prod, managed by OpenTofu)"
  should_create_default_envs = false
}

resource "infisical_project_environment" "app_qa" {
  project_id = infisical_project.app.id
  name       = "QA"
  slug       = "qa"
  position   = 1
}

resource "infisical_project_environment" "app_prod" {
  project_id = infisical_project.app.id
  name       = "Production"
  slug       = "prod"
  position   = 2
}

resource "infisical_project" "deploy" {
  name                       = local.vault_deploy
  slug                       = local.vault_deploy
  description                = "Isolated deploy & VM infrastructure vault for ${var.project_slug} (managed by OpenTofu)"
  should_create_default_envs = false
}

resource "infisical_project_environment" "deploy_prod" {
  project_id = infisical_project.deploy.id
  name       = "Production"
  slug       = "prod"
  position   = 1
}

# Add Mal as admin of both vaults (built-in 'admin' role, compatible with Infisical CE).
resource "infisical_project_user" "mal_app" {
  project_id = infisical_project.app.id
  username   = var.infisical_admin_email
  roles = [
    {
      role_slug = "admin"
    }
  ]
}

resource "infisical_project_user" "mal_deploy" {
  project_id = infisical_project.deploy.id
  username   = var.infisical_admin_email
  roles = [
    {
      role_slug = "admin"
    }
  ]
}

# Dedicated Machine Identity scoped strictly to this Prod VM.
# Organization role is 'no-access' (NOT 'member', which can edit other identities' metadata).
resource "infisical_identity" "prod_vm" {
  name   = "prod-${var.project_slug}"
  role   = "no-access"
  org_id = var.infisical_organization_id
}

# Universal Auth without IP allowlisting (IP allowlist requires a paid Infisical license on CE;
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

# Grant read-only viewer role to the Prod VM on app-<slug> (runtime secrets -> /run/app/.env.runtime).
resource "infisical_project_identity" "prod_vm_app" {
  project_id  = infisical_project.app.id
  identity_id = infisical_identity.prod_vm.id
  roles = [
    {
      role_slug = "viewer"
    }
  ]
}

# Grant read-only viewer role to the Prod VM on app-<slug>-deploy so root-owned infisical-agent
# can render /infra secrets (TUNNEL_TOKEN, LOKI_PUSH_TOKEN) into root-only tmpfs files.
# App containers ONLY receive /run/app/.env.runtime from app-<slug>.
resource "infisical_project_identity" "prod_vm_deploy" {
  project_id  = infisical_project.deploy.id
  identity_id = infisical_identity.prod_vm.id
  roles = [
    {
      role_slug = "viewer"
    }
  ]
}

# Grant read-only viewer role to jenkins-infra on app-<slug>-deploy so promote-prod can read deploy credentials.
resource "infisical_project_identity" "jenkins_deploy" {
  project_id  = infisical_project.deploy.id
  identity_id = var.jenkins_infra_identity_id
  roles = [
    {
      role_slug = "viewer"
    }
  ]
}

# Grant read-only viewer role to jenkins-infra on app-<slug> so deploy-qa (loadAppSecrets)
# can fetch ONLY env 'qa' at deploy time and write it to /opt/<slug>/.env.runtime (0600).
# qa-staging holds zero Infisical credentials and can never read prod secrets of any app.
resource "infisical_project_identity" "jenkins_app" {
  project_id  = infisical_project.app.id
  identity_id = var.jenkins_infra_identity_id
  roles = [
    {
      role_slug = "viewer"
    }
  ]
}

# Folder /infra inside app-<slug>-deploy for VM-level infra secrets (kept out of app-<slug>).
resource "infisical_secret_folder" "infra" {
  name             = "infra"
  environment_slug = "prod"
  project_id       = infisical_project.deploy.id
  folder_path      = "/"
  description      = "VM infrastructure secrets for prod-${var.project_slug} (TUNNEL_TOKEN, LOKI_PUSH_TOKEN)"
  depends_on       = [infisical_project_environment.deploy_prod]
}

# Generate independent POSTGRES_PASSWORD values for qa and prod when db_engine == "postgres".
resource "random_password" "postgres_password_prod" {
  count   = var.db_engine == "postgres" ? 1 : 0
  length  = 32
  special = false
}

resource "random_password" "postgres_password_qa" {
  count   = var.db_engine == "postgres" ? 1 : 0
  length  = 32
  special = false
}

# --- App runtime secrets (app-<project_slug>/qa:/ and prod:/) ---
resource "infisical_secret" "postgres_password_prod" {
  count        = var.db_engine == "postgres" ? 1 : 0
  name         = "POSTGRES_PASSWORD"
  value        = random_password.postgres_password_prod[0].result
  env_slug     = "prod"
  workspace_id = infisical_project.app.id
  folder_path  = "/"
  depends_on   = [infisical_project_environment.app_prod]
}

resource "infisical_secret" "postgres_password_qa" {
  count        = var.db_engine == "postgres" ? 1 : 0
  name         = "POSTGRES_PASSWORD"
  value        = random_password.postgres_password_qa[0].result
  env_slug     = "qa"
  workspace_id = infisical_project.app.id
  folder_path  = "/"
  depends_on   = [infisical_project_environment.app_qa]
}

# --- VM infrastructure secrets (app-<project_slug>-deploy/prod:/infra) ---
resource "infisical_secret" "tunnel_token" {
  name         = "TUNNEL_TOKEN"
  value        = data.cloudflare_zero_trust_tunnel_cloudflared_token.prod_app.token
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/infra"
  depends_on   = [infisical_secret_folder.infra]
}

resource "infisical_secret" "loki_push_token" {
  count        = var.loki_push_token != "" ? 1 : 0
  name         = "LOKI_PUSH_TOKEN"
  value        = var.loki_push_token
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/infra"
  depends_on   = [infisical_secret_folder.infra]
}

# --- Jenkins deploy credentials (app-<project_slug>-deploy/prod:/) ---
resource "infisical_secret" "cf_access_client_id" {
  name         = "CF_ACCESS_CLIENT_ID"
  value        = cloudflare_zero_trust_access_service_token.jenkins_ssh.client_id
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/"
  depends_on   = [infisical_project_environment.deploy_prod]
}

resource "infisical_secret" "cf_access_client_secret" {
  name         = "CF_ACCESS_CLIENT_SECRET"
  value        = cloudflare_zero_trust_access_service_token.jenkins_ssh.client_secret
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/"
  depends_on   = [infisical_project_environment.deploy_prod]
}

resource "infisical_secret" "vm_ssh_private_key" {
  name         = "DEPLOY_SSH_KEY"
  value        = tls_private_key.vm_ssh.private_key_openssh
  env_slug     = "prod"
  workspace_id = infisical_project.deploy.id
  folder_path  = "/"
  depends_on   = [infisical_project_environment.deploy_prod]
}
