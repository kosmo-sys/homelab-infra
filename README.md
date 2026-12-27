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

### Fase 2 — `dev-agents` y CLI `devtools` (En progreso)

| Componente verificado | Estado | Referencia |
| --- | --- | --- |
| VM `dev-agents` (`Gamesys`, VMID `182`, `10.11.11.82`, 4 vCPU, 8 GB RAM, 80 GB disco, Docker, `cloudflared 2026.12.2`, firewall anti-cheat bloqueando `Prodsys`/`Gamesys`/pfSense/`VLAN 50`) | Listo | [`bootstrap/dev-agents.tf`](./bootstrap/dev-agents.tf) |
| Cloudflare Zero Trust SSH (`dev-agents` tunnel, CNAME `ssh-dev.kosmosys.work`, Service Token `dev-agents-coding-bot`, política `Allow Dev-Agents Bot`, Access App `SSH dev-agents` con `Allow Humano` + bot) | Listo | [`bootstrap/dev-agents.tf`](./bootstrap/dev-agents.tf) |
| Endurecimiento SSH 2 capas en `dev-agents` (`sshd` solo en `127.0.0.1:22`, `PermitRootLogin no`, `PasswordAuthentication no`, reglas inbound `:22` eliminadas de Proxmox Firewall, verificado `ssh dev-agents` OK y LAN `:22` bloqueado) | Listo | [`bootstrap/dev-agents.tf`](./bootstrap/dev-agents.tf) |
## Regla de secretos

Nunca se suben secretos a este repo (`.gitignore` bloquea `*.tfvars`, `*.tfstate*` y `.env`). Las llaves reales viven en **Infisical** (`https://infisical.kosmosys.work`, proyecto `platform-infra`) o en archivos `.env` locales dentro de cada VM (`chmod 600`).