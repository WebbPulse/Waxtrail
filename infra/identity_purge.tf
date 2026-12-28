locals {
  identity_purge_function_name = "${local.prefix}-identity-purge"

  identity_purge_roles = local.identity_count == 0 ? {} : {
    purge = {
      role_name    = module.identity_purge_lambda[0].role_name
      users_stream = true
      grants       = toset(["tables"])
    }
  }
}

module "identity_purge_lambda" {
  count = local.identity_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/lambda-function"
  version = "2.83.0"

  function_name = local.identity_purge_function_name
  description   = "Removes a deleted user from every tenant and deletes their sign-in rows."

  runtime       = "python3.13"
  handler       = "waxtrail.identity_purge_job.handler"
  architectures = ["arm64"]
  memory_size   = 512
  timeout       = 60

  bootstrap_package = local.lambda_bootstrap_package

  environment_variables = merge(module.identity[0].identity_environment, {
    ENVIRONMENT           = var.environment
    SERVICE_NAME          = "waxtrail-identity-purge"
    DYNAMODB_TABLE_PREFIX = local.prefix
    IDENTITY_ENVIRONMENT  = var.environment
  })

  log_retention_days    = 7
  log_format            = "JSON"
  application_log_level = "INFO"
  system_log_level      = "INFO"
  enable_log_write      = true
  enable_xray           = true
}

resource "aws_iam_role_policy" "identity_purge_memberships" {
  count = local.identity_count

  name = "memberships"
  role = module.identity_purge_lambda[0].role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ForgetTenantsOfUser"
        Effect    = "Allow"
        Action    = ["dynamodb:Query", "dynamodb:DeleteItem"]
        Resource  = [module.dynamodb.table_arns["org-directory"]]
        Condition = { "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["USER#*"] } }
      },
      {
        Sid       = "RemoveMember"
        Effect    = "Allow"
        Action    = ["dynamodb:DeleteItem"]
        Resource  = [module.dynamodb.table_arns["org-members"]]
        Condition = { "ForAllValues:StringLike" = { "dynamodb:LeadingKeys" = ["*#MEMBER"] } }
      },
    ]
  })
}

resource "aws_cloudwatch_metric_alarm" "identity_purge_failures" {
  count = local.identity_count

  alarm_name          = "${local.identity_purge_function_name}-failures"
  alarm_description   = "A deleted user's tenant memberships and sign-in rows could not all be removed. The stream retries 10 times and then gives up, which leaves the rows in place. The function's log names the user id; invoke the function again with that user's record once the cause is fixed."
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = local.identity_purge_function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [module.alarms.sns_topic_arn]
}

resource "aws_iam_role_policy" "github_actions_identity_purge_deploy" {
  count = local.identity_count

  name = "identity-purge-deploy"
  role = module.github_actions_role.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "PublishIdentityPurgeCode"
        Effect = "Allow"
        Action = [
          "lambda:GetFunctionConfiguration",
          "lambda:UpdateFunctionCode",
        ]
        Resource = ["arn:aws:lambda:${var.aws_region}:${data.aws_caller_identity.current.account_id}:function:${local.identity_purge_function_name}"]
      },
    ]
  })
}
