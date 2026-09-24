"""Upload sealed segments to object storage, exactly once (§22.2, FR-03).

The order is the whole design, and every step is chosen so that a process
killed between any two of them recovers without losing or duplicating data:

```
sealed segment → PUT → read back and verify → append to checkpoint + fsync
                                                       ↓
                                        eligible for deletion after a grace
```

**Why upload before checkpointing.** A checkpoint written first would claim an
upload that may never have happened, and the segment would be deleted after the
grace period. Data loss. Written afterwards, the worst case is an upload that is
not yet recorded -- and that is repaired by simply doing it again, because the
object key is derived from the segment's own filename and a re-upload overwrites
byte-identically.

**Why deletion waits.** A segment is removed only once the checkpoint confirms
it AND a grace period has passed. The checkpoint is the record of what is safe;
the grace is insurance against the object store having accepted a write it has
not yet made durable.

The endpoint is configurable, which is what lets the whole path be exercised
against the LocalStack fixture with no cloud account. That is a test rig and not
durability -- see ADR-033.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from airops.contracts.spool import (
    is_sealed,
    seal_marker,
    sealed_segments,
    segment_day_hour,
)
from airops.obs import metrics

CHECKPOINT_NAME = "checkpoint.jsonl"

# §22.2: keep a confirmed-uploaded segment locally for a day before removing it.
DEFAULT_GRACE_SECONDS = 24 * 60 * 60

# Hive-partitioned, and deterministic in the segment's own filename so that a
# re-upload after a crash produces exactly the same key.
KEY_PREFIX = "raw/opensky/states"


@dataclass
class UploadStats:
    """Counts of things that happened. `pending` is what is still at risk."""

    uploaded: int = 0
    already_present: int = 0
    bytes_uploaded: int = 0
    deleted: int = 0
    failures: dict[str, int] = field(default_factory=dict)

    def record_failure(self, reason: str) -> None:
        self.failures[reason] = self.failures.get(reason, 0) + 1


def object_key(segment: Path, data: bytes | None = None) -> str:
    """Where a segment belongs in the object store.

    Partitioned by the hour the data DESCRIBES, read from the first record, not
    by when the upload happens -- a segment retried tomorrow still lands in
    yesterday's hour.
    """
    day, hour = segment_day_hour(segment, data)
    return f"{KEY_PREFIX}/dt={day}/hour={hour}/{segment.name}"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_checkpoint(path: Path) -> dict[str, dict[str, Any]]:
    """Every confirmed upload, keyed by segment name.

    A torn final line is dropped, exactly as a torn frame is: the checkpoint is
    append-only and fsynced, so the only damage a crash can do is to the last
    record. Dropping it costs one re-upload, which is idempotent.
    """
    if not path.exists():
        return {}
    confirmed: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
            confirmed[record["segment"]] = record
        except (json.JSONDecodeError, KeyError, TypeError):
            # The torn tail. Everything before it stands.
            continue
    return confirmed


def append_checkpoint(path: Path, record: dict[str, Any]) -> None:
    """Record one confirmed upload durably.

    Fsynced for the same reason the spool is: a checkpoint lost to the page
    cache would cause a harmless re-upload, but a checkpoint that survives while
    the upload did not would cause a deletion. The fsync is what keeps the
    ordering meaningful.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


class Uploader:
    """Moves sealed segments into object storage and records that it did.

    The client is injected rather than constructed here so that the crash tests
    can interrupt an upload at a chosen point, which is the only way to test the
    boundaries this class exists to get right.
    """

    def __init__(
        self,
        root: Path,
        bucket: str,
        client: Any,
        *,
        grace_seconds: float = DEFAULT_GRACE_SECONDS,
        clock: Any = time,
    ) -> None:
        self.root = Path(root)
        self.bucket = bucket
        self.client = client
        self.grace_seconds = grace_seconds
        self._clock = clock
        self.checkpoint_path = self.root / CHECKPOINT_NAME
        self.stats = UploadStats()

    # -- the cycle ---------------------------------------------------------

    def pending(self) -> list[Path]:
        """Sealed segments the checkpoint does not yet confirm.

        This is the reconciliation: whatever is on disk and not in the
        checkpoint gets uploaded, whether this process put it there or a
        previous one died before recording it.
        """
        confirmed = read_checkpoint(self.checkpoint_path)
        return [s for s in sealed_segments(self.root) if s.name not in confirmed]

    def upload_one(self, segment: Path) -> dict[str, Any] | None:
        """Upload one sealed segment and record it. Returns its checkpoint row.

        Refuses anything not sealed. An open segment is still being appended to,
        so uploading it would publish a prefix of a file whose final form nobody
        has seen -- a partial artefact treated as complete, which is the failure
        the seal marker exists to prevent.
        """
        if not is_sealed(segment):
            self.stats.record_failure("not_sealed")
            metrics.add(metrics.upload_failures, 1, reason="not_sealed")
            return None

        data = segment.read_bytes()
        key = object_key(segment, data)
        digest = _sha256(data)

        started = time.monotonic()
        try:
            self.client.put_object(Bucket=self.bucket, Key=key, Body=data)
            # Read back rather than trusting the response. A PUT that returns
            # 200 and stored nothing is exactly the case a checkpoint must not
            # record, and the size is the cheapest thing that would differ.
            head = self.client.head_object(Bucket=self.bucket, Key=key)
        except Exception as exc:
            self.stats.record_failure(type(exc).__name__)
            metrics.add(metrics.upload_attempts, 1, outcome="failure")
            metrics.add(metrics.upload_failures, 1, reason=type(exc).__name__)
            return None

        if int(head.get("ContentLength", -1)) != len(data):
            self.stats.record_failure("size_mismatch")
            metrics.add(metrics.upload_attempts, 1, outcome="failure")
            metrics.add(metrics.upload_failures, 1, reason="size_mismatch")
            return None

        record = {
            "segment": segment.name,
            "key": key,
            "bytes": len(data),
            "sha256": digest,
            "uploaded_at": self._clock.time(),
        }
        append_checkpoint(self.checkpoint_path, record)

        self.stats.uploaded += 1
        self.stats.bytes_uploaded += len(data)
        # Recorded only after the checkpoint, because that is when the upload
        # actually counts -- a PUT nobody recorded will be done again.
        metrics.add(metrics.upload_attempts, 1, outcome="success")
        metrics.add(metrics.upload_bytes, len(data))
        metrics.observe(metrics.upload_duration, time.monotonic() - started)
        return record

    def run_once(self) -> UploadStats:
        """Upload everything pending. Safe to call after any crash."""
        for segment in self.pending():
            self.upload_one(segment)
        return self.stats

    # -- cleanup -----------------------------------------------------------

    def cleanup(self) -> int:
        """Delete local segments the checkpoint confirms and the grace has aged.

        Two conditions, both required. The checkpoint says the data is
        elsewhere; the grace says enough time has passed that "elsewhere" has
        had a chance to become durable. Raw is never deleted to reclaim space
        (§22.2) -- this removes only what is provably already uploaded.
        """
        confirmed = read_checkpoint(self.checkpoint_path)
        now = self._clock.time()
        removed = 0

        for segment in sealed_segments(self.root):
            record = confirmed.get(segment.name)
            if record is None:
                continue
            if now - float(record.get("uploaded_at", now)) < self.grace_seconds:
                continue
            segment.unlink(missing_ok=True)
            seal_marker(segment).unlink(missing_ok=True)
            removed += 1

        self.stats.deleted += removed
        return removed


def s3_client(endpoint_url: str | None = None, region: str | None = None) -> Any:
    """A boto3 S3 client, pointed wherever the environment says.

    **Provider-neutral on purpose.** The variables are `AIROPS_S3_*`, not
    `R2_*` or `AWS_*`: the code knows it is talking to something S3-compatible
    and nothing more. Cloudflare R2, a LocalStack container and a real S3 bucket
    differ here only by an endpoint and a region, which is the entire reason the
    uploader needed no changes to reach a real provider.

    Credentials are read explicitly rather than left to boto3's ambient chain.
    Falling through to `AWS_ACCESS_KEY_ID` or `~/.aws/credentials` would mean a
    machine with unrelated AWS credentials silently authenticating somewhere
    nobody intended -- and for an uploader, "somewhere nobody intended" is a
    bucket you did not mean to write to.

    **The client does not retry. The loop does.**

    Found by a supervised soak: one upload took 75-78 s while
    `airops_upload_retries_total` recorded nothing. Without an explicit `Config`,
    botocore applies 60 s timeouts and legacy retry mode with up to five
    attempts -- so a single `put_object` could block the upload loop for minutes,
    and every internal attempt was invisible to the counter, which only ever
    counted the loop's own cycles.

    `UploadLoop` already owns a retry policy: bounded exponential backoff with
    full jitter (ADR-037). A second policy underneath it duplicated that and hid
    it, so `max_attempts=1` hands retrying back to the layer that reports it. A
    failure now surfaces in one cycle, is counted, and is retried on a schedule
    somebody chose.

    Nothing here reads, logs or returns a secret value; NFR-07 holds.
    """
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=endpoint_url or os.environ.get("AIROPS_S3_ENDPOINT"),
        # R2 requires the literal region "auto"; S3 wants a real one. The
        # default suits the provider actually in use and is overridable.
        region_name=region or os.environ.get("AIROPS_S3_REGION", "auto"),
        aws_access_key_id=os.environ.get("AIROPS_S3_ACCESS_KEY_ID"),
        aws_secret_access_key=os.environ.get("AIROPS_S3_SECRET_ACCESS_KEY"),
        config=Config(
            connect_timeout=CONNECT_TIMEOUT_S,
            read_timeout=READ_TIMEOUT_S,
            # 0 here means botocore makes ONE attempt and never retries: it
            # resolves `max_attempts` to `total_max_attempts = n + 1`, which is
            # worth stating because reading it as "no attempts" would be the
            # obvious mistake. Measured segments are 60-180 KB and upload in
            # 2-6 s, so a request still running after 30 s is not slow, it is
            # stuck -- and failing fast into the loop's backoff drains the
            # backlog sooner than waiting out five 60 s timeouts in a row.
            retries={"max_attempts": 0, "mode": "standard"},
        ),
    )


def configured_bucket() -> str | None:
    """The bucket to upload into, or None if none is configured.

    None rather than a default: guessing a bucket name is how data ends up
    somewhere nobody is looking for it.
    """
    return os.environ.get("AIROPS_S3_BUCKET") or None


# --- retry ---------------------------------------------------------------------

# Bounded exponential backoff. The bound matters more than the exponent: an
# unbounded curve means a store that was briefly unreachable is retried an hour
# later, long after it came back, while the local disk fills.
# Measured: a 60-180 KB segment uploads in 2-6 s. 30 s is generous for that and
# short enough that a stuck request does not hold the loop while the local
# backlog grows.
CONNECT_TIMEOUT_S = 15.0
READ_TIMEOUT_S = 30.0

BASE_RETRY_S = 5.0
MAX_RETRY_S = 300.0


def backoff_delay(
    consecutive_failures: int,
    *,
    base_s: float = BASE_RETRY_S,
    max_s: float = MAX_RETRY_S,
    rng: random.Random | None = None,
) -> float:
    """Delay before the next attempt, with FULL jitter.

    Full jitter -- a uniform draw from [0, computed] rather than computed +- a
    wobble -- because a deterministic curve means every retry after a shared
    outage lands at the same instant. One collector does not stampede a store on
    its own, but the property costs nothing and the alternative has to be
    remembered later.

    Returns 0 for a healthy loop, so the common path pays nothing.
    """
    if consecutive_failures <= 0:
        return 0.0
    ceiling = min(max_s, base_s * (2 ** (consecutive_failures - 1)))
    return (rng or random).uniform(0.0, ceiling)


class UploadLoop:
    """Uploads sealed segments until told to stop.

    Runs beside the poll loop rather than inside it. Uploading inline would put
    network latency on the path between two polls, and a slow store would start
    costing observations -- the one thing the collector must not trade away.

    The spool is the handoff, and it is already crash-safe. Sealed segments are
    immutable, so the only state this touches that anyone else does is the
    checkpoint, which nothing else writes. No lock is needed and none is taken;
    a seal in flight simply has no `.ok` marker yet and is not picked up.
    """

    def __init__(
        self,
        uploader: Uploader,
        *,
        idle_interval_s: float = 30.0,
        base_retry_s: float = BASE_RETRY_S,
        max_retry_s: float = MAX_RETRY_S,
        rng: random.Random | None = None,
        clock: Any = time,
    ) -> None:
        self.uploader = uploader
        self.idle_interval_s = idle_interval_s
        self.base_retry_s = base_retry_s
        self.max_retry_s = max_retry_s
        self._rng = rng
        self._clock = clock
        self.consecutive_failures = 0
        self.cycles = 0
        self.retries = 0

    def run_cycle(self) -> int:
        """One pass over everything pending. Returns how many failed.

        A failure does not abort the pass: the next segment may well succeed,
        and stopping early would let one poisoned segment block every other.
        """
        pending = self.uploader.pending()
        self.cycles += 1
        if not pending:
            self.consecutive_failures = 0
            return 0

        failed = 0
        for segment in pending:
            if self.uploader.upload_one(segment) is None:
                failed += 1

        if failed:
            self.consecutive_failures += 1
            self.retries += failed
            metrics.add(metrics.upload_retries, failed)
        else:
            self.consecutive_failures = 0
        return failed

    def wait(self, stop: threading.Event) -> None:
        """Sleep until the next cycle, or until asked to stop.

        Waits on the event rather than sleeping, so shutdown is immediate
        instead of up to a full interval late.
        """
        delay = self.idle_interval_s
        if self.consecutive_failures:
            delay = backoff_delay(
                self.consecutive_failures,
                base_s=self.base_retry_s,
                max_s=self.max_retry_s,
                rng=self._rng,
            )
        stop.wait(max(0.0, delay))

    def run(self, stop: threading.Event) -> None:
        """Cycle until stopped. Never raises.

        An exception escaping here would kill the upload thread silently and
        leave the collector spooling into a backlog nobody was draining. Every
        failure is already counted; this is the last line of defence.
        """
        while not stop.is_set():
            try:
                self.run_cycle()
            except Exception as exc:
                self.uploader.stats.record_failure(f"cycle_{type(exc).__name__}")
                self.consecutive_failures += 1
            self.wait(stop)

    def drain(self, deadline_s: float = 30.0) -> int:
        """A final pass on shutdown. Returns segments still pending afterwards.

        Best effort and time-boxed. Anything left is safe on disk and will be
        uploaded by the next run -- the checkpoint is what decides, not this.
        """
        started = self._clock.monotonic()
        try:
            while self.uploader.pending() and self._clock.monotonic() - started < deadline_s:
                if self.run_cycle() == 0:
                    break
                # Back off here too. An earlier version looped with no delay,
                # and against an unreachable store it spun as fast as the CPU
                # allowed -- a measured run recorded 1,698 retries in 60 s,
                # which is not retrying, it is hammering. The remaining
                # deadline caps the wait so drain still finishes on time.
                remaining = deadline_s - (self._clock.monotonic() - started)
                if remaining <= 0:
                    break
                delay = backoff_delay(
                    self.consecutive_failures,
                    base_s=self.base_retry_s,
                    max_s=self.max_retry_s,
                    rng=self._rng,
                )
                self._stop_or_sleep(min(delay, remaining))
        except Exception as exc:
            self.uploader.stats.record_failure(f"drain_{type(exc).__name__}")
        return len(self.uploader.pending())

    def _stop_or_sleep(self, seconds: float) -> None:
        """Sleep, unless the clock is a fake one that cannot."""
        if seconds > 0 and hasattr(self._clock, "sleep"):
            self._clock.sleep(seconds)
