-- Stronger than the coverage bound and stated separately because the failure it
-- catches is different: a transit without a matching landing means the pairing
-- join produced a row the arrival population never contained.
select airport_icao, interval_start, n_asma_samples, arrivals_landed
from {{ ref('airport_interval_15m') }}
where n_asma_samples > arrivals_landed
