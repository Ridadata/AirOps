# The raw zone, as it already exists.
#
# This configuration is an IMPORT TARGET, not a creation. `airops-raw` holds the
# only copy of every observation collected so far, and Terraform adopting it must
# be a no-op against reality. Two guards make that hard to get wrong by accident:
#
#   1. `prevent_destroy` below. Terraform refuses to destroy this bucket even if
#      somebody runs `terraform destroy` in this directory.
#
#   2. The disposable bucket used for the create/destroy proof lives in a
#      SEPARATE directory with its own state (`../r2-probe`). A destroy there
#      cannot reach this bucket, because this state is not loaded.
#
# Attributes are deliberately minimal. `location` is only honoured when a bucket
# is first created and is best-effort even then, so asserting one on an existing
# bucket invites a replacement proposal -- the exact outcome that must never be
# accepted here. Anything beyond name and account is added only after
# `terraform state show` reports what the bucket actually is.

resource "cloudflare_r2_bucket" "raw" {
  account_id = var.account_id
  name       = var.bucket_name

  lifecycle {
    # The raw zone is the one irreplaceable asset (NFR-02). A plan that proposes
    # replacing or destroying it is a bug in the plan, not an instruction, and
    # this turns that into a hard error rather than a prompt somebody hurries
    # past at midnight.
    prevent_destroy = true
  }
}

# Lifecycle: transition only, never expiry -- AND OFF BY DEFAULT.
#
# **`cloudflare_r2_bucket_lifecycle` does not support `terraform import`.** So
# unlike the bucket above, this resource cannot adopt what already exists: the
# first apply would CREATE a lifecycle configuration, replacing whatever rules
# the bucket currently has. On a bucket holding the only copy of the data, a
# resource that can only overwrite is not something to enable by default.
#
# `count = 0` until an operator has read the bucket's current rules out of the
# Cloudflare API and confirmed that asserting these is what they want. Importing
# the bucket and proving an empty plan happens first, with this inert.
#
# §22.2 is categorical that raw is never deleted to reclaim space, so
# `delete_objects_transition` is absent by policy rather than by oversight -- the
# provider offers it and this configuration declines it.
#
# There is no noncurrent-version rule because R2 has no object versioning to
# create noncurrent versions. The S3 module has one; that clause has no meaning
# here. See ADR-040.
resource "cloudflare_r2_bucket_lifecycle" "raw" {
  count = var.manage_lifecycle ? 1 : 0

  account_id  = var.account_id
  bucket_name = cloudflare_r2_bucket.raw.name

  rules = [{
    id      = "raw-segments-cool"
    enabled = true

    conditions = {
      prefix = var.raw_prefix
    }

    storage_class_transitions = [{
      condition = {
        # SECONDS, not days. R2's API takes an age in seconds where S3 takes
        # days, and a silent factor-of-86,400 error here would move objects to
        # cold storage thirty seconds after upload instead of thirty days.
        max_age = var.transition_after_days * 24 * 60 * 60
        type    = "Age"
      }
      storage_class = "InfrequentAccess"
    }]
  }]
}
