"""Collector for the OpenSky live REST feed.

Fetching is an ops concern, kept out of the pipeline for the same reason the
archive's downloader is a shell script: ``parse`` must be pure, offline and
replayable. This module's whole responsibility is to turn poll responses into
the NDJSON segments ``OpenSkyLiveAdapter`` reads back.

Three decisions worth stating:

1. **Raw responses are written verbatim, one JSON document per line.** Not a
   normalised form -- the segment is the raw artefact, exactly as the ``.csv.tar``
   is for the archive, so a parser bug found in six months can be fixed and
   replayed against what actually arrived. NDJSON rather than one document
   because a collector is killed mid-write eventually, and a torn final line
   costs one poll instead of the whole file.

2. **Segments are hourly**, matching the archive's naming, so both sources
   partition identically and ``local_files(day)`` means the same thing on
   either path.

3. **Gaps are recorded, not smoothed.** A failed poll appends nothing and
   increments a counter; the completeness figure at the end is measured
   (polls that succeeded / polls attempted) rather than assumed. A collector
   that quietly retried until something arrived would report perfect coverage
   for a feed that was down.

The OpenSky REST API applies per-user rate limits and its anonymous tier is
tighter than its authenticated one. The poll interval defaults to 10 s, which
matches the feed's own update granularity -- polling faster returns the same
state vectors twice and spends quota to learn nothing.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from airops.adapters.tls import default_ssl_context
from airops.contracts.adapter import BoundingBox

BASE_URL = "https://opensky-network.org/api/states/all"

# Identify the client, as the archive fetcher does. OpenSky asks rather than
# enforces, and a project that reads their data should be findable.
USER_AGENT = "AirOps/1.0 (open-data aviation reconstruction; research use)"

# The feed updates roughly every 10 s. Polling faster costs quota and returns
# the same vectors.
DEFAULT_INTERVAL_S = 10.0


@dataclass
class CollectionStats:
    """What the collector actually managed to do.

    Reported rather than inferred: `completeness` is the measured ratio of polls
    that returned data to polls attempted, which is the only honest basis for a
    coverage claim about a live feed.
    """

    polls_attempted: int = 0
    polls_succeeded: int = 0
    states_written: int = 0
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


def segment_path(root: Path, moment: datetime) -> Path:
    """data/raw/opensky_live/2022-06-27/states_2022-06-27-13.ndjson"""
    day = moment.date().isoformat()
    return root / day / f"states_{day}-{moment.hour:02d}.ndjson"


def append_response(root: Path, moment: datetime, payload: dict[str, Any]) -> Path:
    """Append one raw response to the segment for its hour.

    THE LOSS BOUND: the file is opened, written and closed per response, so a
    process killed at an arbitrary instant loses **at most the response in
    flight**. Every earlier response is complete on disk and parseable.

    A long-lived buffered handle would instead lose whatever was still in the
    buffer -- which, for a collector meant to run unattended, is the normal way
    it ends. The cost is one open() per poll, against a 10 s interval.

    The bound is not a comment: tests/integration/test_collector_crash_safety.py
    spawns this collector, SIGKILLs it, and reads back what survived.
    """
    path = segment_path(root, moment)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, separators=(",", ":")) + "\n")
    return path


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
) -> CollectionStats:
    """Poll the live feed for `duration_s`, appending every response to disk.

    Returns what was measured. Failures are counted by reason and never retried
    into silence: a poll that failed is a gap in the record, and the record
    should say so.
    """
    stats = CollectionStats()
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
                stats.polls_succeeded += 1
                stats.states_written += len(payload.get("states") or [])
                append_response(root, datetime.now(UTC), payload)

            # Sleep the remainder of the interval, not the whole of it, so a slow
            # response does not compound into drift across a long run.
            elapsed = clock.monotonic() - started
            remaining = min(interval_s - elapsed, deadline - clock.monotonic())
            if remaining > 0:
                clock.sleep(remaining)

    return stats
