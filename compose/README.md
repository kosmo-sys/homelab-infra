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

**Cliente `notify-client` de Plane:** el compose agrega el servicio dedicado `notify-client` (`container_name: plane-notify-client`) en la red `devops-core_devops`, con volumen propio `notify_client_plane:/var/lib/notify-client` y el YAML `notify-client/clients/plane-ntfy-client.yaml` montado read-only en `/config/notify-client.yaml`. El contenedor se construye desde `notify-client/` (`homelab/notify-client:latest`): al arrancar ejecuta como root el `/install.sh` remoto de `notify-router` (que provisiona `notifier` y escribe el `client_id` root-only en el volumen) y luego ejecuta `notify_agent` como `notifier`.

Despliegue en `devops-core` (desde el repo):

```powershell
scp -r notify-client ops@100.83.196.69:/opt/notify-client
scp compose\plane\compose.yaml ops@100.83.196.69:/opt/plane/compose.yaml
```

En `/opt/plane` crear `.env.notify-client` (`chmod 600`, fuera de Git) con `NOTIFY_API_TOKEN=...` (mismo valor de Infisical `platform-notifications/prod`) y luego:

```bash
cd /opt/plane
docker compose config --quiet
docker compose up -d --build notify-client
docker logs --tail 30 plane-notify-client
```

`NOTIFY_API_TOKEN` no se guarda en Git; el `client_id` de Plane vive en el volumen `notify_client_plane` (`/var/lib/notify-client/plane-ntfy-client/client-id`, `root:root 0444`).

---

## 4. Servicio `notify-router` — Alertas móviles vía Telegram (`devops-core`)

**Qué corre:** contenedor ligero (`devops-core-notify-router`, `python:3.12-alpine`, usuario no-root `10001`) dentro de `/opt/devops-core` en la red interna `devops` (`http://notify-router:8085`, **sin puertos expuestos al host ni a internet**).

**Para qué sirve:** recibe webhooks internos de **Jenkins** (`/webhook/jenkins`), **Grafana** (`/webhook/grafana`), **Plane** (`/webhook/plane`) y pruebas (`/webhook/test`), valida el header `X-Webhook-Token` (o query `?token=...`) contra `TELEGRAM_WEBHOOK_SHARED_SECRET`, formatea la notificación y la encola de forma durable para Telegram con enlaces directos a tus servicios Tailscale. Para Jenkins admite además el sobre estructurado `homelab.notify/v1` con botones inline URL o botón callback **Proceed** para aprobar un `input` de Pipeline desde Telegram sin abrir puertos en `notify-router`. También expone la API `/notify-api/v1/` para que otros callers creen interacciones con botones, texto libre o solo notificación y consuman las respuestas por polling (claim/lease/ack), sin lógica de dominio dentro de `notify-router`.

### Cola durable y reintentos

- Los handlers `/webhook/*` validan autenticación/JSON, renderizan y truncan el mensaje HTML de Telegram, y lo escriben en disco antes de responder. La respuesta es asíncrona: HTTP `200` con `{"ok": true, "route": "/webhook/<ruta>", "queued": true, "id": "<id>"}` (compatible con Jenkins/Grafana). Si la escritura falla o la cola está llena, responde `503` con JSON de error y no descarta el mensaje silenciosamente.
- Cada mensaje pendiente es un archivo JSON (`id`, `created_at`, `route`, `text`, `attempts`, `next_attempt_at`, `last_error`) en `/var/lib/notify-router/queue`, dentro del volumen persistente `notify_router_state` montado en `/var/lib/notify-router`. Se crea atómicamente (`tmp` + `fsync` + `os.replace`) con modo `0600`, y el directorio con modo `0700`. El nombre ordena FIFO.
- Un único worker daemon arranca antes de `serve_forever()`, recarga los pendientes al iniciar y procesa en orden FIFO. En éxito borra el archivo y registra `last_success_at`; ante cualquier fallo de envío (red/TLS/DNS/timeout/5xx/429/4xx) conserva el mensaje y reintenta indefinidamente, sin dead-letter ni descarte. El backoff es exponencial (`5s` inicial, duplicando, tope `300s`), y un `429` de Telegram respeta `parameters.retry_after` (al menos esos segundos). `attempts`, `next_attempt_at` y `last_error` se persisten antes de dormir.
- La entrega es **at-least-once**: si el contenedor cae entre el éxito de Telegram y el borrado del archivo de cola, ese mensaje puede reenviarse una vez tras reiniciar.
- Un archivo de cola malformado o ilegible se registra en logs y se mueve a `/var/lib/notify-router/queue/corrupt/` sin tumbar al worker.
- La cola está acotada (`NOTIFY_QUEUE_MAX`, por defecto `1000`) y los logs evitan imprimir tokens/chat IDs/secretos y el cuerpo de los mensajes.

### Botones inline, callback Proceed y respuestas libres

- Con `schema: "homelab.notify/v1"` `notify-router` renderiza `title`, `status`, `summary`, `fields` y `buttons` (máximo 8). Los botones `url` deben ser `https` y pertenecer a `NOTIFY_ALLOWED_URL_HOSTS`; los botones `callback` solo permiten la acción `jenkins_input_proceed` con `job_full_name`, `build_number` e `input_id` validados. Todo texto se escapa como HTML y los `callback_data` son opacos (`nr1:<uuid>`), nunca llevan tokens ni parámetros sensibles.
- Los updates de Telegram se reciben con `getUpdates` por long-polling saliente de `notify-router` hacia `api.telegram.org` (`allowed_updates: callback_query, message`); no se publica ni abre ningún puerto. El poller valida que el chat sea `TELEGRAM_CHAT_ID`, que el usuario esté en `TELEGRAM_ALLOWED_USER_IDS` (si está vacío falla cerrado), y que la acción/solicitud exista, no haya expirado y sea de un solo uso.
- Al pulsar **Proceed**, `notify-router` llama por la red interna `devops` a `POST $JENKINS_INTERNAL_URL/job/<job...>/<build>/input/<input_id>/proceedEmpty` con Basic auth y crumb CSRF de Jenkins. Jenkins `InputStep` capitaliza la primera letra del `id` (`approve` se expone como `Approve`), por lo que `notify-router` aplica la misma normalización antes de construir la URL. Solo aplica a `input` sin parámetros; `infra-destroy` (confirmación escribiendo el nombre) sigue siendo manual. En éxito edita el mensaje, quita el teclado y responde el callback; en fallo deja la acción reintentable y muestra un aviso.

### API de interacciones para callers (`/notify-api/v1`)

`notify-router` actúa como broker de interacción: el caller crea la solicitud, `notify-router` maneja Telegram y reintentos, y el caller consume la respuesta por polling. El caller conserva toda la lógica de dominio (por ejemplo, en Plane: texto del comentario, cambio de estado, asignación, permisos).

- `POST /notify-api/v1/clients/register` registra el nombre declarado de un cliente (`{"name":"devops-ntfy-client"}`) autenticado solo con `Authorization: Bearer <NOTIFY_API_TOKEN>`. `notify-router` genera un UUID, guarda `client_id = <nombre>-<uuid>` en la tabla `clients` y lo devuelve. Re-registrar el mismo nombre devuelve el mismo `client_id`; el cliente lo persiste en su volumen (por defecto `/var/lib/notify-client/client-id`) para no perderlo al recrear el contenedor.
- `POST /notify-api/v1/interactions` crea una interacción (`request_id` o `Idempotency-Key`, `callback_id` opcional, `message` con `title`/`summary`/`fields`/`buttons` URL, y `response`). El dueño es el `client_id` autenticado por `X-Notify-Client-Id`; no se toma un `consumer` del cuerpo. `callback_id` es un identificador opaco (máx. 128 chars) que `notify-router` guarda en la interacción y devuelve en las respuestas; el plugin cliente lo usa para resolver su callback o acción local. Tipos de respuesta soportados: `none`, `choice` (botones inline con `options: [{id,label}]`) y `text` (ForceReply; el usuario responde citando el mensaje). Los formularios multi-campo quedan para una fase posterior.
- `GET /notify-api/v1/interactions/{request_id}` devuelve estado (`queued`, `sent`, `waiting`, `answered`, `expired`, `cancelled`) y respuestas registradas; `GET /notify-api/v1/interactions?state=open` lista solo las interacciones del `client_id` autenticado.
- `GET /notify-api/v1/responses/next?wait=25&lease_seconds=60&limit=1` hace long-poll y reclama respuestas pendientes del `client_id` con un lease; `POST /notify-api/v1/responses/{response_id}/ack` y `/nack` confirman o liberan el lease. Entrega at-least-once: el caller debe ser idempotente por `response_id`.
- `GET /notify-api/v1/events` (SSE autenticado con el token y `X-Notify-Client-Id`) emite eventos `response_available` con `response_id`, `request_id`, `callback_id`, `client_id` y `kind`. Es solo un aviso para despertar al plugin cliente: el plugin reclama la respuesta por `/responses/next`, ejecuta su callback/acción local y hace `ack`/`nack`. El long-poll anterior sigue siendo el fallback y la reconciliación cuando SSE se cae o se pierde un evento; no se envían leases ni código por SSE.
- `POST /notify-api/v1/interactions/{request_id}/cancel` cancela una interacción pendiente del `client_id`.
- Autenticación de clientes: `Authorization: Bearer <NOTIFY_API_TOKEN>` + `X-Notify-Client-Id: <client_id>`. `NOTIFY_API_TOKEN` es un único token compartido en Infisical; el aislamiento entre clientes es por el `client_id` UUID emitido en el registro y guardado root-only en cada cliente. Sin token configurado la API falla cerrado (`401`).
- La respuesta entregada contiene solo lo que hizo el usuario: `kind: "text"` + `text` o `kind: "choice"` + `option_id`/`option_label`, más `request_id`, `client_id`, `callback_id`, `user_id` y `received_at`. `notify-router` no indica al caller qué acción de dominio tomar.
- Para `text`, `notify-router` guarda `(chat_id, message_id) -> request_id`; solo acepta respuestas citando ese mensaje (o vía ForceReply). Para `choice`, usa tokens opacos `ir1:<uuid>` en `callback_data`.
- El estado de interacciones vive en SQLite `/var/lib/notify-router/interactions.db` (`0600`) dentro de `notify_router_state`; el offset de Telegram en `/var/lib/notify-router/telegram_offset` (`0600`); las acciones Jenkins en `/var/lib/notify-router/actions/` (`0600`, TTL `NOTIFY_ACTION_TTL_SECONDS`). No se persisten secretos.
- Cliente stdlib de referencia: `compose/devops-core/notify-router/notify_client.py` (`NotifyClient`) y `notify_agent.py` (`NotifyAgent`: registro inicial y persistencia de `client_id`, `register_callback(callback_id, fn)`, `register_action(callback_id, spec)`, `create_interaction(..., callback_id=...)`, `process_once`, `serve`). El plugin escucha SSE, hace fallback a long-poll y ejecuta el callback o la acción allowlisted registrada para el `callback_id`; el handler pertenece al tool y debe ser idempotente.
- `notify_agent.py` soporta callbacks Python (`register_callback`) y acciones locales declarativas `webhook` (solo HTTPS a hosts allowlisted, headers opcionales) y `command` (`argv` sin shell, timeout, sin root); el servicio del cliente debe correr como usuario de bajos privilegios dentro del contenedor consumidor.
- **Mapper YAML:** `notify_config.py` carga la configuración del cliente y sus acciones desde `notify-client.yaml` (`--config`, default `/etc/notify-client/notify-client.yaml`). Ejemplo versionado: [`notify-client.example.yaml`](./devops-core/notify-router/notify-client.example.yaml). El token no va en el YAML: se indica `token_env` (default `NOTIFY_API_TOKEN`) o `token_file`. Para arrancar solo con YAML y acciones declarativas:
  ```bash
  python3 -m notify_agent --config /etc/notify-client/notify-client.yaml
  ```
  Las claves de `actions` son los `callback_id` que el cliente ejecutará localmente; los callbacks Python se pasan opcionalmente con `build_agent_from_config(path, callbacks={...})`. El YAML se valida al cargar (tipo de acción, `argv`, URL, hosts y números).
- **Varios clientes / varios YAML:** un mismo servicio puede cargar un cliente (`--config /etc/notify-client/notify-client.yaml`) o un directorio (`--config-dir /etc/notify-client/clients.d`). En modo directorio cada archivo `*.yaml`/`*.yml` es un cliente y el nombre del archivo debe coincidir con `client.name` (`plane-ntfy-client.yaml` → `client.name: plane-ntfy-client`); los nombres y `state_path` deben ser únicos. El `state_path` por defecto es `/var/lib/notify-client/<client-name>/client-id`. Provisión: `python3 -m notify_provision --config-dir /etc/notify-client/clients.d`; servicio: `python3 -m notify_agent --config-dir /etc/notify-client/clients.d`. Todos los clientes del proceso comparten el usuario `notifier` y el token de vault. Los clientes versionados viven en [`../notify-client/clients/`](../notify-client/clients/) (`plane-ntfy-client`, `devtools-ntfy-client`).
- **Aislamiento de acciones:** el YAML es root-owned y no editable por agentes (`root:notifier 0640`). Un proceso root de provisión (`python3 -m notify_provision --config /etc/notify-client/notify-client.yaml`) crea el usuario sistema `notifier`, registra el cliente si falta, deja `/var/lib/notify-client/client-id` en `root:root 0444` y ajusta permisos de config/token. El servicio `notify_agent` corre como `notifier`; si detecta `euid=0` rechaza ejecutar acciones y el CLI se niega a arrancar como root. El proceso root dueño del contenedor debe provisionar antes de arrancar el servicio.
- **Formato Telegram in-first:** los webhooks de Jenkins y Grafana se renderizan como tarjetas compactas: icono/estado, título, resumen recortado, como máximo 12 campos clave y enlace a la plataforma al final. Los botones de decisión (`Proceed`/acciones/opciones) van en el mensaje para decidir sin abrir la plataforma; el enlace queda como apoyo. Grafana resume severidad/estado/alertas y enlaza dashboard/panel; mensajes largos se recortan a ~1400 caracteres para evitar sobrecarga.
- **Jenkins síncrono:** cada `input` de Jenkins espera en el job; la acción `jenkins_input_proceed` guarda job/build/input y solo ejecuta `proceedEmpty` mientras Jenkins siga esperando. El `input_id` se normaliza igual que Jenkins (`approve` -> `Approve`), porque `InputStep.setId` capitaliza la primera letra. Si el build fue detenido/finalizado, Jenkins responde 404/error y `notify-router` no ejecuta ninguna instrucción stale. El botón `Proceed` y el enlace a Jenkins van juntos en la tarjeta de aprobación.
- **Instalación desde notify-router:** `GET /install.sh` sirve `install-client.sh`; los módulos cliente se descargan de `GET /notify-api/v1/client/<file>` (misma allowlist de red de Caddy). Uso root dentro del contenedor consumidor:
  ```bash
  NOTIFY_API_TOKEN=... NOTIFY_CLIENT_NAME=plane-ntfy-client \
    NOTIFY_ROUTER_URL=http://notify-router:8085 \
    bash -c 'curl -fsSL http://notify-router:8085/install.sh | bash'
  ```
  El script descarga los módulos, crea/actualiza el paquete, conserva un YAML existente o crea uno mínimo root-owned y ejecuta `notify_provision`. **No debe ejecutarse como agente normal**; sí como root en build/entrypoint o por el operador.
- **Persistencia en contenedores:** ejecutar `install.sh` dentro de un contenedor solo escribe en su capa efímera; al recrear la imagen se pierden código/usuario/config. Para que quede GitOps y persistente:
  - montar un volumen persistente en `/var/lib/notify-client` (guarda el `client_id` no regenerable);
  - hornear el paquete/instalador en la imagen o montar `/etc/notify-client` con el YAML root-owned;
  - ejecutar `install.sh`/`notify_provision` idempotentemente en el entrypoint root antes de arrancar el servicio como `notifier`, o fijar un UID/GID estable para `notifier` en la imagen;
  - no montar el volumen de config como escribible por el usuario del agente.
- `Caddyfile` expone `https://plane.kosmosys.work/notify-api/*` hacia `notify-router:8085` solo desde `remote_ip 10.11.11.82` (`dev-agents`); el resto recibe `403`. Los contenedores de la red `devops` pueden llamar directo a `http://notify-router:8085/notify-api/v1/...`.

**Variables de entorno opcionales:**

| Variable | Default | Uso |
| --- | --- | --- |
| `NOTIFY_QUEUE_DIR` | `/var/lib/notify-router/queue` | Directorio de la cola (tests o override) |
| `NOTIFY_QUEUE_MAX` | `1000` | Máximo de mensajes pendientes; al llenarse, los webhooks responden `503` |
| `NOTIFY_RETRY_INITIAL_SECONDS` | `5` | Espera inicial del backoff exponencial |
| `NOTIFY_RETRY_MAX_SECONDS` | `300` | Tope del backoff |
| `TELEGRAM_API_BASE_URL` | `https://api.telegram.org` | Base de la API de Telegram (tests/servidor falso) |
| `JENKINS_INTERNAL_URL` | `http://jenkins:8080` | URL interna de Jenkins para aprobar inputs |
| `TELEGRAM_POLLING_ENABLED` | `1` | Activa el poller saliente de callbacks |
| `TELEGRAM_POLL_TIMEOUT_SECONDS` | `25` | Timeout de long-polling de `getUpdates` |
| `NOTIFY_ACTION_TTL_SECONDS` | `172800` | Expiración de botones callback (48 h) |
| `NOTIFY_ALLOWED_URL_HOSTS` | `jenkins.kosmosys.work,grafana.kosmosys.work,plane.kosmosys.work` | Hosts permitidos para botones URL |
| `NOTIFY_STATE_DIR` / `NOTIFY_ACTIONS_DIR` / `NOTIFY_INTERACTIONS_DB` / `TELEGRAM_OFFSET_PATH` | `/var/lib/notify-router` y derivados | Overrides de rutas de estado (tests) |
| `INFISICAL_DOMAIN` | `https://infisical.kosmosys.work` | Dominio de Infisical |
| `INFISICAL_PROJECT_ID` | `2865228d-f2a2-4261-b6e7-cbce50edaeae` | Proyecto `platform-notifications` |
| `INFISICAL_ENV` / `INFISICAL_SECRET_PATH` | `prod` / `/` | Entorno y ruta de secretos |
| `INFISICAL_CLIENT_ID` / `INFISICAL_CLIENT_SECRET` | sin default | Bootstrap de la identidad de máquina `notify-router` (Universal Auth) |
| `INFISICAL_REFRESH_SECONDS` | `300` | Frecuencia de refresco de secretos en memoria (y reintento con backoff si falla) |

`GET /health` mantiene `status: "ok"` y agrega `queue_depth`, `queue_oldest_age_seconds`, `last_success_at`, `last_error`, `worker_alive`, `poller_alive`, `poller_last_success_at`, `poller_last_error`, `approval_configured`, `api_configured`, `pending_actions`, `pending_interactions`, `secrets_loaded`, `secrets_last_success_at` y `secrets_last_error`. Nunca incluye secretos.

**Secretos (fuente de verdad en Infisical):**
- Proyecto **`platform-notifications`** (`2865228d-f2a2-4261-b6e7-cbce50edaeae`, entorno `prod`) con:
  - `TELEGRAM_BOT_TOKEN`
  - `TELEGRAM_CHAT_ID`
  - `TELEGRAM_WEBHOOK_SHARED_SECRET`
  - `JENKINS_API_USER` (usuario Jenkins dedicado o autorizado para aprobar inputs)
  - `JENKINS_API_TOKEN` (API token Jenkins asociado)
  - `TELEGRAM_ALLOWED_USER_IDS` (IDs numéricos de Telegram separados por coma; sin valor, callbacks/respuestas se rechazan)
  - `NOTIFY_API_TOKEN` (token plano compartido para autenticar clientes de `/notify-api/v1`; cada cliente se identifica además con su `client_id` registrado)
- Identidades de máquina en Infisical:
  - **`jenkins-infra`** (`Viewer` en `platform-notifications`): Jenkins lee `TELEGRAM_WEBHOOK_SHARED_SECRET` en memoria para publicar webhooks.
  - **`notify-router`** (dedicada, `Viewer` en `platform-notifications`): `notify-router` autentica con Universal Auth y obtiene los secretos al arrancar y cada `INFISICAL_REFRESH_SECONDS`, manteniéndolos **solo en memoria** (sin archivo de config, sin copia en `.env.notify-router`).
- En `devops-core`, `/opt/devops-core/.env.notify-router` (`chmod 600`, fuera de Git) solo contiene el bootstrap `INFISICAL_CLIENT_ID`/`INFISICAL_CLIENT_SECRET` (y opcionalmente `INFISICAL_PROJECT_ID`, `INFISICAL_DOMAIN`, etc.) más `TZ` de Compose. No debe contener `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_WEBHOOK_SHARED_SECRET`, `JENKINS_API_TOKEN`, `PLANE_API_KEY` ni `NOTIFY_API_TOKEN`.

### Despliegue y verificación

Antes del despliegue, en Infisical crear la identidad de máquina `notify-router` con Universal Auth y rol `Viewer` en `platform-notifications/prod`; en `devops-core` dejar en `/opt/devops-core/.env.notify-router` (`0600`) solo `INFISICAL_CLIENT_ID` y `INFISICAL_CLIENT_SECRET` (más variables no secretas opcionales). El script versionado `notify-router/install-infisical-credentials.sh` instala ese bootstrap de forma atómica, conserva las variables no secretas y elimina copias locales de secretos de runtime. Retirar del archivo local `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `TELEGRAM_WEBHOOK_SHARED_SECRET` y cualquier token Jenkins: se leen de Infisical en memoria.

```powershell
cd E:\homelab\homelab-infra
scp compose\devops-core\Caddyfile ops@100.83.196.69:/opt/devops-core/
scp -r compose\devops-core\notify-router ops@100.83.196.69:/opt/devops-core/
```

En `devops-core` (`ssh ops@100.83.196.69`):

```bash
sudo bash /opt/devops-core/notify-router/install-infisical-credentials.sh
cd /opt/devops-core
docker compose up -d --build --force-recreate notify-router
docker exec devops-caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile
```

El mismo despliegue está versionado en `compose/devops-core/notify-router/deploy-devops-core.sh` (backup remoto, copia de archivos runtime, rebuild de `notify-router`, validación/reload de Caddy y health check). Se ejecuta desde el checkout del repo:

```powershell
bash compose/devops-core/notify-router/deploy-devops-core.sh
```

### Verificación manual después del despliegue

```bash
# 1. Salud: debe mostrar secrets_loaded=true, poller_alive=true,
#    approval_configured=true, api_configured=true (si NOTIFY_API_TOKEN esta cargado):
docker exec notify-router python3 - <<'PY'
import urllib.request
print(urllib.request.urlopen("http://127.0.0.1:8085/health", timeout=5).read().decode())
PY

# 2. Ver estado persistente (sin archivos de secretos) y logs:
docker exec notify-router ls -la /var/lib/notify-router/queue /var/lib/notify-router/actions
docker exec notify-router ls -la /var/lib/notify-router/interactions.db /var/lib/notify-router/telegram_offset
docker logs --tail 50 notify-router

# 3. Reiniciar el contenedor: debe recargar secretos desde Infisical y conservar
#    cola, interacciones y offset (el log muestra "worker started pending=N"):
docker restart notify-router
docker exec notify-router python3 -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8085/health", timeout=5).read().decode())'
```

- **Verificación controlada sin Telegram real:** desde el repo local, correr los tests unitarios (usan directorios temporales, sender falso y servidores HTTP falsos locales de Telegram, Jenkins e Infisical; no requieren red ni credenciales reales):
  ```bash
  python3 -m py_compile compose/devops-core/notify-router/app.py compose/devops-core/notify-router/notify_secrets.py compose/devops-core/notify-router/interaction_store.py compose/devops-core/notify-router/notify_client.py compose/devops-core/notify-router/notify_agent.py compose/devops-core/notify-router/test_app.py
  python3 -m unittest discover -s compose/devops-core/notify-router -p "test_*.py" -v
  ```
- **Prueba real opcional:** publicar un `POST /webhook/test` con `X-Webhook-Token` (secreto en Infisical `platform-notifications/prod`) o ejecutar un pipeline con gate `input id: 'approve'` y pulsar **Proceed** en Telegram; para el flujo de interacciones, registrar un cliente y usar `NotifyClient`/`NotifyAgent` con `NOTIFY_API_TOKEN` + `X-Notify-Client-Id` contra `/notify-api/v1/interactions` y consumir respuestas con SSE/`responses/next` + `ack`. Para pruebas sin Telegram real usar `TELEGRAM_API_BASE_URL` apuntando a un servidor falso local y estado temporal.

### Integraciones verificadas en vivo

- **Grafana (`https://grafana.kosmosys.work`)**: Contact point **`Telegram (notify-router)`** (tipo **Webhook**, URL `http://notify-router:8085/webhook/grafana?token=<TELEGRAM_WEBHOOK_SHARED_SECRET>`) asignado como política por defecto en **Notification policies**. Alerta de prueba recibida en móvil.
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

### URL externa HTTPS del registry para uploads (2026-12-30)

**Problema:** el compose todavía declaraba `registry_external_url 'http://10.11.11.81:5050'`. Con eso, el nginx interno del registry generaba `X-Forwarded-Proto http` y el `Location` de `POST /v2/.../blobs/uploads/` apuntaba a `http://`. Docker hacía el `POST` inicial por HTTPS a Caddy, pero luego intentaba el `PATCH/PUT` del blob en HTTP plano contra el puerto `5050` (donde Caddy espera TLS); Caddy cerraba la conexión y el push fallaba con `EOF` / `use of closed network connection`. El registry no recibía nunca el upload del blob.

**Cambio en Git:** [`devops-core/compose.yaml`](./devops-core/compose.yaml) ahora configura:

```ruby
registry_external_url 'https://gitlab.kosmosys.work:5050'
registry_nginx['listen_port'] = 5050
registry_nginx['listen_https'] = false
```

`registry_external_url` HTTPS hace que GitLab anuncie las subidas como `https://gitlab.kosmosys.work:5050`; `registry_nginx['listen_https'] = false` mantiene el nginx interno del registry en HTTP en el puerto `5050` para que Caddy siga siendo quien termina TLS y pueda hablarle por `gitlab:5050`.

**Despliegue manual (por ahora):**

```bash
scp compose/devops-core/compose.yaml ops@100.83.196.69:/opt/devops-core/compose.yaml
ssh ops@100.83.196.69 "cd /opt/devops-core && docker compose up -d gitlab"
```

Al recrearse `gitlab`, su entrypoint aplica `GITLAB_OMNIBUS_CONFIG` y regenera la configuración del registry. Verificar después que `/var/opt/gitlab/nginx/conf/service_conf/gitlab-registry.conf` tenga `listen *:5050;` sin `ssl`, `server_name gitlab.kosmosys.work;` y `X-Forwarded-Proto https`, y reintentar `deploy-qa` hasta que el push complete y genere el digest.

---

## 7. Parche de paginas en la API de Plane y versiones fijadas (verificado en vivo, 2026-12-27 14:43 -03)

**Que se cambio:** el servicio `api` de Plane ya no usa la imagen oficial `makeplane/plane-backend:v1.5.3`, sino la imagen derivada `homelab/plane-backend:v1.5.3-pages`, construida en `devops-core` desde [`plane/backend-pages/`](./plane/backend-pages/). Esa imagen es la oficial v1.5.3 mas el parche de [makeplane/plane PR #9757](https://github.com/makeplane/plane/pull/9757), que agrega CRUD de paginas de proyecto a la API publica `/api/v1/`:

- `GET/POST /api/v1/workspaces/<slug>/projects/<project_id>/pages/`
- `GET/PATCH/DELETE /api/v1/workspaces/<slug>/projects/<project_id>/pages/<pk>/`

**Por que:** Plane CE v1.5.3 (la ultima version publicada de Community Edition) no tiene endpoints de paginas en `/api/v1/`, y la instancia tampoco expone `/api/v2/`. Sin el parche no se puede crear por API la pagina inicial de un proyecto nuevo. El parche no trae migraciones de base de datos y usa los mismos permisos de proyecto (`ProjectEntityPermission`) que el resto de la API.

**Contenido de `plane/backend-pages/`:**

| Archivo | Para que sirve |
| --- | --- |
| `pr-9757-pages.diff` | Diff del PR #9757 (head `31785113fe8a8e6c007f1b4f657dccdd3b9f76d7`), tal cual. |
| `overlay/` | Los 10 archivos de `apps/api/plane/` ya parcheados (7 modificados y 3 nuevos: `api/serializers/page.py`, `api/urls/page.py`, `api/views/page.py`). Los tests del PR (`apps/api/plane/tests/*`) no se incluyen porque no existen en la imagen. |
| `base-v1.5.3.sha256` | SHA-256 de los 7 archivos originales de v1.5.3 que el overlay reemplaza. |
| `overlay.sha256` | SHA-256 de los 10 archivos parcheados. |
| `Dockerfile` | `FROM makeplane/plane-backend:v1.5.3@sha256:089694ff9a074367a621fcf535d5b855b8a15d03cdac77fd3ff0c50a44030f6a`, verifica los checksums de la base, copia el overlay, verifica sus checksums y compila el codigo. |
| `rebuild-overlay.sh` | Regenera `overlay/` y `overlay.sha256` clonando el tag `v1.5.3` (commit `940e27cb8a31c153d9a96cc17934235c0149c9c8`) y aplicando el diff sin los tests. |

Solo `api` usa la imagen derivada. `worker`, `beat-worker` y `migrator` siguen con la imagen oficial `makeplane/plane-backend:v1.5.3` fijada por digest, porque el parche solo agrega rutas HTTP que atiende `api`.

### Versiones fijadas

Todas las imagenes de [`plane/compose.yaml`](./plane/compose.yaml) quedaron con tag + digest y ya no dependen de `APP_RELEASE` (que sigue en `/opt/plane/.env` con `v1.5.3`, pero ya no se usa). El servicio `api` ademas tiene `pull_policy: never`, porque su imagen es local y no existe en ningun registry.

| Servicio | Imagen fijada |
| --- | --- |
| `api` | `homelab/plane-backend:v1.5.3-pages` (local, id `sha256:307097ab51b7ea93971b164c232397d0cbbcaff4fa1160a65cf7ed34da5f0b6a`) |
| `worker`, `beat-worker`, `migrator` | `makeplane/plane-backend:v1.5.3@sha256:089694ff9a074367a621fcf535d5b855b8a15d03cdac77fd3ff0c50a44030f6a` |
| `web` | `makeplane/plane-frontend:v1.5.3@sha256:bcc142874c9aafc9d44e21348cce55482f5fbc896bf1d09c136dea70eaa04445` |
| `space` | `makeplane/plane-space:v1.5.3@sha256:6566e53bae230d5046bc961043eb2599d20e68fc911bb43c6f5a3082dc47c947` |
| `admin` | `makeplane/plane-admin:v1.5.3@sha256:1fddfeb4deb2f48f0cfa1c5f94da50bb152ee4454440f0c4e69702f6c43ec9fa` |
| `live` | `makeplane/plane-live:v1.5.3@sha256:cad30d244c8bedd366fa3f8cded6db9840f6197fb749d44f9ac5275f32417eea` |
| `proxy` | `makeplane/plane-proxy:v1.5.3@sha256:8b363d89c35954f28974ea1c2c65de12102ffe92cda9bfa111dd28299454573a` |
| `plane-db` | `postgres:15.7-alpine@sha256:468d34fefd6338031787c7b8e94078975b3aaf4d66c7ead25c39cd3ba46a15c6` |
| `plane-redis` | `valkey/valkey:7.2.11-alpine@sha256:10328d00120dc14fbc87b2ed61b7677ddbb0d011e705361b4788329a0ec69a93` |
| `plane-mq` | `rabbitmq:3.13.6-management-alpine@sha256:611107e29cce05c2acd968325d5dcbde7e2fee404970f1ead75fdb22be2821b3` |
| `plane-minio` | `docker.io/pgsty/silo:RELEASE.2026-09-16T00-00-00Z@sha256:635197cb9f36d01bee221d34d1c7d7960f6a95c48b0b6c01d99cd13bdae51a46` |

**Actualizadores revisados en `devops-core` (2026-12-27):** no hay Watchtower, Diun ni otro actualizador de contenedores; no hay crontabs de usuario ni de root, y `/etc/cron.d` solo tiene `e2scrub_all`; los unicos timers activos son los del sistema (`apt-daily`, `apt-daily-upgrade`, `dpkg-db-backup`, `fstrim`, `man-db`, `systemd-tmpfiles-clean`, `e2scrub_all`). `unattended-upgrades` esta activo, pero solo acepta origenes de Debian, no el repositorio de Docker, y no toca imagenes de contenedores. Ningun servicio de Plane tenia `pull_policy: always`. No hubo que desactivar nada; el riesgo real era `APP_RELEASE`, que por defecto valia `stable`, y eso quedo eliminado al fijar los digests.

### Reconstruir la imagen

Desde `notesys-w`, con el repo actualizado:

```powershell
cd E:\homelab\homelab-infra
scp -r compose\plane\backend-pages ops@100.83.196.69:/opt/plane/
ssh ops@100.83.196.69 "cd /opt/plane/backend-pages && docker build --pull=false -t homelab/plane-backend:v1.5.3-pages . && cd /opt/plane && docker compose up -d --no-deps api"
```

O directamente en el servidor: `cd /opt/plane && docker compose build api && docker compose up -d --no-deps api`.

### Volver atras

```bash
cd /opt/plane
cp -p compose.yaml.bak-pre-pages-20261227-144235 compose.yaml   # compose anterior al parche
docker compose up -d --no-deps api
```

La copia previa es `/opt/plane/compose.yaml.bak-pre-pages-20261227-144235`. Tambien se puede dejar el compose nuevo y cambiar solo la imagen de `api` a `makeplane/plane-backend:v1.5.3@sha256:089694ff9a074367a621fcf535d5b855b8a15d03cdac77fd3ff0c50a44030f6a` (quitando `pull_policy: never`). No hay que tocar la base de datos: el parche no tiene migraciones.

### Actualizaciones de Plane: solo manuales

Las actualizaciones de Plane se deciden a mano. Antes de subir de version hay que:

1. Revisar si la version nueva ya trae el CRUD de paginas en `/api/v1/`. Si lo trae, se puede volver a la imagen oficial.
2. Si no lo trae, comprobar que `pr-9757-pages.diff` aplica limpio sobre el codigo de la version nueva (`git apply --check`, excluyendo `apps/api/plane/tests/*`), regenerar el overlay con `rebuild-overlay.sh` ajustado a esa version, actualizar los checksums de `base-*.sha256` y el digest de la base en el `Dockerfile`.
3. Actualizar los digests de todas las imagenes de Plane en `compose.yaml`, reconstruir, recrear y repetir las comprobaciones de abajo.
4. Si el PR fue aceptado aguas arriba o cambio, revisar las diferencias antes de aplicarlo.

### Despliegue y comprobaciones verificadas en vivo

- Copia previa: `/opt/plane/compose.yaml.bak-pre-pages-20261227-144235`. Se copiaron `compose.yaml` y `backend-pages/` a `/opt/plane/`, se construyo la imagen y se recreo solo `api` con `docker compose up -d --no-deps api` (arranco a las 14:42 -03). El resto de los contenedores de Plane no se recreo; siguen con la misma imagen, aunque el compose ahora la nombra con digest.
- `plane-api-1` corre `homelab/plane-backend:v1.5.3-pages`; `worker` y `beat-worker` siguen en `makeplane/plane-backend:v1.5.3`; `migrator` sigue `Exited (0)`.
- `python manage.py check` dentro de `plane-api-1`: `System check identified no issues (0 silenced).`.
- Rutas registradas: `api/v1/workspaces/<str:slug>/projects/<uuid:project_id>/pages/` y `api/v1/workspaces/<str:slug>/projects/<uuid:project_id>/pages/<uuid:pk>/`.

| Peticion sin autenticar (via `127.0.0.1:8088`) | Antes | Despues |
| --- | --- | --- |
| `/api/v1/workspaces/x/projects/<uuid>/pages/` | 404 | **401** |
| `/api/v1/workspaces/x/projects/<uuid>/pages/<uuid>/` | 404 | **401** |
| `/api/v1/workspaces/x/projects/` | 401 | 401 |
| `/api/v1/workspaces/x/projects/<uuid>/states/` | - | 401 |
| `/api/v1/workspaces/x/projects/<uuid>/work-items/` | - | 401 |
| `/api/v1/workspaces/x/stickies/` | - | 401 |
| `/api/instances/`, `/god-mode/`, `/`, `/spaces/` | 200 | 200 |
| `https://plane.kosmosys.work/` | 200 | 200 |

No se creo ningun proyecto ni pagina de prueba.


## 8. Proxy de solo lectura de Plane para dev-agents y entrega de `PLANE_API_KEY` (2026-12-27)

**Qué es:** `devbot` en `dev-agents` consulta tickets de Plane sin tener `PLANE_API_KEY` (esa key es de la cuenta administradora). Caddy expone `https://plane.kosmosys.work/_ro/*` y lo reenvía a `notify-router`, que hace el `GET` a Plane por la red interna (`http://plane-proxy:80`) agregando la key.

**Reglas en `devops-core/Caddyfile` (sitio `plane.kosmosys.work`):**
- `/_ro/*` desde `remote_ip 10.11.11.82` (`dev-agents`) → `notify-router:8085`.
- `/_ro/*` desde cualquier otra IP → `403 Forbidden`.
- El resto → `plane-proxy:80` como antes.
- Caddy no enruta `/internal/*` a `notify-router`: esa ruta cae en `plane-proxy`.

**Rutas de `notify-router` (solo `GET`):**
- `GET /_ro/health`: comprueba que la key funciona; responde `{"ok": true, "workspace": "homelab"}`.
- `GET /_ro/workspaces/<ws>/issues/<IDENT>-<seq>/`: devuelve solo `id`, `project`, `sequence_id` y `name`.
- `GET /_ro/workspaces/<ws>/projects/<project_uuid>/issues/<issue_uuid>/comments/`: devuelve los comentarios.
- `<ws>` debe ser `homelab`; otro workspace responde `403`. `POST`, `PUT`, `PATCH`, `DELETE` y `HEAD` bajo `/_ro/` responden `405`.

**Revisión de seguridad aplicada al código que estaba en vivo:**
- Las rutas se validan con expresiones regulares ancladas; los UUID deben tener el formato 8-4-4-4-12. No se aceptan `/`, `.`, `%` ni `?` dentro de los segmentos, así que no hay path traversal hacia otras rutas de la API de Plane.
- `notify-router` ya no sigue redirecciones de Plane: `urllib` reenviaría `X-Api-Key` al destino de la redirección. Una redirección responde `502`.
- Los errores de Plane que no son `200` se devuelven como `{"error": "plane HTTP <código>"}`, sin reenviar el cuerpo de Plane ni el texto de la excepción.
- La key nunca aparece en respuestas ni en logs.

**Entrega automática de `PLANE_API_KEY`:**
- `PLANE_API_KEY` vive en Infisical `platform-infra`/`prod`. `/opt/devops-core/.env.notify-router` solo tiene el bootstrap de la identidad de maquina `notify-router` (`INFISICAL_CLIENT_ID`/`INFISICAL_CLIENT_SECRET`); el resto de secretos se leen de Infisical `platform-notifications/prod` en memoria. `init-and-up.sh` no lo genera ni lo lee desde Infisical.
- Para no copiar la key a mano, Jenkins la entrega en cada ejecución aprobada de `infra-scaffold` (etapa `Deliver Plane read-only key to notify-router`, en `homelab-pipelines`): lee `PLANE_API_KEY` con `withInfisical` (`platform-infra`/`prod`) y la envía con `POST http://notify-router:8085/internal/plane-key` por la red interna `devops`, autenticado con `TELEGRAM_WEBHOOK_SHARED_SECRET` (`platform-notifications`/`prod`) en el header `X-Webhook-Token`. El header va en un archivo de configuración de curl `0600`, no en la línea de comandos.
- `notify-router` guarda la key en `/var/lib/notify-router/plane_api_key` (`0600`, usuario `notify`) dentro del volumen `notify_router_state`, y la carga al arrancar. Así sobrevive a reinicios y recreaciones del contenedor.
- Si la entrega falla, `infra-scaffold` solo avisa y sigue; el proxy responde `503` hasta una entrega exitosa.
- Hasta la primera ejecución aprobada de `infra-scaffold` después de desplegar este cambio, `/_ro/health` responde `503` (`PLANE_API_KEY not configured on devops-core`). No hay paso manual.

**Broker de comentarios de CI-Fast en Plane:**

- `notify-router` expone `POST /plane-broker/v1/ci-alert/comment` (Caddy solo permite `remote_ip 10.11.11.82`; Jenkins llama directo a `http://notify-router:8085`). Requiere `Authorization: Bearer <token>`: `PLANE_BROKER_AGENT_TOKEN` solo acepta eventos `claimed`, `released` y `fix_released`; `PLANE_BROKER_CI_TOKEN` solo acepta `failed`, `updated` y `green`. Ambos viven en Infisical `platform-notifications/prod` y se cargan en memoria.
- El broker resuelve cada `plane_refs` a issue UUID/proyecto, publica el comentario en `/work-items/<uuid>/comments/` (fallback `/issues/`) y deduplica por `plane-broker:<event_id>` antes de publicarlo. Los comentarios empiezan con `[agent:<id>]` o `[ci-fast]`; este corte no cambia estados de Plane.
- `notify-router` también expone `POST /plane-broker/v1/tickets/ensure` y `POST /plane-broker/v1/tickets/start` para el ciclo de vida de tickets desde `devtools wt start`, solo con `PLANE_BROKER_AGENT_TOKEN` (`ci` recibe `403`). `ensure` valida `project_id` (UUID) e `identifier` del proyecto, resuelve `requested_ref` en el proyecto o crea un ticket nuevo (`work-items/`, fallback `issues/`) con título/descripción validados; un ticket existente en `started` se informa como en curso, y uno en `completed`/`cancelled` se reemplaza por un ticket nuevo. `start` transiciona un ticket no iniciado al estado del grupo `started` (`PATCH .../work-items/<uuid>/`, fallback `issues/`) y responde `busy` si ya está en `started`. `devtools` nunca recibe `PLANE_API_KEY`; si el ticket pedido no existe crea uno nuevo, y si ya está en curso solo avisa sin crear worktree ni ticket.
- `devtools` agrega `Plane-Ref: <ticket>` al merge commit y comenta claim/release/fix; `ci-fast` guarda ese `Plane-Ref` en la descripción del issue `ci::alert` y comenta fallo/actualización/verde. Si el alert viene de un commit sin `Plane-Ref`, no se comenta en Plane.

**Despliegue:**
```powershell
cd E:\homelab\homelab-infra
scp compose\devops-core\compose.yaml compose\devops-core\Caddyfile ops@100.83.196.69:/opt/devops-core/
scp -r compose\devops-core\notify-router ops@100.83.196.69:/opt/devops-core/
ssh ops@100.83.196.69 "cd /opt/devops-core && docker compose up -d --build notify-router && docker exec devops-caddy caddy reload --config /etc/caddy/Caddyfile --adapter caddyfile"
```
