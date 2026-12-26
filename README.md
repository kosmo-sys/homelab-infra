# homelab-infra

Infraestructura como código (OpenTofu, Docker Compose, scripts de bootstrap) del homelab CI/CD & GitOps en `Prodsys` y `Gamesys`.

## Guía paso a paso verificada

Todo lo ejecutado y comprobado en vivo se documenta en **[`bootstrap/README.md`](./bootstrap/README.md)**.

## Estado actual (Fase 0)

| Paso | Estado | Referencia |
| --- | --- | --- |
| 1. Red LAN RFC1918 (`10.11.11.0/24`) + pfSense DHCP desde `.100` | Listo | [`bootstrap/README.md`](./bootstrap/README.md) |
| 2. Preparación de hosts `Prodsys` y `Gamesys` (repos, VLAN 50, IOMMU, Tailscale) | Listo | [`bootstrap/proxmox-host-prep.sh`](./bootstrap/proxmox-host-prep.sh) |
| 3. Plantilla Debian 12 VM `9000` (Docker, Alloy, `fail2ban`, `sshd` endurecido) | Listo | [`bootstrap/packer-or-cloudinit/build-template-9000.sh`](./bootstrap/packer-or-cloudinit/build-template-9000.sh) |
| 4. Seed VMs `infisical` (`10.11.11.80`) y `devops-core` (`10.11.11.81`) con OpenTofu | Listo | [`bootstrap/seed-vms.tf`](./bootstrap/seed-vms.tf) |
| 5. Tailscale con *Key expiry* deshabilitado en los 4 servidores | Listo | [`bootstrap/README.md`](./bootstrap/README.md) |
| 6. Vault **Infisical** corriendo en `http://100.108.131.71:8080` | Listo | [`compose/infisical/`](./compose/infisical/) |
| 7. Control Plane **`devops-core`** (GitLab CE, Jenkins, Grafana, Loki) en `100.83.196.69` | Listo | [`compose/devops-core/`](./compose/devops-core/) |
| 8. Cloudflare Zero Trust (`F0-05`: API Token + política `Allow Humano` + 0 puertos abiertos) | Siguiente | Fase 0 cierre |

## Regla de secretos

Nunca se suben secretos a este repo (`.gitignore` bloquea `*.tfvars`, `*.tfstate*` y `.env`). Las llaves reales viven solo dentro de **Infisical** o en archivos `.env` locales dentro de cada VM (`chmod 600`).
