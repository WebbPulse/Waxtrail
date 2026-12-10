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

output "root_signing_key_arn" {
  description = "Asymmetric KMS key that signs each daily Merkle root; its public key verifies root.json"
  value       = aws_kms_key.root_signing.arn
}
