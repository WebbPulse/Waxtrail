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
  target          = module.dynamodb
  override_during = plan
  outputs = {
    table_arns = {
      main          = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-main"
      api-keys      = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-api-keys"
      rate-limits   = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-rate-limits"
      org-directory = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-directory"
      org-members   = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-members"
    }
    table_names = {
      main          = "waxtrail-staging-main"
      api-keys      = "waxtrail-staging-api-keys"
      rate-limits   = "waxtrail-staging-rate-limits"
      org-directory = "waxtrail-staging-org-directory"
      org-members   = "waxtrail-staging-org-members"
    }
  }
}

override_module {
  target          = module.tenant_foundation
  override_during = plan
  outputs = {
    pooled_key_arn      = "arn:aws:kms:us-west-2:123456789012:key/00000000-0000-0000-0000-000000000000"
    key_store_table_arn = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-tenant-keys"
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

run "staging_deploy_role_trusts_only_the_staging_environment" {
  command = plan

  variables {
    environment = "staging"
  }

  assert {
    condition     = local.github_actions_deploy_subjects == ["repo:WebbPulse@185014056/Waxtrail@1489611435:environment:staging"]
    error_message = "The staging deploy role must trust exactly the staging GitHub Environment and nothing else."
  }
}

run "production_deploy_role_trusts_only_the_production_environment" {
  command = plan

  variables {
    environment = "production"
  }

  assert {
    condition     = local.github_actions_deploy_subjects == ["repo:WebbPulse@185014056/Waxtrail@1489611435:environment:production"]
    error_message = "The production deploy role must trust exactly the production GitHub Environment and nothing else."
  }
}

run "staging_deploy_role_reads_only_the_isolation_tenants" {
  command = plan

  variables {
    environment = "staging"
  }

  assert {
    condition     = one(local.github_actions_isolation_statements).actions == ["ssm:GetParameter"] && one(local.github_actions_isolation_statements).resources == ["arn:aws:ssm:us-west-2:123456789012:parameter/waxtrail-staging/e2e-isolation/*"]
    error_message = "The staging e2e role must read the isolation test tenants' parameters and no others."
  }
}

run "production_deploy_role_reads_no_isolation_tenants" {
  command = plan

  variables {
    environment = "production"
  }

  assert {
    condition     = length(local.github_actions_isolation_statements) == 0
    error_message = "Production has no isolation test tenants, so its role must not be granted any."
  }
}

run "staging_deploy_role_signs_only_with_the_staging_sign_in_key" {
  command = plan

  variables {
    environment            = "staging"
    parent_route53_zone_id = "Z09119392KWZHXQM8H1D2"
    route53_write_role_arn = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation"
    route53_read_role_arn  = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation-Reader"
  }

  assert {
    condition     = toset(one(local.github_actions_sign_in_statements).actions) == toset(["kms:GetPublicKey", "kms:Sign"]) && one(local.github_actions_sign_in_statements).resources == ["arn:aws:kms:us-west-2:123456789012:key/33333333-3333-3333-3333-333333333333"]
    error_message = "The staging e2e role may sign its admin token with the issuer's key and no other."
  }

  assert {
    condition     = local.identity_api_environment.IDENTITY_EPHEMERAL_USERS_ENABLED == "true"
    error_message = "Staging must let the e2e run create the user it signs in as."
  }
}

run "production_deploy_role_cannot_sign_and_no_route_creates_users" {
  command = plan

  variables {
    environment = "production"
  }

  assert {
    condition     = length(local.github_actions_sign_in_statements) == 0
    error_message = "The production deploy role must not be able to sign a token."
  }

  assert {
    condition     = local.identity_api_environment.IDENTITY_EPHEMERAL_USERS_ENABLED == "false" && length([for route in local.api_routes : route if strcontains(route, "/e2e/")]) == 0
    error_message = "Production must not serve or route the e2e user routes."
  }
}
