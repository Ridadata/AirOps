# ADR-032 — The cloud provider is chosen by the cost constraint, not the feature list

**Status:** accepted · **Date:** 2026-09-19 · **Constrains:** G6, DoD 14 · **Depends on:** NFR-04, NFR-06, NFR-07, F15

## Context

Azure for Students verification failed, so the subscription G6 was planned
against does not currently exist. The obvious reaction is to pick whichever
major cloud is easiest to sign up for. That reaction is wrong here, and the
reason is worth writing down before the decision is made under time pressure.

**NFR-04 does not say "cheap". It says €0 recurring personal spend,
_structurally enforced_.** The mechanism is F15: Azure for Students carries
$100 of credit, requires no credit card, and when the credit is exhausted the
subscription is **disabled, not charged**. Being unable to incur a bill is a
property of the account, not of anyone's vigilance.

That is a stronger guarantee than it first appears, and it is the guarantee the
spec actually promises.

## Decision

**The provider is selected by whether it can charge the card, not by its
feature matrix.**

Primary: **restore Azure for Students via the GitHub Student Developer Pack.**
Verification there accepts an enrolment letter, a dated student ID, or a
transcript — not only an institutional email address, which is what failed. If
this succeeds, G6 proceeds exactly as planned and nothing else in this record
takes effect.

Pre-registered fallback: **Oracle Cloud Always Free.** Always Free resources
remain free indefinitely and the account does not auto-upgrade to paid; a card
is taken for identity verification and is not billed unless the account is
manually upgraded. The structural property survives.

## Why not AWS or GCP

Both are better documented, more CV-legible, and have first-class GitHub OIDC
federation. Both were rejected.

**Neither can satisfy "structurally enforced".** AWS Budgets and GCP budget
alerts are *notifications*. They do not cap spend; they tell you afterwards that
it happened. Past the free tier, both bill the card on file. Choosing either
would quietly convert NFR-04 from *cannot be charged* into *probably will not be
charged, and I will be told if I am* — while leaving the stronger wording in the
specification.

A specification that promises a structural guarantee and is implemented with a
monitored one is worse than a specification that promises the monitored one
honestly. If the fallback ever becomes AWS or GCP, **NFR-04 must be reworded in
the same commit.**

The free-tier expiry is a second, quieter problem: AWS's is 12 months, so the
guarantee would lapse on a date rather than on a decision.

## Consequences of the fallback

If Oracle is used instead of Azure, three things change and each is a real loss:

**Item 3, OIDC federation, does not survive intact.** OCI has no native GitHub
Actions OIDC trust of the kind Azure, AWS and GCP all provide. NFR-07 — *no
long-lived secret stored in the repository or a container image* — is still
satisfiable, but by a different route: the credential lives in a managed secret
store and is injected at run time, never committed and never baked into an
image. That is a weaker demonstration than federation with no secret at all, and
it should be described as such rather than presented as equivalent.

**Item 8 stops being optional.** The plan lists "Key Vault for the OpenSky
secret" as cut if it exceeds 45 minutes. Without federation, a managed secret
store becomes the mechanism NFR-07 depends on, so it moves from nice-to-have to
load-bearing.

**Object storage is 10 GB, not unlimited-under-credit.** This is not a real
constraint once the corpus upload is read properly: the plan's item 4 is
"upload corpus + WAL segments to Blob; **wire the reader path**". The lesson is
the reader path, not the byte count. One day of WAL segments proves it; the
7 GB of raw archives stays local, where NFR-05 already says the inner loop
lives.

## What is deliberately not being done yet

**No Terraform is written until a subscription exists.** The CI workflow already
carries the rule this follows — *"CI reflects what exists TODAY... a workflow
that references them would be aspiration, not verification"* — and Terraform
targeting a provider that has not been secured is the same mistake in a
different file. `infrastructure/` stays empty until there is something to
provision.

## Outcome

**The primary path failed.** University ID could not be confirmed, so Azure for
Students is unavailable and Azure is out of scope for this project entirely.
F15 remains a true statement about Azure; it is simply no longer a mechanism
this project can use, so NFR-04 loses the guarantee it was resting on.

**The pre-registered fallback is now the plan: Oracle Cloud Always Free.** A
card is accepted for identity verification only, which the Always Free tier does
not bill against.

Writing the fallback down before it was needed is the part worth keeping. The
decision was made against the constraint rather than against whichever provider
looked easiest at the moment of being blocked, and the consequences below were
agreed before there was any pressure to minimise them.

## Revisit when

- The fallback is exercised → the OIDC consequence above must be reflected in the README's claims, not only here.
- Terraform is written → `infrastructure/` is empty until an account exists, per the rule above.
