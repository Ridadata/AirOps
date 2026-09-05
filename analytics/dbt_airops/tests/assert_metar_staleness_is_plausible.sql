-- REGRESSION, twice over.
--
-- First, a "never negative" check on metar_age_s passed while the value was
-- 1.66 BILLION seconds: ClickHouse fills an unmatched ASOF LEFT JOIN with column
-- DEFAULTS, so observed_at became 1970-01-01 and the age became interval_start
-- measured from the epoch. The bug was invisible from the direction tested.
--
-- Second, and more insidious: the corpus is MONDAYS ONLY. With two
-- non-consecutive Mondays loaded, the ASOF join happily reached back SIX DAYS
-- and attached the previous Monday's last report to the current Monday's early
-- intervals. Every value was real, every join was valid, and the weather was
-- from a different week.
--
-- METAR is issued half-hourly with SPECI in between, so six hours is far beyond
-- any real reporting gap and means no usable report exists.
select airport_icao, interval_start, metar_age_s
from {{ ref('airport_interval_15m') }}
where metar_age_s is not null
  and (metar_age_s < 0 or metar_age_s > 21600)
