# Proxmox Datacenter Firewall microsegmentation for VLAN 50 (prod-isolated).
# Policy:
#   IN:  DROP ALL (zero inbound LAN or peer-VM ports, not even port 22 temporarily;
#                  first-boot cloudflared is started via Proxmox QEMU Guest Agent API,
#                  and all SSH enters via outbound cloudflared tunnel)
#   OUT: ACCEPT pinpoint to:
#          - Infisical API :8080 (10.11.11.80)
#          - Loki push :3100 (10.11.11.81)
#          - GitLab Container Registry :5050 (10.11.11.81)
#          - GitLab HTTPS :443 (10.11.11.81) for Container Registry JWT auth realm
#   OUT: DROP ALL RFC1918 & link-local (blocks lateral movement across VLAN 50 and into LAN / Proxmox)
#   OUT: ACCEPT remaining public egress (DNS 1.1.1.1/9.9.9.9, Cloudflare Tunnel 7844/443, OS patches)

resource "proxmox_virtual_environment_firewall_ipset" "prod_ipfilter" {
  node_name = var.node
  vm_id     = proxmox_virtual_environment_vm.prod_app.vm_id
  name      = "ipfilter-net0"
  comment   = "Allow only prod VM IPv4 on net0"

  cidr {
    name    = "${local.vm_ip_only}/32"
    comment = "Prod VM IPv4"
  }
}

resource "proxmox_virtual_environment_firewall_options" "prod_isolated" {
  depends_on = [proxmox_virtual_environment_firewall_ipset.prod_ipfilter]

  node_name = var.node
  vm_id     = proxmox_virtual_environment_vm.prod_app.vm_id

  enabled       = true
  dhcp          = false
  ipfilter      = true
  macfilter     = true
  ndp           = false
  radv          = false
  input_policy  = "DROP"
  output_policy = "ACCEPT"
  log_level_in  = "nolog"
  log_level_out = "nolog"
}

resource "proxmox_virtual_environment_firewall_rules" "prod_isolated" {
  node_name  = var.node
  vm_id      = proxmox_virtual_environment_vm.prod_app.vm_id
  depends_on = [proxmox_virtual_environment_firewall_options.prod_isolated]

  # 1. Pinpoint ALLOW: gateway ICMP (reachability/diagnostic checks)
  rule {
    type    = "out"
    action  = "ACCEPT"
    proto   = "icmp"
    dest    = "${var.vm_gateway}/32"
    comment = "ALLOW gateway ICMP diagnostics"
    enabled = true
  }

  # 2. Pinpoint ALLOW: Infisical API on Prodsys (TCP 8080)
  rule {
    type    = "out"
    action  = "ACCEPT"
    proto   = "tcp"
    dest    = "${var.infisical_internal_ip}/32"
    dport   = "8080"
    comment = "ALLOW Infisical Agent API (Prodsys)"
    enabled = true
  }

  # 2. Pinpoint ALLOW: Loki push-only on devops-core (TCP 3100) for Grafana Alloy
  rule {
    type    = "out"
    action  = "ACCEPT"
    proto   = "tcp"
    dest    = "${var.devops_core_internal_ip}/32"
    dport   = "3100"
    comment = "ALLOW Grafana Alloy log push to Loki"
    enabled = true
  }

  # 3. Pinpoint ALLOW: GitLab Container Registry on devops-core (TCP 5050)
  rule {
    type    = "out"
    action  = "ACCEPT"
    proto   = "tcp"
    dest    = "${var.devops_core_internal_ip}/32"
    dport   = "5050"
    comment = "ALLOW Docker pull from GitLab Registry"
    enabled = true
  }

  # 4. Pinpoint ALLOW: GitLab HTTPS on devops-core (TCP 443) for Registry JWT auth realm
  rule {
    type    = "out"
    action  = "ACCEPT"
    proto   = "tcp"
    dest    = "${var.devops_core_internal_ip}/32"
    dport   = "443"
    comment = "ALLOW GitLab HTTPS (Container Registry auth realm)"
    enabled = true
  }

  # 5. Explicit DROP: All RFC1918 private networks (zero lateral movement)
  rule {
    type    = "out"
    action  = "DROP"
    dest    = "10.0.0.0/8"
    comment = "DROP RFC1918 10/8 (lateral & LAN isolation)"
    enabled = true
  }

  rule {
    type    = "out"
    action  = "DROP"
    dest    = "172.16.0.0/12"
    comment = "DROP RFC1918 172.16/12 (lateral & LAN isolation)"
    enabled = true
  }

  rule {
    type    = "out"
    action  = "DROP"
    dest    = "192.168.0.0/16"
    comment = "DROP RFC1918 192.168/16 (lateral & LAN isolation)"
    enabled = true
  }

  # 6. Drop link-local / metadata ranges
  rule {
    type    = "out"
    action  = "DROP"
    dest    = "169.254.0.0/16"
    comment = "DROP link-local"
    enabled = true
  }
}
