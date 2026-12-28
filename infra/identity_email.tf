locals {
  account_mail_enabled = local.identity_enabled && var.environment == "staging"
  account_mail_count   = local.account_mail_enabled ? 1 : 0

  account_mail_ses_arn_prefix = "arn:aws:ses:${var.aws_region}:${data.aws_caller_identity.current.account_id}"

  account_mail_recipients = "${local.inbound_mail_local_part}+*@${local.environment_domain}"

  identity_email_routes = [
    "POST /v1/identity/verify-email",
    "POST /v1/identity/verify-email/confirm",
    "POST /v1/identity/reset",
    "POST /v1/identity/reset/confirm",
  ]

  identity_email_environment = local.account_mail_enabled ? {
    IDENTITY_EMAIL_FROM            = "Waxtrail <no-reply@${local.environment_domain}>"
    IDENTITY_SES_CONFIGURATION_SET = module.identity_email[0].configuration_set_name
    IDENTITY_EMAIL_ACCENT_COLOR    = "#8e1f33"
  } : {}
}

module "identity_email" {
  count = local.account_mail_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/ses-identity"
  version = "2.106.0"

  configuration_set_name = "${local.prefix}-identity-email"

  domain           = local.environment_domain
  mail_from_domain = "bounce.${local.environment_domain}"

  dkim_records_zone_id     = local.environment_zone_id
  create_dkim_records      = true
  create_mail_from_records = true
  dmarc_record             = "v=DMARC1; p=none;"
}

resource "aws_iam_role_policy" "api_registration" {
  count = local.account_mail_count

  name = "registration"
  role = module.api_lambda.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid    = "SendAccountMail"
        Effect = "Allow"
        Action = ["ses:SendEmail"]
        Resource = [
          "${local.account_mail_ses_arn_prefix}:identity/${local.environment_domain}",
          "${local.account_mail_ses_arn_prefix}:identity/${local.account_mail_recipients}",
          "${local.account_mail_ses_arn_prefix}:configuration-set/${local.prefix}-identity-email",
        ]
        Condition = {
          "ForAllValues:StringLike" = { "ses:Recipients" = [local.account_mail_recipients] }
        }
      },
      {
        Sid      = "OpenTenant"
        Effect   = "Allow"
        Action   = ["dynamodb:PutItem"]
        Resource = [module.dynamodb.table_arns["org-directory"], module.dynamodb.table_arns["org-members"]]
      },
    ]
  })
}
