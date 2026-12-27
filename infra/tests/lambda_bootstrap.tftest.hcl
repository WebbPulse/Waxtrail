mock_provider "aws" {
  mock_data "aws_caller_identity" {
    defaults = {
      account_id = "229844518062"
    }
  }

  mock_data "aws_region" {
    defaults = {
      region = "us-west-2"
    }
  }

  mock_data "aws_partition" {
    defaults = {
      partition = "aws"
    }
  }

  mock_data "aws_iam_policy_document" {
    defaults = {
      json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}"
    }
  }
}

mock_provider "aws" {
  alias           = "use1"
  override_during = plan

  mock_resource "aws_acm_certificate" {
    defaults = {
      arn = "arn:aws:acm:us-east-1:123456789012:certificate/11111111-1111-1111-1111-111111111111"
      domain_validation_options = [
        {
          domain_name           = "app.waxtrail.dev"
          resource_record_name  = "_validation.app.waxtrail.dev."
          resource_record_type  = "CNAME"
          resource_record_value = "_validation.acm-validations.aws."
        },
      ]
    }
  }
}

mock_provider "aws" {
  alias = "parent_dns"
}

override_data {
  target          = module.api_lambda.data.aws_lambda_function.api_live
  override_during = plan
  values = {
    version = "$LATEST"
  }
}

variables {
  environment               = "staging"
  aws_account_id            = "229844518062"
  checkpoint_retention_days = 1
}

run "every_function_boots_from_the_module_placeholder" {
  command = plan

  assert {
    condition     = local.lambda_bootstrap_package == "placeholder"
    error_message = "Every function must be created from the module-built placeholder, so the first apply needs no bootstrap zip in the artifact bucket."
  }

  assert {
    condition     = module.api_lambda.code_delivery == "ci"
    error_message = "The deploy workflow, not Terraform, must own the API code once the function exists."
  }
}
