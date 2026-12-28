locals {
  production_alarms          = var.environment == "production"
  request_log_retention_days = local.production_alarms ? 30 : 7
}

module "alarms" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/api-alarms"
  version = "2.97.0"

  name_prefix         = local.prefix
  notification_emails = ["tyler@webbpulse.com"]

  http_api_id             = module.api.api_id
  http_api_alarms_enabled = local.production_alarms

  alarms = {
    api_5xx                  = local.production_alarms
    lambda_account_errors    = local.production_alarms
    lambda_account_throttles = local.production_alarms
  }
}
