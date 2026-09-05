-- The operator's unit of work: one airport, one 15-minute interval.
--
-- Weather is joined ASOF -- the latest report AT OR BEFORE the interval start,
-- never the nearest in either direction. Using a later report would let an
-- observation taken after the fact explain the traffic that preceded it, which
-- is the same point-in-time discipline the feature table will need.
--
-- Intervals with no arrivals do not appear. That is deliberate: this model
-- states what was observed, and a dense calendar spine belongs to whatever
-- renders it, where the difference between "no arrivals" and "no coverage" can
-- be shown honestly rather than encoded as a zero here.

with arrivals as (

    select
        a.airport_icao,
        toStartOfFifteenMinutes(a.touchdown_time)               as interval_start,
        count()                                                 as arrivals_landed,
        countIf(a.transit_s is not null)                        as n_asma_samples,
        round(avgIf(a.additional_asma_s, a.additional_asma_s is not null), 1)
                                                                as mean_additional_asma_s,
        round(quantileIf(0.9)(a.additional_asma_s, a.additional_asma_s is not null), 1)
                                                                as p90_additional_asma_s,
        round(medianIf(a.transit_s, a.transit_s is not null), 1) as median_transit_s,
        -- Fraction of landings in this interval that produced a usable transit.
        -- A COVERAGE figure, not a quality one: a low value means the ring
        -- crossing was not observed, not that the arrivals were bad.
        round(countIf(a.transit_s is not null) / count(), 3)     as asma_coverage,
        -- Only arrivals that actually PRODUCED a figure. A rejected arrival
        -- still resolves to a reference group -- the join matches on airport
        -- alone -- so counting every fallback flag reported 3 coarse
        -- references in an interval with 0 usable transits, which is not a
        -- statement that can be true.
        countIf(a.reference_is_fallback and a.additional_asma_s is not null)
                                                                as n_fallback_reference
    from {{ ref('stg_arrival_asma') }} a
    group by a.airport_icao, interval_start

),

weather as (

    select airport_icao, observed_at, visibility_m, ceiling_ft,
           wind_dir_deg, wind_speed_kt, wind_gust_kt, is_cavok, significant_wx, qnh_hpa
    from {{ ref('stg_weather_observation') }}

),

joined as (

    -- UNMATCHED ASOF ROWS ARRIVE AS DEFAULTS, NOT NULLS. ClickHouse fills a
    -- non-matching ASOF LEFT JOIN with each column's DEFAULT, so an interval
    -- earlier than the day's first report silently received
    -- observed_at = 1970-01-01 and an age of 1.66 BILLION seconds -- which is
    -- simply interval_start counted from the epoch. It sailed through a
    -- "never negative" check.
    --
    -- The join cannot be asked whether it matched, so the epoch sentinel is the
    -- only available signal. It is tested once here and every weather column is
    -- gated on it below, so absence reads as absence rather than as a very old
    -- observation.
    select
        a.*,
        w.observed_at                                            as metar_observed_at,
        w.visibility_m, w.ceiling_ft, w.wind_dir_deg, w.wind_speed_kt,
        w.wind_gust_kt, w.is_cavok, w.significant_wx, w.qnh_hpa,
        -- Matched means BOTH that the join found a row and that the row is
        -- recent enough to describe this interval. The second half exists
        -- because a Mondays-only corpus leaves week-long gaps the ASOF join
        -- bridges without complaint.
        (
            w.observed_at > toDateTime64('2000-01-01 00:00:00', 3, 'UTC')
            and dateDiff('second', w.observed_at, a.interval_start)
                <= {{ var('max_metar_age_s') }}
        )                                                        as metar_matched
    from arrivals a
    asof left join weather w
        on a.airport_icao = w.airport_icao
       and w.observed_at <= a.interval_start

)

select
    airport_icao,
    interval_start,
    arrivals_landed,
    n_asma_samples,
    mean_additional_asma_s,
    p90_additional_asma_s,
    median_transit_s,
    asma_coverage,
    n_fallback_reference,

    metar_matched,
    if(metar_matched, visibility_m,    null)                     as visibility_m,
    if(metar_matched, ceiling_ft,      null)                     as ceiling_ft,
    if(metar_matched, wind_dir_deg,    null)                     as wind_dir_deg,
    if(metar_matched, wind_speed_kt,   null)                     as wind_speed_kt,
    if(metar_matched, wind_gust_kt,    null)                     as wind_gust_kt,
    if(metar_matched, is_cavok,        null)                     as is_cavok,
    if(metar_matched, significant_wx,  null)                     as significant_wx,
    if(metar_matched, qnh_hpa,         null)                     as qnh_hpa,
    -- Explicit staleness. METAR is issued half-hourly, so ~900 s is ordinary;
    -- NULL means no report existed at or before this interval at all.
    if(metar_matched,
       dateDiff('second', metar_observed_at, interval_start),
       null)                                                     as metar_age_s

from joined
