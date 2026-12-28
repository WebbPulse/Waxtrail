locals {
  apex_zone_enabled = var.environment == "production"
  apex_zone_count   = local.apex_zone_enabled ? 1 : 0

  apex_zone_id = "Z09119392KWZHXQM8H1D2"

  staging_zone_name    = "staging.${var.domain_name}"
  staging_zone_enabled = var.environment == "staging" && var.parent_route53_zone_id != null && var.route53_write_role_arn != null

  environment_zone_enabled = local.apex_zone_enabled || local.staging_zone_enabled
  environment_domain       = local.apex_zone_enabled ? var.domain_name : local.staging_zone_name

  environment_zone_id = local.apex_zone_enabled ? one(aws_route53_zone.apex[*].zone_id) : module.staging_dns.zone_id
}

import {
  for_each = local.apex_zone_enabled ? toset([local.apex_zone_id]) : toset([])

  to = aws_route53_zone.apex[0]
  id = each.value
}

resource "aws_route53_zone" "apex" {
  count = local.apex_zone_count

  name    = var.domain_name
  comment = "HostedZone created by Route53 Registrar"
}

module "staging_dns" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/staging-dns"
  version = "2.83.0"

  providers = {
    aws        = aws
    aws.parent = aws.parent_dns
  }

  enabled        = local.staging_zone_enabled
  zone_name      = local.staging_zone_name
  delegate       = local.staging_zone_enabled
  parent_zone_id = var.parent_route53_zone_id
}
