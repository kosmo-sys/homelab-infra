# ============================================================================
# DNS de las apps QA: qa-<nombre>.kosmosys.work -> qa-staging por Tailscale (100.91.79.110)
#
# Cloudflare no admite comodines de prefijo (qa-*.kosmosys.work), y el formato
# anterior (*.qa.kosmosys.work) fue reemplazado porque Cloudflare Tunnel no
# permite subdominios anidados en el plan gratuito.
#
# Por eso cada app crea su propio registro A DNS-only (proxied = false)
# qa-<nombre>.kosmosys.work -> 100.91.79.110 en:
#   tofu/modules/prod-app-vm/cloudflare.tf (resource cloudflare_dns_record.qa_app_http)
#
# - Acceso humano (notesys-w, Android): solo por Tailscale (100.91.79.110).
# - dev-agents (sin Tailscale): resuelto localmente a 10.11.11.83 por
#   bootstrap/dev-agents-qa-resolver.sh (qa-dns-proxy.py + dnsmasq).
# - Proxy inverso en qa-staging: contenedor qa-caddy (scripts/remote-deploy.sh).
# ============================================================================
