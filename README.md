# homelab-infra

Infraestructura como código (OpenTofu, Docker Compose, scripts de bootstrap) del homelab CI/CD & GitOps en `Prodsys` y `Gamesys`.

## Guías verificadas

- **[`bootstrap/README.md`](./bootstrap/README.md)** — Preparación de red, hosts Proxmox, Plantilla VM `9000`, Seed VMs con OpenTofu y Tailscale.
- **[`compose/README.md`](./compose/README.md)** — Stacks Docker Compose (`infisical` y `devops-core`) y HTTPS privado por Tailscale con Caddy + Cloudflare DNS-01.

## Estado verificado en vivo

### Fase 0 — Base, Seed VMs y Acceso Privado

| Paso | Estado | Referencia |
| --- | --- | --- |
| 1. Red LAN RFC1918 (`10.11.11.0/24`) + pfSense DHCP desde `.100` | Listo | [`bootstrap/README.md`](./bootstrap/README.md) |
| 2. Preparación de hosts `Prodsys` y `Gamesys` (repos, VLAN 50, IOMMU, Tailscale) | Listo | [`bootstrap/proxmox-host-prep.sh`](./bootstrap/proxmox-host-prep.sh) |
| 3. Plantilla Debian 12 VM `9000` (Docker, Alloy, `fail2ban`, `sshd` endurecido) | Listo | [`bootstrap/packer-or-cloudinit/build-template-9000.sh`](./bootstrap/packer-or-cloudinit/build-template-9000.sh) |
| 4. Seed VMs `infisical` (`10.11.11.80`) y `devops-core` (`10.11.11.81`) con OpenTofu | Listo | [`bootstrap/seed-vms.tf`](./bootstrap/seed-vms.tf) |
| 5. Tailscale con *Key expiry* deshabilitado en los 4 servidores | Listo | [`bootstrap/README.md`](./bootstrap/README.md) |
| 6. Vault **Infisical** + Control Plane **`devops-core`** (GitLab, Jenkins, Plane, Grafana+Loki) con HTTPS real (`*.kosmosys.work`) | Listo | [`compose/README.md`](./compose/README.md) |
| 7. Proxmox Firewall solo-Tailscale en `infisical` y `devops-core` (LAN bloqueada, reglas puntuales para VLAN 50) | Listo | [`bootstrap/firewall.tf`](./bootstrap/firewall.tf) |
| 8. Cloudflare Zero Trust: política reutilizable `Allow Humano` por OpenTofu (`c47a0e53-c7e7-4a79-8d1c-8bdaae581eef`) | Listo | [`bootstrap/cloudflare-access.tf`](./bootstrap/cloudflare-access.tf) |

### Fase 1 — GitOps Automático (GitLab + Jenkins + Infisical)

| Componente verificado | Qué hace y por qué |
| --- | --- |
| **HTTP State Backend en GitLab** ([`bootstrap/backend.tf`](./bootstrap/backend.tf)) | Guarda el estado de OpenTofu (`bootstrap-seed-vms`) con bloqueo remoto en GitLab (`Project ID 1`), sin guardar `terraform.tfstate` en PCs locales. |
| **Infisical `platform-infra` + `jenkins-infra`** | Proyecto central de secretos (8 llaves) leído en memoria por Jenkins vía Universal Auth (Machine Identity con rol `Viewer`, sin archivos `.env` en disco). |
| **Imagen Jenkins personalizada** ([`compose/devops-core/Dockerfile.jenkins`](./compose/devops-core/Dockerfile.jenkins)) | Imagen `devops-core-jenkins:lts-jdk21` con OpenTofu `v1.13.13`, Infisical CLI `0.46.4` y `jq 1.7` + `extra_hosts` hacia `gitlab.kosmosys.work` (`100.83.196.69`). |
| **Pipelines centralizados (`homelab/homelab-pipelines`)** | Registrado en Jenkins como *Global Trusted Pipeline Library* (`gitlab-homelab-read`). Este repo (`homelab-infra`) no tiene `Jenkinsfile` (anti-cheat y cero duplicación). |
| **Job `homelab-infra-deploy` + Webhook automático** | Plugins **Generic Webhook Trigger** y **Lockable Resources** instalados. GitLab permite únicamente `jenkins.kosmosys.work, 100.83.196.69` en *Outbound requests* y dispara `tofu plan` automático en cada push a `master` con gate humano antes de `tofu apply`. |
| **Prod DMZ `VLAN 50` (`10.50.0.0/24`) en pfSense** | Red aislada en `igc1.50` (`10.50.0.1/24`) para futuras VMs de Producción. Permite solo Internet + 3 puertos internos (`10.11.11.80:8080` Infisical, `10.11.11.81:3100` Loki, `10.11.11.81:5050` GitLab Registry) y bloquea `10.0.0.0/8`. Verificado desde `Prodsys` (`0% loss`, `0.18 ms`). |
| **`notify-router` (alertas Telegram)** ([`compose/devops-core/notify-router/`](./compose/devops-core/notify-router/)) | Micro-contenedor interno (`http://notify-router:8085`, red `devops`, sin puertos expuestos) que enruta `/webhook/jenkins`, `/webhook/grafana` y `/webhook/plane` hacia Telegram. Secretos en Infisical (`platform-notifications`, leído en memoria por Jenkins vía `infisicalProjects`). |
| **Alertas Grafana -> Telegram** | Contact point `Telegram (notify-router)` configurado como política por defecto en Grafana (`http://notify-router:8085/webhook/grafana`) y verificado en vivo en móvil. |

### Fase 2 — `dev-agents` y CLI `devtools` (Lista)

| Componente verificado | Estado | Referencia |
| --- | --- | --- |
| VM `dev-agents` (`Gamesys`, VMID `182`, `10.11.11.82`, 4 vCPU, 4 GB RAM con ballooning (mínimo 2 GB) desde Build #32, 80 GB disco, Docker, `cloudflared 2026.12.2`, firewall anti-cheat bloqueando `Prodsys`/`Gamesys`/pfSense/`VLAN 50`) | Listo | [`bootstrap/dev-agents.tf`](./bootstrap/dev-agents.tf) |
| Cloudflare Zero Trust SSH (`dev-agents` tunnel, CNAME `ssh-dev.kosmosys.work`, Service Token `dev-agents-coding-bot`, política `Allow Dev-Agents Bot`, Access App `SSH dev-agents` con `Allow Humano` + bot) | Listo | [`bootstrap/dev-agents.tf`](./bootstrap/dev-agents.tf) |
| Endurecimiento SSH 2 capas en `dev-agents` (`sshd` solo en `127.0.0.1:22`, `PermitRootLogin no`, `PasswordAuthentication no`, reglas inbound `:22` eliminadas de Proxmox Firewall, verificado `ssh dev-agents` OK y LAN `:22` bloqueado) | Listo | [`bootstrap/dev-agents.tf`](./bootstrap/dev-agents.tf) |
| Proxmox Firewall en `devops-core` (VMID `181`): inbound TCP `:443` solo desde `10.11.11.82/32` (`dev-agents`), aplicado por Jenkins `homelab-infra-deploy` Build #24 (`0 added, 1 changed, 0 destroyed`). Verificado desde `dev-agents`: HTTPS `:443` responde en GitLab (`302`), Jenkins (`200`) y Plane (`200`) contra `10.11.11.81`; `:2222` y `:3100` siguen bloqueados (timeout) | Listo | [`bootstrap/firewall.tf`](./bootstrap/firewall.tf) |
| Resolución interna persistente en `dev-agents` (**paso obligatorio al recrear la VM**): `10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work` en `/etc/cloud/templates/hosts.debian.tmpl`, de modo que `cloud-init` (`manage_etc_hosts: True`) la conserva en `/etc/hosts` en cada regeneración. Verificado regenerando `/etc/hosts` con `cloud-init single --name update_etc_hosts`: la línea se mantuvo y `gitlab.kosmosys.work` respondió `HTTP/2 302` | Listo (persistente) | [`bootstrap/README.md`](./bootstrap/README.md) (sección 14) |
| `devtools` instalado en `dev-agents` con `curl \| sudo bash` desde el Generic Package Registry de `homelab/homelab-devtools` (repo Private, con `GITLAB_DEVTOOLS_READ_PACKAGE_TOKEN`): SHA-256 verificado, `/usr/local/bin/devtools` (`root:root`, `0755`), `/etc/devtools/config.yaml` (`root:root`, `0644`) | Listo | [`bootstrap/README.md`](./bootstrap/README.md) |
| Auto-update de `devtools` en `dev-agents`: `/etc/devtools/update.env` (`root:root`, `0600`; `cat` como `ops` da `Permission denied`) guarda el token de lectura, y `devtools-update.timer` (systemd, `enabled` + `active`) ejecuta `devtools update` como root cada hora. Instalado desde `latest` publicado por `devtools-release` Build #6 (`homelab-devtools` `bf13eba`). Verificado: el servicio terminó OK con `Already up to date (9e2dc6058c0f7cf38f1956c1f6269cd241929431e97562507330f41009fa02e4)` | Listo | [`bootstrap/README.md`](./bootstrap/README.md) |
| Versión consistente de `devtools`: `devtools-release` inyecta `0.1.<BUILD_NUMBER>` en el binario (`-ldflags`) y la verifica con `./dist/devtools -v` antes de publicar; la misma versión nombra el paquete en GitLab y aparece en Telegram. `devtools update` imprime `Already up to date: <version> (sha256: <sha256>)`. Verificado en `dev-agents` con `0.1.7` (Build #7, `homelab-devtools` `648b55f`, `homelab-pipelines` `ef0baa6`) | Listo | [`bootstrap/README.md`](./bootstrap/README.md) |
| Service Token `dev-agents-coding-bot` sincronizado a Infisical: OpenTofu (provider `infisical/infisical` `~> 0.20`, autenticado con el `INFISICAL_TOKEN` de corta duracion que Jenkins ya obtiene para `jenkins-infra`, Admin solo en `dev-agents-access`) escribe `CF_ACCESS_CLIENT_ID` y `CF_ACCESS_CLIENT_SECRET` en el proyecto `dev-agents-access` (`609153be-30a0-4ff4-a19e-541fe7ce1bd9`, env `prod`, carpeta `/`). Jenkins `homelab-infra-deploy` Build #29: `Plan: 2 to add, 0 to change, 0 to destroy`, aprobado por el operador, `Apply complete! Resources: 2 added` | Listo | [`bootstrap/dev-agents-ssh.tf`](./bootstrap/dev-agents-ssh.tf) |
| Login SSH del coding bot de punta a punta desde `devops-cloud-box` por `ssh-dev.kosmosys.work` (sin OTP y sin Tailscale): Cloudflare Access acepta el Service Token `dev-agents-coding-bot` (`CF_ACCESS_CLIENT_ID` / `CF_ACCESS_CLIENT_SECRET`, copiados desde Infisical `dev-agents-access`) y `sshd` acepta la llave [`bootstrap/bot_devops_id_ed25519.pub`](./bootstrap/bot_devops_id_ed25519.pub) (comentario `grok-bot-devops-cloud-box`), autorizada en `/home/ops/.ssh/authorized_keys` de `ops`. Verificado en modo no interactivo (`BatchMode=yes`): `hostname` → `dev-agents`, `id` → `uid=1000(ops)`, `devtools -v` → `devtools 0.1.7 (commit: 648b55f, built: 2026-12-27T05:45:21Z, go1.24.13, linux/amd64)`. **Paso obligatorio al recrear la VM:** volver a autorizar esa llave (no está en `initialization.user_account.keys` de OpenTofu, que no ignora cambios en `initialization`) | Listo | [`bootstrap/README.md`](./bootstrap/README.md) (sección 16) |

### Fase 3 — `qa-staging` (verificado en vivo, 2026-12-27 03:26 -03)

| Componente verificado | Estado | Referencia |
| --- | --- | --- |
| VM `qa-staging` (`Gamesys`, VMID `183`, `10.11.11.83/24`, 4 vCPU, 4 GB RAM con ballooning (mínimo 2 GB) desde Build #32, 80 GB disco, Debian 12 `bookworm`), creada por Jenkins `homelab-infra-deploy` Build #31 (`SUCCESS`). `cloud-init status: done` y Grafana Alloy `1.23.0-1` activo | Listo | [`bootstrap/qa-staging.tf`](./bootstrap/qa-staging.tf) |
| Acceso solo por LAN, con salto por `devops-core`: `ssh -J ops@100.83.196.69 ops@10.11.11.83` (Tailscale no está instalado) | Listo | [`bootstrap/README.md`](./bootstrap/README.md) (sección 17) |
| Docker `docker-ce 5:29.10.2` y `docker-compose-plugin 5.8.1`; `docker` y `containerd` `enabled` + `active`; `ops` en el grupo `docker` (`docker ps` verificado sin `sudo`) | Listo | [`bootstrap/README.md`](./bootstrap/README.md) (sección 17) |
| Firewall anti-cheat de Proxmox: desde `qa-staging` responden Infisical (`10.11.11.80:8080`, HTTP `200`), GitLab (`10.11.11.81:443`, HTTP `200` con SNI), Registry (`10.11.11.81:5050/v2/`, HTTP `401`), Loki (`10.11.11.81:3100/ready`, HTTP `200`) e internet (`deb.debian.org`, HTTP `200`); quedan bloqueados (timeout/DROP) `Gamesys` (`10.11.11.3:8006`), `Prodsys` (`10.11.11.19:8006`), pfSense (`10.11.11.1:443`) y la Prod DMZ (`10.50.0.1`). Desde `dev-agents` (`10.11.11.82`), SSH a `10.11.11.83:22` da timeout/DROP | Listo | [`bootstrap/qa-staging.tf`](./bootstrap/qa-staging.tf), [`bootstrap/firewall.tf`](./bootstrap/firewall.tf) |
| DNS de Tailscale en `devops-core` e `infisical` (verificado en vivo, 2026-12-27 03:46 -03) | `sudo tailscale set --accept-dns=false` en ambas. En `infisical` eso restauró el symlink de `/etc/resolv.conf`; en `devops-core` no, porque Tailscale usa el modo `openresolv`, y hubo que restaurar a mano el symlink a `/run/systemd/resolve/resolv.conf`. Luego `sudo systemctl restart docker` en ambas, porque los contenedores guardaban `ExtServers` con `100.100.100.100`. Quedó verificado: nameservers solo `1.1.1.1` y `9.9.9.9`, resolución de `github.com`, `jenkins.kosmosys.work`, `gitlab.kosmosys.work` y `registry-1.docker.io` en los hosts y dentro de `gitlab`, `jenkins`, `plane-api-1` e `infisical-backend`, y HTTP `200` en GitLab, Jenkins, Grafana, Plane e Infisical. **Paso obligatorio al crear o recrear estas VMs.** | Listo | [`bootstrap/README.md`](./bootstrap/README.md) (sección 18) |
| RAM de `dev-agents` (VMID `182`) y `qa-staging` (VMID `183`) reducida para evitar otro OOM en `Gamesys` (verificado en vivo, 2026-12-27 03:56 -03) | Jenkins `homelab-infra-deploy` Build #32 (`SUCCESS`, aprobado por el operador): `Plan: 0 to add, 2 to change, 0 to destroy`, `Apply complete! Resources: 0 added, 2 changed, 0 destroyed`. `memory.dedicated` `8192 -> 4096` y `memory.floating` `0 -> 2048` en ambas (commit `26ce522`). El apply reinició ambas VMs (apagado limpio y arranque a las 03:51 -03). `free -h` ya muestra `3.8Gi` de RAM total en las dos (el kernel vio `4193760K` al arrancar, es decir 4096 MB), sin quedar pendiente en `7.8Gi`. `virtio_balloon` cargado en ambas | Listo | [`bootstrap/README.md`](./bootstrap/README.md) (sección 19) |

### Zona horaria `America/Santiago` en las 3 capas (verificado en vivo, 2026-12-27)

| Capa | Qué se hizo | Estado |
| --- | --- | --- |
| VMs en vivo | `sudo timedatectl set-timezone America/Santiago` en `infisical`, `devops-core` y `dev-agents`. `timedatectl` reporta `America/Santiago` y `date` muestra `-03`. `/etc/timezone` seguía diciendo `Etc/UTC` en `infisical` y `dev-agents`, así que se corrigió a `America/Santiago` en ambas. | Listo |
| `qa-staging` (VM 183) | `timedatectl` reporta `America/Santiago (-03)` con NTP activo (verificado en vivo el 2026-12-27 03:26 -03, entrando por el salto `ssh -J ops@100.83.196.69 ops@10.11.11.83`). | Listo |
| Stacks Docker Compose | `TZ: America/Santiago` en `compose/infisical`, `compose/devops-core` (Jenkins además con `-Duser.timezone=America/Santiago`) y `compose/plane`. Las imágenes Alpine sin `tzdata` montan `/etc/localtime` y `/usr/share/zoneinfo` del host. Todos los contenedores en ejecución responden `date` con `-03`. Detalle en [`compose/README.md`](./compose/README.md). | Listo |
| Jenkins | `jenkins` se recreó con la zona nueva porque `homelab-infra-deploy` Build #31 ya estaba en `SUCCESS`. | Listo |
| Plantilla `9000` y VMs futuras | [`bootstrap/packer-or-cloudinit/build-template-9000.sh`](./bootstrap/packer-or-cloudinit/build-template-9000.sh) agrega `virt-customize --timezone America/Santiago`. La plantilla ya construida en Proxmox no se reconstruyó (no hay acceso SSH a los nodos), así que los clones actuales siguen naciendo en UTC hasta reconstruirla. Mientras tanto, fijar la zona con `timedatectl` al crear cada VM. El scaffold de proyectos nuevos (`ansible/playbooks/bootstrap-prod-app.yml`) fija `America/Santiago` en el primer paso del bootstrap. | Script listo; plantilla existente sin reconstruir |

## Regla de secretos

Nunca se suben secretos a este repo (`.gitignore` bloquea `*.tfvars`, `*.tfstate*` y `.env`). Las llaves reales viven en **Infisical** (`https://infisical.kosmosys.work`, proyecto `platform-infra`) o en archivos `.env` locales dentro de cada VM (`chmod 600`).
