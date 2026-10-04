# Cloudflare R2 — usage and cost

DoD 14 asks for €0 recurring personal spend, evidenced by a cost export. This is
the usage half of that: what the bucket actually holds, read from the bucket.

**Read with the collector's own credential**, which is scoped to object
read/write on one bucket — so these figures are what the data path can see, not
a billing statement. The distinction matters and is restated at the end.

## What the raw zone holds

Listed object by object, not estimated:

| | |
|---|---|
| Objects | **51** |
| Bytes | **6,600,215** |
| Mean object size | 129,415 B |
| Oldest object | 2026-09-22 20:16:05 UTC |
| Newest object | 2026-09-24 23:50:58 UTC |
| Key prefix | `raw/opensky/states/` (single prefix, Hive-partitioned by day and hour) |
| Storage class | `STANDARD` for all 51 |

Objects arrived on three days, which matches the sessions that ran a collector:

| Day | Objects |
|---|---|
| 2026-09-22 | 12 |
| 2026-09-23 | 5 |
| 2026-09-24 | 34 |

## Against the free tier

Cloudflare R2's free allowance is 10 GB-month of storage, 1,000,000 Class A
operations per month and 10,000,000 Class B.

| Resource | Used | Allowance | Share |
|---|---|---|---|
| Storage | 0.006600 GB | 10 GB | **0.0660%** |
| Class A (writes) | 102 | 1,000,000 | **0.0102%** |
| Egress | — | unmetered on R2 | — |

Class A is counted as two operations per object: the `PutObject` and the
`HeadObject` that verifies it. The uploader makes exactly those two calls per
segment, so the figure is derived from the object count rather than sampled.

**Egress is the reason R2 was chosen at all** (ADR-032): the project's structural
constraint is €0 recurring personal spend, and an object store that charges for
retrieval makes a backfill a budget decision. R2 does not meter egress.

## Projection at the measured write rate

The supervised soak measured 11.0–13.4 KB per response at a 10-second cadence
(`supervised_soak.md`), and rotation is five minutes, so a continuously running
collector produces 288 objects per day.

| | Per day | Per 30 days |
|---|---|---|
| Objects | 288 | 8,640 |
| Class A operations | 576 | 17,280 — **1.7%** of the allowance |
| Storage added | ~110 MB | ~3.3 GB — **33%** of the allowance |

So a collector running continuously for a month stays inside the free tier on
both axes, and storage is the one that would bind first: **roughly 90 days of
continuous collection fills 10 GB.** After that the choice is a paid tier, a
narrower bounding box, or the compression ADR-034 deliberately rejected.

## What this does and does not evidence

**Does:** the bucket's contents, the free-tier share, and the write rate the
projection rests on are all measured.

**Does not:** this is a **usage reading, not an invoice.** No billing period has
closed, and inside the free tier none may ever produce a non-zero one. A cost
export in the sense DoD 14 means — a billing artefact from the provider — does
not exist yet, and the €0 claim rests on the free-tier arithmetic above rather
than on a statement from Cloudflare.

**Also does not:** account for anything outside this bucket. The Datadog account
and the OpenSky API are both free tiers in their own right, and neither is
measured here.
