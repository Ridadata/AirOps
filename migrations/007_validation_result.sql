-- Validation results as first-class data.
--
-- Until now Tier A and Tier B1 printed to a terminal and were copied by hand
-- into a measurement document. That makes the Validation screen impossible to
-- build honestly: it would either recompute the comparison on every request --
-- reading OPDI parquet inside an HTTP handler -- or display numbers transcribed
-- by a human, which is exactly the kind of unverifiable claim this project
-- exists to avoid.
--
-- LONG FORMAT, one row per (tier, day, scope, metric). Chosen because the two
-- tiers report genuinely different metrics and more tiers are specified but not
-- built; a wide table would need a migration each time one gains a number. The
-- schema already uses this shape for event evidence, so it is a precedent
-- rather than an exception.
--
-- INSERT-ONLY with a version column. A validation result is a measurement taken
-- at a point in time against a specific method; superseding it silently would
-- destroy the record of what was claimed and when.

CREATE TABLE IF NOT EXISTS airops.validation_result
(
    tier            LowCardinality(String),   -- 'A' | 'B1'
    day             Date,

    -- 'all' for the pooled figure, or an ICAO code. Stored rather than derived
    -- so a per-airport result and the aggregate cannot disagree about which
    -- population produced them.
    scope           LowCardinality(String),

    metric          LowCardinality(String),
    value           Float64,

    -- The population behind `value`. A median over 1,232 events and one over 12
    -- are not the same claim, and a metric without its n is not a result.
    n               UInt64,

    -- NULL where the metric is descriptive rather than a gate. Only
    -- pre-registered criteria carry a verdict.
    passed          Nullable(Bool),

    method_version  LowCardinality(String),
    computed_at     DateTime64(3, 'UTC')
)
ENGINE = MergeTree
PARTITION BY toYYYYMMDD(day)
ORDER BY (tier, day, scope, metric, computed_at);
