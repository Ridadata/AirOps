"""Geodesy tests.

Reference distances are computed against published great-circle values, not
against our own implementation -- a test that checks a function against itself
proves nothing.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from airops.core.geodesy import (
    ASMA_RADIUS_M,
    NM_TO_M,
    angular_difference_deg,
    bearing_deg,
    bearing_expr,
    destination_point,
    haversine_expr,
    haversine_m,
)

# Published reference pairs (great-circle, spherical earth R=6371 km).
EHAM = (52.308601, 4.763890)
EDDL = (51.289501, 6.766780)
EBBR = (50.901402, 4.484440)


def test_zero_distance() -> None:
    assert haversine_m(*EHAM, *EHAM) == pytest.approx(0.0, abs=1e-6)


def test_known_distance_eham_eddl() -> None:
    """EHAM -> EDDL, cross-checked by an INDEPENDENT method rather than against
    our own haversine (which would prove nothing):

        dlat = 51.2895 - 52.3086 = -1.0191 deg -> 113.4 km
        dlon =  6.7668 -  4.7639 =  2.0029 deg -> 2.0029 * 111.32 * cos(51.8) = 137.8 km
        dist = sqrt(113.4^2 + 137.8^2) = 178.4 km

    (An earlier version of this test asserted 176 km from memory and failed --
    the guess was wrong, not the code.)
    """
    d = haversine_m(*EHAM, *EDDL)
    assert d == pytest.approx(178_400, rel=0.005)


def test_one_degree_of_latitude_is_a_degree_of_arc() -> None:
    """1 degree of latitude is 1/360 of the meridian: ~111.2 km on our sphere.
    This is the check that catches a radians/degrees mix-up."""
    d = haversine_m(50.0, 5.0, 51.0, 5.0)
    assert d == pytest.approx(2 * math.pi * 6_371_000 / 360, rel=1e-6)


def test_longitude_shrinks_with_latitude() -> None:
    """A degree of longitude at 60N is half its length at the equator --
    cos(60) = 0.5. Catches swapped lat/lon arguments."""
    at_equator = haversine_m(0.0, 0.0, 0.0, 1.0)
    at_60 = haversine_m(60.0, 0.0, 60.0, 1.0)
    assert at_60 / at_equator == pytest.approx(0.5, rel=1e-3)


def test_asma_radius_is_exact() -> None:
    """1 NM is exactly 1852 m by definition; 40 NM must not be a rounded value."""
    assert NM_TO_M == 1852.0
    assert ASMA_RADIUS_M == 74_080.0


def test_scalar_and_expression_agree() -> None:
    """The two implementations exist for different reasons (readability vs
    speed). This is what stops them drifting apart."""
    pairs = [(*EHAM, *EDDL), (*EDDL, *EBBR), (*EBBR, *EHAM), (0.0, 0.0, 0.0, 1.0)]
    df = pl.DataFrame(
        {
            "lat1": [p[0] for p in pairs],
            "lon1": [p[1] for p in pairs],
            "lat2": [p[2] for p in pairs],
            "lon2": [p[3] for p in pairs],
        }
    )
    got = df.select(
        d=haversine_expr(pl.col("lat1"), pl.col("lon1"), pl.col("lat2"), pl.col("lon2")),
        b=bearing_expr(pl.col("lat1"), pl.col("lon1"), pl.col("lat2"), pl.col("lon2")),
    )
    for i, p in enumerate(pairs):
        assert got["d"][i] == pytest.approx(haversine_m(*p), rel=1e-9)
        assert got["b"][i] == pytest.approx(bearing_deg(*p), abs=1e-9)


def test_bearing_cardinal_directions() -> None:
    assert bearing_deg(50.0, 5.0, 51.0, 5.0) == pytest.approx(0.0, abs=1e-6)  # north
    assert bearing_deg(50.0, 5.0, 50.0, 6.0) == pytest.approx(90.0, abs=0.5)  # east
    assert bearing_deg(50.0, 5.0, 49.0, 5.0) == pytest.approx(180.0, abs=1e-6)  # south
    assert bearing_deg(50.0, 5.0, 50.0, 4.0) == pytest.approx(270.0, abs=0.5)  # west


def test_bearing_is_in_range() -> None:
    for lat2, lon2 in [(51.0, 5.0), (49.0, 4.0), (50.5, 5.5), (49.5, 5.5)]:
        b = bearing_deg(50.0, 5.0, lat2, lon2)
        assert 0.0 <= b < 360.0


def test_angular_difference_wraps() -> None:
    """359 deg and 1 deg differ by 2, not 358. Runway assignment compares an
    aircraft's track to a runway heading, so this wrap is load-bearing."""
    assert angular_difference_deg(359.0, 1.0) == pytest.approx(2.0)
    assert angular_difference_deg(1.0, 359.0) == pytest.approx(2.0)
    assert angular_difference_deg(0.0, 180.0) == pytest.approx(180.0)
    assert angular_difference_deg(90.0, 270.0) == pytest.approx(180.0)
    assert angular_difference_deg(45.0, 45.0) == pytest.approx(0.0)


def test_destination_point_round_trips() -> None:
    """Travelling d metres on bearing b, then measuring back, returns d."""
    for bearing in (0.0, 45.0, 90.0, 180.0, 270.0, 315.0):
        lat2, lon2 = destination_point(*EHAM, bearing, ASMA_RADIUS_M)
        assert haversine_m(*EHAM, lat2, lon2) == pytest.approx(ASMA_RADIUS_M, rel=1e-6)
        # Compare with the wrap-aware helper: due north round-trips as
        # 359.999... deg, which is 0 deg, and a naive == would fail.
        assert angular_difference_deg(bearing_deg(*EHAM, lat2, lon2), bearing) < 0.5
