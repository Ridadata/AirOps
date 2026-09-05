-- Decoded METAR, one row per report per station.
--
-- The RAW text is stored alongside the decoded fields, deliberately. A parser
-- fix must be re-appliable to history without going back to the network, and
-- keeping the bytes we were served is what makes that possible -- the same rule
-- the state-vector archive follows.
--
-- ENGINE = ReplacingMergeTree(ingested_at)
--   A re-run of the same day replaces rather than duplicates. The natural key
--   is (station, observed_at): a station issues at most one report per instant,
--   and a SPECI carries its own timestamp.

CREATE TABLE IF NOT EXISTS airops.weather_observation
(
    station          LowCardinality(String),
    observed_at      DateTime64(3, 'UTC'),

    -- Nullable throughout, because a METAR genuinely omits fields. NULL here
    -- means "not reported", never zero: a missing ceiling and a ceiling of
    -- 0 ft are opposite conditions.
    qnh_hpa          Nullable(Float32),
    wind_dir_deg     Nullable(UInt16),
    wind_speed_kt    Nullable(UInt8),
    wind_gust_kt     Nullable(UInt8),
    visibility_m     Nullable(UInt32),
    ceiling_ft       Nullable(UInt32),

    -- CAVOK asserts visibility of 10 km OR MORE, so visibility_m holds a FLOOR
    -- rather than a measurement when this is true. The flag is what lets a
    -- consumer tell the two apart.
    is_cavok         Bool,
    significant_wx   Nullable(String),

    raw              String,
    method_version   LowCardinality(String),
    ingested_at      DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(ingested_at)
-- PARTITION BY DAY, matching the granularity of the `--day` command that writes
-- it. A monthly partition here was a real defect: `load-metar --day` drops the
-- partition it is about to rewrite, so loading a second day of the same month
-- silently destroyed the first. Every other table in this schema partitions by
-- day for exactly this reason, and the drop key is now derived from a single
-- mapping rather than restated at each call site.
PARTITION BY toYYYYMMDD(observed_at)
ORDER BY (station, observed_at);
