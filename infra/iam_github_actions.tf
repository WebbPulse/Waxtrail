locals {
  github_actions_gate_statements = flatten(module.staging_access_gate[*].ci_reader_policy_statements)

  github_actions_e2e_statements = [
    {
      sid       = "E2EReadGatewayRoutes"
      actions   = ["apigateway:GET"]
      resources = [module.api.api_arn, "${module.api.api_arn}/*"]
    },
    {
      sid       = "E2EReadAccessLog"
      actions   = ["logs:FilterLogEvents"]
      resources = [module.api.access_log_group_arn, "${module.api.access_log_group_arn}:*"]
    },
  ]
}

locals {
  github_actions_isolation_statements = [
    for account_id in var.environment == "staging" ? [data.aws_caller_identity.current.account_id] : [] : {
      sid       = "E2EReadIsolationTenants"
      actions   = ["ssm:GetParameter"]
      resources = ["arn:aws:ssm:${var.aws_region}:${account_id}:parameter/${local.prefix}/e2e-isolation/*"]
    }
  ]
}

locals {
  github_actions_sign_in_statements = local.identity_ephemeral_users_enabled ? [
    {
      sid       = "E2ESignStagingAdminToken"
      actions   = ["kms:GetPublicKey", "kms:Sign"]
      resources = [module.identity[0].active_signing_key_arn]
    },
  ] : []
}

locals {
  artifacts_account_id = "432410731887"

  codeartifact_domain_arn = "arn:aws:codeartifact:${var.aws_region}:${local.artifacts_account_id}:domain/webbpulse"

  codeartifact_repository_arns = [
    for name in ["npm", "npm-store", "pypi-store", "python", "shared"] :
    "arn:aws:codeartifact:${var.aws_region}:${local.artifacts_account_id}:repository/webbpulse/${name}"
  ]

  codeartifact_package_arns = [
    for name in ["npm", "npm-store", "pypi-store", "python", "shared"] :
    "arn:aws:codeartifact:${var.aws_region}:${local.artifacts_account_id}:package/webbpulse/${name}/*"
  ]

  github_actions_codeartifact_statements = [
    {
      sid       = "CodeArtifactToken"
      actions   = ["codeartifact:GetAuthorizationToken"]
      resources = [local.codeartifact_domain_arn]
    },
    {
      sid = "CodeArtifactRead"
      actions = [
        "codeartifact:DescribePackageVersion",
        "codeartifact:DescribeRepository",
        "codeartifact:GetPackageVersionAsset",
        "codeartifact:GetPackageVersionReadme",
        "codeartifact:GetRepositoryEndpoint",
        "codeartifact:ListPackageVersionAssets",
        "codeartifact:ListPackageVersionDependencies",
        "codeartifact:ListPackageVersions",
        "codeartifact:ListPackages",
        "codeartifact:ReadFromRepository",
      ]
      resources = concat(local.codeartifact_repository_arns, local.codeartifact_package_arns)
    },
    {
      sid       = "CodeArtifactBearerToken"
      actions   = ["sts:GetServiceBearerToken"]
      resources = ["*"]
      condition = {
        StringEquals = {
          "sts:AWSServiceName" = ["codeartifact.amazonaws.com"]
        }
      }
    },
  ]
}

locals {
  lambda_artifact_bucket_arn = "arn:aws:s3:::${local.lambda_artifact_bucket_name}"

  github_actions_lambda_artifact_statements = [
    {
      sid       = "LambdaArtifactList"
      actions   = ["s3:ListBucket"]
      resources = [local.lambda_artifact_bucket_arn]
    },
    {
      sid       = "LambdaArtifactReadWrite"
      actions   = ["s3:GetObject", "s3:PutObject"]
      resources = ["${local.lambda_artifact_bucket_arn}/lambda/*"]
    },
  ]
}

locals {
  github_actions_deploy_subjects = ["${local.github_repository_subject}:environment:${var.environment}"]
}

module "github_actions_role" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/github-actions-role"
  version = "2.83.0"

  role_name = "${local.prefix}-github-actions-deploy"

  subjects = local.github_actions_deploy_subjects

  policy_statements = concat([
    {
      sid       = "SmokeInvokeApi"
      actions   = ["lambda:InvokeFunction"]
      resources = ["${module.api_lambda.function_arn}:*"]
    },
  ], local.github_actions_codeartifact_statements, local.github_actions_e2e_statements, local.github_actions_gate_statements, local.github_actions_isolation_statements, local.github_actions_sign_in_statements, local.github_actions_lambda_artifact_statements)

  spa_deploy = local.console_enabled ? {
    bucket_arns       = module.console[*].bucket_arn
    distribution_arns = module.console[*].distribution_arn
  } : null
}

module "github_actions_ci_role" {
  source  = "terraform.webbpulse.com/WebbPulse/platform-modules/aws//modules/github-actions-role"
  version = "2.83.0"

  role_name        = "${local.prefix}-github-actions-ci"
  role_description = "Read-only CodeArtifact access for pull request CI in WebbPulse/Waxtrail. Deploy permissions live on the separate github-actions-deploy role."

  create_oidc_provider = false
  oidc_provider_arn    = module.github_actions_role.oidc_provider_arn

  subjects = [
    "${local.github_repository_subject}:pull_request",
    "${local.github_repository_subject}:ref:refs/heads/staging",
    "${local.github_repository_subject}:ref:refs/heads/main",
  ]

  inline_policy_name = "codeartifact-read"

  policy_statements = local.github_actions_codeartifact_statements
}
