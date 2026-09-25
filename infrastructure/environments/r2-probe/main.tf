# A bucket that exists only to be destroyed.
#
# It is created empty, nothing ever writes to it, and its whole purpose is to
# demonstrate the cycle DoD 14 asks for: apply from zero, a clean second plan,
# then destroy leaving nothing billable.
#
# `force_destroy` does not appear because `cloudflare_r2_bucket` has no such
# argument -- and it is not needed, because this bucket is never written to. The
# raw zone's protection is that it lives in another state entirely.

variable "account_id" {
  description = "Cloudflare account id."
  type        = string
}

variable "probe_bucket_name" {
  description = <<-TEXT
    Name of the disposable bucket. Uniquely suffixed by the caller so a failed
    run never collides with a leftover, and unmistakably disposable so nobody
    mistakes it for a zone that matters.
  TEXT
  type        = string

  validation {
    # A name without this prefix would mean the proof is pointed at something
    # else. Cheap to check, and the failure it prevents is destroying real data.
    condition     = startswith(var.probe_bucket_name, "airops-iac-probe-")
    error_message = "The probe bucket must be named airops-iac-probe-* so it cannot be confused with a real zone."
  }
}

resource "cloudflare_r2_bucket" "probe" {
  account_id = var.account_id
  name       = var.probe_bucket_name
}

output "probe_bucket_name" {
  value = cloudflare_r2_bucket.probe.name
}

output "probe_bucket_location" {
  value = cloudflare_r2_bucket.probe.location
}
