"""The spool record format (project_description §22.2).

```
┌────────────┬────────────┬─────────────────────┐
│ len uint32 │ crc32 u32  │ payload             │
└────────────┴────────────┴─────────────────────┘
```

This is a CONTRACT, which is why it lives here rather than with either side of
it. `services.collector` writes these frames and `airops.adapters.opensky_live`
reads them; §58's "NO shared deps" for the collector means sharing the
vocabulary, not the code around it. Same argument that puts `arrow_schema.py`
in this package.

**Why framing at all, when the payload is JSON.** A torn write is detectable in
newline-delimited JSON only while the damage stays at the end of the file. It
does not: a collector that is killed mid-write and then restarted appends
directly onto the fragment, and the unparseable record ends up in the MIDDLE of
the segment where a reader skips it silently. That is not a hypothetical -- it
is the bug this format replaces.

With a length and a CRC, every record carries its own proof. Recovery becomes
"truncate to the end of the last frame that verifies" rather than "truncate to
the last newline and hope", and corruption anywhere in the file is found rather
than stepped over.

Big-endian, because a spool file may outlive the machine that wrote it and
network order is the one byte order nobody has to look up.
"""

from __future__ import annotations

import json
import re
import struct
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# len + crc32, both unsigned 32-bit, network order.
HEADER = struct.Struct("!II")
HEADER_SIZE = HEADER.size

# A corrupt length field is indistinguishable from a real one until the CRC is
# checked, and by then a bogus 3 GB read has already been attempted. This bound
# is what stops a single flipped bit becoming an allocation failure. One OpenSky
# response for the project bbox is ~115 kB; 16 MiB is four orders of magnitude
# of headroom and still refuses anything absurd.
MAX_PAYLOAD_BYTES = 16 * 1024 * 1024


class FrameError(Exception):
    """A frame could not be decoded. Carries how far the file was still good."""

    def __init__(self, message: str, valid_bytes: int) -> None:
        super().__init__(message)
        self.valid_bytes = valid_bytes


@dataclass(frozen=True)
class Frame:
    """One decoded record and where it ended in the file."""

    payload: bytes
    end_offset: int


def encode(payload: bytes) -> bytes:
    """Wrap a payload in its length and CRC.

    Raises rather than truncating an oversized payload: silently writing a frame
    no reader will accept is the failure this format exists to prevent.
    """
    if len(payload) > MAX_PAYLOAD_BYTES:
        raise ValueError(f"payload of {len(payload)} bytes exceeds the {MAX_PAYLOAD_BYTES} limit")
    return HEADER.pack(len(payload), zlib.crc32(payload)) + payload


def iter_frames(data: bytes) -> Iterator[Frame]:
    """Decode frames until the data ends cleanly or stops making sense.

    Stops at the first frame that does not verify, raising `FrameError` with the
    offset where the good data ended. A caller recovering a segment wants that
    offset; a caller reading a sealed segment wants the exception.
    """
    offset = 0
    total = len(data)

    while offset < total:
        if total - offset < HEADER_SIZE:
            raise FrameError(f"truncated header at offset {offset}", offset)

        length, expected_crc = HEADER.unpack_from(data, offset)
        if length > MAX_PAYLOAD_BYTES:
            raise FrameError(f"implausible frame length {length} at offset {offset}", offset)

        start = offset + HEADER_SIZE
        end = start + length
        if end > total:
            raise FrameError(f"truncated payload at offset {offset}", offset)

        payload = data[start:end]
        if zlib.crc32(payload) != expected_crc:
            raise FrameError(f"crc mismatch at offset {offset}", offset)

        yield Frame(payload=payload, end_offset=end)
        offset = end


def valid_prefix_length(data: bytes) -> int:
    """How many bytes of `data` are complete, verified frames.

    This is the recovery primitive: truncating a segment to this length leaves
    exactly the records that were durably and correctly written, and discards a
    partial write without touching anything before it.

    Returns 0 for empty or entirely-corrupt data, which is the honest answer --
    a segment whose very first frame is bad has no trustworthy prefix.
    """
    good = 0
    try:
        for frame in iter_frames(data):
            good = frame.end_offset
    except FrameError as error:
        return error.valid_bytes
    return good


def read_frames(data: bytes) -> tuple[list[bytes], int]:
    """Every intact payload, and the byte count they occupy.

    The counterpart to `valid_prefix_length` for readers: it never raises, so a
    torn tail costs the last record rather than the file. The returned length
    lets a caller tell "read everything" from "stopped early", which is the
    difference between a complete segment and a damaged one.
    """
    payloads: list[bytes] = []
    good = 0
    try:
        for frame in iter_frames(data):
            payloads.append(frame.payload)
            good = frame.end_offset
    except FrameError:
        pass
    return payloads, good


OPEN_DIR = "open"
SEALED_DIR = "sealed"
SEGMENT_SUFFIX = ".frames"
SEAL_MARKER_SUFFIX = ".ok"

# seg-<seq>-<uuid8>.frames. The uuid is fixed when the segment is created and
# carried in the filename, so re-uploading a segment always produces the same
# object key -- which is what makes a re-upload after a crash idempotent.
SEGMENT_NAME = re.compile(r"^seg-(\d{6})-([0-9a-f]{8})" + re.escape(SEGMENT_SUFFIX) + r"$")


def segment_seq(path: Path) -> int | None:
    """The sequence number in a segment filename, or None if it is not one."""
    match = SEGMENT_NAME.match(path.name)
    return int(match.group(1)) if match else None


def seal_marker(segment: Path) -> Path:
    return segment.with_name(segment.name + SEAL_MARKER_SUFFIX)


def is_sealed(segment: Path) -> bool:
    """Complete means: the marker exists AND agrees with the file's size.

    Both halves matter. A marker alone could have been written before the last
    flush landed; a size alone proves nothing about whether anyone finished.
    """
    marker = seal_marker(segment)
    if not marker.exists() or not segment.exists():
        return False
    try:
        return int(marker.read_text().strip()) == segment.stat().st_size
    except (ValueError, OSError):
        return False


def sealed_segments(root: Path) -> list[Path]:
    """Every sealed segment, oldest first. Unsealed files are not returned."""
    directory = root / SEALED_DIR
    if not directory.is_dir():
        return []
    found = [p for p in sorted(directory.glob(f"seg-*{SEGMENT_SUFFIX}")) if is_sealed(p)]
    return sorted(found, key=lambda p: segment_seq(p) or 0)


def segment_day_hour(segment: Path, data: bytes | None = None) -> tuple[str, str]:
    """The partition a segment belongs to, read from its own first record.

    From the DATA, not the file's mtime or its name: a segment is named by
    sequence, may span an hour boundary, and may be uploaded long after it was
    written. It still belongs to the hour it observed.

    Falls back to the current hour only when no record carries a readable
    timestamp, which a sealed segment should never do.
    """
    payloads, _ = read_frames(data if data is not None else segment.read_bytes())
    for payload in payloads:
        try:
            moment = datetime.fromtimestamp(float(json.loads(payload)["time"]), tz=UTC)
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue
        return moment.date().isoformat(), f"{moment.hour:02d}"

    now = datetime.now(UTC)
    return now.date().isoformat(), f"{now.hour:02d}"
