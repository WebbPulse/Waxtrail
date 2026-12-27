locals {
  console_enabled = local.apex_zone_enabled || local.staging_zone_enabled
  console_count   = local.console_enabled ? 1 : 0

  environment_domain = local.apex_zone_enabled ? var.domain_name : local.staging_zone_name
  console_host       = "app.${local.environment_domain}"
}

module "console_certificate" {
  count = local.console_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/acm-certificate"
  version = "2.97.0"

  providers = {
    aws         = aws.use1
    aws.records = aws
  }

  enabled     = true
  domain_name = local.console_host
  zone_id     = local.environment_zone_id
}

module "console" {
  count = local.console_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/spa-frontend"
  version = "2.98.0"

  name = "${local.prefix}-console"

  aliases             = [local.console_host]
  acm_certificate_arn = module.console_certificate[0].certificate_arn

  viewer_request_function = {
    domain            = local.console_host
    canonical_host    = "none"
    prerendered_paths = []
  }

  api_origin = {
    domain_name  = trimprefix(module.api.api_url, "https://")
    path_pattern = "/v1/*"
  }

  security_headers = {
    content_security_policy = {
      mode                    = "enforce"
      style_src_unsafe_inline = false
    }
  }

  access_gate = local.staging_gate_enabled ? merge(module.staging_access_gate[0].spa_frontend_access_gate, {
    signed_path_patterns = ["/assets/*", "/favicon.svg"]
  }) : null

  create_dns_records  = true
  create_aaaa_records = true
  zone_id             = local.environment_zone_id
  dns_records         = { app = local.console_host }
}
