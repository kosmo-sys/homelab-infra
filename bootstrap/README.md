# Bootstrap Día 0 (`bootstrap/`)

Guía viva de los pasos **ya ejecutados y verificados** para preparar los nodos Proxmox (`Prodsys` y `Gamesys`) desde cero antes de que GitOps tome el control.

---

## 1. Preparar ambos nodos Proxmox (`F0-02`)

**Para qué sirve:** dejar `Prodsys` (`10.11.11.19`) y `Gamesys` (`10.11.11.3`) con repositorios gratuitos de Proxmox VE 9 (`trixie`), nombres `.local` (Avahi), VPN privada (Tailscale), soporte de **VLAN 50** e **Intel QuickSync (IOMMU/VFIO)** en `Prodsys`.

**Script reproducible:** [`proxmox-host-prep.sh`](proxmox-host-prep.sh)

```bash
# En Prodsys (incluye VLAN aware + IOMMU/VFIO):
./proxmox-host-prep.sh --role prodsys
tailscale up --ssh=false
reboot

# En Gamesys:
./proxmox-host-prep.sh --role gamesys
tailscale up --ssh=false
```

**Qué hace cada parte:**
- **Repositorios `no-subscription`**: desactiva los repos enterprise (evita el error `401 Unauthorized` en `apt`) y habilita el repo gratuito oficial de Proxmox VE 9.
- **Avahi (`avahi-daemon`)**: permite entrar por `prodsys.local:8006` y `gamesys.local:8006` en la LAN.
- **Tailscale (`--ssh=false`)**: conecta ambos nodos a tu red privada sin abrir puertos en el router ni habilitar Tailscale SSH sobre los hipervisores. *(En el panel de Tailscale, marcar **Disable key expiry** en ambos nodos.)*
- **`VLAN aware` (`Prodsys`)**: habilita `bridge-vlan-aware yes` (`2-4094`) en `vmbr0` para aislar Producción en VLAN 50. Se verifica con `bridge vlan show`.
- **IOMMU + VFIO (`Prodsys`)**: agrega `intel_iommu=on iommu=pt` en GRUB y carga `vfio_pci` para pasar la iGPU Intel Iris Xe a la VM `media`. Se verifica tras reiniciar con `cat /proc/cmdline && lsmod | grep vfio`.

---

## 2. Crear la Plantilla VM `9000` (`F0-03`)

**Para qué sirve:** construir una imagen base idéntica (*Golden Image*) de Debian 12 en `local-lvm` en ambos nodos para que OpenTofu clone cualquier VM nueva en segundos.

**Script reproducible:** [`packer-or-cloudinit/build-template-9000.sh`](packer-or-cloudinit/build-template-9000.sh)

```bash
# Ejecutar como root en Prodsys y en Gamesys:
chmod +x build-template-9000.sh
./build-template-9000.sh
```

**Qué incluye la plantilla:**
- **Debian 12 Cloud (`bookworm`)** + `qemu-guest-agent` + `cloud-guest-utils` (para que Proxmox lea IPs y redimensione discos en caliente).
- **Docker Engine + Compose plugin** y **Grafana Alloy** preinstalados y habilitados.
- **`sshd` endurecido + `fail2ban`**: sin root, sin contraseña, solo llave `ed25519`. Desde la sección 24 el script además escribe `/etc/fail2ban/jail.d/sshd-backend-systemd.local` (`backend = systemd` para la jail `sshd`), porque la imagen no tiene `/var/log/auth.log` y `fail2ban` no arrancaba. Deja listo `99-localhost-only.conf.disabled` (`ListenAddress 127.0.0.1`) para que Ansible lo active justo después de configurar `cloudflared` en Prod y `dev-agents`.
- **Zona horaria `America/Santiago`**: `virt-customize --timezone America/Santiago` y `/etc/timezone` con `America/Santiago`, para que toda VM clonada de la plantilla `9000` nazca en hora de Chile. La plantilla ya construida no incluye este paso hasta volver a ejecutar el script en cada nodo. Al revisar el script (sección 24) se vio que a la línea `--timezone America/Santiago` le faltaba el `\\` de continuación, así que `--run-command 'echo America/Santiago > /etc/timezone'` y `--truncate /etc/machine-id` no llegaban a `virt-customize`; ya está corregido en el repo.

---

## 3. Crear el API Token de OpenTofu en cada nodo (`F0-04`)

**Para qué sirve:** permitir que OpenTofu cree, redimensione y configure VMs en ambos nodos por API sin usar tu contraseña de `root`.

Ejecutar en la Shell de **`Prodsys`** y en la Shell de **`Gamesys`**:

```bash
pveum user add tofu@pve --comment "OpenTofu IaC automation"
pveum aclmod / -user tofu@pve -role Administrator
pveum user token add tofu@pve day0 --privsep 0
```

**Qué hace cada línea:**
- Crea un usuario dedicado `tofu@pve` para automatización.
- Le asigna el rol `Administrator` sobre el nodo (necesario para clonar plantillas, gestionar `cloud-init` y reglas de firewall).
- Genera el token `tofu@pve!day0` sin separación de privilegios (`privsep=0`).

**Salida verificada:**
```text
┌──────────────┬──────────────────────────────────────┐
│ key          │ value                                │
╞══════════════╪══════════════════════════════════════╡
│ full-tokenid │ tofu@pve!day0                        │
├──────────────┼──────────────────────────────────────┤
│ info         │ {"privsep":"0"}                      │
├──────────────┼──────────────────────────────────────┤
│ value        │ <TOKEN_UUID>                         │
└──────────────┴──────────────────────────────────────┘
```

> **Seguridad:** el `value` se muestra una sola vez. Guárdalo únicamente en `bootstrap/day0.tfvars` (ignorado por `.gitignore`); nunca se sube a Git.

---

## 4. Provisionar las 2 Seed VMs con OpenTofu (`seed-vms.tf`)

**Qué hace:** clona la Plantilla `9000` en ambos nodos para crear las dos máquinas base del homelab con IP fija, llave SSH (`ops`) y `qemu-guest-agent` activos:

| VM | Nodo | VMID | IP fija | Recursos | Rol |
| --- | --- | --- | --- | --- | --- |
| `infisical` | `Prodsys` | `180` | `10.11.11.80` | 2 vCPU · 2 GB RAM · 20 GB (`lvmthin`) | Vault centralizado de secretos |
| `devops-core` | `Gamesys` | `181` | `10.11.11.81` | 6 vCPU · 12 GB RAM · 140 GB (`lvmthin`) | GitLab CE, Jenkins, Plane CE, Grafana, Loki, `notify-router` |

**Para qué sirve:** dejar la infraestructura base 100% reproducible desde Git en ~1–2 minutos, usando IPs fuera del pool DHCP de pfSense (que parte en `.100`). Gracias a `lvmthin`, los discos ocupan solo ~`2.4 GB` reales al nacer.

### Comandos verificados (desde PowerShell en tu PC)

1. Instalar OpenTofu (si no está instalado) y abrir una terminal nueva:
   ```powershell
   winget install --id OpenTofu.Tofu -e
   ```
2. Copiar `bootstrap\day0.tfvars.example` a `bootstrap\day0.tfvars` (ignorado por Git) y pegar los dos tokens en formato `tofu@pve!day0=<UUID>`.
3. Inicializar, revisar el simulacro (`plan`) y aplicar (`apply`):
   ```powershell
   cd E:\homelab\homelab-infra\bootstrap
   tofu init
   tofu plan "-var-file=day0.tfvars"
   tofu apply "-var-file=day0.tfvars"
   ```
   > **Nota de PowerShell:** las comillas en `"-var-file=day0.tfvars"` son obligatorias porque si no PowerShell parte el argumento en el `=`.
4. Verificar acceso SSH sin contraseña y Docker listo en ambas VMs:
   ```powershell
   ssh ops@10.11.11.80 "hostname && docker --version && df -h /"
   ssh ops@10.11.11.81 "hostname && docker --version && df -h /"
   ```

> **Ciclo de vida de `day0`:** los tokens `tofu@pve!day0` y el archivo local `day0.tfvars` son desechables. Apenas `infisical` esté arriba (Fase 1), se reemplazan por un token dedicado guardado en Infisical y se revocan en Proxmox.

---

## 5. Conectar las Seed VMs a Tailscale y habilitar `docker` sin `sudo`

**Qué hace:** agrega el usuario `ops` al grupo `docker`, instala Tailscale y une cada VM a tu tailnet sin activar Tailscale SSH (`--ssh=false`, manteniendo solo tu `sshd` endurecido con llave `ed25519`).

**Para qué sirve:** administrar toda la infraestructura únicamente por tu red privada cifrada Tailscale (sin confiar en la LAN local).

### Comandos verificados (desde PowerShell en tu PC)

```powershell
# En infisical (10.11.11.80)
ssh -t ops@10.11.11.80 "sudo usermod -aG docker ops && curl -fsSL https://tailscale.com/install.sh | sudo sh && sudo tailscale up --ssh=false"

# En devops-core (10.11.11.81)
ssh -t ops@10.11.11.81 "sudo usermod -aG docker ops && curl -fsSL https://tailscale.com/install.sh | sudo sh && sudo tailscale up --ssh=false"
```

Luego en el panel de Tailscale, deshabilitar **Key expiry** en los 4 servidores (`prodsys`, `gamesys`, `infisical`, `devops-core`) para que no pierdan sesión a los 180 días:

| Máquina | IP LAN | IP Tailscale | Key expiry |
| --- | --- | --- | --- |
| `prodsys` | `10.11.11.19` | `100.70.23.90` | Deshabilitado |
| `gamesys` | `10.11.11.3` | `100.122.195.13` | Deshabilitado |
| `infisical` | `10.11.11.80` | `100.108.131.71` | Deshabilitado |
| `devops-core` | `10.11.11.81` | `100.83.196.69` | Deshabilitado |

---

## 6. Desplegar Infisical (Vault de secretos) en `100.108.131.71`

**Qué hace:** copia `compose/infisical/` a `/opt/infisical` en la VM `infisical`, genera las llaves criptográficas (`.env`, `chmod 600`) directamente dentro de la VM sin pasar por Git, y levanta 3 contenedores: `infisical-backend` (`:8080`), `postgres:16-alpine` y `redis:7-alpine`.

**Para qué sirve:** tener tu bóveda centralizada de secretos corriendo en `Prodsys` (aislada de `Gamesys`), accesible por Tailscale en `http://100.108.131.71:8080`.

### Comandos verificados (desde la raíz `E:\homelab\homelab-infra`)

```powershell
ssh ops@100.108.131.71 "sudo mkdir -p /opt/infisical && sudo chown ops:ops /opt/infisical"
scp compose\infisical\compose.yaml compose\infisical\init-and-up.sh ops@100.108.131.71:/opt/infisical/
ssh ops@100.108.131.71 "chmod +x /opt/infisical/init-and-up.sh && /opt/infisical/init-and-up.sh"
```

Verificación: los 3 contenedores muestran estado `Up` / `healthy` y `http://100.108.131.71:8080` carga la UI de Infisical.

---

## 7. Desplegar el Control Plane en `devops-core` (`100.83.196.69`)

**Qué hace:** levanta en `/opt/devops-core` los cuatro servicios base del Control Plane mediante Docker Compose:

| Servicio | Puerto Tailscale | Rol |
| --- | --- | --- |
| **GitLab CE** | `:80` (Web) · `:2222` (Git SSH) · `:5050` (Container Registry) | Repositorios GitOps, imágenes Docker, paquetes y estado de OpenTofu |
| **Jenkins** | `:8080` (Web) · `:50000` (Agentes) | Pipelines de CI/CD y aprobaciones manuales a Prod |
| **Grafana** | `:3000` (Web) | Dashboards de logs y alertas (Loki ya pre-conectado) |
| **Loki** | `:3100` (API) | Almacenamiento de logs con retención automática de 14 días (`336h`) |

**Para qué sirve:** tener tu plataforma completa de Git, CI/CD y observabilidad corriendo 100% auto-alojada en `Gamesys` y accesible por Tailscale.

### Comandos verificados (desde la raíz `E:\homelab\homelab-infra`)

```powershell
ssh ops@100.83.196.69 "sudo mkdir -p /opt/devops-core && sudo chown ops:ops /opt/devops-core"
scp compose\devops-core\compose.yaml compose\devops-core\loki-config.yml compose\devops-core\grafana-datasources.yml compose\devops-core\init-and-up.sh ops@100.83.196.69:/opt/devops-core/
ssh ops@100.83.196.69 "chmod +x /opt/devops-core/init-and-up.sh && /opt/devops-core/init-and-up.sh"
```

### Cómo obtener las contraseñas iniciales (sin guardarlas en Git)

```powershell
# Grafana (usuario: admin)
ssh ops@100.83.196.69 "grep GF_SECURITY_ADMIN_PASSWORD /opt/devops-core/.env"

# Jenkins (asistente inicial)
ssh ops@100.83.196.69 "docker exec jenkins cat /var/jenkins_home/secrets/initialAdminPassword"

# GitLab CE (usuario: root)
ssh ops@100.83.196.69 "docker exec gitlab grep 'Password:' /etc/gitlab/initial_root_password"
```

---

## 8. Migrar el estado de OpenTofu a GitLab (HTTP State Backend)

**Qué hace:** mueve el archivo de estado de OpenTofu (`terraform.tfstate`, donde OpenTofu anota qué VMs ya creó y sus IDs en Proxmox) desde el disco local de tu PC hacia el backend HTTP integrado de tu GitLab (`homelab/homelab-infra`, Project ID `1`, estado `bootstrap-seed-vms`), configurado en `bootstrap/backend.tf`.

**Para qué sirve:** que cualquier corrida futura de OpenTofu (desde tu PC o desde Jenkins) lea el mismo estado actualizado, con **cifrado en reposo**, **historial de versiones** y **bloqueo automático (lock)** para evitar que dos ejecuciones paralelas corrompan el estado. Infisical guarda las llaves (como el token de acceso), mientras que GitLab guarda el código y el estado vivo de OpenTofu.

### Requisitos previos (ejecutados en GitLab e Infisical)

1. Subir el repo local a GitLab (`ssh://git@gitlab/homelab/homelab-infra.git`, puerto `2222` en `~/.ssh/config`).
2. En GitLab (`homelab/homelab-infra` → **Settings → Access tokens**), crear el token de proyecto `opentofu-state` con rol **Maintainer** y scope **`api`**.
3. Guardar ese token en Infisical (**`platform-infra`** → **`Production`**) como **`GITLAB_TF_STATE_TOKEN`**.

### Comandos verificados

```powershell
cd E:\homelab\homelab-infra\bootstrap
$env:TF_HTTP_PASSWORD = "<valor de GITLAB_TF_STATE_TOKEN en Infisical>"
tofu init -migrate-state
# Responder "yes" cuando pregunte si copiar el estado local al nuevo backend
```

Verificación: `Successfully configured the backend "http"!` y el estado **`bootstrap-seed-vms`** aparece en GitLab bajo **Operate → Terraform states**.

---

## 9. Backup automático GitLab → GitHub (Push Mirror)

**Qué hace:** configura el repositorio `homelab/homelab-infra` en GitLab para que cada `git push` a GitLab se replique automáticamente a `https://github.com/kosmo-sys/homelab-infra.git`.

**Para qué sirve:** tener un respaldo externo automático de toda tu infraestructura como código en GitHub privado sin hacer doble `git push` manual.

### Configuración verificada

1. **GitHub** (**Settings → Developer settings → Personal access tokens → Fine-grained tokens**): token `gitlab-mirror-all` en `kosmo-sys`, **All repositories**, permiso **Contents: Read and write** (reutilizable para todos los proyectos futuros).
2. **Infisical** (`platform-infra` → `Production`): guardado como **`GITHUB_MIRROR_TOKEN`**.
3. **GitLab** (`homelab/homelab-infra` → **Settings → Repository → Mirroring repositories**): Push mirror a `https://github.com/kosmo-sys/homelab-infra.git` con usuario `kosmo-sys` y `GITHUB_MIRROR_TOKEN`.

---

## 10. Tokens definitivos de Proxmox en Infisical y limpieza de Día 0

**Qué hace:** reemplaza los tokens temporales `tofu@pve!day0` (que estaban en el archivo local `day0.tfvars`) por tokens definitivos `tofu@pve!jenkins` guardados exclusivamente en Infisical, y elimina `day0.tfvars` y los restos locales de `terraform.tfstate`.

**Para qué sirve:** no dejar credenciales de Proxmox ni archivos de estado en tu PC; toda ejecución futura de OpenTofu lee los tokens desde Infisical en memoria y el estado desde GitLab.

### Comandos verificados

1. En la Shell de **Prodsys** y en la Shell de **Gamesys**:
   ```bash
   pveum user token add tofu@pve jenkins --privsep=0
   ```
2. En Infisical (`platform-infra` → `Production`): guardar **`PROXMOX_PRODSYS_TOKEN`** y **`PROXMOX_GAMESYS_TOKEN`** con formato `tofu@pve!jenkins=<value>`.
3. Verificar con OpenTofu en memoria (sin archivo `.tfvars`):
   ```powershell
   cd E:\homelab\homelab-infra\bootstrap
   $env:TF_HTTP_PASSWORD     = "<GITLAB_TF_STATE_TOKEN>"
   $env:TF_VAR_prodsys_token = "<PROXMOX_PRODSYS_TOKEN>"
   $env:TF_VAR_gamesys_token = "<PROXMOX_GAMESYS_TOKEN>"
   tofu plan   # Resultado: No changes. Your infrastructure matches the configuration.
   ```
4. Revocar `day0` en **Prodsys** y **Gamesys** y borrar los archivos locales de Día 0:
   ```bash
   pveum user token remove tofu@pve day0
   ```
   ```powershell
   Remove-Item E:\homelab\homelab-infra\bootstrap\day0.tfvars, E:\homelab\homelab-infra\bootstrap\terraform.tfstate, E:\homelab\homelab-infra\bootstrap\terraform.tfstate.backup -ErrorAction SilentlyContinue
   ```

---

## 11. Proxmox Firewall — Acceso administrativo solo por Tailscale

**Qué hace:** cambia los endpoints de Proxmox en `bootstrap/seed-vms.tf` a sus IPs Tailscale (`100.70.23.90` y `100.122.195.13`), activa `firewall = true` en la NIC de `infisical` y `devops-core`, y aplica `bootstrap/firewall.tf` vía OpenTofu.

**Para qué sirve:** impedir cualquier acceso desde la LAN local (`10.11.11.0/24`) hacia `infisical` y `devops-core` a nivel de hipervisor (antes de que los paquetes toquen Docker), manteniendo acceso admin exclusivo por Tailscale y dejando abiertas únicamente las rutas puntuales desde Prod DMZ (`VLAN 50`, `10.50.0.0/24`):
- **`infisical` (`180`)**: UDP `41641` (Tailscale WireGuard) + TCP `8080` solo desde `10.50.0.0/24` (Infisical Agent).
- **`devops-core` (`181`)**: UDP `41641` (Tailscale WireGuard) + TCP `3100` (Loki), TCP `5050` (GitLab Registry) y TCP `443` (GitLab HTTPS / auth realm del Registry) solo desde `10.50.0.0/24`. Regla manual compañera en pfSense (`PROD_DMZ`): permitir `TCP 10.50.0.0/24 -> 10.11.11.81:443` (descripción `"PROD VMs registry de GitLab"`), ubicada justo encima de `"Block LAN & pfSense UI"`.
- **Proxmox hosts (`Prodsys` y `Gamesys`)**: reglas de cluster permitiendo `tailscale0` y UDP `41641`. Otras VMs sin `firewall = true` en su NIC no se ven afectadas.

### Comandos verificados

```powershell
cd E:\homelab\homelab-infra\bootstrap
tofu plan
tofu apply   # 8 added, 2 changed, 0 destroyed
```

### Verificación en vivo

- **Tailscale SSH**: `ssh ops@100.108.131.71 hostname` (`infisical`) y `ssh ops@100.83.196.69 hostname` (`devops-core`) → OK.
- **Tailscale HTTPS**: `infisical.kosmosys.work` (`200`), `gitlab.kosmosys.work` (`302`), `plane.kosmosys.work` (`200`) → OK.
- **LAN SSH**: `ssh ops@10.11.11.80` y `ssh ops@10.11.11.81` → `Connection timed out` (bloqueado).

---

## 12. VM `dev-agents` y SSH Zero Trust de 2 capas (`ssh-dev.kosmosys.work`)

**Qué hace:** aprovisiona la VM compartida `dev-agents` (`Gamesys`, VMID `182`, `10.11.11.82`, 4 vCPU, 4 GB RAM con ballooning (mínimo 2 GB) desde Build #32, 80 GB disco) fuera de Tailscale, expone su SSH únicamente vía **Cloudflare Tunnel (`dev-agents`) + Cloudflare Access (`ssh-dev.kosmosys.work`)**, y cierra todo acceso SSH directo por LAN/Tailscale.

**Para qué sirve:** aislar el workspace donde trabajan agentes de código (ejecutan `npm install`, builds y tests arbitrarios) del plano administrativo (`Prodsys`, `Gamesys`, pfSense UI, `infisical`, `devops-core`) y de Prod DMZ (`VLAN 50`). Permite desconectar bots de Tailscale sin perder acceso controlado a `dev-agents`.

### Pasos verificados en vivo

1. **Recursos OpenTofu vía Jenkins (`homelab-infra-deploy`)**:
   - `bootstrap/dev-agents.tf`: VM `182` (`10.11.11.82`) + Proxmox Firewall con drops salientes anti-cheat hacia `10.11.11.19` (`Prodsys`), `10.11.11.3` (`Gamesys`), `10.11.11.1:22,80,443` (pfSense) y `10.50.0.0/24` (`VLAN 50`).
   - `bootstrap/dev-agents-ssh.tf`: Cloudflare Tunnel `dev-agents` (`ssh-dev.kosmosys.work` → `ssh://127.0.0.1:22`), CNAME proxied `ssh-dev.kosmosys.work`, Service Token `dev-agents-coding-bot`, política `Allow Dev-Agents Bot` (`non_identity`) y Access App `SSH dev-agents` (`Allow Humano` OTP + `Allow Dev-Agents Bot`).
   - Permiso requerido en `homelab-tofu-token` (Cloudflare): **Account → Access: Service Tokens → Edit**.
2. **Instalar `cloudflared` en `dev-agents` y registrar el túnel**:
   ```bash
   sudo mkdir -p --mode=0755 /usr/share/keyrings
   curl -fsSL https://pkg.cloudflare.com/cloudflare-public-v2.gpg | sudo tee /usr/share/keyrings/cloudflare-public-v2.gpg >/dev/null
   echo 'deb [signed-by=/usr/share/keyrings/cloudflare-public-v2.gpg] https://pkg.cloudflare.com/cloudflared any main' | sudo tee /etc/apt/sources.list.d/cloudflared.list >/dev/null
   sudo apt-get update -qq && sudo apt-get install -y -qq cloudflared
   sudo cloudflared service install <TUNNEL_TOKEN_DE_dev-agents>
   ```
3. **Configurar cliente SSH en Windows (`C:\Users\Unk\.ssh\config`)**:
   ```sshconfig
   Host dev-agents
       HostName ssh-dev.kosmosys.work
       User ops
       ProxyCommand "C:\Program Files (x86)\cloudflared\cloudflared.exe" access ssh --hostname %h
   ```
4. **Endurecer `sshd` a solo loopback (`127.0.0.1:22`) y eliminar reglas inbound `:22`**:
   ```bash
   sudo tee /etc/ssh/sshd_config.d/99-zero-trust-only.conf >/dev/null << 'EOF'
   ListenAddress 127.0.0.1
   PermitRootLogin no
   PasswordAuthentication no
   KbdInteractiveAuthentication no
   PubkeyAuthentication yes
   EOF
   sudo sshd -t && sudo systemctl restart ssh
   ```
   Luego se eliminaron las reglas inbound TCP `:22` de `bootstrap/dev-agents.tf` y se aplicó vía Jenkins.

### Verificación en vivo

- `sudo ss -tlnp | grep :22` en `dev-agents` → únicamente `127.0.0.1:22`.
- `ssh dev-agents` desde Windows → login por email OTP (`Allow Humano`) y acceso a `ops@dev-agents` OK.
- `ssh ops@10.11.11.82` (LAN directa) → `Connection timed out` (bloqueado por Proxmox Firewall + `sshd` en loopback).

---

## 13. HTTPS `:443` desde `dev-agents` hacia `devops-core` e instalación de `devtools`

**Qué hace:** agrega en `bootstrap/firewall.tf` una regla inbound TCP `:443` en `devops-core` (VMID `181`) con origen `10.11.11.82/32` (`dev-agents`), resuelve los nombres `*.kosmosys.work` del Control Plane en `dev-agents` hacia `10.11.11.81`, e instala `devtools` desde el Generic Package Registry de GitLab.

**Para qué sirve:** que `dev-agents` llegue solo por HTTPS (`:443`) a GitLab, Jenkins y Plane en `devops-core`, sin entrar a Tailscale, y que el binario `devtools` salga del pipeline `devtools-release` de Jenkins.

### Pasos verificados en vivo

1. **Regla de firewall vía Jenkins** (`homelab-infra-deploy` Build #24, commit `7c85d80`, aprobado en Telegram): `0 added, 1 changed, 0 destroyed`.
2. **Resolución local en `dev-agents`** (cambio manual en `/etc/hosts`):
   ```text
   10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work
   ```
   Ojo: `cloud-init` (`manage_etc_hosts: True`) reescribe `/etc/hosts` al reiniciar, así que esta línea manual no sobrevive a un reinicio. La forma persistente, contenida dentro de la VM, es el **paso obligatorio** de la sección 14 (`/etc/cloud/templates/hosts.debian.tmpl`).
3. **Instalar `devtools`** en `dev-agents` (el repo `homelab/homelab-devtools` es Private, por eso se usa `GITLAB_DEVTOOLS_READ_PACKAGE_TOKEN`):
   ```bash
   read -rsp "GITLAB_DEVTOOLS_READ_PACKAGE_TOKEN: " GITLAB_TOKEN && echo && \
   curl -fsSL --header "PRIVATE-TOKEN: $GITLAB_TOKEN" \
     "https://gitlab.kosmosys.work/api/v4/projects/homelab%2Fhomelab-devtools/packages/generic/devtools/latest/install.sh" \
   | sudo GITLAB_TOKEN="$GITLAB_TOKEN" bash && unset GITLAB_TOKEN
   ```

### Verificación en vivo

- Desde `dev-agents`, HTTPS `:443` contra `10.11.11.81`: `gitlab.kosmosys.work` (`302`), `jenkins.kosmosys.work` (`200`), `plane.kosmosys.work` (`200`), con TLS Let's Encrypt válido.
- Desde `dev-agents`, `:2222` y `:3100` en `devops-core` → timeout (bloqueados).
- Instalación: `Checksum OK: 0b87585eb08752ccdb6c7f23873995de4c914124174a17b1beaa9fb049cdb9d4`, `Installing /usr/local/bin/devtools (root:root 0755)...`, `Creating starter /etc/devtools/config.yaml (root:root 0644)...`.

### Auto-update horario de `devtools` (verificado en vivo)

Desde `homelab-devtools` `bf13eba` (`devtools-release` Build #6, **SUCCESS**, publicó `0.1.6` y `latest`; SHA-256 del binario `9e2dc6058c0f7cf38f1956c1f6269cd241929431e97562507330f41009fa02e4`):

- `install.sh` guarda `GITLAB_TOKEN` en `/etc/devtools/update.env` (`root:root`, `0600`) e instala y habilita `devtools-update.service` + `devtools-update.timer` (`root:root`, `0644`).
- `devtools-update.timer` ejecuta `/usr/local/bin/devtools update` como root 5 minutos después del arranque y luego cada hora (hasta 5 minutos de retraso aleatorio, `Persistent=true`).
- `devtools update` lee el token desde `/etc/devtools/update.env` y, si el binario instalado ya coincide con `SHA256SUMS`, imprime `Already up to date (<sha256>)` sin volver a descargarlo.

Reinstalación en `dev-agents` desde `latest`, reutilizando `/etc/devtools/update.env` sin mostrar el token:

```bash
sudo bash -c 'set -euo pipefail; set -a; source /etc/devtools/update.env; set +a; curl -fsSL --header "PRIVATE-TOKEN: $GITLAB_TOKEN" "https://gitlab.kosmosys.work/api/v4/projects/homelab%2Fhomelab-devtools/packages/generic/devtools/latest/install.sh" | bash'
```

Resultado en `dev-agents`:

- `Checksum OK: 9e2dc6058c0f7cf38f1956c1f6269cd241929431e97562507330f41009fa02e4`, `Saved read token to /etc/devtools/update.env (root:root 0600)`, `Enabled devtools-update.timer (hourly, runs 'devtools update' as root).`
- `systemctl is-enabled devtools-update.timer` → `enabled`; `systemctl is-active devtools-update.timer` → `active`.
- `sudo systemctl start devtools-update.service` → `Result=success`; el journal muestra `devtools[...]: Already up to date (9e2dc6058c0f7cf38f1956c1f6269cd241929431e97562507330f41009fa02e4)` y `Finished devtools-update.service`.
- `ls -l`: `/usr/local/bin/devtools` `-rwxr-xr-x root root`, `/etc/devtools/config.yaml` `-rw-r--r-- root root`, `/etc/devtools/update.env` `-rw------- root root`, unidades del timer `-rw-r--r-- root root`.
- Como `ops` (sin root): `cat /etc/devtools/update.env` → `cat: /etc/devtools/update.env: Permission denied`.

### Versión consistente de `devtools` (verificado en vivo)

Hasta `devtools-release` Build #6, el pipeline compilaba con `-ldflags="-s -w"` sin inyectar la versión, así que `devtools -v` mostraba `devtools 0.1.0-dev (commit: none, built: unknown, ...)` aunque GitLab y Telegram anunciaban `0.1.6`.

Desde `homelab-pipelines` `ef0baa6` y `homelab-devtools` `648b55f` (`devtools-release` Build #7, **SUCCESS**, publicó `0.1.7` y `latest`; SHA-256 del binario `e0552b7b636cb67195c179a63a8df2b02c759f694a46e68440ca9ff671fd4c75`):

- El pipeline define la versión una sola vez (`DEVTOOLS_VERSION=0.1.<BUILD_NUMBER>`) y la usa para inyectar `internal/version.Version`, `Commit` y `BuildDate` con `-ldflags`, para nombrar el paquete en el GitLab Package Registry (`0.1.<BUILD_NUMBER>` y `latest`) y para el mensaje de Telegram.
- Antes de publicar, el pipeline ejecuta `./dist/devtools -v` y falla si la versión embebida no coincide con `DEVTOOLS_VERSION`. Build #7 registró `Version embebida: devtools 0.1.7 (commit: 648b55f, built: 2026-12-27T05:45:21Z, go1.24.13, linux/amd64)` y `OK: version embebida coincide con 0.1.7`.
- Si el binario instalado ya está al día, `devtools update` ahora imprime primero la versión y después el checksum: `Already up to date: <version> (sha256: <sha256>)`.

Verificado en `dev-agents`:

```text
$ devtools -v
devtools 0.1.7 (commit: 648b55f, built: 2026-12-27T05:45:21Z, go1.24.13, linux/amd64)
$ sudo devtools update
Already up to date: 0.1.7 (sha256: e0552b7b636cb67195c179a63a8df2b02c759f694a46e68440ca9ff671fd4c75)
```

---

## 14. Paso obligatorio al recrear `dev-agents`: resolución interna persistente en `/etc/cloud/templates/hosts.debian.tmpl`

**Qué hace:** agrega la línea `10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work` a la plantilla `/etc/cloud/templates/hosts.debian.tmpl` de `dev-agents`, que es el archivo desde el cual `cloud-init` regenera `/etc/hosts`.

**Por qué es obligatorio:** `dev-agents` está fuera de Tailscale y su `/etc/resolv.conf` usa DNS públicos (`1.1.1.1`, `9.9.9.9`), que no conocen los nombres internos `gitlab.kosmosys.work`, `jenkins.kosmosys.work` y `plane.kosmosys.work`. Esos nombres deben resolver a `10.11.11.81` (`devops-core`). Como la imagen usa `manage_etc_hosts: True`, `cloud-init` reescribe `/etc/hosts` desde la plantilla en cada arranque y borra cualquier línea agregada a mano en `/etc/hosts`. Al poner la línea en la plantilla, `cloud-init` la vuelve a escribir en cada regeneración, todo queda contenido dentro de la VM (sin depender de pfSense ni de `/etc/hosts`) y `cloud-init` sigue gestionando normalmente el hostname.

**Si se recrea la VM `dev-agents` (VMID `182`), este paso debe repetirse** después de crear la VM y antes de instalar o actualizar `devtools`, que descarga desde `gitlab.kosmosys.work`.

### Pasos (verificados en vivo)

1. **Agregar la línea a la plantilla** (idempotente: no la duplica si ya existe):
   ```bash
   LINE='10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work'
   grep -qxF "$LINE" /etc/cloud/templates/hosts.debian.tmpl || echo "$LINE" | sudo tee -a /etc/cloud/templates/hosts.debian.tmpl
   ```
2. **Regenerar `/etc/hosts` con `cloud-init`** (simula lo que pasa en cada arranque, sin reiniciar la VM):
   ```bash
   sudo cloud-init single --name update_etc_hosts --frequency always
   ```
3. **Verificar** que la línea quedó en `/etc/hosts` y que los nombres resuelven a `10.11.11.81`:
   ```bash
   grep -c '10.11.11.81' /etc/cloud/templates/hosts.debian.tmpl /etc/hosts
   getent hosts gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work
   curl -sI https://gitlab.kosmosys.work | head -n 1
   ```

### Verificación en vivo (2026-12-27)

- Antes del cambio, `/etc/cloud/templates/hosts.debian.tmpl` no contenía la línea; `/etc/hosts` sí la tenía, agregada a mano.
- Después del paso 1, `tail -n 1 /etc/cloud/templates/hosts.debian.tmpl` → `10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work`.
- `sudo cloud-init single --name update_etc_hosts --frequency always` → `Cloud-init v. 22.4.2 running 'single' ...`; `/etc/hosts` regenerado conserva `10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work` (el único cambio respecto del archivo anterior fue una línea en blanco duplicada). Se ejecutó una segunda vez con el mismo resultado.
- `grep -c '10.11.11.81'` → `/etc/cloud/templates/hosts.debian.tmpl:1` y `/etc/hosts:1` (sin duplicados).
- `getent hosts` → `10.11.11.81` para `gitlab.kosmosys.work`, `jenkins.kosmosys.work` y `plane.kosmosys.work`.
- `curl -sI https://gitlab.kosmosys.work` → `HTTP/2 302`.

## 15. Service Token de `dev-agents` sincronizado a Infisical (`dev-agents-access`)

**Que hace:** OpenTofu copia `client_id` y `client_secret` del Service Token `dev-agents-coding-bot` (`cloudflare_zero_trust_access_service_token.dev_agents_bot`) a Infisical como `CF_ACCESS_CLIENT_ID` y `CF_ACCESS_CLIENT_SECRET`, en el proyecto `dev-agents-access` (`609153be-30a0-4ff4-a19e-541fe7ce1bd9`), entorno `prod`, carpeta `/`.

**Para que sirve:** Infisical queda como fuente de verdad de esas credenciales (antes solo existian como outputs sensibles en el state remoto de GitLab). El operador las copia una sola vez desde Infisical al almacen local de cada coding bot, que luego entra por `ssh-dev.kosmosys.work` sin Tailscale.

**Configuracion (GitOps):**
- `bootstrap/seed-vms.tf`: provider `infisical` (`source = "infisical/infisical"`, `version = "~> 0.20"`; Jenkins instalo `v0.20.37`).
- `bootstrap/dev-agents-ssh.tf`: `provider "infisical"` con `host = "https://infisical.kosmosys.work"` y los recursos `infisical_secret.dev_agents_bot_client_id` / `infisical_secret.dev_agents_bot_client_secret`.
- Autenticacion sin secretos nuevos: `withInfisical` deja en memoria el token de corta duracion de `jenkins-infra` en `INFISICAL_TOKEN`, y el provider lo usa automaticamente (Machine Identity Token Auth). `jenkins-infra` es `Admin` solo en `dev-agents-access` y sigue como `Viewer` en `platform-infra` y `platform-notifications`.
- `homelab-pipelines` `vars/infisicalProjects.groovy` (`7b2a0cd`): mapa `dev-agents-access` -> `609153be-30a0-4ff4-a19e-541fe7ce1bd9`.

**Al rotar el Service Token:** basta con que `homelab-infra-deploy` vuelva a aplicar; los dos secretos en `dev-agents-access` se actualizan solos.

### Verificacion en vivo (2026-12-27)
- Jenkins `homelab-infra-deploy` Build #29 (`homelab-infra` `62d4e43`): `Plan: 2 to add, 0 to change, 0 to destroy.`, aprobado por el operador en la puerta de aprobacion, `Apply complete! Resources: 2 added, 0 changed, 0 destroyed.`
- Los valores aparecen como `(sensitive value)` en el log; ningun secreto se imprimio.

## 16. Paso obligatorio al recrear `dev-agents`: llave SSH del coding bot (`grok-bot-devops-cloud-box`)

**Qué hace:** autoriza en `dev-agents` la llave pública SSH de `devops-cloud-box` (el computador desde el que trabaja el coding bot), con el comentario `grok-bot-devops-cloud-box` para identificarla, y la deja versionada en [`bootstrap/bot_devops_id_ed25519.pub`](./bot_devops_id_ed25519.pub):

```text
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA7KN1c0v30stauR6t31AgDi4GMNPELAk76ZusqPoHDL grok-bot-devops-cloud-box
```

Huella: `256 SHA256:Q6uAt3pEpuhtyHAWbMo6tpkIRjoTarTtKkeQALI6gMU grok-bot-devops-cloud-box (ED25519)`.

**Por qué es obligatorio:** el SSH del bot tiene 2 capas. La capa 1 (Cloudflare Access) la pasa el Service Token `dev-agents-coding-bot`; la capa 2 (`sshd`, solo llave pública) exige que esta llave esté en `/home/ops/.ssh/authorized_keys`. `cloud-init` solo instala `bootstrap/ops_id_ed25519.pub` (`unk@notesys-w`), así que al recrear la VM la llave del bot se pierde y hay que volver a agregarla.

**Por qué no está en OpenTofu:** `bootstrap/dev-agents.tf` declara `keys = [local.ssh_public_key]` dentro de `initialization` y **no** tiene `lifecycle { ignore_changes = [initialization] }`. Agregar ahí `trimspace(file("${path.module}/bot_devops_id_ed25519.pub"))` generaría un diff sobre la VM `dev-agents` existente. Por eso la llave se versiona como archivo y se autoriza como paso manual documentado. Si en el futuro se agrega `ignore_changes` sobre `initialization`, se puede incorporar a `keys` para que las recreaciones la instalen solas.

**Si se recrea la VM `dev-agents` (VMID `182`), este paso debe repetirse**, junto con el de la sección 14.

### Pasos (verificados en vivo)

1. **Agregar la llave versionada a `authorized_keys`** (idempotente: si la llave ya está, no la duplica). Entrar a la VM desde una sesión que ya tenga acceso (`ssh dev-agents` desde Windows) y ejecutar ahí:

   ```bash
   KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA7KN1c0v30stauR6t31AgDi4GMNPELAk76ZusqPoHDL grok-bot-devops-cloud-box'
   grep -qF AAAAC3NzaC1lZDI1NTE5AAAAIA7KN1c0v30stauR6t31AgDi4GMNPELAk76ZusqPoHDL /home/ops/.ssh/authorized_keys || echo "$KEY" >> /home/ops/.ssh/authorized_keys
   chmod 600 /home/ops/.ssh/authorized_keys
   cat /home/ops/.ssh/authorized_keys
   ```

2. **Probar el login completo del bot** desde `devops-cloud-box`, sin OTP y sin Tailscale, usando `CF_ACCESS_CLIENT_ID` y `CF_ACCESS_CLIENT_SECRET` del almacén local del bot (nunca imprimirlos):

   ```bash
   ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15 \
     -o ProxyCommand="/home/box/.local/bin/cloudflared access ssh --hostname %h --service-token-id $CF_ACCESS_CLIENT_ID --service-token-secret $CF_ACCESS_CLIENT_SECRET" \
     ops@ssh-dev.kosmosys.work "hostname && id && devtools -v"
   ```

### Verificación en vivo (2026-12-27)

- `/home/ops/.ssh/authorized_keys` en `dev-agents` (`ops:ops`, `600`; directorio `/home/ops/.ssh` `ops:ops`, `700`):

  ```text
  256 SHA256:PTceGTLUlDw8Ko9sDY/FFXh3W+Bca6RWwBAHrflwk7E unk@notesys-w (ED25519)
  256 SHA256:Q6uAt3pEpuhtyHAWbMo6tpkIRjoTarTtKkeQALI6gMU grok-bot-devops-cloud-box (ED25519)
  ```

  La llave del bot aparece una sola vez.
- Antes de autorizar la llave, la capa 1 ya pasaba con el Service Token pero `sshd` respondía `Permission denied (publickey)` (la capa 2 rechazaba al bot).
- Después de autorizarla, el comando del paso 2 desde `devops-cloud-box` terminó con código `0`:

  ```text
  dev-agents
  uid=1000(ops) gid=1000(ops) groups=1000(ops),4(adm),20(dialout),24(cdrom),25(floppy),27(sudo),29(audio),30(dip),44(video),46(plugdev)
  devtools 0.1.7 (commit: 648b55f, built: 2026-12-27T05:45:21Z, go1.24.13, linux/amd64)
  ```

- Con esto queda verificado de punta a punta el SSH Zero Trust del coding bot y se cierra la **Fase 2**.

---

## 17. VM `qa-staging` (VMID `183`) y firewall anti-cheat

**Para qué sirve:** entorno de QA en `Gamesys`, definido en [`qa-staging.tf`](qa-staging.tf) con reglas puntuales en [`firewall.tf`](firewall.tf), aislado de los hipervisores, de pfSense y de la Prod DMZ.

### Verificación en vivo (2026-12-27 03:26 -03)

- **VM:** `qa-staging`, VMID `183`, `10.11.11.83/24`, nodo `Gamesys`, 4 vCPU, 8 GB RAM, 80 GB disco, Debian 12 `bookworm`. Provisionada por Jenkins `homelab-infra-deploy` Build #31 (`SUCCESS`).
- **Acceso:** solo por LAN, con salto por `devops-core`: `ssh -J ops@100.83.196.69 ops@10.11.11.83`. Tailscale no está instalado.
- **Base:** `cloud-init status: done`, Grafana Alloy `1.23.0-1` activo, `timedatectl` en `America/Santiago (-03)` con NTP activo.
- **Docker:** `docker-ce 5:29.10.2` y `docker-compose-plugin 5.8.1`; `docker` y `containerd` `enabled` + `active`; `ops` en el grupo `docker` (`docker ps` verificado sin `sudo`).

**Firewall anti-cheat (Proxmox):**

| Desde | Destino | Resultado |
| --- | --- | --- |
| `qa-staging` | Infisical `10.11.11.80:8080` | Permitido (HTTP `200`) |
| `qa-staging` | GitLab `10.11.11.81:443` | Permitido (HTTP `200`, con SNI) |
| `qa-staging` | Registry `10.11.11.81:5050/v2/` | Permitido (HTTP `401`) |
| `qa-staging` | Loki `10.11.11.81:3100/ready` | Permitido (HTTP `200`) |
| `qa-staging` | Internet `deb.debian.org` | Permitido (HTTP `200`) |
| `qa-staging` | `Gamesys` `10.11.11.3:8006` | Bloqueado (timeout/DROP) |
| `qa-staging` | `Prodsys` `10.11.11.19:8006` | Bloqueado (timeout/DROP) |
| `qa-staging` | pfSense `10.11.11.1:443` | Bloqueado (timeout/DROP) |
| `qa-staging` | Prod DMZ `10.50.0.1` | Bloqueado (timeout/DROP) |
| `dev-agents` (`10.11.11.82`) | SSH `10.11.11.83:22` | Bloqueado (timeout/DROP) |
---

## 18. Paso obligatorio al crear o recrear `devops-core` e `infisical`: DNS de Tailscale desactivado

**Qué hace:** deja `sudo tailscale set --accept-dns=false` como paso obligatorio después de unir `devops-core` o `infisical` a Tailscale, y también después de recrear cualquiera de las dos VMs.

**Por qué es obligatorio:** con `--accept-dns=true` (el valor por defecto), Tailscale reemplaza `/etc/resolv.conf` por `100.100.100.100`. En esta tailnet, MagicDNS no tiene resolvers upstream, así que ese servidor responde `SERVFAIL` para todo lo que no sea `ts.net` (`github.com`, Docker Hub, los mirrors de GitLab y los webhooks hacia Jenkins). Docker copia esos servidores a `ExtServers` cuando arranca cada contenedor, así que los contenedores siguen fallando aunque el host ya esté corregido, hasta reiniciar Docker.

### Qué pasó y qué se verificó en vivo (2026-12-27 03:46 -03)

- **`infisical`:** `sudo tailscale set --accept-dns=false` bastó. Tailscale restauró solo el symlink `/etc/resolv.conf` → `/run/systemd/resolve/resolv.conf` (`CorpDNS: false`).
- **`devops-core`:** el mismo comando dejó `CorpDNS: false`, pero **no** restauró `/etc/resolv.conf`. El archivo siguió siendo el generado por Tailscale (`nameserver 100.100.100.100`) y el host siguió sin resolver. En el arranque, `tailscaled` registró `dns: using "openresolv" mode` porque `/usr/sbin/resolvconf` es un enlace a `resolvectl`, y además `resolvconf -i` falló. El respaldo `/etc/resolv.pre-tailscale-backup.conf` seguía apuntando a `/run/systemd/resolve/resolv.conf`. Se restauró a mano:

```bash
sudo rm -f /etc/resolv.conf
sudo ln -s /run/systemd/resolve/resolv.conf /etc/resolv.conf
sudo systemctl restart systemd-resolved
```

- **Contenedores:** después de corregir el host, `gitlab`, `jenkins`, `grafana`, `plane-api-1` e `infisical-backend` seguían con `# ExtServers: [host(100.100.100.100) host(fd7a:115c:a1e0::53)]` y no resolvían nombres externos. `sudo systemctl restart docker` en cada VM los recreó con `# ExtServers: [host(1.1.1.1) host(9.9.9.9)]`. Todos los contenedores tienen `restart: unless-stopped` y volvieron solos.

### Comprobación obligatoria después del cambio

```bash
ls -la /etc/resolv.conf    # debe ser symlink a /run/systemd/resolve/resolv.conf
grep '^nameserver' /etc/resolv.conf   # solo 1.1.1.1 y 9.9.9.9, sin 100.100.100.100
getent hosts github.com jenkins.kosmosys.work gitlab.kosmosys.work registry-1.docker.io
sudo docker exec gitlab cat /etc/resolv.conf   # ExtServers debe ser 1.1.1.1 y 9.9.9.9
```

Si `/etc/resolv.conf` sigue siendo un archivo normal generado por Tailscale, restaurar el symlink como arriba y volver a comprobar. Si los contenedores siguen mostrando `100.100.100.100` en `ExtServers`, reiniciar Docker con `sudo systemctl restart docker` y esperar a que `gitlab` quede `healthy`.

| Comprobación | `devops-core` | `infisical` |
| --- | --- | --- |
| `/etc/resolv.conf` | symlink a `/run/systemd/resolve/resolv.conf` | symlink a `/run/systemd/resolve/resolv.conf` |
| nameservers | `1.1.1.1`, `9.9.9.9` | `1.1.1.1`, `9.9.9.9` |
| `getent` en el host: `github.com`, `jenkins.kosmosys.work`, `gitlab.kosmosys.work`, `registry-1.docker.io` | OK | OK |
| Dentro de contenedores | `gitlab` resolvió `github.com` y `jenkins.kosmosys.work`; `jenkins` resolvió `gitlab.kosmosys.work`, `registry-1.docker.io` y `github.com`; `plane-api-1` resolvió `github.com` | `infisical-backend` resolvió `github.com` |
| `ExtServers` | `gitlab`, `jenkins`, `grafana` y `plane-api-1`: `1.1.1.1` y `9.9.9.9` | `infisical-backend` e `infisical-caddy`: `1.1.1.1` y `9.9.9.9` |
| Servicios | `gitlab` `healthy`; HTTPS `200` en GitLab, Jenkins, Grafana y Plane; los 19 contenedores arriba | `/api/status` y `/` HTTP `200`; los 4 contenedores arriba, `infisical-db` e `infisical-redis` `healthy` |

## 19. RAM de `dev-agents` y `qa-staging` a 4 GB con ballooning (Build #32)

**Qué hace:** baja la RAM de `dev-agents` (VMID `182`) y `qa-staging` (VMID `183`) en `Gamesys` de `8192` a `4096` MB y activa ballooning con mínimo `2048` MB (`memory { dedicated = 4096, floating = 2048 }` en [`dev-agents.tf`](dev-agents.tf) y [`qa-staging.tf`](qa-staging.tf), commit `26ce522`).

**Por qué:** al levantar `qa-staging` con 8 GB, `Gamesys` se quedó sin RAM junto a `devops-core` (12 GB), `dev-agents` (8 GB) y las demás VMs encendidas, y el kernel mató `devops-core` por OOM. Con 4 GB cada una, y ballooning para ceder RAM cuando no la usan, las tres VMs del pipeline caben con margen.

**Verificado en vivo (2026-12-27 03:56 -03):**

- Jenkins `homelab-infra-deploy` Build #32: `SUCCESS`. Plan `0 to add, 2 to change, 0 to destroy`; `Apply complete! Resources: 0 added, 2 changed, 0 destroyed` (03:52 -03).
- El apply reinició ambas VMs: apagado limpio y arranque a las 03:51 -03. No hizo falta un reinicio manual posterior.
- Al arrancar, el kernel de ambas vio `Memory: 3125784K/4193760K available`, es decir 4096 MB.
- `free -h` en `dev-agents`: `Mem: 3.8Gi` total (`480Mi` usados). En `qa-staging`: `Mem: 3.8Gi` total (`444Mi` usados). Ninguna sigue en `7.8Gi`.
- Justo después del arranque el total visible bajó temporalmente a `3.3Gi` y fue subiendo hasta `3.8Gi` en pocos minutos, por el balloon (`virtio_balloon` cargado en ambas).
- Tras el reinicio, `docker`, `cloudflared`, `devtools-update.timer` y `alloy` quedaron `active` en `dev-agents`, y `docker` y `alloy` `active` en `qa-staging`.

## 20. Paso obligatorio al recrear `qa-staging`: llave SSH de deploy de Jenkins (`jenkins-deploy-qa`)

**Qué hace:** autoriza en `qa-staging` (`ops@10.11.11.83`) la llave pública dedicada con la que Jenkins despliega a QA, versionada en [`bootstrap/jenkins_deploy_qa_id_ed25519.pub`](./jenkins_deploy_qa_id_ed25519.pub), y deja las host keys de la VM en Infisical para que Jenkins verifique el host con `StrictHostKeyChecking=yes`.

```text
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFMF6KdnHUORhoQ+q07AeOaiHzHpuJzTykZVluz34sW9 jenkins-deploy-qa
```

Huella: `256 SHA256:ZCxmwjVUameY6d7iphJIh5z/4dnoCbpIbwFDj9Kv4cU jenkins-deploy-qa (ED25519)`.

**Dónde vive la llave privada:** solo en Infisical, proyecto `platform-infra` (`5ff0ccde-6f0b-43c0-9eb5-58083a2e703f`), entorno `prod`. No se guarda en las credenciales de Jenkins ni en este repo.

| Secreto en Infisical (`platform-infra` / `prod`) | Contenido |
| --- | --- |
| `QA_DEPLOY_SSH_PRIVATE_KEY` | Llave privada ed25519 `jenkins-deploy-qa` |
| `QA_DEPLOY_SSH_KNOWN_HOSTS` | Host keys ED25519, ECDSA y RSA de `10.11.11.83` |

**Por qué es obligatorio:** `cloud-init` solo instala `bootstrap/ops_id_ed25519.pub` (`unk@notesys-w`). Al recrear la VM se pierde la llave `jenkins-deploy-qa` y se regeneran las host keys de `sshd`, así que hay que volver a autorizar la llave pública y actualizar `QA_DEPLOY_SSH_KNOWN_HOSTS`; si no, `deploy-qa` falla con `Permission denied (publickey)` o con `Host key verification failed`.

**Por qué no está en OpenTofu:** `bootstrap/qa-staging.tf` declara `keys = [local.ssh_public_key]` dentro de `initialization` y **no** tiene `lifecycle { ignore_changes = [initialization] }`. Agregar ahí la llave de deploy generaría un diff sobre la VM `qa-staging` existente. Por eso la llave se versiona como archivo y se autoriza como paso manual documentado.

**Si se recrea la VM `qa-staging` (VMID `183`), este paso debe repetirse.**

### Pasos

1. **Volver a autorizar la llave versionada** (idempotente: si la llave ya está, no la duplica). Entrar a la VM con salto por `devops-core` (`ssh -J ops@100.83.196.69 ops@10.11.11.83`) y ejecutar ahí:

   ```bash
   KEY='ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFMF6KdnHUORhoQ+q07AeOaiHzHpuJzTykZVluz34sW9 jenkins-deploy-qa'
   grep -qF AAAAC3NzaC1lZDI1NTE5AAAAIFMF6KdnHUORhoQ+q07AeOaiHzHpuJzTykZVluz34sW9 /home/ops/.ssh/authorized_keys || echo "$KEY" >> /home/ops/.ssh/authorized_keys
   chmod 600 /home/ops/.ssh/authorized_keys
   ssh-keygen -lf /home/ops/.ssh/authorized_keys
   ```

   Debe aparecer `SHA256:ZCxmwjVUameY6d7iphJIh5z/4dnoCbpIbwFDj9Kv4cU jenkins-deploy-qa` junto a `unk@notesys-w`.

2. **Actualizar `QA_DEPLOY_SSH_KNOWN_HOSTS`** en Infisical (`platform-infra` / `prod`) con las host keys nuevas. Desde `devops-core`, obtenerlas y comparar sus huellas con las que muestra la propia VM (`sudo ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`, y lo mismo para `ecdsa` y `rsa`):

   ```bash
   ssh-keyscan -t ed25519,ecdsa,rsa 10.11.11.83
   ```

3. **Probar desde el contenedor `jenkins`**, leyendo ambos secretos desde Infisical con la identidad `jenkins-infra` (sin guardarlos en las credenciales de Jenkins ni imprimirlos), y conectar con:

   ```bash
   ssh -i <llave> -o IdentitiesOnly=yes -o UserKnownHostsFile=<known_hosts> -o StrictHostKeyChecking=yes -o BatchMode=yes ops@10.11.11.83 "hostname && docker --version"
   ```

### Verificación en vivo (2026-12-27 03:58 -03)

- La llave pública `jenkins-deploy-qa` quedó autorizada en `/home/ops/.ssh/authorized_keys` de `ops@qa-staging` (`ops:ops`, `600`), junto a `unk@notesys-w`.
- `QA_DEPLOY_SSH_PRIVATE_KEY` y `QA_DEPLOY_SSH_KNOWN_HOSTS` quedaron guardados en Infisical `platform-infra` / `prod`.
- Desde dentro del contenedor `jenkins`, leyendo ambos secretos desde Infisical con `jenkins-infra`, el comando del paso 3 terminó con código `0`:

  ```text
  qa-staging
  Docker version 29.10.2
  ```

- Los archivos temporales de la llave en `notesys-w` (`C:\Users\Unk\.ssh\jenkins_deploy_qa_tmp*`) se borraron; la llave pública quedó versionada solo en `bootstrap/jenkins_deploy_qa_id_ed25519.pub`.

## 21. TLS del Container Registry (`gitlab.kosmosys.work:5050`) y resolución LAN en `qa-staging` (verificado en vivo, 2026-12-27 04:36 -03)

**Credenciales del registry:** el Group Access Token `jenkins-registry` del grupo `homelab` (rol `Developer`, scopes `read_registry` + `write_registry`) lo creó el operador y lo guardó en Infisical `platform-infra` (`5ff0ccde-6f0b-43c0-9eb5-58083a2e703f`), entorno `prod`, como `GITLAB_REGISTRY_USER` y `GITLAB_REGISTRY_TOKEN`. Jenkins los lee con la identidad `jenkins-infra` desde `deploy-qa` y `promote-prod`.

**TLS en Caddy:** el puerto `5050` del host pasó de `gitlab` a `devops-caddy`, que termina TLS con Let's Encrypt (DNS-01 Cloudflare) y reenvía a `gitlab:5050`. `jenkins-docker` recibió `extra_hosts: "gitlab.kosmosys.work:10.11.11.81"` para no resolver el nombre al contenedor `gitlab` (HTTP plano). Detalle en [`compose/README.md`](../compose/README.md), sección 6.

**Resolución LAN en `qa-staging` (paso obligatorio al recrear la VM):** `qa-staging` no tiene Tailscale y resolvía `gitlab.kosmosys.work` a `100.83.196.69` (IP Tailscale de `devops-core`), por lo que `:5050` daba timeout. Se agregó `10.11.11.81 gitlab.kosmosys.work` igual que en `dev-agents` (sección 14). Entrar con `ssh -J ops@100.83.196.69 ops@10.11.11.83` y ejecutar:

```bash
LINE='10.11.11.81 gitlab.kosmosys.work'
grep -qxF "$LINE" /etc/cloud/templates/hosts.debian.tmpl || echo "$LINE" | sudo tee -a /etc/cloud/templates/hosts.debian.tmpl
sudo cloud-init single --name update_etc_hosts --frequency always
grep -qxF "$LINE" /etc/hosts || echo "$LINE" | sudo tee -a /etc/hosts
getent hosts gitlab.kosmosys.work
curl -sSI https://gitlab.kosmosys.work:5050/v2/ | head -n 1
```

**Si se recrea la VM `qa-staging` (VMID `183`), este paso debe repetirse**, junto con la sección 20.

### Verificación en vivo (2026-12-27 04:36 -03)

- Antes: `getent hosts gitlab.kosmosys.work` en `qa-staging` → `100.83.196.69`, y `curl` a `:5050` → timeout.
- Después: la línea aparece una sola vez en `/etc/cloud/templates/hosts.debian.tmpl` y en `/etc/hosts`; `getent hosts gitlab.kosmosys.work` → `10.11.11.81`.
- `curl -sSI https://gitlab.kosmosys.work:5050/v2/` → `HTTP/2 401`, `ssl_verify_result=0`, certificado Let's Encrypt `CN = gitlab.kosmosys.work`. `https://gitlab.kosmosys.work/users/sign_in` → `200`.
- Mismo `401` con TLS válido desde `devops-core`, `jenkins` y `jenkins-docker`.
- `docker login gitlab.kosmosys.work:5050` desde `jenkins` y `qa-staging` **no** se verificó en vivo todavía.
## 22. Auditoría de cambios manuales no documentados (solo lectura, 2026-12-27 13:05 -03)

**Qué se hizo:** se comparó el estado en vivo de `infisical`, `devops-core`, `dev-agents` y `qa-staging` (archivos en `/opt`, `/etc/hosts`, plantilla de cloud-init, `resolv.conf`, Tailscale, systemd, cron, usuarios, grupos, sudoers, `sshd`, `authorized_keys`, `/usr/local/bin`, `/etc/devtools`), además de los jobs de Jenkins, la configuración de GitLab y los proyectos e identidades de Infisical, contra estos repos. No se modificó nada en las VMs.

**Coincide con el repo o ya estaba documentado:**

- Los archivos de `/opt/infisical`, `/opt/devops-core` (incluido `notify-router/`) y `/opt/plane` tienen el mismo SHA-256 que los blobs de `compose/` en `master`.
- `CorpDNS: false` en `infisical` y `devops-core`, y `/etc/resolv.conf` es el symlink a `/run/systemd/resolve/resolv.conf` con `1.1.1.1` y `9.9.9.9` (sección 18).
- `10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work` en `dev-agents` y `10.11.11.81 gitlab.kosmosys.work` en `qa-staging`, en `/etc/hosts` y en `/etc/cloud/templates/hosts.debian.tmpl` (secciones 14 y 21).
- `registry_external_url 'http://10.11.11.81:5050'` no está en `/etc/gitlab/gitlab.rb` (ese archivo solo tiene comentarios): llega por `GITLAB_OMNIBUS_CONFIG` de [`compose/devops-core/compose.yaml`](../compose/devops-core/compose.yaml), así que ya está en GitOps.
- `devbot` (uid `1001`), `devtools-broker`, `devtools-scaffold-broker.socket`/`.service`, `devtools-update.timer` y `/etc/devtools` en `dev-agents` coinciden con lo documentado. `devtools -v` → `0.1.11` (commit `08cefe7`).
- Jenkins: los seis jobs, sus triggers, parámetros, plugins, credenciales (`infisical-client-id`, `infisical-client-secret`, `gitlab-homelab-read`) y la librería global `homelab-pipelines` coinciden con [`homelab-pipelines/docs/jenkins-jobs.md`](https://gitlab.kosmosys.work/homelab/homelab-pipelines/-/blob/master/docs/jenkins-jobs.md). No hay JCasC ni `init.groovy.d`.
- GitLab: allowlist de outbound requests `["jenkins.kosmosys.work", "100.83.196.69"]`, `allow_local_requests_from_web_hooks_and_services=false`, webhooks id 1 (`homelab-infra`) e id 2 (`homelab-devtools`) con filtro `master` y header `token`, grupo `homelab` privado.
- Infisical: proyectos `platform-infra`, `platform-notifications` y `dev-agents-access` (más los proyectos por defecto *Certificate Manager*, *Privileged Access Manager* y *Secret Scanning*), y una sola identidad de máquina, `jenkins-infra`: `viewer` en `platform-infra` y `platform-notifications`, `admin` en `dev-agents-access`.
- OpenTofu: `homelab-infra-deploy` Build #36 (`b52c1e7`, 12:39 -03) terminó con `No changes. Your infrastructure matches the configuration.`

**Encontrado sin documentar (no se cambió nada en vivo):**

1. **Llave SSH adicional en `devops-core`.** `/home/ops/.ssh/authorized_keys` de `devops-core` tiene, además de `unk@notesys-w`, una llave ed25519 con comentario `u0_a195@localhost` (huella `SHA256:IZQo2G+/JdinI0gRWzkwayCFgLiZauIJ8xfj1ve1rNM`). El historial de `ops` muestra que se agregó a mano con `echo 'ssh-ed25519 ... u0_a195@localhost' >> .ssh/authorized_keys`. El comentario `u0_a195` es el típico de Termux en Android, pero no está confirmado de qué equipo es. No aparece en `infisical`, `dev-agents` ni `qa-staging`. `devops-core` solo acepta SSH por Tailscale (firewall de Proxmox), así que esa llave da acceso a `ops` (con `sudo` sin contraseña) desde la tailnet. **Confirmado después:** Mal indicó que es su llave de Android. Se copió a `qa-staging` y `dev-agents` y quedó versionada (sección 24.1). **Al recrear `devops-core`:** cloud-init solo inyecta `ops_id_ed25519.pub`, así que esta llave habría que volver a agregarla si se quiere conservar.
2. **Push mirror de `homelab/homelab-pipelines` a GitHub.** GitLab tiene un push mirror activo de `homelab/homelab-pipelines` hacia `https://github.com/kosmo-sys/homelab-pipelines.git`, con *solo ramas protegidas* activado y última sincronización correcta el 2026-12-27 12:50 -03. La sección 9 solo documenta el mirror de `homelab-infra`. `homelab-devtools` no tiene mirror. Para recrearlo: **GitLab → `homelab/homelab-pipelines` → Settings → Repository → Mirroring repositories**, push mirror a `https://github.com/kosmo-sys/homelab-pipelines.git`, usuario `kosmo-sys`, contraseña `GITHUB_MIRROR_TOKEN` (Infisical `platform-infra`/`prod`), marcando *Only mirror protected branches*.
3. **`/etc/timezone` de `qa-staging` dice `Etc/UTC`.** `/etc/localtime` apunta a `America/Santiago` y `timedatectl` reporta `America/Santiago`, así que la hora es correcta; solo el archivo `/etc/timezone` quedó con el valor de la plantilla (fecha 2026-12-17). En `infisical`, `devops-core` y `dev-agents` ese archivo sí dice `America/Santiago`. Para alinearlo sin cambiar la zona efectiva: `echo America/Santiago | sudo tee /etc/timezone`. No se ejecutó en esta auditoría. **Corregido después** (sección 24.3).
4. **`fail2ban` está caído en las cuatro VMs.** `systemctl is-active fail2ban` → `failed` en `infisical`, `devops-core`, `dev-agents` y `qa-staging`. El error es `Have not found any log file for sshd jail`: la jail `sshd` de `/etc/fail2ban/jail.d/defaults-debian.conf` busca `/var/log/auth.log`, que no existe porque estas VMs registran en el journal. Viene así desde la plantilla `9000`, no es un cambio manual. La protección real de SSH sigue siendo solo llave pública, sin contraseña y sin root. Corregirlo (por ejemplo `backend = systemd` en `/etc/fail2ban/jail.local`) cambiaría el comportamiento en vivo, así que queda propuesto y no aplicado. **Corregido después** en las cuatro VMs (sección 24.2).
5. **`ops` no está en el grupo `docker` en `dev-agents`.** `getent group docker` → `docker:x:993:` y `docker ps` como `ops` da *permission denied*; `ops` usa Docker con `sudo`. La fila de OpenCode del [README raíz](../README.md) ya lo registra ("grupo sin miembros"). No afecta a `devbot`, que no debe usar Docker.
6. **Archivos temporales en `devops-core`.** En `/tmp`: `dev29_jwt` (`ops:ops`, `0600`, 477 bytes, 11:32; no se leyó su contenido, el nombre sugiere un token temporal), copias `ci-fast.config.xml`, `deploy-qa.config.xml` y `promote-prod.config.xml` (11:28), `dev25-*-compose*.yaml`, `gwt.jpi`, `gwt/`, `gwtjar/`, `gwt-javap.txt`, `rx/` y `NumTest.java`/`RxTest2.java`. En `/home/ops` hay un archivo vacío llamado `{{.Destination}}{{println}}{{end}}` (03:33), creado por un `docker inspect` mal citado. `/tmp` se borra al reiniciar. Los respaldos de jobs en `/var/jenkins_home/backups/jobs/` sí están documentados. **Limpiado después** (sección 24.4).

**No verificado:** la configuración de las VMs en Proxmox (memoria, ballooning, firewall) no se leyó directo porque no hay acceso SSH a los nodos ni token de API fuera de Infisical/Jenkins; se usó como evidencia el último `tofu plan` (Build #36, sin cambios). Los nombres de los secretos dentro de Infisical no se pueden listar sin descifrarlos; solo se revisaron proyectos, entornos e identidades.



## 23. DNS comodín de las apps QA (`*.qa.kosmosys.work`)

**Qué hace:** [`qa-dns.tf`](./qa-dns.tf) declara en Cloudflare el registro `*.qa.kosmosys.work A 10.11.11.83`, sin proxy (`proxied = false`) y con TTL 300. Cada app desplegada por `deploy-qa` queda en `http://<slug>.qa.kosmosys.work/`, detrás del proxy Caddy de `qa-staging` (contenedor `qa-caddy`, puerto 80), que crea y configura `homelab-pipelines/scripts/remote-deploy.sh` en cada deploy QA. El detalle del proxy está en el README de `homelab-pipelines`.

**Por qué así:** `dev-agents` y `qa-staging` resuelven con DNS públicos (`1.1.1.1`, `9.9.9.9`), y `/etc/hosts` no admite comodines, así que no sirve el mapeo por VM usado para `gitlab.kosmosys.work`. `notesys-w` también termina resolviendo por DNS públicos. Sin proxy de Cloudflare porque `10.11.11.83` es una IP privada de la LAN.

**Firewall:** no cambia. El puerto 80 de `qa-staging` sigue permitido solo desde `dev-agents` (`10.11.11.82`) y Tailscale (`100.64.0.0/10`).

**Verificado en vivo (27-dic-2026, ~13:04 UTC-3), antes del apply:** `caddy-smoke.qa.kosmosys.work` no resolvía en `dev-agents` ni en `notesys-w`. Con una app temporal detrás del proxy, desde `dev-agents` `curl -H "Host: caddy-smoke.qa.kosmosys.work" http://10.11.11.83/` y `curl --resolve caddy-smoke.qa.kosmosys.work:80:10.11.11.83 http://caddy-smoke.qa.kosmosys.work/` devolvieron `200`. Desde `notesys-w` (LAN `10.11.11.101`) el puerto 80 de `qa-staging` no conecta: su IP de LAN no está permitida y `qa-staging` no está en Tailscale. La app temporal y el proxy de prueba se borraron después.

## 24. Mantenimiento aprobado: llaves SSH de Android, `fail2ban`, `/etc/timezone` de `qa-staging` y limpieza de `devops-core` (verificado en vivo, 2026-12-27 13:22 -03)

Mal confirmó que la llave `u0_a195@localhost` es su llave de Android y aprobó corregir los puntos 1, 3, 4 y 6 de la sección 22. No se modificaron los archivos `.tf` ni los nodos Proxmox.

### 24.1 Llaves SSH de Android y Windows

**Llave pública de Android**, versionada en [`bootstrap/mal_android_id_ed25519.pub`](./mal_android_id_ed25519.pub):

```text
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILJF6RAc3+JTG3xS82GnFOc2M4aJDlWpQ4Cile79Q7cC u0_a195@localhost
```

Huella: `256 SHA256:IZQo2G+/JdinI0gRWzkwayCFgLiZauIJ8xfj1ve1rNM u0_a195@localhost (ED25519)`. La llave de Windows `unk@notesys-w` (`SHA256:PTceGTLUlDw8Ko9sDY/FFXh3W+Bca6RWwBAHrflwk7E`) es la que cloud-init instala desde [`bootstrap/ops_id_ed25519.pub`](./ops_id_ed25519.pub).

**Qué se hizo:** se agregó la llave de Android, de forma idempotente y sin quitar ninguna llave existente, a:

- `ops@qa-staging` y `ops@dev-agents`.
- `devbot@dev-agents`, para que `ssh dev` funcione desde el notebook y desde Android.

Posteriormente (2026-12-27 14:00 -03, con aprobación de Mal) también se agregó `u0_a195@localhost` (`SHA256:IZQo2G+/JdinI0gRWzkwayCFgLiZauIJ8xfj1ve1rNM`) a `/home/ops/.ssh/authorized_keys` en `infisical` (verificado: `authorized_keys` `0600` `ops`, `.ssh` `0700` `ops`, ambas llaves `unk@notesys-w` y `u0_a195@localhost` presentes).

**Verificado en vivo (2026-12-27 13:22 -03)** con `ssh-keygen -lf`:

| Usuario | Llaves autorizadas |
| --- | --- |
| `ops@devops-core` | `unk@notesys-w`, `u0_a195@localhost` (sin cambios) |
| `ops@infisical` | `unk@notesys-w`, `u0_a195@localhost` (agregada y verificada el 2026-12-27 14:00 -03) |
| `ops@dev-agents` | `unk@notesys-w`, `grok-bot-devops-cloud-box`, `u0_a195@localhost` |
| `devbot@dev-agents` | `unk@notesys-w`, `grok-bot-devops-cloud-box`, `u0_a195@localhost` |
| `ops@qa-staging` | `unk@notesys-w`, `jenkins-deploy-qa`, `u0_a195@localhost` |

Todos los `authorized_keys` siguen `0600` con dueño igual al usuario, y los directorios `.ssh` siguen `0700`. No se probó el login desde Android porque requiere la llave privada del teléfono.

**Por qué no está en OpenTofu:** igual que en las secciones 16 y 20, los `.tf` declaran `keys = [local.ssh_public_key]` dentro de `initialization` y no tienen `lifecycle { ignore_changes = [initialization] }`. Agregar la llave ahí generaría un diff sobre las VMs existentes, así que se versiona como archivo y se agrega como paso manual.

**Paso obligatorio al crear o recrear una VM** (después de las secciones 16 y 20 cuando correspondan). Copiar la llave a la VM y, dentro de la VM, agregarla a cada usuario si falta:

```bash
# desde la raíz del repo en notesys-w (ajustar el destino SSH de la VM)
scp -o BatchMode=yes bootstrap/mal_android_id_ed25519.pub <vm>:/tmp/mal_android_id_ed25519.pub
```

```bash
# dentro de la VM, como ops
for U in ops; do   # en dev-agents: for U in ops devbot
  F="$(getent passwd "$U" | cut -d: -f6)/.ssh/authorized_keys"
  if ! sudo ssh-keygen -lf "$F" | grep -q 'SHA256:IZQo2G+/JdinI0gRWzkwayCFgLiZauIJ8xfj1ve1rNM'; then
    [ -z "$(sudo tail -c1 "$F")" ] || echo | sudo tee -a "$F" >/dev/null
    sudo tee -a "$F" < /tmp/mal_android_id_ed25519.pub >/dev/null
  fi
  sudo stat -c '%U:%G %a' "$F"; sudo ssh-keygen -lf "$F"
done
rm -f /tmp/mal_android_id_ed25519.pub
```

Aplicar en `devops-core`, `infisical`, `dev-agents` (`ops` y `devbot`) y `qa-staging`. `qa-staging` además necesita la llave `jenkins-deploy-qa` (sección 20) y `dev-agents` la del coding bot (sección 16).

**`install-scaffold-broker.sh` (`homelab-devtools`):** solo toca `/home/devbot/.ssh/authorized_keys` si se pasa `--devbot-authorized-keys FILE`, y en ese caso **reemplaza** el archivo completo por `FILE`. Sin ese flag no lo modifica. El comando documentado en el README de `homelab-devtools` copia `/home/ops/.ssh/authorized_keys` de `dev-agents`, que ahora incluye la llave de Android, así que al recrear `dev-agents` conviene agregar primero la llave de Android a `ops` y después ejecutar el instalador con ese flag. Si se usa otro `FILE`, debe incluir `unk@notesys-w`, `grok-bot-devops-cloud-box` y `u0_a195@localhost`. No se cambió `homelab-devtools` para no disparar un release automático.

### 24.2 `fail2ban`

**Qué se hizo:** en las cuatro VMs se creó `/etc/fail2ban/jail.d/sshd-backend-systemd.local` (`root:root`, `0644`):

```ini
[sshd]
# Las VMs no tienen rsyslog: sshd registra solo en el journal.
backend = systemd
```

Después `sudo fail2ban-client -t` y `sudo systemctl restart fail2ban`. Se usa el journal en vez de instalar `rsyslog` porque `python3-systemd` ya está instalado y sshd ya registra en el journal.

**Verificado en vivo (2026-12-27 13:22 -03):** en `infisical`, `devops-core`, `dev-agents` y `qa-staging`, `fail2ban-client -t` → `OK: configuration test is successful`, `systemctl is-active fail2ban` → `active`, `enabled`, y `fail2ban-client status sshd` muestra la jail con `Journal matches: _SYSTEMD_UNIT=sshd.service + _COMM=sshd`, 0 fallos y 0 baneos.

**Plantilla `9000`:** [`packer-or-cloudinit/build-template-9000.sh`](./packer-or-cloudinit/build-template-9000.sh) ahora escribe ese mismo drop-in con `virt-customize --write`. La plantilla `9000` ya construida en Proxmox **no** se reconstruyó, así que un clon nuevo de la plantilla actual seguirá naciendo con `fail2ban` caído.

**Por qué no se usa cloud-init por GitOps:** pasar user-data propio (`initialization.user_data_file_id`) reemplaza el user-data que genera Proxmox, que hoy trae el usuario `ops` y su llave; habría que reproducirlo completo. Además cambia el bloque `initialization` de las VMs existentes, que no ignoran cambios ahí. Por eso no se agregó. **Paso manual para cada VM clonada de la plantilla actual**, hasta reconstruir la plantilla `9000`:

```bash
printf '[sshd]\nbackend = systemd\n' | sudo tee /etc/fail2ban/jail.d/sshd-backend-systemd.local >/dev/null
sudo systemctl restart fail2ban && sudo fail2ban-client status sshd
```

### 24.3 `/etc/timezone` de `qa-staging`

**Qué se hizo:** `echo America/Santiago | sudo tee /etc/timezone`.

**Verificado en vivo (2026-12-27 13:22 -03):** `/etc/timezone` pasó de `Etc/UTC` a `America/Santiago` (`root:root`, `0644`); `/etc/localtime` → `/usr/share/zoneinfo/America/Santiago`; `timedatectl` → `America/Santiago`; `date` → `-03`.

**Script de la plantilla:** se encontró que en `build-template-9000.sh` la línea `--timezone America/Santiago` no terminaba en `\`, así que `virt-customize` terminaba ahí y las líneas siguientes (`--run-command 'echo America/Santiago > /etc/timezone'` y `--truncate /etc/machine-id`) quedaban como comandos aparte, que fallan. Se agregaron las continuaciones, de modo que al reconstruir la plantilla sí se escriba `/etc/timezone` y se trunque `/etc/machine-id`. `bash -n` pasa. Hasta reconstruir la plantilla, revisar `/etc/timezone` en cada VM nueva.

### 24.4 Limpieza de temporales en `devops-core`

**Qué se borró (solo estos):** `/tmp/dev29_jwt` (sin leer su contenido), `/tmp/ci-fast.config.xml`, `/tmp/deploy-qa.config.xml`, `/tmp/promote-prod.config.xml`, `/tmp/dev25-devops-compose.bak`, `/tmp/dev25-devops-compose.yaml`, `/tmp/dev25-devops-compose2.yaml`, `/tmp/dev25-plane-compose.bak`, `/tmp/dev25-plane-compose.yaml`, `/tmp/gwt.jpi`, `/tmp/gwt/`, `/tmp/gwtjar/`, `/tmp/gwt-javap.txt`, `/tmp/rx/`, `/tmp/NumTest.java`, `/tmp/RxTest2.java` y el archivo vacío `/home/ops/{{.Destination}}{{println}}{{end}}` (0 bytes).

**Verificado en vivo (2026-12-27 13:22 -03):** ninguno de esos existe. En `/tmp` quedan solo `jprops.txt` (no estaba en la lista de la sección 22, no se tocó) y los directorios privados de systemd.

### Pendiente

- Reconstruir la plantilla `9000` en `Prodsys` y `Gamesys` con el script corregido (zona horaria, `/etc/machine-id` y `fail2ban`).
- Llave de Android en `infisical`: completada y verificada en vivo el 2026-12-27 14:00 -03 (ver sección 24.1).
- Punto 5 de la sección 22 (`ops` fuera del grupo `docker` en `dev-agents`): sin cambios, es el comportamiento esperado.

## 25. Acceso humano a `qa-staging` por Tailscale y resolvedor local de QA en `dev-agents` (parcial, 2026-12-27 13:30 -03)

**Objetivo aprobado por Mal:** que el acceso humano a las apps QA (`http://<slug>.qa.kosmosys.work/`) y a `qa-staging` sea por Tailscale, reemplazando el registro `*.qa.kosmosys.work A 10.11.11.83` creado por `homelab-infra-deploy` Build #39 (commit `37391bc`). Como `dev-agents` no está en Tailscale a propósito, necesita un resolvedor local que siga devolviendo la IP LAN `10.11.11.83`.

### 25.1 `qa-staging`: Tailscale instalado, sin unir

**Qué se hizo:** se instaló Tailscale en `qa-staging` con el mismo instalador de la sección 5:

```bash
curl -fsSL https://tailscale.com/install.sh | sudo sh
```

**Verificado en vivo (2026-12-27 13:26 -03):** `tailscale version` → `1.106.6`; `tailscaled` `enabled` + `active`.

**Lo que falló:** se intentó `sudo tailscale up --auth-key=file:/root/ts-authkey --ssh=false --accept-dns=false --hostname=qa-staging`. La llave se pasó como archivo `root:root` `0600`, sin mostrarla ni dejarla en la línea de comandos, y se borró con `shred` justo después (en `qa-staging`, en `notesys-w` y en la copia intermedia). El plano de control respondió `invalid key: API key ... not valid`. `qa-staging` sigue `Logged out` y **no tiene IP Tailscale**. `/etc/resolv.conf` sigue siendo el symlink a `/run/systemd/resolve/resolv.conf` con `1.1.1.1` y `9.9.9.9`.

**Sin cambios:** [`qa-dns.tf`](./qa-dns.tf) sigue con `*.qa.kosmosys.work A 10.11.11.83`, porque no hay IP Tailscale que poner. El firewall de `qa-staging` no cambió.

**Para terminar, con una auth key válida** (archivo `/root/ts-authkey`, `0600`), **paso obligatorio también al recrear `qa-staging`**:

```bash
curl -fsSL https://tailscale.com/install.sh | sudo sh
sudo tailscale up --auth-key=file:/root/ts-authkey --ssh=false --accept-dns=false --hostname=qa-staging
sudo shred -u /root/ts-authkey
sudo tailscale ip -4
ls -la /etc/resolv.conf          # symlink a /run/systemd/resolve/resolv.conf
grep '^nameserver' /etc/resolv.conf   # solo 1.1.1.1 y 9.9.9.9
```

Después: deshabilitar **Key expiry** del nodo `qa-staging` en el panel de Tailscale, poner esa IP en `qa-dns.tf` y aplicar con `homelab-infra-deploy` tras aprobación.

### 25.2 `dev-agents`: resolvedor local `dnsmasq` para `*.qa.kosmosys.work`

**Qué hace:** [`dev-agents-qa-resolver.sh`](./dev-agents-qa-resolver.sh) instala `dnsmasq` escuchando solo en `127.0.0.1:53` y configura:

- `/etc/dnsmasq.d/qa-local.conf`: `address=/.qa.kosmosys.work/10.11.11.83`, `no-resolv`, upstreams `1.1.1.1` y `9.9.9.9`, y lee `/etc/hosts`.
- `/etc/default/dnsmasq`: `IGNORE_RESOLVCONF=yes`.
- `/etc/systemd/resolved.conf.d/qa-local-dnsmasq.conf`: `DNS=127.0.0.1` y `Domains=~.`, así `systemd-resolved` manda todas las consultas a `dnsmasq`.

No toca el symlink `/etc/resolv.conf` ni `/etc/cloud/templates/hosts.debian.tmpl`. Es idempotente.

**Por qué así:** `/etc/hosts` no admite comodines, y `systemd-resolved` no permite respuestas locales por dominio. `dnsmasq` en localhost resuelve el comodín y reenvía el resto sin cambiar los DNS de la VM.

**Paso obligatorio al recrear `dev-agents`** (copiar el script desde el repo y ejecutarlo):

```bash
sudo bash bootstrap/dev-agents-qa-resolver.sh
```

**Verificado en vivo (2026-12-27 13:29 -03):**

| Comprobación | Resultado |
| --- | --- |
| `dnsmasq` y `systemd-resolved` | ambos `active`; `dnsmasq` `enabled` |
| Puertos 53 | `dnsmasq` solo en `127.0.0.1:53` (UDP/TCP); `systemd-resolved` en `127.0.0.53` y `127.0.0.54` |
| `resolvectl status` global | `DNS Servers 127.0.0.1`, `DNS Domain ~.` |
| `getent` `prueba.qa.kosmosys.work`, `otro-slug.qa.kosmosys.work`, `qa.kosmosys.work`, `caddy-smoke.qa.kosmosys.work` | `10.11.11.83` |
| Respuesta directa de `dnsmasq` (`127.0.0.1`) para `prueba.qa.kosmosys.work` | `10.11.11.83`, TTL `0` (respuesta local). El DNS público `1.1.1.1` hoy también devuelve `10.11.11.83` pero con TTL `300`, porque el registro todavía apunta a la LAN |
| `gitlab`, `jenkins`, `plane.kosmosys.work` | `10.11.11.81` (desde `/etc/hosts`; `dnsmasq` responde TTL `0`, mientras `1.1.1.1` devuelve `100.83.196.69`) |
| `github.com`, `deb.debian.org`, `registry-1.docker.io` | resuelven |
| `https://gitlab.kosmosys.work/` / `https://github.com/` | `302` / `200` |
| `/etc/resolv.conf` | sigue symlink a `/run/systemd/resolve/resolv.conf` |
| `cloud-init single --name update_etc_hosts` | `/etc/hosts` sin cambios; la línea `10.11.11.81 gitlab.kosmosys.work jenkins.kosmosys.work plane.kosmosys.work` se mantiene |

**`homelab-pipelines`:** ningún smoke test depende de que `*.qa.kosmosys.work` resuelva a la IP LAN. El healthcheck de `deploy-qa` consulta `http://127.0.0.1:<puerto QA>` y la comprobación del proxy usa `curl -H "Host: <slug>.qa.kosmosys.work" http://127.0.0.1...` dentro de `qa-staging`. El deploy entra por SSH a `QA_HOST` (`10.11.11.83` por defecto) desde Jenkins en `devops-core`, por la LAN, y eso no cambia. No se modificó `homelab-pipelines`.

### Pendiente

- Auth key de Tailscale válida para unir `qa-staging`. Resuelto en la sección 26: Mal la autorizó desde el panel.
- Cambiar `qa-dns.tf` a la IP Tailscale de `qa-staging` y aprobar el plan en Jenkins.
- Verificar desde `notesys-w` SSH y el puerto 80 hacia la IP Tailscale de `qa-staging`.

## 26. `qa-staging` unida a Tailscale y DNS de QA apuntando a su IP Tailscale (verificado en vivo, 2026-12-27 13:40 -03)

Continúa la sección 25. Mal autorizó `qa-staging` en Tailscale desde el panel (la auth key anterior había sido rechazada).

### 26.1 Estado de Tailscale en `qa-staging`

| Comprobación | Resultado |
| --- | --- |
| `tailscale status` / `tailscale ip -4` | `qa-staging` = `100.91.79.110`, en línea |
| Preferencias | `RunSSH: false` (Tailscale SSH desactivado), `CorpDNS: false` (`--accept-dns=false`), `WantRunning: true`, `LoggedOut: false` |
| `/etc/resolv.conf` | symlink a `/run/systemd/resolve/resolv.conf`; nameservers `1.1.1.1` y `9.9.9.9` |
| Resolución en `qa-staging` | `github.com`, `deb.debian.org`, `registry-1.docker.io` resuelven; `gitlab.kosmosys.work` → `10.11.11.81` (por `/etc/hosts`) |
| `tailscale ping` desde `notesys-w` | respuesta directa vía `10.11.11.83:41641` (2 ms) |
| Key expiry | **activo**: vence el 2027-06-25 13:38 -03. Falta deshabilitarlo en el panel de Tailscale |

### 26.2 Acceso desde `notesys-w` por Tailscale

- `ssh ops@100.91.79.110` en modo `BatchMode=yes` falló con `Host key verification failed`: `known_hosts` de `notesys-w` tiene las llaves de `qa-staging` solo bajo `10.11.11.83`. Después se copiaron en `known_hosts` de `notesys-w` las tres llaves de host ya conocidas de `qa-staging` (`10.11.11.83`, líneas sin hash) bajo `100.91.79.110`, porque son las mismas llaves del mismo servidor.
- Con `ssh -o HostKeyAlias=10.11.11.83 -o StrictHostKeyChecking=yes ops@100.91.79.110` → `qa-staging`, usuario `ops`, código `0`. Así se comprueba que la llave de host es la misma ya conocida de `qa-staging`. Luego `ssh -o BatchMode=yes -o StrictHostKeyChecking=yes ops@100.91.79.110` → `qa-staging`, usuario `ops`, código `0`.
- Puertos `80` y `443` de `100.91.79.110`: **conexión rechazada** (no timeout). El firewall deja pasar el tráfico desde Tailscale; no hay nada escuchando porque `qa-caddy` se crea recién en el primer `deploy-qa`. No hizo falta un listener temporal.

### 26.3 DNS

[`qa-dns.tf`](./qa-dns.tf) cambia `*.qa.kosmosys.work` de `A 10.11.11.83` a `A 100.91.79.110`, sigue sin proxy (`proxied = false`) y con TTL 300. Se aplica con `homelab-infra-deploy` después de la aprobación de Mal. El firewall de `qa-staging` no cambia.

`dev-agents` mantiene su `dnsmasq` local (sección 25.2), que responde `*.qa.kosmosys.work` → `10.11.11.83`. Comprobado de nuevo: `prueba.qa.kosmosys.work` → `10.11.11.83`, `gitlab.kosmosys.work` → `10.11.11.81`, `github.com` resuelve, `dnsmasq` `active`.

### Pasos manuales al crear o recrear `qa-staging`

1. Instalar Tailscale: `curl -fsSL https://tailscale.com/install.sh | sudo sh`.
2. Unirla sin Tailscale SSH y sin DNS de Tailscale, con una auth key válida en un archivo `root` `0600` (o con `sudo tailscale up --ssh=false --accept-dns=false --hostname=qa-staging` y autorizando el enlace de login en el panel):

```bash
sudo tailscale up --auth-key=file:/root/ts-authkey --ssh=false --accept-dns=false --hostname=qa-staging
sudo shred -u /root/ts-authkey
```

3. Comprobar:

```bash
sudo tailscale ip -4
sudo tailscale debug prefs | grep -E '"(CorpDNS|RunSSH)"'   # ambos false
ls -la /etc/resolv.conf          # symlink a /run/systemd/resolve/resolv.conf
grep '^nameserver' /etc/resolv.conf   # solo 1.1.1.1 y 9.9.9.9
getent hosts github.com gitlab.kosmosys.work
```

4. Deshabilitar **Key expiry** del nodo `qa-staging` en el panel de Tailscale.
5. Si la IP Tailscale cambió, actualizar `content` en [`qa-dns.tf`](./qa-dns.tf) y aplicar con `homelab-infra-deploy` tras aprobación.
6. Siguen siendo obligatorios los pasos anteriores de `qa-staging`: llave `jenkins-deploy-qa` (sección 20), mapeo LAN de `gitlab.kosmosys.work` (sección 21), llaves de Android (sección 24.1) y `fail2ban` (sección 24.2).

Al recrear `dev-agents`, volver a ejecutar `sudo bash bootstrap/dev-agents-qa-resolver.sh` (sección 25.2).

### Pendiente

- Aprobación de Mal del plan de `homelab-infra-deploy` que cambia el registro DNS.
- Deshabilitar **Key expiry** de `qa-staging` en el panel de Tailscale.
- Después del apply: comprobar que `*.qa.kosmosys.work` resuelve a `100.91.79.110` desde `notesys-w` y sigue en `10.11.11.83` en `dev-agents`.

## 27. Infisical para la clave de Sail Research de OpenCode en `dev-agents` (2026-12-27)

OpenCode en `dev-agents` usará DeepSeek V4.1 Flash 1214 de Sail Research. La clave `SAIL_API_KEY` se guarda en Infisical y un timer de root en `dev-agents` la copia a `/etc/opencode/sail.env` (detalle en `homelab-devtools`, `docs/AGENTES-NATIVOS.md`).

**Firewall.** `dev-agents` (`10.11.11.82`) no alcanzaba Infisical (`10.11.11.80:8080`, timeout). La salida de `dev-agents` tiene política `ACCEPT` y solo bloquea los hipervisores, la administración de pfSense y la VLAN 50, así que no hizo falta cambiarla. La entrada de la VM `infisical` tiene política `DROP` y solo permitía `8080` desde `10.50.0.0/24` y `qa-staging` (`10.11.11.83`). Se agregó en `bootstrap/firewall.tf` una regla de entrada TCP `8080` en `infisical` desde `10.11.11.82/32`. Se aplica con `homelab-infra-deploy` después de la aprobación de Mal.

**Pasos de Mal en Infisical** (no los podemos hacer nosotros):

1. Crear el proyecto `dev-agents-models` y, en su entorno `prod`, el secreto `SAIL_API_KEY` con la clave de Sail.
2. En **Access Control → Machine Identities**, crear `dev-agents-models-reader` con rol de organización **No Access**.
3. Dentro del proyecto `dev-agents-models`, agregar esa identidad con rol **Viewer**.
4. En la identidad, usar **Universal Auth** y crear un Client Secret.
5. Guardar el Client ID y el Client Secret en `dev-agents` sin mostrarlos, desde `notesys-w`, con la entrada estándar:

```powershell
# Pegar las dos líneas y terminar con Ctrl+Z y Enter
@"
INFISICAL_CLIENT_ID=<client id>
INFISICAL_CLIENT_SECRET=<client secret>
"@ | ssh -o BatchMode=yes dev-agents "sudo bash /tmp/install-opencode.sh --sail-credentials-stdin"
```

Antes hay que copiar `scripts/install-opencode.sh` y `scripts/fetch-sail-key` de `homelab-devtools` a `/tmp/` de `dev-agents`. El timer vuelve a intentarlo cada 5 minutos. `devbot` podrá leer la clave porque queda en el entorno del servidor de OpenCode; conviene que sea una clave dedicada de Sail.


## 28. Logs de contenedores de QA hacia Loki con Grafana Alloy (verificado en vivo, 2026-12-27 15:34 -03)

**Qué pasaba:** `/etc/alloy/config.alloy` de `qa-staging` era la configuración de ejemplo del paquete (métricas unix sin destino) y no enviaba ningún log a Loki. Por eso un dashboard de logs por proyecto no habría mostrado nada de QA.

**Qué se cambió:** se instaló a mano [`compose/qa-staging/alloy-config.alloy`](../compose/qa-staging/alloy-config.alloy), basado en [`ansible/templates/alloy-config.alloy.j2`](../ansible/templates/alloy-config.alloy.j2) de las VMs Prod. Diferencias para QA:

- `qa-staging` aloja todas las apps QA, así que `project` se deriva de la etiqueta `com.docker.compose.project` quitando el prefijo `hl-` (deploy-qa usa `docker compose -p hl-<slug>`).
- Los contenedores que no pertenecen a `hl-<slug>` (por ejemplo el proxy compartido `qa-caddy`) quedan con `project="qa-shared"`.
- `env="qa"` y `host="qa-staging"` fijos; `service` sale de la etiqueta de servicio de compose y `container` del nombre del contenedor.
- Destino `http://10.11.11.81:3100/loki/api/v1/push`, sin autenticación (igual que Prod hoy).
- El usuario `alloy` se agregó al grupo `docker` para poder leer `/var/run/docker.sock`.

No hay cambios de OpenTofu: la salida de `qa-staging` tiene política `ACCEPT` y `devops-core` ya permite la entrada TCP 3100 desde `qa-staging` (`bootstrap/firewall.tf`). Desde `qa-staging`, `http://10.11.11.81:3100/loki/api/v1/labels` respondió 200.

**Paso manual al crear o recrear `qa-staging`** (desde `notesys-w`, raíz del repo):

```powershell
scp compose\qa-staging\alloy-config.alloy ops@100.91.79.110:/tmp/alloy-config.alloy
ssh ops@100.91.79.110 "sudo install -m 0644 -o root -g root /tmp/alloy-config.alloy /etc/alloy/config.alloy && sudo usermod -aG docker alloy && sudo alloy fmt /etc/alloy/config.alloy > /dev/null && sudo systemctl restart alloy && systemctl is-active alloy"
```

**Verificado en vivo:** se guardó la configuración anterior en `/etc/alloy/config.alloy.sample-20261227`. Se levantó un contenedor temporal `dev43-alloy-probe` con `com.docker.compose.project=hl-alloy-probe` y `com.docker.compose.service=probe` que escribió líneas normales y líneas `ERROR`. En Loki apareció la serie `{project="alloy-probe", env="qa", host="qa-staging", service="probe", container="dev43-alloy-probe"}` con las 12 líneas. El contenedor y la imagen temporal `alpine:3` se borraron después.

- **GitLab SSH desde dev-agents (10.11.11.82/32 -> devops-core:2222)**: regla en ootstrap/firewall.tf para que el servicio devtools-git-broker en dev-agents pueda clonar, traer y subir cambios por SSH a GitLab usando la deploy key de cada app (almacenada en Infisical dev-agents-git). Requiere aplicar 	ofu apply en ootstrap/.

## 29. Pool `apps`, rol limitado `AppsPower` y DNS `qa-<nombre>.kosmosys.work` (pendiente de verificacion en vivo)

### 29.1 Token limitado de Proxmox para `promote-prod`
`bootstrap/proxmox-apps-pool.tf` define en Prodsys el pool `apps`, el rol `AppsPower` (`VM.Audit`, `VM.PowerMgmt`, `VM.Config.Options`), el usuario `jenkins-apps@pve` y su ACL propagada sobre `/pool/apps`.

Paso manual unico tras aplicar `bootstrap/` (para que el secreto del token nunca entre al estado de OpenTofu):
1. En Prodsys:
   ```bash
   pveum user token add jenkins-apps@pve promote-prod --privsep=0
   ```
2. En Infisical (`platform-infra` -> `prod` -> `/`), guardar:
   - `PROXMOX_APPS_POWER_TOKEN` = `jenkins-apps@pve!promote-prod=<UUID>`

### 29.2 Resolvedor DNS `qa-<nombre>.kosmosys.work` en `dev-agents`
Cloudflare no soporta comodines de prefijo (`qa-*.kosmosys.work`), por lo que el registro A DNS-only hacia `100.91.79.110` se crea por app en `tofu/modules/prod-app-vm/cloudflare.tf` y el comodin anterior `*.qa.kosmosys.work` se retira de `bootstrap/qa-dns.tf`.

Paso obligatorio en `dev-agents` (al migrar o al recrear la VM):
```bash
sudo bash bootstrap/dev-agents-qa-resolver.sh
```
Instala `qa-dns-proxy.py` en `127.0.0.1:53` (delante de `dnsmasq` en `127.0.0.1:5353`) para resolver `qa-<nombre>.kosmosys.work` hacia `10.11.11.83` sin afectar `<nombre>.kosmosys.work` ni `/etc/hosts`.

## 30. Cliente `notify-router` en el contenedor consumidor (plugin tool-side)

**Qué es:** el lado cliente del broker de interacciones. `notify-router` sigue siendo la fuente de verdad de interacciones, respuestas, `callback_id` y clientes registrados. El cliente vive dentro del contenedor que consume el servicio (por ejemplo `devops-ntfy-client` en `dev-agents`) y ejecuta funciones/acciones locales del tool.

**Identidad y volumen persistente:**
- `NOTIFY_API_TOKEN` es un único token plano en Infisical `platform-notifications/prod`; el cliente lo obtiene al levantar (variable/archivo de secreto del contenedor) y no se guarda en Git.
- En el primer arranque el cliente llama `POST /notify-api/v1/clients/register` con su nombre declarado y el token; `notify-router` genera un UUID y devuelve `client_id = <nombre>-<uuid>`.
- El `client_id` es la identidad no regenerable: se guarda en un volumen persistente del contenedor consumidor, por defecto `/var/lib/notify-client/client-id`. Si el contenedor se recrea con el mismo volumen, reutiliza el ID; si se pierde el volumen, debe registrarse de nuevo.
- El `client_id` debe quedar en un archivo root-owned de solo lectura (`root:root 0444`) en el volumen; el servicio `notifier` lo lee, pero el tool no puede reemplazarlo. El YAML de acciones se instala `root:notifier 0640`: solo root lo edita, `notifier` lo lee y los agentes normales no pueden modificarlo.
- La provisión se hace como root con `python3 -m notify_provision --config /etc/notify-client/notify-client.yaml`: crea el usuario sistema `notifier`, registra el cliente si no existe el `client_id`, escribe el ID root-only y ajusta permisos de config/token. El servicio `notify_agent` debe correr como `notifier` (rechaza root) y las acciones `command`/`webhook` se ejecutan como ese usuario.
- Toda petición a `/notify-api/v1/*` envía `Authorization: Bearer <NOTIFY_API_TOKEN>` y `X-Notify-Client-Id: <client_id>`; `notify-router` solo devuelve interacciones/eventos de ese `client_id`.

**Piezas versionadas:**
- `compose/devops-core/notify-router/notify_agent.py`: `NotifyAgent` con registro inicial y persistencia de `client_id`, callbacks locales `callback_id -> función`, acciones allowlisted `webhook`/`command`, stream SSE, claim/ack/nack y fallback a long-poll `/responses/next`.
- `compose/devops-core/notify-router/notify_client.py`: cliente HTTP base (`NotifyClient`) con `X-Notify-Client-Id`.
- `bootstrap/dev-agents-notify-client.sh`: instala ambos módulos y, opcionalmente, guarda `NOTIFY_API_TOKEN`, `NOTIFY_ROUTER_URL` y `NOTIFY_CLIENT_NAME` con `--token-stdin` en `/etc/notify-client/notify.env`.

**Acciones locales (mapper YAML):** el servicio del contenedor debe correr como usuario de bajos privilegios (sin root, sin sudo, sin Docker). Basta con escribir `/etc/notify-client/notify-client.yaml` (formato de ejemplo en `compose/devops-core/notify-router/notify-client.example.yaml`); `notify_config.py` lo valida y `NotifyAgent` registra cada entrada de `actions` como `callback_id` local. El token no se escribe en el YAML: usar `token_env` (default `NOTIFY_API_TOKEN`) o `token_file`. Para arrancar solo desde el YAML:

```bash
python3 -m notify_agent --config /etc/notify-client/notify-client.yaml
```

El adaptador también puede registrar callbacks Python con `build_agent_from_config(path, callbacks={...})`.

**Varios clientes en un servicio:** usar un directorio root-owned `/etc/notify-client/clients.d/` con un YAML por cliente; el nombre del archivo debe ser `<client.name>.yaml` (ej. `plane-ntfy-client.yaml` con `client.name: plane-ntfy-client`) y cada `state_path` debe ser único (default `/var/lib/notify-client/<client-name>/client-id`). Provisión y arranque:

```bash
python3 -m notify_provision --config-dir /etc/notify-client/clients.d
python3 -m notify_agent --config-dir /etc/notify-client/clients.d
```

**Acciones declarativas soportadas:**
- `webhook`: solo `https`, host en `client.allowed_http_hosts`, `method` POST/PUT/PATCH, `timeout` y `headers` opcionales.
- `command`: `argv` fijo, `shell=False`, timeout, stdin con el JSON de la respuesta y variables `NOTIFY_CLIENT_ID`/`NOTIFY_RESPONSE_ID`/`NOTIFY_CALLBACK_ID`; sin interpolación de comandos del servidor. Se ejecuta como `notifier`, nunca como root.

**Instalación en `dev-agents` (si aplica):** `sudo bash bootstrap/dev-agents-notify-client.sh`; `--token-stdin` escribe `notify.env` (`NOTIFY_API_TOKEN`, `NOTIFY_CLIENT_NAME`, `NOTIFY_ROUTER_URL`) y `--config-stdin` escribe `notify-client.yaml`.

**Instalación desde el servidor:** `notify-router` sirve `/install.sh` y `/notify-api/v1/client/*`. En un contenedor consumidor, como root y con el token en entorno:

```bash
curl -fsSL http://notify-router:8085/install.sh | \
  NOTIFY_API_TOKEN=... NOTIFY_CLIENT_NAME=plane-ntfy-client NOTIFY_ROUTER_URL=http://notify-router:8085 bash
```

El script instala los módulos, conserva o crea el YAML y ejecuta `notify_provision`. La capa del contenedor es efímera: para persistir, montar volumen en `/var/lib/notify-client`, hornear/montar `/etc/notify-client` root-owned y ejecutar la instalación/provisión en el entrypoint root (o fijar UID/GID de `notifier` en la imagen).

**Uso en el contenedor consumidor:** montar un volumen persistente en `/var/lib/notify-client`, inyectar `NOTIFY_API_TOKEN` (secreto de Infisical) y `NOTIFY_ROUTER_URL=https://plane.kosmosys.work`, incluir los módulos en la imagen o volumen de solo lectura, y arrancar el servicio con:

```python
import os
from notify_agent import NotifyAgent

agent = NotifyAgent(
    "https://plane.kosmosys.work",
    client_name="devops-ntfy-client",
    token=os.environ["NOTIFY_API_TOKEN"],
    state_path="/var/lib/notify-client/client-id",
    actions={
        "deploy-approve": {
            "type": "webhook",
            "url": "https://hooks.kosmosys.work/approve",
            "timeout": 10,
        },
        "restart-service": {
            "type": "command",
            "argv": ["/usr/local/lib/notify-client/actions/restart-service.sh"],
            "timeout": 30,
        },
    },
    allowed_http_hosts=["hooks.kosmosys.work"],
)
agent.serve()
```

El callback/acción debe ser idempotente por `response_id`; si falla se `nack` y se reintenta con backoff. El token compartido debe tratarse como secreto de todos los clientes: el aislamiento normal es por `client_id` UUID, no por tokens separados.
