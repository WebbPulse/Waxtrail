module "staging_access_gate" {
  count = local.staging_gate_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/staging-access-gate"
  version = "2.104.0"

  name           = local.prefix
  cookie_domain  = local.staging_zone_name
  site_host      = local.console_enabled ? local.console_host : local.staging_zone_name
  allowed_emails = var.staging_access_users

  unsigned_document_routes  = local.console_enabled
  viewer_request_handler_js = local.console_enabled ? module.console[0].viewer_request_handler_js : ""

  http_api_id       = module.api.api_id
  http_api_attached = true

  ci_reader_parameters = ["origin_verify", "signing_key"]

  origin_verify_version = 2
}
