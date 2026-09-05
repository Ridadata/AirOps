-- Absence must read as absence. If no report was matched, every weather column
-- has to be NULL rather than carrying the join's default value -- a visibility
-- of 0 m from an unmatched row is indistinguishable from dense fog.
select airport_icao, interval_start
from {{ ref('airport_interval_15m') }}
where not metar_matched
  and (visibility_m is not null
       or ceiling_ft is not null
       or wind_speed_kt is not null
       or qnh_hpa is not null
       or metar_age_s is not null)
