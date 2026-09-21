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


def collect(
    bbox: BoundingBox,
    root: Path = Path("data/raw/opensky_live"),
    duration_s: float = 3600.0,
    interval_s: float = DEFAULT_INTERVAL_S,
    timeout_s: float = 30.0,
    auth: tuple[str, str] | None = None,
    clock: Any = time,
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

    deadline = clock.monotonic() + duration_s

    with httpx.Client(
        timeout=timeout_s,
        headers={"User-Agent": USER_AGENT},
        verify=default_ssl_context(),
        auth=auth,
    ) as client:
        while clock.monotonic() < deadline:
            started = clock.monotonic()
            stats.polls_attempted += 1
            try:
                payload = poll_once(client, bbox)
            except httpx.HTTPStatusError as exc:
                stats.record_failure(f"http_{exc.response.status_code}")
            except httpx.HTTPError as exc:
                stats.record_failure(type(exc).__name__)
            except (ValueError, json.JSONDecodeError):
                stats.record_failure("malformed_response")
            else:
                raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                try:
                    spool.append(raw)
                except OSError as exc:
                    # A full or unwritable disk is a gap in the record, not the
                    # end of the run. Counted, and the poll is NOT marked
                    # successful -- nothing was durably written.
                    stats.record_failure(f"spool_{type(exc).__name__}")
                except ValueError as exc:
                    stats.record_failure(f"frame_{type(exc).__name__}")
                else:
                    # Only now. The record is fsynced; the claim is earned.
                    stats.polls_succeeded += 1
                    stats.states_written += len(payload.get("states") or [])
                    stats.records_spooled += 1

            # Sleep the remainder of the interval, not the whole of it, so a
            # slow response does not compound into drift across a long run.
            elapsed = clock.monotonic() - started
            remaining = min(interval_s - elapsed, deadline - clock.monotonic())
            if remaining > 0:
                clock.sleep(remaining)

    spool.seal()
    return stats, spool
