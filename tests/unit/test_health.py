"""What `airops health` reports, and why it reports it from disk.

The case worth checking is the collector that is **not running**. A health
surface that read the process's memory could only describe a live process, which
is the one situation nobody needs to ask about. Everything here is built from a
spool directory and a checkpoint, so the assertions below hold for a collector
that is running, wedged or dead.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from services.collector.diskguard import CRITICAL_BYTES, LOW_BYTES
from services.collector.health import (
    FRESHNESS_DEGRADED_S,
    FRESHNESS_UNHEALTHY_S,
    PENDING_AGE_DEGRADED_S,
    PENDING_AGE_UNHEALTHY_S,
    Status,
    collector_health,
)
from services.collector.spool import Spool
from tests.unit.test_disk_pressure import FakeDisk

NOW = 1_700_000_000.0


def spool_with(root: Path, *, sealed: int = 0, observed_at: float | None = None) -> None:
    """Build a spool on disk: `sealed` sealed segments, none of them uploaded."""
    spool = Spool(root)
    for i in range(sealed):
        spool.append(json.dumps({"time": (observed_at or NOW) - i, "n": i}).encode())
        spool.seal()
    if sealed == 0:
        # Still create the directory structure, as a started collector would.
        spool.append(json.dumps({"time": observed_at or NOW}).encode())


def age(root: Path, name_glob: str, seconds: float) -> None:
    """Backdate a file, so a test can describe a wait without taking one."""
    import os

    for path in (root / "sealed").glob(name_glob):
        os.utime(path, (NOW - seconds, NOW - seconds))


def check(health: Any, name: str) -> Any:
    return next(c for c in health.checks if c.name == name)


def healthy_disk(root: Path) -> FakeDisk:
    return FakeDisk(root, LOW_BYTES * 10)


# --- the six questions --------------------------------------------------------


def test_every_question_is_answered(tmp_path: Path) -> None:
    """All six, every time. A check that vanished when it had nothing to say
    would leave an operator unable to tell 'fine' from 'not looked at'."""
    spool_with(tmp_path, sealed=1)
    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    assert {c.name for c in health.checks} == {
        "polling",
        "spool",
        "disk",
        "pending_segments",
        "checkpoint_lag",
        "oldest_pending_age",
        "object_store",
    }


def test_a_healthy_collector_reports_ok(tmp_path: Path) -> None:
    class Up:
        def head_bucket(self, **_: object) -> None:
            return None

    spool_with(tmp_path, sealed=1, observed_at=NOW - 5)
    health = collector_health(
        tmp_path, bucket="airops-raw", client=Up(), now=NOW, guard=healthy_disk(tmp_path)
    )

    assert health.status is Status.OK
    assert health.exit_code == 0


def test_local_only_is_not_reported_as_fully_healthy(tmp_path: Path) -> None:
    """With no bucket, everything on this host is the only copy. That is a
    legitimate configuration and a poor thing to be unaware of, so it holds the
    overall status at UNKNOWN -- visible, but not an alarm."""
    spool_with(tmp_path, sealed=1, observed_at=NOW - 5)
    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    assert health.status is Status.UNKNOWN
    assert health.exit_code == 0, "a deliberate local-only run must not page anyone"


# --- polling ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("silence", "expected"),
    [
        (5.0, Status.OK),
        (FRESHNESS_DEGRADED_S + 1, Status.DEGRADED),
        (FRESHNESS_UNHEALTHY_S + 1, Status.UNHEALTHY),
    ],
)
def test_polling_is_judged_by_the_newest_observation(
    tmp_path: Path, silence: float, expected: Status
) -> None:
    spool_with(tmp_path, sealed=1, observed_at=NOW - silence)
    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))
    assert check(health, "polling").status is expected


def test_a_collector_that_has_never_run_is_unknown_not_broken(tmp_path: Path) -> None:
    """A fresh install and a deleted spool must not look the same. Only the
    second deserves an alarm."""
    health = collector_health(tmp_path / "nothing-here", now=NOW)

    assert check(health, "spool").status is Status.UNKNOWN
    assert health.exit_code == 0, "a fresh install must not page anyone"


def test_a_spool_missing_its_innards_is_unhealthy(tmp_path: Path) -> None:
    """The root exists and open/ or sealed/ does not: something removed them
    underneath a collector that expects to write there."""
    tmp_path.mkdir(exist_ok=True)
    (tmp_path / "open").mkdir()
    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    assert check(health, "spool").status is Status.UNHEALTHY
    assert health.exit_code == 2


# --- the backlog --------------------------------------------------------------


def test_pending_counts_only_what_the_checkpoint_does_not_confirm(tmp_path: Path) -> None:
    """The checkpoint is the authority on what is off the host -- not the
    presence of the file, which lingers through the grace period on purpose."""
    spool_with(tmp_path, sealed=3)
    sealed = sorted((tmp_path / "sealed").glob("*.frames"))
    (tmp_path / "checkpoint.jsonl").write_text(
        json.dumps({"segment": sealed[0].name, "key": "k", "bytes": 1}) + "\n"
    )

    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))
    assert check(health, "pending_segments").value == 2
    assert check(health, "checkpoint_lag").value == 2


@pytest.mark.parametrize(
    ("waited", "expected"),
    [
        (60.0, Status.OK),
        (PENDING_AGE_DEGRADED_S + 1, Status.DEGRADED),
        (PENDING_AGE_UNHEALTHY_S + 1, Status.UNHEALTHY),
    ],
)
def test_a_stalled_backlog_escalates(tmp_path: Path, waited: float, expected: Status) -> None:
    """Degraded means the uploader is behind; unhealthy means it has stopped and
    the only copy of that data is on one disk."""
    spool_with(tmp_path, sealed=1)
    age(tmp_path, "*.frames", waited)

    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))
    assert check(health, "oldest_pending_age").status is expected


def test_no_backlog_is_not_an_age_of_zero(tmp_path: Path) -> None:
    """Absence is not zero. A gauge reading 0 next to a real age would suggest
    something had been waiting and had just arrived."""
    spool_with(tmp_path, sealed=0)
    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    oldest = check(health, "oldest_pending_age")
    assert oldest.value is None
    assert oldest.status is Status.OK


def test_the_pending_thresholds_follow_the_rotation_window() -> None:
    """Written as multiples of the window, not as numbers. Changing rotation
    from fifteen minutes to five must not leave these describing the old
    policy -- which is exactly what a hard-coded 900 would have done."""
    from services.collector.spool import MAX_SEGMENT_SECONDS

    assert PENDING_AGE_DEGRADED_S > MAX_SEGMENT_SECONDS, "one window is normal, not degraded"
    assert PENDING_AGE_UNHEALTHY_S > PENDING_AGE_DEGRADED_S


# --- the disk -----------------------------------------------------------------


def test_disk_pressure_shows_up_as_health(tmp_path: Path) -> None:
    """A paused collector is not a healthy one, whatever the other checks say."""
    spool_with(tmp_path, sealed=0, observed_at=NOW)
    health = collector_health(tmp_path, now=NOW, guard=FakeDisk(tmp_path, CRITICAL_BYTES // 2))

    assert check(health, "disk").status is Status.UNHEALTHY
    assert health.status is Status.UNHEALTHY


def test_a_low_disk_is_degraded_not_unhealthy(tmp_path: Path) -> None:
    """Two days of runway needs attention, not an incident. Conflating the two
    is how an operator learns to ignore the amber one."""
    spool_with(tmp_path, sealed=0, observed_at=NOW)
    health = collector_health(
        tmp_path, now=NOW, guard=FakeDisk(tmp_path, (CRITICAL_BYTES + LOW_BYTES) // 2)
    )

    assert check(health, "disk").status is Status.DEGRADED
    assert health.exit_code == 1


# --- the object store ---------------------------------------------------------


def test_the_remote_is_not_probed_unless_asked(tmp_path: Path) -> None:
    """A health command that always crossed the network would be slow, would
    fail offline, and would make a local question depend on someone else."""
    spool_with(tmp_path, sealed=0)
    health = collector_health(tmp_path, bucket="airops-raw", now=NOW, guard=healthy_disk(tmp_path))

    assert check(health, "object_store").status is Status.UNKNOWN


def test_an_unreachable_store_is_degraded_not_unhealthy(tmp_path: Path) -> None:
    """An unreachable store does not lose data: the backlog grows and uploads
    resume. What turns it into a real problem is the disk, and the disk has its
    own check."""

    class Down:
        def head_bucket(self, **_: object) -> None:
            raise ConnectionError("no route to host")

    spool_with(tmp_path, sealed=0, observed_at=NOW)
    health = collector_health(
        tmp_path, bucket="airops-raw", client=Down(), now=NOW, guard=healthy_disk(tmp_path)
    )

    assert check(health, "object_store").status is Status.DEGRADED
    assert health.status is Status.DEGRADED


def test_no_bucket_is_stated_rather_than_assumed(tmp_path: Path) -> None:
    """Local-only is a legitimate configuration and a dangerous default to be
    unaware of. It is reported, not silently treated as fine."""
    spool_with(tmp_path, sealed=0)
    detail = check(collector_health(tmp_path, now=NOW), "object_store").detail
    assert "local" in detail.lower()


def test_a_reachable_store_is_ok(tmp_path: Path) -> None:
    class Up:
        def head_bucket(self, **_: object) -> None:
            return None

    spool_with(tmp_path, sealed=0, observed_at=NOW)
    health = collector_health(
        tmp_path, bucket="airops-raw", client=Up(), now=NOW, guard=healthy_disk(tmp_path)
    )
    assert check(health, "object_store").status is Status.OK


# --- how the answers combine --------------------------------------------------


def test_the_worst_check_decides(tmp_path: Path) -> None:
    """Averaging would let one catastrophic check hide behind five healthy
    ones. Health is the worst thing that is true, not the mean of them."""
    spool_with(tmp_path, sealed=1, observed_at=NOW - FRESHNESS_UNHEALTHY_S - 1)
    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    assert health.status is Status.UNHEALTHY
    assert any(c.status is Status.OK for c in health.checks), "the test is not exercising a mix"


def test_unknown_does_not_outrank_a_real_problem(tmp_path: Path) -> None:
    """UNKNOWN sits between OK and DEGRADED. Ranking it above a real failure
    would let an unprobed store mask a stalled backlog."""
    spool_with(tmp_path, sealed=1, observed_at=NOW)
    age(tmp_path, "*.frames", PENDING_AGE_UNHEALTHY_S + 1)

    health = collector_health(tmp_path, bucket="airops-raw", now=NOW, guard=healthy_disk(tmp_path))
    assert check(health, "object_store").status is Status.UNKNOWN
    assert health.status is Status.UNHEALTHY


def test_exit_codes_carry_the_severity(tmp_path: Path) -> None:
    """So a supervisor or a cron check can branch without parsing anything."""
    from services.collector.health import Health

    assert Health(Status.OK).exit_code == 0
    assert Health(Status.UNKNOWN).exit_code == 0
    assert Health(Status.DEGRADED).exit_code == 1
    assert Health(Status.UNHEALTHY).exit_code == 2


def test_health_is_json_serialisable(tmp_path: Path) -> None:
    """`--json` has to survive a pipe into jq. Enum members do not."""
    spool_with(tmp_path, sealed=1)
    payload = json.dumps(
        collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path)).as_dict()
    )

    assert json.loads(payload)["status"] in {s.value for s in Status}


def test_health_does_not_need_a_running_collector(tmp_path: Path) -> None:
    """THE property. Everything is derived from the spool on disk, so a dead
    collector is described accurately rather than not described at all."""
    spool_with(tmp_path, sealed=2, observed_at=NOW - FRESHNESS_UNHEALTHY_S - 1)
    age(tmp_path, "*.frames", PENDING_AGE_UNHEALTHY_S + 1)

    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    assert health.status is Status.UNHEALTHY
    assert check(health, "polling").status is Status.UNHEALTHY
    assert check(health, "pending_segments").value == 2
    assert check(health, "oldest_pending_age").status is Status.UNHEALTHY


def test_health_writes_nothing_it_does_not_clean_up(tmp_path: Path) -> None:
    """The writability probe is a real write. It must not leave litter in a
    directory the uploader scans, or the probe becomes a phantom segment."""
    spool_with(tmp_path, sealed=1)
    before = sorted(p.name for p in tmp_path.rglob("*"))

    collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    assert sorted(p.name for p in tmp_path.rglob("*")) == before


# --- the gauge the dashboard and the monitor both read ------------------------


def test_the_gauge_and_the_exit_code_are_the_same_number(tmp_path: Path) -> None:
    """One function, two consumers. `airops health` returns the rank as an exit
    code and the collector exports it as a gauge, so a monitor firing at 3 and a
    command exiting 2 can never mean different things."""
    spool_with(tmp_path, sealed=1, observed_at=NOW - FRESHNESS_UNHEALTHY_S - 1)
    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path))

    assert health.status.rank == 3
    assert health.exit_code == 2, "exit codes compress unknown into ok; the rank does not"


def test_the_ranks_are_ordered_so_one_threshold_separates_them() -> None:
    """The monitor pages at >= 3 and nothing else. That only works while
    unhealthy is the largest rank and degraded sits strictly below it."""
    assert Status.OK.rank < Status.UNKNOWN.rank < Status.DEGRADED.rank < Status.UNHEALTHY.rank
    assert Status.UNHEALTHY.rank == 3


def test_the_metrics_path_does_not_write_to_the_spool(tmp_path: Path) -> None:
    """The gauge is read every export interval. A writability probe there would
    add a write to a directory the uploader scans, to learn what the collector's
    last append already proved."""
    spool_with(tmp_path, sealed=1)
    before = sorted(p.name for p in tmp_path.rglob("*"))

    health = collector_health(tmp_path, now=NOW, guard=healthy_disk(tmp_path), probe_write=False)

    assert sorted(p.name for p in tmp_path.rglob("*")) == before
    assert check(health, "spool").status is Status.OK
    assert "not probed" in check(health, "spool").detail, "the caller is not told what was skipped"


def test_a_paused_collector_reports_unhealthy_through_the_gauge(tmp_path: Path) -> None:
    """The disk-pressure state reaches the monitor through health rather than
    through its own alert. Monitor B pages while there is still headroom; this
    is what fires once collection has actually stopped."""
    from services.collector.diskguard import CRITICAL_BYTES

    spool_with(tmp_path, sealed=0, observed_at=NOW)
    guard = FakeDisk(tmp_path, CRITICAL_BYTES // 2)
    health = collector_health(tmp_path, now=NOW, guard=guard, probe_write=False)

    assert health.status.rank == 3


def test_the_gauge_reuses_the_collectors_guard(tmp_path: Path) -> None:
    """A fresh guard would have forgotten the hysteresis and would report a
    healthy disk while collection was still paused -- the dashboard would show
    green through the one event it exists to make visible."""
    from services.collector.diskguard import CRITICAL_BYTES, DiskState

    spool_with(tmp_path, sealed=0, observed_at=NOW)
    guard = FakeDisk(tmp_path, CRITICAL_BYTES // 2)
    guard.check()

    # Space came back, but not enough to resume. The guard is still paused.
    guard.free = CRITICAL_BYTES + 1
    assert guard.check().state is DiskState.CRITICAL

    shared = collector_health(tmp_path, now=NOW, guard=guard, probe_write=False)
    fresh = collector_health(tmp_path, now=NOW, guard=FakeDisk(tmp_path, CRITICAL_BYTES + 1))

    assert shared.status.rank == 3, "the shared guard lost the pause"
    assert fresh.status.rank < 3, (
        "the fixture no longer distinguishes the two; the point is that a fresh guard "
        "reads the same free space and reports DEGRADED while collection is stopped"
    )
