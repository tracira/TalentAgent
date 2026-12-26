# One app instance and, for load tests, one load generator beside it (docs/adr/0007).
# Nothing listens for SSH: use SSM Session Manager. docs/runbooks/deploy.md is the way in.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.75"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.9"
    }
    archive = {
      source  = "hashicorp/archive"
      version = "~> 2.8"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { Project = "talentagent" }
  }
}

data "aws_vpc" "default" {
  default = true
}

data "aws_availability_zones" "available" {
  state = "available"
}

# Both instances go in one subnet, so the load generator is in the same zone as the app.
data "aws_subnet" "one" {
  vpc_id            = data.aws_vpc.default.id
  availability_zone = data.aws_availability_zones.available.names[0]
  default_for_az    = true
}

data "aws_ssm_parameter" "ubuntu" {
  name = "/aws/service/canonical/ubuntu/server/24.04/stable/current/amd64/hvm/ebs-gp3/ami-id"
}

# --- network ----------------------------------------------------------------------------------

resource "aws_security_group" "app" {
  name        = "talentagent-app"
  description = "HTTPS from the load generator and allowed addresses only"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_security_group" "loadgen" {
  name        = "talentagent-loadgen"
  description = "Nothing comes in"
  vpc_id      = data.aws_vpc.default.id
}

resource "aws_vpc_security_group_ingress_rule" "from_loadgen" {
  security_group_id            = aws_security_group.app.id
  referenced_security_group_id = aws_security_group.loadgen.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_ingress_rule" "from_allowed" {
  for_each          = toset(var.allowed_cidrs)
  security_group_id = aws_security_group.app.id
  cidr_ipv4         = each.value
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_egress_rule" "all" {
  for_each = {
    app     = aws_security_group.app.id
    loadgen = aws_security_group.loadgen.id
  }
  security_group_id = each.value
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

# --- instances --------------------------------------------------------------------------------

resource "aws_instance" "app" {
  ami                                  = nonsensitive(data.aws_ssm_parameter.ubuntu.value)
  instance_type                        = var.app_instance_type
  subnet_id                            = data.aws_subnet.one.id
  associate_public_ip_address          = true # for packages and images; nothing comes in
  vpc_security_group_ids               = [aws_security_group.app.id]
  iam_instance_profile                 = aws_iam_instance_profile.this["app"].name
  instance_initiated_shutdown_behavior = "stop"

  metadata_options {
    http_tokens                 = "required"
    http_put_response_hop_limit = 2 # containers on the bridge network use the instance role
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 60
    encrypted   = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    role            = "app"
    region          = var.region
    repo_url        = var.repo_url
    backup_bucket   = aws_s3_bucket.backups.bucket
    notify_lambda   = local.notify ? aws_lambda_function.notify[0].function_name : ""
    app_address     = ""
    auto_stop_hours = var.auto_stop_hours
  })

  tags = { Name = "talentagent-app" }

  lifecycle {
    ignore_changes = [ami] # a newer image must not replace a running instance and its data
  }
}

resource "aws_instance" "loadgen" {
  count = var.loadgen_enabled ? 1 : 0

  ami                                  = nonsensitive(data.aws_ssm_parameter.ubuntu.value)
  instance_type                        = var.loadgen_instance_type
  subnet_id                            = data.aws_subnet.one.id
  associate_public_ip_address          = true
  vpc_security_group_ids               = [aws_security_group.loadgen.id]
  iam_instance_profile                 = aws_iam_instance_profile.this["loadgen"].name
  instance_initiated_shutdown_behavior = "stop"

  metadata_options {
    http_tokens = "required"
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = 20
    encrypted   = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tftpl", {
    role            = "loadgen"
    region          = var.region
    repo_url        = var.repo_url
    backup_bucket   = aws_s3_bucket.backups.bucket
    notify_lambda   = ""
    app_address     = aws_instance.app.private_ip
    auto_stop_hours = var.auto_stop_hours
  })

  tags = { Name = "talentagent-loadgen" }

  lifecycle {
    ignore_changes = [ami]
  }
}

# --- secrets, backups, spending ---------------------------------------------------------------

# Generated here, so they are also in the Terraform state: keep the state private.
locals {
  secrets = toset(["postgres-password", "jwt-secret"])
}

resource "random_password" "secret" {
  for_each = local.secrets
  length   = 48
  special  = false # they go into a URL and an env file
}

resource "aws_ssm_parameter" "secret" {
  for_each = local.secrets
  name     = "/talentagent/${each.key}"
  type     = "SecureString"
  value    = random_password.secret[each.key].result
}

# Database backups, the dataset on its way in and load-test results on their way out.
resource "aws_s3_bucket" "backups" {
  bucket_prefix = "talentagent-"
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket                  = aws_s3_bucket.backups.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id
  rule {
    id     = "expire-backups"
    status = "Enabled"
    filter {
      prefix = "db/"
    }
    expiration {
      days = 14
    }
  }
}

resource "aws_budgets_budget" "monthly" {
  name         = "talentagent"
  budget_type  = "COST"
  limit_amount = tostring(var.budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  # Count what is used before credits: net of them the cost reads zero, and no mail is sent
  # until the credits are gone.
  cost_types {
    include_credit = false
  }

  # A new account has no history to forecast from, so the full amount is watched as spent too.
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}
