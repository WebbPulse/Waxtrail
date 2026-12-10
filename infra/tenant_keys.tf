locals {
  key_service_role_names = [
    module.api_lambda.role_name,
  ]
}

module "tenant_foundation" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/tenant-foundation"
  version = "2.57.0"

  product     = local.project
  environment = var.environment

  api_base_url = module.api.api_url

  key_service_role_names = local.key_service_role_names

  tags = local.common_tags
}
