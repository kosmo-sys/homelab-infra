# ============================================================================
# DNS de las apps QA: *.qa.kosmosys.work -> qa-staging (10.11.11.83)
#
# Cada app desplegada por deploy-qa queda publicada por el proxy Caddy de
# qa-staging (contenedor qa-caddy, puerto 80, gestionado por
# homelab-pipelines/scripts/remote-deploy.sh) en http://<slug>.qa.kosmosys.work/.
#
# Por que un registro publico en Cloudflare:
#   - dev-agents y qa-staging resuelven con DNS publicos (1.1.1.1, 9.9.9.9) y
#     /etc/hosts no admite comodines, asi que un mapeo por VM no sirve.
#   - notesys-w tambien usa el DNS de pfSense, que reenvia a DNS publicos.
#   - Sin proxy de Cloudflare (proxied = false): 10.11.11.83 es una IP privada
#     de la LAN y el proxy de Cloudflare no podria alcanzarla.
# El firewall de qa-staging no cambia: el puerto 80 sigue permitido solo desde
# dev-agents (10.11.11.82) y Tailscale (100.64.0.0/10).
# ============================================================================

resource "cloudflare_dns_record" "qa_wildcard" {
  zone_id = var.cloudflare_zone_id
  name    = "*.qa.kosmosys.work"
  type    = "A"
  content = "10.11.11.83"
  proxied = false
  ttl     = 300
  comment = "Apps QA via Caddy en qa-staging (<slug>.qa.kosmosys.work)"
}
