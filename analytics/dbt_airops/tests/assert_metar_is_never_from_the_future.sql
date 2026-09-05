-- The weather join is ASOF at-or-before, so a negative age would mean an
-- observation taken AFTER the interval is being used to explain the traffic in
-- it. That is the point-in-time discipline the whole model depends on.
select airport_icao, interval_start, metar_age_s
from {{ ref('airport_interval_15m') }}
where metar_age_s < 0
