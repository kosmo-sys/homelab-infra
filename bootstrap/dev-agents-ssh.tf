# ==============================================================================
# F2-02 — Cloudflare Zero Trust SSH para dev-agents (ssh-dev.kosmosys.work)
#
# Propósito:
#   Crea la capa 1 de acceso SSH Zero Trust para la VM compartida dev-agents:
#   - Cloudflare Tunnel (dev-agents) apuntando a ssh://127.0.0.1:22
#   - Registro DNS CNAME proxied: ssh-dev.kosmosys.work -> <tunnel_id>.cfargotunnel.com
#   - Service Token para agentes de código (dev-agents-coding-bot)
#   - Política Access "Allow Dev-Agents Bot" (non_identity + service_token)
#   - Access Application "SSH dev-agents" que acepta Allow Humano (OTP/2FA)
#     o Allow Dev-Agents Bot (Service Token), permitiendo desconectar bots de Tailscale.
# ==============================================================================

variable "cloudflare_zone_id" {
  type        = string
  sensitive   = true
  description = "Cloudflare Zone ID para kosmosys.work (inyectado desde Infisical via TF_VAR_cloudflare_zone_id)"
}

resource "cloudflare_zero_trust_tunnel_cloudflared" "dev_agents_tunnel" {
  account_id = var.cloudflare_account_id
  name       = "dev-agents"
  config_src = "cloudflare"
}

resource "cloudflare_zero_trust_tunnel_cloudflared_config" "dev_agents_tunnel" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.dev_agents_tunnel.id

  config = {
    ingress = [
      {
        hostname = "ssh-dev.kosmosys.work"
        service  = "ssh://127.0.0.1:22"
      },
      {
        service = "http_status:404"
      }
    ]
  }
}

resource "cloudflare_dns_record" "ssh_dev" {
  zone_id = var.cloudflare_zone_id
  name    = "ssh-dev.kosmosys.work"
  type    = "CNAME"
  content = "${cloudflare_zero_trust_tunnel_cloudflared.dev_agents_tunnel.id}.cfargotunnel.com"
  proxied = true
  ttl     = 1
}

resource "cloudflare_zero_trust_access_service_token" "dev_agents_bot" {
  account_id = var.cloudflare_account_id
  name       = "dev-agents-coding-bot"
  duration   = "8760h"
}

resource "cloudflare_zero_trust_access_policy" "allow_dev_agents_bot" {
  account_id = var.cloudflare_account_id
  name       = "Allow Dev-Agents Bot"
  decision   = "non_identity"

  include = [
    {
      service_token = {
        token_id = cloudflare_zero_trust_access_service_token.dev_agents_bot.id
      }
    }
  ]
}

resource "cloudflare_zero_trust_access_application" "ssh_dev" {
  account_id           = var.cloudflare_account_id
  name                 = "SSH dev-agents"
  domain               = "ssh-dev.kosmosys.work"
  type                 = "self_hosted"
  session_duration     = "24h"
  app_launcher_visible = false

  policies = [
    {
      id         = cloudflare_zero_trust_access_policy.allow_humano.id
      precedence = 1
    },
    {
      id         = cloudflare_zero_trust_access_policy.allow_dev_agents_bot.id
      precedence = 2
    }
  ]
}

data "cloudflare_zero_trust_tunnel_cloudflared_token" "dev_agents" {
  account_id = var.cloudflare_account_id
  tunnel_id  = cloudflare_zero_trust_tunnel_cloudflared.dev_agents_tunnel.id
}

output "dev_agents_ssh_hostname" {
  description = "Hostname Zero Trust SSH para dev-agents"
  value       = "ssh-dev.kosmosys.work"
}

output "dev_agents_tunnel_id" {
  description = "ID del Cloudflare Tunnel dev-agents"
  value       = cloudflare_zero_trust_tunnel_cloudflared.dev_agents_tunnel.id
}

output "dev_agents_tunnel_token" {
  description = "Token de cloudflared para instalar en dev-agents (sensible)"
  value       = data.cloudflare_zero_trust_tunnel_cloudflared_token.dev_agents.token
  sensitive   = true
}

output "dev_agents_bot_client_id" {
  description = "CF-Access-Client-Id del Service Token dev-agents-coding-bot (sensible)"
  value       = cloudflare_zero_trust_access_service_token.dev_agents_bot.client_id
  sensitive   = true
}

output "dev_agents_bot_client_secret" {
  description = "CF-Access-Client-Secret del Service Token dev-agents-coding-bot (sensible)"
  value       = cloudflare_zero_trust_access_service_token.dev_agents_bot.client_secret
  sensitive   = true
}

# ==============================================================================
# DEV-21 - Sincronizar el Service Token dev-agents-coding-bot a Infisical
#
# Infisical (proyecto dev-agents-access, env prod, carpeta /) es la fuente de
# verdad para CF_ACCESS_CLIENT_ID y CF_ACCESS_CLIENT_SECRET. Desde ahi el
# operador los copia una sola vez al almacen local de cada coding bot.
#
# Autenticacion del provider: sin bloque auth. Jenkins (withInfisical) deja en
# memoria el token de corta duracion de jenkins-infra en INFISICAL_TOKEN, y el
# provider lo usa automaticamente (Machine Identity Token Auth). jenkins-infra
# es Admin solo en dev-agents-access. Ningun secreto nuevo.
# ==============================================================================

provider "infisical" {
  host = "https://infisical.kosmosys.work"
}

resource "infisical_secret" "dev_agents_bot_client_id" {
  name         = "CF_ACCESS_CLIENT_ID"
  value        = cloudflare_zero_trust_access_service_token.dev_agents_bot.client_id
  workspace_id = "609153be-30a0-4ff4-a19e-541fe7ce1bd9"
  env_slug     = "prod"
  folder_path  = "/"
}

resource "infisical_secret" "dev_agents_bot_client_secret" {
  name         = "CF_ACCESS_CLIENT_SECRET"
  value        = cloudflare_zero_trust_access_service_token.dev_agents_bot.client_secret
  workspace_id = "609153be-30a0-4ff4-a19e-541fe7ce1bd9"
  env_slug     = "prod"
  folder_path  = "/"
}
