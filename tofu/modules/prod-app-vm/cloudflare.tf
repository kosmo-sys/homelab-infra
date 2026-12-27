# Cloudflare Zero Trust Tunnel, DNS, and Access for <slug> (Cloudflare provider v5).
# Matches homelab-infra/bootstrap/dev-agents-ssh.tf conventions.

locals {
  qa_hostname = var.qa_hostname != "" ? var.qa_hostname : "qa-${var.project_slug}.kosmosys.work"
}

resource "cloudflare_zero_trust_tunnel_cloudflared" "prod_app" {
  account_id = var.cloudflare_account_id
  name       = "prod-${var.project_slug}"
  config_src = "cloudflare"
}

data "cloudflare_zero_trust_tunnel_cloudflared_token" "prod_app" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.prod_app.id
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "prod_app" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.prod_app.id

  config = {
    ingress = concat(
      var.expose_public_http ? [
        {
          hostname = var.prod_hostname
          service  = "http://127.0.0.1:${var.app_port}"
        }
      ] : [],
      [
        {
          hostname = var.ssh_hostname
          service  = "ssh://127.0.0.1:22"
        },
        {
          service = "http_status:404"
        }
      ]
    )
  }
}

resource "cloudflare_dns_record" "prod_app_http" {
  count   = var.expose_public_http ? 1 : 0
  zone_id = var.cloudflare_zone_id
  name    = var.prod_hostname
  type    = "CNAME"
  content = "${cloudflare_zero_trust_tunnel_cloudflared.prod_app.id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
  comment = "Prod HTTP ingress for ${var.project_slug} (managed by OpenTofu)"
}

# QA DNS-only A record pointing to qa-staging's Tailscale IP (Tailscale-only human access).
# Per-app record because Cloudflare does not support prefix wildcards (qa-*.kosmosys.work).
resource "cloudflare_dns_record" "qa_app_http" {
  zone_id = var.cloudflare_zone_id
  name    = local.qa_hostname
  type    = "A"
  content = var.qa_staging_tailscale_ip
  proxied = false
  ttl     = 300
  comment = "QA HTTP ingress via Tailscale for ${var.project_slug} (managed by OpenTofu)"
}

resource "cloudflare_dns_record" "prod_app_ssh" {
  zone_id = var.cloudflare_zone_id
  name    = var.ssh_hostname
  type    = "CNAME"
  content = "${cloudflare_zero_trust_tunnel_cloudflared.prod_app.id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
  comment = "Zero Trust SSH ingress for ${var.project_slug} (managed by OpenTofu)"
}

# Per-VM Service Token for Jenkins automation (never reused across VMs).
resource "cloudflare_zero_trust_access_service_token" "jenkins_ssh" {
  account_id = var.cloudflare_account_id
  name       = "jenkins-ssh-prod-${var.project_slug}"
  duration   = "8760h"
}

# Reusable account-level policy allowing this VM's Jenkins Service Token.
resource "cloudflare_zero_trust_access_policy" "ssh_jenkins_service_auth" {
  account_id = var.cloudflare_account_id
  name       = "Jenkins Service Auth (prod-${var.project_slug})"
  decision   = "non_identity"

  include = [
    {
      service_token = {
        token_id = cloudflare_zero_trust_access_service_token.jenkins_ssh.id
      }
    }
  ]
}

# Cloudflare Access application protecting ssh-prod-<slug>.kosmosys.work
# Combines reusable Allow Humano (OTP/2FA) + per-VM Jenkins Service Token.
resource "cloudflare_zero_trust_access_application" "prod_ssh" {
  account_id           = var.cloudflare_account_id
  name                 = "SSH Prod - ${var.project_slug}"
  domain               = var.ssh_hostname
  type                 = "self_hosted"
  session_duration     = "2h"
  app_launcher_visible = false

  policies = [
    {
      id         = var.cloudflare_allow_humano_policy_id
      precedence = 1
    },
    {
      id         = cloudflare_zero_trust_access_policy.ssh_jenkins_service_auth.id
      precedence = 2
    }
  ]
}
