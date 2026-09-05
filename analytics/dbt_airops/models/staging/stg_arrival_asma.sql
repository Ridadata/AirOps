-- One row per landing, including landings with no usable transit.
--
-- Rows where transit_s is null are KEPT. `status` says why, so the eligible
-- population stays the row count and the exclusions stay a group-by -- the
-- alternative is a shortfall between two totals that a reader has to notice.
select
    toString(leg_id)              as leg_id,
    airport_icao,
    touchdown_time,
    asma_entry_time,
    transit_s,
    additional_asma_s,
    entry_sector,
    status,
    reference_grouping,
    reference_sample_n,
    reference_corpus_version,
    reference_is_fallback
from {{ source('airops', 'arrival_asma') }} final
