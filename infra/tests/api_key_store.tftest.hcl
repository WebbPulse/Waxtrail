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

variables {
  environment               = "staging"
  aws_account_id            = "123456789012"
  checkpoint_retention_days = 1
}

run "api_role_key_store_extras_are_limited_to_the_key_store" {
  command = plan

  assert {
    condition = jsondecode(local.api_key_store_policy).Statement == [
      {
        Sid      = "CheckShredTombstoneOnKekCreate"
        Effect   = "Allow"
        Action   = ["dynamodb:ConditionCheckItem"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-tenant-keys"]
      },
      {
        Sid      = "BatchDeleteKekVersionsOnShred"
        Effect   = "Allow"
        Action   = ["dynamodb:BatchWriteItem"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-tenant-keys"]
      },
    ]
    error_message = "Beyond the module's grant, the API role may only condition-check and batch-write the tenant key store."
  }

  assert {
    condition     = aws_iam_role_policy.api_key_store.policy == local.api_key_store_policy
    error_message = "The key store grant must be the reviewed policy."
  }
}
