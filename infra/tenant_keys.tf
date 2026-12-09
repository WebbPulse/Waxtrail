module "tenant_foundation" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/tenant-foundation"
  version = "2.56.0"

  product     = local.project
  environment = var.environment

  key_service_role_names = [
    module.api_lambda.role_name,
    module.checkpoint_lambda.role_name,
  ]

  tags = local.common_tags
}
