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
  environment               = "staging"
  aws_account_id            = "123456789012"
  checkpoint_retention_days = 1
}

run "api_routes_every_served_endpoint_explicitly" {
  command = plan

  assert {
    condition = toset(local.api_routes) == toset([
      "GET /health",
      "GET /",
      "POST /v1/events",
      "GET /v1/events",
      "GET /v1/events/{seq}",
      "GET /v1/facets",
      "GET /v1/me",
      "GET /v1/verify",
      "GET /v1/verify-runs",
      "POST /v1/verify-runs",
      "GET /v1/streams/{organization_id}/proof",
      "POST /v1/exports",
      "GET /v1/exports/{export_id}",
      "POST /v1/auth/token",
      "POST /v1/workload-identities",
      "GET /v1/workload-identities",
      "DELETE /v1/workload-identities/{identity_id}",
      "POST /v1/api-keys",
      "GET /v1/api-keys",
      "DELETE /v1/api-keys/{key_id}",
      "POST /v1/api-keys/{key_id}/rotate",
    ])
    error_message = "API Gateway must route exactly the endpoints the app serves, GET /v1/events, GET /v1/verify and the stream proof included."
  }

  assert {
    condition     = length(local.api_routes) == length(toset(local.api_routes))
    error_message = "Each API Gateway route key must be declared once."
  }

  assert {
    condition     = !contains(local.api_routes, "$default")
    error_message = "The API must not have a $default route: every route key is explicit."
  }
}

run "staging_routes_sign_in_once_it_has_a_hostname" {
  command = plan

  variables {
    parent_route53_zone_id = "Z09119392KWZHXQM8H1D2"
    route53_write_role_arn = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation"
    route53_read_role_arn  = "arn:aws:iam::210987654321:role/WebbPulse-Waxtrail-staging-Route53-Delegation-Reader"
  }

  assert {
    condition = toset([for route in local.api_routes : route if strcontains(route, "/v1/identity/")]) == toset([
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
      "POST /v1/identity/e2e/users",
      "DELETE /v1/identity/e2e/users/{user_id}",
      "POST /v1/identity/verify-email",
      "POST /v1/identity/verify-email/confirm",
      "POST /v1/identity/reset",
      "POST /v1/identity/reset/confirm",
    ])
    error_message = "API Gateway must route exactly the sign-in endpoints the issuer serves, and the e2e user and email routes on staging."
  }

  assert {
    condition     = length(setintersection(toset(local.staging_gate_exempt_routes), toset(local.identity_routes))) == 0
    error_message = "Every sign-in route on staging must stay behind the access gate."
  }

  assert {
    condition     = length(local.api_routes) == length(toset(local.api_routes))
    error_message = "Each API Gateway route key must be declared once."
  }
}
