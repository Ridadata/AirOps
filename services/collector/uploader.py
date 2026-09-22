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

    Nothing here reads, logs or returns a secret value; NFR-07 holds.
    """
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=endpoint_url or os.environ.get("AIROPS_S3_ENDPOINT"),
        # R2 requires the literal region "auto"; S3 wants a real one. The
        # default suits the provider actually in use and is overridable.
        region_name=region or os.environ.get("AIROPS_S3_REGION", "auto"),
        aws_access_key_id=os.environ.get("AIROPS_S3_ACCESS_KEY_ID"),
        aws_secret_access_key=os.environ.get("AIROPS_S3_SECRET_ACCESS_KEY"),
    )


def configured_bucket() -> str | None:
    """The bucket to upload into, or None if none is configured.

    None rather than a default: guessing a bucket name is how data ends up
    somewhere nobody is looking for it.
    """
    return os.environ.get("AIROPS_S3_BUCKET") or None
