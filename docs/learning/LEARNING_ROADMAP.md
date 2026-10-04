# AirOps — Learning Roadmap

**Purpose.** AI agents will write much of this code. This document converts generated code into understanding
you own.

**The standard (Gate G7):** for every subsystem you can explain *what problem it solves, the theory, the data
structures, the algorithm, the entry point, the failure modes, the alternatives rejected, and how you would
rebuild it by hand.*

**Scope: RE-SCOPED to one reference document.** Originally seventeen documents, compressed to five plus
seven checkpoints, now one: [`SYSTEM_REFERENCE.md`](SYSTEM_REFERENCE.md). Three of the seven checkpoints were
written; the rest were not, and five documents that do not exist explain nothing.

**The re-scope does not close the gate, and cannot.** The reference was written *from* the code by an
assistant, which is exactly what the rule below forbids as evidence. It is study material: the gate is met
when these explanations can be reconstructed unaided, and nothing written here can demonstrate that. The
sections below remain as a study path — the questions are still the right questions.

**Do not write documentation for its own sake.**

---

## The five documents

| # | Document | Covers | Priority |
|---|---|---|---|
| **01** | `01-system-and-dataflow.md` | Architecture, canonical model, **Arrow vs Pydantic**, CLI + run ledger, adapters | High |
| **02** | `02-aviation-temporal-geospatial.md` | ADS-B, QNH, ASMA, flight identity, event/processing time, geodesy, reconstruction | **Critical** |
| **03** | `03-columnar-clickhouse-dbt.md` | **Arrow memory format → MergeTree storage → dbt transformation** | **Critical** |
| **04** | `04-azure-and-terraform.md` | State, locking, drift, RBAC vs SAS, OIDC, cost control | High |
| **05** | `05-reliability-and-validation.md` | WAL, idempotency, failure modes, the validation tiers | **Critical** |

If time runs short on Day 7, work 02, 03, 05 first — they carry the project's identity and are what an
interviewer probes hardest.

**The rule that makes this work:** you may use AI to *build*, but the answers in your checkpoints must be
written by you, from the code, in your own words. An answer you generated is an answer you do not have.

---

## 01 — System and Data Flow

**Problem it solves.** Turning open surveillance data into validated airport arrival metrics, from two
different sources, with one set of algorithms.

### Theory

- Dual-path architecture; separation by **recoverability** rather than by tier
- Canonical data models and the adapter pattern as a real seam
- **Apache Arrow**: columnar in-memory format · zero-copy · why it exists (serialisation cost between systems)
  · Arrow vs Pandas vs Polars · lazy/streaming execution · predicate pushdown · `RecordBatch` vs `Table`
- **Contract vs representation**: why one schema needs two encodings, and how they are kept in sync
- Orchestration: what a scheduler actually provides, and which guarantees come from the *data model* instead

### This project

| Concept | Where |
|---|---|
| Contract definition | `airops/contracts/models.py` — Pydantic, **not instantiated per row** |
| Bulk representation | `airops/contracts/arrow_schema.py` — `CANONICAL_SCHEMA` |
| Parity enforcement | `tests/unit/test_schema_parity.py` |
| Predicate pushdown | `airops/adapters/opensky_sample.py` — bbox filter applied *during* scan |
| Zero-copy load | `airops/storage/clickhouse.py::insert_arrow` |
| Orchestration replacement | `airops/cli/` + the `run_ledger` table |

### Experiments

1. **The ADR-021 experiment.** Parse 100 000 rows two ways: (a) one Pydantic model per row, (b) Polars →
   Arrow. Time both, measure peak RSS. **Write the ratio into the checkpoint** — this is the number that
   justifies the decision.
2. Remove the bbox pushdown so the full frame materialises. Measure memory and time.
3. Break the Arrow schema (change one type), watch `test_schema_parity` fail, read the message.
4. Add `if source == "opensky_live"` inside a `core/` function and watch the equivalence test fail.

### Questions

1. Why does `CanonicalObservation` exist rather than passing OpenSky rows straight through?
2. What is Arrow, and what problem does a columnar *memory* format solve that a columnar *file* format does not?
3. Why is Pydantic wrong for 5 M rows but right for a contract? Quote your measured ratio.
4. How are the two schema representations kept consistent, and what happens if they drift?
5. What does predicate pushdown mean here, and where is it applied?
6. Which guarantees did you expect from an orchestrator, and where do they actually come from?
7. What breaks if an algorithm branches on `source`? How is that prevented mechanically?
8. When would you add Dagster back, and what would it buy?

---

## 02 — Aviation, Temporal and Geospatial ⭐ *critical — the core contribution*

### Theory

**Aviation.** ADS-B (1090 MHz, line-of-sight, receiver-density-dependent) · ICAO24 vs callsign vs registration
· pressure vs geometric altitude · QNH · ASMA and why 40 NM · ATFM regulations vs observed queueing · runway
identifiers.

**Temporal.** Event time vs ingestion time vs processing time · UTC discipline · out-of-order arrival ·
sessionisation · deterministic IDs and idempotency · why timezones belong only at the edge.

**Geospatial.** WGS84 · haversine and its derivation · great-circle vs rhumb line · ellipsoid vs sphere error ·
bearings · point-to-segment distance · geofencing as a distance comparison · when a spatial index is *not*
needed.

**Reconstruction.** Outlier rejection · why heavy smoothing harms · gap annotation vs interpolation · linear
interpolation for sub-sample event timing · multi-signal detection with corroboration · **abstention as a
correctness strategy** · confidence scoring · sampling-rate limits on achievable accuracy.

### This project

| Concept | Where |
|---|---|
| Geodesy | `airops/core/geodesy.py` |
| Sessionisation (vectorised) | `airops/core/identity.py` |
| Trajectory + gaps | `airops/core/trajectory.py` |
| Touchdown, ASMA entry, runway | `airops/core/lifecycle.py` |
| Confidence | `airops/core/confidence.py` |
| QNH correction | `airops/core/lifecycle.py::pressure_alt_to_aal_m` |

### Experiments

1. Decode one real METAR from the corpus **by hand** — wind, visibility, ceiling, QNH — then verify the parser.
2. Set QNH to a constant 1013.25 and measure Tier A degrading. **This proves §30.2 empirically.**
3. Add a Kalman filter and measure Tier A getting *worse*.
4. Downsample 10 s → 60 s and plot Δt degradation.
5. Require 1 of 3 touchdown signals instead of 2; count false touchdowns.
6. Force runway assignment never to abstain; observe reference-time corruption.
7. Shuffle a leg's observations; confirm identical output.
8. Replace haversine with flat-earth; measure the error at 40 NM.
9. Sweep the session gap 600/900/1200 s; tabulate leg counts against the OPDI flight list.

### Questions

1. `baro_altitude` is 300 m, QNH 980 hPa, field elevation 5 m. Height above the field? Show the arithmetic.
2. Why is `on_ground` unreliable near touchdown, and how does the detector compensate?
3. Walk through touchdown detection. Why three signals, why require two?
4. How is touchdown time computed *between* samples, and what bounds its uncertainty?
5. Derive the theoretical timing-accuracy floor at 25 s sampling.
6. Why does aggressive smoothing improve charts and damage metrics?
7. Why annotate gaps rather than interpolate them?
8. Why does runway assignment abstain rather than guess? What does a wrong assignment corrupt?
9. Define event, ingestion and processing time using AirOps fields. Why is each needed?
10. Why is `icao24` insufficient as a flight identifier? Two concrete failure cases.
11. State all three sessionisation rules and the physical reason for each.
12. Derive haversine. How large is the ellipsoid error at 40 NM, and why is it acceptable?
13. Why is ASMA entry interpolated rather than taken as the first inside sample?
14. Confidence reads 0.42 — what does that mean, component by component?

---

## 03 — Columnar Data: Arrow, ClickHouse, dbt ⭐ *critical — the biggest new technology*

**One coherent idea:** columnar in *memory* (Arrow) → columnar on *disk* (ClickHouse) → SQL *transformation*
(dbt). Learn it from AirOps, not from a tutorial.

### Theory

| Area | Specifics |
|---|---|
| **Columnar model** | Row vs column stores · why analytics favours columnar · compression by column type · vectorised execution · `LowCardinality` / dictionary encoding — **the same idea in Arrow and ClickHouse** |
| **Arrow** | In-memory columnar layout · zero-copy · validity bitmaps · `RecordBatch` · why `insert_arrow` avoids a serialisation round-trip |
| **MergeTree** | Parts and merges · `ORDER BY` **is** the sparse primary index · **granules (8 192 rows)** · why there is no B-tree · why `ORDER BY` ≠ `PARTITION BY` |
| **Partitioning** | Partition pruning vs index skipping · why over-partitioning hurts |
| **Engines** | `MergeTree` · `ReplacingMergeTree` and **why dedup is eventual, not immediate** · `FINAL` and its cost |
| **Materialised views** | Insert-triggered, not query-triggered · why they do not see historical inserts |
| **Query analysis** | `EXPLAIN indexes = 1` · `system.query_log` · rows-read vs rows-returned |
| **dbt** | Staging/intermediate/marts · `ref()` and the DAG · tests as contracts · materialisations · **where the Python/SQL boundary belongs** |

### This project

| Concept | Where |
|---|---|
| `ORDER BY (icao24, event_time)` | `migrations/001_observations.sql` — chosen because sessionisation reads *all observations for one aircraft* |
| `PARTITION BY toYYYYMMDD(event_time)` | Daily partitions match daily reprocessing |
| `ReplacingMergeTree(processed_at)` | `flight_leg`, `flight_event` — reprocessing replaces rather than duplicates |
| Materialised view | `airport_interval_15m` incremental rollup |
| Arrow → ClickHouse | `airops/storage/clickhouse.py` |
| dbt layering | `analytics/dbt_airops/models/` |

### Experiments

1. **The headline experiment.** Copy the table with `ORDER BY (event_time, icao24)`. Run the sessionisation
   query on both. Compare `EXPLAIN indexes=1` and rows-read. **Explain the difference in terms of granules.**
2. Query one day with and without a partition predicate; compare parts scanned.
3. Insert a duplicate key into a `ReplacingMergeTree`, query immediately, then `OPTIMIZE FINAL` and re-query.
   **Explain why the first answer was "wrong".**
4. Write the equivalent PostgreSQL schema; compare interval-aggregation time on the same data.
5. Insert into a table with a materialised view, then insert historical rows; explain why the view missed them.
6. Break a dbt `not_null` test and read the failure.
7. Add a circular `ref()` and read the error.

### Questions

1. Why is ClickHouse faster than PostgreSQL here — compression, vectorisation, or the index? Be specific.
2. Explain granules. Why does `ORDER BY` matter more than in a row store?
3. Why `ORDER BY (icao24, event_time)` and not the reverse? Which query drove it?
4. When does `ReplacingMergeTree` actually deduplicate? What does `FINAL` cost?
5. Difference between partition pruning and primary-index skipping?
6. Why was the 90-day TTL removed?
7. When would a materialised view give a wrong answer?
8. What do Arrow and ClickHouse share conceptually, and where do they differ in purpose?
9. Why is trajectory reconstruction *not* in dbt while airport marts are? State the boundary rule.
10. Which of your dbt tests would catch a real bug, and which are ceremony?
11. Where would ClickHouse be the **wrong** choice for this project?

---

## 04 — Azure and Terraform

### Theory

**Terraform.** Declarative infrastructure · state and why it exists · locking · drift · plan/apply · modules ·
providers · the dependency graph · `destroy` as a first-class workflow.

**Azure.** Resource groups · Blob/ADLS Gen2 · access tiers and lifecycle · soft delete and versioning ·
**RBAC vs SAS** · Managed Identity and its boundary · **OIDC federation** · budgets and cost control.

### This project

`infrastructure/modules/raw-storage/` · `infrastructure/modules/secrets/` · `infrastructure/environments/` ·
`.github/workflows/deploy.yml`

### Experiments

1. **Delete a resource in the Azure portal, run `plan`, read the drift.**
2. Corrupt local state; recover from the remote.
3. Run two applies concurrently; observe the blob lease.
4. **Remove the storage role assignment, watch the failure, restore it.**
5. Mint a 5-minute SAS, wait, observe expiry.
6. Delete a blob; restore via soft delete.
7. `destroy` then `apply`; time the rebuild.

### Questions

1. Why does Terraform need state? What breaks without it?
2. How does `azurerm` lock state, and why is no DynamoDB equivalent needed?
3. What is drift and how is it detected?
4. Why is `terraform destroy` a first-class workflow in a €0 project?
5. Why permanent/ephemeral environments instead of dev/staging/prod?
6. RBAC vs SAS — when is each correct? Why does the collector use SAS?
7. Why can the collector not use Managed Identity?
8. Walk through the GitHub Actions OIDC exchange. Why is there no stored secret?
9. What happens when the student credit runs out, and why does acquisition survive it?
10. What is the one manual bootstrap step, and why is it unavoidable?

---

## 05 — Reliability and Validation ⭐ *critical — the credibility of the project*

### Theory

**Reliability.** Retries, exponential backoff, **full jitter** · circuit breakers · WAL/journalling · CRC
framing · fsync semantics · crash recovery · backpressure · graceful degradation · **stated loss bounds** ·
idempotency via deterministic identity.

**Validation.** Ground truth vs input and **circular validation** · agreement vs accuracy · construct validity
· pre-registration · sample vs quality targets · population reporting · why daily labels cannot validate
sub-daily claims.

### This project

| Concept | Where |
|---|---|
| WAL spool | `services/collector/spool.py` |
| Idempotent upload | `services/collector/uploader.py` |
| Retry/backoff/breaker | `services/collector/http.py` |
| Tier A harness | `airops/validation/tier_a.py` |
| Tier B1 harness | `airops/validation/tier_b1.py` |
| Run ledger | `airops/storage/ledger.py` |

### Experiments

1. **`kill -9` mid-write, restart, confirm the last valid frame survives and the partial frame is discarded.**
2. Fill the disk; observe backpressure.
3. Return HTTP 429 from a stub; confirm retry-after is honoured.
4. Block Blob; confirm acquisition continues.
5. Process one partition twice; confirm identical row counts and checksums.
6. Corrupt `baroaltitude` to 99 999 m; confirm quarantine and readable reasons.
7. Loosen the Tier A matching window 300 s → 600 s; watch match rate rise and interpret why that is **not**
   an improvement.

### Questions

1. Why does fsync-per-poll bound loss to one interval? What exactly is lost if it dies *between* response and fsync?
2. Why CRC per record rather than per file?
3. Why are object names deterministic, and what property does that give re-upload?
4. Why must retries never block the spool?
5. Why is jitter necessary, and what happens without it?
6. Why is raw never deleted to reclaim disk?
7. Why does a contract breach never stop acquisition?
8. **What exactly does agreement with OPDI prove, and what does it not?**
9. Why is OPDI ground truth but the sample archive an input? What would circular validation look like here?
10. Why is the Tier A *sample* target corpus-aware while the *timing* thresholds are fixed in advance?
11. Why must eligible/detected/matched/unmatched all be published, not just match rate?
12. Why is Tier B1 stronger than Tier B2 despite measuring something simpler?
13. Why can daily ATFM labels never support a warning-lead-time claim?
14. Name three mechanisms that make reprocessing idempotent.

---

## Checkpoint template — short, daily, mandatory

`docs/learning/checkpoints/day-N.md`. Half a page. Ten items.

```markdown
# Day N Checkpoint — <date>

1. What we built today
2. How the architecture changed
3. New technologies introduced
4. Five concepts I should learn
5. Important code paths (file:line)
6. Three things to modify by hand
7. Three failure experiments to run
8. Ten interview questions
9. Answers  <!-- written by me, from the code. Not generated. -->
10. What the AI implemented that I do NOT yet trust
    - [ ] …
```

**Item 10 is the most important line you write each day.** It is the honest ledger of the build, and Day 7
exists to empty it.

---

## Day 7 verification pass

For each document, in priority order (02, 03, 05, then 01, 04):

1. **Read** the code the agents produced — properly, not skimming.
2. **Trace** one real path by hand: pick a `leg_id`, follow it from raw row to published metric.
3. **Run** the experiments. Record what actually happened, including surprises.
4. **Write** the document in your own words, citing real file paths and real query output.
5. **Answer** the questions cold — no AI, no notes.
6. **Empty the ledger** — every "do not trust yet" item verified, or the code deleted.

**You are done when you can whiteboard AirOps end to end, cold, and defend every technology choice — including
the ones you rejected.** Kafka, Flink, Spark, Iceberg, Kubernetes, an orchestrator, ML, PostGIS, and
per-row Pydantic were all rejected with a stated reason and, in several cases, a measured number. **Being able
to defend what you refused to add is rarer than defending what you added, and it is where this project is
strongest.**

---

## Honest self-assessment

Score each of the five areas 1–5 in `checkpoints/day-7.md`:

| Score | Meaning |
|---|---|
| 5 | I could rebuild this from scratch and defend every decision |
| 4 | I understand it fully and could modify it confidently |
| 3 | I understand what it does and roughly how |
| 2 | I understand the interface but not the implementation |
| 1 | The AI wrote this and I do not really know how it works |

**Anything scoring 1 or 2 is either learned properly or removed before you present the project.** Shipping a
component you cannot explain is worse than not shipping it — an interviewer will find it, and one "I'm not
sure how that part works" undoes the credibility of everything else.
