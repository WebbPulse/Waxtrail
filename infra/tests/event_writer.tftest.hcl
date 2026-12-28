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

run "event_table_is_append_only_for_every_writer" {
  command = plan

  assert {
    condition = alltrue([
      for statement in jsondecode(local.api_runtime_policy).Statement :
      length(setintersection(toset(statement.Action), toset(local.forbidden_event_actions))) == 0
      if statement.Sid == "MainTable"
    ])
    error_message = "The API role may not update or delete event items: only GetItem and PutItem write the main table."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      length(setintersection(toset(statement.Action), setsubtract(toset(local.forbidden_event_actions), ["dynamodb:DeleteItem"]))) == 0
    ])
    error_message = "The checkpoint role may not update event items or delete them in bulk."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      !contains(statement.Action, "dynamodb:PutItem")
    ])
    error_message = "The checkpoint role may not put any item: a PutItem on the event table could overwrite events, idempotency markers or heads."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      try(statement.Condition["ForAllValues:StringLike"]["dynamodb:LeadingKeys"], []) == ["D#*"]
      if contains(statement.Action, "dynamodb:DeleteItem")
    ])
    error_message = "Every DeleteItem the checkpoint role holds must be limited to dirty-mark items, whose keys start with D#."
  }

  assert {
    condition = length([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement : statement
      if contains(statement.Action, "dynamodb:DeleteItem")
    ]) == 1
    error_message = "The checkpoint role clears dirty marks through exactly one DeleteItem statement."
  }

  assert {
    condition     = toset(local.event_writer_actions) == toset(["dynamodb:GetItem", "dynamodb:PutItem"])
    error_message = "The event writer actions changed; an append-only table needs only GetItem and PutItem."
  }
}

run "checkpoint_bucket_is_compliance_locked_from_creation" {
  command = plan

  assert {
    condition     = aws_s3_bucket.checkpoints.object_lock_enabled == true
    error_message = "Object Lock must be enabled when the checkpoint bucket is created."
  }

  assert {
    condition     = one(one(aws_s3_bucket_object_lock_configuration.checkpoints.rule).default_retention).mode == "COMPLIANCE"
    error_message = "Checkpoints must be held in compliance mode, which not even the root user can lift."
  }

  assert {
    condition     = one(one(aws_s3_bucket_object_lock_configuration.checkpoints.rule).default_retention).days == 1
    error_message = "The default retention must come from checkpoint_retention_days."
  }

  assert {
    condition = anytrue([
      for statement in data.aws_iam_policy_document.checkpoints_bucket.statement :
      statement.effect == "Deny"
      && toset(statement.actions) == toset(["s3:PutObject"])
      && contains(statement.resources, "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012/*")
      && anytrue([for condition in statement.condition : condition.test == "Null" && condition.variable == "s3:if-none-match" && toset(condition.values) == toset(["true"])])
      && anytrue([for principal in statement.principals : principal.type == "*" && contains(principal.identifiers, "*")])
    ])
    error_message = "The bucket policy must deny any PutObject that does not carry If-None-Match, so no principal can write over a checkpoint."
  }

  assert {
    condition     = aws_scheduler_schedule.checkpoint.schedule_expression == "rate(15 minutes)"
    error_message = "The checkpoint job runs every 15 minutes by default."
  }
}

run "retention_days_must_be_whole_and_positive" {
  command = plan

  variables {
    checkpoint_retention_days = 0
  }

  expect_failures = [var.checkpoint_retention_days]
}

run "checkpoint_role_cannot_shred_tenants" {
  command = plan

  assert {
    condition     = local.key_service_role_names == [module.api_lambda.role_name]
    error_message = "Only the API role holds the module's key-service policy, which can delete KEK rows; the checkpoint role gets its own narrower one."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      !contains(statement.Resource, module.tenant_foundation.key_store_table_arn) || length(setintersection(toset(statement.Action), toset(["dynamodb:DeleteItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:BatchWriteItem", "dynamodb:PartiQLInsert", "dynamodb:PartiQLUpdate", "dynamodb:PartiQLDelete", "dynamodb:*"]))) == 0
    ])
    error_message = "The checkpoint role may only read the key store: it can neither create, overwrite nor delete a KEK row."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      !contains(statement.Action, "kms:RotateKeyOnDemand") && !contains(statement.Action, "kms:GenerateDataKeyWithoutPlaintext") && !contains(statement.Action, "kms:*")
    ])
    error_message = "The checkpoint role may only unwrap existing KEKs: it may not mint new ones or rotate the pooled key."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      try(statement.Condition.StringEquals["kms:EncryptionContext:product"], "") == "waxtrail" && try(statement.Condition.Null["kms:EncryptionContext:org_id"], "") == "false"
      if anytrue([for action in statement.Action : startswith(action, "kms:")])
    ])
    error_message = "The checkpoint role's KMS use must be bound to this product and to an org."
  }
}

run "failed_checkpoints_raise_an_alarm" {
  command = plan

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.checkpoint_failures.namespace == "Waxtrail"
      && aws_cloudwatch_metric_alarm.checkpoint_failures.metric_name == "CheckpointFailed"
      && aws_cloudwatch_metric_alarm.checkpoint_failures.dimensions["Environment"] == "staging"
      && aws_cloudwatch_metric_alarm.checkpoint_failures.statistic == "Sum"
    )
    error_message = "The alarm must watch the CheckpointFailed count the checkpoint job emits for this environment."
  }

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.checkpoint_failures.threshold == 0
      && aws_cloudwatch_metric_alarm.checkpoint_failures.comparison_operator == "GreaterThanThreshold"
      && aws_cloudwatch_metric_alarm.checkpoint_failures.evaluation_periods == 1
    )
    error_message = "A single failed checkpoint in one run must raise the alarm."
  }

  assert {
    condition     = aws_cloudwatch_metric_alarm.checkpoint_failures.period == 900 && aws_cloudwatch_metric_alarm.checkpoint_failures.treat_missing_data == "notBreaching"
    error_message = "The alarm period follows the checkpoint interval, and a quiet run that emits nothing is not a failure."
  }
}

run "unrecorded_key_revocations_raise_an_alarm" {
  command = plan

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.unrecorded_key_revocations.namespace == "Waxtrail"
      && aws_cloudwatch_metric_alarm.unrecorded_key_revocations.metric_name == "KeyRevocationUnrecorded"
      && aws_cloudwatch_metric_alarm.unrecorded_key_revocations.dimensions["Environment"] == "staging"
      && aws_cloudwatch_metric_alarm.unrecorded_key_revocations.statistic == "Sum"
    )
    error_message = "The alarm must watch the KeyRevocationUnrecorded count the API emits for this environment."
  }

  assert {
    condition = (
      aws_cloudwatch_metric_alarm.unrecorded_key_revocations.threshold == 0
      && aws_cloudwatch_metric_alarm.unrecorded_key_revocations.comparison_operator == "GreaterThanThreshold"
      && aws_cloudwatch_metric_alarm.unrecorded_key_revocations.evaluation_periods == 1
      && aws_cloudwatch_metric_alarm.unrecorded_key_revocations.treat_missing_data == "notBreaching"
    )
    error_message = "One unrecorded revocation must raise the alarm, and none at all must not."
  }
}
