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
}

run "both_environments_serve_waxtrail_dev" {
  command = plan

  variables {
    environment = "staging"
  }

  assert {
    condition     = can(regex("(?m)^domain_name\\s*=\\s*\"waxtrail\\.dev\"$", file("${path.module}/env/staging.tfvars"))) && can(regex("(?m)^domain_name\\s*=\\s*\"waxtrail\\.dev\"$", file("${path.module}/env/production.tfvars")))
    error_message = "env/staging.tfvars and env/production.tfvars must both set domain_name to waxtrail.dev, the domain registered for Waxtrail."
  }
}

run "production_adopts_the_registrar_zone_and_creates_no_staging_zone" {
  command = plan

  variables {
    environment = "production"
    domain_name = "waxtrail.dev"
  }

  assert {
    condition     = length(aws_route53_zone.apex) == 1 && aws_route53_zone.apex[0].name == "waxtrail.dev"
    error_message = "Production must manage exactly one apex zone, waxtrail.dev."
  }

  assert {
    condition     = aws_route53_zone.apex[0].comment == "HostedZone created by Route53 Registrar"
    error_message = "The apex zone must keep the registrar's comment, or adopting it forces a replacement."
  }

  assert {
    condition     = output.staging_zone_id == null
    error_message = "Production must not create a staging child zone."
  }

  assert {
    condition     = local.default_api_endpoint_disabled == false
    error_message = "Production must keep its default execute-api endpoint while its smoke checks still call it."
  }
}

run "staging_delegates_its_subdomain_once_platform_delivers_the_writer" {
  command = plan

  variables {
    environment            = "staging"
    domain_name            = "waxtrail.dev"
    parent_route53_zone_id = "Z09119392KWZHXQM8H1D2"
    route53_write_role_arn = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation"
    route53_read_role_arn  = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation-Reader"
  }

  assert {
    condition     = length(aws_route53_zone.apex) == 0
    error_message = "Staging must not manage the apex zone; production owns it."
  }

  assert {
    condition     = module.staging_dns.zone_name == "staging.waxtrail.dev"
    error_message = "Staging must create the staging.waxtrail.dev zone."
  }

  assert {
    condition     = local.default_api_endpoint_disabled == true
    error_message = "Staging must turn off its default execute-api endpoint once api.staging.waxtrail.dev serves the API."
  }
}

run "staging_creates_no_zone_before_platform_delivers_the_writer" {
  command = plan

  variables {
    environment = "staging"
  }

  assert {
    condition     = length(aws_route53_zone.apex) == 0 && output.staging_zone_id == null
    error_message = "Without parent_route53_zone_id and route53_write_role_arn, staging must plan no zone at all."
  }

  assert {
    condition     = local.default_api_endpoint_disabled == false
    error_message = "Without a custom domain, staging must keep the default execute-api endpoint, its only hostname."
  }
}

run "a_parent_zone_without_a_writer_is_refused" {
  command = plan

  variables {
    environment            = "staging"
    parent_route53_zone_id = "Z09119392KWZHXQM8H1D2"
  }

  expect_failures = [var.parent_route53_zone_id]
}

run "a_writer_without_a_reader_is_refused" {
  command = plan

  variables {
    environment            = "staging"
    parent_route53_zone_id = "Z09119392KWZHXQM8H1D2"
    route53_write_role_arn = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation"
  }

  expect_failures = [var.route53_read_role_arn]
}
