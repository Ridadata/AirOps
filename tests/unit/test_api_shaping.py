"""API response semantics.

These test the rules that make the numbers safe to display, not the arithmetic:
that a missing measurement stays missing, that coverage travels with its
numerator, that an abstention is not rendered as an answer, and that a passing
headline cannot hide a failing airport.

No database. The shaping layer is pure, which is the whole reason CI can check
any of this -- an API whose semantics are only exercised against a live
ClickHouse has semantics that are never exercised.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

from services.api import shaping

NOW = datetime(2026, 9, 5, 12, 0, tzinfo=UTC)
DAY = date(2022, 6, 27)


def interval_row(**overrides: object) -> dict:
    base = {
        "interval_start": datetime(2022, 6, 27, 6, 0, tzinfo=UTC),
        "arrivals_landed": 13,
        "n_asma_samples": 13,
        "mean_additional_asma_s": 191.1,
        "p90_additional_asma_s": 343.9,
        "median_transit_s": 900.0,
        "asma_coverage": 1.0,
        "n_fallback_reference": 0,
        "metar_matched": True,
        "visibility_m": 10000,
        "ceiling_ft": None,
        "wind_dir_deg": 90,
        "wind_speed_kt": 2,
        "wind_gust_kt": None,
        "is_cavok": False,
        "significant_wx": None,
        "qnh_hpa": 1015.0,
        "metar_age_s": 300,
    }
    return {**base, **overrides}


# --- absence is never zero ---------------------------------------------------


def test_missing_additional_asma_stays_null() -> None:
    """Zero would claim every arrival landed exactly at its reference time."""
    result = shaping.interval_from_row(
        interval_row(mean_additional_asma_s=None, p90_additional_asma_s=None, n_asma_samples=0)
    )
    assert result.mean_additional_asma_s is None
    assert result.p90_additional_asma_s is None


def test_zero_additional_asma_is_preserved_as_zero() -> None:
    """The mirror of the rule above: a real zero must survive, or the API can
    never say "exactly at reference"."""
    result = shaping.interval_from_row(interval_row(mean_additional_asma_s=0.0))
    assert result.mean_additional_asma_s == 0.0


def test_unmatched_weather_nulls_every_field() -> None:
    """An unmatched ASOF join carries column DEFAULTS, not nulls -- that is how
    a METAR age of 1.66 billion seconds once reached a report. The gate is
    applied here as well as in SQL."""
    result = shaping.interval_from_row(
        interval_row(metar_matched=False, visibility_m=0, ceiling_ft=0, metar_age_s=1_655_684_100)
    )
    assert result.weather.matched is False
    assert result.weather.visibility_m is None
    assert result.weather.ceiling_ft is None
    assert result.weather.metar_age_s is None


def test_zero_visibility_survives_when_weather_matched() -> None:
    """0 m visibility is fog, and must not be swallowed by the absence rule."""
    result = shaping.interval_from_row(interval_row(visibility_m=0))
    assert result.weather.matched is True
    assert result.weather.visibility_m == 0


def test_absent_ceiling_is_null_not_zero() -> None:
    """A missing ceiling means clear sky; a ceiling of 0 ft means the airport is
    closed. Opposite conditions."""
    assert shaping.interval_from_row(interval_row(ceiling_ft=None)).weather.ceiling_ft is None


# --- coverage travels with the number ----------------------------------------


def test_daily_coverage_is_recomputed_not_averaged() -> None:
    """Averaging per-interval ratios weights a quarter hour with 2 arrivals the
    same as one with 17. Coverage is samples over arrivals, computed once."""
    rows = [
        interval_row(arrivals_landed=2, n_asma_samples=2, asma_coverage=1.0),
        interval_row(arrivals_landed=17, n_asma_samples=8, asma_coverage=0.47),
    ]
    totals = shaping.totals_from_intervals([shaping.interval_from_row(r) for r in rows])
    assert totals.arrivals_landed == 19
    assert totals.n_asma_samples == 10
    assert totals.asma_coverage == round(10 / 19, 4)
    # The naive average of 1.0 and 0.47 would be 0.735, which is a different
    # and more flattering number.
    assert totals.asma_coverage < 0.735


def test_coverage_with_no_arrivals_is_null_not_one() -> None:
    """A ratio with an empty denominator is undefined, not perfect."""
    totals = shaping.totals_from_intervals([])
    assert totals.asma_coverage is None
    assert totals.arrivals_landed == 0


def test_intervals_without_weather_are_counted() -> None:
    rows = [interval_row(), interval_row(metar_matched=False), interval_row(metar_matched=False)]
    totals = shaping.totals_from_intervals([shaping.interval_from_row(r) for r in rows])
    assert totals.intervals_without_weather == 2
    assert totals.intervals_present == 3


def test_timeline_carries_provenance_and_corpus_version() -> None:
    """A published additional-ASMA figure without the corpus that produced it
    cannot be reproduced later."""
    result = shaping.timeline("EHAM", DAY, [interval_row()], NOW, "ac8245adda782f4e")
    assert result.provenance.reference_corpus_version == "ac8245adda782f4e"
    assert result.provenance.source == "clickhouse"
    assert result.provenance.method_versions


# --- airport state -----------------------------------------------------------


def test_state_takes_the_last_interval_not_the_first() -> None:
    early = interval_row(interval_start=datetime(2022, 6, 27, 6, 0, tzinfo=UTC))
    late = interval_row(interval_start=datetime(2022, 6, 27, 22, 0, tzinfo=UTC))
    state = shaping.airport_state("EHAM", DAY, [early, late], NOW)
    assert state.latest is not None
    assert state.latest.interval_start.hour == 22


def test_state_with_no_intervals_is_null_rather_than_fabricated() -> None:
    state = shaping.airport_state("EHAM", DAY, [], NOW)
    assert state.latest is None
    assert state.totals.arrivals_landed == 0
    assert state.totals.asma_coverage is None


# --- abstention is not an answer ---------------------------------------------


def test_abstained_runway_becomes_null_with_its_reason() -> None:
    """Storage uses an empty string for "the assigner declined to choose". An
    empty string in a UI renders as a blank cell that looks like a bug; null
    plus a reason is an honest answer."""
    event = shaping.event_from_row(
        {
            "event_type": "touchdown",
            "event_time": datetime(2022, 6, 27, 6, 0, tzinfo=UTC),
            "runway_ident": "",
            "runway_physical": "",
            "runway_reason": "margin_too_small",
        }
    )
    assert event.runway_ident is None
    assert event.runway_physical is None
    assert event.runway_reason == "margin_too_small"


def test_assigned_runway_is_preserved() -> None:
    event = shaping.event_from_row(
        {
            "event_type": "touchdown",
            "event_time": datetime(2022, 6, 27, 6, 0, tzinfo=UTC),
            "runway_ident": "18R",
            "runway_physical": "18R/36L",
            "runway_reason": "ok",
        }
    )
    assert event.runway_ident == "18R"


def test_flight_without_a_transit_reports_the_reason_not_a_zero() -> None:
    asma = shaping.asma_from_row(
        {"status": "no_asma_entry", "transit_s": None, "additional_asma_s": None}
    )
    assert asma is not None
    assert asma.status == "no_asma_entry"
    assert asma.transit_s is None
    assert asma.additional_asma_s is None


def test_flight_with_no_asma_row_at_all_is_null() -> None:
    assert shaping.asma_from_row(None) is None


# --- trajectory --------------------------------------------------------------


def test_trajectory_carries_gap_and_coverage_so_holes_can_be_drawn() -> None:
    """Points are returned as observed, with no interpolation. A renderer needs
    the gap size to show a hole rather than a straight line through it."""
    leg = {"leg_id": "l1", "max_gap_s": 420, "coverage_ratio": 0.83}
    points = [
        {
            "event_time": datetime(2022, 6, 27, 6, 0, tzinfo=UTC),
            "latitude": 52.3,
            "longitude": 4.7,
            "baro_altitude_m": 900.0,
            "velocity_ms": 120.0,
            "vertical_rate_ms": -5.0,
            "on_ground": False,
        }
    ]
    result = shaping.trajectory(leg, points, NOW)
    assert result.max_gap_s == 420
    assert result.coverage_ratio == 0.83
    assert result.n_points == 1


def test_trajectory_altitude_absence_is_preserved() -> None:
    leg = {"leg_id": "l1", "max_gap_s": None, "coverage_ratio": None}
    points = [
        {
            "event_time": datetime(2022, 6, 27, 6, 0, tzinfo=UTC),
            "latitude": 52.3,
            "longitude": 4.7,
            "baro_altitude_m": None,
            "on_ground": True,
        }
    ]
    result = shaping.trajectory(leg, points, NOW)
    assert result.points[0].baro_altitude_m is None


# --- validation --------------------------------------------------------------


def metric_row(**overrides: object) -> dict:
    base = {
        "tier": "B1",
        "day": DAY,
        "scope": "EHAM",
        "metric": "ratio_nm",
        "value": 0.98,
        "n": 635,
        "passed": True,
        "method_version": "tier-b1-v1",
        "computed_at": datetime(2026, 9, 5, 10, 0, tzinfo=UTC),
    }
    return {**base, **overrides}


def test_one_failing_airport_fails_the_tier() -> None:
    """THE case that matters. On one corpus day the median ratio looked fine
    while a single airport sat below the pre-registered floor. A headline that
    hides that is worse than no headline."""
    summary = shaping.validation_summary(
        [
            metric_row(scope="EHAM", passed=True),
            metric_row(scope="EDDK", value=0.843, passed=False),
            metric_row(scope="all", metric="median_ratio_nm", value=0.9827, passed=True),
        ],
        NOW,
    )
    (tier,) = summary.tiers
    assert tier.gate_passed is False


def test_all_passing_metrics_pass_the_tier() -> None:
    summary = shaping.validation_summary([metric_row(scope="EHAM"), metric_row(scope="EDDL")], NOW)
    assert summary.tiers[0].gate_passed is True


def test_descriptive_metrics_carry_no_verdict() -> None:
    """A tier of purely descriptive numbers has no gate, and must not be shown
    as passing just because nothing failed."""
    summary = shaping.validation_summary(
        [metric_row(metric="median_dt_s", value=4.5, passed=None)], NOW
    )
    assert summary.tiers[0].gate_passed is None
    assert summary.tiers[0].metrics[0].passed is None


def test_tiers_and_days_are_grouped_separately() -> None:
    summary = shaping.validation_summary(
        [
            metric_row(tier="A", day=date(2022, 6, 20)),
            metric_row(tier="A", day=date(2022, 6, 27)),
            metric_row(tier="B1", day=date(2022, 6, 27)),
        ],
        NOW,
    )
    assert len(summary.tiers) == 3
    assert {(t.tier, t.day) for t in summary.tiers} == {
        ("A", date(2022, 6, 20)),
        ("A", date(2022, 6, 27)),
        ("B1", date(2022, 6, 27)),
    }


def test_caveats_are_always_attached() -> None:
    """The limits ship with the numbers. A screen cannot render the figures and
    silently drop what they cannot prove."""
    summary = shaping.validation_summary([metric_row()], NOW)
    assert summary.caveats
    joined = " ".join(summary.caveats).lower()
    assert "agreement" in joined
    assert "upper bound" in joined


def test_empty_validation_still_returns_caveats() -> None:
    summary = shaping.validation_summary([], NOW)
    assert summary.tiers == []
    assert summary.caveats
