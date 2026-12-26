# compose — Servicios y HTTPS privado (Tailscale)

Aquí viven los stacks Docker Compose que corren sobre las Seed VMs creadas en [`../bootstrap/`](../bootstrap/README.md).

## 0. Prerrequisitos verificados en Cloudflare e Infisical

### A. Token de API en Cloudflare (`homelab-opentofu`)
**Para qué sirve:** permite a Caddy emitir certificados Let's Encrypt vía desafío **DNS-01** (sin abrir puertos) y a OpenTofu crear túneles y políticas Zero Trust automáticamente.

En Cloudflare (**My Profile → API Tokens → Create Token → Start from scratch**), crear el token con dos políticas:
1. **Account policy:**
   - `Cloudflare Tunnel` → **Edit**
   - `Access: Apps and Policies` → **Edit**
2. **Zone policy** (zona `kosmosys.work`):
   - `DNS` → **Edit**
   - `Zone` → **Read**

### B. Registros DNS privados en Cloudflare (`kosmosys.work` → DNS → Records)
**Para qué sirven:** dan nombres limpios (`https://<app>.kosmosys.work`) que apuntan **solo a IPs de Tailscale (`100.x.y.z`)**, por lo que son inalcanzables desde internet.

Crear 4 registros tipo **`A`** con **Proxy status = DNS only (nube gris apagada)**:

| Nombre | Tipo | Destino (IP Tailscale) | Proxy | URL final |
| --- | --- | --- | --- | --- |
| `infisical` | `A` | `100.108.131.71` | DNS only | `https://infisical.kosmosys.work` |
| `gitlab` | `A` | `100.83.196.69` | DNS only | `https://gitlab.kosmosys.work` |
| `jenkins` | `A` | `100.83.196.69` | DNS only | `https://jenkins.kosmosys.work` |
| `grafana` | `A` | `100.83.196.69` | DNS only | `https://grafana.kosmosys.work` |

### C. Secretos base en Infisical (`platform-infra` → `Production`)
**Para qué sirve:** centralizar las credenciales de infraestructura en el Vault (evitando archivos `.tfvars` locales después del Día 0).

Una vez activo HTTPS en `https://infisical.kosmosys.work` *(el navegador exige HTTPS para `crypto.randomUUID()` al crear secretos)*:
1. En **Secrets Management**, crear el proyecto **`platform-infra`**.
2. En el entorno **`Production`**, guardar las 3 llaves:
   - `CLOUDFLARE_API_TOKEN` (valor del token `homelab-opentofu`)
   - `CLOUDFLARE_ACCOUNT_ID` (barra derecha en Cloudflare)
   - `CLOUDFLARE_ZONE_ID` (barra derecha en Cloudflare, zona `kosmosys.work`)

---

## 1. Stack `compose/infisical/`

**Qué corre:** `infisical-caddy` (`:80`/`:443`), `infisical-backend` (`:8080`), `postgres:16-alpine` y `redis:7-alpine`.

**Para qué sirve:** almacenar secretos por proyecto en `Prodsys`, aislado de `Gamesys`. El puerto `:8080` también queda disponible en LAN interna (`10.11.11.80:8080`) para que otras VMs puedan leer secretos.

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

---

## 3. Stack `compose/plane/` — Plane CE (`https://plane.kosmosys.work`)

**Qué corre:** Plane Community Edition `v1.5.3` en `devops-core` (`/opt/plane`): `web`, `space`, `admin`, `live`, `api`, `worker`, `beat-worker`, `migrator` (termina con código 0 al acabar las migraciones), `plane-db` (PostgreSQL), `plane-redis` (Valkey), `plane-mq` (RabbitMQ), `plane-minio` (archivos) y `plane-proxy` (proxy interno de Plane).

**Para qué sirve:** es el tablero central de tickets donde se coordinan tareas, proyectos y comentarios antes de cada release.

**Cómo llega el tráfico:** `devops-caddy` no usa red host; está en la red Docker `devops-core_devops`. Por eso `plane-proxy` se une a esa red y Caddy le habla por nombre (`plane-proxy:80`). El proxy de Plane solo publica `127.0.0.1:8088` (pruebas locales en la VM), nunca `80`/`443`, que ya usa Caddy.

**DNS (ya creado en Cloudflare):** registro `A` `plane` → `100.83.196.69`, **DNS only** (nube gris).

**Secretos:** `init-and-up.sh` genera `/opt/plane/.env` (`chmod 600`) con claves aleatorias (base de datos, RabbitMQ, MinIO, `SECRET_KEY`, `LIVE_SERVER_SECRET_KEY`) solo si no existe. Si ya existe, lo conserva intacto. Nunca se sube a Git; `.env.example` solo tiene nombres y marcadores.

### Despliegue verificado

```powershell
cd E:\homelab\homelab-infra
ssh ops@100.83.196.69 "sudo mkdir -p /opt/plane && sudo chown ops:ops /opt/plane"
scp compose\plane\compose.yaml compose\plane\.env.example compose\plane\init-and-up.sh ops@100.83.196.69:/opt/plane/
ssh ops@100.83.196.69 "chmod +x /opt/plane/init-and-up.sh && /opt/plane/init-and-up.sh"
scp compose\devops-core\Caddyfile ops@100.83.196.69:/opt/devops-core/Caddyfile
ssh ops@100.83.196.69 "docker exec devops-caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile"
```

### Comprobaciones verificadas

```powershell
ssh ops@100.83.196.69 "cd /opt/plane && docker compose ps -a"
curl.exe -sI https://plane.kosmosys.work
```

- Todos los servicios de Plane `Up` (`web`, `space` y `admin` además `healthy`); `migrator` `Exited (0)`.
- `https://plane.kosmosys.work` responde **HTTP 200** con certificado **Let's Encrypt** para `plane.kosmosys.work`; `http://` redirige a `https://` (308).
- `/api/instances/`, `/god-mode/` y `/spaces/` responden 200.

**Primer uso:** abre `https://plane.kosmosys.work/god-mode/` para crear el administrador de la instancia y luego `https://plane.kosmosys.work` para crear tu cuenta y tu primer workspace.
