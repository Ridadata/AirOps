# Every setting here exists to point a real AWS provider at a local emulator.
#
# The credentials are the literal strings LocalStack expects and are not
# secrets: they authenticate to nothing, and NFR-07 is about long-lived secrets
# in the repository, which these are the opposite of. A real environment reads
# its credentials from the environment and commits none of them.

provider "aws" {
  region = var.region

  access_key = "test"
  secret_key = "test"

  # LocalStack serves every API from one edge port, so virtual-host-style
  # addressing (bucket.s3.amazonaws.com) does not resolve. Path style does.
  s3_use_path_style = true

  # Each of these skips a call to real AWS metadata or STS endpoints that do
  # not exist here. Without them `plan` hangs until the metadata timeout.
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
  skip_region_validation      = true

  endpoints {
    s3  = var.localstack_endpoint
    iam = var.localstack_endpoint
    sts = var.localstack_endpoint
  }
}
