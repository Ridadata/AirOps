-- Day 2: reconstructed flight legs.
--
-- A leg is a SYNTHESISED entity (see airops/core/identity.py): a contiguous run
-- of observations of one airframe judged to be a single flight. Nothing in the
-- source data identifies a flight, so leg_id is derived deterministically from
-- (icao24, first_seen) via UUIDv5.
--
-- ENGINE = ReplacingMergeTree(processed_at)
--   Unlike observations, legs are DERIVED and will be recomputed whenever the
--   sessionisation algorithm changes. ReplacingMergeTree lets a re-run with a
--   newer processed_at supersede the old row. Note this is eventual: a query
--   needing exactly-one-row-per-leg must use FINAL or aggregate. We still drop
--   the partition on re-run, so within one method_version the table is exact.
--
-- PARTITION BY toYYYYMMDD(first_seen)
--   Same unit of work as observations: one day per command invocation.
--
-- ORDER BY (ades_icao, first_seen, leg_id)
--   Deliberately DIFFERENT from obs_state_vector. The dominant query here is
--   "all legs arriving at airport X in a time window" -- Day 3 event inference
--   and Day 4 airport metrics both scan that way. Ordering by leg_id first
--   would suit point lookups, but those are rare and the sparse index would
--   then be useless for the airport scan.

CREATE TABLE IF NOT EXISTS airops.flight_leg
(
    leg_id              UUID,
    icao24              LowCardinality(String),
    callsign_mode       Nullable(String),      -- most frequent; NOT an identity key
    callsigns           Array(String),         -- every distinct callsign seen on this leg

    first_seen          DateTime64(3, 'UTC'),
    last_seen           DateTime64(3, 'UTC'),
    duration_s          Float64,
    n_observations      UInt32,

    -- data-quality signals, always carried so a metric can refuse thin evidence
    max_gap_s           Nullable(Float64),
    median_dt_s         Nullable(Float64),
    coverage_ratio      Nullable(Float64),
    is_usable           Bool,

    -- geometry
    first_lat           Float64,
    first_lon           Float64,
    last_lat            Float64,
    last_lon            Float64,
    distance_m          Nullable(Float64),
    max_baro_altitude_m Nullable(Float32),
    min_baro_altitude_m Nullable(Float32),
    n_on_ground         UInt32,

    -- Inferred airport association. EMPTY STRING, not NULL, means "no airport
    -- within the threshold" -- most legs merely overfly the bbox. ades_icao is
    -- part of the sorting key and ClickHouse forbids Nullable there (it would
    -- need allow_nullable_key, which degrades the sparse index); the empty
    -- sentinel is the idiomatic answer and keeps LowCardinality effective.
    adep_icao           LowCardinality(String),
    adep_distance_m     Nullable(Float64),
    ades_icao           LowCardinality(String),
    ades_distance_m     Nullable(Float64),

    -- provenance
    method_version      LowCardinality(String),
    processed_at        DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMMDD(first_seen)
ORDER BY (ades_icao, first_seen, leg_id);
