output "bucket_name" {
  description = "Raw-zone bucket, consumed by the verification test."
  value       = module.raw_storage.bucket_name
}

output "raw_prefix" {
  value = module.raw_storage.raw_prefix
}

output "collector_role_name" {
  value = aws_iam_role.collector.name
}

output "collector_policy_arn" {
  value = aws_iam_policy.collector_write_only.arn
}

output "endpoint" {
  description = "Where these resources live. An emulator -- see ADR-033."
  value       = var.localstack_endpoint
}
