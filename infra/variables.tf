variable "aws_region" {
  description = "Primary AWS region for the stack, next to CodeArtifact and the Lambda artifact buckets."
  type        = string
  default     = "us-west-2"
}

variable "environment" {
  description = "Deployment environment (production, staging)"
  type        = string
  default     = "production"

  validation {
    condition     = contains(["production", "staging"], var.environment)
    error_message = "environment must be 'production' or 'staging'"
  }
}

variable "aws_account_id" {
  description = "AWS account this workspace must deploy into, the Waxtrail staging or production account. The plan fails if the run role resolves to any other account. env/<environment>.tfvars carries it once WebbPulse-Organization records the account ids (PLAT-275)."
  type        = string

  validation {
    condition     = can(regex("^[0-9]{12}$", var.aws_account_id))
    error_message = "aws_account_id must be a 12-digit AWS account id."
  }
}

variable "staging_profile" { # tflint-ignore: terraform_unused_declarations
  description = "How much of the stack this environment provisions. 'none' switches the environment off."
  type        = string
  default     = "full"

  validation {
    condition     = contains(["none", "reduced", "full"], var.staging_profile)
    error_message = "staging_profile must be one of 'none', 'reduced', or 'full'."
  }

  validation {
    condition     = var.staging_profile != "none"
    error_message = "Refusing to plan: staging_profile is 'none', so this environment is switched off and no resources should be created in it. To stand this environment up, change staging_profile to 'reduced' or 'full' on the workspace in WebbPulse-Platform."
  }
}

variable "bootstrap_artifact_s3_key" {
  description = "Key of the zip, in this account's Lambda artifact bucket, that the API function is created from. It must already exist when the function is created; the module ignores it afterwards because the deploy workflow publishes the code. The deploy workflow seeds the bootstrap.zip key."
  type        = string
  default     = "lambda/waxtrail-api/bootstrap.zip"

  validation {
    condition     = can(regex("^lambda/waxtrail-api/[A-Za-z0-9._-]+\\.zip$", var.bootstrap_artifact_s3_key))
    error_message = "bootstrap_artifact_s3_key must be a zip under lambda/waxtrail-api/, the prefix the zip build uploads to."
  }
}

variable "domain_name" {
  description = "Registered apex domain. Production owns its hosted zone, the one the Route 53 registrar created; staging serves staging.<domain_name> from a child zone delegated out of it."
  type        = string
  default     = "waxtrail.dev"
}

variable "parent_route53_zone_id" {
  description = "Hosted zone id of <domain_name> in the production account. Staging writes the NS delegation for staging.<domain_name> into it. Pushed to the staging workspace by WebbPulse-Platform with its waxtrail-staging DNS writer; while null, staging creates no zone."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = (var.parent_route53_zone_id == null) == (var.route53_write_role_arn == null)
    error_message = "parent_route53_zone_id and route53_write_role_arn must be set together: the NS delegation is written into the parent zone through that role. WebbPulse-Platform pushes both to the staging workspace."
  }
}

variable "route53_write_role_arn" {
  description = "IAM role in the production account assumed to write the NS delegation record into parent_route53_zone_id. Pushed to the staging workspace by WebbPulse-Platform; null means no cross-account provider is configured."
  type        = string
  default     = null
  nullable    = true
}

variable "route53_read_role_arn" {
  description = "Read-only counterpart of route53_write_role_arn, assumed instead of it during plans on the WebbPulse control plane. Pushed by WebbPulse-Platform next to the writer; null when the writer is null."
  type        = string
  default     = null
  nullable    = true

  validation {
    condition     = var.route53_write_role_arn == null || var.route53_read_role_arn != null
    error_message = "route53_read_role_arn must be set whenever route53_write_role_arn is: plans on the WebbPulse control plane assume the reader. WebbPulse-Platform pushes both to the workspace."
  }
}

variable "webbpulse_run_phase" {
  description = "Run phase the WebbPulse control plane exports as TF_VAR_webbpulse_run_phase: plan or apply. Plans assume route53_read_role_arn and applies route53_write_role_arn. Ephemeral so a saved plan never carries plan into its apply, and defaulted to apply so a run that never sets it keeps the writer."
  type        = string
  default     = "apply"
  ephemeral   = true

  validation {
    condition     = contains(["plan", "apply"], var.webbpulse_run_phase)
    error_message = "webbpulse_run_phase must be plan or apply."
  }
}

variable "checkpoint_retention_days" {
  description = "Days each checkpoint object is held under compliance-mode Object Lock, the bucket's default retention. Nobody, the root user included, can delete or overwrite a checkpoint inside it, and the retention of an object already written can never be shortened."
  type        = number

  validation {
    condition     = var.checkpoint_retention_days >= 1 && var.checkpoint_retention_days <= 36500 && floor(var.checkpoint_retention_days) == var.checkpoint_retention_days
    error_message = "checkpoint_retention_days must be a whole number of days from 1 to 36500."
  }
}

variable "checkpoint_interval_minutes" {
  description = "How often, in minutes, EventBridge Scheduler runs the checkpoint job. A stream's events are anchored at most this long after they arrive."
  type        = number
  default     = 15

  validation {
    condition     = var.checkpoint_interval_minutes >= 1 && var.checkpoint_interval_minutes <= 1440 && floor(var.checkpoint_interval_minutes) == var.checkpoint_interval_minutes
    error_message = "checkpoint_interval_minutes must be a whole number of minutes from 1 to 1440."
  }
}

variable "stripe_enabled" {
  description = "Whether this environment declares its Stripe products, prices, meters, webhook endpoint and portal configuration in Waxtrail's Stripe account. False creates no Stripe object. Production stays false until the account is activated (OWN-6) and the staging billing flow passes (AUDIT-16), so no live-mode object exists before then."
  type        = bool
  default     = false

  validation {
    condition     = !var.stripe_enabled || var.stripe_api_key != null
    error_message = "stripe_enabled is true but stripe_api_key is not set. Set the workspace's sensitive stripe_api_key variable to Waxtrail's Terraform restricted key for this environment, or set stripe_enabled to false."
  }
}

variable "stripe_account_id" {
  description = "Waxtrail's own Stripe account in the WebbPulse organization. The provider's key decides which account Terraform writes to; this id labels every Stripe object's metadata."
  type        = string
  default     = "acct_1UkxnvIxSv1imxel"

  validation {
    condition     = can(regex("^acct_[A-Za-z0-9]{8,32}$", var.stripe_account_id))
    error_message = "stripe_account_id must be a Stripe account id such as acct_1UkxnvIxSv1imxel."
  }
}

variable "stripe_api_key" {
  description = "Waxtrail's Terraform restricted Stripe key for this environment: a test-mode rk_test_ key on staging, a live-mode rk_live_ key on production. Set only as the workspace's sensitive stripe_api_key variable, moved from the Waxtrail 1Password vault through stdin. Null when stripe_enabled is false."
  type        = string
  default     = null
  sensitive   = true
  ephemeral   = true

  validation {
    condition     = var.stripe_api_key == null || can(regex("^rk_(test|live)_[A-Za-z0-9]+$", var.stripe_api_key))
    error_message = "stripe_api_key must be a Stripe restricted key, rk_test_ or rk_live_, never a standard secret key."
  }

  validation {
    condition     = var.stripe_api_key == null || startswith(var.stripe_api_key, var.environment == "production" ? "rk_live_" : "rk_test_")
    error_message = "stripe_api_key is in the wrong mode: staging takes a test-mode rk_test_ key and production a live-mode rk_live_ key."
  }
}

variable "staging_access_gate" {
  description = "Put the staging HTTP API behind the shared staging access gate, whose REQUEST authorizer admits only callers presenting the x-origin-verify value it keeps in SSM (or the gate's signed session cookies). Tenant API keys are still checked by the application behind it. WebbPulse-Platform sets this on the staging workspace only; production never receives it and every gate resource is skipped there."
  type        = bool
  default     = false
}

variable "staging_access_users" {
  description = "Email addresses allowed through the staging access gate; each becomes a Cognito user of the gate's user pool. WebbPulse-Platform sets this on the staging workspace only; production never receives it."
  type        = list(string)
  default     = []

  validation {
    condition     = !var.staging_access_gate || length(var.staging_access_users) > 0
    error_message = "staging_access_users must list at least one email when staging_access_gate is true. An empty list is a gate nobody can open."
  }
}
