"""Response models for the read API.

Two rules run through every model here, and both are load-bearing rather than
stylistic.

ABSENCE IS NULL, NEVER ZERO. Every optional quantity is `| None`, and nothing
in the shaping layer coalesces. A visibility of 0 m means fog; a missing
visibility means no observation was matched. An additional-ASMA time of 0 s
means an arrival exactly at its reference; a missing one means no transit could
be computed. Collapsing either pair would turn a gap in the data into a
confident operational claim, which is the failure mode this whole project is
built to avoid.

PROVENANCE TRAVELS WITH THE NUMBER. Coverage, sample counts and method versions
are part of the response body, not a separate endpoint a client may forget to
call. A figure quoted without its denominator is how a measurement becomes a
rumour.
"""

from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field


class Provenance(BaseModel):
    """How a response was produced, attached to the response itself."""

    # Plain default rather than Field(...): mypy reads a positional Field default
    # as an unannotated call and then demands the argument at every call site.
    #
    # NOT always "clickhouse". Runway geometry is read from the pinned
    # OurAirports snapshot, and a response that inherited this default would
    # make a false traceability claim -- the exact failure this field exists to
    # prevent. Reference responses set it explicitly.
    source: str = "clickhouse"
    """System of record for these values."""
    method_versions: dict[str, str] = Field(
        default_factory=dict, description="Algorithm version per producing stage."
    )
    # Plain default, for the same reason as `source` above: mypy reads a
    # positional Field default as an unannotated call and then demands the
    # argument at every construction site.
    reference_corpus_version: str | None = None
    """Calibration corpus behind any additional-ASMA figure."""
    generated_at: datetime


class WeatherContext(BaseModel):
    """Weather at an interval, or an explicit statement that there was none.

    `matched` is the field to read first. When it is false every other field is
    null: no report existed at or before the interval within the staleness
    bound, and the alternative -- carrying the join's default values -- once
    produced a METAR age of 1.66 billion seconds.
    """

    matched: bool
    metar_age_s: int | None = None
    visibility_m: int | None = None
    ceiling_ft: int | None = None
    wind_dir_deg: int | None = None
    wind_speed_kt: int | None = None
    wind_gust_kt: int | None = None
    is_cavok: bool | None = None
    significant_wx: str | None = None
    qnh_hpa: float | None = None


class Interval(BaseModel):
    """One airport, one 15-minute window."""

    interval_start: datetime
    arrivals_landed: int

    # Null when no arrival in this interval produced a usable transit. Zero
    # would claim every arrival was exactly at its reference.
    mean_additional_asma_s: float | None = None
    p90_additional_asma_s: float | None = None
    median_transit_s: float | None = None

    n_asma_samples: int
    asma_coverage: float = Field(
        ..., description="Share of landings here that produced a usable transit."
    )
    n_fallback_reference: int = Field(
        ..., description="Arrivals scored against the coarsest reference grouping."
    )
    weather: WeatherContext


class TimelineTotals(BaseModel):
    arrivals_landed: int
    n_asma_samples: int
    asma_coverage: float | None = None
    intervals_present: int
    intervals_without_weather: int


class AirportTimeline(BaseModel):
    airport_icao: str
    day: date
    totals: TimelineTotals
    intervals: list[Interval]
    provenance: Provenance


class AirportState(BaseModel):
    """The most recent interval observed for an airport on a given day.

    Named `state` to match the specification, but it is explicitly the LATEST
    OBSERVED interval rather than "now": the corpus is historical, and calling
    a 2022 interval the current state would be a lie by vocabulary.
    """

    airport_icao: str
    day: date
    latest: Interval | None = None
    totals: TimelineTotals
    provenance: Provenance


class AirportSummary(BaseModel):
    """Identity plus the days a timeline exists for.

    `name` was declared here from the start and never populated -- every airport
    rendered as a bare ICAO code. It is filled now, alongside the city, country
    and IATA code that make an airport recognisable to a human.
    """

    airport_icao: str
    name: str | None = None
    municipality: str | None = None
    iso_country: str | None = None
    iata: str | None = None
    # Regional-indicator characters, not an image: no asset, no request, and it
    # degrades to the two-letter code on fonts without the glyph.
    flag: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    days_available: list[date]


class RunwayGeometry(BaseModel):
    """One physical strip, both thresholds, as published by OurAirports."""

    physical_ident: str
    le_ident: str
    he_ident: str
    le_latitude: float
    le_longitude: float
    he_latitude: float
    he_longitude: float
    le_heading_deg: float
    he_heading_deg: float
    length_m: float


class AirportRunways(BaseModel):
    """Real geometry for the airport-layout diagram.

    NOTE the provenance on this response is NOT ClickHouse -- see `Provenance`.
    The geometry comes from the pinned OurAirports snapshot, and saying
    otherwise would be a false traceability claim in the one place this project
    cannot afford one.
    """

    airport_icao: str
    latitude: float
    longitude: float
    runways: list[RunwayGeometry]
    provenance: Provenance


class ArrivalSummary(BaseModel):
    """One landing, enough to list it and link to its detail page."""

    leg_id: str
    icao24: str
    callsign: str | None = None
    touchdown_time: datetime
    detection_method: str | None = None
    confidence: float | None = None

    # Null means the assigner ABSTAINED -- a result, not missing data. The
    # reason travels with it so a table can say why.
    runway_ident: str | None = None
    runway_physical: str | None = None
    runway_reason: str | None = None

    # Null when the arrival produced no usable transit; `asma_status` says why.
    asma_status: str | None = None
    transit_s: float | None = None
    additional_asma_s: float | None = None
    entry_sector: int | None = None


class ArrivalList(BaseModel):
    airport_icao: str
    day: date
    arrivals: list[ArrivalSummary]
    returned: int
    limit: int
    truncated: bool
    provenance: Provenance


class SearchHit(BaseModel):
    """A resolved search result, carrying the parameters to navigate to it."""

    kind: str
    label: str
    sublabel: str | None = None
    screen: str
    params: dict[str, str]


class SearchResults(BaseModel):
    query: str
    hits: list[SearchHit]


class FlightEvent(BaseModel):
    event_type: str
    event_time: datetime
    latitude: float | None = None
    longitude: float | None = None
    time_uncertainty_s: float | None = None
    detection_method: str | None = None
    confidence: float | None = None

    # Empty string in storage means the assigner ABSTAINED, which is a result,
    # not missing data. It becomes null here with `runway_reason` explaining it.
    runway_ident: str | None = None
    runway_physical: str | None = None
    runway_reason: str | None = None

    entry_sector: int | None = None
    entry_bearing_deg: float | None = None
    bracket_gap_s: float | None = None
    n_inbound_crossings: int | None = None


class AsmaSummary(BaseModel):
    status: str
    transit_s: float | None = None
    additional_asma_s: float | None = None
    reference_s: float | None = None
    reference_sample_n: int | None = None
    reference_grouping: str | None = None
    reference_is_fallback: bool | None = None
    entry_sector: int | None = None


class FlightDetail(BaseModel):
    leg_id: str
    icao24: str
    callsign: str | None = None
    first_seen: datetime
    last_seen: datetime
    n_observations: int
    max_gap_s: int | None = None
    coverage_ratio: float | None = None
    ades_icao: str | None = None
    events: list[FlightEvent]
    asma: AsmaSummary | None = None
    provenance: Provenance


class TrajectoryPoint(BaseModel):
    event_time: datetime
    latitude: float
    longitude: float
    baro_altitude_m: float | None = None
    velocity_ms: float | None = None
    vertical_rate_ms: float | None = None
    on_ground: bool


class Trajectory(BaseModel):
    leg_id: str
    n_points: int
    max_gap_s: int | None = None
    coverage_ratio: float | None = None
    points: list[TrajectoryPoint]
    provenance: Provenance


class ValidationMetric(BaseModel):
    scope: str
    metric: str
    value: float
    n: int
    # Null where the metric is descriptive. Only pre-registered criteria carry
    # a verdict, so a screen cannot render a pass badge on a number that was
    # never a threshold.
    passed: bool | None = None


class ValidationTier(BaseModel):
    tier: str
    day: date
    method_version: str
    computed_at: datetime
    metrics: list[ValidationMetric]
    gate_passed: bool | None = None


class ValidationSummary(BaseModel):
    tiers: list[ValidationTier]
    caveats: list[str]
    provenance: Provenance
