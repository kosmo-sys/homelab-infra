# ============================================================================
# DNS de las apps QA: *.qa.kosmosys.work -> qa-staging por Tailscale (100.91.79.110)
#
# Cada app desplegada por deploy-qa queda publicada por el proxy Caddy de
# qa-staging (contenedor qa-caddy, puerto 80, gestionado por
# homelab-pipelines/scripts/remote-deploy.sh) en http://<slug>.qa.kosmosys.work/.
#
# Por que la IP Tailscale y no la IP LAN 10.11.11.83:
#   - El acceso humano (notesys-w, Android) debe ser solo por Tailscale. El
#     firewall de qa-staging permite 80/443 y SSH desde 100.64.0.0/10, pero no
#     desde la IP LAN de notesys-w.
#   - El registro es publico en Cloudflare, sin proxy (proxied = false): una IP
#     100.x de Tailscale solo es alcanzable por equipos de la tailnet.
#   - dev-agents NO esta en Tailscale (a proposito). Ahi *.qa.kosmosys.work lo
#     resuelve el dnsmasq local a la IP LAN 10.11.11.83
#     (bootstrap/dev-agents-qa-resolver.sh).
# El firewall de qa-staging no cambia.
# ============================================================================

resource "cloudflare_dns_record" "qa_wildcard" {
  zone_id = var.cloudflare_zone_id
  name    = "*.qa.kosmosys.work"
  type    = "A"
  content = "100.91.79.110"
  proxied = false
  ttl     = 300
  comment = "Apps QA via Caddy en qa-staging por Tailscale (<slug>.qa.kosmosys.work)"
}
