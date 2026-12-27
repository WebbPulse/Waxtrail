module "staging_access_gate" {
  count = local.staging_gate_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/staging-access-gate"
  version = "2.97.0"

  name           = local.prefix
  cookie_domain  = local.staging_zone_name
  site_host      = local.staging_zone_name
  allowed_emails = var.staging_access_users

  http_api_id       = module.api.api_id
  http_api_attached = true

  ci_reader_parameters = ["origin_verify"]
}
