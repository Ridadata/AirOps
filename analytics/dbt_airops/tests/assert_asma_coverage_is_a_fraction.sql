-- Coverage is samples over arrivals, so it cannot leave [0, 1]. Above 1 would
-- mean more transits than landings, which is the signature of a duplicated row
-- surviving a ReplacingMergeTree merge -- exactly what FINAL exists to prevent.
select airport_icao, interval_start, asma_coverage, n_asma_samples, arrivals_landed
from {{ ref('airport_interval_15m') }}
where asma_coverage < 0 or asma_coverage > 1
