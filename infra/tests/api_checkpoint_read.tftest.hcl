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

override_module {
  target          = module.export_lambda
  override_during = plan
  outputs = {
    function_name = "waxtrail-staging-export"
    function_arn  = "arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-export"
    role_name     = "waxtrail-staging-export"
  }
}

override_resource {
  target          = aws_s3_bucket.exports
  override_during = plan
  values = {
    id  = "waxtrail-staging-exports-123456789012"
    arn = "arn:aws:s3:::waxtrail-staging-exports-123456789012"
  }
}

variables {
  environment               = "staging"
  aws_account_id            = "123456789012"
  checkpoint_retention_days = 1
}

run "api_role_only_reads_checkpoints_and_daily_roots" {
  command = plan

  assert {
    condition = alltrue(flatten([
      for statement in jsondecode(local.api_runtime_policy).Statement : [
        for action in flatten([statement.Action]) : contains(["s3:GetObject", "s3:ListBucket"], action)
      ] if anytrue([for action in flatten([statement.Action]) : startswith(action, "s3:")]) && !alltrue([for resource in flatten([statement.Resource]) : startswith(resource, "arn:aws:s3:::waxtrail-staging-exports-123456789012")])
    ]))
    error_message = "The API role may only list and read outside the exports bucket: it may never write, overwrite or delete a checkpoint or daily root."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.api_runtime_policy).Statement :
      alltrue([for resource in flatten([statement.Resource]) : contains([
        "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/checkpoints/*",
        "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/roots/*",
      ], resource)])
      if contains(flatten([statement.Action]), "s3:GetObject") && !alltrue([for resource in flatten([statement.Resource]) : startswith(resource, "arn:aws:s3:::waxtrail-staging-exports-123456789012")])
    ])
    error_message = "The API role may read only objects under the checkpoints/ and roots/ prefixes, apart from exports."
  }

  assert {
    condition = [
      for statement in jsondecode(local.api_runtime_policy).Statement : statement
      if anytrue([for resource in flatten([statement.Resource]) : strcontains(resource, "/roots/")])
      ] == [{
        Sid      = "DailyRootsRead"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/roots/*"]
    }]
    error_message = "Exactly one API role statement may touch roots/: s3:GetObject on roots/* and nothing else."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.api_runtime_policy).Statement :
      try(statement.Condition.StringLike["s3:prefix"], []) == ["checkpoints/*"]
      if contains(flatten([statement.Action]), "s3:ListBucket") && !alltrue([for resource in flatten([statement.Resource]) : startswith(resource, "arn:aws:s3:::waxtrail-staging-exports-123456789012")])
    ])
    error_message = "The API role may list only the checkpoints/ prefix, apart from exports."
  }
}

run "api_role_only_reads_who_belongs_to_a_tenant" {
  command = plan

  assert {
    condition = {
      for statement in jsondecode(local.api_runtime_policy).Statement : statement.Sid => statement
      if anytrue([
        for resource in flatten([statement.Resource]) :
        resource == "*" || can(regex("^arn:aws:dynamodb:.*table/(waxtrail-staging-org-|[^/]*[*])", resource))
      ])
      } == {
      OrgDirectoryRead = {
        Sid      = "OrgDirectoryRead"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Query"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-directory"]
      }
      OrgMembersRead = {
        Sid      = "OrgMembersRead"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-members"]
      }
    }
    error_message = "The API role may only read the org tables: writing one would let it make anyone a tenant's owner."
  }
}
