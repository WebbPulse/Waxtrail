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
  target          = module.dynamodb
  override_during = plan
  outputs = {
    stream_arns = {
      main = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-main/stream/2026-01-01T00:00:00.000"
    }
    table_arns = {
      main        = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-main"
      api-keys    = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-api-keys"
      rate-limits = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-rate-limits"
    }
    table_names = {
      main        = "waxtrail-staging-main"
      api-keys    = "waxtrail-staging-api-keys"
      rate-limits = "waxtrail-staging-rate-limits"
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
  target          = module.webhook_queue
  override_during = plan
  outputs = {
    queue_arn              = "arn:aws:sqs:us-west-2:123456789012:waxtrail-staging-webhook-deliveries"
    queue_url              = "https://sqs.us-west-2.amazonaws.com/123456789012/waxtrail-staging-webhook-deliveries"
    queue_name             = "waxtrail-staging-webhook-deliveries"
    dead_letter_queue_arn  = "arn:aws:sqs:us-west-2:123456789012:waxtrail-staging-webhook-deliveries-dlq"
    dead_letter_queue_url  = "https://sqs.us-west-2.amazonaws.com/123456789012/waxtrail-staging-webhook-deliveries-dlq"
    dead_letter_queue_name = "waxtrail-staging-webhook-deliveries-dlq"
  }
}

variables {
  environment               = "staging"
  aws_account_id            = "123456789012"
  checkpoint_retention_days = 1
}

run "webhook_workers_hold_only_what_they_use" {
  command = plan

  assert {
    condition = jsondecode(local.webhook_fanout_runtime_policy).Statement == [
      {
        Sid      = "ListDestinations"
        Effect   = "Allow"
        Action   = ["dynamodb:Query"]
        Resource = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-main"]
        Condition = {
          "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["T#*"] }
          Null                      = { "dynamodb:LeadingKeys" = "false" }
        }
      },
      {
        Sid      = "QueueDeliveries"
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = ["arn:aws:sqs:us-west-2:123456789012:waxtrail-staging-webhook-deliveries"]
      },
    ]
    error_message = "The fan-out worker may list destinations and queue deliveries. It may not read events or use a key."
  }

  assert {
    condition = jsondecode(local.webhook_delivery_runtime_policy).Statement == [
      {
        Sid      = "ReadEventsAndDestinations"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem"]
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
        Sid      = "SpaceOutRetries"
        Effect   = "Allow"
        Action   = ["sqs:ChangeMessageVisibility"]
        Resource = ["arn:aws:sqs:us-west-2:123456789012:waxtrail-staging-webhook-deliveries"]
      },
    ]
    error_message = "The delivery worker may read one item at a time, open existing KEKs and delay its own retries. It writes nothing."
  }

  assert {
    condition = (
      toset(jsondecode(aws_iam_role_policy.github_actions_webhook_deploy.policy).Statement[0].Action) == toset(["lambda:GetFunctionConfiguration", "lambda:UpdateFunctionCode"])
      && toset(jsondecode(aws_iam_role_policy.github_actions_webhook_deploy.policy).Statement[0].Resource) == toset([
        "arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-webhook-fanout",
        "arn:aws:lambda:us-west-2:123456789012:function:waxtrail-staging-webhook-delivery",
      ])
      && length(jsondecode(aws_iam_role_policy.github_actions_webhook_deploy.policy).Statement) == 1
    )
    error_message = "The deploy role may only read and replace the two webhook functions' code."
  }
}

run "only_new_events_reach_the_fanout" {
  command = plan

  assert {
    condition = local.webhook_event_filter == {
      eventName = ["INSERT"]
      dynamodb = {
        Keys = {
          PK = { S = [{ prefix = "S#" }] }
          SK = { S = [{ prefix = "E#" }] }
        }
      }
    }
    error_message = "The stream also carries heads, marks and facets. Only a new event starts a delivery."
  }
}
