# terraform -chdir=deploy/terraform test
# Mocked providers: no account and no credentials. It checks that the configuration evaluates and
# holds the promises of docs/adr/0007, not that AWS accepts it.

mock_provider "aws" {
  mock_data "aws_ssm_parameter" {
    defaults = {
      value = "ami-0123456789abcdef0"
    }
  }
  mock_data "aws_availability_zones" {
    defaults = {
      names = ["us-east-1a"]
    }
  }
  mock_resource "aws_iam_role" {
    defaults = {
      arn = "arn:aws:iam::123456789012:role/mock"
    }
  }
  mock_resource "aws_lambda_function" {
    defaults = {
      arn = "arn:aws:lambda:us-east-1:123456789012:function:mock"
    }
  }
}

mock_provider "random" {}
mock_provider "archive" {}

variables {
  budget_email = "alerts@example.com"
}

run "defaults" {
  command = apply

  assert {
    condition     = length(aws_lambda_function.notify) == 0 && length(aws_sesv2_email_identity.notify) == 0
    error_message = "Without an address there must be no function and no mail identity."
  }
  assert {
    condition     = aws_instance.app.instance_type == "m6i.xlarge" && length(aws_instance.loadgen) == 1
    error_message = "The load test needs the app instance and a generator."
  }
  assert {
    condition     = aws_instance.app.metadata_options[0].http_tokens == "required" && aws_instance.app.metadata_options[0].http_put_response_hop_limit == 2
    error_message = "IMDSv2 must be required, with a hop for containers."
  }
  assert {
    condition     = length(aws_vpc_security_group_ingress_rule.from_allowed) == 0
    error_message = "By default only the load generator reaches the app."
  }
  assert {
    condition     = aws_vpc_security_group_ingress_rule.from_loadgen.from_port == 443 && aws_vpc_security_group_ingress_rule.from_loadgen.to_port == 443
    error_message = "Only 443 is opened."
  }
  assert {
    condition     = strcontains(aws_instance.app.user_data, "talentagent-backup.timer") && strcontains(aws_instance.app.user_data, "OnBootSec=8h")
    error_message = "The app instance backs up daily and stops itself."
  }
  assert {
    condition     = !strcontains(aws_instance.loadgen[0].user_data, "talentagent-backup") && strcontains(aws_instance.loadgen[0].user_data, "APP_ADDRESS=${aws_instance.app.private_ip}")
    error_message = "The generator has no backups and knows where the app is."
  }
}

run "budget_counts_usage_before_credits" {
  command = apply

  assert {
    condition     = aws_budgets_budget.monthly.cost_types[0].include_credit == false
    error_message = "Credits would offset the cost and no alert would be sent."
  }
}

run "with_mail_and_no_generator" {
  command = apply

  variables {
    notify_email    = "me@example.com"
    loadgen_enabled = false
    auto_stop_hours = 0
  }

  assert {
    condition     = strcontains(aws_instance.app.user_data, "NOTIFY_LAMBDA=talentagent-notify")
    error_message = "The app must be told the function's name."
  }
  assert {
    condition     = strcontains(aws_iam_role_policy.app.policy, "lambda:InvokeFunction")
    error_message = "The app must be allowed to invoke the function."
  }
  assert {
    condition     = length(aws_instance.loadgen) == 0 && !strcontains(aws_instance.app.user_data, "autostop")
    error_message = "No generator, and no automatic stop when it is turned off."
  }
}
