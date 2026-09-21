# The raw zone: an immutable, versioned bucket for spool segments.
#
# Shaped by two rules the project already committed to elsewhere:
#
#   * "Raw is never deleted to reclaim space" (spec 22.2, Backpressure). So
#     there is NO expiration rule on current versions. Objects transition to
#     cheaper storage and stay there; nothing here can remove them.
#
#   * Segment object names are deterministic in `seq` (spec 22.2), so a
#     re-upload after a crash overwrites byte-identically. That makes an old
#     noncurrent version genuinely redundant rather than history worth keeping,
#     which is why noncurrent expiry is the one deletion rule present.

resource "aws_s3_bucket" "raw" {
  bucket = var.bucket_name

  # Defaults to FALSE, which is the only safe production value: the raw zone is
  # the one irreplaceable asset (NFR-02), and a `terraform destroy` that can
  # silently empty it is a footgun pointed at the whole project. The emulator
  # environment sets it true, because a fixture that cannot be torn down is
  # not a fixture.
  force_destroy = var.force_destroy

  # Variable, and not because tagging is optional. LocalStack accepts tags on
  # CreateBucket, returns 200, and stores nothing -- GetBucketTagging answers
  # NoSuchTagSet. Terraform therefore re-adds them on every plan, and the
  # emulator environment can never reach a stable plan with tags set. A real
  # provider gets the default below. See docs/measurements/iac_localstack.md.
  tags = var.tags
}

# Versioning is what makes an accidental overwrite recoverable. It is also what
# the noncurrent-expiry rule below depends on existing.
resource "aws_s3_bucket_versioning" "raw" {
  bucket = aws_s3_bucket.raw.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "raw" {
  bucket = aws_s3_bucket.raw.id

  # The rule must not be evaluated before versioning is on, or the noncurrent
  # clause below applies to a bucket that has no noncurrent versions yet.
  depends_on = [aws_s3_bucket_versioning.raw]

  rule {
    id     = "raw-segments"
    status = "Enabled"

    filter {
      prefix = var.raw_prefix
    }

    # Cool, never delete. A segment is read during backfill and a rebuild of
    # ClickHouse, both rare, so warm storage earns nothing after the first days.
    transition {
      days          = var.transition_after_days
      storage_class = "STANDARD_IA"
    }

    noncurrent_version_expiration {
      noncurrent_days = var.noncurrent_expiry_days
    }
  }
}

# Nothing in the raw zone is public. Stated explicitly rather than relying on
# the provider default, because the default has changed before.
resource "aws_s3_bucket_public_access_block" "raw" {
  bucket = aws_s3_bucket.raw.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}
