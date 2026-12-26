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
- **`sshd` endurecido + `fail2ban`**: sin root, sin contraseña, solo llave `ed25519`. Deja listo `99-localhost-only.conf.disabled` (`ListenAddress 127.0.0.1`) para que Ansible lo active justo después de configurar `cloudflared` en Prod y `dev-agents`.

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