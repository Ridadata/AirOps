"""AirOps read API.

READ-ONLY, and mechanically so: an import contract forbids this package from
importing `airops.pipelines`, `airops.adapters` or `airops.cli`, which are the
only modules that write. An API that cannot reach a write path cannot corrupt
the record it serves, and the guarantee survives refactoring because the build
enforces it rather than a comment.

ClickHouse remains the source of truth. Nothing is computed here that the
pipeline has not already computed and stored -- the handlers select, and
`shaping` converts rows to responses. That is why the interesting behaviour is
testable without a database: the shaping layer is pure.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from airops.storage import clickhouse as ch
from services.api import shaping
from services.api.models import (
    AirportState,
    AirportSummary,
    AirportTimeline,
    FlightDetail,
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
    result = _client().query(sql)
    return [dict(zip(result.column_names, row, strict=True)) for row in result.result_rows]


def _now() -> datetime:
    return datetime.now(UTC)


def _known_airports() -> list[str]:
    from airops.reference.runways import configured_airports

    return configured_airports()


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


@app.get("/v1/airports", response_model=list[AirportSummary])
def list_airports() -> list[AirportSummary]:
    """Configured airports and the days for which a timeline exists."""
    rows = _rows(
        "SELECT airport_icao, groupArray(DISTINCT toDate(interval_start)) AS days "
        "FROM airport_interval_15m GROUP BY airport_icao ORDER BY airport_icao"
    )
    available = {str(r["airport_icao"]): sorted(r["days"]) for r in rows}
    return [
        AirportSummary(airport_icao=code, days_available=available.get(code, []))
        for code in _known_airports()
    ]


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
    # LATEST measurement per metric. The table is insert-only on purpose -- a
    # result is a measurement taken at a point in time and overwriting it would
    # erase what was claimed and when -- so re-running validation legitimately
    # leaves several rows per metric. Serving all of them would show a metric
    # twice with different verdicts, which is exactly what happened when a
    # mislabelled gate was corrected.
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
