"""Runway geometry and assignment tests.

Real EHAM/EBBR geometry from OurAirports, so the parallel-runway and Polderbaan
cases are the actual ones the detector meets rather than invented ones.
"""

from __future__ import annotations

import pytest

from airops.core.geodesy import destination_point, haversine_m
from airops.core.runway import (
    Runway,
    airport_of_nearest_runway,
    assign_runway,
    nearest_runway_distance_m,
    point_to_segment_m,
)

# Real OurAirports geometry.
EHAM_18R = Runway("EHAM", "18R", "36L", 52.362701, 4.71193, 52.328602, 4.70884, 183.0, 3.0, 3800.0)
EHAM_18C = Runway("EHAM", "18C", "36C", 52.331402, 4.74003, 52.3018, 4.7375, 183.0, 3.0, 3300.0)
EHAM_18L = Runway("EHAM", "18L", "36R", 52.321301, 4.77996, 52.290798, 4.77735, 183.0, 3.0, 3400.0)
EHAM_09 = Runway("EHAM", "09", "27", 52.316601, 4.74635, 52.318401, 4.79689, 87.0, 267.0, 3450.0)
EHAM_ALL = [EHAM_18R, EHAM_18C, EHAM_18L, EHAM_09]

EBBR_07R = Runway("EBBR", "07R", "25L", 50.891399, 4.47444, 50.9021, 4.5169, 68.0, 248.0, 3200.0)


def test_point_on_centreline_is_zero_distance() -> None:
    mid_lat = (EHAM_18R.le_lat + EHAM_18R.he_lat) / 2
    mid_lon = (EHAM_18R.le_lon + EHAM_18R.he_lon) / 2
    d, t = point_to_segment_m(mid_lat, mid_lon, *_seg(EHAM_18R))
    assert d < 5.0
    assert 0.4 < t < 0.6


def _seg(r: Runway) -> tuple[float, float, float, float]:
    return (r.le_lat, r.le_lon, r.he_lat, r.he_lon)


def test_distance_is_to_the_segment_not_the_infinite_line() -> None:
    """A point far beyond the runway end must be far away, not "on the
    centreline". Otherwise an aircraft still on final approach, perfectly
    aligned, would be assigned to a runway it has not reached."""
    beyond_lat, beyond_lon = destination_point(EHAM_18R.he_lat, EHAM_18R.he_lon, 183.0, 5000.0)
    d, t = point_to_segment_m(beyond_lat, beyond_lon, *_seg(EHAM_18R))
    assert d == pytest.approx(5000, rel=0.02)
    assert t == 1.0  # clamped to the far end


def test_perpendicular_offset_is_measured_correctly() -> None:
    mid_lat = (EHAM_18R.le_lat + EHAM_18R.he_lat) / 2
    mid_lon = (EHAM_18R.le_lon + EHAM_18R.he_lon) / 2
    off_lat, off_lon = destination_point(mid_lat, mid_lon, 93.0, 300.0)  # 90 deg to a 183 runway
    d, _t = point_to_segment_m(off_lat, off_lon, *_seg(EHAM_18R))
    assert d == pytest.approx(300, rel=0.05)


def test_degenerate_runway_does_not_crash() -> None:
    degenerate = Runway("XXXX", "09", "27", 50.0, 5.0, 50.0, 5.0, 90.0, 270.0, 0.0)
    d, t = point_to_segment_m(50.01, 5.0, *_seg(degenerate))
    assert d > 0 and t == 0.0


# --- direction --------------------------------------------------------------


def test_landing_south_selects_18r() -> None:
    """Track ~183 deg means the aircraft is flying south, i.e. landing on 18R."""
    a = assign_runway(52.35, 4.7105, 183.0, EHAM_ALL)
    assert a.directional_ident == "18R"
    assert a.physical_ident == "18R/36L"
    assert a.reason == "ok"


def test_landing_north_selects_36l_on_the_same_strip() -> None:
    """Same physical strip, opposite direction. Getting this wrong is a
    distinct, reportable error -- not a near miss."""
    a = assign_runway(52.35, 4.7105, 3.0, EHAM_ALL)
    assert a.directional_ident == "36L"
    assert a.physical_ident == "18R/36L"


def test_direction_uses_wrap_aware_comparison() -> None:
    """A track of 359 deg is 4 deg from a 3 deg runway heading, not 356."""
    a = assign_runway(52.35, 4.7105, 359.0, EHAM_ALL)
    assert a.directional_ident == "36L"
    assert a.heading_difference_deg == pytest.approx(4.0, abs=0.01)


def test_parallel_runways_are_separated_by_geometry() -> None:
    """EHAM's three 18/36 parallels are ~2 km apart, so each is resolvable."""
    for rw, expected in ((EHAM_18R, "18R"), (EHAM_18C, "18C"), (EHAM_18L, "18L")):
        mid_lat = (rw.le_lat + rw.he_lat) / 2
        mid_lon = (rw.le_lon + rw.he_lon) / 2
        a = assign_runway(mid_lat, mid_lon, 183.0, EHAM_ALL)
        assert a.directional_ident == expected, f"{expected} misassigned to {a.directional_ident}"


def test_abstains_when_parallels_are_too_close() -> None:
    """Two strips 60 m apart cannot be told apart by a touchdown position.
    Abstaining is correct: a wrong assignment corrupts two reference groups."""
    close_a = Runway("XXXX", "09L", "27R", 50.0000, 5.000, 50.0000, 5.030, 90.0, 270.0, 2000.0)
    close_b = Runway("XXXX", "09R", "27L", 50.0005, 5.000, 50.0005, 5.030, 90.0, 270.0, 2000.0)
    a = assign_runway(50.00025, 5.015, 90.0, [close_a, close_b])
    assert a.directional_ident is None
    assert a.reason == "ambiguous_parallel_runways"


def test_rejects_point_far_from_every_runway() -> None:
    a = assign_runway(51.0, 6.0, 180.0, EHAM_ALL)
    assert a.directional_ident is None
    assert a.reason == "no_runway_within_threshold"


def test_abstains_when_track_matches_neither_end() -> None:
    """Crossing the runway at 90 deg is not landing on it."""
    a = assign_runway(52.35, 4.7105, 93.0, [EHAM_18R])
    assert a.directional_ident is None
    assert a.reason == "track_not_aligned_with_either_end"


def test_abstains_on_direction_when_track_is_missing() -> None:
    a = assign_runway(52.35, 4.7105, None, EHAM_ALL)
    assert a.physical_ident == "18R/36L"
    assert a.directional_ident is None
    assert a.reason == "no_track_for_direction"


def test_no_runways_available() -> None:
    a = assign_runway(52.35, 4.7105, 183.0, [])
    assert a.reason == "no_runways_for_airport"


def test_assignment_is_deterministic() -> None:
    first = assign_runway(52.35, 4.7105, 183.0, EHAM_ALL)
    for _ in range(5):
        assert assign_runway(52.35, 4.7105, 183.0, EHAM_ALL) == first


# --- airport association ----------------------------------------------------


def test_polderbaan_touchdown_associates_with_eham() -> None:
    """THE Schiphol case. EHAM's 18R threshold is 6,975 m from the airport
    reference point while every other EHAM runway is within 3,070 m, so an
    ARP-radius rule needs ~8 km and still mis-handles the airport. Distance to
    the RUNWAY needs no such tuning: a landing aircraft is metres from it.
    """
    arp_lat, arp_lon = 52.308601, 4.763890
    td_lat, td_lon = EHAM_18R.le_lat, EHAM_18R.le_lon

    assert haversine_m(arp_lat, arp_lon, td_lat, td_lon) > 6_500  # far from the ARP
    assert nearest_runway_distance_m(td_lat, td_lon, EHAM_ALL) < 50  # but on a runway

    icao, d = airport_of_nearest_runway(td_lat, td_lon, [*EHAM_ALL, EBBR_07R], max_distance_m=1_000)
    assert icao == "EHAM" and d < 50


def test_association_rejects_points_away_from_any_runway() -> None:
    icao, _d = airport_of_nearest_runway(52.0, 5.0, EHAM_ALL, max_distance_m=1_000)
    assert icao is None


def test_association_picks_the_right_airport_among_several() -> None:
    icao, _d = airport_of_nearest_runway(
        EBBR_07R.le_lat, EBBR_07R.le_lon, [*EHAM_ALL, EBBR_07R], max_distance_m=1_000
    )
    assert icao == "EBBR"
