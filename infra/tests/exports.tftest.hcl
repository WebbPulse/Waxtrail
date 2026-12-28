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
  alias = "parent_dns"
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
  target          = module.export_lambda
  override_during = plan
  outputs = {
    function_name = "waxtrail-staging-export"
    function_arn  = "arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-export"
    role_name     = "waxtrail-staging-export"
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

run "export_worker_reads_events_and_writes_only_exports" {
  command = plan

  assert {
    condition = jsondecode(local.export_runtime_policy).Statement == [
      {
        Sid      = "QueryEvents"
        Effect   = "Allow"
        Action   = ["dynamodb:Query"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-main/index/*"]
      },
      {
        Sid      = "ReadEvents"
        Effect   = "Allow"
        Action   = ["dynamodb:BatchGetItem"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-main"]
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
        Sid      = "ListExports"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = ["arn:aws:s3:::waxtrail-staging-exports-123456789012"]
      },
      {
        Sid      = "ReadAndWriteExports"
        Effect   = "Allow"
        Action   = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:PutObject"]
        Resource = ["arn:aws:s3:::waxtrail-staging-exports-123456789012/exports/*"]
      },
      {
        Sid      = "EncryptExports"
        Effect   = "Allow"
        Action   = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource = ["arn:aws:kms:us-west-2:123456789012:key/00000000-0000-0000-0000-000000000000"]
        Condition = {
          StringEquals = {
            "kms:ViaService"                   = "s3.us-west-2.amazonaws.com"
            "kms:EncryptionContext:aws:s3:arn" = "arn:aws:s3:::waxtrail-staging-exports-123456789012"
          }
        }
      },
    ]
    error_message = "The export worker may read events, open existing KEKs and read and write export objects; nothing else."
  }

  assert {
    condition = [
      for statement in jsondecode(local.api_runtime_policy).Statement :
      { action = statement.Action, resource = statement.Resource }
      if startswith(statement.Sid, "Exports")
      ] == [
      { action = ["s3:ListBucket"], resource = ["arn:aws:s3:::waxtrail-staging-exports-123456789012"] },
      { action = ["s3:GetObject"], resource = ["arn:aws:s3:::waxtrail-staging-exports-123456789012/exports/*"] },
      { action = ["s3:PutObject"], resource = ["arn:aws:s3:::waxtrail-staging-exports-123456789012/exports/*/status.json"] },
      { action = ["kms:Decrypt", "kms:GenerateDataKey"], resource = ["arn:aws:kms:us-west-2:123456789012:key/00000000-0000-0000-0000-000000000000"] },
      { action = ["lambda:InvokeFunction"], resource = ["arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-export"] },
    ]
    error_message = "The API may read exports, write only their status and start only the export worker."
  }

  assert {
    condition = [
      for statement in jsondecode(local.api_runtime_policy).Statement : statement.Condition
      if statement.Sid == "ExportsEncrypt"
      ] == [
      {
        StringEquals = {
          "kms:ViaService"                   = "s3.us-west-2.amazonaws.com"
          "kms:EncryptionContext:aws:s3:arn" = "arn:aws:s3:::waxtrail-staging-exports-123456789012"
        }
      },
    ]
    error_message = "The API may use the pooled key for exports only through S3 and only for the exports bucket."
  }

  assert {
    condition = (
      toset(jsondecode(aws_iam_role_policy.github_actions_export_deploy.policy).Statement[0].Action) == toset(["lambda:GetFunctionConfiguration", "lambda:UpdateFunctionCode"])
      && jsondecode(aws_iam_role_policy.github_actions_export_deploy.policy).Statement[0].Resource == ["arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-export"]
      && length(jsondecode(aws_iam_role_policy.github_actions_export_deploy.policy).Statement) == 1
    )
    error_message = "The deploy role may only read and replace the export function's code."
  }
}

run "exports_are_private_and_expire_in_a_day" {
  command = plan

  assert {
    condition = (
      aws_s3_bucket_public_access_block.exports.block_public_acls
      && aws_s3_bucket_public_access_block.exports.block_public_policy
      && aws_s3_bucket_public_access_block.exports.ignore_public_acls
      && aws_s3_bucket_public_access_block.exports.restrict_public_buckets
    )
    error_message = "The exports bucket blocks every form of public access."
  }

  assert {
    condition = alltrue([
      for rule in aws_s3_bucket_server_side_encryption_configuration.exports.rule :
      rule.bucket_key_enabled
      && rule.apply_server_side_encryption_by_default[0].sse_algorithm == "aws:kms"
      && rule.apply_server_side_encryption_by_default[0].kms_master_key_id == "arn:aws:kms:us-west-2:123456789012:key/00000000-0000-0000-0000-000000000000"
    ])
    error_message = "Exports hold decrypted events, so they are encrypted under the pooled tenant key."
  }

  assert {
    condition = (
      aws_s3_bucket_lifecycle_configuration.exports.rule[0].status == "Enabled"
      && aws_s3_bucket_lifecycle_configuration.exports.rule[0].expiration[0].days == 1
    )
    error_message = "Exports are plaintext, so they expire after a day."
  }
}
