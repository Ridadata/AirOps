# ADR-036 — R2 is the real off-site store; LocalStack stays the IaC environment

**Status:** accepted · **Date:** 2026-09-22 · **Builds on:** ADR-033, ADR-034 · **Constrains:** G6

## Context

ADR-034 built the spool, uploader and checkpoint, and proved them against
LocalStack. ADR-033 was explicit that this was not durability: *"No AirOps data
is backed up, off-site, or recoverable as a result of this work."*

A Cloudflare R2 account now exists: a private bucket `airops-raw`, and an S3-API
token scoped to object read/write on it.

## Decision

**R2 becomes the real off-site backend. LocalStack remains the IaC and
integration environment. Both, not either.**

They answer different questions and neither substitutes for the other:

| | LocalStack | R2 |
|---|---|---|
| Proves | Terraform applies, plans clean, destroys | Bytes leave the building and come back |
| Costs | nothing, no account | free tier, real account |
| Runs in CI | yes | no — skipped without credentials |
| Is durability | **no** | yes, off-site |

**The uploader did not change.** That is the result worth recording. Reaching a
real provider required configuration and nothing else, because the code knows
only that it is talking to something S3-compatible.

**Configuration is `AIROPS_S3_*`, not `R2_*`.** Naming the provider in the
configuration vocabulary would mean renaming variables to switch stores — the
same argument that keeps the monitoring vendor out of the telemetry code
(ADR-035). R2, LocalStack and S3 differ here by an endpoint and a region.

## Terraform does NOT extend to R2, and that is the finding

The existing module cannot be pointed at R2, and forcing it would damage the
thing that works. Evidence, measured rather than assumed:

- **`get_public_access_block` returns `NotImplemented`.** R2 does not have that
  API. The module's `aws_s3_bucket_public_access_block` resource has nothing to
  apply against.
- **Every bucket-configuration call returns `AccessDenied` with the collector's
  token**, including `list_buckets`. That is correct and deliberate — see below
  — but it means the runtime credential cannot manage infrastructure even if
  the resources existed.
- **Versioning could not be verified from here.** The module requires it, and
  the noncurrent-version expiry rule depends on it. Answering that needs an
  admin-scoped credential, which this project does not hold and should not.

Managing R2 with Terraform would mean the **Cloudflare provider**
(`cloudflare_r2_bucket`), not the AWS one — a different resource model, a
different credential, and a second environment to keep green. That is a distinct
piece of work, not an extension of this one.

So: **`infrastructure/` stays LocalStack-only. The R2 bucket is provisioned by
hand, once.** The same rule ADR-032 set still applies — nothing aspirational
goes into `infrastructure/`.

## Credential separation, verified rather than asserted

The collector's token can write objects and cannot manage the bucket. A test
asserts this by *attempting* bucket-management calls and requiring them to fail:

```
get_bucket_versioning          AccessDenied
get_bucket_lifecycle_config    AccessDenied
list_buckets                   AccessDenied
get_public_access_block        NotImplemented
```

A token scoped too widely looks identical in normal operation and only shows up
the day something goes wrong, so it is checked in the suite rather than trusted
at creation time.

`force_destroy` stays **false** by default in the module and true only in the
LocalStack fixture. Nothing here weakens it.

## What this does and does not prove

**Proven, on real infrastructure:** bytes reach an off-site store; the stored
object is byte-identical and its SHA-256 matches the checkpoint; every frame
still passes CRC after the round trip; a second run uploads nothing; a re-upload
overwrites byte-identically; and a segment is recoverable when the local copy is
unavailable.

**Not proven:**

- **Not production HA.** One bucket, one region, one account, no failover, no
  restore drill beyond a single segment, and no monitoring of the remote copy.
  R2 replicates within its own infrastructure; this project has measured none of
  that and should claim none of it.
- **Cost is not measured.** The free tier covers what is stored today
  (0.08 MiB of 10 GiB), but no bill has been observed. DoD 14 wants a cost
  export and there is not one.
- **Terraform has not touched R2.** `terraform apply` from zero against the real
  provider has not happened.

## G6 remains partial

DoD 14 asks for *"`terraform apply` from zero; destroy leaves nothing billable;
€0 personal recurring spend"* with evidence *"CI job + cost export"*.

Real off-site durability now exists, which is the value G6 was protecting. But
the criterion as written is not met: the bucket is not Terraform-managed, no
destroy has been exercised against it, and no cost has been measured. **G6 stays
blocked, with the reason now narrower and more specific than "no cloud
account".**

## Revisit when

- An admin-scoped Cloudflare credential exists → assess `cloudflare_r2_bucket`
  and whether a second Terraform environment earns its keep.
- A billing period completes → record measured cost, which is one of the three
  things still standing between here and G6.
