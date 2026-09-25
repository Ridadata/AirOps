output "bucket_name" {
  description = "The raw-zone bucket under Terraform management."
  value       = cloudflare_r2_bucket.raw.name
}

output "bucket_location" {
  description = <<-TEXT
    Where R2 actually placed the bucket. Read from the API rather than asserted
    in the configuration, because `location` is only honoured at creation time.
  TEXT
  value       = cloudflare_r2_bucket.raw.location
}

output "storage_class" {
  description = "Default storage class for newly uploaded objects."
  value       = cloudflare_r2_bucket.raw.storage_class
}

output "creation_date" {
  description = "Proof this bucket predates Terraform: it was imported, not created."
  value       = cloudflare_r2_bucket.raw.creation_date
}
