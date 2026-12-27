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
}

run "staging_with_the_gate_on_creates_one_gate_on_the_staging_domain" {
  command = plan

  variables {
    environment         = "staging"
    staging_access_gate = true
  }

  assert {
    condition     = length(module.staging_access_gate) == 1
    error_message = "Staging with staging_access_gate true must create exactly one staging access gate."
  }

  assert {
    condition     = module.staging_access_gate[0].cookie_domain == "staging.waxtrail.dev"
    error_message = "The gate must be scoped to staging.waxtrail.dev, the staging zone delegated out of waxtrail.dev."
  }

  assert {
    condition     = alltrue([for route_key in ["POST /v1/events", "POST /v1/auth/token"] : module.api.route_authorizers[route_key] == "NONE"])
    error_message = "Tenant API-key ingest and the token exchange, which other services call, must stay outside the gate."
  }

  assert {
    condition     = alltrue([for route_key, authorizer in module.api.route_authorizers : authorizer == null if !contains(["POST /v1/events", "POST /v1/auth/token"], route_key)])
    error_message = "Every route other than tenant API-key ingest and the token exchange must follow the gate's authorizer."
  }

  assert {
    condition     = toset([for statement in local.github_actions_gate_statements : statement.sid]) == toset(["ReadGateParameters", "DecryptGateParameters", "ReadGateAuthorizerPackage"])
    error_message = "The deploy role the staging e2e assumes must carry the gate's CI reader statements, so the suite can read the x-origin-verify value from SSM."
  }

  assert {
    condition     = one([for statement in local.github_actions_gate_statements : length(statement.resources) if statement.sid == "ReadGateParameters"]) == 3
    error_message = "The deploy role must read exactly the x-origin-verify value, the gate's signing key and that key's id: the suite signs its own gate cookies to open the console."
  }

  assert {
    condition     = output.staging_access_gate_header_name == "x-origin-verify"
    error_message = "Direct API callers must pass the gate with the x-origin-verify header."
  }
}

run "staging_with_the_gate_off_creates_no_gate" {
  command = plan

  variables {
    environment         = "staging"
    staging_access_gate = false
  }

  assert {
    condition     = length(module.staging_access_gate) == 0
    error_message = "staging_access_gate false must create no gate."
  }

  assert {
    condition     = output.staging_access_gate_ssm_parameter_name == null && output.staging_access_gate_user_pool_id == null
    error_message = "Gate outputs must be null when the gate is off."
  }

  assert {
    condition     = length(local.github_actions_gate_statements) == 0
    error_message = "With the gate off the deploy role must carry no gate reader statements."
  }
}

run "production_never_creates_a_gate_even_when_asked" {
  command = plan

  variables {
    environment         = "production"
    staging_access_gate = true
  }

  assert {
    condition     = length(module.staging_access_gate) == 0
    error_message = "Production must never create a staging access gate."
  }

  assert {
    condition     = output.staging_access_gate_header_name == null
    error_message = "Production must expose no gate header."
  }

  assert {
    condition     = length(local.github_actions_gate_statements) == 0
    error_message = "Production's deploy role must carry no gate reader statements."
  }
}

run "a_gate_with_no_users_is_refused" {
  command = plan

  variables {
    environment          = "staging"
    staging_access_gate  = true
    staging_access_users = []
  }

  expect_failures = [var.staging_access_users]
}
