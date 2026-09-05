"""Event-detection stage: reconstructed legs -> touchdown and ASMA-entry events.

The I/O seam. All inference lives in `airops.core.events` / `airops.core.runway`;
this module reads observations, groups them per leg, calls core, and shapes the
result for storage.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import polars as pl

from airops.core.asma import METHOD_VERSION as ASMA_METHOD_VERSION
from airops.core.asma import AsmaConfig, AsmaEntry
from airops.core.asma import detect_asma_entry as _detect_asma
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
    asma_detected: int = 0
    asma_by_reason: dict[str, int] = field(default_factory=dict)
    asma_wide_bracket: int = 0
    asma_re_entered: int = 0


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
    airport_positions: dict[str, tuple[float, float, float]] | None = None,
    cfg: TouchdownConfig | None = None,
    asma_cfg: AsmaConfig | None = None,
) -> tuple[list[TouchdownEvent], list[AsmaEntry], DetectStats]:
    """Run touchdown detection over every candidate arrival leg of a day.

    Candidate legs are those that are usable and reached the ground -- an
    all-airborne overflight cannot contain a touchdown, and skipping them keeps
    the work proportional to arrivals rather than to traffic.

    NOTE: candidacy deliberately does NOT use the Day-2 `ades_icao` association,
    which was computed from distance to the airport reference point. The
    detector establishes the airport itself, from runway geometry.
    """
    cfg = cfg or TouchdownConfig()
    asma_cfg = asma_cfg or AsmaConfig()
    airport_positions = airport_positions or {}

    candidates = legs.filter(pl.col("is_usable") & (pl.col("n_on_ground") > 0))
    skipped = legs.height - candidates.height

    # Attach leg boundaries to observations so we can slice per leg without a
    # Python-level scan of the full corpus.
    obs = observations.sort(["icao24", "event_time"])
    events: list[TouchdownEvent] = []
    asma_entries: list[AsmaEntry] = []
    asma_reasons: dict[str, int] = {}
    asma_wide = asma_reentered = 0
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

        # ASMA entry runs in the SAME pass, over the SAME observation window.
        # It depends on the touchdown for both the arrival airport and the
        # cutoff time, so a second pass would have to redo the slicing and would
        # be a second place for the two to disagree.
        position = airport_positions.get(ev.airport_icao)
        if position is None:
            asma_reasons["no_airport_position"] = asma_reasons.get("no_airport_position", 0) + 1
            continue
        entry, reason = _detect_asma(
            str(leg["leg_id"]),
            observations_from_frame(window),
            ev.airport_icao,
            position[0],
            position[1],
            ev.event_time,
            asma_cfg,
        )
        asma_reasons[reason] = asma_reasons.get(reason, 0) + 1
        if entry is not None:
            asma_entries.append(entry)
            asma_wide += int(entry.bracket_is_wide(asma_cfg))
            asma_reentered += int(entry.re_entered)

    stats = DetectStats(
        legs_considered=candidates.height,
        legs_skipped_unusable=skipped,
        legs_no_touchdown=no_td,
        events_detected=len(events),
        by_method=by_method,
        by_airport=by_airport,
        runway_assigned=rwy_ok,
        runway_abstained=rwy_abstain,
        asma_detected=len(asma_entries),
        asma_by_reason=asma_reasons,
        asma_wide_bracket=asma_wide,
        asma_re_entered=asma_reentered,
    )
    return events, asma_entries, stats


def to_storage_frame(
    events: list[TouchdownEvent],
    processed_at: datetime,
    asma_entries: list[AsmaEntry] | None = None,
) -> pl.DataFrame:
    """Shape both event types for the `flight_event` table.

    One frame, one table, discriminated by `event_type`. Touchdown rows carry
    NULL in the ASMA columns and ASMA rows carry NULL in the runway columns,
    which is what makes pairing an entry with its landing a self-join on leg_id
    rather than a second table to keep in step.

    Runway fields become EMPTY STRING when the assigner abstained. Abstention is
    a real outcome, not missing data: a wrong runway direction corrupts two
    reference-time groups at once, so "unknown" is the correct answer when the
    geometry cannot separate candidates.
    """
    asma_entries = asma_entries or []
    if not events and not asma_entries:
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
                "entry_bearing_deg": None,
                "entry_sector": None,
                "n_inbound_crossings": None,
                "first_entry_time": None,
                "bracket_gap_s": None,
                "method_version": METHOD_VERSION,
                "processed_at": processed_at,
            }
        )

    for a in asma_entries:
        rows.append(
            {
                "event_id": str(a.event_id),
                "leg_id": a.leg_id,
                "event_type": "asma_entry",
                "airport_icao": a.airport_icao,
                "event_time": a.event_time.replace(tzinfo=None),
                "time_uncertainty_s": float(a.time_uncertainty_s),
                "latitude": a.latitude,
                "longitude": a.longitude,
                "detection_method": "ring_crossing_interpolation",
                "confidence": float(a.confidence),
                # Touchdown-specific columns. NULL here is not missing data: a
                # ring crossing has no runway, no ground reference and no
                # corroborating signals to record.
                "ground_reference_m": None,
                "distance_to_runway_m": None,
                "track_deg": None,
                "speed_ms": None,
                "runway_ident": "",
                "runway_physical": "",
                "runway_centreline_m": None,
                "runway_heading_diff": None,
                "runway_margin_m": None,
                "runway_reason": "not_applicable",
                "sig_descent_terminated": False,
                "sig_ground_flag_within_lag": False,
                "sig_decelerated_after": False,
                "sig_on_runway": False,
                "entry_bearing_deg": float(a.entry_bearing_deg),
                "entry_sector": int(a.entry_sector),
                "n_inbound_crossings": int(a.n_inbound_crossings),
                "first_entry_time": a.first_entry_time.replace(tzinfo=None),
                "bracket_gap_s": float(a.bracket_gap_s),
                "method_version": ASMA_METHOD_VERSION,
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
    "entry_bearing_deg": pl.Float32,
    "entry_sector": pl.UInt8,
    "n_inbound_crossings": pl.UInt16,
    "first_entry_time": pl.Datetime("ms"),
    "bracket_gap_s": pl.Float32,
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
