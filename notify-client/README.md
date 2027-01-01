# notify-client GitOps definitions

One YAML file per client. Filename must match `client.name`.

| File | Registered client_id | Consumer |
| --- | --- | --- |
| `clients/plane-ntfy-client.yaml` | `plane-ntfy-client-f9dc7f833aa44df2a5a2cb50ed157e39` | Plane CE container (`http://notify-router:8085`) |
| `clients/devtools-ntfy-client.yaml` | `devtools-ntfy-client-c7813a7658d7480fbcf96e5385fed046` | devtools/dev-agents (`https://plane.kosmosys.work`) |

The IDs above are already registered in `notify-router`; provisioning with the same `client.name` is idempotent and returns the same ID.

The Plane client runs in the dedicated `notify-client` service of `compose/plane/compose.yaml` (`plane-notify-client`), with volume `plane_notify_client_plane` mounted at `/var/lib/notify-client`. The container fetches `/install.sh` from `http://notify-router:8085` at startup, provisions as root, then runs `notify_agent` as `notifier`. The `.env.notify-client` file next to the Plane compose supplies `NOTIFY_API_TOKEN` and is not committed.

## Deploy devtools client container on dev-agents

```powershell
scp -r notify-client ops@dev-agents:/opt/notify-client
```

On `dev-agents`, create `/opt/notify-client/.env.notify-client` (`chmod 600`) with `NOTIFY_API_TOKEN=...`, then:

```bash
cd /opt/notify-client
docker compose -f devtools-compose.yaml config --quiet
docker compose -f devtools-compose.yaml up -d --build
```

The devtools container also publishes a localhost-only notification API at `127.0.0.1:18085`:

- `GET /health` → `{"ok":true,"clients":["devtools-ntfy-client"]}`
- `POST /notify` → JSON `{message:{title,status,summary,fields,buttons}, response:{type:"none"|...}, callback_id, request_id}`; the client creates the interaction with its own identity/token.
- `POST /request` → same message plus `response:{type:"choice",options:[...]}` and `timeout_seconds`; the client blocks the HTTP call until the Telegram response arrives (or times out/cancels) and returns `{ok:true,response:{option_id:...}}`. Used by `devtools release --approve` and `devtools gc --approve`; the CLI stays waiting while the process runs, so killing it means no stale execution.

`devtools` calls this API automatically for release success/failure/blockers, ci claim, GC and MR creation. The host port is bound to `127.0.0.1` only; `devtools` never reads the token.

This uses its own container, `devtools-notify-client`, and its own volume `devtools_notify_client_devtools` at `/var/lib/notify-client`. It reaches `notify-router` through `https://plane.kosmosys.work` (host mapping `10.11.11.81` supplied by `extra_hosts`).

## Deploy into another consumer container

Mount/bake `/etc/notify-client/clients.d/` root-owned and `/var/lib/notify-client` as a persistent volume, then as root:

```bash
python3 -m notify_provision --config-dir /etc/notify-client/clients.d
```

This creates user `notifier`, locks YAML files `root:notifier 0640`, writes each client ID to `root:root 0444` under `/var/lib/notify-client/<client-name>/client-id`, and registers missing clients.

Run the service as `notifier`:

```bash
su -s /bin/sh notifier -c \
  'python3 -m notify_agent --config-dir /etc/notify-client/clients.d'
```

`NOTIFY_API_TOKEN` must be available to the root provisioning step and to the `notifier` service (vault/secret env). Edit action definitions only as root; agents must not be able to modify these YAML files.
