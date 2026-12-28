locals {
  identity_enabled = local.environment_zone_enabled
  identity_count   = local.identity_enabled ? 1 : 0

  identity_issuer   = local.identity_enabled ? "https://${local.api_host}/v1/identity" : null
  identity_audience = "${local.prefix}-api"

  identity_ephemeral_users_enabled = local.identity_enabled && var.environment == "staging"

  identity_public_routes = [
    "GET /v1/identity/.well-known/jwks.json",
    "GET /v1/identity/.well-known/openid-configuration",
    "GET /v1/identity/oauth/providers",
    "GET /v1/identity/passkeys/availability",
    "GET /v1/identity/sessions",
    "DELETE /v1/identity/sessions/{family_id}",
    "POST /v1/identity/sessions/revoke-others",
    "POST /v1/identity/login",
    "POST /v1/identity/logout",
    "POST /v1/identity/logout-all",
    "POST /v1/identity/password",
    "POST /v1/identity/refresh",
    "POST /v1/identity/register",
    "POST /v1/identity/step-up",
  ]

  identity_ephemeral_user_routes = [
    "POST /v1/identity/e2e/users",
    "DELETE /v1/identity/e2e/users/{user_id}",
  ]

  identity_routes = concat(
    local.identity_enabled ? local.identity_public_routes : [],
    local.identity_ephemeral_users_enabled ? local.identity_ephemeral_user_routes : [],
    local.account_mail_enabled ? local.identity_email_routes : [],
  )

  identity_api_environment = local.identity_enabled ? merge(module.identity[0].identity_environment, {
    IDENTITY_ENVIRONMENT             = var.environment
    IDENTITY_PRODUCT_NAME            = "Waxtrail"
    IDENTITY_RP_NAME                 = "Waxtrail"
    IDENTITY_FRONTEND_BASE_URL       = "https://${local.console_host}"
    IDENTITY_EPHEMERAL_USERS_ENABLED = tostring(local.identity_ephemeral_users_enabled)
  }, local.identity_email_environment) : {}

  identity_users_actions = [
    "dynamodb:ConditionCheckItem",
    "dynamodb:DeleteItem",
    "dynamodb:DescribeTable",
    "dynamodb:GetItem",
    "dynamodb:PutItem",
    "dynamodb:Query",
    "dynamodb:UpdateItem",
  ]
}

module "identity" {
  count = local.identity_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/identity"
  version = "2.106.0"

  name_prefix        = local.prefix
  issuer             = local.identity_issuer
  audience           = local.identity_audience
  registrable_domain = local.environment_domain

  identity_role_name   = module.api_lambda.role_name
  identity_role_arn    = module.api_lambda.role_arn
  attach_role_policies = true

  enable_mfa_encryption_key = false

  users_stream_enabled                  = true
  users_table_stream_arn                = module.identity_users[0].stream_arns["users"]
  users_stream_lwa_pass_through_enabled = false
  identity_function_name                = module.identity_purge_lambda[0].function_name

  additional_identity_roles = local.identity_purge_roles

  point_in_time_recovery = true
  deletion_protection    = var.environment == "production"

  name_tag = true
}

module "identity_users" {
  count = local.identity_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/dynamodb-tables"
  version = "2.106.0"

  name_prefix = local.prefix

  tables = {
    users = {
      attributes = [
        { name = "id", type = "S" },
        { name = "email_lower", type = "S" },
      ]
      hash_key         = "id"
      stream_view_type = "KEYS_ONLY"
      global_secondary_indexes = [
        { name = "email_lower-index", hash_key = "email_lower" },
      ]
    }
  }

  point_in_time_recovery = true
  deletion_protection    = var.environment == "production"
}

resource "aws_iam_role_policy" "api_identity_users" {
  count = local.identity_count

  name = "identity-users"
  role = module.api_lambda.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "IdentityUsers"
        Effect = "Allow"
        Action = local.identity_users_actions
        Resource = concat(
          module.identity_users[0].table_arns_list,
          [for arn in module.identity_users[0].table_arns_list : "${arn}/index/*"],
        )
      },
    ]
  })
}
