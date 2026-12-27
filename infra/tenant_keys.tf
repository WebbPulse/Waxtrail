locals {
  key_service_role_names = [
    module.api_lambda.role_name,
  ]

  api_key_store_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "CheckShredTombstoneOnKekCreate"
        Effect   = "Allow"
        Action   = ["dynamodb:ConditionCheckItem"]
        Resource = [module.tenant_foundation.key_store_table_arn]
      },
      {
        Sid      = "BatchDeleteKekVersionsOnShred"
        Effect   = "Allow"
        Action   = ["dynamodb:BatchWriteItem"]
        Resource = [module.tenant_foundation.key_store_table_arn]
      },
    ]
  })
}

module "tenant_foundation" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/tenant-foundation"
  version = "2.83.0"

  product     = local.project
  environment = var.environment

  api_base_url = module.api.api_url

  key_service_role_names = local.key_service_role_names

  tags = local.common_tags
}

resource "aws_iam_role_policy" "api_key_store" {
  name   = "tenant-key-store-transactions"
  role   = module.api_lambda.role_name
  policy = local.api_key_store_policy
}
