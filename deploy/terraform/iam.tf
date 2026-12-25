# The instances' roles. SSM Session Manager needs AmazonSSMManagedInstanceCore, which also lets an
# instance read any parameter in the account (docs/adr/0007).

resource "aws_iam_role" "this" {
  for_each = toset(["app", "loadgen"])
  name     = "talentagent-${each.key}"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Action    = "sts:AssumeRole"
      Principal = { Service = "ec2.amazonaws.com" }
    }]
  })
}

resource "aws_iam_instance_profile" "this" {
  for_each = aws_iam_role.this
  name     = each.value.name
  role     = each.value.name
}

resource "aws_iam_role_policy_attachment" "ssm" {
  for_each   = aws_iam_role.this
  role       = each.value.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy" "app" {
  name = "app"
  role = aws_iam_role.this["app"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat(
      [
        {
          Effect   = "Allow"
          Action   = "ssm:GetParameter"
          Resource = [for p in aws_ssm_parameter.secret : p.arn]
        },
        {
          Effect   = "Allow"
          Action   = ["s3:GetObject", "s3:PutObject"]
          Resource = "${aws_s3_bucket.backups.arn}/*"
        },
      ],
      [for f in aws_lambda_function.notify : {
        Effect   = "Allow"
        Action   = "lambda:InvokeFunction"
        Resource = f.arn
      }],
    )
  })
}

resource "aws_iam_role_policy" "loadgen" {
  name = "loadgen"
  role = aws_iam_role.this["loadgen"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = "ssm:GetParameter" # to sign the test's own tokens
        Resource = aws_ssm_parameter.secret["jwt-secret"].arn
      },
      {
        Effect   = "Allow"
        Action   = "s3:PutObject"
        Resource = "${aws_s3_bucket.backups.arn}/results/*"
      }
    ]
  })
}
