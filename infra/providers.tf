provider "aws" {
  region = var.aws_region

  default_tags {
    tags = local.common_tags
  }
}

provider "aws" {
  alias  = "use1"
  region = "us-east-1"

  default_tags {
    tags = local.common_tags
  }
}

provider "stripe" {
  api_key = var.stripe_api_key
}

provider "aws" {
  alias  = "parent_dns"
  region = var.aws_region

  dynamic "assume_role" {
    for_each = var.route53_write_role_arn == null ? [] : [var.route53_write_role_arn]

    content {
      role_arn = var.webbpulse_run_phase == "plan" ? var.route53_read_role_arn : assume_role.value
    }
  }

  default_tags {
    tags = local.common_tags
  }
}
