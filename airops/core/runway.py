"""Runway geometry and runway assignment. Pure functions, no I/O.

A physical runway strip has TWO directional ends. OurAirports calls them the
"low end" (`le_*`) and "high end" (`he_*`): at EHAM the strip 18R/36L has its
18R threshold at the north (le) and its 36L threshold at the south (he), and
`le_heading_degT = 183` is the heading you fly when landing ON 18R.

So "which runway did it use" is two questions:

* which physical strip (geometry: how close is the touchdown to the centreline);
* which direction (kinematics: which end's heading matches the aircraft track).

Getting the direction wrong while getting the strip right is a real and distinct
error, and the validation reports it separately rather than counting it correct.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from airops.core.geodesy import EARTH_RADIUS_M, angular_difference_deg, haversine_m


@dataclass(frozen=True)
class Runway:
    """One physical runway strip, with both directional ends."""

    airport_icao: str
    le_ident: str
    he_ident: str
    le_lat: float
    le_lon: float
    he_lat: float
    he_lon: float
    le_heading_deg: float
    he_heading_deg: float
    length_m: float

    @property
    def physical_ident(self) -> str:
        return f"{self.le_ident}/{self.he_ident}"

    def ends(self) -> list[tuple[str, float, float, float]]:
        """(ident, threshold_lat, threshold_lon, landing_heading) for both ends."""
        return [
            (self.le_ident, self.le_lat, self.le_lon, self.le_heading_deg),
            (self.he_ident, self.he_lat, self.he_lon, self.he_heading_deg),
        ]


@dataclass(frozen=True)
class RunwayAssignment:
    """Result of assigning a touchdown point to a runway.

    `directional_ident` is None when the geometry is clear but the direction is
    not -- abstaining is correct there, because a wrong direction corrupts two
    reference-time groups at once (spec 30.4).
    """

    physical_ident: str | None
    directional_ident: str | None
    distance_to_centreline_m: float | None
    heading_difference_deg: float | None
    score: float
    margin: float  # gap to the runner-up; low margin means "genuinely ambiguous"
    reason: str
    alternatives: tuple[tuple[str, float], ...] = ()


def local_xy_m(lat0: float, lon0: float, lat: float, lon: float) -> tuple[float, float]:
    """Project to a local tangent plane in metres, centred on (lat0, lon0).

    Equirectangular projection. Over a runway (a few km) its distortion is far
    below a metre, and it turns spherical geometry into ordinary 2D vector
    algebra -- which is what makes point-to-segment distance tractable and
    readable.
    """
    x = math.radians(lon - lon0) * math.cos(math.radians(lat0)) * EARTH_RADIUS_M
    y = math.radians(lat - lat0) * EARTH_RADIUS_M
    return x, y


def point_to_segment_m(
    lat: float, lon: float, lat_a: float, lon_a: float, lat_b: float, lon_b: float
) -> tuple[float, float]:
    """Distance from a point to the SEGMENT AB, and how far along AB the closest
    point lies (0 = at A, 1 = at B, clamped).

    Segment, not infinite line: a point 5 km beyond the runway end is 5 km away,
    not "on the centreline". That distinction is what stops an aircraft on final
    approach being assigned to the runway it has not reached yet.
    """
    ax, ay = 0.0, 0.0
    bx, by = local_xy_m(lat_a, lon_a, lat_b, lon_b)
    px, py = local_xy_m(lat_a, lon_a, lat, lon)

    abx, aby = bx - ax, by - ay
    ab2 = abx * abx + aby * aby
    if ab2 == 0.0:  # degenerate runway (identical thresholds)
        return math.hypot(px, py), 0.0

    t = (px * abx + py * aby) / ab2
    t_clamped = max(0.0, min(1.0, t))
    cx, cy = ax + t_clamped * abx, ay + t_clamped * aby
    return math.hypot(px - cx, py - cy), t_clamped


def assign_runway(
    lat: float,
    lon: float,
    track_deg: float | None,
    runways: list[Runway],
    max_centreline_m: float = 500.0,
    max_heading_diff_deg: float = 45.0,
    min_margin_m: float = 150.0,
) -> RunwayAssignment:
    """Assign a touchdown point to a directional runway.

    Two stages, deliberately separate:

    1. **Physical strip** -- purely geometric. The strip whose centreline
       segment is closest to the touchdown point. Touchdowns happen ON the
       runway, so the winner is normally tens of metres away and the runner-up
       hundreds; `min_margin_m` makes us abstain when that is not true (closely
       spaced parallels).

    2. **Direction** -- purely kinematic. Of the strip's two ends, the one whose
       landing heading is closest to the aircraft's track. An aircraft landing
       on 18R is travelling ~183 deg; on 36L, ~3 deg. These differ by 180 deg,
       so this is a robust decision whenever a track is available.

    Thresholds:
      * `max_centreline_m = 500` -- generous next to a ~45 m runway width. It is
        a sanity bound, not a discriminator; the margin test does the work.
      * `max_heading_diff_deg = 45` -- a landing aircraft is aligned with the
        runway. Beyond 45 deg it is not landing on that strip.
      * `min_margin_m = 150` -- abstain rather than guess between two parallels
        closer together than this.
    """
    if not runways:
        return RunwayAssignment(None, None, None, None, 0.0, 0.0, "no_runways_for_airport")

    scored: list[tuple[float, float, Runway]] = []
    for rw in runways:
        d, _t = point_to_segment_m(lat, lon, rw.le_lat, rw.le_lon, rw.he_lat, rw.he_lon)
        scored.append((d, _t, rw))
    scored.sort(key=lambda s: s[0])

    best_d, _best_t, best = scored[0]
    runner_up_d = scored[1][0] if len(scored) > 1 else math.inf
    margin = runner_up_d - best_d
    alternatives = tuple((r.physical_ident, round(d, 1)) for d, _t, r in scored[:3])

    if best_d > max_centreline_m:
        return RunwayAssignment(
            None, None, best_d, None, 0.0, margin, "no_runway_within_threshold", alternatives
        )

    if margin < min_margin_m:
        # Geometry cannot separate the candidates. Report the physical strip we
        # think is closest but refuse to name it as decided.
        return RunwayAssignment(
            None, None, best_d, None, 0.0, margin, "ambiguous_parallel_runways", alternatives
        )

    if track_deg is None:
        return RunwayAssignment(
            best.physical_ident,
            None,
            best_d,
            None,
            0.5,
            margin,
            "no_track_for_direction",
            alternatives,
        )

    ends = best.ends()
    diffs = [(angular_difference_deg(track_deg, hdg), ident) for ident, _la, _lo, hdg in ends]
    diffs.sort()
    best_diff, best_ident = diffs[0]

    if best_diff > max_heading_diff_deg:
        return RunwayAssignment(
            best.physical_ident,
            None,
            best_d,
            best_diff,
            0.5,
            margin,
            "track_not_aligned_with_either_end",
            alternatives,
        )

    # Score: 1.0 at the centreline with perfect alignment, decaying with both.
    score = math.exp(-best_d / 200.0) * math.cos(math.radians(best_diff))
    return RunwayAssignment(
        best.physical_ident, best_ident, best_d, best_diff, score, margin, "ok", alternatives
    )


def nearest_runway_distance_m(lat: float, lon: float, runways: list[Runway]) -> float:
    """Distance to the closest runway centreline segment, over all runways."""
    if not runways:
        return math.inf
    return min(
        point_to_segment_m(lat, lon, r.le_lat, r.le_lon, r.he_lat, r.he_lon)[0] for r in runways
    )


def airport_of_nearest_runway(
    lat: float, lon: float, runways: list[Runway], max_distance_m: float = 3_000.0
) -> tuple[str | None, float]:
    """Which airport's runway is nearest to this point.

    This REPLACES association by distance to the airport reference point, and
    the difference is not cosmetic. EHAM's Polderbaan (18R/36L) threshold sits
    6,975 m from the Schiphol ARP while every other EHAM runway is within
    3,070 m. A 5 km ARP radius therefore silently discards most Polderbaan
    arrivals, and an 8 km radius "fixes" it only by accident.

    Distance to the runway itself has no such airport-specific behaviour: a
    landing aircraft is within tens of metres of a runway at every airport, so
    one threshold works everywhere without tuning.
    """
    best_icao, best_d = None, math.inf
    for r in runways:
        d, _t = point_to_segment_m(lat, lon, r.le_lat, r.le_lon, r.he_lat, r.he_lon)
        if d < best_d:
            best_icao, best_d = r.airport_icao, d
    if best_d > max_distance_m:
        return None, best_d
    return best_icao, best_d


def runway_reference_distance_check(
    runways: list[Runway], arp_lat: float, arp_lon: float
) -> dict[str, float]:
    """Diagnostic: distance from an airport reference point to each runway
    threshold. Used to document why ARP-radius association is unsound."""
    out: dict[str, float] = {}
    for r in runways:
        for ident, la, lo, _h in r.ends():
            out[ident] = haversine_m(arp_lat, arp_lon, la, lo)
    return out
