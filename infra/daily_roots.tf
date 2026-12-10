locals {
  daily_root_function_name = "${local.prefix}-daily-root"

  daily_root_runtime_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "ListCheckpointBucket"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.checkpoints.arn]
      },
      {
        Sid    = "ReadCheckpointsAndRoots"
        Effect = "Allow"
        Action = ["s3:GetObject"]
        Resource = [
          "${aws_s3_bucket.checkpoints.arn}/checkpoints/*",
          "${aws_s3_bucket.checkpoints.arn}/roots/*",
        ]
      },
      {
        Sid      = "WriteRoots"
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = ["${aws_s3_bucket.checkpoints.arn}/roots/*"]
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
        Action   = ["dynamodb:GetItem"]
        Resource = [module.tenant_foundation.key_store_table_arn]
      },
      {
        Sid      = "SignRoots"
        Effect   = "Allow"
        Action   = ["kms:Sign"]
        Resource = [aws_kms_key.root_signing.arn]
        Condition = {
          StringEquals = {
            "kms:SigningAlgorithm" = "ECDSA_SHA_256"
            "kms:MessageType"      = "RAW"
          }
        }
      },
    ]
  })
}

resource "aws_kms_key" "root_signing" {
  description              = "Signs Waxtrail's daily Merkle root over every stream head. The private key never leaves KMS; verifiers use its public key."
  key_usage                = "SIGN_VERIFY"
  customer_master_key_spec = "ECC_NIST_P256"
  deletion_window_in_days  = 30

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_kms_alias" "root_signing" {
  name          = "alias/${local.prefix}-root-signing"
  target_key_id = aws_kms_key.root_signing.key_id
}

module "daily_root_lambda" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.57.0"

  function_name = local.daily_root_function_name
  description   = "Anchors every Waxtrail stream's latest checkpoint in one signed daily Merkle root."

  runtime       = "python3.13"
  handler       = "waxtrail.root_job.handler"
  architectures = ["arm64"]
  memory_size   = 512
  timeout       = 900

  code = {
    s3_bucket = local.lambda_artifact_bucket_name
    s3_key    = var.bootstrap_artifact_s3_key
  }

  environment_variables = {
    ENVIRONMENT           = var.environment
    SERVICE_NAME          = "waxtrail-daily-root"
    DYNAMODB_TABLE_PREFIX = local.prefix
    TENANT_KMS_KEY_ID     = module.tenant_foundation.pooled_key_arn
    CHECKPOINT_BUCKET     = aws_s3_bucket.checkpoints.id
    ROOT_SIGNING_KEY_ID   = aws_kms_key.root_signing.arn
  }

  reserved_concurrent_executions = 1

  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  enable_log_write      = true
  enable_xray           = true
}

resource "aws_iam_role_policy" "daily_root_runtime" {
  name   = "daily-root-runtime"
  role   = module.daily_root_lambda.role_name
  policy = local.daily_root_runtime_policy
}

resource "aws_cloudwatch_metric_alarm" "daily_root_failures" {
  alarm_name          = "${local.daily_root_function_name}-failures"
  alarm_description   = "The daily root job failed; that day's Merkle root is not anchored until a run succeeds."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = local.daily_root_function_name }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_iam_role" "daily_root_scheduler" {
  name               = "${local.daily_root_function_name}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.checkpoint_scheduler_assume.json
}

resource "aws_iam_role_policy" "daily_root_scheduler" {
  name = "invoke-daily-root"
  role = aws_iam_role.daily_root_scheduler.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InvokeDailyRoot"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = [module.daily_root_lambda.function_arn]
      },
    ]
  })
}

resource "aws_scheduler_schedule" "daily_root" {
  name                         = local.daily_root_function_name
  description                  = "Runs the Waxtrail daily root job for the UTC day that just closed."
  schedule_expression          = "cron(30 0 * * ? *)"
  schedule_expression_timezone = "UTC"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = module.daily_root_lambda.function_arn
    role_arn = aws_iam_role.daily_root_scheduler.arn

    retry_policy {
      maximum_retry_attempts = 0
    }
  }
}

resource "aws_iam_role_policy" "github_actions_daily_root_deploy" {
  name = "daily-root-deploy"
  role = module.github_actions_role.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "PublishDailyRootCode"
        Effect = "Allow"
        Action = [
          "lambda:GetFunctionConfiguration",
          "lambda:UpdateFunctionCode",
        ]
        Resource = ["arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.daily_root_function_name}"]
      },
    ]
  })
}
