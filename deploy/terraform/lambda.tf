# The notify function (docs/adr/0005), only when an address is given. `make lambda` first.
# SES starts in its sandbox: it sends to verified addresses only, here the one address.

locals {
  notify = var.notify_email != ""
}

resource "aws_sesv2_email_identity" "notify" {
  count          = local.notify ? 1 : 0
  email_identity = var.notify_email # SES mails a link that has to be followed once
}

resource "aws_dynamodb_table" "idempotency" {
  count        = local.notify ? 1 : 0
  name         = "talentagent-notify"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "id"

  attribute {
    name = "id"
    type = "S"
  }

  ttl {
    attribute_name = "expiration"
    enabled        = true
  }
}

data "archive_file" "notify" {
  count       = local.notify ? 1 : 0
  type        = "zip"
  source_dir  = "${path.module}/../../build/notify"
  output_path = "${path.module}/../../build/notify.zip"
}

resource "aws_iam_role" "notify" {
  count = local.notify ? 1 : 0
  name  = "talentagent-notify"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "lambda.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy_attachment" "notify_logs" {
  count      = local.notify ? 1 : 0
  role       = aws_iam_role.notify[0].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_iam_role_policy" "notify" {
  count = local.notify ? 1 : 0
  name  = "notify"
  role  = aws_iam_role.notify[0].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem"]
        Resource = aws_dynamodb_table.idempotency[0].arn
      },
      {
        Effect   = "Allow"
        Action   = "ses:SendEmail"
        Resource = aws_sesv2_email_identity.notify[0].arn
      },
    ]
  })
}

resource "aws_cloudwatch_log_group" "notify" {
  count             = local.notify ? 1 : 0
  name              = "/aws/lambda/talentagent-notify"
  retention_in_days = 14
}

resource "aws_lambda_function" "notify" {
  count            = local.notify ? 1 : 0
  function_name    = "talentagent-notify"
  role             = aws_iam_role.notify[0].arn
  runtime          = "python3.12"
  handler          = "handler.handler"
  filename         = data.archive_file.notify[0].output_path
  source_code_hash = data.archive_file.notify[0].output_base64sha256
  timeout          = 10
  memory_size      = 256
  depends_on       = [aws_cloudwatch_log_group.notify]

  environment {
    variables = {
      IDEMPOTENCY_TABLE = aws_dynamodb_table.idempotency[0].name
      NOTIFY_FROM       = var.notify_email
      NOTIFY_TO         = var.notify_email
    }
  }
}
