"""Rows to response models. PURE: no client, no network, no clock of its own.

This is the same split the pipeline uses -- algorithms that can be tested in
milliseconds, and a thin seam that talks to the database. It matters more here
than usual, because the properties worth testing are semantic rather than
numeric: that a missing measurement stays missing, that coverage travels with
its numerator, that an abstention is not rendered as an answer. None of that
needs a database, and requiring one would mean CI never checked it.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from services.api.models import (
    AirportRunways,
    AirportState,
    AirportTimeline,
    ArrivalList,
    ArrivalSummary,
    AsmaSummary,
    FlightDetail,
    FlightEvent,
    Interval,
    Provenance,
    RunwayGeometry,
    SearchHit,
    SearchResults,
    TimelineTotals,
    Trajectory,
    TrajectoryPoint,
    ValidationMetric,
    ValidationSummary,
    ValidationTier,
    WeatherContext,
)

Row = dict[str, Any]

# Stated on every validation response. These are the limits the numbers cannot
# escape, and a screen that shows the figures without them is overclaiming.
VALIDATION_CAVEATS = [
    "Tier A measures AGREEMENT with OPDI, not accuracy. OPDI is derived from the "
    "same OpenSky ADS-B we ingest, so common-mode errors affect both and "
    "agreement is an upper bound on accuracy.",
    "Runway DIRECTION is unvalidated. OPDI's label names the physical strip, so "
    "18R and 36L are indistinguishable to the comparison.",
    "ASMA ring entry has no external reference at all: OPDI carries no "
    "distance-ring event, so every additional-ASMA figure inherits an unmeasured "
    "error from that end of the transit.",
    "The corpus is Mondays only. No day-of-week or seasonal claim is supported.",
]


def _float(value: Any) -> float | None:
    """Preserve absence. A missing number must not become 0.0 on the way out."""
    return None if value is None else float(value)


def _int(value: Any) -> int | None:
    return None if value is None else int(value)


def _text(value: Any) -> str | None:
    """Empty string in storage means "abstained" or "not applicable", both of
    which are absences at the API boundary rather than values."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def provenance(
    generated_at: datetime,
    method_versions: dict[str, str] | None = None,
    reference_corpus_version: str | None = None,
) -> Provenance:
    return Provenance(
        method_versions=method_versions or {},
        reference_corpus_version=reference_corpus_version,
        generated_at=generated_at,
    )


def weather_from_row(row: Row) -> WeatherContext:
    """Weather for one interval.

    When the mart says no report was matched, EVERY field is null -- not the
    stored value, which for an unmatched ASOF join is a column default. That
    default once surfaced as a METAR age of 1.66 billion seconds and passed a
    sanity check, so the gate is applied here as well as in SQL.
    """
    matched = bool(row.get("metar_matched"))
    if not matched:
        return WeatherContext(matched=False)
    return WeatherContext(
        matched=True,
        metar_age_s=_int(row.get("metar_age_s")),
        visibility_m=_int(row.get("visibility_m")),
        ceiling_ft=_int(row.get("ceiling_ft")),
        wind_dir_deg=_int(row.get("wind_dir_deg")),
        wind_speed_kt=_int(row.get("wind_speed_kt")),
        wind_gust_kt=_int(row.get("wind_gust_kt")),
        is_cavok=None if row.get("is_cavok") is None else bool(row["is_cavok"]),
        significant_wx=_text(row.get("significant_wx")),
        qnh_hpa=_float(row.get("qnh_hpa")),
    )


def interval_from_row(row: Row) -> Interval:
    return Interval(
        interval_start=row["interval_start"],
        arrivals_landed=int(row["arrivals_landed"]),
        mean_additional_asma_s=_float(row.get("mean_additional_asma_s")),
        p90_additional_asma_s=_float(row.get("p90_additional_asma_s")),
        median_transit_s=_float(row.get("median_transit_s")),
        n_asma_samples=int(row.get("n_asma_samples") or 0),
        asma_coverage=float(row.get("asma_coverage") or 0.0),
        n_fallback_reference=int(row.get("n_fallback_reference") or 0),
        weather=weather_from_row(row),
    )


def totals_from_intervals(intervals: list[Interval]) -> TimelineTotals:
    """Aggregate coverage over a day.

    Coverage is recomputed from the totals rather than averaged across
    intervals: a mean of ratios weights a quarter hour with two arrivals the
    same as one with seventeen. It is null when there were no arrivals at all,
    because a ratio with an empty denominator is undefined, not 1.0.
    """
    arrivals = sum(i.arrivals_landed for i in intervals)
    samples = sum(i.n_asma_samples for i in intervals)
    return TimelineTotals(
        arrivals_landed=arrivals,
        n_asma_samples=samples,
        asma_coverage=round(samples / arrivals, 4) if arrivals else None,
        intervals_present=len(intervals),
        intervals_without_weather=sum(1 for i in intervals if not i.weather.matched),
    )


def timeline(
    airport_icao: str,
    day: Any,
    rows: list[Row],
    generated_at: datetime,
    reference_corpus_version: str | None = None,
) -> AirportTimeline:
    intervals = [interval_from_row(r) for r in rows]
    return AirportTimeline(
        airport_icao=airport_icao,
        day=day,
        totals=totals_from_intervals(intervals),
        intervals=intervals,
        provenance=provenance(
            generated_at,
            {"asma": "asma-transit-v1", "touchdown": "touchdown-v1"},
            reference_corpus_version,
        ),
    )


def airport_state(
    airport_icao: str,
    day: Any,
    rows: list[Row],
    generated_at: datetime,
    reference_corpus_version: str | None = None,
) -> AirportState:
    """Latest OBSERVED interval, not "now".

    Rows arrive in ascending interval order, so the last one is the most recent
    thing that happened -- which on a historical corpus is the only defensible
    reading of "state".
    """
    intervals = [interval_from_row(r) for r in rows]
    return AirportState(
        airport_icao=airport_icao,
        day=day,
        latest=intervals[-1] if intervals else None,
        totals=totals_from_intervals(intervals),
        provenance=provenance(
            generated_at,
            {"asma": "asma-transit-v1", "touchdown": "touchdown-v1"},
            reference_corpus_version,
        ),
    )


def event_from_row(row: Row) -> FlightEvent:
    return FlightEvent(
        event_type=str(row["event_type"]),
        event_time=row["event_time"],
        latitude=_float(row.get("latitude")),
        longitude=_float(row.get("longitude")),
        time_uncertainty_s=_float(row.get("time_uncertainty_s")),
        detection_method=_text(row.get("detection_method")),
        confidence=_float(row.get("confidence")),
        runway_ident=_text(row.get("runway_ident")),
        runway_physical=_text(row.get("runway_physical")),
        runway_reason=_text(row.get("runway_reason")),
        entry_sector=_int(row.get("entry_sector")),
        entry_bearing_deg=_float(row.get("entry_bearing_deg")),
        bracket_gap_s=_float(row.get("bracket_gap_s")),
        n_inbound_crossings=_int(row.get("n_inbound_crossings")),
    )


def asma_from_row(row: Row | None) -> AsmaSummary | None:
    if row is None:
        return None
    return AsmaSummary(
        status=str(row["status"]),
        transit_s=_float(row.get("transit_s")),
        additional_asma_s=_float(row.get("additional_asma_s")),
        reference_s=_float(row.get("reference_s")),
        reference_sample_n=_int(row.get("reference_sample_n")),
        reference_grouping=_text(row.get("reference_grouping")),
        reference_is_fallback=None
        if row.get("reference_is_fallback") is None
        else bool(row["reference_is_fallback"]),
        entry_sector=_int(row.get("entry_sector")),
    )


def flight_detail(
    leg: Row,
    event_rows: list[Row],
    asma_row: Row | None,
    generated_at: datetime,
) -> FlightDetail:
    return FlightDetail(
        leg_id=str(leg["leg_id"]),
        icao24=str(leg["icao24"]),
        callsign=_text(leg.get("callsign_mode")),
        first_seen=leg["first_seen"],
        last_seen=leg["last_seen"],
        n_observations=int(leg["n_observations"]),
        max_gap_s=_int(leg.get("max_gap_s")),
        coverage_ratio=_float(leg.get("coverage_ratio")),
        ades_icao=_text(leg.get("ades_icao")),
        events=[event_from_row(r) for r in event_rows],
        asma=asma_from_row(asma_row),
        provenance=provenance(
            generated_at, {"reconstruction": "leg-v1", "touchdown": "touchdown-v1"}
        ),
    )


def trajectory(leg: Row, rows: list[Row], generated_at: datetime) -> Trajectory:
    points = [
        TrajectoryPoint(
            event_time=r["event_time"],
            latitude=float(r["latitude"]),
            longitude=float(r["longitude"]),
            baro_altitude_m=_float(r.get("baro_altitude_m")),
            velocity_ms=_float(r.get("velocity_ms")),
            vertical_rate_ms=_float(r.get("vertical_rate_ms")),
            on_ground=bool(r.get("on_ground")),
        )
        for r in rows
    ]
    return Trajectory(
        leg_id=str(leg["leg_id"]),
        n_points=len(points),
        max_gap_s=_int(leg.get("max_gap_s")),
        coverage_ratio=_float(leg.get("coverage_ratio")),
        points=points,
        provenance=provenance(generated_at, {"reconstruction": "leg-v1"}),
    )


def validation_summary(rows: list[Row], generated_at: datetime) -> ValidationSummary:
    """Group stored metrics into tiers.

    A tier's gate verdict is the AND of every metric that carries one, so a
    passing headline cannot hide a failing airport -- which is exactly what
    happened on one corpus day, where the median ratio looked fine while one
    airport sat below the pre-registered floor.
    """
    grouped: dict[tuple[str, Any], list[Row]] = {}
    for row in rows:
        grouped.setdefault((str(row["tier"]), row["day"]), []).append(row)

    tiers: list[ValidationTier] = []
    for (tier, day), tier_rows in sorted(grouped.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
        verdicts = [bool(r["passed"]) for r in tier_rows if r.get("passed") is not None]
        tiers.append(
            ValidationTier(
                tier=tier,
                day=day,
                method_version=str(tier_rows[0].get("method_version") or "unknown"),
                computed_at=max(r["computed_at"] for r in tier_rows),
                metrics=[
                    ValidationMetric(
                        scope=str(r["scope"]),
                        metric=str(r["metric"]),
                        value=float(r["value"]),
                        n=int(r["n"]),
                        passed=None if r.get("passed") is None else bool(r["passed"]),
                    )
                    for r in tier_rows
                ],
                gate_passed=all(verdicts) if verdicts else None,
            )
        )

    return ValidationSummary(
        tiers=tiers,
        caveats=VALIDATION_CAVEATS,
        provenance=provenance(generated_at),
    )


# --- arrivals, runways, search ----------------------------------------------

# Reference geometry does not come from the warehouse. Stating so is not
# pedantry: a response claiming ClickHouse provenance for a CSV would be exactly
# the kind of untraceable assertion this project exists to avoid.
REFERENCE_SOURCE = "ourairports-snapshot"


def arrival_from_row(row: Row) -> ArrivalSummary:
    """One landing.

    Runway fields go through `_text`, so the empty string that storage uses for
    "the assigner abstained" becomes null here, with `runway_reason` carrying
    the explanation. A blank cell in a table looks like a bug; an explicit
    abstention looks like a decision, which is what it is.
    """
    return ArrivalSummary(
        leg_id=str(row["leg_id"]),
        icao24=str(row["icao24"]),
        callsign=_text(row.get("callsign")),
        touchdown_time=row["touchdown_time"],
        detection_method=_text(row.get("detection_method")),
        confidence=_float(row.get("confidence")),
        runway_ident=_text(row.get("runway_ident")),
        runway_physical=_text(row.get("runway_physical")),
        runway_reason=_text(row.get("runway_reason")),
        asma_status=_text(row.get("asma_status")),
        transit_s=_float(row.get("transit_s")),
        additional_asma_s=_float(row.get("additional_asma_s")),
        entry_sector=_int(row.get("entry_sector")),
    )


def arrivals(
    airport_icao: str,
    day: Any,
    rows: list[Row],
    limit: int,
    generated_at: datetime,
) -> ArrivalList:
    """A day's landings, newest query first.

    `truncated` is explicit rather than left for the client to infer from a row
    count that happens to equal the limit -- a silently clipped list is how a
    table starts under-reporting an airport.
    """
    items = [arrival_from_row(r) for r in rows[:limit]]
    return ArrivalList(
        airport_icao=airport_icao,
        day=day,
        arrivals=items,
        returned=len(items),
        limit=limit,
        truncated=len(rows) > limit,
        provenance=provenance(
            generated_at, {"touchdown": "touchdown-v1", "asma": "asma-transit-v1"}
        ),
    )


def runway_from_row(row: Row) -> RunwayGeometry:
    return RunwayGeometry(
        physical_ident=str(row["physical_ident"]),
        le_ident=str(row["le_ident"]),
        he_ident=str(row["he_ident"]),
        le_latitude=float(row["le_latitude"]),
        le_longitude=float(row["le_longitude"]),
        he_latitude=float(row["he_latitude"]),
        he_longitude=float(row["he_longitude"]),
        le_heading_deg=float(row["le_heading_deg"]),
        he_heading_deg=float(row["he_heading_deg"]),
        length_m=float(row["length_m"]),
    )


def airport_runways(
    airport_icao: str,
    latitude: float,
    longitude: float,
    rows: list[Row],
    generated_at: datetime,
) -> AirportRunways:
    """Runway geometry, with honest provenance.

    The source is overridden to the reference snapshot. Every other endpoint in
    this API really is reading ClickHouse; this one is not, and the difference
    is visible in the response rather than only in a docstring.
    """
    return AirportRunways(
        airport_icao=airport_icao,
        latitude=latitude,
        longitude=longitude,
        runways=[runway_from_row(r) for r in rows],
        provenance=Provenance(
            source=REFERENCE_SOURCE,
            method_versions={"reference": "ourairports"},
            generated_at=generated_at,
        ),
    )


def search_results(query: str, hits: list[SearchHit]) -> SearchResults:
    return SearchResults(query=query, hits=hits)
