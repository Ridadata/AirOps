"""Operational event inference: touchdown. Pure functions, no I/O.

WHY THIS DOES NOT TRUST `on_ground`
-----------------------------------
Measured on a real EHAM arrival (aircraft 485874, KLM34Z, 2022-06-27):

    05:04:59   baro   7.6 m   vr -3.9 m/s   gs 66.9 m/s   on_ground=false
    05:05:09   baro -15.2 m   vr -0.3 m/s   gs 64.4 m/s   on_ground=false   <- on the runway
    05:05:19   baro -15.2 m   vr  0.0 m/s   gs 49.5 m/s   on_ground=false   <- braking
    05:05:29   baro  -7.6 m   vr  0.3 m/s   gs 31.9 m/s   on_ground=false
    05:05:39   baro   null                  gs 26.0 m/s   on_ground=TRUE    <- flag finally set

The aircraft is clearly on the runway from 05:05:09 (altitude flat, decelerating
hard) but `on_ground` does not become true until 05:05:39 -- **about 30 seconds
late**. Taking the first `on_ground=true` as touchdown would bias every event
roughly half a minute late, which is the entire size of our accuracy target.

So touchdown is inferred from **descent termination**: the moment the aircraft
stops descending, at low altitude, over a runway. `on_ground` is used only as
corroboration and as an upper bound.

WHY THE GROUND REFERENCE IS ESTIMATED PER LEG
---------------------------------------------
`baro_altitude_m` is pressure altitude at 1013.25 hPa, not height above the
field, so on a day with QNH 1012 the aircraft reads about -10 m while sitting on
a runway at -3 m elevation. Correcting it properly needs the local QNH, which we
do not yet ingest (METAR is Day 3+ work).

Instead the ground level is estimated from the aircraft's own final samples: the
altitude at which its descent flattens out. That is self-calibrating, needs no
external data, and automatically absorbs the QNH offset. Note we cannot read it
off the on-ground samples, because **altitude goes null once `on_ground` is
true** (63 of 67 ground samples null in the leg above).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from airops.core.runway import Runway, RunwayAssignment, assign_runway, nearest_runway_distance_m

EVENT_NAMESPACE = uuid.UUID("1b4e28ba-2fa1-11d2-883f-0016d3cca427")
METHOD_VERSION = "touchdown-v1"


@dataclass(frozen=True)
class TouchdownConfig:
    """Thresholds, each with a physical justification rather than a fitted value."""

    # A touchdown happens ON a runway. 1000 m is generous next to a 45 m wide
    # strip -- it tolerates position error and lets the runway-assignment margin
    # test, not this bound, decide between candidates.
    max_runway_distance_m: float = 1_000.0

    # Descending faster than this counts as "still descending". A landing
    # approach descends at roughly 3-5 m/s; ordinary level-flight noise is well
    # under 1 m/s.
    descent_rate_ms: float = 1.0

    # Within this of the estimated ground level, the aircraft counts as being AT
    # the surface. 5 m is about half the 25 ft quantisation of barometric
    # altitude reporting, so it is tight enough to locate the crossing without
    # being defeated by rounding.
    surface_tolerance_m: float = 5.0

    # Samples used to estimate the apparent ground level must be this slow --
    # excludes anything still flying fast at low altitude (a go-around).
    max_ground_ref_speed_ms: float = 120.0

    # `on_ground` may legitimately lag touchdown by this much before we stop
    # treating it as corroboration of the SAME event. Measured lag above: ~30 s.
    ground_flag_lag_s: float = 90.0

    # Below this the aircraft has clearly decelerated onto the runway.
    rollout_speed_ms: float = 60.0

    # Ground-reference candidates must be within this of the LOWEST altitude
    # observed in the window. The flare and rollout happen within ~100 ft of the
    # surface, so 300 m is generous; its job is to exclude physically impossible
    # samples (10 km altitude at taxi speed) that are otherwise "level and slow".
    ground_band_above_floor_m: float = 300.0

    min_confidence: float = 0.0  # nothing is dropped; confidence is reported


@dataclass(frozen=True)
class Observation:
    """One sample, as the detector sees it. A plain record rather than a
    DataFrame row: per-leg reasoning runs over hundreds of points, where clear
    code matters more than vectorisation (ADR-021's second half)."""

    event_time: datetime
    latitude: float
    longitude: float
    baro_altitude_m: float | None
    geo_altitude_m: float | None
    on_ground: bool
    on_ground_stable: bool
    velocity_ms: float | None
    true_track_deg: float | None
    vertical_rate_ms: float | None


@dataclass
class TouchdownEvent:
    """An inferred touchdown. Every field a reviewer needs to challenge it."""

    leg_id: str
    airport_icao: str
    event_time: datetime
    latitude: float
    longitude: float
    time_uncertainty_s: float
    method: str
    confidence: float
    ground_reference_m: float | None
    distance_to_runway_m: float | None
    track_deg: float | None
    speed_ms: float | None
    runway: RunwayAssignment | None = None
    signals: dict[str, bool] = field(default_factory=dict)
    trace: list[str] = field(default_factory=list)

    @property
    def event_id(self) -> uuid.UUID:
        """Deterministic: the same leg and method always yield the same id."""
        return uuid.uuid5(EVENT_NAMESPACE, f"{self.leg_id}:touchdown:{METHOD_VERSION}")


def _interp(t0: datetime, v0: float, t1: datetime, v1: float, target: float) -> datetime:
    """Time at which a linear ramp from v0 to v1 crosses `target`, clamped."""
    if v1 == v0:
        return t1
    frac = (target - v0) / (v1 - v0)
    frac = max(0.0, min(1.0, frac))
    return t0 + (t1 - t0) * frac


def near_runway_runs(
    obs: list[Observation], runways_by_airport: dict[str, list[Runway]], max_distance_m: float
) -> list[tuple[int, int, str]]:
    """Contiguous runs of observations that are close to some airport's runways.

    Returns (start_index, end_index_exclusive, airport_icao).

    This replaces "nearest runway anywhere in the leg", which was wrong in a way
    that only real data exposed: a leg reconstructed as EDDL -> EHAM begins with
    the aircraft sitting ON the EDDL runway, so the global minimum distance
    (0.4 m) selected the DEPARTURE airport and every subsequent geometric test
    was then run against runways 185 km from the actual landing.
    """
    runs: list[tuple[int, int, str]] = []
    cur_start, cur_airport = None, None
    for i, o in enumerate(obs):
        icao, dist = None, float("inf")
        for a, rws in runways_by_airport.items():
            d = nearest_runway_distance_m(o.latitude, o.longitude, rws)
            if d < dist:
                icao, dist = a, d
        hit = icao if dist <= max_distance_m else None
        if hit != cur_airport:
            if cur_airport is not None and cur_start is not None:
                runs.append((cur_start, i, cur_airport))
            cur_start, cur_airport = (i, hit) if hit else (None, None)
    if cur_airport is not None and cur_start is not None:
        runs.append((cur_start, len(obs), cur_airport))
    return runs


def estimate_ground_reference_m(
    obs: list[Observation], cfg: TouchdownConfig
) -> tuple[float | None, str]:
    """The barometric altitude corresponding to the runway surface, for THIS leg
    at THIS airport on THIS day.

    Taken as the minimum altitude among slow, non-descending, still-airborne
    samples: the altitude at which the descent flattened out. Self-calibrating,
    so it absorbs the QNH offset without needing METAR.

    MUST be called on observations from ONE airport's vicinity. Field elevations
    differ (EHAM is -3 m, EDDL +45 m), so a reference estimated across a
    multi-airport leg would be wrong at both ends.
    """
    altitudes = [o.baro_altitude_m for o in obs if o.baro_altitude_m is not None]
    if not altitudes:
        return None, "no_altitude_samples"
    floor = min(altitudes)

    candidates = [
        o.baro_altitude_m
        for o in obs
        if o.baro_altitude_m is not None
        and o.vertical_rate_ms is not None
        and abs(o.vertical_rate_ms) < cfg.descent_rate_ms
        and (o.velocity_ms is None or o.velocity_ms < cfg.max_ground_ref_speed_ms)
        # The surface must be NEAR THE LOWEST altitude actually observed. Without
        # this bound the estimator accepted corrupt samples reporting 10,370 m
        # at 72 m/s -- physically impossible, but "level" and "slow", so they
        # qualified and became the ground reference for 137 events (10%). Those
        # legs then failed the descent-termination test and silently fell back
        # to the less accurate ground-flag method.
        and o.baro_altitude_m <= floor + cfg.ground_band_above_floor_m
    ]
    if not candidates:
        return None, "no_level_low_speed_samples"
    return min(candidates), "levelled_off_minimum"


def detect_touchdown(
    leg_id: str,
    obs: list[Observation],
    runways_by_airport: dict[str, list[Runway]],
    cfg: TouchdownConfig | None = None,
) -> TouchdownEvent | None:
    """Infer the touchdown for one arrival leg, or None.

    Deterministic: same input, same output, no randomness, no clock reads.
    """
    cfg = cfg or TouchdownConfig()
    trace: list[str] = []

    if len(obs) < 3:
        return None
    obs = sorted(obs, key=lambda o: o.event_time)

    # 1. Find where this leg is near a runway. For an arrival the relevant run is
    #    the LAST one -- an earlier run is the departure airport (see
    #    near_runway_runs for the bug that motivated this).
    runs = near_runway_runs(obs, runways_by_airport, cfg.max_runway_distance_m)
    if not runs:
        return None
    run_start, run_end, best_airport = runs[-1]
    runways = runways_by_airport[best_airport]
    trace.append(f"airport={best_airport} from last near-runway run obs[{run_start}:{run_end}]")

    # 2. Ground level, estimated from THIS airport's vicinity only. Widened a
    #    little before the run so the levelling-off samples are included even if
    #    they occur just outside the runway proximity band.
    window = obs[max(0, run_start - 30) : run_end]
    ground_ref, ref_method = estimate_ground_reference_m(window, cfg)
    trace.append(f"ground_reference={ground_ref} ({ref_method})")

    # 3. Descent termination: the last sample still descending whose successor
    #    has settled at the ground reference. That bracket contains touchdown.
    idx: int | None = None
    method = ""
    search_lo = max(0, run_start - 30)
    if ground_ref is not None:
        for i in range(search_lo, min(run_end, len(obs) - 1)):
            a, b = obs[i], obs[i + 1]
            if a.baro_altitude_m is None or a.vertical_rate_ms is None:
                continue
            descending = a.vertical_rate_ms <= -cfg.descent_rate_ms
            # The bracket must STRADDLE the surface: still above it at `a`, at or
            # below it at `b`. An earlier version accepted any pair whose second
            # sample was merely "within 30 m of the ground", which fired while
            # the aircraft was still 23 m up and then clamped the interpolation
            # to the bracket edge -- detecting touchdown ~6 s early.
            above_ground = a.baro_altitude_m > ground_ref + cfg.surface_tolerance_m
            settled_next = (
                b.baro_altitude_m is not None
                and b.baro_altitude_m <= ground_ref + cfg.surface_tolerance_m
            )
            near = (
                nearest_runway_distance_m(b.latitude, b.longitude, runways)
                <= cfg.max_runway_distance_m
            )
            if descending and above_ground and settled_next and near:
                idx, method = i, "descent_termination"
                break

    # 4. Fallback: the debounced ground-flag transition. Documented to run LATE
    #    (~30 s on the measured leg), so confidence is reduced accordingly.
    if idx is None:
        for i in range(max(1, search_lo), min(run_end, len(obs))):
            became_ground = obs[i].on_ground_stable and not obs[i - 1].on_ground_stable
            on_rwy = (
                nearest_runway_distance_m(obs[i].latitude, obs[i].longitude, runways)
                <= cfg.max_runway_distance_m
            )
            if became_ground and on_rwy:
                idx, method = i - 1, "ground_flag_transition"
                break
    if idx is None:
        return None
    trace.append(f"bracket=[{idx}, {idx + 1}] method={method}")

    a, b = obs[idx], obs[idx + 1]

    # 5. Refine the instant within the bracket.
    if (
        method == "descent_termination"
        and ground_ref is not None
        and a.baro_altitude_m is not None
        and a.vertical_rate_ms is not None
        and a.vertical_rate_ms < 0
    ):
        # Project the aircraft's OWN descent rate forward to the surface:
        #     t = t_a + (altitude_above_surface) / |descent rate|
        # Preferred over interpolating between the two altitudes, because the
        # second sample is typically already ON the surface (it is what defined
        # the ground reference), so interpolation degenerates to "return b" and
        # reports touchdown up to a full sample interval late.
        height = a.baro_altitude_m - ground_ref
        seconds = height / abs(a.vertical_rate_ms)
        t_td = a.event_time + timedelta(seconds=seconds)
        # Never leave the bracket: the descent rate is instantaneous and may not
        # hold all the way down.
        t_td = max(a.event_time, min(b.event_time, t_td))
        refine = "descent_rate_projection"
    elif (
        method == "descent_termination"
        and ground_ref is not None
        and a.baro_altitude_m is not None
        and b.baro_altitude_m is not None
    ):
        t_td = _interp(a.event_time, a.baro_altitude_m, b.event_time, b.baro_altitude_m, ground_ref)
        refine = "altitude_interpolation"
    else:
        t_td = a.event_time + (b.event_time - a.event_time) / 2
        refine = "bracket_midpoint"
    trace.append(f"refinement={refine}")

    span = (b.event_time - a.event_time).total_seconds()
    frac = (t_td - a.event_time).total_seconds() / span if span else 0.0
    lat = a.latitude + (b.latitude - a.latitude) * frac
    lon = a.longitude + (b.longitude - a.longitude) * frac
    track = a.true_track_deg if a.true_track_deg is not None else b.true_track_deg
    speed = a.velocity_ms if a.velocity_ms is not None else b.velocity_ms

    # 6. Corroboration. Reported, not used to veto -- a reviewer can see which
    #    independent signals agreed.
    ground_flag_soon = any(
        o.on_ground_stable and 0 <= (o.event_time - t_td).total_seconds() <= cfg.ground_flag_lag_s
        for o in obs
    )
    decelerates = any(
        o.velocity_ms is not None and o.velocity_ms < cfg.rollout_speed_ms and o.event_time > t_td
        for o in obs
    )
    d_rwy = nearest_runway_distance_m(lat, lon, runways)
    signals = {
        "descent_terminated": method == "descent_termination",
        "ground_flag_within_lag": ground_flag_soon,
        "decelerated_after": decelerates,
        "on_runway": d_rwy <= cfg.max_runway_distance_m,
    }
    trace.append(f"signals={signals}")

    # 7. Confidence: sampling resolution, geometry, and how many signals agreed.
    sampling = max(0.0, 1.0 - (span / 2.0) / 60.0)
    geometry = max(0.0, 1.0 - d_rwy / cfg.max_runway_distance_m)
    corroboration = sum(signals.values()) / len(signals)
    confidence = round(0.4 * sampling + 0.3 * geometry + 0.3 * corroboration, 4)

    ev = TouchdownEvent(
        leg_id=leg_id,
        airport_icao=best_airport,
        event_time=t_td,
        latitude=lat,
        longitude=lon,
        time_uncertainty_s=span / 2.0,
        method=method,
        confidence=confidence,
        ground_reference_m=ground_ref,
        distance_to_runway_m=d_rwy,
        track_deg=track,
        speed_ms=speed,
        signals=signals,
        trace=trace,
    )
    ev.runway = assign_runway(lat, lon, track, runways)
    ev.trace.append(f"runway={ev.runway.directional_ident} reason={ev.runway.reason}")
    return ev
