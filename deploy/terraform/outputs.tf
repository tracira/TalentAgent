output "app_instance_id" {
  value = aws_instance.app.id
}

output "app_private_ip" {
  value = aws_instance.app.private_ip
}

output "loadgen_instance_id" {
  value = one(aws_instance.loadgen[*].id)
}

output "bucket" {
  value = aws_s3_bucket.backups.bucket
}

output "shell" {
  value = "aws ssm start-session --region ${var.region} --target ${aws_instance.app.id}"
}

output "grafana_tunnel" {
  value = join(" ", [
    "aws ssm start-session --region ${var.region} --target ${aws_instance.app.id}",
    "--document-name AWS-StartPortForwardingSession",
    "--parameters portNumber=3000,localPortNumber=3000",
  ])
}
