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

override_resource {
  target          = aws_route53_zone.apex
  override_during = plan
  values = {
    zone_id      = "Z09119392KWZHXQM8H1D2"
    name_servers = ["ns-1.awsdns-00.com"]
  }
}

override_resource {
  target          = module.alarms.aws_sns_topic.alarms
  override_during = plan
  values = {
    arn = "arn:aws:sns:us-west-2:123456789012:waxtrail-alarms"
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

run "every_alarm_notifies_someone" {
  command = plan

  variables {
    environment = "production"
  }

  assert {
    condition = alltrue([
      for alarm in [
        aws_cloudwatch_metric_alarm.checkpoint_failures,
        aws_cloudwatch_metric_alarm.daily_root_failures,
        aws_cloudwatch_metric_alarm.export_failures,
        aws_cloudwatch_metric_alarm.rate_limit_failures["ingest"],
        aws_cloudwatch_metric_alarm.rate_limit_failures["export"],
        aws_cloudwatch_metric_alarm.rate_limit_failures["verify-run"],
        aws_cloudwatch_metric_alarm.rate_limit_failures["workload-token"],
        aws_cloudwatch_metric_alarm.unrecorded_key_revocations,
        aws_cloudwatch_metric_alarm.identity_purge_failures[0],
      ] : alarm.alarm_actions == toset([module.alarms.sns_topic_arn])
    ])
    error_message = "Checkpoint, daily root, export, rate limit, unrecorded revocation and identity purge alarms must publish to the alarm topic."
  }

  assert {
    condition = alltrue([
      for name in fileset(path.module, "*.tf") :
      length(regexall("resource \"aws_cloudwatch_metric_alarm\"", file("${path.module}/${name}"))) == length(regexall("(?m)^  alarm_actions\\s*=", file("${path.module}/${name}")))
    ])
    error_message = "Every alarm in infra must set alarm_actions, or it changes state and nobody is told."
  }

  assert {
    condition     = local.request_log_retention_days == 30
    error_message = "Production must keep API logs for 30 days: a revocation whose audit event failed is named only there."
  }
}
