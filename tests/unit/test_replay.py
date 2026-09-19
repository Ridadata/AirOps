"""Replay's rendering and its determinism claim.

These are unit tests: `checksum`, `render` and `timeline_table` are pure
functions of a DataFrame, so they need no database and run in the fast job. The
end-to-end "two replays of a real airport-day are byte-identical" lives in
tests/integration, because that one genuinely needs the corpus.

The property this file exists to protect is the same one the whole project does:
a missing measurement must be distinguishable from a measured zero, in the
rendering AND in the digest that claims to fingerprint it.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime

import polars as pl
import pytest

from airops.cli.replay import (
    ABSENT,
    BANNER,
    SPEED_MAX,
    checksum,
    cmd_replay,
    render,
    timeline_table,
)

DAY = date(2022, 6, 27)


def timeline(**overrides: object) -> pl.DataFrame:
    """One interval, fully measured unless a test removes something."""
    row: dict[str, object] = {
        "interval_start": datetime(2022, 6, 27, 13, 30),
        "arrivals_landed": 4,
        "n_asma_samples": 4,
        "asma_coverage": 1.0,
        "median_transit_s": 749.1,
        "mean_additional_asma_s": 84.2,
        "p90_additional_asma_s": 157.8,
        "n_fallback_reference": 0,
        "metar_matched": True,
        "visibility_m": 10000,
        "ceiling_ft": None,
        "wind_dir_deg": 130.0,
        "wind_speed_kt": 4,
        "is_cavok": True,
        "qnh_hpa": 1015.0,
        "metar_age_s": 300,
    }
    row.update(overrides)
    return pl.DataFrame([row])


# --- the digest ---------------------------------------------------------------


def test_the_same_timeline_hashes_the_same_way() -> None:
    assert checksum(timeline()) == checksum(timeline())


def test_a_changed_value_changes_the_digest() -> None:
    """Otherwise the checksum cannot support the claim printed beside it."""
    assert checksum(timeline()) != checksum(timeline(arrivals_landed=5))


def test_a_null_hashes_differently_from_a_zero() -> None:
    """THE property. A digest that cannot tell "not measured" from "measured
    zero" would certify exactly the bug this project is built to prevent -- and
    it would do so while looking like rigour."""
    absent = checksum(timeline(mean_additional_asma_s=None))
    zero = checksum(timeline(mean_additional_asma_s=0.0))
    assert absent != zero


def test_row_order_is_part_of_the_digest() -> None:
    """The query orders by interval. If the digest ignored order it would hide a
    regression in that ORDER BY, and the printed timeline would be scrambled
    while the checksum still matched."""
    first = timeline(interval_start=datetime(2022, 6, 27, 13, 30))
    second = timeline(interval_start=datetime(2022, 6, 27, 14, 0))
    assert checksum(pl.concat([first, second])) != checksum(pl.concat([second, first]))


# --- rendering absence --------------------------------------------------------


def test_an_absent_measurement_renders_as_absent_not_zero() -> None:
    rows = timeline_table(timeline(mean_additional_asma_s=None, median_transit_s=None))
    body = rows[-1]
    assert ABSENT in body
    assert "0.0" not in body


def test_a_measured_zero_still_renders_as_zero() -> None:
    """The mirror of the rule. Hiding a real zero behind a dash would be the
    same failure wearing the opposite coat."""
    body = timeline_table(timeline(n_fallback_reference=0, asma_coverage=0.0))[-1]
    assert "0%" in body
    assert body.split()[7] == "0"


def test_calm_wind_keeps_its_speed_when_the_bearing_is_missing() -> None:
    """Direction and speed are separately nullable -- calm wind is reported with
    no bearing -- so a missing direction must not erase the speed."""
    body = timeline_table(timeline(wind_dir_deg=None))[-1]
    assert "4kt" in body


def test_every_row_is_rendered() -> None:
    """The polars repr truncated to five rows, which is not evidence."""
    frame = pl.concat(
        [timeline(interval_start=datetime(2022, 6, 27, 0, m)) for m in (0, 15, 30, 45)]
    )
    rows = timeline_table(frame)
    assert len(rows) == 4 + 2  # four intervals, plus header and rule


# --- the report ---------------------------------------------------------------


def test_the_replay_is_labelled_as_historical() -> None:
    """The corpus is 2022. A reader who takes it for live operations misreads
    every number on the page."""
    text = render(timeline(), "EHAM", DAY, "Amsterdam Airport Schiphol")
    assert BANNER in text
    assert "Not live" in text


def test_coverage_is_computed_from_totals_not_averaged() -> None:
    """A mean of per-interval ratios weights a quiet interval like a busy one,
    which is not the coverage of the day."""
    busy = timeline(arrivals_landed=100, n_asma_samples=100, asma_coverage=1.0)
    quiet = timeline(
        interval_start=datetime(2022, 6, 27, 14, 0),
        arrivals_landed=1,
        n_asma_samples=0,
        asma_coverage=0.0,
    )
    text = render(pl.concat([busy, quiet]), "EHAM", DAY, None)
    # 100 of 101, not the 50% an average of 1.0 and 0.0 would give.
    assert "100 of 101" in text
    assert "99.0%" in text


def test_an_empty_timeline_is_a_statement_not_an_error() -> None:
    """No arrivals is a real answer about the corpus and must not read as a
    failure -- nor as zero arrivals that were somehow measured."""
    text = render(timeline().clear(), "EHAM", DAY, None)
    assert "No intervals stored" in text
    assert "not an error" in text
    assert BANNER in text


def test_an_empty_timeline_still_has_a_checksum() -> None:
    """So that "nothing here" is reproducible too."""
    assert checksum(timeline().clear()) == checksum(timeline().clear())


# --- the speed flag -----------------------------------------------------------


def test_only_max_speed_is_accepted(capsys: pytest.CaptureFixture[str]) -> None:
    """A --speed 60 that silently ran at max would be worse than no flag."""
    args = argparse.Namespace(airport="EHAM", day=DAY.isoformat(), speed="60")
    assert cmd_replay(args) == 2
    out = capsys.readouterr().out
    assert "not available" in out
    assert SPEED_MAX in out


def test_the_refusal_explains_itself(capsys: pytest.CaptureFixture[str]) -> None:
    """The flag was cut on purpose; the error says why rather than just no."""
    cmd_replay(argparse.Namespace(airport="EHAM", day=DAY.isoformat(), speed="1"))
    assert "deliberately" in capsys.readouterr().out


def test_an_unknown_airport_lists_the_configured_ones(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = argparse.Namespace(airport="KJFK", day=DAY.isoformat(), speed=SPEED_MAX)
    assert cmd_replay(args) == 1
    out = capsys.readouterr().out
    assert "KJFK" in out
    assert "EHAM" in out
