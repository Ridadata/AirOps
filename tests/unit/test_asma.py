"""ASMA ring-entry tests.

Touchdown could be scored against 1,232 independently-derived OPDI events. This
event cannot be scored against anything (ADR-026), so these tests carry more
weight than usual: they are the only check that exists. They are built to be
verification rather than reassurance -- the geometry is constructed at known
distances from the airport so the expected crossing time can be computed by
hand, and the interpolated point is asserted to land ON the ring rather than
merely somewhere between two samples.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from airops.core.asma import (
    AsmaConfig,
    detect_asma_entry,
    entry_sector,
    ring_crossings,
)
from airops.core.events import Observation
from airops.core.geodesy import ASMA_RADIUS_M, destination_point, haversine_m

T0 = datetime(2022, 6, 27, 12, 0, 0, tzinfo=UTC)

# EHAM aerodrome reference point, from config/airports.toml.
APT_LAT, APT_LON = 52.30907, 4.763385

TOUCHDOWN = T0 + timedelta(hours=1)


def at_range(distance_m: float, bearing_deg: float = 0.0) -> tuple[float, float]:
    """A point exactly `distance_m` from EHAM on the given bearing."""
    return destination_point(APT_LAT, APT_LON, bearing_deg, distance_m)


def obs(t_offset: float, lat: float, lon: float) -> Observation:
    return Observation(
        event_time=T0 + timedelta(seconds=t_offset),
        latitude=lat,
        longitude=lon,
        baro_altitude_m=3000.0,
        geo_altitude_m=3050.0,
        on_ground=False,
        on_ground_stable=False,
        velocity_ms=180.0,
        true_track_deg=180.0,
        vertical_rate_ms=-5.0,
    )


def inbound_track(
    ranges_m: list[float], bearing: float = 0.0, step_s: float = 10.0
) -> list[Observation]:
    """A track at successive known distances from the airport, on one bearing."""
    return [obs(i * step_s, *at_range(r, bearing)) for i, r in enumerate(ranges_m)]


# --- the crossing itself -----------------------------------------------------


def test_straight_approach_detects_one_entry() -> None:
    ev, reason = detect_asma_entry(
        "leg1", inbound_track([80_000, 76_000, 72_000, 68_000]), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert reason == "ok"
    assert ev is not None
    assert ev.n_inbound_crossings == 1
    assert not ev.re_entered


def test_crossing_time_matches_hand_calculation() -> None:
    """Samples at 76.0 km and 72.0 km, 10 s apart, bracket the 74.080 km ring.

    The ring lies (76000 - 74080) / (76000 - 72000) = 48% of the way through,
    so the crossing is 4.8 s after the second sample, which is at t+10.
    """
    ev, _ = detect_asma_entry(
        "leg1", inbound_track([80_000, 76_000, 72_000, 68_000]), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert ev is not None
    assert (ev.event_time - T0).total_seconds() == pytest.approx(10 + 4.8, abs=0.1)


def test_interpolated_point_lies_on_the_ring() -> None:
    """The one check that matters most: the event's position must be 40 NM from
    the airport. Nothing external can confirm this event, so if the geometry is
    wrong here it is wrong everywhere and silently."""
    ev, _ = detect_asma_entry(
        "leg1", inbound_track([80_000, 76_000, 72_000, 68_000]), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert ev is not None
    d = haversine_m(APT_LAT, APT_LON, ev.latitude, ev.longitude)
    assert d == pytest.approx(ASMA_RADIUS_M, abs=50.0)


def test_oblique_approach_still_lands_near_the_ring() -> None:
    """A track that is not purely radial interpolates a chord rather than an
    arc, so the error is larger -- but it must stay far below the position
    uncertainty already present in ADS-B."""
    track = [
        obs(0, *at_range(80_000, 30.0)),
        obs(10, *at_range(76_000, 40.0)),
        obs(20, *at_range(72_000, 50.0)),
        obs(30, *at_range(68_000, 60.0)),
    ]
    ev, _ = detect_asma_entry("leg1", track, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
    assert ev is not None
    d = haversine_m(APT_LAT, APT_LON, ev.latitude, ev.longitude)
    assert d == pytest.approx(ASMA_RADIUS_M, abs=1_500.0)


def test_uncertainty_is_half_the_bracket() -> None:
    ev, _ = detect_asma_entry(
        "leg1",
        inbound_track([80_000, 76_000, 72_000], step_s=10.0),
        "EHAM",
        APT_LAT,
        APT_LON,
        TOUCHDOWN,
    )
    assert ev is not None
    assert ev.time_uncertainty_s == pytest.approx(5.0)


def test_sparse_sampling_widens_uncertainty_and_cuts_confidence() -> None:
    dense, _ = detect_asma_entry(
        "leg",
        inbound_track([80_000, 76_000, 72_000], step_s=10.0),
        "EHAM",
        APT_LAT,
        APT_LON,
        TOUCHDOWN,
    )
    sparse, _ = detect_asma_entry(
        "leg",
        inbound_track([80_000, 76_000, 72_000], step_s=120.0),
        "EHAM",
        APT_LAT,
        APT_LON,
        TOUCHDOWN,
    )
    assert dense is not None and sparse is not None
    assert sparse.time_uncertainty_s > dense.time_uncertainty_s
    assert sparse.confidence < dense.confidence


def test_wide_bracket_is_flagged_in_the_trace() -> None:
    ev, _ = detect_asma_entry(
        "leg",
        inbound_track([80_000, 76_000, 72_000], step_s=900.0),
        "EHAM",
        APT_LAT,
        APT_LON,
        TOUCHDOWN,
    )
    assert ev is not None
    assert ev.confidence == 0.0
    assert any("WIDE BRACKET" in line for line in ev.trace)


# --- abstention --------------------------------------------------------------


def test_coverage_starting_inside_the_ring_abstains() -> None:
    """A leg first seen at 30 km never crosses the ring in our data. It is not
    an error and must not be guessed at -- it is a countable abstention."""
    ev, reason = detect_asma_entry(
        "leg", inbound_track([30_000, 20_000, 10_000]), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert ev is None
    assert reason == "no_inbound_crossing"


def test_track_entirely_outside_the_ring_abstains() -> None:
    ev, reason = detect_asma_entry(
        "leg", inbound_track([200_000, 190_000, 180_000]), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert ev is None
    assert reason == "no_inbound_crossing"


def test_too_few_observations_abstains() -> None:
    ev, reason = detect_asma_entry(
        "leg", inbound_track([80_000]), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert ev is None
    assert reason == "too_few_observations_before_touchdown"


def test_outbound_only_crossing_is_not_an_entry() -> None:
    """A departure climbing out through the ring must not produce an arrival."""
    ev, reason = detect_asma_entry(
        "leg", inbound_track([68_000, 72_000, 76_000, 80_000]), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert ev is None
    assert reason == "no_inbound_crossing"


# --- the methodology choice --------------------------------------------------


def test_re_entry_takes_the_last_crossing_but_records_the_first() -> None:
    """Held outside the ring: in, out, back in. The transit is measured from the
    LAST entry, but the first is kept so the size of the difference is a number
    rather than a convention."""
    track = inbound_track([80_000, 72_000, 80_000, 72_000, 60_000])
    ev, _ = detect_asma_entry("leg", track, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
    assert ev is not None
    assert ev.n_inbound_crossings == 2
    assert ev.re_entered
    assert ev.first_entry_time < ev.event_time


def test_ring_crossings_reports_both_directions() -> None:
    crossings = ring_crossings(
        inbound_track([80_000, 72_000, 80_000, 72_000]), APT_LAT, APT_LON, AsmaConfig()
    )
    assert [c.inbound for c in crossings] == [True, False, True]


def test_observations_after_touchdown_are_ignored() -> None:
    """A go-around and second approach after the recorded touchdown must not
    supply the entry for the arrival that already happened."""
    early = inbound_track([80_000, 72_000])
    late = [obs(7200, *at_range(80_000)), obs(7210, *at_range(72_000))]
    ev, _ = detect_asma_entry("leg", early + late, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
    assert ev is not None
    assert ev.event_time < TOUCHDOWN
    assert ev.n_inbound_crossings == 1


# --- sectors -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("bearing", "sector"),
    [(0.0, 0), (44.9, 0), (45.0, 1), (90.0, 2), (180.0, 4), (315.0, 7), (359.9, 7)],
)
def test_sector_boundaries(bearing: float, sector: int) -> None:
    assert entry_sector(bearing) == sector


def test_sector_wraps_rather_than_overflowing() -> None:
    """A bearing of exactly 360 is north, not a ninth sector."""
    assert entry_sector(360.0) == 0
    assert entry_sector(-1.0) == 7


def test_approach_from_the_east_lands_in_the_eastern_sector() -> None:
    ev, _ = detect_asma_entry(
        "leg",
        inbound_track([80_000, 76_000, 72_000], bearing=90.0),
        "EHAM",
        APT_LAT,
        APT_LON,
        TOUCHDOWN,
    )
    assert ev is not None
    assert ev.entry_bearing_deg == pytest.approx(90.0, abs=1.0)
    assert ev.entry_sector == 2


# --- determinism -------------------------------------------------------------


def test_detection_is_deterministic() -> None:
    track = inbound_track([80_000, 76_000, 72_000, 68_000])
    first, _ = detect_asma_entry("leg1", track, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
    assert first is not None
    for _ in range(5):
        again, _ = detect_asma_entry("leg1", track, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
        assert again is not None
        assert again.event_time == first.event_time
        assert again.event_id == first.event_id
        assert again.entry_sector == first.entry_sector


def test_event_id_is_leg_specific() -> None:
    track = inbound_track([80_000, 76_000, 72_000])
    a, _ = detect_asma_entry("leg1", track, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
    b, _ = detect_asma_entry("leg2", track, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
    assert a is not None and b is not None
    assert a.event_id != b.event_id


def test_unsorted_input_is_handled() -> None:
    track = inbound_track([80_000, 76_000, 72_000, 68_000])
    ordered, _ = detect_asma_entry("leg", track, "EHAM", APT_LAT, APT_LON, TOUCHDOWN)
    shuffled, _ = detect_asma_entry(
        "leg", list(reversed(track)), "EHAM", APT_LAT, APT_LON, TOUCHDOWN
    )
    assert ordered is not None and shuffled is not None
    assert ordered.event_time == shuffled.event_time


# --- transit -----------------------------------------------------------------


def entry_at(offset_s: float, *, bracket_gap_s: float = 10.0, sector: int = 0) -> object:
    """An ASMA entry `offset_s` before the reference touchdown."""
    from airops.core.asma import AsmaEntry

    t = TOUCHDOWN - timedelta(seconds=offset_s)
    return AsmaEntry(
        leg_id="leg1",
        airport_icao="EHAM",
        event_time=t,
        latitude=52.9,
        longitude=4.71,
        entry_bearing_deg=0.0,
        entry_sector=sector,
        time_uncertainty_s=bracket_gap_s / 2,
        confidence=0.9,
        bracket_gap_s=bracket_gap_s,
        n_inbound_crossings=1,
        first_entry_time=t,
    )


def test_ordinary_transit_is_the_difference() -> None:
    from airops.core.asma import transit_for

    t = transit_for(entry_at(900), TOUCHDOWN, "leg1", "EHAM")
    assert t.is_usable
    assert t.transit_s == pytest.approx(900.0)
    assert t.status == "ok"


def test_missing_entry_is_named_not_dropped() -> None:
    from airops.core.asma import transit_for

    t = transit_for(None, TOUCHDOWN, "leg1", "EHAM")
    assert not t.is_usable
    assert t.status == "no_asma_entry"
    assert t.transit_s is None


def test_missing_touchdown_is_named() -> None:
    from airops.core.asma import transit_for

    assert transit_for(entry_at(900), None, "leg1", "EHAM").status == "no_touchdown"


def test_transit_through_a_sampling_gap_is_excluded() -> None:
    """The entry exists but was interpolated across a hole. It stays an event
    and must not back a published transit."""
    from airops.core.asma import transit_for

    t = transit_for(entry_at(900, bracket_gap_s=600.0), TOUCHDOWN, "leg1", "EHAM")
    assert t.status == "entry_in_sampling_gap"
    assert t.transit_s is None


def test_impossibly_fast_transit_is_rejected() -> None:
    """Crossing 40 NM of terminal airspace in two minutes needs a ground speed
    no arrival holds. That is a mis-paired event, not a quick approach."""
    from airops.core.asma import transit_for

    assert transit_for(entry_at(120), TOUCHDOWN, "leg1", "EHAM").status == "implausibly_short"


def test_impossibly_long_transit_is_rejected() -> None:
    from airops.core.asma import transit_for

    assert transit_for(entry_at(9000), TOUCHDOWN, "leg1", "EHAM").status == "implausibly_long"


def test_non_positive_transit_is_guarded() -> None:
    """Unreachable by construction -- detection only looks before touchdown --
    but a negative transit reaching the reference percentile would corrupt every
    additional-ASMA figure downstream, so the invariant is checked."""
    from airops.core.asma import transit_for

    assert transit_for(entry_at(-60), TOUCHDOWN, "leg1", "EHAM").status == "non_positive_transit"


def test_plausibility_floor_is_derived_from_the_ring_and_a_speed_bound() -> None:
    """The bound is physics, not a round number someone liked."""
    from airops.core.asma import (
        MAX_TERMINAL_GROUND_SPEED_MS,
        MIN_PLAUSIBLE_TRANSIT_S,
    )

    assert pytest.approx(ASMA_RADIUS_M / MAX_TERMINAL_GROUND_SPEED_MS) == MIN_PLAUSIBLE_TRANSIT_S


def test_sector_survives_even_when_the_transit_is_rejected() -> None:
    """The sector is what a rejected arrival is still counted under, so it must
    not vanish with the transit."""
    from airops.core.asma import transit_for

    t = transit_for(entry_at(120, sector=5), TOUCHDOWN, "leg1", "EHAM")
    assert t.entry_sector == 5
