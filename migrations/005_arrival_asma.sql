-- Additional ASMA time per arrival, and the versioned reference corpus it is
-- measured against.
--
-- TWO TABLES, because they have different lifetimes. An arrival belongs to one
-- day and is recomputed when the detector changes; a reference corpus is built
-- once from many days and must survive unchanged for as long as any figure
-- quotes its version. Storing the reference inline on each arrival would make
-- "which reference produced this number?" unanswerable the moment it was
-- recalibrated.

CREATE TABLE IF NOT EXISTS airops.asma_reference_corpus
(
    -- Content hash over the transits AND the parameters that shaped them, so a
    -- version that has not moved guarantees an identical reference.
    corpus_version      LowCardinality(String),

    reference_grouping  LowCardinality(String),
    airport_icao        LowCardinality(String),

    -- SENTINELS, NOT NULL, because these are in the sorting key and ClickHouse
    -- rejects a nullable key column unless allow_nullable_key is enabled -- the
    -- same constraint the flight_leg table already meets with an empty-string
    -- sentinel for its airport. 255 is not a sector: real ones are 0-7, so the
    -- value cannot collide with data. Empty string means "this level does not
    -- group by runway", which is a fact about the grouping, not missing data.
    entry_sector        UInt8   DEFAULT 255,
    runway_physical     String  DEFAULT '',

    reference_s         Float64,
    -- Published with every reference. A percentile over 30 arrivals and one
    -- over 500 are not the same claim, and the reader has to be able to tell.
    reference_sample_n  UInt32,

    -- Parameters recorded ON the corpus rather than only in code, so an old
    -- version stays interpretable after the constants have moved on.
    percentile          Float32,
    min_group_samples   UInt16,
    -- FALSE today: holding detection is not built, so impeded arrivals remain
    -- in the sample. The 20th percentile is chosen partly to tolerate that,
    -- but the limitation ships with the data instead of living in a document.
    holding_excluded    Bool,
    corpus_days         Array(Date),
    created_at          DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(created_at)
ORDER BY (corpus_version, reference_grouping, airport_icao, entry_sector, runway_physical);


CREATE TABLE IF NOT EXISTS airops.arrival_asma
(
    leg_id                   UUID,
    airport_icao             LowCardinality(String),

    asma_entry_time          Nullable(DateTime64(3, 'UTC')),
    touchdown_time           DateTime64(3, 'UTC'),
    transit_s                Nullable(Float64),

    entry_sector             Nullable(UInt8),
    entry_bearing_deg        Nullable(Float32),
    runway_physical          LowCardinality(String),

    -- Why an arrival has no transit. Every landing appears in this table, so
    -- the eligible population is the row count and the excluded population is
    -- a GROUP BY -- never a shortfall the reader has to notice and explain.
    status                   LowCardinality(String),

    reference_s              Nullable(Float64),
    reference_sample_n       Nullable(UInt32),
    reference_grouping       LowCardinality(String),
    reference_corpus_version LowCardinality(String),
    -- TRUE when the coarsest grouping was used: the reference then pools every
    -- arrival direction and cannot represent approach geometry.
    reference_is_fallback    Bool,

    -- transit - reference. NEGATIVE VALUES ARE STORED AS COMPUTED. About a
    -- fifth of arrivals beat the 20th percentile of their own group by
    -- construction; clipping at zero would bias every published mean upward.
    additional_asma_s        Nullable(Float64),

    method_version           LowCardinality(String),
    processed_at             DateTime64(3, 'UTC')
)
ENGINE = ReplacingMergeTree(processed_at)
PARTITION BY toYYYYMMDD(touchdown_time)
ORDER BY (airport_icao, touchdown_time, leg_id);
