"""Event-detection stage: reconstructed legs -> touchdown events.

The I/O seam. All inference lives in `airops.core.events` / `airops.core.runway`;
this module reads observations, groups them per leg, calls core, and shapes the
result for storage.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import polars as pl

from airops.core.events import METHOD_VERSION, Observation, TouchdownConfig, TouchdownEvent
from airops.core.events import detect_touchdown as _detect
from airops.core.runway import Runway

OBS_FIELDS = (
    "event_time",
    "latitude",
    "longitude",
    "baro_altitude_m",
    "geo_altitude_m",
    "on_ground",
    "on_ground_stable",
    "velocity_ms",
    "true_track_deg",
    "vertical_rate_ms",
)


@dataclass(frozen=True)
class DetectStats:
    legs_considered: int
    legs_skipped_unusable: int
    legs_no_touchdown: int
    events_detected: int
    by_method: dict[str, int]
    by_airport: dict[str, int]
    runway_assigned: int
    runway_abstained: int


def observations_from_frame(df: pl.DataFrame) -> list[Observation]:
    """One leg's rows -> core Observation records.

    Per-leg conversion is a few hundred objects; the columnar/row boundary sits
    here deliberately (ADR-021): vectorise the volume, keep the intelligence
    readable.
    """
    return [Observation(**{f: row[f] for f in OBS_FIELDS}) for row in df.iter_rows(named=True)]


def detect_for_day(
    observations: pl.DataFrame,
    legs: pl.DataFrame,
    runways_by_airport: dict[str, list[Runway]],
    cfg: TouchdownConfig | None = None,
) -> tuple[list[TouchdownEvent], DetectStats]:
    """Run touchdown detection over every candidate arrival leg of a day.

    Candidate legs are those that are usable and reached the ground -- an
    all-airborne overflight cannot contain a touchdown, and skipping them keeps
    the work proportional to arrivals rather than to traffic.

    NOTE: candidacy deliberately does NOT use the Day-2 `ades_icao` association,
    which was computed from distance to the airport reference point. The
    detector establishes the airport itself, from runway geometry.
    """
    cfg = cfg or TouchdownConfig()

    candidates = legs.filter(pl.col("is_usable") & (pl.col("n_on_ground") > 0))
    skipped = legs.height - candidates.height

    # Attach leg boundaries to observations so we can slice per leg without a
    # Python-level scan of the full corpus.
    obs = observations.sort(["icao24", "event_time"])
    events: list[TouchdownEvent] = []
    no_td = 0
    by_method: dict[str, int] = {}
    by_airport: dict[str, int] = {}
    rwy_ok = rwy_abstain = 0

    by_icao: dict[str, pl.DataFrame] = {
        k[0]: v for k, v in obs.partition_by("icao24", as_dict=True).items()
    }

    for leg in candidates.iter_rows(named=True):
        frame = by_icao.get(leg["icao24"])
        if frame is None:
            continue
        window = frame.filter(
            (pl.col("event_time") >= leg["first_seen"]) & (pl.col("event_time") <= leg["last_seen"])
        )
        if window.height < 3:
            continue
        ev = _detect(str(leg["leg_id"]), observations_from_frame(window), runways_by_airport, cfg)
        if ev is None:
            no_td += 1
            continue
        events.append(ev)
        by_method[ev.method] = by_method.get(ev.method, 0) + 1
        by_airport[ev.airport_icao] = by_airport.get(ev.airport_icao, 0) + 1
        if ev.runway and ev.runway.directional_ident:
            rwy_ok += 1
        else:
            rwy_abstain += 1

    stats = DetectStats(
        legs_considered=candidates.height,
        legs_skipped_unusable=skipped,
        legs_no_touchdown=no_td,
        events_detected=len(events),
        by_method=by_method,
        by_airport=by_airport,
        runway_assigned=rwy_ok,
        runway_abstained=rwy_abstain,
    )
    return events, stats


def to_storage_frame(events: list[TouchdownEvent], processed_at: datetime) -> pl.DataFrame:
    """Shape events for the `flight_event` table.

    Runway fields become EMPTY STRING when the assigner abstained. Abstention is
    a real outcome, not missing data: a wrong runway direction corrupts two
    reference-time groups at once, so "unknown" is the correct answer when the
    geometry cannot separate candidates.
    """
    if not events:
        return pl.DataFrame(schema=_STORAGE_SCHEMA)

    rows = []
    for e in events:
        r = e.runway
        rows.append(
            {
                "event_id": str(e.event_id),
                "leg_id": e.leg_id,
                "event_type": "touchdown",
                "airport_icao": e.airport_icao,
                "event_time": e.event_time.replace(tzinfo=None),
                "time_uncertainty_s": float(e.time_uncertainty_s),
                "latitude": e.latitude,
                "longitude": e.longitude,
                "detection_method": e.method,
                "confidence": float(e.confidence),
                "ground_reference_m": e.ground_reference_m,
                "distance_to_runway_m": e.distance_to_runway_m,
                "track_deg": e.track_deg,
                "speed_ms": e.speed_ms,
                "runway_ident": (r.directional_ident or "") if r else "",
                "runway_physical": (r.physical_ident or "") if r else "",
                "runway_centreline_m": r.distance_to_centreline_m if r else None,
                "runway_heading_diff": r.heading_difference_deg if r else None,
                "runway_margin_m": (r.margin if r and r.margin != float("inf") else None),
                "runway_reason": (r.reason if r else "no_assignment"),
                "sig_descent_terminated": bool(e.signals.get("descent_terminated", False)),
                "sig_ground_flag_within_lag": bool(e.signals.get("ground_flag_within_lag", False)),
                "sig_decelerated_after": bool(e.signals.get("decelerated_after", False)),
                "sig_on_runway": bool(e.signals.get("on_runway", False)),
                "method_version": METHOD_VERSION,
                "processed_at": processed_at,
            }
        )
    return pl.DataFrame(rows, schema=_STORAGE_SCHEMA)


# Mixed class/instance values: pl.Datetime("ms") is an instance carrying a
# time unit, while pl.Utf8 etc. are classes. Polars accepts both.
_STORAGE_SCHEMA: dict[str, Any] = {
    "event_id": pl.Utf8,
    "leg_id": pl.Utf8,
    "event_type": pl.Utf8,
    "airport_icao": pl.Utf8,
    "event_time": pl.Datetime("ms"),
    "time_uncertainty_s": pl.Float32,
    "latitude": pl.Float64,
    "longitude": pl.Float64,
    "detection_method": pl.Utf8,
    "confidence": pl.Float32,
    "ground_reference_m": pl.Float32,
    "distance_to_runway_m": pl.Float32,
    "track_deg": pl.Float32,
    "speed_ms": pl.Float32,
    "runway_ident": pl.Utf8,
    "runway_physical": pl.Utf8,
    "runway_centreline_m": pl.Float32,
    "runway_heading_diff": pl.Float32,
    "runway_margin_m": pl.Float32,
    "runway_reason": pl.Utf8,
    "sig_descent_terminated": pl.Boolean,
    "sig_ground_flag_within_lag": pl.Boolean,
    "sig_decelerated_after": pl.Boolean,
    "sig_on_runway": pl.Boolean,
    "method_version": pl.Utf8,
    "processed_at": pl.Datetime("ms"),
}


def utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0, tzinfo=None)


__all__ = [
    "METHOD_VERSION",
    "DetectStats",
    "detect_for_day",
    "observations_from_frame",
    "to_storage_frame",
    "utc_now",
]
