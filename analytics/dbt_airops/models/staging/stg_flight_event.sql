-- Touchdowns only, deduplicated.
--
-- FINAL is required, not optional: flight_event is a ReplacingMergeTree and a
-- re-run inserts a newer row per event. Without FINAL a query can see both the
-- old and new version between merges, which would double-count arrivals for an
-- interval -- silently, and only sometimes.
select
    toString(leg_id)              as leg_id,
    airport_icao,
    event_time                    as touchdown_time,
    detection_method,
    confidence,
    runway_physical,
    runway_ident
from {{ source('airops', 'flight_event') }} final
where event_type = 'touchdown'
