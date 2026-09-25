# ADR-040 — Two providers for two environments, and what R2 does not do

**Status:** proposed · **Date:** 2026-09-25 · **Builds on:** ADR-032, ADR-033, ADR-036 · **Closes toward:** G6, DoD 14

## Context

ADR-033 built `infrastructure/` against LocalStack and said plainly that it does
not close G6: *"there is no provider, no bill, and no cost export."* ADR-036 then
pointed the uploader at a real R2 bucket created **by hand in the dashboard**. So
the one piece of real infrastructure the project owns is the piece no code
describes.

DoD 14 asks for `terraform apply` from zero, a destroy that leaves nothing
billable, €0 recurring spend, evidenced by a CI job and a cost export.

## Decision 1 — two providers, and no pretence of one module

The AWS provider stays for the emulator. **Cloudflare's own provider manages the
real bucket.**

The tempting alternative was one module for both, differing only by endpoint and
credentials — the shape the uploader itself uses, where `AIROPS_S3_*` covers
LocalStack, R2 and S3 alike. It does not survive contact with R2's API surface.
Of the four resources in `modules/object-storage`:

| Resource | R2 |
|---|---|
| bucket | supported |
| lifecycle configuration | supported |
| **versioning** | **`PutBucketVersioning` not implemented** |
| **public access block** | **`PutPublicAccessBlock` not implemented** |
| bucket **tags** | **`PutBucketTagging` not implemented** |

Confirmed twice: against Cloudflare's published S3-compatibility list, and by
probing the live bucket, which answers `NotImplemented` for
`get_public_access_block` and `get_bucket_policy`.

A shared module would therefore be three-quarters `count = 0`. That is not
portability; it is a module asserting two things have the same shape so that a
diagram looks tidier. The uploader's provider-neutrality is real because the
*object* API is genuinely common — `PutObject` and `HeadObject` behave the same
everywhere. Bucket *management* does not, and pretending otherwise would hide
exactly the facts the next reader needs.

**The uploader is unchanged by this decision.** Nothing in the data path learns
the word Cloudflare; the `AIROPS_S3_*` boundary stands.

## Decision 2 — the raw zone is imported, and cannot be destroyed

`airops-raw` holds 51 objects and 6,600,215 bytes whose durability the
supervised soak verified segment by segment. Terraform adopting it must be a
no-op against reality.

Three independent guards, because one is a preference and three is a design:

1. **`prevent_destroy = true`** on the bucket. Terraform errors rather than
   prompts.
2. **The disposable bucket lives in a separate directory with separate state.**
   A `terraform destroy` there cannot reach the raw zone, because that state is
   not loaded. This is stronger than a flag: it does not depend on anyone reading
   the flag.
3. **The probe bucket's name is validated** to start with `airops-iac-probe-`,
   so a mistyped variable fails at plan time instead of pointing the proof at
   something real.

Attributes are minimal on purpose. `location` is honoured only when a bucket is
first created and is best-effort even then, so asserting one on an existing
bucket invites a replacement proposal — the single outcome that must never be
accepted here. Anything beyond name and account is added only after
`terraform state show` reports what the bucket actually is.

## Decision 3 — lifecycle transitions only, never expiry

The R2 provider offers `delete_objects_transition`. This configuration declines
it, because §22.2 is categorical that raw is never deleted to reclaim space. The
absence is a policy, not an omission.

There is no noncurrent-version rule because **R2 has no object versioning**, so
there are no noncurrent versions for a rule to act on.

One unit conversion is worth stating rather than burying: **R2 expresses
lifecycle ages in seconds where S3 uses days.** Thirty days is 2,592,000 —
a silent factor-of-86,400 error would move objects to cold storage thirty
seconds after upload.

## Decision 4 — the overwrite protection AirOps actually relies on

The S3 module says *"Versioning is what makes an accidental overwrite
recoverable."* **On R2 it does not, because there is no versioning.** Saying so is
the point of this section; the alternative is a durability claim that quietly
stopped being true when the provider changed.

What actually protects the raw zone:

- **Deterministic object naming.** A segment's key is derived from its own
  filename, so a re-upload produces the same key and byte-identical content. An
  "overwrite" is a no-op, which is why the upload path is idempotent at all.
- **Read-back verification.** Every PUT is followed by a `HeadObject` size check
  before the checkpoint records it, so a write that did not land is never
  claimed.
- **Checkpoint-then-delete ordering.** A local segment is removed only after the
  checkpoint confirms it and a grace period passes.

All three were measured in the supervised soak: 34/34 objects byte-identical,
zero duplicates across a 41-minute outage and an eight-segment backlog.

## Decision 5 — least privilege, corrected

`environments/local/iam.tf` granted `s3:PutObject` alone, above a comment
claiming *"the collector never reads back what it uploaded"*. That was **wrong
about the code**: `Uploader.upload_one` calls `head_object` immediately after
every PUT, deliberately (ADR-034). HeadObject is authorised by `s3:GetObject`, so
enforced, that policy would have made **every upload a counted failure**.

LocalStack does not enforce IAM, which is why it survived review and surfaced
only when moving toward a provider that does. **A policy nothing enforces is a
document, not a control** — the same lesson as the systemd keys that parsed
cleanly and did nothing.

Read-back verification and a write-only credential are mutually exclusive.
Verification wins, because it is what makes the checkpoint trustworthy.

For R2 the model is not IAM at all — it is API-token scopes:

| Credential | Scope | Held by |
|---|---|---|
| R2 **S3 access key** | object read + write, one bucket | the collector, in `.env` |
| Cloudflare **API token** | `Workers R2 Storage Write` (account) — can create and delete buckets | the operator running Terraform, in the environment only |

The second never reaches the collector, is never named in HCL, and is never
committed. The provider reads it from `CLOUDFLARE_API_TOKEN` itself, so there is
no variable for it to leak through — no `terraform console` echo, no `.tfvars`,
no plan-file capture.

**R2 cannot express a deny.** The S3 policy's explicit `Deny` on
`DeleteObject` has no R2 equivalent; the protection there is that the collector's
key is scoped to object read/write and the code never calls delete on a remote
object. That is weaker, and it is stated rather than papered over.

## Rejected

**One module across both providers.** See Decision 1.

**Managing the raw bucket and the probe bucket in one state.** A destroy would
then be one `-target` flag away from the irreplaceable asset.

**`force_destroy` on the raw zone.** `cloudflare_r2_bucket` has no such argument,
and if it did the answer would still be no.

**A remote state backend in R2.** Chicken-and-egg — the state bucket would need
to exist before Terraform could manage it — for a single operator who needs no
locking, over state that is reconstructible by import.

**Recreating the bucket to make it Terraform-native.** It holds the only copy of
every observation collected so far.

## Consequences

- `environments/r2/` manages the raw zone; `environments/r2-probe/` exists to be
  destroyed.
- `.env.example` gains `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` as
  names.
- The corrected policy is a behaviour change to `iam.tf` that LocalStack cannot
  verify, by construction.

## Limitations

- **CI cannot apply.** `fmt` and `validate` need no credentials and go in the
  existing job; apply, import and destroy stay documented local runs, the same
  compromise the R2 test suite already makes by skipping without credentials.
- **No versioning, no tags, no public-access-block, no bucket policy, no deny.**
  Four things the S3 module expresses that R2 cannot.
- **Cost evidence is a usage reading, not an invoice.** No billing period has
  closed, and the free tier means none may ever produce one.
