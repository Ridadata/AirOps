"""Does the self-calibrated ground reference actually respond to air pressure?

Touchdown detection estimates, per leg, the barometric altitude of the runway
surface. That absorbs the local pressure setting without any weather input,
which is why no QNH dependency exists in the detector -- and it is also why the
estimate had no external check of any kind: no published dataset carries that
intermediate quantity.

Measured pressure makes one possible, and physics fixes the answer in advance.
For a FIXED physical surface, the altitude reported against the 1013.25 hPa
standard is

    h_baro = elevation + (1013.25 - QNH) x 8.23 m/hPa

so regressing our estimate on measured QNH must produce a slope near -8.23.
The constant is the barometric scale near sea level. It is not fitted here.

SIGNS ARE THE WHOLE POINT OF THIS MODULE, so they are stated once, explicitly:

    QNH up   ->  reported barometric altitude of a fixed surface DOWN
    => slope d(ground_reference)/d(QNH)   is NEGATIVE, about -8.23
    => corr(ground_reference, QNH)        is NEGATIVE, near -1
    => corr(ground_reference, prediction) is POSITIVE, near +1

The last two describe the same physical fact and differ only in sign, because
the prediction is itself a decreasing function of QNH. An earlier write-up
reported the positive one beside the negative slope without saying they were
computed against different variables, which reads as a contradiction and cost a
reviewer's time. Both are returned here, both are named for what they are, and
`assert_sign_consistency` states the identity that ties them together so it
cannot silently come apart again.
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

STANDARD_PRESSURE_HPA = 1013.25

# Barometric scale near sea level: how far the reported pressure altitude of a
# fixed point moves per hectopascal of altimeter setting.
BAROMETRIC_SCALE_M_PER_HPA = 8.23

# Correlation and slope must both be negative against QNH. A positive slope
# would mean the estimate rises as pressure rises, which is not a small error --
# it is the opposite of the physics, and would mean the estimator is tracking
# something else entirely.
MAX_PLAUSIBLE_SLOPE_M_PER_HPA = 0.0

# Enough points for a correlation over an airport-day to mean anything.
MIN_HOURS = 6


@dataclass(frozen=True)
class PressureResponse:
    """One airport's measured response of ground reference to pressure."""

    airport_icao: str
    n_hours: int
    corr_with_qnh: float
    corr_with_prediction: float
    slope_m_per_hpa: float

    @property
    def slope_error_pct(self) -> float:
        """Distance from the physical constant, as a percentage of it."""
        expected = -BAROMETRIC_SCALE_M_PER_HPA
        return abs(self.slope_m_per_hpa - expected) / abs(expected) * 100.0

    @property
    def signs_are_physical(self) -> bool:
        """Both the slope and the QNH correlation must be negative."""
        return self.slope_m_per_hpa < MAX_PLAUSIBLE_SLOPE_M_PER_HPA and self.corr_with_qnh < 0.0


def predicted_surface_offset_m(qnh: pl.Expr, elevation_m: float = 0.0) -> pl.Expr:
    """Barometric altitude a fixed surface reports at the given QNH.

    Decreasing in QNH. That is the whole reason the two correlations below carry
    opposite signs, so it is worth seeing written down next to them.
    """
    return elevation_m + (STANDARD_PRESSURE_HPA - qnh) * BAROMETRIC_SCALE_M_PER_HPA


def pressure_response(
    paired: pl.DataFrame,
    *,
    ground_reference_col: str = "ground_reference_m",
    qnh_col: str = "qnh_hpa",
    group_col: str = "airport_icao",
    min_hours: int = MIN_HOURS,
) -> list[PressureResponse]:
    """Measure the response per airport.

    PER AIRPORT, never pooled. The relationship has an airport-specific
    intercept -- the aerodrome's own elevation, which spans nearly 100 m across
    these four -- so pooling forces one line through several parallel ones and
    blurs the slope toward zero. A pooled figure is not a summary of these; it
    is a different and wrong calculation.
    """
    frame = paired.drop_nulls([ground_reference_col, qnh_col]).with_columns(
        predicted_surface_offset_m(pl.col(qnh_col)).alias("_predicted")
    )

    out: list[PressureResponse] = []
    for key in sorted(frame[group_col].unique().to_list()):
        subset = frame.filter(pl.col(group_col) == key)
        if subset.height < min_hours or subset[qnh_col].n_unique() < 2:
            continue

        variance = subset.select(pl.var(qnh_col)).item()
        if not variance:
            continue

        out.append(
            PressureResponse(
                airport_icao=str(key),
                n_hours=subset.height,
                corr_with_qnh=_scalar(subset.select(pl.corr(ground_reference_col, qnh_col))),
                corr_with_prediction=_scalar(
                    subset.select(pl.corr(ground_reference_col, "_predicted"))
                ),
                slope_m_per_hpa=_scalar(
                    subset.select(pl.cov(ground_reference_col, qnh_col) / pl.var(qnh_col))
                ),
            )
        )
    return out


def assert_sign_consistency(response: PressureResponse, tolerance: float = 1e-6) -> None:
    """The two correlations describe one fact and must be exact opposites.

    `predicted` is an affine transform of QNH with a negative coefficient, so
    correlating against it can only flip the sign -- never change the magnitude.
    If these two ever drift apart in magnitude, something upstream is comparing
    different populations, and reporting either number would be misleading.
    """
    if abs(response.corr_with_prediction + response.corr_with_qnh) > tolerance:
        raise ValueError(
            f"{response.airport_icao}: correlations against QNH "
            f"({response.corr_with_qnh:+.6f}) and against the prediction "
            f"({response.corr_with_prediction:+.6f}) should sum to zero. "
            "They are the same relationship measured through a sign flip."
        )


def to_frame(responses: list[PressureResponse]) -> pl.DataFrame:
    """Report both correlations, each labelled with what it is against."""
    if not responses:
        return pl.DataFrame(
            schema={
                "airport_icao": pl.String,
                "n_hours": pl.Int64,
                "corr_with_qnh": pl.Float64,
                "corr_with_prediction": pl.Float64,
                "slope_m_per_hpa": pl.Float64,
                "slope_error_pct": pl.Float64,
                "signs_are_physical": pl.Boolean,
            }
        )
    return pl.DataFrame(
        [
            {
                "airport_icao": r.airport_icao,
                "n_hours": r.n_hours,
                "corr_with_qnh": round(r.corr_with_qnh, 3),
                "corr_with_prediction": round(r.corr_with_prediction, 3),
                "slope_m_per_hpa": round(r.slope_m_per_hpa, 2),
                "slope_error_pct": round(r.slope_error_pct, 1),
                "signs_are_physical": r.signs_are_physical,
            }
            for r in responses
        ]
    )


def _scalar(frame: pl.DataFrame) -> float:
    value = frame.item()
    return float(value) if isinstance(value, (int, float)) else float("nan")
