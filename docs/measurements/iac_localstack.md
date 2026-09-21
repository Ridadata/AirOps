# IaC against LocalStack — what was verified, and what was not

ADR-033. Everything below was executed on this machine; the commands are given
so it can be repeated.

```
make localstack        # docker compose up -d localstack
make tf-verify         # apply -> plan -> destroy
make test-iac          # the same cycle, as assertions
```

## The cycle

| Step | Result |
|---|---|
| `terraform apply` from an empty state | **7 resources added** |
| `terraform plan -detailed-exitcode` immediately after | **exit 0** — no drift |
| `terraform destroy` | **7 resources destroyed** |
| Buckets, local IAM policies and roles remaining afterwards | **none** |

The middle row is the one that matters. Exit 0 means Terraform wants nothing:
no perpetual diff, no resource the provider cannot round-trip. It is the same
property the ingest pipeline is held to, applied to infrastructure.

## What was verified

| Property | How |
|---|---|
| Bucket exists | `list_buckets` |
| Versioning `Enabled` | `get_bucket_versioning` |
| Lifecycle rule `raw-segments`, prefix `raw/` | `get_bucket_lifecycle_configuration` |
| Transition to `STANDARD_IA` after 30 days | same |
| Noncurrent versions expire after 7 days | same |
| **No expiry on current versions** | asserted **absent** — spec §22.2 says raw is never deleted |
| Public access fully blocked | `get_public_access_block` |
| An overwrite produces a second version | two `put_object` calls → `list_object_versions` returns 2 |
| Collector policy is write-only, with an explicit deny on delete | `get_policy_version`, document inspected |

Nine assertions, in `tests/integration/test_iac_localstack.py`, marked `iac`, plus a tenth
that turns a skip into a failure whenever `CI` is set -- see the note below.

## Coverage baseline

Measured at the same time, scoped to the algorithm modules as §47.1 specifies.

| Module | Statements | Branch coverage |
|---|---|---|
| `airops/core/asma.py` | 113 | 99% |
| `airops/core/identity.py` | 46 | 95% |
| `airops/core/calibration.py` | 56 | 94% |
| `airops/core/trajectory.py` | 63 | 94% |
| `airops/core/events.py` | 153 | 93% |
| `airops/core/runway.py` | 92 | 91% |
| **Total** | **621** | **95%** |

Above §47.1's 80% target. **No threshold is enforced**, deliberately: the
number is now measured, and a floor picked after seeing it would be
decoration. It is recorded here so a future drop is visible.

Codecov is not wired up. The repository is private and the Student Pack route
is the one that already failed for Azure, so coverage is produced as a CI
artifact instead. Adding an upload later is a two-line change.

---

# What this does NOT establish

## It is not durability

LocalStack runs on the same host as everything else, in an ephemeral container,
and `make clean` deletes its volume. §42.2 already settled this argument against
a different emulator — *"MinIO on the same host that could fail is not
durability"* — and nothing about LocalStack changes it. **No AirOps data is
backed up, off-site, or recoverable as a result of this work.**

## No IAM policy was proven to deny anything

LocalStack Community creates IAM roles and policies and **does not enforce
them**. A request the collector's policy forbids still succeeds against the
emulator. Every IAM assertion here is about the SHAPE of the document — that it
applies, that it grants `s3:PutObject` and nothing else, that it carries an
explicit deny on deletion. Whether that policy would actually stop a delete is
untested, and cannot be tested on this tier.

## It does not close G6

DoD 14 asks for *"`terraform apply` from zero; destroy leaves nothing billable;
€0 personal recurring spend"* with evidence *"CI job + cost export"*. There is
no provider, no bill and no cost export here. **G6 stays blocked.** This work
de-risks it; it does not satisfy it.

## The resource definitions are AWS-shaped, and the target is Oracle

What transfers to a real provider is the workflow — init, plan, apply,
idempotence, destroy, module layout — and this test harness. The
`aws_s3_bucket` resources themselves will need rewriting against the OCI
provider or repointing at its S3-compatibility endpoint.

---

# Emulator fidelity gaps, measured

Two were found. Both are recorded because "the emulator behaves like the cloud"
is precisely the assumption this arrangement invites and does not earn.

### 1. LocalStack 4.0 could not apply a lifecycle configuration at all

The AWS provider ends that resource's create by polling
`GetBucketLifecycleConfiguration` until the returned rules match what it sent.
Against **LocalStack 4.0** the poll never went true and create failed after
three minutes — on provider **5.100 and 6.65 alike**, and with or without the
transition clause, so it was not the configuration.

LocalStack 4.0 *was* storing the rule correctly: `aws s3api
get-bucket-lifecycle-configuration` returned it complete. The gap was in the
provider's consistency contract.

**Resolved by upgrading the emulator to 4.9**, which applies it cleanly. A
workaround gating the resource behind a variable was written first and then
removed — the emulator was two years old, and the fix was to stop using an
emulator two years older than the provider.

### 2. LocalStack silently drops S3 bucket tags

`CreateBucket` with tags returns 200. `GetBucketTagging` then answers
`NoSuchTagSet`. The tags are accepted and not stored.

Terraform therefore re-adds them on every plan, and the environment can never
reach a stable plan — the idempotence check above would fail forever for a
reason that has nothing to do with the configuration being wrong.

**Resolved by making `tags` a module variable** with the real tag set as its
default, and passing `{}` in the local environment only, with the reason at the
call site. The module stays correct for a real provider.

### A third, not an emulator gap

`force_destroy` defaults to **false** in the module and is set true only in the
local environment. That is not a workaround: the raw zone is the one
irreplaceable asset (NFR-02), and a `terraform destroy` able to empty it
silently is a footgun. A disposable fixture is the one place it belongs.

---

# A skip that reported green

The first CI run of this job passed with **eight of nine assertions skipped**.
The fixture decided whether the emulator was up by inspecting a container named
`airops-localstack` -- which exists under docker compose and does not exist as a
GitHub service container. So on the runner it skipped everything, and the job
went green.

Caught by reading the job log rather than the tick. Two changes followed: the
fixture now probes the emulator's own health endpoint, which works in both
environments, and a separate test fails outright when `CI` is set and the
emulator is unreachable. Skipping is a reasonable answer on a laptop; on a
runner that provisioned the service, it is a broken job.

# Environment notes

**Terraform runs in a container**, via `scripts/tf.sh`. Not a preference: on
this machine a local security product intercepts loopback TLS, and Terraform's
plugin handshake fails with *"certificate signed by unknown authority"* before
the provider can answer a single call. Inside a container the loopback is the
container's own and the handshake completes.

This is the third form the same interception has taken — after outbound HTTPS
from Python (fixed with the OS trust store, see the TLS runbook) and `winget`
refusing its own package source. The containerised toolchain also pins the
Terraform version identically here and in CI, which is worth having anyway.
