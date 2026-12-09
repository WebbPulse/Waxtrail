data "aws_caller_identity" "current" {
  lifecycle {
    postcondition {
      condition     = self.account_id == var.aws_account_id
      error_message = "The run's credentials resolve to account ${self.account_id}, not ${var.aws_account_id}, the account env/${var.environment}.tfvars names for this workspace."
    }
  }
}

data "aws_region" "current" {}
