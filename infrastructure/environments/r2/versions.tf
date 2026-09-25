# The REAL R2 environment. Cloudflare's own provider, not the AWS provider
# pointed at an S3-compatible endpoint.
#
# **Why not one module across both providers.** R2 does not implement
# PutBucketVersioning, PutBucketTagging or PutPublicAccessBlock -- three of the
# four resources in `modules/object-storage` -- so an AWS-provider module aimed
# at R2 would be mostly `count = 0`. That is not portability, it is a module
# pretending two things are the same shape. The emulator environment keeps the
# AWS provider because LocalStack implements those APIs and the exercise is
# worth having; this environment describes what R2 actually is.
#
# State is a LOCAL file, gitignored. A single operator needs no locking, and the
# state here is reconstructible by import -- the bucket is the irreplaceable
# thing, not the record of it.

terraform {
  required_version = ">= 1.9"

  required_providers {
    cloudflare = {
      source  = "cloudflare/cloudflare"
      version = "~> 5.25"
    }
  }
}
