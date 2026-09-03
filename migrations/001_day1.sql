-- AirOps Day 1 schema. Only what Day 1 needs: raw canonical observations,
-- their quarantine, and the run ledger. Flight legs, events, ASMA and airport
-- intervals arrive on Days 2-4 and are deliberately absent here.

CREATE DATABASE IF NOT EXISTS airops;

-- ---------------------------------------------------------------------------
-- obs_state_vector -- canonical observations, one row per (aircraft, instant)
-- ---------------------------------------------------------------------------
--
-- ENGINE = MergeTree
--   Plain MergeTree, not ReplacingMergeTree: observations are immutable facts.
--   Deduplication happens deterministically at ingest on (icao24, event_time)
--   before insert, so we do not need (and do not want) the engine to collapse
--   rows in the background -- eventual dedup would make row counts unstable
--   between merges, and stable counts are how we prove idempotency.
--
-- PARTITION BY toYYYYMMDD(event_time)
--   One partition per UTC day, matching the unit of work: every CLI command is
--   `--day`, every re-run replaces exactly one partition. Reprocessing a day is
--   therefore an atomic partition swap rather than a delete-by-predicate.
--   Coarser (month) would make a re-run rewrite 30x too much data; finer (hour)
--   would produce ~8.7k partitions/year, and ClickHouse degrades badly past a
--   few thousand because every partition is at least one directory of parts.
--
-- ORDER BY (icao24, event_time)
--   This is the sparse primary index AND the physical sort order on disk.
--   The dominant Day-2 access pattern is sessionisation:
--       "give me every observation for ONE aircraft, in time order"
--   With this key those rows are physically contiguous, so ClickHouse reads a
--   handful of 8192-row granules instead of scanning the partition. The reverse
--   order (event_time, icao24) would suit "all aircraft in a time window" but
--   would scatter a single aircraft's track across every granule in the day --
--   see docs/learning/checkpoints/day-1.md for the measured comparison.
--
-- No TTL. The corpus is 2022; a 90-day TTL (as the original spec had) would
-- delete every row on insert.

CREATE TABLE IF NOT EXISTS airops.obs_state_vector
(
    icao24            LowCardinality(String),
    callsign          Nullable(String),
    squawk            Nullable(String),        -- octal, leading zeros significant

    event_time        DateTime64(3, 'UTC'),    -- position validity (lastposupdate)
    observed_at       DateTime64(3, 'UTC'),    -- source snapshot bucket (time)
    ingested_at       DateTime64(3, 'UTC'),    -- when we processed it

    latitude          Float64,
    longitude         Float64,
    baro_altitude_m   Nullable(Float32),       -- pressure alt @1013.25, NOT height AAL
    geo_altitude_m    Nullable(Float32),
    on_ground         Bool,

    velocity_ms       Nullable(Float32),
    true_track_deg    Nullable(Float32),
    vertical_rate_ms  Nullable(Float32),

    source            LowCardinality(String),
    source_file       Nullable(String)
)
ENGINE = MergeTree
PARTITION BY toYYYYMMDD(event_time)
ORDER BY (icao24, event_time)
SETTINGS index_granularity = 8192;

-- ---------------------------------------------------------------------------
-- quarantine_observation -- rows that could not become canonical observations
-- ---------------------------------------------------------------------------
-- Partitioned by `day` (the ingest partition), NOT by ingested_at. Partitioning
-- by ingested_at would make a re-run write a second partition instead of
-- replacing the first, so the table would grow on every re-ingest -- which is
-- exactly the bug this column was added to fix.
-- Kept, never dropped: "we ingested N and quarantined M for reason R" must
-- always be answerable, and a silent drop is indistinguishable from a bug.
CREATE TABLE IF NOT EXISTS airops.quarantine_observation
(
    day          Date,
    source_file  String,
    line_no      Nullable(Int64),
    reason       LowCardinality(String),
    raw_row      String,
    ingested_at  DateTime64(3, 'UTC')
)
ENGINE = MergeTree
PARTITION BY day
ORDER BY (source_file, reason);

-- ---------------------------------------------------------------------------
-- run_ledger -- what an orchestrator would have given us (ADR-020)
-- ---------------------------------------------------------------------------
-- Every CLI command writes one row. This is what makes the pipeline observable,
-- restartable and auditable without Dagster. Note that idempotency does NOT
-- come from here -- it comes from deterministic partition replacement.
CREATE TABLE IF NOT EXISTS airops.run_ledger
(
    run_id            UUID,
    command           LowCardinality(String),
    partition_key     String,                  -- usually the --day value
    method_version    LowCardinality(String),
    started_at        DateTime64(3, 'UTC'),
    finished_at       Nullable(DateTime64(3, 'UTC')),
    status            Enum8('running' = 1, 'ok' = 2, 'failed' = 3),
    rows_in           UInt64,
    rows_out          UInt64,
    rows_quarantined  UInt64,
    rows_filtered     UInt64,
    notes             String
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(started_at)
ORDER BY (command, partition_key, started_at);
