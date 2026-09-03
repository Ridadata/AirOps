"""Geodesy. Pure functions, no I/O.

Two forms of every calculation:

* a **scalar** version, which is what the unit tests check against published
  reference pairs and what you read to understand the maths;
* a **Polars expression** version, used on millions of rows.

They are asserted to agree in `tests/unit/test_geodesy.py`. Keeping both is a
deliberate duplication: the scalar form is the explanation, the expression form
is the implementation, and the test is what stops them drifting.
"""

from __future__ import annotations

import math

import polars as pl

# Mean Earth radius (spherical approximation), metres.
EARTH_RADIUS_M = 6_371_000.0

# 1 nautical mile is exactly 1852 m by definition, so the ASMA cylinder radius
# is exact rather than rounded.
NM_TO_M = 1852.0
ASMA_RADIUS_M = 40.0 * NM_TO_M  # 74 080 m


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in metres between two WGS84 points.

    Spherical Earth. Against the WGS84 ellipsoid this errs by up to ~0.5%
    (~370 m at 40 NM), which is below our position uncertainty, so the extra
    cost of a geodesic solution buys nothing here. See spec 31.3.

    Haversine rather than the spherical law of cosines because the latter loses
    precision for small distances -- and consecutive ADS-B samples are ~100 m
    apart, which is exactly the regime where it degrades.
    """
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(min(1.0, a)))


def haversine_expr(lat1: pl.Expr, lon1: pl.Expr, lat2: pl.Expr, lon2: pl.Expr) -> pl.Expr:
    """Vectorised haversine. Same formula as `haversine_m`."""
    phi1, phi2 = lat1.radians(), lat2.radians()
    dphi = (lat2 - lat1).radians()
    dlambda = (lon2 - lon1).radians()
    a = (dphi / 2).sin() ** 2 + phi1.cos() * phi2.cos() * (dlambda / 2).sin() ** 2
    return 2 * EARTH_RADIUS_M * a.clip(0.0, 1.0).sqrt().arcsin()


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial great-circle bearing from point 1 to point 2, degrees clockwise
    from true north, in [0, 360).

    This is the FORWARD azimuth. On a great circle the bearing changes along the
    path, so this is not the bearing you would hold the whole way -- for the
    40 NM ASMA entry sector we want exactly this: the direction at the crossing.
    """
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlambda)
    return math.degrees(math.atan2(y, x)) % 360.0


def bearing_expr(lat1: pl.Expr, lon1: pl.Expr, lat2: pl.Expr, lon2: pl.Expr) -> pl.Expr:
    """Vectorised initial bearing. Same formula as `bearing_deg`."""
    phi1, phi2 = lat1.radians(), lat2.radians()
    dlambda = (lon2 - lon1).radians()
    y = dlambda.sin() * phi2.cos()
    x = phi1.cos() * phi2.sin() - phi1.sin() * phi2.cos() * dlambda.cos()
    return (pl.arctan2(y, x).degrees() + 360.0) % 360.0


def angular_difference_deg(a: float, b: float) -> float:
    """Smallest absolute difference between two headings, in [0, 180].

    Needed because headings wrap: 359 deg and 1 deg differ by 2, not 358. This
    is a routine source of bugs in runway assignment, which compares an
    aircraft's track against a runway's heading.
    """
    return abs((a - b + 180.0) % 360.0 - 180.0)


def destination_point(
    lat: float, lon: float, bearing: float, distance_m: float
) -> tuple[float, float]:
    """Point reached by travelling `distance_m` from (lat, lon) on `bearing`.

    Used only by tests, to construct trajectories with known geometry -- so a
    test can place an aircraft exactly 40 NM out on a known bearing and assert
    the detector finds it there.
    """
    phi1, lambda1 = math.radians(lat), math.radians(lon)
    theta = math.radians(bearing)
    delta = distance_m / EARTH_RADIUS_M
    phi2 = math.asin(
        math.sin(phi1) * math.cos(delta) + math.cos(phi1) * math.sin(delta) * math.cos(theta)
    )
    lambda2 = lambda1 + math.atan2(
        math.sin(theta) * math.sin(delta) * math.cos(phi1),
        math.cos(delta) - math.sin(phi1) * math.sin(phi2),
    )
    return math.degrees(phi2), (math.degrees(lambda2) + 540.0) % 360.0 - 180.0
