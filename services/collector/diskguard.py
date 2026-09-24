"""Disk pressure policy for the spool.

§22.2 is categorical: **raw is never deleted to reclaim space.** That settles
what this module may not do, and leaves one real question -- what happens when
the disk is nearly full and the uploader has not drained the backlog.

The answer is to **stop collecting and say so**, not to keep writing until the
filesystem refuses. A recorded gap is a known hole in the data. A full disk is
an unknown one: the spool's own write fails mid-frame, the checkpoint cannot be
appended, and anything else sharing the volume starts failing too. One of those
is recoverable and legible; the other is an incident.

Uploading continues while collection is paused, which is the whole point -- the
backlog drains, free space returns, and collection resumes on its own.

**Hysteresis is not a refinement.** A single threshold at the boundary flaps:
one segment uploads, space crosses back, collection resumes, one segment is
written, space crosses down again. Resuming needs meaningfully more headroom
than pausing did, or the collector spends its life oscillating and the gap
metric fills with noise.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

# Measured, not guessed. At the default 10 s cadence the live feed produces
# 11.0-13.4 KB per response, so roughly 1,100-1,340 bytes/second or 95-116
# MB/day (two runs, at different times of day; traffic over the bbox varies).
#
# The UPPER figure is the one used here. A guard that assumed the quiet rate
# would over-state the runway and pause later than it promised, which is the
# wrong direction for the one decision it exists to make.
#
# Note this is uncompressed. §22.2's "~48 MB/day, ~640 days on a 32 GB disk"
# assumes the zstd step ADR-034 deliberately rejected; without it the same disk
# holds roughly 280 days. That is the number this module plans against.
MEASURED_BYTES_PER_SECOND = 1_338
BYTES_PER_DAY = MEASURED_BYTES_PER_SECOND * 86_400

# Runway alone is not enough. Six hours of spool is about 29 MB, and a volume
# with 29 MB free is in trouble for reasons that have nothing to do with us:
# the rename that seals a segment, the checkpoint append and the operating
# system all need room. So every threshold is the larger of a runway target and
# an absolute floor, and the floor is what binds on a small disk.
FLOOR_BYTES = 1024 * 1024 * 1024

# Roughly two days of headroom, or four floors. Enough to notice and act.
LOW_BYTES = max(2 * BYTES_PER_DAY, 4 * FLOOR_BYTES)

# Roughly six hours. Below this, writing more is borrowing against a failure
# that is already close.
CRITICAL_BYTES = max(BYTES_PER_DAY // 4, FLOOR_BYTES)

# Resume only once there is real headroom again -- twice the pause threshold,
# so a single uploaded segment cannot bounce the state back.
RESUME_BYTES = max(BYTES_PER_DAY, 2 * FLOOR_BYTES)


class DiskState(StrEnum):
    """Three states, and the collector behaves differently in each."""

    OK = "ok"
    LOW = "low"  # warn, keep collecting
    CRITICAL = "critical"  # pause collecting, keep uploading
    UNKNOWN = "unknown"  # cannot measure; see `DiskGuard.check`


@dataclass
class DiskReading:
    state: DiskState
    free_bytes: int | None
    detail: str

    @property
    def should_collect(self) -> bool:
        """Whether it is safe to write another record.

        UNKNOWN collects. A failure to *measure* free space is not evidence of
        pressure, and refusing to collect because `statvfs` misbehaved would
        turn a monitoring fault into a data-loss decision -- the same rule the
        metrics layer follows.
        """
        return self.state is not DiskState.CRITICAL

    @property
    def free_days(self) -> float | None:
        if self.free_bytes is None:
            return None
        return self.free_bytes / BYTES_PER_DAY


def thresholds_for(floor_bytes: int) -> dict[str, int]:
    """The three thresholds, derived from one floor.

    Exposed because ADR-038 says a shared volume wants more headroom, and a
    remedy only reachable by editing Python is not a remedy an operator has.
    Scaling all three together is also what keeps them ordered: raising the
    critical floor alone would make the LOW warning unreachable, which the
    constructor then refuses.
    """
    return {
        "low_bytes": max(2 * BYTES_PER_DAY, 4 * floor_bytes),
        "critical_bytes": max(BYTES_PER_DAY // 4, floor_bytes),
        "resume_bytes": max(BYTES_PER_DAY, 2 * floor_bytes),
    }


class DiskGuard:
    """Tracks disk pressure with hysteresis.

    Stateful on purpose: the decision to resume depends on what state it was in,
    not only on the current reading.
    """

    def __init__(
        self,
        root: Path,
        *,
        low_bytes: int = LOW_BYTES,
        critical_bytes: int = CRITICAL_BYTES,
        resume_bytes: int = RESUME_BYTES,
    ) -> None:
        if not critical_bytes < resume_bytes:
            # Without this the guard can never leave CRITICAL, and a transient
            # squeeze becomes a permanent stop.
            raise ValueError("resume_bytes must exceed critical_bytes or pausing is terminal")
        if critical_bytes > low_bytes:
            # `check` tests critical first, so a critical threshold above the
            # low one makes LOW unreachable and removes the warning entirely --
            # the collector would go from OK straight to paused with nothing in
            # between. Easy to introduce by raising one floor and not the other.
            raise ValueError("critical_bytes above low_bytes makes the LOW warning unreachable")
        self.root = Path(root)
        self.low_bytes = low_bytes
        self.critical_bytes = critical_bytes
        self.resume_bytes = resume_bytes
        self.state = DiskState.OK
        self.pauses = 0
        self.resumes = 0

    def free_bytes(self) -> int | None:
        """Free space, or None when it cannot be measured."""
        try:
            return int(shutil.disk_usage(self.root).free)
        except OSError:
            return None

    def check(self) -> DiskReading:
        """Read the disk and update the state. Returns what to do about it."""
        free = self.free_bytes()

        if free is None:
            # Deliberately not CRITICAL. Unmeasurable is not the same as full,
            # and treating it as full would stop collection over a filesystem
            # quirk.
            return DiskReading(DiskState.UNKNOWN, None, "free space could not be measured")

        previous = self.state

        if previous is DiskState.CRITICAL:
            # Only a genuine recovery leaves CRITICAL.
            if free >= self.resume_bytes:
                self.state = DiskState.OK if free > self.low_bytes else DiskState.LOW
                self.resumes += 1
            else:
                self.state = DiskState.CRITICAL
        elif free <= self.critical_bytes:
            self.state = DiskState.CRITICAL
            self.pauses += 1
        elif free <= self.low_bytes:
            self.state = DiskState.LOW
        else:
            self.state = DiskState.OK

        return DiskReading(self.state, free, self._describe(self.state, free))

    def _describe(self, state: DiskState, free: int) -> str:
        days = free / BYTES_PER_DAY
        if state is DiskState.CRITICAL:
            return (
                f"{free / 1024 / 1024:,.0f} MiB free (~{days:.1f} days): collection PAUSED, "
                f"uploads continue; resumes above {self.resume_bytes / 1024 / 1024:,.0f} MiB"
            )
        if state is DiskState.LOW:
            return f"{free / 1024 / 1024:,.0f} MiB free (~{days:.1f} days): backlog is not draining"
        return f"{free / 1024 / 1024 / 1024:,.1f} GiB free (~{days:.0f} days)"
