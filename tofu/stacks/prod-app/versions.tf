terraform {
  required_version = ">= 1.8.0"

  required_providers {
    proxmox = {
      source  = "bpg/proxmox"
      version = "~> 0.70"
    }
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.13"
    }
    infisical = {
      source  = "infisical/infisical"
      version = "~> 0.20"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}
