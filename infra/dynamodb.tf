locals {
  event_table_recovery_period_in_days = var.environment == "production" ? 35 : null

  main_table_global_secondary_indexes = [
    {
      name            = "by_correlation"
      hash_key        = "correlation_pk"
      range_key       = "correlation_sk"
      projection_type = "INCLUDE"
      non_key_attributes = [
        "id",
        "seq",
        "occurred_at",
        "action",
        "actor_id",
        "target_type",
        "target_id",
        "outcome",
        "dry_run",
        "environment",
      ]
    },
    {
      name            = "by_organization"
      hash_key        = "organization_pk"
      range_key       = "event_time"
      projection_type = "INCLUDE"
      non_key_attributes = [
        "id",
        "seq",
        "occurred_at",
        "action",
        "actor_id",
        "target_type",
        "target_id",
        "outcome",
        "dry_run",
        "environment",
      ]
    },
    {
      name            = "by_actor"
      hash_key        = "actor_pk"
      range_key       = "event_time"
      projection_type = "INCLUDE"
      non_key_attributes = [
        "id",
        "seq",
        "occurred_at",
        "action",
        "actor_id",
        "target_type",
        "target_id",
        "outcome",
        "dry_run",
        "environment",
      ]
    },
    {
      name            = "by_action"
      hash_key        = "action_pk"
      range_key       = "event_time"
      projection_type = "INCLUDE"
      non_key_attributes = [
        "id",
        "seq",
        "occurred_at",
        "action",
        "actor_id",
        "target_type",
        "target_id",
        "outcome",
        "dry_run",
        "environment",
      ]
    },
    {
      name            = "by_target"
      hash_key        = "target_pk"
      range_key       = "event_time"
      projection_type = "INCLUDE"
      non_key_attributes = [
        "id",
        "seq",
        "occurred_at",
        "action",
        "actor_id",
        "target_type",
        "target_id",
        "outcome",
        "dry_run",
        "environment",
      ]
    },
    {
      name            = "dirty"
      hash_key        = "dirty_shard"
      range_key       = "dirty_since"
      projection_type = "KEYS_ONLY"
    },
  ]
}

module "dynamodb" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/dynamodb-tables"
  version = "2.83.0"

  name_prefix = local.prefix

  tables = {
    main = {
      attributes = [
        { name = "PK", type = "S" },
        { name = "SK", type = "S" },
        { name = "correlation_pk", type = "S" },
        { name = "correlation_sk", type = "S" },
        { name = "dirty_shard", type = "S" },
        { name = "dirty_since", type = "S" },
        { name = "organization_pk", type = "S" },
        { name = "actor_pk", type = "S" },
        { name = "action_pk", type = "S" },
        { name = "target_pk", type = "S" },
        { name = "event_time", type = "S" },
      ]
      hash_key                 = "PK"
      range_key                = "SK"
      ttl_attribute            = "expires_at"
      recovery_period_in_days  = local.event_table_recovery_period_in_days
      global_secondary_indexes = local.main_table_global_secondary_indexes
    }
    api-keys = {
      attributes = [
        { name = "key_hash", type = "S" },
        { name = "user_id", type = "S" },
        { name = "tenant_id", type = "S" },
        { name = "created_at", type = "S" },
      ]
      hash_key = "key_hash"
      global_secondary_indexes = [
        {
          name            = "user_id-created_at-index"
          hash_key        = "user_id"
          range_key       = "created_at"
          projection_type = "ALL"
        },
        {
          name            = "tenant_id-created_at-index"
          hash_key        = "tenant_id"
          range_key       = "created_at"
          projection_type = "ALL"
        },
      ]
    }
    rate-limits = {
      attributes = [
        { name = "pk", type = "S" },
      ]
      hash_key      = "pk"
      ttl_attribute = "expires_at"
    }
    org-directory = {
      attributes = [
        { name = "pk", type = "S" },
        { name = "sk", type = "S" },
      ]
      hash_key      = "pk"
      range_key     = "sk"
      ttl_attribute = "expires_at"
    }
    org-members = {
      attributes = [
        { name = "pk", type = "S" },
        { name = "sk", type = "S" },
      ]
      hash_key  = "pk"
      range_key = "sk"
    }
  }

  point_in_time_recovery = var.environment == "production"
  deletion_protection    = var.environment == "production"
}
