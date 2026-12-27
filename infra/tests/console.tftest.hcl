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

  mock_data "aws_kms_alias" {
    defaults = {
      target_key_arn = "arn:aws:kms:us-west-2:123456789012:key/11111111-1111-1111-1111-111111111111"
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

override_resource {
  target          = module.staging_access_gate[0].aws_apigatewayv2_authorizer.origin_verify
  override_during = plan
  values = {
    id = "gate01"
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
  target          = aws_s3_bucket.checkpoints
  override_during = plan
  values = {
    id  = "waxtrail-staging-checkpoints-123456789012"
    arn = "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012"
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
  staging_access_users      = ["owner@example.com"]
  domain_name               = "waxtrail.dev"
}

run "production_serves_the_console_and_its_api_from_one_host" {
  command = plan

  variables {
    environment = "production"
  }

  assert {
    condition     = output.console_url == "https://app.waxtrail.dev"
    error_message = "Production must serve the console at app.waxtrail.dev and leave the apex for the landing page."
  }

  assert {
    condition     = output.api_url == "https://api.waxtrail.dev"
    error_message = "Production must serve the API at api.waxtrail.dev."
  }

  assert {
    condition     = module.console[0].content_security_policy.mode == "enforce" && !strcontains(module.console[0].content_security_policy.value, "unsafe-")
    error_message = "The console's content policy must be enforced and allow no inline script or style."
  }

  assert {
    condition     = strcontains(module.console[0].content_security_policy.value, "connect-src 'self';") && strcontains(module.console[0].content_security_policy.value, "frame-ancestors 'none'")
    error_message = "The console may call its own origin only, and no page may frame it."
  }
}

run "staging_puts_the_console_behind_the_gate" {
  command = plan

  variables {
    environment            = "staging"
    staging_access_gate    = true
    parent_route53_zone_id = "Z09119392KWZHXQM8H1D2"
    route53_write_role_arn = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation"
    route53_read_role_arn  = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation-Reader"
  }

  assert {
    condition     = output.console_url == "https://app.staging.waxtrail.dev"
    error_message = "Staging must serve the console at app.staging.waxtrail.dev."
  }

  assert {
    condition     = output.api_url == "https://api.staging.waxtrail.dev"
    error_message = "Staging must serve the API at api.staging.waxtrail.dev."
  }

  assert {
    condition     = local.workload_audience == "https://api.staging.waxtrail.dev"
    error_message = "A workload must sign its proof for the environment's own API host."
  }

  assert {
    condition     = length(module.staging_access_gate) == 1 && module.staging_access_gate[0].cookie_domain == "staging.waxtrail.dev"
    error_message = "The staging console must sit behind the staging gate, whose cookie reaches the console host."
  }
}

run "staging_serves_no_console_before_its_zone_exists" {
  command = plan

  variables {
    environment         = "staging"
    staging_access_gate = true
  }

  assert {
    condition     = length(module.console) == 0 && output.console_url == null && local.api_host == null
    error_message = "Without a hosted zone there is no hostname or certificate, so neither a console nor an API hostname may be planned."
  }
}
