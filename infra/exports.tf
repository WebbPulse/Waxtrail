locals {
  export_function_name = "${local.prefix}-export"
  export_bucket_name   = "${local.prefix}-exports-${data.aws_caller_identity.current.account_id}"

  export_object_key_condition = {
    StringEquals = {
      "kms:ViaService"                   = "s3.${var.aws_region}.amazonaws.com"
      "kms:EncryptionContext:aws:s3:arn" = aws_s3_bucket.exports.arn
    }
  }

  export_runtime_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "QueryEvents"
        Effect   = "Allow"
        Action   = ["dynamodb:Query"]
        Resource = ["${module.dynamodb.table_arns["main"]}/index/*"]
      },
      {
        Sid      = "ReadEvents"
        Effect   = "Allow"
        Action   = ["dynamodb:BatchGetItem"]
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
        Sid      = "ListExports"
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = [aws_s3_bucket.exports.arn]
      },
      {
        Sid      = "ReadAndWriteExports"
        Effect   = "Allow"
        Action   = ["s3:AbortMultipartUpload", "s3:GetObject", "s3:PutObject"]
        Resource = ["${aws_s3_bucket.exports.arn}/exports/*"]
      },
      {
        Sid       = "EncryptExports"
        Effect    = "Allow"
        Action    = ["kms:Decrypt", "kms:GenerateDataKey"]
        Resource  = [module.tenant_foundation.pooled_key_arn]
        Condition = local.export_object_key_condition
      },
    ]
  })
}

resource "aws_s3_bucket" "exports" {
  bucket = local.export_bucket_name
}

resource "aws_s3_bucket_public_access_block" "exports" {
  bucket = aws_s3_bucket.exports.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "exports" {
  bucket = aws_s3_bucket.exports.id

  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "exports" {
  bucket = aws_s3_bucket.exports.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = module.tenant_foundation.pooled_key_arn
    }
    bucket_key_enabled = true
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "exports" {
  bucket = aws_s3_bucket.exports.id

  rule {
    id     = "expire-exports"
    status = "Enabled"

    filter {}

    expiration {
      days = 1
    }

    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
}

data "aws_iam_policy_document" "exports_bucket" {
  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      aws_s3_bucket.exports.arn,
      "${aws_s3_bucket.exports.arn}/*",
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

resource "aws_s3_bucket_policy" "exports" {
  bucket = aws_s3_bucket.exports.id
  policy = data.aws_iam_policy_document.exports_bucket.json

  depends_on = [aws_s3_bucket_public_access_block.exports]
}

module "export_lambda" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.83.0"

  function_name = local.export_function_name
  description   = "Writes one tenant's filtered events to a short-lived CSV or JSONL file."

  runtime       = "python3.13"
  handler       = "waxtrail.export_job.handler"
  architectures = ["arm64"]
  memory_size   = 1024
  timeout       = 900

  bootstrap_package = local.lambda_bootstrap_package

  environment_variables = {
    ENVIRONMENT           = var.environment
    SERVICE_NAME          = "waxtrail-export"
    DYNAMODB_TABLE_PREFIX = local.prefix
    TENANT_KMS_KEY_ID     = module.tenant_foundation.pooled_key_arn
    EXPORT_BUCKET         = aws_s3_bucket.exports.id
  }

  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  enable_log_write      = true
  enable_xray           = true
}

resource "aws_iam_role_policy" "export_runtime" {
  name   = "export-runtime"
  role   = module.export_lambda.role_name
  policy = local.export_runtime_policy
}

resource "aws_cloudwatch_metric_alarm" "export_failures" {
  alarm_name          = "${local.export_function_name}-failures"
  alarm_description   = "An export run failed unexpectedly; Lambda retries it twice, and the export reads failed until a retry succeeds."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = local.export_function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [module.alarms.sns_topic_arn]
}

resource "aws_iam_role_policy" "github_actions_export_deploy" {
  name = "export-deploy"
  role = module.github_actions_role.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "PublishExportCode"
        Effect = "Allow"
        Action = [
          "lambda:GetFunctionConfiguration",
          "lambda:UpdateFunctionCode",
        ]
        Resource = ["arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.export_function_name}"]
      },
    ]
  })
}
