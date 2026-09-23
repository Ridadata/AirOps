"""Disk pressure: when the collector stops collecting, and when it starts again.

§22.2 is categorical -- raw is never deleted to reclaim space -- so the only
lever left is whether to keep writing. These tests pin the choice: pause and say
so, rather than write until the filesystem refuses.

Free space is injected rather than simulated. Filling a real disk to test the
boundary would be slow, machine-specific, and would put the test host at risk.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from services.collector.diskguard import (
    BYTES_PER_DAY,
    CRITICAL_BYTES,
    LOW_BYTES,
    DiskGuard,
    DiskState,
)
from tests.unit.test_live_collector import ok, run_with

# Expressed against the thresholds rather than in days. Each threshold is the
# larger of a runway target and an absolute floor, so "thirty days of runway"
# no longer names a state by itself.
PLENTY = LOW_BYTES * 10
SQUEEZED = (CRITICAL_BYTES + LOW_BYTES) // 2  # between the two: LOW
NEARLY_FULL = CRITICAL_BYTES // 2


class FakeDisk(DiskGuard):
    """A guard whose free space the test sets directly."""

    def __init__(self, root: Path, free: int | None, **kwargs: Any) -> None:
        super().__init__(root, **kwargs)
        self.free = free

    def free_bytes(self) -> int | None:
        return self.free


# --- the thresholds themselves ------------------------------------------------


def test_the_thresholds_are_ordered(tmp_path: Path) -> None:
    """A guard whose resume threshold sits at or below its pause threshold can
    never leave CRITICAL, so a transient squeeze becomes a permanent stop."""
    with pytest.raises(ValueError, match="resume_bytes must exceed critical_bytes"):
        DiskGuard(tmp_path, critical_bytes=100, resume_bytes=100)


def test_the_low_warning_is_reachable(tmp_path: Path) -> None:
    """`check` tests critical first, so a critical threshold above the low one
    makes LOW unreachable: the collector would go from OK straight to paused
    with no warning in between. Easy to introduce by raising one floor and
    forgetting the other."""
    with pytest.raises(ValueError, match="LOW warning unreachable"):
        DiskGuard(tmp_path, low_bytes=100, critical_bytes=200, resume_bytes=300)

    assert CRITICAL_BYTES < LOW_BYTES, "the shipped thresholds have this defect"


@pytest.mark.parametrize(
    ("free", "expected"),
    [
        (PLENTY, DiskState.OK),
        (SQUEEZED, DiskState.LOW),
        (NEARLY_FULL, DiskState.CRITICAL),
    ],
)
def test_free_space_maps_to_a_state(tmp_path: Path, free: int, expected: DiskState) -> None:
    assert FakeDisk(tmp_path, free).check().state is expected


def test_the_thresholds_respect_an_absolute_floor(tmp_path: Path) -> None:
    """Runway alone is not enough. Six hours of spool is about 29 MB, and a
    volume with 29 MB free is in trouble for reasons that have nothing to do
    with us -- the rename that seals a segment and the checkpoint append both
    need room."""
    assert CRITICAL_BYTES >= 1024**3, "the pause threshold is below a usable filesystem floor"


def test_low_still_collects(tmp_path: Path) -> None:
    """LOW is a warning, not a stop. Pausing two days early would cost real
    observations to avoid a problem that has not happened."""
    assert FakeDisk(tmp_path, SQUEEZED).check().should_collect


def test_critical_stops_collecting(tmp_path: Path) -> None:
    assert not FakeDisk(tmp_path, NEARLY_FULL).check().should_collect


def test_unmeasurable_free_space_still_collects(tmp_path: Path) -> None:
    """A failure to MEASURE free space is not evidence of pressure. Treating it
    as full would turn a monitoring fault into a data-loss decision -- the same
    rule the metrics layer follows when a probe returns None."""
    reading = FakeDisk(tmp_path, None).check()
    assert reading.state is DiskState.UNKNOWN
    assert reading.should_collect
    assert reading.free_bytes is None
    assert reading.free_days is None, "an unmeasured disk must not report a runway"


# --- hysteresis ---------------------------------------------------------------


def test_recovery_needs_more_headroom_than_the_pause_did(tmp_path: Path) -> None:
    """THE hysteresis property. A single threshold flaps: one segment uploads,
    space crosses back, collection resumes, one segment is written, space
    crosses down again -- and the gap metric fills with noise."""
    guard = FakeDisk(tmp_path, NEARLY_FULL)
    assert guard.check().state is DiskState.CRITICAL

    # Just above the pause threshold, and nowhere near the resume threshold.
    guard.free = guard.critical_bytes + 1
    assert guard.check().state is DiskState.CRITICAL, "resumed at the pause boundary"
    assert not guard.check().should_collect

    guard.free = guard.resume_bytes + 1
    assert guard.check().state is not DiskState.CRITICAL
    assert guard.resumes == 1


def test_a_single_squeeze_is_counted_once(tmp_path: Path) -> None:
    """Staying paused is one event, not one per check. A counter that ticked
    every poll would make a five-minute pause look like a hundred incidents."""
    guard = FakeDisk(tmp_path, NEARLY_FULL)
    for _ in range(10):
        guard.check()
    assert guard.pauses == 1


def test_recovery_into_low_is_reported_as_low(tmp_path: Path) -> None:
    """Resuming does not mean healthy. Landing on OK when a day and a half is
    left would hide the fact that the backlog is still not draining."""
    guard = FakeDisk(tmp_path, NEARLY_FULL)
    guard.check()
    guard.free = SQUEEZED
    assert guard.check().state is DiskState.LOW


# --- what the collector does about it -----------------------------------------


def test_a_critical_disk_pauses_collection(tmp_path: Path) -> None:
    """The point of the whole module. No poll is attempted, nothing is written,
    and the run does not die."""
    guard = FakeDisk(tmp_path, NEARLY_FULL)
    stats = run_with([ok()], tmp_path, duration_s=30.0, guard=guard)

    assert stats.polls_attempted == 0
    assert stats.records_spooled == 0
    assert stats.polls_skipped_disk == 3


def test_a_skipped_poll_is_recorded_not_dropped(tmp_path: Path) -> None:
    """A pause is a known hole in the record. Skipping quietly would leave the
    gap indistinguishable from a period when nothing flew."""
    guard = FakeDisk(tmp_path, NEARLY_FULL)
    stats = run_with([ok()], tmp_path, duration_s=30.0, guard=guard)

    assert stats.failures["disk_critical"] == 3
    assert stats.completeness is None, "no poll was attempted, so there is no ratio"


def test_pausing_does_not_corrupt_the_spool(tmp_path: Path) -> None:
    """The run still seals cleanly. A collector that paused and then left an
    open segment behind would have traded one problem for a worse one."""
    guard = FakeDisk(tmp_path, NEARLY_FULL)
    run_with([ok()], tmp_path, duration_s=30.0, guard=guard)

    assert not list((tmp_path / "open").glob("*.frames")), "an open segment was abandoned"


def test_collection_resumes_once_space_returns(tmp_path: Path) -> None:
    """The pause has to be self-clearing. Requiring a human to restart the
    collector after the backlog drained would make the pause an outage."""

    class Recovering(FakeDisk):
        def __init__(self, root: Path) -> None:
            super().__init__(root, NEARLY_FULL)
            self.checks = 0

        def free_bytes(self) -> int | None:
            self.checks += 1
            # The uploader drains the backlog while collection is paused, so
            # after two checks there is room again -- well above the resume
            # threshold, because anything less would (correctly) stay paused.
            return PLENTY if self.checks > 2 else self.free

    guard = Recovering(tmp_path)
    stats = run_with([ok([["abc", "CALL", "Netherlands"] + [None] * 14])], tmp_path, guard=guard)

    assert stats.polls_skipped_disk == 2, "the pause did not hold"
    assert stats.polls_succeeded > 0, "collection never resumed"


def test_a_healthy_disk_changes_nothing(tmp_path: Path) -> None:
    """The guard is on the hot path of every poll; it must be invisible when
    there is nothing wrong."""
    guard = FakeDisk(tmp_path, PLENTY)
    stats = run_with([ok()], tmp_path, duration_s=30.0, guard=guard)

    assert stats.polls_attempted == 3
    assert stats.polls_succeeded == 3
    assert stats.polls_skipped_disk == 0


def test_the_pause_happens_before_the_request(tmp_path: Path) -> None:
    """Fetching a response we cannot store spends quota to produce nothing, and
    forces the poll to be counted as a success that wrote nothing -- the exact
    accounting error the collector was fixed to avoid."""
    calls = {"n": 0}

    def counting(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json={"time": 1656288000, "states": []})

    guard = FakeDisk(tmp_path, NEARLY_FULL)
    run_with([counting], tmp_path, duration_s=30.0, guard=guard)

    assert calls["n"] == 0, "the feed was called while the disk was critical"


def test_the_runway_is_reported_in_days(tmp_path: Path) -> None:
    """Bytes are not the operator's question. Two days left is actionable;
    3,353,600,000 bytes free is arithmetic homework."""
    reading = FakeDisk(tmp_path, 100 * BYTES_PER_DAY).check()
    assert reading.free_days == pytest.approx(100.0)
    assert "days" in reading.detail


def test_the_critical_message_says_what_is_happening(tmp_path: Path) -> None:
    """An operator reading one line must learn that collection stopped, that
    uploads did not, and what has to happen before it resumes."""
    detail = FakeDisk(tmp_path, NEARLY_FULL).check().detail
    assert "PAUSED" in detail
    assert "upload" in detail.lower()


def test_the_guard_never_deletes_anything() -> None:
    """§22.2 is categorical: raw is never deleted to reclaim space. The guard
    reads the filesystem and nothing more."""
    source = Path("services/collector/diskguard.py").read_text(encoding="utf-8")
    for forbidden in ("unlink", "rmtree", "remove("):
        assert forbidden not in source, f"the disk guard references {forbidden}"


def test_a_paused_collector_still_leaves_the_backlog_alone(tmp_path: Path) -> None:
    """The backlog is the reason the disk is full, and it is also the data. A
    pause must not become a cleanup."""
    sealed = tmp_path / "sealed"
    sealed.mkdir(parents=True)
    victim = sealed / "seg-000000-deadbeef.frames"
    victim.write_bytes(json.dumps({"keep": "me"}).encode())

    guard = FakeDisk(tmp_path, NEARLY_FULL)
    run_with([ok()], tmp_path, duration_s=30.0, guard=guard)

    assert victim.exists(), "a pending segment was removed under disk pressure"


def test_the_collector_suite_does_not_depend_on_the_hosts_free_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REGRESSION, found the hard way.

    Wiring the guard into the poll loop made every collector test read the
    HOST's free space. On a developer machine that had dropped below the
    critical threshold, collection paused and tests named after user agents and
    bounding boxes failed for a reason nothing in them mentioned.

    A unit test must not depend on the disk it runs on. This drives the case by
    telling the filesystem there is nothing left.
    """
    import shutil

    monkeypatch.setattr(
        shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(total=1, used=1, free=0)
    )

    stats = run_with([ok()], tmp_path, duration_s=30.0)

    assert stats.polls_attempted == 3, "the default guard is reading the real filesystem"
    assert stats.polls_skipped_disk == 0
