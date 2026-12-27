terraform {
  required_version = ">= 1.14.8, <= 1.16.5"

  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.46"
    }
    stripe = {
      source  = "stripe/stripe"
      version = "0.4.0"
    }
  }
}
