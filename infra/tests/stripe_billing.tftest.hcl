mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }

  mock_data "aws_region" {
    defaults = {
      region = "us-west-2"
    }
  }

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

mock_provider "aws" {
  alias           = "use1"
  override_during = plan

  mock_resource "aws_acm_certificate" {
    defaults = {
      arn = "arn:aws:acm:us-east-1:123456789012:certificate/11111111-1111-1111-1111-111111111111"
      domain_validation_options = [
        {
          domain_name           = "app.waxtrail.dev"
          resource_record_name  = "_validation.app.waxtrail.dev."
          resource_record_type  = "CNAME"
          resource_record_value = "_validation.acm-validations.aws."
        },
      ]
    }
  }
}

mock_provider "aws" {
  alias = "parent_dns"
}

mock_provider "stripe" {}

override_data {
  target          = module.api_lambda.data.aws_lambda_function.api_live
  override_during = plan
  values = {
    version = "$LATEST"
  }
}

override_module {
  target          = module.identity
  override_during = plan
  outputs = {
    active_signing_key_arn = "arn:aws:kms:us-west-2:123456789012:key/33333333-3333-3333-3333-333333333333"
    identity_environment = {
      IDENTITY_ISSUER = "https://api.staging.waxtrail.dev/v1/identity"
    }
  }
}

override_module {
  target          = module.identity_users
  override_during = plan
  outputs = {
    stream_arns = {
      users = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-users/stream/2026-01-01T00:00:00.000"
    }
    table_arns_list = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-users"]
  }
}

override_module {
  target          = module.tenant_foundation
  override_during = plan
  outputs = {
    pooled_key_arn                       = "arn:aws:kms:us-west-2:123456789012:key/00000000-0000-0000-0000-000000000000"
    key_store_table_arn                  = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-tenant-keys"
    stripe_webhook_url                   = "https://abc123.execute-api.us-west-2.amazonaws.com/billing/stripe/webhook"
    stripe_webhook_secret_parameter_name = "/waxtrail/staging/stripe/webhook-signing-secret"
  }
}

override_resource {
  target          = aws_s3_bucket.checkpoints
  override_during = plan
  values = {
    id  = "waxtrail-staging-checkpoints-123456789012"
    arn = "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012"
  }
}

override_resource {
  target          = aws_route53_zone.apex
  override_during = plan
  values = {
    zone_id      = "Z09119392KWZHXQM8H1D2"
    name_servers = ["ns-1.awsdns-00.com"]
  }
}

override_resource {
  target          = module.api_certificate.aws_acm_certificate.this
  override_during = plan
  values = {
    arn = "arn:aws:acm:us-west-2:123456789012:certificate/22222222-2222-2222-2222-222222222222"
    domain_validation_options = [
      {
        domain_name           = "api.waxtrail.dev"
        resource_record_name  = "_validation.api.waxtrail.dev."
        resource_record_type  = "CNAME"
        resource_record_value = "_validation.acm-validations.aws."
      },
    ]
  }
}

variables {
  aws_account_id            = "123456789012"
  checkpoint_retention_days = 1
}

run "staging_declares_the_pro_plan_and_its_metered_prices" {
  command = plan

  variables {
    environment    = "staging"
    stripe_enabled = true
    stripe_api_key = "rk_test_0000000000000000"
  }

  assert {
    condition     = length(module.stripe_billing) == 1
    error_message = "Staging must declare Waxtrail's Stripe objects in test mode."
  }

  assert {
    condition     = local.stripe_prices.pro_monthly.unit_amount == 2900 && local.stripe_prices.pro_monthly.currency == "usd" && local.stripe_prices.pro_monthly.recurring.interval == "month" && try(local.stripe_prices.pro_monthly.recurring.meter, null) == null
    error_message = "Pro must be a flat, licensed $29.00 USD monthly price."
  }

  assert {
    condition = (
      local.stripe_prices.pro_events.currency == "usd" &&
      local.stripe_prices.pro_events.recurring.interval == "month" &&
      local.stripe_prices.pro_events.recurring.meter == "events" &&
      local.stripe_prices.pro_events.tiers_mode == "graduated" &&
      local.stripe_prices.pro_events.tiers[0].up_to == "1000000" &&
      local.stripe_prices.pro_events.tiers[0].unit_amount == 0 &&
      local.stripe_prices.pro_events.tiers[1].up_to == "inf" &&
      tonumber(local.stripe_prices.pro_events.tiers[1].unit_amount_decimal) * 1000000 == 1500
    )
    error_message = "Pro events must include the first 1M events a month and bill $15.00 USD per extra 1M, metered on the events meter."
  }

  assert {
    condition = (
      local.stripe_prices.retention_7y_events.currency == "usd" &&
      local.stripe_prices.retention_7y_events.recurring.interval == "month" &&
      local.stripe_prices.retention_7y_events.recurring.meter == "retention_7y_events" &&
      tonumber(local.stripe_prices.retention_7y_events.unit_amount_decimal) * 1000000 == 500
    )
    error_message = "7-year retention must bill $5.00 USD per 1M events ingested, metered on the retention_7y_events meter."
  }

  assert {
    condition     = length(local.stripe_prices) == 3
    error_message = "Waxtrail's Stripe shape is one flat monthly price and two metered prices."
  }

  assert {
    condition = output.stripe_meter_event_names == {
      events              = "waxtrail_events"
      retention_7y_events = "waxtrail_retention_7y_events"
    }
    error_message = "The billing meters must be the events meter and the 7-year retention events meter."
  }

  assert {
    condition     = alltrue([for meter in values(local.stripe_meters) : try(meter.aggregation, "sum") == "sum"])
    error_message = "Both meters must sum the event counts the billing code reports."
  }

  assert {
    condition = output.stripe_price_lookup_keys == {
      pro_monthly         = "pro_monthly"
      pro_events          = "pro_events"
      retention_7y_events = "retention_7y_events"
    }
    error_message = "Every price needs the lookup key the billing code resolves it by."
  }
}

run "production_creates_no_stripe_object_while_the_account_is_unactivated" {
  command = plan

  variables {
    environment = "production"
  }

  assert {
    condition     = length(module.stripe_billing) == 0
    error_message = "Production must create no Stripe object by default."
  }

  assert {
    condition     = can(regex("(?m)^stripe_enabled\\s*=\\s*false$", file("${path.module}/env/production.tfvars")))
    error_message = "env/production.tfvars must keep stripe_enabled false until the Stripe account is activated (OWN-6)."
  }

  assert {
    condition     = output.stripe_price_lookup_keys == {} && output.stripe_meter_event_names == {} && output.stripe_portal_configuration_id == null
    error_message = "Production must expose no Stripe ids while Stripe is off."
  }
}

run "enabling_stripe_without_a_key_is_refused" {
  command = plan

  variables {
    environment    = "staging"
    stripe_enabled = true
  }

  expect_failures = [var.stripe_enabled]
}

run "staging_refuses_a_live_mode_key" {
  command = plan

  variables {
    environment    = "staging"
    stripe_enabled = true
    stripe_api_key = "rk_live_0000000000000000"
  }

  expect_failures = [var.stripe_api_key]
}

run "a_standard_secret_key_is_refused" {
  command = plan

  variables {
    environment    = "staging"
    stripe_enabled = true
    stripe_api_key = "sk_test_0000000000000000"
  }

  expect_failures = [var.stripe_api_key]
}
