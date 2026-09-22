"""The write-ahead spool (project_description §22).

Every response is framed, appended and **fsynced** before the poll is counted as
a success. That ordering is the loss bound: a poll this process reports as
written is on stable storage, and one that is not reported is not claimed.

```
<root>/open/seg-000007-a1b2c3d4.frames     being written
<root>/sealed/seg-000007-a1b2c3d4.frames   immutable, ready to upload
<root>/sealed/seg-000007-a1b2c3d4.frames.ok   byte count, written last
```

**Sealing reuses the repository's existing idiom.** `scripts/fetch_hour.sh` and
`OpenSkySampleAdapter.local_files()` already treat a `.ok` sidecar holding the
byte count as the only proof a file is complete; a reader that ignores files
without one cannot mistake a partial artefact for a whole one. The same rule
applies here, for the same reason.

**Recovery is precise rather than hopeful.** On open, the segment is scanned and
truncated to the end of the last CRC-valid frame. The previous newline-delimited
format could only truncate to the last newline, which is why a kill-then-restart
used to glue two records together and bury an unreadable one mid-file.
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Protocol

from airops.contracts.spool import (
    OPEN_DIR,
    SEALED_DIR,
    SEGMENT_SUFFIX,
    encode,
    seal_marker,
    segment_seq,
    valid_prefix_length,
)
from airops.obs import metrics

# §22.2 specifies 32 MB or 15 minutes, whichever comes first. Measurement says
# the size cap never fires: at the default 10 s cadence the live feed produces
# 11.0-13.4 KB per response, so 32 MiB takes **7 to 8 hours** to fill and time
# is the only trigger that ever runs. A cap that cannot be reached is not a
# second condition, it is a comment.
#
# The window is therefore what sets the exposure: a segment is not eligible for
# upload until it is sealed, so the newest data lives on local disk alone for up
# to one window. At the measured upper rate the choice costs:
#
#   15 min -> 1,176 KiB/segment,    96 PUTs/day  (0.29% of R2's free Class A)
#    5 min ->   392 KiB/segment,   288 PUTs/day  (0.86%)
#    1 min ->    78 KiB/segment, 1,440 PUTs/day  (4.32%)
#
# 5 minutes cuts worst-case local-only exposure threefold for an extra 0.57% of
# a free-tier allowance. 1 minute buys another fivefold reduction for objects
# small enough that per-request overhead starts to dominate, and for a request
# rate that would matter if the bbox ever grew. So: five.
#
# The size cap stays, unreachable at today's volume, because the bbox is a
# configuration value. Widen it enough and the cap becomes the binding one.
MAX_SEGMENT_BYTES = 32 * 1024 * 1024
MAX_SEGMENT_SECONDS = 5 * 60


def _fsync_directory(directory: Path) -> None:
    """Make a rename durable.

    Renaming a file is a directory operation, so fsyncing the file is not
    enough: without this the seal can be lost while the data survives, leaving a
    complete segment that nothing will ever upload. Not available on Windows,
    where opening a directory is not permitted -- the rename is still ordered,
    it is simply not forced.
    """
    try:
        fd = os.open(directory, os.O_RDONLY)
    except (OSError, AttributeError):
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


class Clock(Protocol):
    """Just the part of `time` this needs, so a test can hand over a fake
    one without the rotation clock becoming untestable wall-clock."""

    def monotonic(self) -> float: ...


@dataclass
class SpoolStats:
    """What the spool did. Every field is a count of something that happened,
    never an estimate."""

    records_written: int = 0
    bytes_written: int = 0
    segments_sealed: int = 0
    bytes_recovered: int = 0
    bytes_discarded: int = 0
    write_failures: dict[str, int] = field(default_factory=dict)

    def record_failure(self, reason: str) -> None:
        self.write_failures[reason] = self.write_failures.get(reason, 0) + 1


class Spool:
    """An append-only, fsynced, self-recovering record spool.

    One writer per root directory. Sequence numbers are derived from what is on
    disk rather than from a counter file, so there is no second piece of state
    to fall out of step with the segments themselves.
    """

    def __init__(
        self,
        root: Path,
        *,
        max_bytes: int = MAX_SEGMENT_BYTES,
        max_seconds: float = MAX_SEGMENT_SECONDS,
        clock: Clock = time,
    ) -> None:
        self.root = Path(root)
        self.max_bytes = max_bytes
        self.max_seconds = max_seconds
        self._clock = clock
        self.stats = SpoolStats()

        (self.root / OPEN_DIR).mkdir(parents=True, exist_ok=True)
        (self.root / SEALED_DIR).mkdir(parents=True, exist_ok=True)

        self._path: Path | None = None
        self._handle: IO[bytes] | None = None
        self._size = 0
        self._opened_at = 0.0

    # -- recovery ----------------------------------------------------------

    def recover(self) -> SpoolStats:
        """Make the spool safe to append to, then return what recovery cost.

        Any segment left in `open/` is from a previous run. It is truncated to
        its last verified frame and sealed: a restarting collector never appends
        to a file it did not open, which is precisely the bug this replaces.
        """
        for path in sorted((self.root / OPEN_DIR).glob(f"seg-*{SEGMENT_SUFFIX}")):
            data = path.read_bytes()
            good = valid_prefix_length(data)
            discarded = len(data) - good

            if discarded:
                with path.open("r+b") as handle:
                    handle.truncate(good)
                    handle.flush()
                    os.fsync(handle.fileno())
                self.stats.bytes_discarded += discarded
                metrics.add(metrics.spool_recovery_truncations, 1)
                metrics.add(metrics.spool_bytes_discarded, discarded)
                # Recovery truncated, which means a frame failed to verify. A
                # torn tail after a crash is expected; a sustained rate is the
                # storage damaging data underneath us.
                metrics.add(metrics.spool_crc_failures, 1)

            if good == 0:
                # Nothing survived. Removing it is honest: an empty segment
                # uploaded as if it were data would be a lie about coverage.
                path.unlink()
                seal_marker(path).unlink(missing_ok=True)
                continue

            self.stats.bytes_recovered += good
            self._seal(path, good)

        return self.stats

    # -- writing -----------------------------------------------------------

    def append(self, payload: bytes) -> int:
        """Frame, append and fsync one record. Returns its byte cost.

        Raises `OSError` on a write failure rather than swallowing it -- the
        caller decides whether a full disk is fatal, and it must not count the
        poll as written either way.
        """
        frame = encode(payload)
        self._ensure_open(len(frame))

        assert self._handle is not None
        self._handle.write(frame)
        self._handle.flush()
        # THE loss bound. Without this the record lives in the page cache and a
        # host power loss takes it, while §22.3 claims otherwise.
        os.fsync(self._handle.fileno())

        self._size += len(frame)
        self.stats.records_written += 1
        self.stats.bytes_written += len(frame)
        metrics.add(metrics.spool_bytes_written, len(frame))
        return len(frame)

    def _ensure_open(self, incoming: int) -> None:
        if self._handle is not None and self._should_rotate(incoming):
            self.seal()
        if self._handle is None:
            self._open_new()

    def _should_rotate(self, incoming: int) -> bool:
        if self._size + incoming > self.max_bytes:
            return True
        return (self._clock.monotonic() - self._opened_at) >= self.max_seconds

    def _next_seq(self) -> int:
        """One past the highest sequence anywhere on disk.

        Both directories are scanned. Taking the maximum over sealed segments
        alone would reuse a number after a crash that left an open segment
        behind, and two different files sharing a sequence would upload to the
        same key and silently overwrite each other.
        """
        seqs = [
            seq
            for directory in (OPEN_DIR, SEALED_DIR)
            for path in (self.root / directory).glob(f"seg-*{SEGMENT_SUFFIX}")
            if (seq := segment_seq(path)) is not None
        ]
        return max(seqs, default=-1) + 1

    def _open_new(self) -> None:
        name = f"seg-{self._next_seq():06d}-{uuid.uuid4().hex[:8]}{SEGMENT_SUFFIX}"
        self._path = self.root / OPEN_DIR / name
        self._handle = self._path.open("ab")
        self._size = self._path.stat().st_size
        self._opened_at = self._clock.monotonic()

    # -- sealing -----------------------------------------------------------

    def seal(self) -> Path | None:
        """Close the open segment and publish it as complete.

        Returns the sealed path, or None if there was nothing open. An empty
        segment is removed rather than sealed -- there is no point uploading a
        file that says nothing, and its existence would overstate coverage.
        """
        if self._handle is None or self._path is None:
            return None

        self._handle.flush()
        os.fsync(self._handle.fileno())
        self._handle.close()
        path, size = self._path, self._size
        self._handle, self._path, self._size = None, None, 0

        if size == 0:
            path.unlink(missing_ok=True)
            return None

        return self._seal(path, size)

    def _seal(self, path: Path, size: int) -> Path:
        """Move to sealed/ and write the marker LAST.

        The order is the whole guarantee: a crash between the rename and the
        marker leaves an unsealed file that recovery will finish, whereas a
        marker written first could advertise a file that is not there yet.
        """
        destination = self.root / SEALED_DIR / path.name
        os.replace(path, destination)
        _fsync_directory(destination.parent)

        marker = seal_marker(destination)
        with marker.open("w") as handle:
            handle.write(str(size))
            handle.flush()
            os.fsync(handle.fileno())
        _fsync_directory(destination.parent)

        self.stats.segments_sealed += 1
        metrics.add(metrics.spool_segments_sealed, 1)
        return destination

    # -- lifecycle ---------------------------------------------------------

    def close(self) -> Path | None:
        return self.seal()

    def __enter__(self) -> Spool:
        self.recover()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
