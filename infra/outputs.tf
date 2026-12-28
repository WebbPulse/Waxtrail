output "aws_account_id" {
  description = "AWS account ID Terraform is deploying into"
  value       = data.aws_caller_identity.current.account_id
}

output "aws_region" {
  description = "AWS region being deployed to"
  value       = data.aws_region.current.region
}

output "api_url" {
  description = "Base URL of the HTTP API, the value of E2E_API_BASE_URL"
  value       = module.api.api_url
}

output "api_function_name" {
  description = "Name of the API Lambda function, used by the deploy workflow to publish code"
  value       = module.api_lambda.function_name
}

output "api_alias_name" {
  description = "Alias the deploy workflow moves to each newly published API version"
  value       = module.api_lambda.alias_name
}

output "dynamodb_table_names" {
  description = "Short table key to full DynamoDB table name"
  value       = module.dynamodb.table_names
}

output "github_actions_role_arn" {
  description = "Role the staging and production GitHub Environments assume to deploy, the value of AWS_DEPLOY_ROLE_ARN"
  value       = module.github_actions_role.role_arn
}

output "github_actions_ci_role_arn" {
  description = "Read-only CodeArtifact role pull request CI assumes, the value of CI_AWS_ROLE_ARN"
  value       = module.github_actions_ci_role.role_arn
}

output "checkpoint_bucket_name" {
  description = "Object Lock bucket the checkpoint job anchors stream heads in"
  value       = aws_s3_bucket.checkpoints.id
}

output "checkpoint_function_name" {
  description = "Name of the checkpoint Lambda function, used by the deploy workflow to publish code"
  value       = module.checkpoint_lambda.function_name
}

output "tenant_key_arn" {
  description = "The environment's pooled KMS key that wraps every tenant KEK"
  value       = module.tenant_foundation.pooled_key_arn
}

output "daily_root_function_name" {
  description = "Name of the daily root Lambda function, used by the deploy workflow to publish code"
  value       = module.daily_root_lambda.function_name
}

output "export_function_name" {
  description = "Name of the export worker Lambda function, used by the deploy workflow to publish code"
  value       = module.export_lambda.function_name
}

output "root_signing_key_arn" {
  description = "Asymmetric KMS key that signs each daily Merkle root; its public key verifies root.json"
  value       = aws_kms_key.root_signing.arn
}

output "stripe_price_lookup_keys" {
  description = "Lookup keys of Waxtrail's Stripe prices, by price key, that the billing code resolves with find_price_id. Empty when stripe_enabled is false."
  value       = try(module.stripe_billing[0].price_lookup_keys, {})
}

output "stripe_meter_event_names" {
  description = "Event names the billing code sends Stripe meter events under, by meter key. Empty when stripe_enabled is false."
  value       = try(module.stripe_billing[0].meter_event_names, {})
}

output "stripe_portal_configuration_id" {
  description = "Customer portal configuration to pass when creating portal sessions. Null when stripe_enabled is false."
  value       = try(module.stripe_billing[0].portal_configuration_id, null)
}

output "stripe_webhook_secret_parameter_name" {
  description = "SSM SecureString holding the Stripe webhook signing secret the webhook handler verifies with. Null when stripe_enabled is false."
  value       = try(module.stripe_billing[0].webhook_secret_parameter_name, null)
}

output "apex_zone_id" {
  description = "Hosted zone id of the apex domain, null outside production"
  value       = one(aws_route53_zone.apex[*].zone_id)
}

output "apex_zone_name_servers" {
  description = "Name servers of the apex hosted zone, null outside production"
  value       = one(aws_route53_zone.apex[*].name_servers)
}

output "staging_zone_id" {
  description = "Hosted zone id of staging.<domain_name>, null outside staging and until WebbPulse-Platform delivers the delegation writer"
  value       = module.staging_dns.zone_id
}

output "staging_zone_name_servers" {
  description = "Name servers of the staging.<domain_name> zone, the values of its NS delegation in the parent; null whenever staging_zone_id is"
  value       = module.staging_dns.name_servers
}

output "staging_access_gate_header_name" {
  description = "Header a direct caller of the staging API sends the origin verification value in, x-origin-verify; null when the gate is off"
  value       = one(module.staging_access_gate[*].origin_verify_header_name)
}

output "staging_access_gate_ssm_parameter_name" {
  description = "SSM SecureString holding the staging gate's origin verification value, the value of the e2e gate-ssm-parameter input; null when the gate is off"
  value       = one(module.staging_access_gate[*].origin_verify_ssm_parameter_name)
}

output "staging_access_gate_user_pool_id" {
  description = "Cognito user pool of the staging access gate's allowed users; null when the gate is off"
  value       = one(module.staging_access_gate[*].user_pool_id)
}

output "console_url" {
  description = "Public URL of the console, null while the environment has no hosted zone to serve it from"
  value       = one(module.console[*].frontend_url)
}

output "console_bucket_name" {
  description = "Bucket the frontend deploy syncs the console into, the value of CONSOLE_S3_BUCKET"
  value       = one(module.console[*].bucket_name)
}

output "console_distribution_id" {
  description = "CloudFront distribution serving the console, the value of CONSOLE_CLOUDFRONT_DISTRIBUTION_ID"
  value       = one(module.console[*].distribution_id)
}
