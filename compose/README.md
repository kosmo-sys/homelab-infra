# compose — Servicios y HTTPS privado (Tailscale)

Aquí viven los stacks Docker Compose que corren sobre las Seed VMs creadas en [`../bootstrap/`](../bootstrap/README.md).

## URLs privadas (solo accesibles por Tailscale)

Cada subdominio apunta en Cloudflare DNS (`A`, **DNS only / nube gris**) a la IP Tailscale (`100.x.y.z`) de su VM. **Caddy** (`caddy-cloudflare`) obtiene certificados Let's Encrypt automáticamente mediante el desafío **DNS-01**, sin abrir ningún puerto en el router:

| URL | VM / IP Tailscale | Contenedor destino | Rol |
| --- | --- | --- | --- |
| `https://infisical.kosmosys.work` | `infisical` (`100.108.131.71`) | `backend:8080` | Vault centralizado de secretos |
| `https://gitlab.kosmosys.work` | `devops-core` (`100.83.196.69`) | `gitlab:80` | Repositorios GitOps, Registry (`:5050`), Git SSH (`:2222`) |
| `https://jenkins.kosmosys.work` | `devops-core` (`100.83.196.69`) | `jenkins:8080` | Pipelines CI/CD y aprobaciones a Producción |
| `https://grafana.kosmosys.work` | `devops-core` (`100.83.196.69`) | `grafana:3000` | Dashboards y logs vía Loki (`:3100`, retención 14 días) |

---

## 1. Stack `compose/infisical/`

**Qué corre:** `infisical-caddy` (`:80`/`:443`), `infisical-backend` (`:8080`), `postgres:16-alpine` y `redis:7-alpine`.

**Para qué sirve:** almacenar secretos por proyecto (`platform-infra`, apps, etc.) en `Prodsys`, aislado de `Gamesys`. El puerto `:8080` también queda disponible en LAN interna (`10.11.11.80:8080`) para que otras VMs puedan leer secretos.

### Despliegue / actualización verificada

```powershell
cd E:\homelab\homelab-infra
$CF_TOKEN = "<TOKEN_CLOUDFLARE_DNS>"

scp compose\infisical\compose.yaml compose\infisical\Caddyfile ops@100.108.131.71:/opt/infisical/
ssh ops@100.108.131.71 "sed -i 's|^SITE_URL=.*|SITE_URL=https://infisical.kosmosys.work|' /opt/infisical/.env && grep -v '^CLOUDFLARE_API_TOKEN=' /opt/infisical/.env > /opt/infisical/.env.tmp && echo 'CLOUDFLARE_API_TOKEN=$CF_TOKEN' >> /opt/infisical/.env.tmp && mv /opt/infisical/.env.tmp /opt/infisical/.env && chmod 600 /opt/infisical/.env && cd /opt/infisical && docker compose up -d"
```

---

## 2. Stack `compose/devops-core/`

**Qué corre:** `devops-caddy` (`:80`/`:443`), `gitlab` (Web vía Caddy, SSH `:2222`, Container Registry `:5050`), `jenkins` (`:8080`), `loki` (`:3100`, retención automática `336h`) y `grafana` (`:3000`, Loki pre-conectado).

**Para qué sirve:** concentrar el Control Plane de desarrollo, CI/CD y observabilidad en `Gamesys`.

### Despliegue / actualización verificada

```powershell
cd E:\homelab\homelab-infra
$CF_TOKEN = "<TOKEN_CLOUDFLARE_DNS>"

scp compose\devops-core\compose.yaml compose\devops-core\Caddyfile ops@100.83.196.69:/opt/devops-core/
ssh ops@100.83.196.69 "grep -v '^CLOUDFLARE_API_TOKEN=' /opt/devops-core/.env > /opt/devops-core/.env.tmp && echo 'CLOUDFLARE_API_TOKEN=$CF_TOKEN' >> /opt/devops-core/.env.tmp && mv /opt/devops-core/.env.tmp /opt/devops-core/.env && chmod 600 /opt/devops-core/.env && cd /opt/devops-core && docker compose up -d"
```

> **Nota de mínimo privilegio:** el token usado por Caddy solo necesita `DNS: Edit` + `Zone: Read` en `kosmosys.work`. En Fase 1 se puede separar de `homelab-opentofu` si se desea aislar aún más los permisos.
