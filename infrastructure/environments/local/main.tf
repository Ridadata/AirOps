# The local environment. A test fixture (ADR-033), not a deployment.
#
# It exists so the IaC work is verifiable before a cloud account does: apply
# really provisions, plan really reports drift, destroy really removes.

module "raw_storage" {
  source = "../../modules/object-storage"

  bucket_name = var.bucket_name

  # Empty ONLY here. LocalStack drops bucket tags silently, so any non-empty
  # map makes `plan` report drift forever and the idempotence check below can
  # never pass. The real tag set is the module's default.
  tags = {}

  # True ONLY here. The destroy half of the apply/destroy cycle is the point of
  # this environment, and the bucket holds test objects by then.
  force_destroy = true
}
