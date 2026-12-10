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

variable "domain_name" { # tflint-ignore: terraform_unused_declarations
  description = "Registered apex domain. Production will own its hosted zone and staging will serve staging.<domain_name> from a delegated child zone; no DNS is managed yet."
  type        = string
  default     = "waxtrail.com"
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
