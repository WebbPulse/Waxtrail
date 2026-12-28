locals {
  webhook_fanout_function_name   = "${local.prefix}-webhook-fanout"
  webhook_delivery_function_name = "${local.prefix}-webhook-delivery"

  webhook_delivery_timeout_seconds   = 30
  webhook_queue_visibility_seconds   = 180
  webhook_delivery_max_receive_count = 8

  webhook_event_filter = {
    eventName = ["INSERT"]
    dynamodb = {
      Keys = {
        PK = { S = [{ prefix = "S#" }] }
        SK = { S = [{ prefix = "E#" }] }
      }
    }
  }

  webhook_fanout_runtime_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListDestinations"
        Effect    = "Allow"
        Action    = ["dynamodb:Query"]
        Resource  = [module.dynamodb.table_arns["main"]]
        Condition = { "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["T#*"] }, Null = { "dynamodb:LeadingKeys" = "false" } }
      },
      {
        Sid      = "QueueDeliveries"
        Effect   = "Allow"
        Action   = ["sqs:SendMessage"]
        Resource = [module.webhook_queue.queue_arn]
      },
    ]
  })

  webhook_delivery_runtime_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ReadEventsAndDestinations"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem"]
        Resource = [module.dynamodb.table_arns["main"]]
      },
      {
        Sid      = "UnwrapTenantKeks"
        Effect   = "Allow"
        Action   = ["kms:Decrypt"]
        Resource = [module.tenant_foundation.pooled_key_arn]
        Condition = {
          StringEquals = { "kms:EncryptionContext:product" = local.project }
          Null         = { "kms:EncryptionContext:org_id" = "false" }
        }
      },
      {
        Sid      = "ReadTenantKeks"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:Query"]
        Resource = [module.tenant_foundation.key_store_table_arn]
      },
      {
        Sid      = "SpaceOutRetries"
        Effect   = "Allow"
        Action   = ["sqs:ChangeMessageVisibility"]
        Resource = [module.webhook_queue.queue_arn]
      },
    ]
  })
}

module "webhook_queue" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/sqs-queue"
  version = "2.107.0"

  name                       = "${local.prefix}-webhook-deliveries"
  visibility_timeout_seconds = local.webhook_queue_visibility_seconds
  consumer_timeout_seconds   = local.webhook_delivery_timeout_seconds
  max_receive_count          = local.webhook_delivery_max_receive_count
}

module "webhook_fanout_lambda" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.83.0"

  function_name = local.webhook_fanout_function_name
  description   = "Queues one delivery per new event and webhook destination."

  runtime       = "python3.13"
  handler       = "waxtrail.webhook_fanout_job.handler"
  architectures = ["arm64"]
  memory_size   = 512
  timeout       = 60

  bootstrap_package = local.lambda_bootstrap_package

  environment_variables = {
    ENVIRONMENT           = var.environment
    SERVICE_NAME          = "waxtrail-webhook-fanout"
    DYNAMODB_TABLE_PREFIX = local.prefix
    WEBHOOK_QUEUE_URL     = module.webhook_queue.queue_url
  }

  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  enable_log_write      = true
  enable_xray           = true
}

module "webhook_delivery_lambda" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.83.0"

  function_name = local.webhook_delivery_function_name
  description   = "Posts one signed event to one webhook destination."

  runtime       = "python3.13"
  handler       = "waxtrail.webhook_delivery_job.handler"
  architectures = ["arm64"]
  memory_size   = 512
  timeout       = local.webhook_delivery_timeout_seconds

  bootstrap_package = local.lambda_bootstrap_package

  environment_variables = {
    ENVIRONMENT           = var.environment
    SERVICE_NAME          = "waxtrail-webhook-delivery"
    DYNAMODB_TABLE_PREFIX = local.prefix
    TENANT_KMS_KEY_ID     = module.tenant_foundation.pooled_key_arn
    WEBHOOK_QUEUE_URL     = module.webhook_queue.queue_url
  }

  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  enable_log_write      = true
  enable_xray           = true
}

resource "aws_iam_role_policy" "webhook_fanout_runtime" {
  name   = "webhook-fanout-runtime"
  role   = module.webhook_fanout_lambda.role_name
  policy = local.webhook_fanout_runtime_policy
}

resource "aws_iam_role_policy" "webhook_delivery_runtime" {
  name   = "webhook-delivery-runtime"
  role   = module.webhook_delivery_lambda.role_name
  policy = local.webhook_delivery_runtime_policy
}

module "webhook_fanout_source" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-event-source"
  version = "2.107.0"

  function_name = module.webhook_fanout_lambda.function_name
  role_name     = module.webhook_fanout_lambda.role_name

  event_sources = {
    new-events = {
      source_arn                 = module.dynamodb.stream_arns["main"]
      batch_size                 = 100
      filter_patterns            = [jsonencode(local.webhook_event_filter)]
      on_failure_destination_arn = module.webhook_queue.dead_letter_queue_arn
    }
  }

  depends_on = [aws_iam_role_policy.webhook_fanout_runtime]
}

module "webhook_delivery_source" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-event-source"
  version = "2.107.0"

  function_name            = module.webhook_delivery_lambda.function_name
  function_timeout_seconds = local.webhook_delivery_timeout_seconds
  role_name                = module.webhook_delivery_lambda.role_name

  event_sources = {
    deliveries = {
      source_arn                       = module.webhook_queue.queue_arn
      batch_size                       = 1
      maximum_concurrency              = 20
      queue_visibility_timeout_seconds = local.webhook_queue_visibility_seconds
    }
  }

  depends_on = [aws_iam_role_policy.webhook_delivery_runtime]
}

resource "aws_cloudwatch_metric_alarm" "webhook_dead_letters" {
  alarm_name          = "${local.prefix}-webhook-dead-letters"
  alarm_description   = "A webhook delivery used up its attempts, or new events could not be queued for delivery. Look in the dead letter queue: it holds ids only."
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = module.webhook_queue.dead_letter_queue_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [module.alarms.sns_topic_arn]
}

resource "aws_cloudwatch_metric_alarm" "webhook_failures" {
  for_each = toset([local.webhook_fanout_function_name, local.webhook_delivery_function_name])

  alarm_name          = "${each.key}-failures"
  alarm_description   = "A webhook worker crashed or timed out. Lambda retries the batch."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = each.key }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [module.alarms.sns_topic_arn]
}

resource "aws_cloudwatch_metric_alarm" "webhook_fanout_lag" {
  alarm_name          = "${local.webhook_fanout_function_name}-lag"
  alarm_description   = "New events have waited over 15 minutes to be queued for webhook delivery. They are lost to webhooks after 24 hours."
  namespace           = "AWS/Lambda"
  metric_name         = "IteratorAge"
  dimensions          = { FunctionName = local.webhook_fanout_function_name }
  statistic           = "Maximum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 900000
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [module.alarms.sns_topic_arn]
}

resource "aws_iam_role_policy" "github_actions_webhook_deploy" {
  name = "webhook-deploy"
  role = module.github_actions_role.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "PublishWebhookCode"
        Effect = "Allow"
        Action = [
          "lambda:GetFunctionConfiguration",
          "lambda:UpdateFunctionCode",
        ]
        Resource = [
          for name in [local.webhook_fanout_function_name, local.webhook_delivery_function_name] :
          "arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${name}"
        ]
      },
    ]
  })
}
