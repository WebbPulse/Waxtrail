locals {
  api_routes = concat([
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
    "POST /v1/webhook-destinations",
    "GET /v1/webhook-destinations",
    "DELETE /v1/webhook-destinations/{destination_id}",
    "POST /v1/webhook-destinations/{destination_id}/rotate-secret",
    "POST /v1/api-keys",
    "GET /v1/api-keys",
    "DELETE /v1/api-keys/{key_id}",
    "POST /v1/api-keys/{key_id}/rotate",
  ], local.identity_routes)

  staging_gate_exempt_routes = ["POST /v1/events", "POST /v1/auth/token"]

  api_host = local.environment_zone_enabled ? "api.${local.environment_domain}" : null

  workload_audience = local.api_host == null ? null : "https://${local.api_host}"

  default_api_endpoint_disabled = local.staging_zone_enabled
}

module "api_certificate" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/acm-certificate"
  version = "2.97.0"

  providers = {
    aws         = aws
    aws.records = aws
  }

  enabled     = local.environment_zone_enabled
  domain_name = "api.${local.environment_domain}"
  zone_id     = local.environment_zone_id
}

module "api" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/http-api"
  version = "2.103.0"

  name = "${local.prefix}-api"

  integrations = {
    api = module.api_lambda.http_api_integration
  }

  default_integration = null

  routes = {
    for route_key in local.api_routes : route_key => {
      integration        = "api"
      authorization_type = contains(local.staging_gate_exempt_routes, route_key) ? "NONE" : null
    }
  }

  authorizer_id = local.staging_gate_enabled ? module.staging_access_gate[0].http_api_authorizer_id : null

  throttling_burst_limit = 200
  throttling_rate_limit  = 100

  access_log_retention_days = local.request_log_retention_days

  lambda_permission_statement_id = "AllowAPIGatewayInvoke"

  domain_name        = local.api_host
  certificate_arn    = local.environment_zone_enabled ? module.api_certificate.certificate_arn : null
  zone_id            = local.environment_zone_enabled ? local.environment_zone_id : null
  dns_record_enabled = local.environment_zone_enabled

  disable_execute_api_endpoint = local.default_api_endpoint_disabled

  access_log_format = {
    requestId               = "$context.requestId"
    ip                      = "$context.identity.sourceIp"
    requestTime             = "$context.requestTime"
    httpMethod              = "$context.httpMethod"
    routeKey                = "$context.routeKey"
    status                  = "$context.status"
    responseLength          = "$context.responseLength"
    integrationErrorMessage = "$context.integrationErrorMessage"
    integrationLatency      = "$context.integrationLatency"
  }

}
