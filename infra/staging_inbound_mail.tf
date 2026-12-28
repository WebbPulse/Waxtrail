locals {
  inbound_mail_local_part    = "e2e-mail"
  inbound_mail_address       = "${local.inbound_mail_local_part}@${local.environment_domain}"
  inbound_mail_bucket_name   = "${local.prefix}-inbound-mail-${data.aws_caller_identity.current.account_id}"
  inbound_mail_bucket_arn    = "arn:aws:s3:::${local.inbound_mail_bucket_name}"
  inbound_mail_object_prefix = "inbound/"
  inbound_mail_rule_set_name = "${local.prefix}-inbound-mail"
  inbound_mail_rule_name     = "${local.prefix}-e2e-mail"

  inbound_mail_rule_arn = "${local.account_mail_ses_arn_prefix}:receipt-rule-set/${local.inbound_mail_rule_set_name}:receipt-rule/${local.inbound_mail_rule_name}"
}

module "inbound_mail_bucket" {
  count = local.account_mail_count

  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/s3-bucket"
  version = "2.106.0"

  bucket            = local.inbound_mail_bucket_name
  force_destroy     = true
  versioning_status = "Suspended"

  extra_policy_statements = [
    {
      Sid       = "AllowReceiptRulePut"
      Effect    = "Allow"
      Principal = { Service = "ses.amazonaws.com" }
      Action    = "s3:PutObject"
      Resource  = "${local.inbound_mail_bucket_arn}/${local.inbound_mail_object_prefix}*"
      Condition = {
        StringEquals = {
          "aws:SourceAccount" = data.aws_caller_identity.current.account_id
          "aws:SourceArn"     = local.inbound_mail_rule_arn
        }
      }
    },
  ]

  lifecycle_rules = {
    expire-test-mail = {
      expiration_days                        = 1
      noncurrent_version_expiration_days     = 1
      abort_incomplete_multipart_upload_days = 1
    }
  }
}

resource "aws_ses_receipt_rule_set" "inbound_mail" {
  count = local.account_mail_count

  rule_set_name = local.inbound_mail_rule_set_name
}

resource "aws_ses_active_receipt_rule_set" "inbound_mail" {
  count = local.account_mail_count

  rule_set_name = aws_ses_receipt_rule_set.inbound_mail[0].rule_set_name
}

resource "aws_ses_receipt_rule" "inbound_mail" {
  count = local.account_mail_count

  name          = local.inbound_mail_rule_name
  rule_set_name = aws_ses_receipt_rule_set.inbound_mail[0].rule_set_name
  recipients    = [local.inbound_mail_address]
  enabled       = true
  scan_enabled  = true
  tls_policy    = "Require"

  s3_action {
    position          = 1
    bucket_name       = module.inbound_mail_bucket[0].bucket_id
    object_key_prefix = local.inbound_mail_object_prefix
  }

  depends_on = [module.inbound_mail_bucket, module.identity_email]
}

resource "aws_route53_record" "inbound_mail_mx" {
  count = local.account_mail_count

  zone_id = local.environment_zone_id
  name    = local.environment_domain
  type    = "MX"
  ttl     = 300
  records = ["10 inbound-smtp.${var.aws_region}.amazonaws.com"]

  depends_on = [aws_ses_active_receipt_rule_set.inbound_mail, aws_ses_receipt_rule.inbound_mail]
}

resource "aws_iam_role_policy" "github_actions_inbound_mail_read" {
  count = local.account_mail_count

  name = "inbound-mail-read"
  role = module.github_actions_role.role_name
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "ListInboundMail"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = [local.inbound_mail_bucket_arn]
        Condition = { StringLike = { "s3:prefix" = ["${local.inbound_mail_object_prefix}*"] } }
      },
      {
        Sid      = "ReadInboundMail"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["${local.inbound_mail_bucket_arn}/${local.inbound_mail_object_prefix}*"]
      },
    ]
  })
}
