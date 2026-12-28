mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "123456789012"
    }
  }

  mock_data "aws_region" {
    defaults = {
      region = "us-west-2"
    }
  }

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

mock_provider "aws" {
  alias           = "use1"
  override_during = plan

  mock_resource "aws_acm_certificate" {
    defaults = {
      arn = "arn:aws:acm:us-east-1:123456789012:certificate/11111111-1111-1111-1111-111111111111"
      domain_validation_options = [
        {
          domain_name           = "app.waxtrail.dev"
          resource_record_name  = "_validation.app.waxtrail.dev."
          resource_record_type  = "CNAME"
          resource_record_value = "_validation.acm-validations.aws."
        },
      ]
    }
  }
}

mock_provider "aws" {
  alias = "parent_dns"
}

override_data {
  target          = module.api_lambda.data.aws_lambda_function.api_live
  override_during = plan
  values = {
    version = "$LATEST"
  }
}

override_resource {
  target          = aws_route53_zone.apex
  override_during = plan
  values = {
    zone_id      = "Z09119392KWZHXQM8H1D2"
    name_servers = ["ns-1.awsdns-00.com"]
  }
}

override_module {
  target          = module.identity
  override_during = plan
  outputs = {
    active_signing_key_arn = "arn:aws:kms:us-west-2:123456789012:key/33333333-3333-3333-3333-333333333333"
    identity_environment = {
      IDENTITY_ISSUER = "https://api.staging.waxtrail.dev/v1/identity"
    }
  }
}

override_module {
  target          = module.identity_users
  override_during = plan
  outputs = {
    stream_arns = {
      users = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-users/stream/2026-01-01T00:00:00.000"
    }
    table_arns_list = ["arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-users"]
  }
}

override_module {
  target          = module.dynamodb
  override_during = plan
  outputs = {
    table_arns = {
      main          = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-main"
      api-keys      = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-api-keys"
      rate-limits   = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-rate-limits"
      org-directory = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-directory"
      org-members   = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-members"
    }
    table_names = {
      main          = "waxtrail-staging-main"
      api-keys      = "waxtrail-staging-api-keys"
      rate-limits   = "waxtrail-staging-rate-limits"
      org-directory = "waxtrail-staging-org-directory"
      org-members   = "waxtrail-staging-org-members"
    }
  }
}

override_module {
  target          = module.tenant_foundation
  override_during = plan
  outputs = {
    pooled_key_arn      = "arn:aws:kms:us-west-2:123456789012:key/00000000-0000-0000-0000-000000000000"
    key_store_table_arn = "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-tenant-keys"
  }
}

override_resource {
  target          = aws_s3_bucket.checkpoints
  override_during = plan
  values = {
    id  = "waxtrail-staging-checkpoints-123456789012"
    arn = "arn:aws:s3:::waxtrail-staging-checkpoints-123456789012"
  }
}


override_resource {
  target          = module.api_certificate.aws_acm_certificate.this
  override_during = plan
  values = {
    arn = "arn:aws:acm:us-west-2:123456789012:certificate/22222222-2222-2222-2222-222222222222"
    domain_validation_options = [
      {
        domain_name           = "api.waxtrail.dev"
        resource_record_name  = "_validation.api.waxtrail.dev."
        resource_record_type  = "CNAME"
        resource_record_value = "_validation.acm-validations.aws."
      },
    ]
  }
}

variables {
  aws_account_id            = "123456789012"
  checkpoint_retention_days = 1
}

run "staging_mails_only_the_test_mailbox" {
  command = plan

  variables {
    environment            = "staging"
    parent_route53_zone_id = "Z09119392KWZHXQM8H1D2"
    route53_write_role_arn = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation"
    route53_read_role_arn  = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation-Reader"
  }

  assert {
    condition = jsondecode(aws_iam_role_policy.api_registration[0].policy).Statement == [
      {
        Sid    = "SendAccountMail"
        Effect = "Allow"
        Action = ["ses:SendEmail"]
        Resource = [
          "arn:aws:ses:us-west-2:123456789012:identity/staging.waxtrail.dev",
          "arn:aws:ses:us-west-2:123456789012:identity/e2e-mail+*@staging.waxtrail.dev",
          "arn:aws:ses:us-west-2:123456789012:configuration-set/waxtrail-staging-identity-email",
        ]
        Condition = {
          "ForAllValues:StringLike" = { "ses:Recipients" = ["e2e-mail+*@staging.waxtrail.dev"] }
        }
      },
      {
        Sid    = "OpenTenant"
        Effect = "Allow"
        Action = ["dynamodb:PutItem"]
        Resource = [
          "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-directory",
          "arn:aws:dynamodb:us-west-2:123456789012:table/waxtrail-staging-org-members",
        ]
      },
    ]
    error_message = "Staging's API may only mail the e2e mailbox and add, never change or delete, a tenant and its owner."
  }

  assert {
    condition     = local.identity_api_environment["IDENTITY_EMAIL_FROM"] == "Waxtrail <no-reply@staging.waxtrail.dev>"
    error_message = "Account mail must come from Waxtrail's own staging domain."
  }

  assert {
    condition     = length(local.identity_api_environment["IDENTITY_SES_CONFIGURATION_SET"]) > 0
    error_message = "Account mail must go through its configuration set."
  }

  assert {
    condition     = !contains(keys(local.identity_api_environment), "IDENTITY_SUPPORT_EMAIL")
    error_message = "No contact address is shown until the one on the Waxtrail domain receives mail."
  }

  assert {
    condition     = aws_ses_receipt_rule.inbound_mail[0].recipients == toset(["e2e-mail@staging.waxtrail.dev"])
    error_message = "Staging must accept mail for the one e2e mailbox only."
  }

  assert {
    condition     = one(aws_route53_record.inbound_mail_mx[0].records) == "10 inbound-smtp.us-west-2.amazonaws.com"
    error_message = "The staging domain's mail must go to SES in the stack's region."
  }

  assert {
    condition = jsondecode(aws_iam_role_policy.github_actions_inbound_mail_read[0].policy).Statement == [
      {
        Sid       = "ListInboundMail"
        Effect    = "Allow"
        Action    = ["s3:ListBucket"]
        Resource  = ["arn:aws:s3:::waxtrail-staging-inbound-mail-123456789012"]
        Condition = { StringLike = { "s3:prefix" = ["inbound/*"] } }
      },
      {
        Sid      = "ReadInboundMail"
        Effect   = "Allow"
        Action   = ["s3:GetObject"]
        Resource = ["arn:aws:s3:::waxtrail-staging-inbound-mail-123456789012/inbound/*"]
      },
    ]
    error_message = "The e2e run may only list and read the stored test mail."
  }
}

run "production_mails_nobody_and_opens_no_tenant" {
  command = plan

  variables {
    environment = "production"
    domain_name = "waxtrail.dev"
  }

  assert {
    condition     = local.identity_enabled
    error_message = "This case only means something where production serves sign-in."
  }

  assert {
    condition = alltrue([
      length(module.identity_email) == 0,
      length(module.inbound_mail_bucket) == 0,
      length(aws_iam_role_policy.api_registration) == 0,
      length(aws_iam_role_policy.github_actions_inbound_mail_read) == 0,
      length(aws_ses_active_receipt_rule_set.inbound_mail) == 0,
      length(aws_ses_receipt_rule_set.inbound_mail) == 0,
      length(aws_ses_receipt_rule.inbound_mail) == 0,
      length(aws_route53_record.inbound_mail_mx) == 0,
    ])
    error_message = "Production has no account mail, no test inbox and no right to open a tenant."
  }

  assert {
    condition     = length(setintersection(toset(local.api_routes), toset(local.identity_email_routes))) == 0
    error_message = "Production must not route the confirmation and reset endpoints."
  }

  assert {
    condition     = length([for name in keys(local.identity_api_environment) : name if strcontains(name, "EMAIL")]) == 0
    error_message = "Production must be given no address to send from, which is what opens registration elsewhere."
  }
}
