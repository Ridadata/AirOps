output "bucket_name" {
  description = "The raw-zone bucket name."
  value       = aws_s3_bucket.raw.id
}

output "bucket_arn" {
  description = "ARN, used by the collector's write-only policy."
  value       = aws_s3_bucket.raw.arn
}

output "raw_prefix" {
  description = "Prefix the lifecycle rule and the write policy both scope to."
  value       = var.raw_prefix
}

