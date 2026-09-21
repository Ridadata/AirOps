variable "bucket_name" {
  description = "Name of the raw-zone bucket."
  type        = string
}

variable "raw_prefix" {
  description = "Key prefix the lifecycle rule applies to."
  type        = string
  default     = "raw/"
}

variable "transition_after_days" {
  description = "Days before a current object moves to infrequent-access storage."
  type        = number
  default     = 30
}

variable "noncurrent_expiry_days" {
  description = <<-TEXT
    Days before a NONCURRENT version is removed. Safe because segment names are
    deterministic, so a noncurrent version is a byte-identical re-upload rather
    than lost history. Current versions are never expired.
  TEXT
  type        = number
  default     = 7
}


variable "tags" {
  description = <<-TEXT
    Tags for the bucket. Defaults to the real set; the LocalStack environment
    passes an empty map because the emulator silently drops bucket tags, which
    would otherwise show as drift on every plan forever.
  TEXT
  type        = map(string)
  default = {
    Project = "airops"
    Zone    = "raw"
    Managed = "terraform"
  }
}

variable "force_destroy" {
  description = "Allow destroying a non-empty bucket. FALSE everywhere real; true only for the disposable emulator fixture."
  type        = bool
  default     = false
}
