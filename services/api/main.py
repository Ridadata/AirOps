"""AirOps read API.

READ-ONLY, and mechanically so: an import contract forbids this package from
importing `airops.pipelines`, `airops.adapters` or `airops.cli`, which are the
only modules that write. An API that cannot reach a write path cannot corrupt
the record it serves, and the guarantee survives refactoring because the build
enforces it rather than a comment.

ClickHouse is the source of truth for everything the pipeline produced, and
nothing here recomputes it -- the handlers select, and `shaping` converts rows
to responses. That is why the interesting behaviour is testable without a
database: the shaping layer is pure.

ONE endpoint is not backed by ClickHouse. Runway geometry is read from the
pinned OurAirports reference snapshot, and its response says so in its own
`provenance.source` rather than inheriting the default. A response that claimed
the warehouse for a CSV would be a false traceability claim, which is a worse
defect here than a wrong number.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

from clickhouse_connect.driver.exceptions import ClickHouseError
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from airops.reference.airports import airport_metadata
from airops.storage import clickhouse as ch
from services.api import shaping
from services.api.models import (
    AirportRunways,
    AirportState,
    AirportSummary,
    AirportTimeline,
    ArrivalList,
    FlightDetail,
    SearchHit,
    SearchResults,
    Trajectory,
    ValidationSummary,
)

UI_DIR = Path(__file__).resolve().parents[1] / "ui"

app = FastAPI(
    title="AirOps read API",
    version="1.0.0",
    description=(
        "Read-only access to reconstructed airport arrival performance. "
        "Every response carries its own provenance and coverage; absent "
        "measurements are null, never zero."
    ),
)


def _client() -> Any:
    return ch.connect()


def _rows(sql: str) -> list[dict[str, Any]]:
    """Run a query and return dict rows.

    Parameters are formatted into SQL by the callers using values already
    constrained by FastAPI's own types -- `date` objects and ICAO codes checked
    against the configured set -- so no free text reaches the database.
    """
    try:
        with _client() as client:
            result = client.query(sql)
            return [dict(zip(result.column_names, row, strict=True)) for row in result.result_rows]
    except (ClickHouseError, OSError) as exc:
        raise HTTPException(
            503,
            "Could not read the local warehouse. Check ClickHouse, migrations and the dbt build. "
            "See docs/runbooks/local-replay.md.",
        ) from exc


def _now() -> datetime:
    return datetime.now(UTC)


def _known_airports() -> list[str]:
    """Configured ICAO codes.

    Deliberately still `list[str]`. Tests monkeypatch this with a bare list, so
    widening the return type to carry metadata would break every fixture that
    uses it -- richer identity lives in `airport_metadata()` instead.
    """
    return list(airport_metadata())


def _require_airport(icao: str) -> str:
    """Reject unknown airports rather than returning an empty timeline.

    An empty 200 is indistinguishable from "this airport had no arrivals",
    which is a different and much more interesting statement.
    """
    code = icao.upper()
    if code not in _known_airports():
        raise HTTPException(404, f"unknown airport {code!r}; configured: {_known_airports()}")
    return code


def _corpus_version() -> str | None:
    rows = _rows(
        "SELECT reference_corpus_version AS v FROM arrival_asma FINAL "
        "WHERE reference_corpus_version != '' LIMIT 1"
    )
    return str(rows[0]["v"]) if rows else None


_INTERVAL_COLUMNS = (
    "interval_start, arrivals_landed, n_asma_samples, mean_additional_asma_s, "
    "p90_additional_asma_s, median_transit_s, asma_coverage, n_fallback_reference, "
    "metar_matched, visibility_m, ceiling_ft, wind_dir_deg, wind_speed_kt, "
    "wind_gust_kt, is_cavok, significant_wx, qnh_hpa, metar_age_s"
)


@app.get("/v1/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/v1/ready")
def ready() -> dict[str, str]:
    """Check for a populated airport mart independently of process liveness."""
    if not _rows("SELECT interval_start FROM airport_interval_15m LIMIT 1"):
        raise HTTPException(503, "Empty airport mart. See docs/runbooks/local-replay.md.")
    return {"status": "ready"}


@app.get("/v1/airports", response_model=list[AirportSummary])
def list_airports() -> list[AirportSummary]:
    """Configured airports and the days for which a timeline exists."""
    rows = _rows(
        "SELECT airport_icao, groupArray(DISTINCT toDate(interval_start)) AS days "
        "FROM airport_interval_15m GROUP BY airport_icao ORDER BY airport_icao"
    )
    available = {str(r["airport_icao"]): sorted(r["days"]) for r in rows}
    meta = airport_metadata()
    out: list[AirportSummary] = []
    for code in _known_airports():
        m = meta.get(code)
        out.append(
            AirportSummary(
                airport_icao=code,
                name=m.name if m else None,
                municipality=m.municipality if m else None,
                iso_country=m.iso_country if m else None,
                iata=m.iata if m else None,
                flag=m.flag if m else None,
                latitude=m.latitude if m else None,
                longitude=m.longitude if m else None,
                days_available=available.get(code, []),
            )
        )
    return out


@app.get("/v1/airports/{icao}/intervals", response_model=AirportTimeline)
def airport_intervals(
    icao: str, day: Annotated[date, Query(description="UTC day, YYYY-MM-DD")]
) -> AirportTimeline:
    """The 15-minute operational timeline for one airport-day."""
    code = _require_airport(icao)
    rows = _rows(
        f"SELECT {_INTERVAL_COLUMNS} FROM airport_interval_15m "
        f"WHERE airport_icao = '{code}' AND toDate(interval_start) = '{day}' "
        "ORDER BY interval_start"
    )
    return shaping.timeline(code, day, rows, _now(), _corpus_version())


@app.get("/v1/airports/{icao}/state", response_model=AirportState)
def airport_state(
    icao: str, day: Annotated[date, Query(description="UTC day, YYYY-MM-DD")]
) -> AirportState:
    """The latest OBSERVED interval for an airport-day, plus that day's totals.

    Deliberately not called "current": the corpus is historical, and naming a
    2022 interval the current state would mislead by vocabulary alone.
    """
    code = _require_airport(icao)
    rows = _rows(
        f"SELECT {_INTERVAL_COLUMNS} FROM airport_interval_15m "
        f"WHERE airport_icao = '{code}' AND toDate(interval_start) = '{day}' "
        "ORDER BY interval_start"
    )
    return shaping.airport_state(code, day, rows, _now(), _corpus_version())


@app.get("/v1/flights/{leg_id}", response_model=FlightDetail)
def flight_detail(leg_id: str) -> FlightDetail:
    """One reconstructed leg with its inferred events and ASMA outcome."""
    legs = _rows(
        "SELECT toString(leg_id) AS leg_id, icao24, callsign_mode, first_seen, last_seen, "
        "n_observations, max_gap_s, coverage_ratio, ades_icao FROM flight_leg FINAL "
        f"WHERE toString(leg_id) = '{_leg(leg_id)}'"
    )
    if not legs:
        raise HTTPException(404, f"no such leg {leg_id!r}")

    events = _rows(
        "SELECT event_type, event_time, latitude, longitude, time_uncertainty_s, "
        "detection_method, confidence, runway_ident, runway_physical, runway_reason, "
        "entry_sector, entry_bearing_deg, bracket_gap_s, n_inbound_crossings "
        f"FROM flight_event FINAL WHERE toString(leg_id) = '{_leg(leg_id)}' ORDER BY event_time"
    )
    asma = _rows(
        "SELECT status, transit_s, additional_asma_s, reference_s, reference_sample_n, "
        "reference_grouping, reference_is_fallback, entry_sector FROM arrival_asma FINAL "
        f"WHERE toString(leg_id) = '{_leg(leg_id)}' LIMIT 1"
    )
    return shaping.flight_detail(legs[0], events, asma[0] if asma else None, _now())


@app.get("/v1/flights/{leg_id}/trajectory", response_model=Trajectory)
def flight_trajectory(leg_id: str) -> Trajectory:
    """Observed positions for a leg.

    Positions are returned as observed, with no interpolation across gaps. The
    leg's `max_gap_s` and `coverage_ratio` travel with them so a renderer can
    show a hole as a hole rather than drawing a straight line through it.
    """
    legs = _rows(
        "SELECT toString(leg_id) AS leg_id, icao24, first_seen, last_seen, max_gap_s, "
        f"coverage_ratio FROM flight_leg FINAL WHERE toString(leg_id) = '{_leg(leg_id)}'"
    )
    if not legs:
        raise HTTPException(404, f"no such leg {leg_id!r}")
    leg = legs[0]
    points = _rows(
        "SELECT event_time, latitude, longitude, baro_altitude_m, velocity_ms, "
        "vertical_rate_ms, on_ground FROM obs_state_vector "
        f"WHERE icao24 = '{_ident(str(leg['icao24']))}' "
        f"AND event_time >= '{leg['first_seen']:%Y-%m-%d %H:%M:%S}' "
        f"AND event_time <= '{leg['last_seen']:%Y-%m-%d %H:%M:%S}' ORDER BY event_time"
    )
    return shaping.trajectory(leg, points, _now())


@app.get("/v1/airports/{icao}/arrivals", response_model=ArrivalList)
def airport_arrivals(
    icao: str,
    day: Annotated[date, Query(description="UTC day, YYYY-MM-DD")],
    limit: Annotated[int, Query(ge=1, le=2000, description="Maximum arrivals returned")] = 500,
) -> ArrivalList:
    """Landings at an airport on one day, with their leg ids.

    This is what makes the Airport screen navigable: until now a user had to
    paste a UUID by hand because nothing exposed the link between an airport's
    traffic and the legs that produced it.

    One row per touchdown, INCLUDING landings with no usable transit -- those
    carry `asma_status` explaining why and nulls for the timings, because a
    shortfall between "arrivals" and "arrivals in this list" would invite the
    reader to guess the flattering explanation.
    """
    code = _require_airport(icao)
    rows = _rows(
        "SELECT toString(e.leg_id) AS leg_id, l.icao24 AS icao24, "
        "l.callsign_mode AS callsign, e.event_time AS touchdown_time, "
        "e.detection_method, e.confidence, e.runway_ident, e.runway_physical, "
        "e.runway_reason, a.status AS asma_status, a.transit_s, "
        "a.additional_asma_s, a.entry_sector "
        "FROM flight_event e FINAL "
        "INNER JOIN (SELECT toString(leg_id) AS lid, icao24, callsign_mode "
        "FROM flight_leg FINAL) l ON toString(e.leg_id) = l.lid "
        "LEFT JOIN (SELECT toString(leg_id) AS lid, status, transit_s, "
        "additional_asma_s, entry_sector FROM arrival_asma FINAL) a "
        "ON toString(e.leg_id) = a.lid "
        f"WHERE e.event_type = 'touchdown' AND e.airport_icao = '{code}' "
        f"AND toDate(e.event_time) = '{day}' "
        f"ORDER BY e.event_time LIMIT {int(limit) + 1}"
    )
    return shaping.arrivals(code, day, rows, int(limit), _now())


@app.get("/v1/airports/{icao}/runways", response_model=AirportRunways)
def airport_runways(icao: str) -> AirportRunways:
    """Runway geometry for the airport-layout diagram.

    NOT from ClickHouse. This reads the pinned OurAirports reference snapshot,
    and the response says so in its own provenance rather than inheriting the
    warehouse default.
    """
    from airops.reference.runways import load_runways

    code = _require_airport(icao)
    meta = airport_metadata()[code]
    runways = load_runways([code]).get(code, [])
    rows = [
        {
            "physical_ident": r.physical_ident,
            "le_ident": r.le_ident,
            "he_ident": r.he_ident,
            "le_latitude": r.le_lat,
            "le_longitude": r.le_lon,
            "he_latitude": r.he_lat,
            "he_longitude": r.he_lon,
            "le_heading_deg": r.le_heading_deg,
            "he_heading_deg": r.he_heading_deg,
            "length_m": r.length_m,
        }
        for r in runways
    ]
    return shaping.airport_runways(code, meta.latitude, meta.longitude, rows, _now())


# A search term is free text from a URL, and this API's standing invariant is
# that no free text reaches the database. The pattern below is the gate: it
# admits only what an ICAO code, a callsign or a UUID can contain, so anything
# that survives it is already safe to compare against a column.
_SEARCH_SAFE = re.compile(r"^[A-Za-z0-9-]{1,40}$")


@app.get("/v1/search", response_model=SearchResults)
def search(
    q: Annotated[str, Query(description="Callsign, ICAO code or leg UUID")],
) -> SearchResults:
    """Resolve a term to somewhere worth navigating.

    Deliberately narrow: an airport code, a callsign, or a leg id. It does not
    pretend to be a free-text index over the corpus, because there is no such
    index and offering one would be a promise the data cannot keep.
    """
    term = q.strip()
    if not term or not _SEARCH_SAFE.match(term):
        return shaping.search_results(term, [])

    hits: list[SearchHit] = []
    meta = airport_metadata()
    upper = term.upper()

    for code, m in meta.items():
        if upper in (code, (m.iata or "").upper()) or upper in m.name.upper():
            hits.append(
                SearchHit(
                    kind="airport",
                    label=f"{code} — {m.name}",
                    sublabel=m.municipality,
                    screen="airport",
                    params={"airport": code},
                )
            )

    try:
        leg = _leg(term)
    except HTTPException:
        leg = ""
    if leg:
        rows = _rows(
            "SELECT toString(leg_id) AS leg_id, callsign_mode, icao24 "
            f"FROM flight_leg FINAL WHERE toString(leg_id) = '{leg}' LIMIT 1"
        )
        for r in rows:
            hits.append(
                SearchHit(
                    kind="flight",
                    label=str(r["callsign_mode"] or r["icao24"]),
                    sublabel=str(r["leg_id"]),
                    screen="flight",
                    params={"leg_id": str(r["leg_id"])},
                )
            )

    # Callsign lookup. The term is already constrained to the safe alphabet.
    rows = _rows(
        "SELECT toString(e.leg_id) AS leg_id, l.callsign_mode AS callsign, "
        "e.airport_icao, e.event_time FROM flight_event e FINAL "
        "INNER JOIN (SELECT toString(leg_id) AS lid, callsign_mode FROM flight_leg FINAL) l "
        "ON toString(e.leg_id) = l.lid "
        f"WHERE e.event_type = 'touchdown' AND upper(l.callsign_mode) LIKE '{upper}%' "
        "ORDER BY e.event_time LIMIT 8"
    )
    for r in rows:
        when = str(r["event_time"])[:16].replace("T", " ")
        hits.append(
            SearchHit(
                kind="flight",
                label=str(r["callsign"]),
                sublabel=f"{r['airport_icao']} · {when}",
                screen="flight",
                params={"leg_id": str(r["leg_id"])},
            )
        )
    return shaping.search_results(term, hits[:12])


@app.get("/v1/validation/summary", response_model=ValidationSummary)
def validation_summary(
    day: Annotated[date | None, Query(description="Restrict to one UTC day")] = None,
) -> ValidationSummary:
    """Stored Tier A and Tier B1 results, with their caveats attached.

    These are read, not recomputed. A handler that reran the comparison against
    OPDI parquet would be slow, non-deterministic under load, and would report
    a different thing from the measurement that was published.
    """
    where = f" WHERE day = '{day}'" if day else ""
    # LATEST ROW per metric, via LIMIT BY rather than argMax.
    #
    # The table is insert-only on purpose -- a result is a measurement taken at
    # a point in time, and overwriting it would erase what was claimed and when
    # -- so re-running validation legitimately leaves several rows per metric.
    #
    # argMax was the obvious tool and is the WRONG one here: it skips NULLs, so
    # a metric whose verdict was corrected TO null kept its old non-null verdict
    # forever. That is precisely what happened when a descriptive metric stopped
    # carrying a gate: the screen went on showing a median of 0.983 labelled
    # "fail". LIMIT BY takes the whole latest row, nulls included.
    rows = _rows(
        "SELECT tier, day, scope, metric, value, n, passed, method_version, computed_at FROM ("
        "SELECT tier, day, scope, metric, value, n, passed, method_version, computed_at "
        f"FROM validation_result{where} "
        "ORDER BY tier, day, scope, metric, computed_at DESC "
        "LIMIT 1 BY tier, day, scope, metric"
        ") ORDER BY tier, day, scope, metric"
    )
    return shaping.validation_summary(rows, _now())


def _leg(value: str) -> str:
    """A leg id is a UUID. Anything else is rejected before it reaches SQL."""
    import uuid

    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(400, "leg_id must be a UUID") from None


def _ident(value: str) -> str:
    """ICAO24 addresses are hex. Same reasoning as above."""
    cleaned = "".join(c for c in value.lower() if c in "0123456789abcdef")
    if not cleaned:
        raise HTTPException(400, "invalid icao24")
    return cleaned


# The UI is static files served by the same process: three screens over this
# API, with no build step and no second thing to deploy.
if UI_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(UI_DIR), html=True), name="ui")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(UI_DIR / "index.html")
