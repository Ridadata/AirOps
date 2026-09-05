"""Sign discipline for the pressure-response check.

REGRESSION. A write-up reported correlations of +0.985 beside a fitted slope of
-7.76 m/hPa for what read as the same pair of variables. Neither number was
wrong on its own: the correlation had been computed against the physical
PREDICTION -- itself a decreasing function of QNH -- and the slope against QNH
directly. Two different x-variables in adjacent table columns, which is a
contradiction to any reader who trusts the header.

The physics is not ambiguous, so the tests are not either: pressure up means the
reported barometric altitude of a fixed surface goes down. Slope negative,
correlation against QNH negative, correlation against the prediction positive.
Anything else is a defect, and these fix that in code rather than in prose.
"""

from __future__ import annotations

import math

import polars as pl
import pytest

from airops.validation.ground_reference import (
    BAROMETRIC_SCALE_M_PER_HPA,
    STANDARD_PRESSURE_HPA,
    PressureResponse,
    assert_sign_consistency,
    pressure_response,
    to_frame,
)


def physical_frame(elevation_m: float = 0.0, noise: float = 0.0, n: int = 24) -> pl.DataFrame:
    """A surface at fixed elevation, observed under varying pressure.

    Built from the physical relationship itself, so the expected slope and both
    correlation signs are known exactly by construction rather than by fitting.
    """
    qnh = [1000.0 + i for i in range(n)]
    gref = [
        elevation_m
        + (STANDARD_PRESSURE_HPA - q) * BAROMETRIC_SCALE_M_PER_HPA
        + (noise if i % 2 else -noise)
        for i, q in enumerate(qnh)
    ]
    return pl.DataFrame({"airport_icao": ["EHAM"] * n, "qnh_hpa": qnh, "ground_reference_m": gref})


# --- the sign relationship ---------------------------------------------------


def test_slope_against_qnh_is_negative() -> None:
    """Rising pressure lowers the reported altitude of a fixed surface."""
    (r,) = pressure_response(physical_frame())
    assert r.slope_m_per_hpa < 0
    assert r.slope_m_per_hpa == pytest.approx(-BAROMETRIC_SCALE_M_PER_HPA, abs=1e-6)


def test_correlation_against_qnh_is_negative() -> None:
    (r,) = pressure_response(physical_frame())
    assert r.corr_with_qnh == pytest.approx(-1.0, abs=1e-9)


def test_correlation_against_the_prediction_is_positive() -> None:
    (r,) = pressure_response(physical_frame())
    assert r.corr_with_prediction == pytest.approx(1.0, abs=1e-9)


def test_the_two_correlations_are_exact_opposites() -> None:
    """THE identity the original report violated by presenting one of each
    without saying which was which."""
    for noise in (0.0, 5.0, 25.0):
        (r,) = pressure_response(physical_frame(noise=noise))
        assert r.corr_with_qnh + r.corr_with_prediction == pytest.approx(0.0, abs=1e-9)
        assert_sign_consistency(r)


def test_sign_consistency_rejects_mismatched_magnitudes() -> None:
    """If the two correlations ever differ in magnitude, they were computed over
    different populations and neither should be published."""
    bad = PressureResponse(
        "EHAM", 24, corr_with_qnh=-0.9, corr_with_prediction=0.4, slope_m_per_hpa=-8.0
    )
    with pytest.raises(ValueError, match="sum to zero"):
        assert_sign_consistency(bad)


def test_signs_are_physical_flags_an_inverted_relationship() -> None:
    """A positive slope is not a small error -- it is the opposite of physics,
    and would mean the estimator tracks something other than pressure."""
    inverted = physical_frame().with_columns(
        (-pl.col("ground_reference_m")).alias("ground_reference_m")
    )
    (r,) = pressure_response(inverted)
    assert r.slope_m_per_hpa > 0
    assert not r.signs_are_physical
    assert_sign_consistency(r)  # still self-consistent, just physically wrong


def test_physical_data_passes_the_sign_check() -> None:
    (r,) = pressure_response(physical_frame(noise=3.0))
    assert r.signs_are_physical


# --- elevation is an intercept, not a slope ----------------------------------


def test_elevation_shifts_the_intercept_but_not_the_slope() -> None:
    """This is why the analysis is per airport: elevation moves the line up and
    down without changing its gradient."""
    low = pressure_response(physical_frame(elevation_m=-3.35))[0]
    high = pressure_response(physical_frame(elevation_m=92.0))[0]
    assert low.slope_m_per_hpa == pytest.approx(high.slope_m_per_hpa, abs=1e-9)


def test_pooling_same_pressure_range_destroys_the_correlation() -> None:
    """Why a pooled figure is a different calculation, not a summary.

    On one day, nearby airports see SIMILAR pressure but sit at different
    elevations. Pooling then stacks parallel lines on the same x-range, so at
    every pressure there are two valid answers ~95 m apart. The slope survives
    -- parallel lines have one gradient -- but the correlation collapses,
    because the scatter is now dominated by which airport a point came from.
    """
    a = physical_frame(elevation_m=-3.35, n=24)
    b = physical_frame(elevation_m=92.0, n=24).with_columns(pl.lit("EDDK").alias("airport_icao"))
    per_airport = pressure_response(pl.concat([a, b]))
    (pooled,) = pressure_response(
        pl.concat([a, b]).with_columns(pl.lit("POOLED").alias("airport_icao"))
    )

    assert all(abs(r.corr_with_qnh) > 0.99 for r in per_airport)
    assert abs(pooled.corr_with_qnh) < max(abs(r.corr_with_qnh) for r in per_airport)
    assert abs(pooled.corr_with_qnh) < 0.9


def test_pooling_offset_pressure_ranges_biases_the_slope() -> None:
    """The other half of the mechanism. When the pooled airports also span
    DIFFERENT pressure ranges, the single fitted line is dragged across the gap
    between their intercepts and the gradient itself goes wrong -- which is what
    the real pooled figure showed."""
    a = physical_frame(elevation_m=-3.35, n=12)
    b = physical_frame(elevation_m=92.0, n=12).with_columns(
        pl.lit("EDDK").alias("airport_icao"), (pl.col("qnh_hpa") + 40).alias("qnh_hpa")
    )
    per_airport = pressure_response(pl.concat([a, b]))
    (pooled,) = pressure_response(
        pl.concat([a, b]).with_columns(pl.lit("POOLED").alias("airport_icao"))
    )

    assert all(r.slope_error_pct < 1e-6 for r in per_airport)
    assert pooled.slope_error_pct > max(r.slope_error_pct for r in per_airport)
    assert pooled.slope_error_pct > 10.0


# --- guards ------------------------------------------------------------------


def test_too_few_hours_yields_no_result_rather_than_a_weak_one() -> None:
    assert pressure_response(physical_frame(n=3)) == []


def test_constant_pressure_yields_no_result() -> None:
    """A flat day has no gradient to measure; a slope from it would be noise
    divided by zero, not a measurement."""
    flat = pl.DataFrame(
        {
            "airport_icao": ["EHAM"] * 12,
            "qnh_hpa": [1013.0] * 12,
            "ground_reference_m": [float(i) for i in range(12)],
        }
    )
    assert pressure_response(flat) == []


def test_nulls_are_dropped_not_imputed() -> None:
    frame = physical_frame(n=12).with_columns(
        pl.when(pl.int_range(pl.len()) == 0)
        .then(None)
        .otherwise(pl.col("qnh_hpa"))
        .alias("qnh_hpa")
    )
    (r,) = pressure_response(frame)
    assert r.n_hours == 11


def test_slope_error_is_measured_against_the_physical_constant() -> None:
    r = PressureResponse("EHAM", 24, -0.98, 0.98, slope_m_per_hpa=-7.76)
    assert r.slope_error_pct == pytest.approx(5.7, abs=0.1)


def test_frame_reports_both_correlations_with_distinct_names() -> None:
    """The reporting frame must never expose a bare "correlation" column: the
    ambiguity between the two is exactly what caused the original defect."""
    frame = to_frame(pressure_response(physical_frame()))
    assert "corr_with_qnh" in frame.columns
    assert "corr_with_prediction" in frame.columns
    assert "correlation" not in frame.columns
    assert frame["corr_with_qnh"][0] < 0 < frame["corr_with_prediction"][0]


def test_empty_input_yields_an_empty_frame_with_the_right_schema() -> None:
    frame = to_frame([])
    assert frame.height == 0
    assert "corr_with_qnh" in frame.columns


def test_response_is_deterministic() -> None:
    frame = physical_frame(noise=4.0)
    first = pressure_response(frame)
    for _ in range(3):
        again = pressure_response(frame)
        assert [(r.airport_icao, r.n_hours, r.slope_m_per_hpa, r.corr_with_qnh) for r in again] == [
            (r.airport_icao, r.n_hours, r.slope_m_per_hpa, r.corr_with_qnh) for r in first
        ]


def test_nan_never_reaches_a_published_number() -> None:
    (r,) = pressure_response(physical_frame(noise=1.0))
    assert not math.isnan(r.corr_with_qnh)
    assert not math.isnan(r.slope_m_per_hpa)
