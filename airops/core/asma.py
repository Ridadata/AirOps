"""ASMA 40 NM ring entry.

The Arrival Sequencing and Metering Area is a cylinder of 40 NM radius around
the aerodrome reference point, of unlimited height. Entry into it starts the
clock that additional ASMA time is measured against, so this event is one half
of every transit time the product publishes -- the other half is touchdown.

Two things about this module are worth stating before reading the code.

FIRST: unlike touchdown, THIS EVENT HAS NO EXTERNAL JUDGE. OPDI v002 carries no
distance-ring event (ADR-026), so where touchdown could be scored against 1,232
independently-derived events, the 40 NM crossing cannot be scored at all. What
can be checked is internal: that a crossing is bracketed by one sample outside
and one inside, that the interpolation lands on the ring, and that the geometry
is reproducible. That is verification, not validation, and the difference is
not cosmetic -- every published additional-ASMA figure inherits an unmeasured
error from this end of the transit.

SECOND: the ring is measured from the aerodrome reference point, not from the
runway. That is the opposite of ADR-027, which moved AIRPORT ASSOCIATION off
the reference point and onto runway geometry, and the two are not in conflict.
Association asks "which airport is this aircraft at", where the reference point
was simply the wrong landmark -- one airport's threshold sits 6,975 m from it.
The ASMA cylinder is DEFINED around the reference point by the published metric
being reimplemented here, so using anything else would measure a different
quantity and call it by EUROCONTROL's name.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from airops.core.events import EVENT_NAMESPACE, Observation
from airops.core.geodesy import ASMA_RADIUS_M, bearing_deg, haversine_m

METHOD_VERSION = "asma-entry-v1"

SECTOR_WIDTH_DEG = 45.0
N_SECTORS = 8


@dataclass(frozen=True)
class AsmaConfig:
    radius_m: float = ASMA_RADIUS_M

    # Beyond this the two samples bracketing the ring are too far apart for a
    # straight line between them to mean anything. The crossing is still
    # emitted -- dropping it would bias the population toward well-covered
    # aircraft -- but it is flagged and its confidence collapses, so a consumer
    # can exclude it and say how many it excluded.
    max_bracket_gap_s: float = 300.0


@dataclass(frozen=True)
class RingCrossing:
    """One transition across the ring, in either direction."""

    event_time: datetime
    latitude: float
    longitude: float
    distance_before_m: float
    distance_after_m: float
    bracket_gap_s: float
    inbound: bool


@dataclass
class AsmaEntry:
    leg_id: str
    airport_icao: str
    event_time: datetime
    latitude: float
    longitude: float
    entry_bearing_deg: float
    entry_sector: int
    time_uncertainty_s: float
    confidence: float

    # Kept so the methodology choice below is measurable rather than asserted.
    n_inbound_crossings: int
    first_entry_time: datetime
    trace: list[str] = field(default_factory=list)

    @property
    def event_id(self) -> uuid.UUID:
        """Deterministic: same leg, same method, same id -- so re-running the
        pipeline replaces rows instead of duplicating them."""
        return uuid.uuid5(EVENT_NAMESPACE, f"{self.leg_id}:asma_entry:{METHOD_VERSION}")

    @property
    def re_entered(self) -> bool:
        return self.n_inbound_crossings > 1


def entry_sector(bearing_from_airport_deg: float) -> int:
    """Bearing from the airport out to the entry point, in 45-degree octants.

    Sector 0 spans [0, 45) degrees, sector 1 spans [45, 90), and so on. No
    offset, no centring on north: the boundaries are where an arithmetic reader
    would expect them, because the sectors are a grouping key for reference
    times and any cleverness here has to be undone by everyone downstream.

    This is a documented deviation. EUROCONTROL uses airport-specific entry
    sectors aligned to actual arrival routes; those definitions are not public,
    so regular octants stand in for them and the substitution is declared
    wherever an additional-ASMA figure is published.
    """
    return int(bearing_from_airport_deg % 360.0 // SECTOR_WIDTH_DEG)


def ring_crossings(
    obs: list[Observation],
    airport_lat: float,
    airport_lon: float,
    cfg: AsmaConfig | None = None,
) -> list[RingCrossing]:
    """Every transition across the ring, inbound and outbound, in time order.

    Both directions are returned because an aircraft vectored or held outside
    the ring can leave and re-enter, and the number of times it did so is the
    evidence for which crossing the transit should be measured from.
    """
    cfg = cfg or AsmaConfig()
    if len(obs) < 2:
        return []

    ordered = sorted(obs, key=lambda o: o.event_time)
    dist = [haversine_m(airport_lat, airport_lon, o.latitude, o.longitude) for o in ordered]

    out: list[RingCrossing] = []
    for i in range(len(ordered) - 1):
        d0, d1 = dist[i], dist[i + 1]
        inbound = d0 > cfg.radius_m >= d1
        outbound = d1 > cfg.radius_m >= d0
        if not (inbound or outbound):
            continue

        a, b = ordered[i], ordered[i + 1]
        # Linear in distance between the bracketing samples. Over the ~250 m an
        # airliner covers in one 10 s sample the ring is indistinguishable from
        # a straight line, so the curvature ignored here sits far below the
        # position error already present in the observations.
        frac = 0.0 if d1 == d0 else (cfg.radius_m - d0) / (d1 - d0)
        frac = max(0.0, min(1.0, frac))
        gap_s = (b.event_time - a.event_time).total_seconds()

        out.append(
            RingCrossing(
                event_time=a.event_time + timedelta(seconds=gap_s * frac),
                latitude=a.latitude + (b.latitude - a.latitude) * frac,
                longitude=a.longitude + (b.longitude - a.longitude) * frac,
                distance_before_m=d0,
                distance_after_m=d1,
                bracket_gap_s=gap_s,
                inbound=inbound,
            )
        )
    return out


def detect_asma_entry(
    leg_id: str,
    obs: list[Observation],
    airport_icao: str,
    airport_lat: float,
    airport_lon: float,
    touchdown_time: datetime,
    cfg: AsmaConfig | None = None,
) -> tuple[AsmaEntry | None, str]:
    """Entry into the 40 NM ring for the arrival that ends at `touchdown_time`.

    Returns the event and a reason string. The reason is returned even on
    success so the abstaining population can be counted by cause, rather than
    showing up as an unexplained shortfall between legs and transits.

    THE LAST inbound crossing before touchdown is the entry, not the first.
    An aircraft held or vectored outside the ring crosses it several times, and
    the transit is meant to measure time spent inside the terminal area, not
    time spent waiting to reach it. Both readings are kept on the event --
    `first_entry_time` alongside `event_time`, with `n_inbound_crossings` --
    so the size of the population this choice affects, and the difference it
    makes to each of them, is a number that can be reported instead of a
    convention that has to be taken on trust.
    """
    cfg = cfg or AsmaConfig()

    before = [o for o in obs if o.event_time <= touchdown_time]
    if len(before) < 2:
        return None, "too_few_observations_before_touchdown"

    crossings = ring_crossings(before, airport_lat, airport_lon, cfg)
    inbound = [c for c in crossings if c.inbound]
    if not inbound:
        # Overwhelmingly this is coverage starting inside the ring, not an
        # aircraft that never entered one. It is an abstention, and counting it
        # is how the difference between the two gets noticed.
        return None, "no_inbound_crossing"

    last = inbound[-1]
    bearing = bearing_deg(airport_lat, airport_lon, last.latitude, last.longitude)

    # Uncertainty is half the bracket, the same convention touchdown uses: the
    # true crossing lies somewhere between the two samples, the midpoint is the
    # best guess, so the error is bounded by half their spacing.
    uncertainty = last.bracket_gap_s / 2.0

    # Confidence is sampling alone. There is no geometry term because a ring
    # crossing has no ambiguity to resolve -- the aircraft is inside or it is
    # not -- and no corroboration term because no second signal exists. Naming
    # three components and holding two of them constant would dress a one-term
    # score up as a richer one.
    confidence = max(0.0, min(1.0, 1.0 - uncertainty / cfg.max_bracket_gap_s))

    trace = [
        f"crossings={len(crossings)} inbound={len(inbound)}",
        f"bracket {last.distance_before_m:,.0f} m -> {last.distance_after_m:,.0f} m "
        f"over {last.bracket_gap_s:.1f} s",
        f"bearing {bearing:.1f} deg -> sector {entry_sector(bearing)}",
    ]
    if last.bracket_gap_s > cfg.max_bracket_gap_s:
        trace.append(
            f"WIDE BRACKET: {last.bracket_gap_s:.0f} s exceeds {cfg.max_bracket_gap_s:.0f} s"
        )

    return (
        AsmaEntry(
            leg_id=leg_id,
            airport_icao=airport_icao,
            event_time=last.event_time,
            latitude=last.latitude,
            longitude=last.longitude,
            entry_bearing_deg=bearing,
            entry_sector=entry_sector(bearing),
            time_uncertainty_s=uncertainty,
            confidence=confidence,
            n_inbound_crossings=len(inbound),
            first_entry_time=inbound[0].event_time,
            trace=trace,
        ),
        "ok",
    )
