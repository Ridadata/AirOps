# Day 1

## What exists now

A working path from a real OpenSky historical archive to queryable canonical observations in ClickHouse,
plus the measured evidence needed to plan Day 3.

| Piece | State |
|---|---|
| Corpus fetch | `scripts/fetch_hour.sh`, `fetch_day.sh`, `fetch_url.sh` — resumable, parallel byte-range |
| Contracts | `CanonicalObservation` (Pydantic) + `CANONICAL_SCHEMA` (Arrow), parity-tested |
| Adapter | `OpenSkySampleAdapter` — streaming, bbox-filtered, quarantining |
| Storage | ClickHouse 24.8 in Docker; `obs_state_vector`, `quarantine_observation`, `run_ledger` |
| CLI | `airops migrate | ingest | opdi-census | query` |
| Reference | OurAirports airports + runways, SHA-pinned |
| Validation | OPDI census — the Day-3 population is now a measured number |
| CI | ruff, mypy, pytest, import-linter — all green, and the boundary check **proven to fail** on violation |

**Measured, not estimated:**

| | |
|---|---|
| Corpus ingested | 7 hourly archives of 2022-06-27 (hours 09–15) |
| Raw rows read | **17,732,678** |
| Canonical rows in ClickHouse | **413,796** |
| Quarantined | **1,351,664** (all `null_lastposupdate`) |
| Bbox-filtered (out of scope) | **15,899,856** |
| Dedup removed | **67,362** (~16%) |
| Ingest wall time | **~21 s** |
| Idempotency | run twice → identical row counts **and** identical content checksums, both tables |
| OPDI eligible touchdowns | **1,280 of 1,407 arrivals (91%)** on one corpus day |

## Draw the data flow

```mermaid
flowchart TB
    S3["OpenSky S3 archive<br/>states_YYYY-MM-DD-HH.csv.tar<br/>171 MB/hour"]
    FETCH["scripts/fetch_hour.sh<br/>6 parallel byte-ranges, resumable"]
    TAR["tarfile: extract .csv.gz BY NAME<br/>(tar has 3 members)"]
    CSV["pyarrow.csv.open_csv<br/>streaming batches, 32 MB blocks"]
    BBOX{"in bbox?<br/>49.5-54.5N, 3.25-8.25E"}
    QUAR{"valid?<br/>lastposupdate, icao24, onground"}
    NORM["normalise in Polars<br/>strip callsign, event_time=lastposupdate,<br/>heading→true_track, squawk stays string"]
    DEDUP["dedup (icao24, event_time)<br/>across the whole day"]
    DROP["DROP PARTITION<br/>both tables"]
    CH[("ClickHouse<br/>obs_state_vector<br/>ORDER BY (icao24, event_time)")]
    QT[("quarantine_observation")]
    LEDGER[("run_ledger")]

    S3 --> FETCH --> TAR --> CSV --> BBOX
    BBOX -- "no (97%)" --> DISCARD["counted as rows_filtered_bbox"]
    BBOX -- yes --> QUAR
    QUAR -- no --> QT
    QUAR -- yes --> NORM --> DEDUP --> DROP --> CH
    DEDUP -.stats.-> LEDGER
```

**In plain language.** A shell script pulls one hourly archive by fetching six byte-ranges in parallel,
because OpenSky throttles each connection to ~87 KB/s but lets several run at once. Python opens the tar,
picks out the `.csv.gz` member *by name* (the tar also holds a LICENSE and a README), and streams the
decompressed CSV through Arrow in 32 MB blocks so the 469 MB hour never sits in memory at once. Each block is
filtered to our bounding box first — that throws away ~97% of rows immediately, so there is no point
validating them. What survives is checked: a row with no `lastposupdate` has no knowable position time, so it
goes to quarantine with a reason rather than being dropped. The rest are normalised into the canonical shape
in Polars (all sixteen columns at once, not row by row), deduplicated on `(icao24, event_time)` across the
whole day, and written into ClickHouse after dropping the day's partition — so running it twice produces
exactly the same table. Every run writes one row to `run_ledger` saying what it did.

## Three important things learned

1. **The archive's `time` column is not when the aircraft was there.** OpenSky keeps emitting state vectors
   for 300 s after it loses contact, carrying the last known position forward. `lastposupdate` is the real
   measurement time. Getting this wrong would have made aircraft appear stationary in their own trajectories
   and quietly corrupted every event we detect later. It is the single most consequential thing found today,
   and it came from reading the README bundled inside the tar.

2. **`ORDER BY` in ClickHouse is physical layout, not a hint.** Measured on identical data: reading one
   aircraft's track cost **8,192 rows / 16 KiB** with `ORDER BY (icao24, event_time)` and **413,796 rows /
   808 KiB** with the columns reversed — one granule versus all fifty-one. Same rows returned, 50× the I/O.

3. **Row-wise validation is the wrong tool at this volume, and now I have the number.** Pydantic did 105k
   rows/s and put 140 MB on the Python heap; the columnar path did 21M rows/s and put essentially nothing
   there. 203× — measured with every output column consumed so it cannot be a lazy-evaluation artifact.

## Important code paths

| File | Key functions | Purpose |
|---|---|---|
| `airops/contracts/models.py` | `CanonicalObservation`, `Source` | The contract. One definition of truth |
| `airops/contracts/arrow_schema.py` | `CANONICAL_SCHEMA`, `REPRESENTATION_NOTES` | Bulk encoding + why each type differs |
| `airops/adapters/opensky_sample.py` | `_stream_batches`, `_to_canonical` | All source-specific knowledge lives here |
| `airops/storage/clickhouse.py` | `split_statements`, `insert_arrow`, `RunLedger`, `drop_partition` | DB access, no business logic |
| `airops/cli/__main__.py` | `cmd_ingest` | Orchestration: dedup, partition replacement, ledger |
| `airops/validation/opdi_census.py` | `census`, `RUNWAY_VICINITY_M` | The Day-3 population gate |
| `migrations/001_day1.sql` | — | Engine/partition/order choices, with reasons |
| `tests/unit/test_schema_parity.py` | 5 tests | Stops the two representations drifting |

## One thing to modify manually tomorrow

Change `RUNWAY_VICINITY_M` in `airops/validation/opdi_census.py` from 8000 to 5000, re-run
`airops opdi-census --day 2022-06-27`, and watch EHAM's coverage collapse from 96% to 35%. Then work out
*from the OurAirports runway table* why Schiphol specifically breaks — the answer is in `le_latitude_deg`
for 18R/36L. This is the difference between a threshold that was tuned and one that was understood.

## One thing to break intentionally tomorrow

Comment out the `.unique(subset=["icao24", "event_time"])` line in `cmd_ingest`, re-ingest, and compare:
row count, the content checksum, and what a single aircraft's track looks like when you `ORDER BY event_time`.
Then predict — before running it — what duplicate observations would do to a touchdown detector that
interpolates between consecutive samples.

## What AI generated that I do not understand yet

Being honest about the ledger:

- [ ] **`pyarrow.csv.open_csv` block/batch mechanics.** I know it streams and that `block_size=32<<20` bounds
      memory, but I could not currently explain how it handles a row that straddles a block boundary.
- [ ] **`insert_arrow` on the wire.** I am told it avoids a per-row Python round trip. I have not verified what
      it actually sends to ClickHouse or whether the Arrow buffers are copied.
- [ ] **The Polars `when/then/otherwise` chain** building quarantine reasons — I understand the intent
      (priority assignment) but not how Polars evaluates a chained conditional over a column.
- [ ] **`DateTime64(3)` vs Arrow `timestamp('ms')` round-tripping.** It works, but I have not checked whether
      any precision or timezone conversion happens at the boundary.
- [ ] **Why `ReplacingMergeTree` was rejected** — I wrote the reasoning into the migration, but I have not
      seen the failure mode it avoids, so I am repeating an argument rather than holding one.
- [ ] **`docker compose` networking and the `DOCKER_CONFIG`/`DOCKER_HOST` workaround** I applied to get past
      the credential-helper error. It works; I do not know precisely why the default context failed.

## Five questions I must be able to answer

1. Why is `event_time` taken from `lastposupdate` rather than `time`, and what specifically breaks downstream
   if you use `time`?
2. What does ClickHouse's `ORDER BY` physically affect, and why did reading one aircraft cost 8,192 rows in
   one table and 413,796 in the other when both returned the same 1,687 rows?
3. Where does idempotency actually come from in this pipeline, given there is no orchestrator — and why did
   the observation table pass the idempotency check while the quarantine table silently failed it?
4. Why is `callsign` unsuitable as a flight identifier, and why is `icao24` alone also insufficient?
5. What is the difference between `event_time`, `observed_at` and `ingested_at` here, and which one would you
   filter on to avoid leaking future information into a feature?
