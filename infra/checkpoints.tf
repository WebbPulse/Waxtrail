locals {
  checkpoint_function_name = "${local.prefix}-checkpoint"
  checkpoint_bucket_name   = "${local.prefix}-checkpoints-${data.aws_caller_identity.current.account_id}"

  dirty_mark_key_patterns = ["D#*"]

  checkpoint_runtime_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "FindDirtyHeads"
        Effect   = "Allow"
        Action   = ["dynamodb:Query"]
        Resource = ["${module.dynamodb.table_arns["main"]}/index/dirty"]
      },
      {
        Sid      = "ReadHeads"
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem"]
        Resource = [module.dynamodb.table_arns["main"]]
      },
      {
        Sid      = "ClearDirtyMarks"
        Effect   = "Allow"
        Action   = ["dynamodb:DeleteItem"]
        Resource = [module.dynamodb.table_arns["main"]]
        Condition = {
          "ForAllValues:StringLike" = {
            "dynamodb:LeadingKeys" = local.dirty_mark_key_patterns
          }
          StringEqualsIfExists = {
            "dynamodb:ReturnValues" = "NONE"
          }
        }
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
        Sid      = "WriteCheckpoints"
        Effect   = "Allow"
        Action   = ["s3:PutObject"]
        Resource = ["${aws_s3_bucket.checkpoints.arn}/checkpoints/*"]
      },
    ]
  })
}

resource "aws_s3_bucket" "checkpoints" {
  bucket              = local.checkpoint_bucket_name
  object_lock_enabled = true

  lifecycle {
    prevent_destroy = true
  }
}

resource "aws_s3_bucket_versioning" "checkpoints" {
  bucket = aws_s3_bucket.checkpoints.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_object_lock_configuration" "checkpoints" {
  bucket = aws_s3_bucket.checkpoints.id

  rule {
    default_retention {
      mode = "COMPLIANCE"
      days = var.checkpoint_retention_days
    }
  }

  depends_on = [aws_s3_bucket_versioning.checkpoints]
}

resource "aws_s3_bucket_public_access_block" "checkpoints" {
  bucket = aws_s3_bucket.checkpoints.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "checkpoints" {
  bucket = aws_s3_bucket.checkpoints.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "checkpoints" {
  bucket = aws_s3_bucket.checkpoints.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "checkpoints" {
  bucket = aws_s3_bucket.checkpoints.id

  rule {
    id     = "abort-incomplete-uploads"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }

  depends_on = [aws_s3_bucket_versioning.checkpoints]
}

data "aws_iam_policy_document" "checkpoints_bucket" {
  statement {
    sid       = "DenyPutWithoutIfNoneMatch"
    effect    = "Deny"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.checkpoints.arn}/*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Null"
      variable = "s3:if-none-match"
      values   = ["true"]
    }
  }

  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.checkpoints.arn,
      "${aws_s3_bucket.checkpoints.arn}/*",
    ]

    principals {
      type        = "*"
      identifiers = ["*"]
    }

    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
}

resource "aws_s3_bucket_policy" "checkpoints" {
  bucket = aws_s3_bucket.checkpoints.id
  policy = data.aws_iam_policy_document.checkpoints_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.checkpoints]
}

module "checkpoint_lambda" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.57.0"

  function_name = local.checkpoint_function_name
  description   = "Anchors every moved Waxtrail stream head in the Object Lock checkpoint bucket."

  runtime       = "python3.13"
  handler       = "waxtrail.checkpoint_job.handler"
  architectures = ["arm64"]
  memory_size   = 512
  timeout       = 300

  code = {
    s3_bucket = local.lambda_artifact_bucket_name
    s3_key    = var.bootstrap_artifact_s3_key
  }

  environment_variables = {
    ENVIRONMENT           = var.environment
    SERVICE_NAME          = "waxtrail-checkpoint"
    DYNAMODB_TABLE_PREFIX = local.prefix
    TENANT_KMS_KEY_ID     = module.tenant_foundation.pooled_key_arn
    CHECKPOINT_BUCKET     = aws_s3_bucket.checkpoints.id
  }

  reserved_concurrent_executions = 1

  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  enable_log_write      = true
  enable_xray           = true
}

resource "aws_cloudwatch_metric_alarm" "checkpoint_failures" {
  alarm_name          = "${local.checkpoint_function_name}-failures"
  alarm_description   = "A checkpoint run failed to anchor at least one dirty stream head; those streams stay unanchored until it succeeds."
  namespace           = "Waxtrail"
  metric_name         = "CheckpointFailed"
  dimensions          = { Environment = var.environment }
  statistic           = "Sum"
  period              = var.checkpoint_interval_minutes * 60
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
}

resource "aws_iam_role_policy" "checkpoint_runtime" {
  name   = "checkpoint-runtime"
  role   = module.checkpoint_lambda.role_name
  policy = local.checkpoint_runtime_policy
}

data "aws_iam_policy_document" "checkpoint_scheduler_assume" {
  statement {
    actions = ["sts:AssumeRole"]

    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }

    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.current.account_id]
    }
  }
}

resource "aws_iam_role" "checkpoint_scheduler" {
  name               = "${local.checkpoint_function_name}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.checkpoint_scheduler_assume.json
}

resource "aws_iam_role_policy" "checkpoint_scheduler" {
  name = "invoke-checkpoint"
  role = aws_iam_role.checkpoint_scheduler.name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "InvokeCheckpoint"
        Effect   = "Allow"
        Action   = ["lambda:InvokeFunction"]
        Resource = [module.checkpoint_lambda.function_arn]
      },
    ]
  })
}

resource "aws_scheduler_schedule" "checkpoint" {
  name                = local.checkpoint_function_name
  description         = "Runs the Waxtrail checkpoint job, which anchors moved stream heads."
  schedule_expression = "rate(${var.checkpoint_interval_minutes} minutes)"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = module.checkpoint_lambda.function_arn
    role_arn = aws_iam_role.checkpoint_scheduler.arn

    retry_policy {
      maximum_retry_attempts = 0
    }
  }
}

resource "aws_iam_role_policy" "github_actions_checkpoint_deploy" {
  name = "checkpoint-deploy"
  role = module.github_actions_role.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "PublishCheckpointCode"
        Effect = "Allow"
        Action = [
          "lambda:GetFunctionConfiguration",
          "lambda:UpdateFunctionCode",
        ]
        Resource = ["arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.checkpoint_function_name}"]
      },
    ]
  })
}
