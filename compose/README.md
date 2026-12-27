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

---

## 4. Servicio `notify-router` — Alertas móviles vía Telegram (`devops-core`)

**Qué corre:** contenedor ligero (`devops-core-notify-router`, `python:3.12-alpine`, usuario no-root `10001`) dentro de `/opt/devops-core` en la red interna `devops` (`http://notify-router:8085`, **sin puertos expuestos al host ni a internet**).

**Para qué sirve:** recibe webhooks internos de **Jenkins** (`/webhook/jenkins`), **Grafana** (`/webhook/grafana`) y **Plane** (`/webhook/plane`), valida el header `X-Webhook-Token` (o query `?token=...`) contra `WEBHOOK_SHARED_SECRET`, y reenvía una notificación formateada a Telegram con enlaces directos a tus servicios Tailscale.

**Secretos (fuente de verdad en Infisical):**
- Proyecto **`platform-notifications`** (`2865228d-f2a2-4261-b6e7-cbce50edaeae`, entorno `prod`) con:
  - `TELEGRAM_BOT_TOKEN`
  - `TELEGRAM_CHAT_ID`
  - `WEBHOOK_SHARED_SECRET`
- La identidad de máquina **`jenkins-infra`** tiene rol **`Viewer`** en `platform-notifications` para que Jenkins lea `WEBHOOK_SHARED_SECRET` en memoria sin duplicar secretos en Jenkins.
- En `devops-core`, las 3 variables viven localmente en `/opt/devops-core/.env.notify-router` (`chmod 600`, fuera de Git).

### Despliegue y verificación ejecutada

```powershell
cd E:\homelab\homelab-infra
scp -r compose\devops-core\compose.yaml compose\devops-core\notify-router ops@100.83.196.69:/opt/devops-core/
```

En `devops-core` (`ssh ops@100.83.196.69`):

```bash
cd /opt/devops-core
docker compose up -d --build notify-router
# Prueba directa de push a Telegram (devuelve {"ok": true, "route": "/webhook/test"}):
docker exec -i notify-router python3 - <<'PY'
import os, urllib.request
req = urllib.request.Request(
    "http://127.0.0.1:8085/webhook/test",
    data=b'{"message":"notify-router is live on devops-core"}',
    headers={"Content-Type": "application/json", "X-Webhook-Token": os.environ["WEBHOOK_SHARED_SECRET"]},
)
print(urllib.request.urlopen(req, timeout=10).read().decode())
PY
```

### Integraciones verificadas en vivo

- **Grafana (`https://grafana.kosmosys.work`)**: Contact point **`Telegram (notify-router)`** (tipo **Webhook**, URL `http://notify-router:8085/webhook/grafana?token=<WEBHOOK_SHARED_SECRET>`) asignado como política por defecto en **Notification policies**. Alerta de prueba recibida en móvil.
- **Jenkins (`https://jenkins.kosmosys.work`)**: vía `vars/notifyTelegram.groovy` en `homelab/homelab-pipelines` (envía alertas en `Approve Apply`, `Apply Success` y `Failure`).

---

## 5. Sidecar `jenkins-docker` — contenedores de build efímeros para Jenkins (`devops-core`)

**Qué corre:** `jenkins-docker` (`docker:27.5.1-dind`, `privileged: true`, `restart: unless-stopped`) en la red interna `devops`, **sin puertos publicados en el host** (verificado: ni `2375` ni `2376` escuchan en `devops-core`).

**Para qué sirve:** Jenkins se mantiene liviano (sin Go ni gcc). Los pipelines lanzan contenedores efímeros, por ejemplo `docker run --rm golang:1.24.13-bookworm ...`, contra este daemon aislado. Así cada build usa la versión de Go que pide su `go.mod` sin modificar la imagen de Jenkins.

**Cómo se conecta Jenkins:**
- La imagen `devops-core-jenkins:lts-jdk21` (`Dockerfile.jenkins`) instala **solo el Docker CLI oficial estático 27.5.1** (`/usr/local/bin/docker`), verificado con SHA-256 `4f798b3ee1e0140eab5bf30b0edc4e84f4cdb53255a429dc3bbae9524845d640`. No incluye Go ni gcc (verificado: `go` y `gcc` no existen dentro de `jenkins`).
- `jenkins` usa `DOCKER_HOST=tcp://jenkins-docker:2376`, `DOCKER_TLS_VERIFY=1` y `DOCKER_CERT_PATH=/certs/client`, con el volumen `jenkins-docker-certs:/certs/client:ro` (TLS mutuo generado por DinD).
- `jenkins-docker` define `DOCKER_TLS_CERTDIR=/certs` y `DOCKER_TLS_SAN=DNS:jenkins-docker`. Sin ese SAN, el certificado del daemon solo vale para `docker`/`localhost` y el CLI falla con `certificate is valid for ..., docker, localhost, not jenkins-docker` (visto y corregido).
- `jenkins-docker` monta el **mismo** volumen `jenkins_home` en `/var/jenkins_home`, así `-v "${WORKSPACE}:/src"` resuelve el workspace real dentro del daemon. `jenkins-docker-data` guarda imágenes/capas del daemon interno.

### Despliegue verificado

```powershell
cd E:\homelab\homelab-infra
scp compose\devops-core\compose.yaml compose\devops-core\Dockerfile.jenkins ops@100.83.196.69:/opt/devops-core/
ssh ops@100.83.196.69 "cd /opt/devops-core && docker compose up -d --build jenkins-docker jenkins"
```

### Comprobaciones verificadas en vivo

```bash
docker exec jenkins docker version --format 'client={{.Client.Version}} server={{.Server.Version}}'
# client=27.5.1 server=27.5.1   (TLS OK)
docker exec jenkins docker run --rm golang:1.24.13-bookworm go version
# go version go1.24.13 linux/amd64
docker exec jenkins docker run --rm golang:1.24.13-bookworm gcc --version
# gcc (Debian 12.2.0-14+deb12u1) 12.2.0   (necesario para go test -race)
```

- Prueba de bind-mount: un archivo creado por `jenkins` en `/var/jenkins_home/workspace/_bindtest` fue visible dentro de `golang:1.24.13-bookworm` montado con `-v "$W:/src"`; con `--user "$(id -u):$(id -g)"` los archivos nuevos quedan como `1000:1000` (usuario `jenkins`), así Jenkins puede limpiar el workspace.
- `https://jenkins.kosmosys.work/login` respondió **HTTP 200** después de recrear `jenkins`.

## Zona horaria `America/Santiago` (verificado en vivo, 2026-12-27)

Los contenedores no heredan la zona horaria de la VM: sin `TZ` quedan en UTC. Por eso cada servicio de los stacks declara `TZ: America/Santiago`.

- [`infisical/compose.yaml`](./infisical/compose.yaml): `TZ` en `caddy`, `backend`, `db` y `redis`.
- [`devops-core/compose.yaml`](./devops-core/compose.yaml): `TZ` en `caddy`, `gitlab`, `jenkins`, `jenkins-docker`, `loki`, `grafana` y `notify-router`. Jenkins además lleva `-Duser.timezone=America/Santiago` dentro de `JAVA_OPTS` (se conservaron `-Xmx1536m` y `-Djenkins.install.runSetupWizard=true`).
- [`plane/compose.yaml`](./plane/compose.yaml): `TZ` en los 13 servicios de Plane.

Las imágenes basadas en Alpine sin `tzdata` (`ghcr.io/caddybuilds/caddy-cloudflare`, `docker:27.5.1-dind`, `plane-frontend`, `plane-space`, `plane-admin`, `plane-live`, `plane-proxy` y `pgsty/silo`) ignoran `TZ` porque no existe `/usr/share/zoneinfo`. En esos servicios se montan además, en solo lectura, `/etc/localtime` y `/usr/share/zoneinfo` del host, que ya está en `America/Santiago`.

Verificado con `docker exec <contenedor> date`: todos responden `-03`.

| Contenedor | `date` |
| --- | --- |
| `infisical-caddy`, `infisical-backend`, `infisical-db`, `infisical-redis` | `Sun Dec 27 03:23:02 -03 2026` |
| `devops-caddy`, `gitlab`, `jenkins`, `jenkins-docker`, `loki`, `grafana`, `notify-router` | `Sun Dec 27 03:25:44 -03 2026` |
| los 12 contenedores de Plane en ejecución | `Sun Dec 27 03:25:43/44 -03 2026` |

El proceso de Jenkins arranca con `-Duser.timezone=America/Santiago` (visto en la línea de comandos de `jenkins.war`).

`jenkins` sí se recreó: `homelab-infra-deploy` Build #31 (`qa-staging`) ya había terminado en `SUCCESS` (`Approved by Kamal Fontirroig`, `2026-12-27 06:07 UTC` = `03:07 -03`) y no había ningún build sin resultado.

Después del cambio, desde `notesys-w`: `plane` HTTP 200, `gitlab` 302, `grafana` 302, `infisical` 200, `jenkins` 403 en `/` sin sesión (igual que antes).

## 6. TLS del Container Registry de GitLab en `devops-caddy` (`gitlab.kosmosys.work:5050`, verificado en vivo, 2026-12-27 04:36 -03)

**Qué cambió:** el puerto `5050:5050` del host pasó del servicio `gitlab` al servicio `caddy` (contenedor `devops-caddy`) en [`devops-core/compose.yaml`](./devops-core/compose.yaml). [`devops-core/Caddyfile`](./devops-core/Caddyfile) tiene un bloque nuevo:

```caddyfile
gitlab.kosmosys.work:5050 {
  tls {
    dns cloudflare {env.CLOUDFLARE_API_TOKEN}
  }
  reverse_proxy gitlab:5050
}
```

**Por qué así:** antes `gitlab` publicaba `5050` en HTTP plano y Docker exige HTTPS para `docker login`/`push`/`pull`. Terminar TLS en Caddy con el certificado real de Let's Encrypt (DNS-01 de Cloudflare, igual que `:443`) evita configurar `insecure-registries` en cada VM de QA o Prod y no cambia el nombre `gitlab.kosmosys.work:5050` que usan `deploy-qa` y `promote-prod`.

**Resolución desde `jenkins-docker`:** `gitlab` tiene `hostname: gitlab.kosmosys.work`, así que el DNS interno de la red `devops` resolvía ese nombre a la IP del contenedor `gitlab` (`172.18.0.2`), donde `:5050` sigue siendo HTTP plano. Se agregó a `jenkins-docker`:

```yaml
    extra_hosts:
      - "gitlab.kosmosys.work:10.11.11.81"
```

Así `jenkins-docker` llega al puerto publicado del host, que ahora atiende `devops-caddy` con TLS. No se tocó el `hostname` de `gitlab`. `jenkins` ya tenía `extra_hosts` con `gitlab.kosmosys.work:100.83.196.69` (IP del host), así que también llega a Caddy.

**Despliegue:** se recrearon solo `caddy`, `gitlab` y `jenkins-docker` con `docker compose up -d caddy gitlab jenkins-docker`. Copias previas en `/opt/devops-core/compose.yaml.bak-pre-registry-tls-*` y `/opt/devops-core/Caddyfile.bak-pre-registry-tls-*`.

### Comprobaciones verificadas en vivo

| Origen | `gitlab.kosmosys.work` resuelve a | `https://gitlab.kosmosys.work:5050/v2/` |
| --- | --- | --- |
| `devops-core` (host) | `100.83.196.69` | `HTTP/2 401`, `ssl_verify_result=0` |
| `jenkins` | `100.83.196.69` | `HTTP/2 401`, `ssl_verify_result=0` |
| `jenkins-docker` | `10.11.11.81` | `HTTP/1.1 401 Unauthorized` (TLS válido) |
| `qa-staging` | `10.11.11.81` | `HTTP/2 401`, `ssl_verify_result=0` |

- Certificado en `:5050`: `subject=CN = gitlab.kosmosys.work`, `issuer=C = US, O = Let's Encrypt, CN = YE2`, válido hasta `Mar 26 2027`.
- Mientras `gitlab` arrancaba, Caddy devolvió `502` en `:5050` durante ~1 minuto (registry aún sin escuchar); después de quedar `healthy`, `401`.
- `https://gitlab.kosmosys.work/users/sign_in` respondió `200` después del cambio.
- `docker login` con `GITLAB_REGISTRY_USER` / `GITLAB_REGISTRY_TOKEN` **no** se probó en esta verificación.
