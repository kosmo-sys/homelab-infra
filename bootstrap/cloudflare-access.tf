# ==============================================================================
# F0-05 — Cloudflare Zero Trust: Política reutilizable "Allow Humano"
#
# Propósito:
#   Crea la política reutilizable de cuenta en Cloudflare Access que autoriza
#   al operador humano vía email OTP/2FA. Todas las futuras aplicaciones Zero
#   Trust (SSH a dev-agents, SSH a prod-<app>, etc.) referencian este policy ID.
#
# Secretos (inyectados en memoria por Infisical -> platform-infra):
#   - CLOUDFLARE_API_TOKEN (leído automáticamente por el provider cloudflare)
#   - CLOUDFLARE_ACCOUNT_ID (exportado como TF_VAR_cloudflare_account_id)
# ==============================================================================

variable "cloudflare_account_id" {
  type        = string
  sensitive   = true
  description = "Cloudflare Account ID (inyectado desde Infisical via TF_VAR_cloudflare_account_id)"
}

variable "operator_email" {
  type        = string
  default     = "kamal.fontirroig@gmail.com"
  description = "Email del operador humano autorizado en Cloudflare Access (OTP/2FA)"
}

provider "cloudflare" {}

resource "cloudflare_zero_trust_access_policy" "allow_humano" {
  account_id       = var.cloudflare_account_id
  name             = "Allow Humano"
  decision         = "allow"
  session_duration = "24h"

  include = [
    {
      email = {
        email = var.operator_email
      }
    }
  ]
}

output "cloudflare_allow_humano_policy_id" {
  description = "ID de la política reutilizable Allow Humano en Cloudflare Access"
  value       = cloudflare_zero_trust_access_policy.allow_humano.id
}