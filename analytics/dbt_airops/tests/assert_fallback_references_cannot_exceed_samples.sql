-- REGRESSION. n_fallback_reference counted every arrival whose reference
-- resolved to the coarsest grouping, including arrivals that produced no
-- transit at all -- the reference join matches on airport alone, so a rejected
-- arrival still gets one. The API surfaced an interval reporting 0 usable
-- samples and 3 fallback references, which cannot both be true.
--
-- A fallback reference is a property of a PUBLISHED figure, so there can never
-- be more of them than there are figures.
select airport_icao, interval_start, n_fallback_reference, n_asma_samples
from {{ ref('airport_interval_15m') }}
where n_fallback_reference > n_asma_samples
