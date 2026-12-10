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

override_module {
  target          = module.dynamodb
  override_during = plan
  outputs = {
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
      length(setintersection(toset(statement.Action), toset(local.forbidden_event_actions))) == 0
    ])
    error_message = "The checkpoint role may not update or delete event items."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      try(toset(statement.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"]), toset([])) == toset(local.clean_head_attributes)
      if contains(statement.Action, "dynamodb:PutItem") && contains(statement.Resource, module.dynamodb.table_arns["main"])
    ])
    error_message = "Every PutItem the checkpoint role holds on the event table must be limited to the attributes of a clean head, so it cannot write an event item."
  }

  assert {
    condition     = !contains(local.clean_head_attributes, "id") && !contains(local.clean_head_attributes, "prev_hash")
    error_message = "A clean head carries no event attributes; the checkpoint role must not be able to write them."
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
      !contains(statement.Action, "dynamodb:DeleteItem") && !contains(statement.Action, "kms:RotateKeyOnDemand")
    ])
    error_message = "The checkpoint role may not delete KEK rows or rotate the pooled key."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      try(statement.Condition.StringEquals["kms:EncryptionContext:product"], "") == "waxtrail" && try(statement.Condition.Null["kms:EncryptionContext:org_id"], "") == "false"
      if anytrue([for action in statement.Action : startswith(action, "kms:")])
    ])
    error_message = "The checkpoint role's KMS use must be bound to this product and to an org."
  }

  assert {
    condition = alltrue([
      for statement in jsondecode(local.checkpoint_runtime_policy).Statement :
      try(toset(statement.Condition["ForAllValues:StringEquals"]["dynamodb:Attributes"]), toset([])) == toset(local.kek_row_attributes)
      if contains(statement.Action, "dynamodb:PutItem") && contains(statement.Resource, module.tenant_foundation.key_store_table_arn)
    ])
    error_message = "The checkpoint role may only put a whole KEK row on the key store, never a tombstone."
  }

  assert {
    condition     = !contains(local.kek_row_attributes, "shredded_at")
    error_message = "The checkpoint role must not be able to write a shred tombstone."
  }
}
