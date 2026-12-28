locals {
  event_writer_actions = [
    "dynamodb:GetItem",
    "dynamodb:PutItem",
  ]

  forbidden_event_actions = [
    "dynamodb:*",
    "dynamodb:BatchWriteItem",
    "dynamodb:DeleteItem",
    "dynamodb:PartiQLDelete",
    "dynamodb:PartiQLUpdate",
    "dynamodb:UpdateItem",
  ]

  lambda_artifact_bucket_name = "webbpulse-lambda-artifacts-${data.aws_caller_identity.current.account_id}-${var.aws_region}"

  api_runtime_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "MainTable"
        Effect = "Allow"
        Action = concat(local.event_writer_actions, [
          "dynamodb:BatchGetItem",
          "dynamodb:ConditionCheckItem",
          "dynamodb:DescribeTable",
          "dynamodb:Query",
        ])
        Resource = [
          module.dynamodb.table_arns["main"],
          "${module.dynamodb.table_arns["main"]}/index/*",
        ]
      },
      {
        Sid    = "ApiKeysTable"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
          "dynamodb:Query",
        ]
        Resource = [
          module.dynamodb.table_arns["api-keys"],
          "${module.dynamodb.table_arns["api-keys"]}/index/*",
        ]
      },
      {
        Sid    = "RateLimitsTable"
        Effect = "Allow"
        Action = [
          "dynamodb:GetItem",
          "dynamodb:PutItem",
          "dynamodb:UpdateItem",
        ]
        Resource = [module.dynamodb.table_arns["rate-limits"]]
      },
      {
        Sid      = "OrgDirectoryRead"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Query"]
        Resource = [module.dynamodb.table_arns["org-directory"]]
      },
      {
        Sid      = "OrgMembersRead"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem"]
        Resource = [module.dynamodb.table_arns["org-members"]]
      },
      {
        Sid      = "CheckpointsList"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.checkpoints.arn]
        Condition = {
          StringLike = { "s3:prefix" = ["checkpoints/*"] }
        }
      },
      {
        Sid      = "CheckpointsRead"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${aws_s3_bucket.checkpoints.arn}/checkpoints/*"]
      },
      {
        Sid      = "DailyRootsRead"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${aws_s3_bucket.checkpoints.arn}/roots/*"]
      },
      {
        Sid      = "ExportsList"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.exports.arn]
      },
      {
        Sid      = "ExportsRead"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${aws_s3_bucket.exports.arn}/exports/*"]
      },
      {
        Sid      = "ExportsWriteStatus"
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = ["${aws_s3_bucket.exports.arn}/exports/*/status.json"]
      },
      {
        Sid       = "ExportsEncrypt"
        Effect    = "Allow"
        Action    = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource  = [module.tenant_foundation.pooled_key_arn]
        Condition = local.export_object_key_condition
      },
      {
        Sid      = "ExportsStart"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = [module.export_lambda.function_arn]
      },
    ]
  })
}

module "api_lambda" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-api"
  version = "2.83.0"

  name = local.prefix

  code_delivery     = "ci"
  bootstrap_package = local.lambda_bootstrap_package

  artifact = {
    s3_bucket = local.lambda_artifact_bucket_name
    s3_key    = var.bootstrap_artifact_s3_key
  }

  memory_size = 1024
  timeout     = 15

  environment_variables = merge(
    {
      ENVIRONMENT           = var.environment
      SERVICE_NAME          = "waxtrail-api"
      DYNAMODB_TABLE_PREFIX = local.prefix
      TENANT_KMS_KEY_ID     = module.tenant_foundation.pooled_key_arn
      CHECKPOINT_BUCKET     = aws_s3_bucket.checkpoints.id
      EXPORT_BUCKET         = aws_s3_bucket.exports.id
      EXPORT_FUNCTION_NAME  = module.export_lambda.function_name
    },
    local.workload_audience == null ? {} : { WORKLOAD_AUDIENCE = local.workload_audience },
    local.identity_api_environment,
  )

  api_role = {
    inline_policies = {
      api-runtime = local.api_runtime_policy
    }
  }

  log_retention_days    = local.request_log_retention_days
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"

  tracing_mode = "Active"

  lambda_permission_statement_id = "AllowAPIGatewayInvokeLive-api"
}

resource "aws_iam_role_policy" "github_actions_api_lambda_deploy" {
  name   = "lambda-api-deploy"
  role   = module.github_actions_role.role_name
  policy = module.api_lambda.deploy_policy_json
}

resource "terraform_data" "event_table_append_only" {
  input = local.event_writer_actions

  lifecycle {
    precondition {
      condition = alltrue([
        for statement in jsondecode(local.api_runtime_policy).Statement :
        length(setintersection(toset(flatten([statement.Action])), toset(local.forbidden_event_actions))) == 0
        if statement.Sid == "MainTable"
      ])
      error_message = "The API role may not update or delete event items: only GetItem and PutItem write the main table."
    }
  }
}

locals {
  rate_limit_failure_metrics = {
    ingest         = "RateLimitFailedOpen"
    export         = "RateLimitFailedClosed"
    verify-run     = "RateLimitFailedClosed"
    workload-token = "RateLimitFailedClosed"
  }
}

resource "aws_cloudwatch_metric_alarm" "rate_limit_failures" {
  for_each = local.rate_limit_failure_metrics

  alarm_name          = "${module.api_lambda.function_name}-${each.key}-rate-limit-failures"
  alarm_description   = each.value == "RateLimitFailedOpen" ? "The ${each.key} rate limit could not be counted, so requests were accepted without a limit. Check the rate-limits table and the API role's access to it." : "The ${each.key} rate limit could not be counted, so requests were refused with 429. Check the rate-limits table and the API role's access to it."
  namespace           = "WebbPulse/RateLimit"
  metric_name         = each.value
  dimensions          = { LimitClass = each.key, Operation = "check" }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [module.alarms.sns_topic_arn]
}

resource "aws_cloudwatch_metric_alarm" "unrecorded_key_revocations" {
  alarm_name          = "${module.api_lambda.function_name}-unrecorded-key-revocations"
  alarm_description   = "An API key was revoked without its audit event, because the tenant's encryption key cannot seal one. The API function's error log starting \"Revoking key\" names the tenant, the key id and the reason."
  namespace           = "Waxtrail"
  metric_name         = "KeyRevocationUnrecorded"
  dimensions          = { Environment = var.environment }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [module.alarms.sns_topic_arn]
}
