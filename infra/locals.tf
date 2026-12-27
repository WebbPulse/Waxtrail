locals {
  project = "waxtrail"

  prefix = "${local.project}-${var.environment}"

  common_tags = {
    Project     = local.project
    Environment = var.environment
    ManagedBy   = "terraform"
  }

  github_repository_subject = "repo:WebbPulse@185014056/Waxtrail@1489611435"

  staging_gate_enabled = var.environment == "staging" && var.staging_access_gate
  staging_gate_count   = local.staging_gate_enabled ? 1 : 0
}
