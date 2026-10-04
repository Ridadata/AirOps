# AirOps — System Reference

One document, every subsystem. What it solves, how it works, what it refuses to
do, and where the code is.

> **What this is not.** G7's standard is *"every subsystem explicable without
> AI"*, and the roadmap it replaces was explicit: *"an answer you generated is an
> answer you do not have."* This document was written **from** the code by an
> assistant, so it is **study material for that gate, not evidence of it.** The
> gate is met when you can reconstruct these explanations unaided; reading this
> is the start of that, not the end. The README's G7 row says so.

---

## 1. The shape of the whole thing

```
OpenSky archive ──┐
                  ├─▶ one normaliser ─▶ CanonicalObservation ─▶ ClickHouse ─▶ reconstruction ─▶ validation
OpenSky live ─────┘        (adapters)      (contracts)          (storage)       (core)         (validation)
                                 │
live only:  poll ─▶ CRC-framed spool ─▶ fsync ─▶ seal ─▶ upload ─▶ checkpoint ─▶ safe delete
                                              (services/collector)              └─▶ Cloudflare R2
```

**The single idea the architecture is built on:** nothing downstream of the
adapters may know which source a row came from. Two mechanisms enforce it, not
one convention —

- an **import-linter contract** (`core is pure`) forbids `airops.core` from
  importing `clickhouse_connect`, `httpx`, `boto3`, `services.collector` or
  `airops.obs`;
- an **equivalence test** (`tests/unit/test_source_equivalence.py`) encodes the
  same observations through both adapters and requires byte-identical canonical
  output.

A convention is a hope. A contract plus a test is a property.

---

## 2. Contracts — `airops/contracts/`

The frozen vocabulary everything else speaks.

| File | What it is |
|---|---|
| `models.py` | `CanonicalObservation` — Pydantic, for definition and boundary validation |
| `arrow_schema.py` | The same shape as an Arrow schema, for bulk movement |
| `adapter.py` | `SourceAdapter` protocol + `BoundingBox` |
| `spool.py` | The on-disk frame codec and segment naming conventions |

**Why two representations of one model.** Pydantic validates one record well and
a million records slowly; Arrow moves a million records well and validates
nothing. So Pydantic guards the boundary, Arrow carries the bulk, and
`tests/unit/test_schema_parity.py` fails if they drift apart. Picking one would
have meant either slow ingest or unvalidated input.

**Why `spool.py` lives here.** Both the collector (writer) and the live adapter
(reader) need the frame format. §58 says the collector shares no dependencies
with the pipeline — sharing the *vocabulary* is not sharing the code either side
of it, which is the same reason `arrow_schema.py` is here.

---

## 3. Adapters — `airops/adapters/`

The only source-aware code in the project.

- `opensky_sample.py` — historical archives (CSV in tar)
- `opensky_live.py` — reads sealed spool segments
- `iem_metar.py` — IEM METAR fetch; the QNH logic itself is `airops/core/metar.py`

Both OpenSky adapters converge on one normaliser, `normalise.py`. **The null discipline starts
here:** a missing barometric altitude becomes `None`, never `0`. An aircraft at
flight level 0 and an aircraft that did not report are different facts, and a
zero would merge them irrecoverably.

---

## 4. Storage — `airops/storage/` + `migrations/`

ClickHouse, a columnar OLAP store. Chosen because every query in this project
scans a date range over a few columns of millions of rows, which is the shape
columnar storage is for.

**Idempotency is partition replacement, not upsert.** Re-ingesting a day drops
that day's partition and rewrites it. The alternative — deduplicating on insert
— makes correctness depend on a key nobody controls and leaves the table's truth
dependent on insert order. Dropping and rewriting is total and obvious.

Every stage writes a `run_ledger` row. There is no orchestrator (ADR-020): each
stage is a partition-scoped CLI command, and idempotency plus the ledger is what
a scheduler would otherwise have provided.

---

## 5. Core algorithms — `airops/core/`

Pure Python, no I/O, enforced by contract. This is where the project's actual
contribution lives.

| Concern | What it does |
|---|---|
| Flight identity | Groups observations into legs — a gap or a ground transition ends one |
| Touchdown | Finds the moment of landing from vertical rate and altitude above threshold |
| Runway | Assigns the physical strip from heading and position at touchdown |
| ASMA | Detects the 40 NM ring crossing and measures transit to touchdown |
| Geodesy | Great-circle distance and bearing; no projection, no flat-earth shortcuts |

**QNH matters.** Barometric altitude is pressure altitude; converting it to
height above the runway needs the airport's pressure setting at that time, which
is why METAR is ingested at all.

**Absence is never zero** — 36 arrivals have a touchdown but no observed 40 NM
crossing, and their transit is stored absent. Writing zero would have put them
in the fastest bucket of every chart.

---

## 6. Live acquisition — `services/collector/`

Its own deployable (§58), because it is the one component whose downtime
destroys data permanently: a poll not made cannot be made later.

`python -m services.collector collect-live --duration 0`

### The durability chain, and why each link exists

```
poll ─▶ frame(len|crc32|payload) ─▶ append + fsync ─▶ rotate ─▶ seal(.ok)
                                                                   │
                     delete ◀─ grace ◀─ checkpoint ◀─ verify ◀─ PUT
```

| Step | Why |
|---|---|
| **CRC framing** | A torn write is detectable. Newline-delimited JSON is not: a half-written line looks like data. |
| **fsync per record** | The loss bound. Without it, "durable" means "in the page cache". |
| **Counted only after fsync** | An earlier version incremented success *before* the write, so completeness measured HTTP rather than durability. |
| **Seal via rename + `.ok`** | A sealed segment is immutable and provably complete. The marker is written **last**, so a crash mid-seal leaves it unsealed rather than falsely complete. |
| **Verify by read-back** | A PUT returning 200 that stored nothing must never be checkpointed. |
| **Checkpoint then delete** | A crash between PUT and checkpoint costs a re-upload; the reverse order would cost data. |
| **Deterministic keys** | A re-upload produces the same key and byte-identical content, so retry is idempotent without coordination. |

### Recovery

On start, the spool is scanned and truncated to the **last CRC-valid frame**,
then sealed. Sequence numbers continue rather than restart. The bug this fixed
was real: an append-mode writer with no inspection glued the next write onto a
torn line, destroying **two** records and burying an unparseable one mid-file —
and the original crash test never caught it because it killed the collector once
and read the corpse without ever restarting it.

### Backpressure

Disk pressure **pauses collecting and says so**; it never deletes. §22.2 forbids
deleting raw to reclaim space, so the only honest lever is to stop writing.
Thresholds use **hysteresis** — resume needs twice the headroom that pausing did
— because a single threshold at the boundary flaps. Uploads continue while
paused, which is the point: the backlog drains and collection resumes itself.

**An unmeasurable disk still collects.** A failure to *measure* free space is not
evidence of pressure.

---

## 7. Observability — `airops/obs/`

OpenTelemetry API only. `metrics.py` defines instruments; `export.py` is the one
module that knows measurements leave the process, and even it names no vendor —
it reads an OTLP endpoint from the environment. A test greps every source file
for the vendor's name and fails on a hit.

**Off by default.** No endpoint configured means no exporter, no thread, no
network calls.

**A gauge that cannot measure emits nothing, not zero** — the same rule as the
data model, applied to telemetry. "No backlog" and "the spool directory is
missing" are different facts.

**Health is read from disk, not from the process** (`health.py`), so
`airops health` answers truthfully about a collector that is already dead —
which is the case worth asking about. Exit codes carry severity: 0 ok,
1 degraded, 2 unhealthy.

Datadog appears only in `docker-compose.yml`, the dashboard/monitor JSON, and
`scripts/apply_datadog.py`. Four monitors, each exercised against a real induced
fault.

---

## 8. Validation — `airops/validation/`

Two independent references, thresholds **pre-registered before measurement**.

| Tier | Reference | Result |
|---|---|---|
| A — touchdown timing | OPDI | 99.4% / 99.3% within 30 s; median +4.3 s / +4.5 s |
| Runway | OPDI (physical strip) | 96.2% / 98.3% agreement |
| B1 — arrival counts | EUROCONTROL | 1 of 2 days **FAILS** (EDDK, 0.8431) |

**Agreement, not accuracy.** OPDI derives from the same OpenSky feed this
project ingests, so common-mode error moves both together. This is an upper
bound on correctness, and the docs say so.

**The failure is kept.** A threshold moved after seeing the result is not a
threshold. Runway *direction* is not externally validated, and nothing claims it
is — OPDI's label names the strip, so 18R and 36L are indistinguishable to the
comparison.

---

## 9. Read API and UI

`services/api/` — read-only FastAPI over ClickHouse. Forbidden by contract from
reaching any write path or the collector.

`services/ui/` — three screens, vanilla JavaScript, no framework and no build
step. A build step would have been a toolchain to maintain for three pages.

---

## 10. Infrastructure — `infrastructure/`

- `modules/object-storage/` + `environments/local/` — AWS provider against
  **LocalStack**, a test fixture (ADR-033), *not* durability
- `environments/r2/` — the **real** bucket, Cloudflare provider, import target,
  `prevent_destroy`
- `environments/r2-probe/` — a disposable bucket that exists to be destroyed
- `systemd/` — service unit, health service, health timer

**Two providers, deliberately** (ADR-040). R2 implements neither bucket
versioning, nor tagging, nor public-access-block, so an AWS-provider module
aimed at R2 would be three-quarters `count = 0`. That is not portability.

**Separate state per environment** is the safety property: a destroy in the
probe cannot reach the raw zone because the raw zone is not in that state.

---

## 11. The disciplines, in one place

These recur everywhere and are the project's actual character.

1. **Absence is never zero.** Missing data stays missing — in the model, in the
   database, in the metrics, on the charts.
2. **Pre-registered thresholds are never moved.** One validation day fails and
   stays failed.
3. **Every claim is measured.** Numbers come from the database or a recorded run,
   and a test fails the build when the README's figures stop matching.
4. **Mutation-test the guard.** A test that cannot fail is decoration — so the
   defect is reintroduced to prove the test catches it.
5. **Prove it by running it.** Reviewing configuration finds less than executing
   it: a systemd unit that parsed cleanly had no rate limiting, an IAM policy
   would have failed every upload, and a drop-in override was silently ignored.
6. **State the limits.** Every measurement document ends with what it does *not*
   prove.

---

## 12. Where to look

| Question | File |
|---|---|
| What is an observation? | `airops/contracts/models.py` |
| How does a crash not lose data? | `services/collector/spool.py` |
| How is a re-upload idempotent? | `services/collector/uploader.py` |
| Why is the collector paused? | `services/collector/diskguard.py` |
| Is it healthy? | `services/collector/health.py` |
| What was decided, and why? | `docs/adr/` — 17 records |
| What was measured? | `docs/measurements/` — 17 documents |

**To rebuild the durability path by hand:** write a length-prefixed CRC frame,
fsync after each append, rename to seal and write the marker last, derive the
object key from the filename, PUT then read back then checkpoint then delete.
Every one of those orderings is load-bearing, and the table in §6 says which
failure each prevents.
