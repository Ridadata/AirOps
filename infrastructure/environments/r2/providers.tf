# The token is NOT referenced here.
#
# The provider reads `CLOUDFLARE_API_TOKEN` from the environment by itself, so
# naming it in HCL would only create somewhere for it to leak: a variable can be
# echoed by `terraform console`, written into a .tfvars file, or captured in a
# plan file. Left out entirely, the credential exists in one place -- the
# operator's environment -- and nowhere in this repository.
#
# Required permission: **Workers R2 Storage Write** (account-scoped). That token
# can create and delete buckets, which is precisely why the collector must never
# hold it. The collector has an R2 *S3* access key scoped to object read/write on
# one bucket; the two are different credentials with different blast radii, and
# `.env.example` names them separately.

provider "cloudflare" {}
