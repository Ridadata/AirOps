# The disposable bucket, in its OWN directory with its OWN state.
#
# DoD 14 asks for "`terraform apply` from zero; destroy leaves nothing billable".
# Proving that requires a destroy, and a destroy must not be able to reach the
# raw zone. Separate directory, separate state file: the raw bucket is not in
# this state, so `terraform destroy` here cannot touch it even in principle.
#
# That is a stronger guarantee than a `prevent_destroy` flag, because it does not
# depend on anybody reading the flag.

terraform {
  required_version = ">= 1.9"

  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.25"
    }
  }
}
