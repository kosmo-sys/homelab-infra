# Per-project HTTP state backend in GitLab CE (homelab/homelab-infra, Project ID 1).
# Initialized dynamically by Jenkins (infra-provision-prod) with:
#   tofu init \
#     -backend-config="address=https://gitlab.kosmosys.work/api/v4/projects/1/terraform/state/prod-app-<slug>" \
#     -backend-config="lock_address=https://gitlab.kosmosys.work/api/v4/projects/1/terraform/state/prod-app-<slug>/lock" \
#     -backend-config="unlock_address=https://gitlab.kosmosys.work/api/v4/projects/1/terraform/state/prod-app-<slug>/lock" \
#     -backend-config="username=opentofu-state" \
#     -backend-config="lock_method=POST" \
#     -backend-config="unlock_method=DELETE" \
#     -backend-config="retry_wait_min=5"
# Password is supplied via TF_HTTP_PASSWORD (from Infisical platform-infra/prod: GITLAB_TF_STATE_TOKEN).

terraform {
  backend "http" {}
}
