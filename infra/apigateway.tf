module "api" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/http-api"
  version = "2.57.0"

  name = "${local.prefix}-api"

  integrations = {
    api = module.api_lambda.http_api_integration
  }

  default_integration = null

  routes = {
    "GET /health"                       = { integration = "api" }
    "GET /"                             = { integration = "api" }
    "POST /v1/events"                   = { integration = "api" }
    "POST /v1/api-keys"                 = { integration = "api" }
    "GET /v1/api-keys"                  = { integration = "api" }
    "DELETE /v1/api-keys/{key_id}"      = { integration = "api" }
    "POST /v1/api-keys/{key_id}/rotate" = { integration = "api" }
  }

  throttling_burst_limit = 200
  throttling_rate_limit  = 100

  access_log_retention_days = 7

  lambda_permission_statement_id = "AllowAPIGatewayInvoke"

  access_log_format = {
    requestId               = "$context.requestId"
    ip                      = "$context.identity.sourceIp"
    requestTime             = "$context.requestTime"
    httpMethod              = "$context.httpMethod"
    routeKey                = "$context.routeKey"
    path                    = "$context.path"
    status                  = "$context.status"
    responseLength          = "$context.responseLength"
    integrationErrorMessage = "$context.integrationErrorMessage"
    integrationLatency      = "$context.integrationLatency"
  }

}
