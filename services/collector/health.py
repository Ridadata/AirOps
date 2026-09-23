"""Health and readiness for the live collector.

Answers six questions an operator actually asks, in one place:

1. Is polling working?            freshness of the newest spooled observation
2. Is the spool healthy?          writable, and how much disk is left
3. How much is waiting?           sealed segments the checkpoint does not confirm
4. How long has it waited?        age of the oldest pending segment
5. Can we reach the store?        an optional, explicit probe
6. How far behind is the record?  checkpoint lag

**Read from disk, not from a running process.** A health check that needed the
collector's memory could only report on a collector that was alive, which is
precisely the case that does not need checking. Everything here is derived from
the spool directory and the checkpoint, so `airops health` answers truthfully
whether the collector is running, wedged, or dead.

**Degraded and unhealthy are different.** Degraded means the system is still
collecting and something needs attention; unhealthy means data is at risk now.
Conflating them is how an operator learns to ignore the amber one.

The remote probe is **opt-in**. A health command that always reached across the
network would be slow, would fail in an offline environment, and would turn a
local question into a dependency on someone else's uptime.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from airops.contracts.spool import OPEN_DIR, SEALED_DIR, sealed_segments
from airops.obs.gap import newest_spooled_observation
from services.collector.diskguard import DiskGuard, DiskState
from services.collector.spool import MAX_SEGMENT_SECONDS
from services.collector.uploader import CHECKPOINT_NAME, read_checkpoint

# Polling is expected roughly every 10 s. These are generous multiples: a single
# missed poll is noise, a minute of silence is a question, five is a problem.
FRESHNESS_DEGRADED_S = 60.0
FRESHNESS_UNHEALTHY_S = 300.0

# One rotation window is normal -- a segment cannot upload before it is sealed.
# Derived from the window rather than written as a number, so changing the
# rotation policy cannot silently leave these thresholds describing the old one.
PENDING_AGE_DEGRADED_S = 3 * MAX_SEGMENT_SECONDS
PENDING_AGE_UNHEALTHY_S = 12 * MAX_SEGMENT_SECONDS


class Status(StrEnum):
    OK = "ok"
    DEGRADED = "degraded"
    UNHEALTHY = "unhealthy"
    UNKNOWN = "unknown"

    @property
    def rank(self) -> int:
        return {"ok": 0, "unknown": 1, "degraded": 2, "unhealthy": 3}[self.value]


@dataclass
class Check:
    """One answered question."""

    name: str
    status: Status
    detail: str
    value: float | None = None

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["status"] = self.status.value
        return out


@dataclass
class Health:
    status: Status
    checks: list[Check] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status.value, "checks": [c.as_dict() for c in self.checks]}

    @property
    def exit_code(self) -> int:
        """0 healthy, 1 degraded, 2 unhealthy.

        Chosen so `airops health && echo fine` works, and so a systemd
        ExecStartPre or a cron check can branch on severity without parsing.
        """
        return {Status.OK: 0, Status.UNKNOWN: 0, Status.DEGRADED: 1, Status.UNHEALTHY: 2}[
            self.status
        ]


def _polling(root: Path, now: float) -> Check:
    observed = newest_spooled_observation(root)
    if observed is None:
        # Nothing has ever been collected. Not a failure -- a collector that has
        # not started yet is not broken -- but it is not health either.
        return Check("polling", Status.UNKNOWN, "no observation has ever been spooled")

    age = max(0.0, now - observed)
    if age >= FRESHNESS_UNHEALTHY_S:
        status, note = Status.UNHEALTHY, "polling has stopped"
    elif age >= FRESHNESS_DEGRADED_S:
        status, note = Status.DEGRADED, "polling is behind"
    else:
        status, note = Status.OK, "polling"
    return Check("polling", status, f"{note}; newest observation {age:,.0f}s ago", age)


def _spool(root: Path, guard: DiskGuard, *, probe_write: bool) -> list[Check]:
    checks: list[Check] = []

    if not root.exists():
        # A collector that has never started is not a broken one. Reporting
        # UNHEALTHY here would make a fresh install indistinguishable from a
        # deleted spool, and the second is the alarm worth keeping.
        checks.append(Check("spool", Status.UNKNOWN, f"no spool at {root}; nothing has run yet"))
        return checks

    if not (root / SEALED_DIR).is_dir() or not (root / OPEN_DIR).is_dir():
        # The root is there and its innards are not: something removed them
        # underneath a collector that expects to write.
        checks.append(
            Check(
                "spool", Status.UNHEALTHY, f"spool at {root} is incomplete: open/ or sealed/ gone"
            )
        )
        return checks

    if not probe_write:
        # The collector asking about itself is already writing to this
        # directory; a second probe every export interval would add a write to
        # the hot path to learn what the last append already proved.
        checks.append(Check("spool", Status.OK, "spool is present (writability not probed)"))
    else:
        probe = root / OPEN_DIR / ".health-probe"
        try:
            probe.write_bytes(b"")
            probe.unlink()
            checks.append(Check("spool", Status.OK, "spool is present and writable"))
        except OSError as exc:
            # The one that matters most: an unwritable spool means every
            # observation from here on is lost, whatever else looks fine.
            checks.append(
                Check("spool", Status.UNHEALTHY, f"spool is not writable: {exc.strerror}")
            )

    reading = guard.check()
    status = {
        DiskState.OK: Status.OK,
        DiskState.LOW: Status.DEGRADED,
        DiskState.CRITICAL: Status.UNHEALTHY,
        DiskState.UNKNOWN: Status.UNKNOWN,
    }[reading.state]
    checks.append(Check("disk", status, reading.detail, float(reading.free_bytes or 0) or None))
    return checks


def _backlog(root: Path, now: float) -> list[Check]:
    confirmed = read_checkpoint(root / CHECKPOINT_NAME)
    sealed = sealed_segments(root)
    pending = [s for s in sealed if s.name not in confirmed]

    checks = [
        Check(
            "pending_segments",
            Status.OK if len(pending) <= 2 else Status.DEGRADED,
            f"{len(pending)} sealed segment(s) awaiting upload",
            float(len(pending)),
        ),
        Check(
            "checkpoint_lag",
            Status.OK if len(sealed) - len(confirmed) <= 2 else Status.DEGRADED,
            f"{len(sealed)} sealed, {len(confirmed)} confirmed",
            float(len(sealed) - len(confirmed)),
        ),
    ]

    if not pending:
        # No backlog is not "an age of zero". A gauge reading 0 next to a real
        # age would suggest something was waiting and had just arrived.
        checks.append(Check("oldest_pending_age", Status.OK, "nothing is waiting"))
        return checks

    oldest = max(now - s.stat().st_mtime for s in pending)
    if oldest >= PENDING_AGE_UNHEALTHY_S:
        status, note = Status.UNHEALTHY, "uploads have stopped"
    elif oldest >= PENDING_AGE_DEGRADED_S:
        status, note = Status.DEGRADED, "uploads are behind"
    else:
        status, note = Status.OK, "uploads are keeping up"
    checks.append(
        Check("oldest_pending_age", status, f"{note}; oldest waiting {oldest:,.0f}s", oldest)
    )
    return checks


def _remote(bucket: str | None, client: Any) -> Check:
    if bucket is None:
        return Check("object_store", Status.UNKNOWN, "no bucket configured; data stays local")
    if client is None:
        return Check("object_store", Status.UNKNOWN, "not probed (pass --probe-remote)")
    try:
        client.head_bucket(Bucket=bucket)
    except Exception as exc:
        # DEGRADED, not UNHEALTHY. An unreachable store does not lose data: the
        # backlog grows and uploads resume. What turns it into a real problem is
        # the disk, and the disk has its own check.
        return Check("object_store", Status.DEGRADED, f"unreachable: {type(exc).__name__}")
    return Check("object_store", Status.OK, f"{bucket} reachable")


def collector_health(
    root: Path,
    *,
    bucket: str | None = None,
    client: Any = None,
    now: float | None = None,
    guard: DiskGuard | None = None,
    probe_write: bool = True,
    include_remote: bool = True,
) -> Health:
    """The whole picture. Overall status is the worst single check."""
    moment = now if now is not None else time.time()
    root = Path(root)

    # `include_remote=False` is for the metrics path. Left in, the store is
    # permanently UNKNOWN there -- the gauge does not probe the network -- so the
    # worst-check rule would pin the exported value at UNKNOWN forever and the
    # healthy reading of 0 would be unreachable. A structurally permanent
    # UNKNOWN carries no information; what it does is make the dashboard's green
    # state impossible and teach the reader to ignore the number.
    #
    # Nothing is hidden by dropping it: the store's health already reaches the
    # gauge through pending segments and oldest pending age, which is what
    # monitor C watches.
    checks = [_polling(root, moment)]
    checks += _spool(root, guard or DiskGuard(root), probe_write=probe_write)
    checks += _backlog(root, moment)
    if include_remote:
        checks.append(_remote(bucket, client))

    worst = max(checks, key=lambda c: c.status.rank).status
    return Health(status=worst, checks=checks)
