"""Adapter normalisation tests.

These use small hand-built frames rather than corpus files so they run in
milliseconds and encode the EXACT quirks measured in
docs/measurements/day1_source_inspection.md. Each test names the real-data
observation it defends against.
"""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest

from airops.adapters.normalise import RAW_COLUMNS
from airops.adapters.opensky_sample import OpenSkySampleAdapter, _day_from_filename
from airops.contracts.adapter import BoundingBox, ParseStats

BBOX = BoundingBox(lat_min=49.5, lat_max=54.5, lon_min=3.25, lon_max=8.25)
INGESTED = datetime(2026, 9, 1, 12, 0, 0, tzinfo=UTC)


def raw_frame(**overrides: object) -> pl.DataFrame:
    """One valid raw row, with fields overridable per test."""
    base: dict[str, object] = {
        "time": 1656331200.0,
        "icao24": "484559",
        "lat": 52.5281,
        "lon": 7.7764,
        "velocity": 226.86,
        "heading": 270.0,
        "vertrate": -10.07,
        "callsign": "KLM30Q  ",  # 8-char space padded, as in the corpus
        "onground": "False",  # Python-style string, as in the corpus
        "alert": "False",
        "spi": "False",
        "squawk": "0626",  # octal, leading zero significant
        "baroaltitude": 10187.94,
        "geoaltitude": 10447.02,
        "lastposupdate": 1656331198.674,
        "lastcontact": 1656331200.0,
    }
    base.update(overrides)
    # Explicit schema: a column whose only value is None would otherwise infer as
    # pl.Null and fail to concat with a typed frame in multi-row tests.
    schema = {
        "time": pl.Float64,
        "icao24": pl.Utf8,
        "lat": pl.Float64,
        "lon": pl.Float64,
        "velocity": pl.Float64,
        "heading": pl.Float64,
        "vertrate": pl.Float64,
        "callsign": pl.Utf8,
        "onground": pl.Utf8,
        "alert": pl.Utf8,
        "spi": pl.Utf8,
        "squawk": pl.Utf8,
        "baroaltitude": pl.Float64,
        "geoaltitude": pl.Float64,
        "lastposupdate": pl.Float64,
        "lastcontact": pl.Float64,
    }
    return pl.DataFrame({k: [base[k]] for k in RAW_COLUMNS}, schema=schema)


def normalise(df: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame, int, int, dict[str, int]]:
    return OpenSkySampleAdapter()._to_canonical(df, BBOX, "states_2022-06-27-12.csv.tar", INGESTED)


def test_callsign_is_stripped() -> None:
    canon, *_ = normalise(raw_frame())
    assert canon["callsign"][0] == "KLM30Q"


def test_blank_callsign_becomes_null() -> None:
    canon, *_ = normalise(raw_frame(callsign="        "))
    assert canon["callsign"][0] is None


def test_squawk_keeps_leading_zero() -> None:
    """Parsing squawk as an integer would turn '0626' into 626. It is an octal
    transponder code; the leading zero is significant."""
    canon, *_ = normalise(raw_frame())
    assert canon["squawk"][0] == "0626"


def test_event_time_comes_from_lastposupdate_not_time() -> None:
    """THE most important normalisation. OpenSky carries a position forward for
    up to 300 s after last contact; `time` is the snapshot bucket, not the
    instant the position was valid. Using `time` would invent observations."""
    canon, *_ = normalise(raw_frame())
    assert canon["event_time"][0] == datetime(2022, 6, 27, 11, 59, 58, 674000, tzinfo=UTC)
    assert canon["observed_at"][0] == datetime(2022, 6, 27, 12, 0, 0, tzinfo=UTC)
    assert canon["event_time"][0] < canon["observed_at"][0]


def test_onground_string_becomes_bool() -> None:
    assert normalise(raw_frame(onground="False"))[0]["on_ground"][0] is False
    assert normalise(raw_frame(onground="True"))[0]["on_ground"][0] is True


def test_heading_is_mapped_to_true_track() -> None:
    """OpenSky's README concedes 'heading' is a misnomer for track angle."""
    canon, *_ = normalise(raw_frame())
    assert canon["true_track_deg"][0] == pytest.approx(270.0)


def test_row_outside_bbox_is_filtered_not_quarantined() -> None:
    """Out-of-scope data is valid; conflating it with corrupt data would make
    the quarantine table meaningless."""
    canon, quar, n_bbox, n_quar, _ = normalise(raw_frame(lat=40.0, lon=-3.0))
    assert (canon.height, quar.height, n_bbox, n_quar) == (0, 0, 1, 0)


def test_null_lastposupdate_is_quarantined_with_reason() -> None:
    canon, quar, _, n_quar, reasons = normalise(raw_frame(lastposupdate=None))
    assert canon.height == 0 and n_quar == 1
    assert reasons == {"null_lastposupdate": 1}
    assert quar["reason"][0] == "null_lastposupdate"


def test_quarantine_reasons_sum_to_quarantined_count() -> None:
    """Reasons are priority-assigned, so a row failing several checks is counted
    once. Counting masks independently double-counts and the numbers stop
    reconciling -- a real bug found on Day 1."""
    df = pl.concat([raw_frame(lastposupdate=None, lat=None, lon=None), raw_frame(icao24="ZZZZZZ")])
    _, _, _, n_quar, reasons = normalise(df)
    assert sum(reasons.values()) == n_quar


def test_row_conservation_holds() -> None:
    df = pl.concat([raw_frame(), raw_frame(lat=40.0, lon=-3.0), raw_frame(lastposupdate=None)])
    canon, _, n_bbox, n_quar, _ = normalise(df)
    stats = ParseStats(
        "f",
        rows_in=df.height,
        rows_filtered_bbox=n_bbox,
        rows_quarantined=n_quar,
        rows_out=canon.height,
    )
    stats.check_conservation()  # raises if any row is unaccounted for


def test_day_is_parsed_from_archive_filename() -> None:
    assert _day_from_filename("states_2022-06-27-12.csv.tar").isoformat() == "2022-06-27"


def test_unverified_archives_are_excluded(tmp_path) -> None:
    """A truncated .csv.tar decodes to valid-looking rows up to the cut point,
    so it must be excluded by the .ok marker rather than trusted. Day 1 produced
    three such files from an interrupted fetch."""
    from datetime import date

    d = tmp_path / "2022-06-27"
    d.mkdir(parents=True)
    good = d / "states_2022-06-27-12.csv.tar"
    good.write_bytes(b"x" * 100)
    good.with_suffix(good.suffix + ".ok").write_text("100")

    truncated = d / "states_2022-06-27-13.csv.tar"
    truncated.write_bytes(b"x" * 50)  # no .ok marker

    stale = d / "states_2022-06-27-14.csv.tar"
    stale.write_bytes(b"x" * 70)
    stale.with_suffix(stale.suffix + ".ok").write_text("999")  # marker disagrees with size

    files = OpenSkySampleAdapter(root=tmp_path).local_files(date(2022, 6, 27))
    assert [f.name for f in files] == ["states_2022-06-27-12.csv.tar"]
