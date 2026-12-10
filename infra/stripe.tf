locals {
  stripe_products = {
    pro = {
      name                 = "Waxtrail Pro"
      description          = "Hosted, tamper-evident audit logs: 1M events a month and 1-year retention included."
      tax_code             = "txcd_10103001"
      statement_descriptor = "WAXTRAIL PRO"
      marketing_features = [
        "1M audit events a month included",
        "1-year retention",
        "$15 per extra 1M events",
      ]
    }
    retention_7y = {
      name                 = "Waxtrail 7-year locked retention"
      description          = "Events held for 7 years under compliance-mode retention, billed per event ingested."
      tax_code             = "txcd_10103001"
      statement_descriptor = "WAXTRAIL RETENTION"
    }
  }

  stripe_meters = {
    events = {
      display_name = "Audit events ingested"
      event_name   = "waxtrail_events"
    }
    retention_7y_events = {
      display_name = "Audit events ingested with 7-year retention"
      event_name   = "waxtrail_retention_7y_events"
    }
  }

  stripe_prices = {
    pro_monthly = {
      product     = "pro"
      currency    = "usd"
      nickname    = "Pro, monthly"
      lookup_key  = "pro_monthly"
      unit_amount = 2900
      recurring   = { interval = "month" }
    }
    pro_events = {
      product    = "pro"
      currency   = "usd"
      nickname   = "Pro events, 1M included then $15 per 1M"
      lookup_key = "pro_events"
      tiers_mode = "graduated"
      tiers = [
        { up_to = "1000000", unit_amount = 0 },
        { up_to = "inf", unit_amount_decimal = "0.0015" },
      ]
      recurring = { interval = "month", meter = "events" }
    }
    retention_7y_events = {
      product             = "retention_7y"
      currency            = "usd"
      nickname            = "7-year retention, $5 per 1M events"
      lookup_key          = "retention_7y_events"
      unit_amount_decimal = "0.0005"
      recurring           = { interval = "month", meter = "retention_7y_events" }
    }
  }

  stripe_portal = {
    headline               = "Manage your Waxtrail subscription"
    customer_update_fields = ["email", "address", "tax_id"]
    invoice_history        = true
    payment_method_update  = true
    cancel = {
      enabled              = true
      mode                 = "at_period_end"
      proration_behavior   = "none"
      cancellation_reasons = ["too_expensive", "missing_features", "switched_service", "unused", "other"]
    }
  }
}

module "stripe_billing" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/stripe-billing"
  version = "2.60.0"
  count   = var.stripe_enabled ? 1 : 0

  product           = local.project
  environment       = var.environment
  stripe_account_id = var.stripe_account_id
  live_mode         = var.environment == "production"

  stripe_webhook_url                   = module.tenant_foundation.stripe_webhook_url
  stripe_webhook_secret_parameter_name = module.tenant_foundation.stripe_webhook_secret_parameter_name

  products = local.stripe_products
  meters   = local.stripe_meters
  prices   = local.stripe_prices
  portal   = local.stripe_portal
}
