"""Acquisition gap: how much time produced no observation.

§22.3 calls this a first-class figure and §48.2 names the metric, because an
OpenSky outage is *"unrecoverable by definition -- the data never existed for
us. Recorded as an explicit gap, never interpolated."* A hole that nobody
measured is a hole that gets mistaken for quiet traffic.

**What counts as a gap.** The time between one durably spooled observation and
the next, minus the interval we would have waited anyway. Polling every 10 s and
succeeding every 10 s is not a gap; polling every 10 s and succeeding after 400 s
is a 390 s gap.

**Downtime counts.** The seed comes from the newest record already in the spool,
so a collector that was off for an hour reports an hour-long gap on its next
success. That is deliberate and it is the honest reading: the data has the same
hole whether the feed was down or nobody was listening, and a gap metric that
only counted the former would flatter the operator at the data's expense.

**A cold start is not a gap.** With an empty spool there is no previous
observation, so there is nothing to measure a distance from. The first success
seeds the clock and adds nothing. Reporting the age of the universe as missing
data would be worse than reporting nothing.

The counter is monotonic, and every increment is non-negative, so a clock that
steps backwards cannot make the total shrink.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from airops.contracts.spool import OPEN_DIR, SEALED_DIR, read_frames

# How often the source itself publishes a new snapshot. OpenSky regenerates
# state vectors roughly every 10 s, so two observations 10 s apart are adjacent
# in the source's own terms -- there is nothing between them to have missed.
#
# This is not a detail. Measuring against the POLL interval alone over-reports:
# a collector polling every 7 s against a 10 s source sees consecutive
# timestamps 10 s apart and books 3 s of "gap" on every single poll, so a
# perfectly healthy run accumulates missing data that never went missing. It
# showed up the first time this ran against the real feed.
SOURCE_CADENCE_S = 10.0


@dataclass
class AcquisitionGap:
    """Accumulates gap seconds against an expected interval.

    Holds only the last observation time, so it survives being rebuilt: the
    durable state is the spool, and this is a view over it.
    """

    interval_s: float
    last_observation_s: float | None = None
    total_gap_s: float = 0.0

    @property
    def tolerance_s(self) -> float:
        """Spacing below which two observations are adjacent, not separated.

        The larger of our poll interval and the source's own cadence. Polling
        faster than the source publishes cannot reveal data the source never
        produced, so the source sets the floor.
        """
        return max(self.interval_s, SOURCE_CADENCE_S)

    def observe(self, now_s: float) -> float:
        """Record a successful observation. Returns the gap it revealed.

        The gap is realised on SUCCESS rather than on failure, because until
        something arrives we do not know how long the hole will turn out to be.
        A failure contributes to the next success's gap.
        """
        previous = self.last_observation_s
        self.last_observation_s = now_s

        if previous is None:
            return 0.0

        # max(0, ...) twice over: once because a poll faster than the interval
        # is not negative gap, and once because a clock that steps backwards
        # must not decrement a monotonic counter.
        gap = max(0.0, (now_s - previous) - self.tolerance_s)
        self.total_gap_s += gap
        return gap

    def freshness_s(self, now_s: float) -> float | None:
        """Seconds since the last observation, or None if there has never been one.

        None rather than zero, and not merely as a nicety: a collector that has
        never succeeded is maximally stale, and reporting 0 would render it on a
        dashboard as perfectly fresh.
        """
        if self.last_observation_s is None:
            return None
        return max(0.0, now_s - self.last_observation_s)


def newest_spooled_observation(root: Path) -> float | None:
    """The `time` of the most recent record in the spool, or None if empty.

    Read from the DATA rather than from file mtimes: mtime moves when a file is
    touched, copied or restored, and the question here is when an observation
    was made, not when a byte was last written.

    Segments are scanned newest-sequence-first and the scan stops at the first
    usable timestamp, so the cost is one segment rather than the whole spool.
    """
    candidates: list[Path] = []
    for directory in (OPEN_DIR, SEALED_DIR):
        candidates.extend((root / directory).glob("seg-*.frames"))
    if not candidates:
        return None

    for segment in sorted(candidates, key=lambda p: p.name, reverse=True):
        try:
            payloads, _ = read_frames(segment.read_bytes())
        except OSError:
            continue
        for payload in reversed(payloads):
            try:
                return float(json.loads(payload)["time"])
            except (ValueError, KeyError, TypeError, json.JSONDecodeError):
                continue
    return None


def seeded(root: Path, interval_s: float) -> AcquisitionGap:
    """An `AcquisitionGap` primed from whatever the spool already holds.

    This is what makes downtime measurable across a restart: the next successful
    poll is compared against the last observation the PREVIOUS run captured, not
    against the moment this process happened to start.
    """
    return AcquisitionGap(
        interval_s=interval_s, last_observation_s=newest_spooled_observation(root)
    )
