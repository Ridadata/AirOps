# ADR-033 — LocalStack, to make the IaC work verifiable before there is a cloud

**Status:** accepted · **Date:** 2026-09-21 · **Amends:** ADR-032 · **Excepts:** execution plan constraint 11 · **Relates to:** G6, DoD 14, NFR-05, NFR-06

## Context

G6 is the only failed gate. ADR-032 left `infrastructure/` empty on an explicit rule:

> **No Terraform is written until a subscription exists.** [...] Terraform targeting a provider that
> has not been secured is the same mistake in a different file.

That rule is about **aspiration**, not about Terraform. Its complaint is that a `.tf` file aimed at
an account nobody can log into asserts something no one has checked — the same objection the CI
workflow makes about itself in its own header.

Meanwhile the IaC learning objective is entirely blocked on an account that does not exist, and
Terraform is on the project's short list of technologies to learn (constraint 11), not an
afterthought.

## Decision

**Admit LocalStack as a local emulator, strictly for verifying the IaC work.**

Terraform aimed at LocalStack is aimed at something that actually runs: `apply` genuinely
provisions, `plan` genuinely reports drift, `destroy` genuinely removes. That is verification, which
is precisely what ADR-032 asked for and what an unsecured account could not supply. The rule is
satisfied rather than broken, and `infrastructure/` can stop being empty.

## Why this needs an exception, and what the exception costs

Execution plan constraint 11 reads: *"No new platform technology | ClickHouse, dbt, Terraform, Azure
(learning gaps) + Python, FastAPI, Docker (risk reduction). **Nothing else**."*

LocalStack is a new platform technology. The exception is argued on three grounds:

1. **It is a test fixture, not a component.** Nothing in `airops/` or `services/` imports it, knows
   its endpoint, or changes behaviour because of it. Delete the container and the application is
   unaffected. That is a different category from ClickHouse or FastAPI, which the product is built
   out of.

2. **The specification already sanctions this exact shape, twice.** §42.3 defines the `local`
   environment as *"Blob replaced by Azurite or a real dev container"*, and §52.3 scopes an emulator
   for *"upload, MD5 verification, checkpointing, idempotent re-upload"*. LocalStack is the same
   decision with a different vendor, and it covers S3 and IAM where Azurite covers only Blob.

3. **It runs on Docker**, which is already on the permitted list, and adds no runtime dependency to
   any shipped artefact.

The cost is real and is recorded here rather than discovered later: **one more thing to keep
working**, and a second emulation layer whose fidelity is not guaranteed. A behaviour that works
against LocalStack and fails against a real provider is a bug this arrangement can produce and will
not catch.

## What this explicitly does NOT claim

**It is not durability.** §42.2 already settled this argument against a different emulator:

> Durable raw zone | Blob / ADLS Gen2 | MinIO on the collector host | **Blob — off-site durability is
> the entire point; MinIO on the same host that could fail is not durability**

A LocalStack container on the development laptop is that sentence with a different logo. Same host,
ephemeral container, and `make clean` deletes it. Nothing uploaded to it is backed up, off-site, or
recoverable. The raw corpus stays where NFR-05 puts it.

**It does not close G6.** DoD 14 asks for *"`terraform apply` from zero; destroy leaves nothing
billable; €0 personal recurring spend"* with evidence *"CI job + cost export"*. An emulator answers
none of that: there is no provider, no bill, and no cost export. The README's G6 row stays blocked
until a real account exists, and a green `apply` here must not be allowed to look like a closed gate.

**It does not prove IAM policy enforcement.** LocalStack Community creates IAM roles and policies but
does not enforce them — a request a policy forbids still succeeds. Enforcement is a Pro feature.
Every IAM assertion in this repository is therefore about the **shape** of the resources and the
well-formedness of the policy documents. **No policy in this project has been proven to deny
anything.** If a Pro licence is obtained, this paragraph gets revisited and the tests strengthened;
until then it stands as written.

**The resource definitions are AWS-shaped and the target is Oracle.** What transfers when a real
account arrives is the *workflow* — init, plan, apply, idempotence, destroy, module layout, state
handling — and the test harness around it. The `aws_s3_bucket` resources themselves will need
rewriting against the OCI provider, or repointing at OCI's S3-compatibility endpoint. Fluency and a
harness are what is being bought here, not portable code.

## Consequences

- `infrastructure/` gains a real module and a `local` environment, and stops being an empty promise.
- The IaC learning objective is unblocked now rather than after an account materialises.
- A new CI job runs `apply → plan → destroy` against an emulator, catching Terraform errors that
  would otherwise be discovered on first contact with a real provider.
- State is a local file, deliberately. A remote backend against an emulator would demonstrate
  nothing about locking that the emulator itself does not already fake.
- One additional dev-only dependency, `boto3`, to verify object-storage behaviour from tests.

## Revisit when

- A real cloud account exists → the `local` environment stays as a test fixture; a real environment
  joins it, and G6 is judged only against that one.
- A LocalStack Pro licence is obtained → strengthen the IAM tests from shape to enforcement and
  amend the non-claim above.
