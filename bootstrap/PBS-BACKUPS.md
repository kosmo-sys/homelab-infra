# Respaldos con Proxmox Backup Server (`bootstrap/pbs.tf` + `bootstrap-pbs.yml`)

> **Estado:** definido en código y validado con `tofu validate` y `ansible-playbook --syntax-check`. Aún **no aplicado en vivo** (pendiente decisión de almacenamiento/RAM de Mal antes de fusionar a `master`).

## Arquitectura

- **`pbs-gamesys`** (VMID `184`, `10.11.11.84/24`, en **Gamesys**): recibe los respaldos del pool `apps` enviados por Prodsys. Así la copia sale de inmediato del host donde corren las apps de producción.
- **`pbs-prodsys`** (VMID `185`, `10.11.11.85/24`, en **Prodsys**): ejecuta un *pull sync job* semanal desde `pbs-gamesys` (`10.11.11.84:8007`) con `--remove-vanished true` para mantener una réplica idéntica. Si cualquiera de los dos hosts muere, el otro conserva los respaldos.
- **Pool `apps` y trabajo semanal (`apps-weekly`)** en Prodsys:
  - Horario: `sun 03:00` (semanal, nocturno, hora local `America/Santiago`).
  - Modo: `snapshot` (usa `qemu-guest-agent` para congelar el sistema de archivos sin apagar las VMs).
  - Retención: `keep-last = 4` (tanto en el backup job de Prodsys como en el prune job de ambos PBS).
  - Discos: solo se respalda el disco de datos `scsi1` (la exclusión `backup = false` en `scsi0` corresponde al módulo `tofu/modules/prod-app-vm`).
  - Cobertura automática: cualquier VM nueva agregada al pool `apps` queda cubierta en la siguiente ejecución sin tocar la configuración de respaldos.
- **Ventana semanal coordinada (domingos, hora local):**
  - `03:00` — Prodsys `vzdump` snapshot del pool `apps` -> `pbs-gamesys`.
  - `04:30` — `pbs-prodsys` sincroniza (pull) el datastore `apps` desde `pbs-gamesys`.
  - `05:00` — Prune (`keep-last 4`) en ambos PBS.
  - `05:30` — Verificación de integridad (`verify-apps`) en ambos PBS.
  - `06:00` — Garbage collection del datastore `apps` en ambos PBS.

## Decisiones pendientes antes de aplicar en vivo

1. **Storage y tamaño del disco de datastore (`scsi1`)** en Gamesys y Prodsys:
   - Valores por defecto actuales: `local-lvm`, `100 GB` en ambos nodos.
   - Si existe otro storage dedicado (HDD/SSD secundario) en Gamesys o Prodsys, sobreescribir `pbs_gamesys_data_datastore_id`, `pbs_gamesys_data_disk_gb`, `pbs_prodsys_data_datastore_id` y `pbs_prodsys_data_disk_gb`.
2. **RAM disponible en Gamesys:**
   - Gamesys tiene `32 GB` totales y las VMs actuales de `homelab-infra` suman `20 GB` (`devops-core` 12 GB + `dev-agents` 4 GB + `qa-staging` 4 GB), sin contar VMs fuera del repo.
   - `pbs-gamesys` está configurado con `2048 MB` (mínimo soportado por PBS sobre ext4) para no presionar la RAM de Gamesys. Confirmar que hay al menos ~3 GB libres en Gamesys antes de aplicar.
3. **IPs LAN candidatas:**
   - `10.11.11.84` (`pbs-gamesys`, VMID `184`) y `10.11.11.85` (`pbs-prodsys`, VMID `185`), contiguas a `.80`–`.83` y fuera del rango DHCP de pfSense (`.100+`). Confirmar que no chocan con ningún host estático fuera del repo.
4. **Exclusión de `scsi0` en `tofu/modules/prod-app-vm/main.tf` (Flujo 2):**
   - Agregar `backup = false` en el bloque `disk` de `scsi0` y `backup = true` explícito en `scsi1`.

## Pasos para desplegar en vivo (cuando se apruebe)

### Paso 1 — Crear pool `apps`, VMs PBS y reglas de firewall (OpenTofu)

Aplicar `bootstrap/` con `pbs_register_prodsys_storage = false` (valor por defecto).

### Paso 2 — Unir ambas VMs a Tailscale

Desde consola Proxmox (o pasando temporalmente `pbs_bootstrap_ssh_cidr`):

```bash
curl -fsSL https://tailscale.com/install.sh | sudo sh
sudo tailscale up --ssh=false
```

Deshabilitar **Key expiry** para `pbs-gamesys` y `pbs-prodsys` en el panel de Tailscale.

### Paso 3 — Configurar PBS y sincronización (Ansible)

```bash
cp ansible/inventory/pbs.ini.example ansible/inventory/pbs.ini
# Editar con las IPs Tailscale de pbs-gamesys y pbs-prodsys
ansible-playbook -i ansible/inventory/pbs.ini ansible/playbooks/bootstrap-pbs.yml
```

El playbook imprime la huella TLS pública de `pbs-gamesys` y guarda los tokens nuevos en `/root/.pbs-bootstrap-tokens.json` (`chmod 0600`) dentro de `pbs-gamesys`. Copiar `pve_backup_token` a Infisical (`platform-infra`).

### Paso 4 — Registrar el storage PBS y el trabajo semanal en Prodsys (OpenTofu)

Aplicar `bootstrap/` con:
- `pbs_register_prodsys_storage = true`
- `pbs_gamesys_fingerprint = "<huella SHA-256>"`
- `pbs_gamesys_backup_password = "<token pve-backup@pbs!prodsys desde Infisical>"`

### Paso 5 — Verificación en vivo

1. Lanzar una ejecución manual del job `apps-weekly` en Prodsys y comprobar que solo respalda `scsi1` sin apagar la VM.
2. Ejecutar `proxmox-backup-manager sync-job run sync-apps-from-gamesys` en `pbs-prodsys` y verificar que ambos servidores muestran el mismo snapshot.
3. Probar una restauración directa de prueba desde PBS hacia una VM temporal para validar que el respaldo es restaurable.
