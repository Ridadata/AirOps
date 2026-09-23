"""Poll the OpenSky live feed into the durable spool.

Moved here from `airops/adapters/` per project_description §58: this is the one
component whose downtime destroys data permanently, so it deploys and fails
independently of the pipeline that reads what it wrote.

Three decisions worth stating:

1. **A poll counts as successful only after its record is fsynced.** The
   previous version incremented `polls_succeeded` before the write, so a poll
   that wrote nothing could still be reported as collected -- the completeness
   figure was measuring HTTP, not durability. It now measures what is on disk.

2. **A write failure is a counted gap, not a crash.** An `OSError` from a full
   disk used to escape every `except` clause and end the run. §22.2 says
   segments accumulate under backpressure; a collector that dies on the first
   ENOSPC does the opposite of accumulating.

3. **Gaps are never retried into silence.** A failed poll appends nothing and
   increments a counter. The completeness figure at the end is measured
   (`polls_succeeded / polls_attempted`), and a run that attempted nothing
   reports `None` rather than 0.0, because a collector that never ran has no
   completeness.

The feed updates roughly every 10 s; polling faster returns the same vectors and
spends quota to learn nothing.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from airops.adapters.tls import default_ssl_context
from airops.contracts.adapter import BoundingBox
from airops.obs import gap as gapmod
from airops.obs import metrics
from services.collector.diskguard import DiskGuard, DiskState
from services.collector.spool import Spool

BASE_URL = "https://opensky-network.org/api/states/all"

# Identify the client. OpenSky asks rather than enforces, and a project that
# reads their data should be findable.
USER_AGENT = "AirOps/1.0 (open-data aviation reconstruction; research use)"

DEFAULT_INTERVAL_S = 10.0


@dataclass
class CollectionStats:
    """What the collector actually managed to do.

    Reported rather than inferred. `polls_succeeded` means "fetched AND durably
    written", which is the only definition that supports a claim about coverage.
    """

    polls_attempted: int = 0
    polls_succeeded: int = 0
    states_written: int = 0
    records_spooled: int = 0
    # Seconds of missing data, measured rather than inferred. See airops.obs.gap
    # for what does and does not count.
    gap_seconds: float = 0.0
    # Polls skipped because the disk was critically low. An explicit,
    # recorded gap -- never a silent drop.
    polls_skipped_disk: int = 0
    failures: dict[str, int] = field(default_factory=dict)

    @property
    def completeness(self) -> float | None:
        """None, not 0.0, when nothing was attempted.

        A collector that never ran has no completeness; reporting zero would
        claim a measurement that was never made.
        """
        if self.polls_attempted == 0:
            return None
        return self.polls_succeeded / self.polls_attempted

    def record_failure(self, reason: str) -> None:
        self.failures[reason] = self.failures.get(reason, 0) + 1


def poll_once(client: httpx.Client, bbox: BoundingBox) -> dict[str, Any]:
    """One /states/all call, bounded to the project's bbox.

    The bbox is applied server-side so the response carries only what we would
    have kept anyway -- the adapter filters again, because the API's bounds and
    ours are not required to agree and the pipeline's bbox is the authority.
    """
    response = client.get(
        BASE_URL,
        params={
            "lamin": bbox.lat_min,
            "lamax": bbox.lat_max,
            "lomin": bbox.lon_min,
            "lomax": bbox.lon_max,
        },
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError(f"unexpected response type: {type(payload).__name__}")
    return payload


def _register_gauges(root: Path, gap: gapmod.AcquisitionGap, guard: DiskGuard) -> None:
    """Attach probes that read the real state at collection time.

    Deliberately not counters kept in memory. A restarted collector reports the
    truth on its first export instead of starting from zero and lying until it
    catches up -- and the numbers that matter here (how much is pending, how old
    the oldest is) are properties of the disk, not of this process.

    Every probe returns None rather than 0 when it cannot measure, so a missing
    spool directory is not rendered as a healthy empty one.
    """
    import shutil

    from airops.contracts.spool import OPEN_DIR, sealed_segments
    from services.collector.health import collector_health
    from services.collector.uploader import CHECKPOINT_NAME, read_checkpoint

    def open_bytes() -> float | None:
        found = sorted((root / OPEN_DIR).glob("seg-*.frames"))
        return float(found[0].stat().st_size) if found else None

    def sealed_count() -> float | None:
        return float(len(sealed_segments(root))) if root.is_dir() else None

    def pending() -> list[Path]:
        confirmed = read_checkpoint(root / CHECKPOINT_NAME)
        return [s for s in sealed_segments(root) if s.name not in confirmed]

    def pending_count() -> float | None:
        return float(len(pending())) if root.is_dir() else None

    def oldest_pending_age() -> float | None:
        """Age of the oldest unuploaded segment.

        None when nothing is pending -- that is "no backlog", which is a
        different fact from "the backlog is zero seconds old" and must not be
        plotted as a flat line at zero next to a real age.
        """
        waiting = pending() if root.is_dir() else []
        if not waiting:
            return None
        return max(time.time() - s.stat().st_mtime for s in waiting)

    def lag() -> float | None:
        if not root.is_dir():
            return None
        confirmed = read_checkpoint(root / CHECKPOINT_NAME)
        return float(len(sealed_segments(root)) - len(confirmed))

    def freshness() -> float | None:
        return gap.freshness_s(time.time())

    def disk_free() -> float | None:
        try:
            return float(shutil.disk_usage(root).free)
        except OSError:
            return None

    metrics.register_gauge("airops_spool_open_segment_bytes", open_bytes)
    metrics.register_gauge("airops_spool_sealed_segments", sealed_count)
    metrics.register_gauge("airops_spool_pending_segments", pending_count)
    metrics.register_gauge("airops_spool_oldest_pending_seconds", oldest_pending_age)
    metrics.register_gauge("airops_checkpoint_lag_segments", lag)
    metrics.register_gauge("airops_source_freshness_seconds", freshness)

    def health() -> float | None:
        """The same answer `airops health` gives, as a number.

        Derived from `collector_health` rather than recomputed, so the
        dashboard and the command cannot drift apart -- and passed the same
        guard the poll loop uses, because a fresh one would have forgotten the
        hysteresis and would report a healthy disk while collection was paused.

        The remote store is not probed. A metrics callback that made a network
        call every export interval would turn the exporter into a client of
        someone else's uptime, and the store already has its own signals in
        pending segments and oldest pending age.
        """
        try:
            return float(
                collector_health(
                    root, guard=guard, probe_write=False, include_remote=False
                ).status.rank
            )
        except OSError:
            return None

    metrics.register_gauge("airops_disk_free_bytes", disk_free)
    metrics.register_gauge("airops_health_status", health)
    metrics.register_gauge(
        "airops_disk_pressure_critical",
        lambda: 1.0 if guard.state is DiskState.CRITICAL else 0.0,
    )


def collect(
    bbox: BoundingBox,
    root: Path = Path("data/raw/opensky_live"),
    duration_s: float = 3600.0,
    interval_s: float = DEFAULT_INTERVAL_S,
    timeout_s: float = 30.0,
    auth: tuple[str, str] | None = None,
    clock: Any = time,
    guard: DiskGuard | None = None,
    stop: Any = None,
) -> tuple[CollectionStats, Spool]:
    """Poll for `duration_s`, spooling every response durably.

    Returns the stats and the spool, so a caller can seal and hand the segments
    to the uploader. Recovery runs first: any segment left open by a previous
    run is truncated to its last verified frame and sealed before anything new
    is written.
    """
    stats = CollectionStats()
    spool = Spool(root, clock=clock)
    spool.recover()

    # Seeded from the spool, so time this process was NOT running still counts
    # as a gap. The data has the same hole either way.
    gap = gapmod.seeded(root, interval_s)
    disk = guard or DiskGuard(root)
    _register_gauges(root, gap, disk)

    deadline = clock.monotonic() + duration_s

    with httpx.Client(
        timeout=timeout_s,
        headers={"User-Agent": USER_AGENT},
        verify=default_ssl_context(),
        auth=auth,
    ) as client:
        while clock.monotonic() < deadline:
            if stop is not None and stop.is_set():
                # A supervisor asked us to stop. Leaving the loop here means the
                # spool is sealed by the code below rather than abandoned open.
                break

            started = clock.monotonic()

            # Checked BEFORE the request, not after. Fetching a response we
            # cannot durably store would spend quota to produce nothing, and
            # the poll would then have to be counted as a success that wrote
            # nothing -- the exact accounting error fixed earlier.
            reading = disk.check()
            if not reading.should_collect:
                stats.polls_skipped_disk += 1
                stats.record_failure("disk_critical")
                metrics.add(metrics.poll_attempts, 1, outcome="skipped_disk")
                elapsed = clock.monotonic() - started
                remaining = min(interval_s - elapsed, deadline - clock.monotonic())
                if remaining > 0:
                    clock.sleep(remaining)
                continue

            stats.polls_attempted += 1
            try:
                payload = poll_once(client, bbox)
            except httpx.HTTPStatusError as exc:
                stats.record_failure(f"http_{exc.response.status_code}")
                metrics.add(metrics.poll_attempts, 1, outcome="failure")
            except httpx.HTTPError as exc:
                stats.record_failure(type(exc).__name__)
                metrics.add(metrics.poll_attempts, 1, outcome="failure")
            except (ValueError, json.JSONDecodeError):
                stats.record_failure("malformed_response")
                metrics.add(metrics.poll_attempts, 1, outcome="failure")
            else:
                raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                try:
                    spool.append(raw)
                except OSError as exc:
                    # A full or unwritable disk is a gap in the record, not the
                    # end of the run. Counted, and the poll is NOT marked
                    # successful -- nothing was durably written.
                    stats.record_failure(f"spool_{type(exc).__name__}")
                    metrics.add(metrics.poll_attempts, 1, outcome="spool_failure")
                except ValueError as exc:
                    stats.record_failure(f"frame_{type(exc).__name__}")
                    metrics.add(metrics.poll_attempts, 1, outcome="frame_failure")
                else:
                    # Only now. The record is fsynced; the claim is earned, and
                    # the same ordering applies to the metric.
                    stats.polls_succeeded += 1
                    stats.states_written += len(payload.get("states") or [])
                    stats.records_spooled += 1

                    observed_at = float(payload.get("time") or clock.time())
                    revealed = gap.observe(observed_at)
                    stats.gap_seconds += revealed

                    metrics.add(metrics.poll_attempts, 1, outcome="success")
                    metrics.observe(metrics.poll_duration, clock.monotonic() - started)
                    metrics.add(metrics.observations_ingested, len(payload.get("states") or []))
                    if revealed > 0:
                        metrics.add(metrics.acquisition_gap, revealed)

            # Sleep the remainder of the interval, not the whole of it, so a
            # slow response does not compound into drift across a long run.
            elapsed = clock.monotonic() - started
            remaining = min(interval_s - elapsed, deadline - clock.monotonic())
            if remaining > 0:
                clock.sleep(remaining)

    spool.seal()
    return stats, spool
