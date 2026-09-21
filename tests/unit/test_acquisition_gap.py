"""Acquisition gap measurement.

§22.3 calls the gap a first-class figure precisely because a hole nobody
measured gets mistaken for quiet traffic. These tests pin down what counts, and
more importantly what does not -- an over-eager gap metric that reports missing
data where none is missing would be as misleading as none at all.
"""

from __future__ import annotations

import json
from pathlib import Path

from airops.contracts.spool import OPEN_DIR, SEALED_DIR, encode, seal_marker
from airops.obs.gap import (
    SOURCE_CADENCE_S,
    AcquisitionGap,
    newest_spooled_observation,
    seeded,
)

INTERVAL = 10.0
T0 = 1_656_288_000.0


def gap() -> AcquisitionGap:
    return AcquisitionGap(interval_s=INTERVAL)


# --- what counts --------------------------------------------------------------


def test_polling_on_schedule_is_not_a_gap() -> None:
    """The expected interval is not missing data. A metric that counted it would
    report a permanent gap on a perfectly healthy collector."""
    g = gap()
    g.observe(T0)
    g.observe(T0 + INTERVAL)
    g.observe(T0 + 2 * INTERVAL)
    assert g.total_gap_s == 0.0


def test_a_missed_window_is_the_time_beyond_the_interval() -> None:
    """400 s between observations on a 10 s interval is a 390 s hole, not 400."""
    g = gap()
    g.observe(T0)
    revealed = g.observe(T0 + 400)
    assert revealed == 390.0
    assert g.total_gap_s == 390.0


def test_gaps_accumulate() -> None:
    g = gap()
    g.observe(T0)
    g.observe(T0 + 110)  # +100
    g.observe(T0 + 170)  # +50
    assert g.total_gap_s == 150.0


def test_faster_than_the_interval_never_subtracts() -> None:
    """The counter is monotonic. A burst of quick polls must not pay down a gap
    that genuinely happened."""
    g = gap()
    g.observe(T0)
    g.observe(T0 + 300)
    before = g.total_gap_s
    g.observe(T0 + 300.1)
    assert g.total_gap_s == before


def test_a_clock_stepping_backwards_cannot_shrink_the_total() -> None:
    """NTP corrections happen. A monotonic counter that can decrease is worse
    than no counter, because a dashboard will smooth it into nonsense."""
    g = gap()
    g.observe(T0 + 100)
    before = g.total_gap_s
    g.observe(T0)  # the clock jumped back
    assert g.total_gap_s >= before


def test_polling_faster_than_the_source_is_not_a_gap() -> None:
    """REGRESSION, found on the first real run.

    Measuring against the poll interval alone over-reports. A collector polling
    every 7 s against a source that publishes every 10 s sees consecutive
    timestamps 10 s apart and books 3 s of "gap" on every poll -- a perfectly
    healthy run accumulating missing data that never went missing.

    The tolerance is the larger of the two: polling faster than the source
    publishes cannot reveal data the source never produced.
    """
    fast = AcquisitionGap(interval_s=7.0)
    assert fast.tolerance_s == SOURCE_CADENCE_S

    fast.observe(T0)
    fast.observe(T0 + SOURCE_CADENCE_S)
    fast.observe(T0 + 2 * SOURCE_CADENCE_S)
    assert fast.total_gap_s == 0.0


def test_polling_slower_than_the_source_uses_the_poll_interval() -> None:
    """The mirror. A collector that deliberately polls every 60 s is not missing
    data between polls -- it chose that resolution."""
    slow = AcquisitionGap(interval_s=60.0)
    assert slow.tolerance_s == 60.0

    slow.observe(T0)
    slow.observe(T0 + 60)
    assert slow.total_gap_s == 0.0


# --- what does not count ------------------------------------------------------


def test_the_first_observation_is_never_a_gap() -> None:
    """A cold start has nothing to measure a distance from. Reporting the age of
    the universe as missing data would be worse than reporting nothing."""
    g = gap()
    assert g.observe(T0) == 0.0
    assert g.total_gap_s == 0.0


def test_freshness_is_none_before_anything_arrives() -> None:
    """None, not zero. A collector that has never succeeded is maximally stale,
    and 0 would render on a dashboard as perfectly fresh -- the exact inversion
    of the truth."""
    assert gap().freshness_s(T0) is None


def test_freshness_is_the_age_of_the_last_observation() -> None:
    g = gap()
    g.observe(T0)
    assert g.freshness_s(T0 + 42) == 42.0


def test_freshness_never_goes_negative() -> None:
    g = gap()
    g.observe(T0 + 100)
    assert g.freshness_s(T0) == 0.0


# --- seeding from the spool ---------------------------------------------------


def write_segment(root: Path, directory: str, seq: int, times: list[float]) -> Path:
    path = root / directory / f"seg-{seq:06d}-aaaabbbb.frames"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"".join(encode(json.dumps({"time": t}).encode()) for t in times))
    if directory == SEALED_DIR:
        seal_marker(path).write_text(str(path.stat().st_size))
    return path


def test_an_empty_spool_seeds_nothing(tmp_path: Path) -> None:
    assert newest_spooled_observation(tmp_path) is None
    assert seeded(tmp_path, INTERVAL).last_observation_s is None


def test_the_seed_is_the_newest_record_in_the_spool(tmp_path: Path) -> None:
    write_segment(tmp_path, SEALED_DIR, 0, [T0, T0 + 10])
    write_segment(tmp_path, OPEN_DIR, 1, [T0 + 20, T0 + 30])
    assert newest_spooled_observation(tmp_path) == T0 + 30


def test_downtime_between_runs_is_measured_as_a_gap(tmp_path: Path) -> None:
    """THE reason the seed exists.

    A collector that was off for an hour must report an hour-long gap on its
    next success. The data has the same hole whether the feed was down or nobody
    was listening, and a metric that only counted the former would flatter the
    operator at the data's expense.
    """
    write_segment(tmp_path, SEALED_DIR, 0, [T0])

    restarted = seeded(tmp_path, INTERVAL)
    revealed = restarted.observe(T0 + 3600)

    assert revealed == 3590.0
    assert restarted.total_gap_s == 3590.0


def test_a_restart_with_no_downtime_reports_no_gap(tmp_path: Path) -> None:
    """The mirror. Restarting promptly must not manufacture a gap, or every
    deploy would look like an outage."""
    write_segment(tmp_path, SEALED_DIR, 0, [T0])
    restarted = seeded(tmp_path, INTERVAL)
    assert restarted.observe(T0 + 5) == 0.0


def test_the_seed_reads_data_not_file_times(tmp_path: Path) -> None:
    """mtime moves when a file is copied, touched or restored. The question is
    when an observation was MADE."""
    segment = write_segment(tmp_path, SEALED_DIR, 0, [T0])
    import os

    os.utime(segment, (T0 + 999_999, T0 + 999_999))
    assert newest_spooled_observation(tmp_path) == T0


def test_a_corrupt_segment_does_not_break_seeding(tmp_path: Path) -> None:
    """Recovery handles damage; seeding must not crash on it in the meantime.
    Falling back to an older readable record is better than refusing to start."""
    write_segment(tmp_path, SEALED_DIR, 0, [T0])
    bad = tmp_path / OPEN_DIR / "seg-000001-ccccdddd.frames"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"\xff" * 64)

    assert newest_spooled_observation(tmp_path) == T0


def test_records_without_a_timestamp_are_skipped(tmp_path: Path) -> None:
    path = tmp_path / SEALED_DIR / "seg-000000-aaaabbbb.frames"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        encode(json.dumps({"time": T0}).encode()) + encode(json.dumps({"no": "time"}).encode())
    )
    seal_marker(path).write_text(str(path.stat().st_size))

    assert newest_spooled_observation(tmp_path) == T0
