-- Day 3: inferred operational events (touchdown) with runway assignment.
--
-- ENGINE = ReplacingMergeTree(processed_at)
--   Events are DERIVED and will be recomputed whenever the detector changes;
--   a newer processed_at supersedes the old row. Re-runs also drop the
--   partition, so within one method_version the table is exact.
--
-- ORDER BY (airport_icao, event_time, leg_id)
--   The Day-4 queries are "all arrivals at airport X between t0 and t1", and
--   the Day-3 validation matcher scans the same way. Ordering by event_id would
--   suit point lookups, which nothing does.

CREATE TABLE IF NOT EXISTS airops.flight_event
(
    event_id            UUID,
    leg_id              UUID,
    event_type          LowCardinality(String),
    airport_icao        LowCardinality(String),

    event_time          DateTime64(3, 'UTC'),
    time_uncertainty_s  Float32,
    latitude            Float64,
    longitude           Float64,

    -- how the instant was decided; lets a reviewer separate confident
    -- descent-rate projections from ground-flag fallbacks
    detection_method    LowCardinality(String),
    confidence          Float32,
    ground_reference_m  Nullable(Float32),
    distance_to_runway_m Nullable(Float32),
    track_deg           Nullable(Float32),
    speed_ms            Nullable(Float32),

    -- runway assignment. EMPTY STRING means "abstained", which is a real and
    -- deliberate outcome: guessing a direction corrupts two reference groups.
    runway_ident        LowCardinality(String),
    runway_physical     LowCardinality(String),
    runway_centreline_m Nullable(Float32),
    runway_heading_diff Nullable(Float32),
    runway_margin_m     Nullable(Float32),
    runway_reason       LowCardinality(String),

    -- Corroborating signals, as explicit columns rather than a Map: they are
    -- a fixed, small set, and separate columns are directly queryable
    -- ("how many events had no deceleration evidence?").
    sig_descent_terminated   Bool,
    sig_ground_flag_within_lag Bool,
    sig_decelerated_after    Bool,
    sig_on_runway            Bool,
    method_version      LowCardinality(String),
    processed_at        DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMMDD(event_time)
ORDER BY (airport_icao, event_time, leg_id);
