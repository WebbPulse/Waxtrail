provider "aws" {
  region = var.aws_region

  default_tags {
    tags = local.common_tags
  }
}

provider "stripe" {
  api_key = var.stripe_api_key
}
