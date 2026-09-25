variable "account_id" {
  description = <<-TEXT
    Cloudflare account id. Not a secret -- it is the hostname of every R2
    endpoint the collector already uses -- but it is account-specific, so it has
    no default and must be supplied.
  TEXT
  type        = string
}

variable "bucket_name" {
  description = "The raw zone. This bucket holds the only copy of collected observations."
  type        = string
  default     = "airops-raw"
}

variable "raw_prefix" {
  description = "Key prefix the lifecycle rule applies to."
  type        = string
  default     = "raw/"
}

variable "transition_after_days" {
  description = <<-TEXT
    Days before an object moves to Infrequent Access. R2 expresses lifecycle
    conditions in SECONDS, so this is converted where it is used -- a difference
    from the S3 module worth keeping visible rather than hiding in a local.
  TEXT
  type        = number
  default     = 30
}

variable "manage_lifecycle" {
  description = <<-TEXT
    Whether Terraform asserts the lifecycle rule on the raw bucket.

    FALSE by default, and not out of timidity: `cloudflare_r2_bucket_lifecycle`
    cannot be imported, so enabling it makes Terraform CREATE a configuration
    that replaces whatever rules the bucket already has. The import proof runs
    with this off, so the only thing Terraform adopts is the bucket itself and
    the plan can be required to be empty.

    Turn it on deliberately, after reading the bucket's current rules.
  TEXT
  type        = bool
  default     = false
}
