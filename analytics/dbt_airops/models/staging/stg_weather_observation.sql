-- Decoded METAR. is_cavok is carried through because visibility_m holds a
-- FLOOR of 10 km rather than a measurement when it is true.
select
    station                       as airport_icao,
    observed_at,
    qnh_hpa,
    wind_dir_deg,
    wind_speed_kt,
    wind_gust_kt,
    visibility_m,
    ceiling_ft,
    is_cavok,
    significant_wx
from {{ source('airops', 'weather_observation') }} final
