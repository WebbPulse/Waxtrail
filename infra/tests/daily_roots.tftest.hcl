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

override_module {
  target          = module.daily_root_lambda
  override_during = plan
  outputs = {
    function_name = "waxtrail-staging-daily-root"
    function_arn  = "arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-daily-root"
    role_name     = "waxtrail-staging-daily-root"
  }
}

override_resource {
  target          = aws_kms_key.root_signing
  override_during = plan
  values = {
    arn    = "arn:aws:kms:us-west-2:123456789012:key/11111111-1111-1111-1111-111111111111"
    key_id = "11111111-1111-1111-1111-111111111111"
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

run "daily_root_role_holds_exactly_what_it_needs" {
  command = plan

  assert {
    condition = jsondecode(local.daily_root_runtime_policy).Statement == [
      {
        Sid      = "ListCheckpointBucket"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = ["arn:aws:s3:::waxtrail-staging-checkpoints-123456789012"]
      },
      {
        Sid    = "ReadCheckpointsAndRoots"
        Effect = "Allow"
        Action = ["s3:GetObject"]
        Resource = [
          "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/checkpoints/*",
          "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/roots/*",
        ]
      },
      {
        Sid      = "WriteRoots"
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = ["arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/roots/*"]
      },
      {
        Sid      = "UnwrapTenantKeks"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = ["arn:aws:kms:us-west-2:123456789012:key/00000000-0000-0000-0000-000000000000"]
        Condition = {
          StringEquals = { "kms:EncryptionContext:product" = "waxtrail" }
          Null         = { "kms:EncryptionContext:org_id" = "false" }
        }
      },
      {
        Sid      = "ReadTenantKeks"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Query"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-tenant-keys"]
      },
      {
        Sid      = "SignRoots"
        Effect   = "Allow"
        Action   = ["kms:Sign"]
        Resource = ["arn:aws:kms:us-west-2:123456789012:key/11111111-1111-1111-1111-111111111111"]
        Condition = {
          StringEquals = {
            "kms:SigningAlgorithm" = "ECDSA_SHA_256"
            "kms:MessageType"      = "RAW"
          }
        }
      },
    ]
    error_message = "The daily root role may list the bucket, read checkpoints and roots, write only roots, unwrap and read existing KEKs, and sign with the root key using ECDSA over raw statements; nothing else."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.daily_root_runtime_policy).Statement :
      !anytrue([for resource in statement.Resource : strcontains(resource, "table/waxtrail-staging-main")])
    ])
    error_message = "The daily root role never touches the event table."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      !contains(statement.Action, "kms:Sign") && !contains(statement.Resource, "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/roots/*")
    ])
    error_message = "The checkpoint role may neither sign roots nor write under roots/."
  }

  assert {
    condition = jsondecode(aws_iam_role_policy.daily_root_scheduler.policy).Statement == [
      {
        Sid      = "InvokeDailyRoot"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = ["arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-daily-root"]
      },
    ]
    error_message = "The daily root scheduler role may only invoke the function."
  }

  assert {
    condition = (
      toset(jsondecode(aws_iam_role_policy.github_actions_daily_root_deploy.policy).Statement[0].Action) == toset(["lambda:GetFunctionConfiguration", "lambda:UpdateFunctionCode"])
      && jsondecode(aws_iam_role_policy.github_actions_daily_root_deploy.policy).Statement[0].Resource == ["arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-daily-root"]
      && length(jsondecode(aws_iam_role_policy.github_actions_daily_root_deploy.policy).Statement) == 1
    )
    error_message = "The deploy role may only read and replace the daily root function's code."
  }
}

run "roots_are_signed_by_an_asymmetric_key_once_a_day" {
  command = plan

  assert {
    condition     = aws_kms_key.root_signing.key_usage == "SIGN_VERIFY" && aws_kms_key.root_signing.customer_master_key_spec == "ECC_NIST_P256"
    error_message = "Roots are signed by an ECC P-256 key whose private half never leaves KMS."
  }

  assert {
    condition     = aws_scheduler_schedule.daily_root.schedule_expression == "cron(30 0 * * ? *)" && aws_scheduler_schedule.daily_root.schedule_expression_timezone == "UTC"
    error_message = "The daily root job runs once, shortly after each UTC midnight."
  }

  assert {
    condition     = module.daily_root_lambda.role_name != module.checkpoint_lambda.role_name
    error_message = "The daily root job runs under its own role, not the checkpoint role."
  }

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.daily_root_failures.namespace == "AWS/Lambda"
      && aws_cloudwatch_metric_alarm.daily_root_failures.metric_name == "Errors"
      && aws_cloudwatch_metric_alarm.daily_root_failures.dimensions["FunctionName"] == "waxtrail-staging-daily-root"
      && aws_cloudwatch_metric_alarm.daily_root_failures.threshold == 0
      && aws_cloudwatch_metric_alarm.daily_root_failures.treat_missing_data == "notBreaching"
    )
    error_message = "A failed daily root run must raise the alarm."
  }
}
