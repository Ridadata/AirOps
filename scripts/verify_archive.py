#!/usr/bin/env python
"""Verify an OpenSky archive is genuinely intact.

Exit 0 if the archive is complete and readable, non-zero otherwise.

Why this is stricter than it looks like it needs to be. Day 1 produced THREE
distinct classes of corruption from interrupted ranged downloads, each of which
passed the previous check:

  1. truncated file            -- caught by comparing size to Content-Length
  2. right size, bad tar       -- caught by opening the tar (h07)
  3. right size, VALID tar,    -- caught ONLY by decompressing (h04)
     corrupt gzip member          `zlib.error: invalid block type`

Class 3 is the reason this decompresses the whole member. `tarfile` reads only
the tar headers, so it happily accepts an archive whose payload is misaligned
garbage. And a truncated gzip stream decodes fine up to the cut point, so a
partial read would not catch it either -- the stream must be consumed to the end.

S3 ETag was evaluated as a cheaper alternative and rejected: it equals the file
MD5 only for single-part uploads (h12), while larger objects carry a multipart
ETag (h16: '...-42') that is not the file's MD5.

Cost: ~4 s per hourly archive. Paid once, at fetch time.
"""

from __future__ import annotations

import gzip
import sys
import tarfile
from pathlib import Path


def verify(path: Path, expected_size: int | None = None) -> tuple[bool, str]:
    if not path.exists():
        return False, "missing"

    actual = path.stat().st_size
    if expected_size is not None and actual != expected_size:
        return False, f"size {actual} != expected {expected_size}"

    try:
        with tarfile.open(path, "r") as tf:
            members = [m for m in tf.getmembers() if m.name.endswith(".csv.gz")]
            if not members:
                return False, "no .csv.gz member"
            fh = tf.extractfile(members[0])
            if fh is None:
                return False, "member not extractable"
            # Consume the ENTIRE decompressed stream. Anything less would accept
            # a truncated gzip, which decodes cleanly up to the cut.
            nbytes = 0
            with gzip.GzipFile(fileobj=fh) as gz:
                while chunk := gz.read(1 << 22):
                    nbytes += len(chunk)
            if nbytes == 0:
                return False, "empty after decompression"
    except Exception as e:
        return False, f"{type(e).__name__}: {str(e).splitlines()[0][:80]}"

    return True, f"ok ({actual} B -> {nbytes} B decompressed)"


def main() -> int:
    if len(sys.argv) < 2:
        print("usage: verify_archive.py FILE [expected_size]", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    expected = int(sys.argv[2]) if len(sys.argv) > 2 else None
    ok, msg = verify(path, expected)
    print(msg)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
