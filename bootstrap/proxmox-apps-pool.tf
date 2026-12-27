# ==============================================================================
# Pool Proxmox 'apps' y rol limitado para promote-prod (SCAFFOLD-SPEC.md sec. 13)
#
# - Pool 'apps' en Prodsys: agrupa todas las VMs Prod de apps (prod-<nombre>).
#   Tambien es el destino del trabajo semanal de respaldos.
# - Rol 'AppsPower': solo VM.Audit, VM.PowerMgmt y VM.Config.Options.
# - Usuario 'jenkins-apps@pve' con ACL propagada exclusivamente sobre /pool/apps.
#
# Paso manual unico (para no guardar el secreto del token en el estado de OpenTofu):
#   1. En Prodsys:
#        pveum user token add jenkins-apps@pve promote-prod --privsep=0
#   2. En Infisical (platform-infra -> prod -> /):
#        PROXMOX_APPS_POWER_TOKEN = jenkins-apps@pve!promote-prod=<UUID>
# ==============================================================================

resource "proxmox_virtual_environment_pool" "apps" {
  provider = proxmox.prodsys
  pool_id  = "apps"
  comment  = "Pool de VMs de produccion de apps (managed by OpenTofu)"
}

resource "proxmox_virtual_environment_role" "apps_power" {
  provider = proxmox.prodsys
  role_id  = "AppsPower"
  privileges = [
    "VM.Audit",
    "VM.PowerMgmt",
    "VM.Config.Options",
  ]
}

resource "proxmox_virtual_environment_user" "jenkins_apps" {
  provider = proxmox.prodsys
  user_id  = "jenkins-apps@pve"
  enabled  = true
  comment  = "Jenkins promote-prod: solo encender y activar onboot en pool apps (managed by OpenTofu)"
}

resource "proxmox_virtual_environment_acl" "jenkins_apps_pool" {
  provider  = proxmox.prodsys
  path      = "/pool/${proxmox_virtual_environment_pool.apps.pool_id}"
  role_id   = proxmox_virtual_environment_role.apps_power.role_id
  user_id   = proxmox_virtual_environment_user.jenkins_apps.user_id
  propagate = true
}
