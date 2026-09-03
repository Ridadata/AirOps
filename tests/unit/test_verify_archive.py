"""Tests for archive integrity verification.

Day 1 produced three distinct classes of corruption from interrupted ranged
downloads, each of which passed the check that preceded it. These tests pin all
three, because the failure mode is silent: a partially-decodable gzip yields
valid-looking rows and every downstream count is quietly wrong.
"""

from __future__ import annotations

import gzip
import io
import tarfile

from scripts.verify_archive import verify

CSV = b"time,icao24,lat,lon\n1656331200,484559,52.5,4.7\n"


def make_archive(path, payload: bytes | None = None) -> int:
    """Build a valid states_*.csv.tar (gzipped CSV inside a tar)."""
    gz = payload if payload is not None else gzip.compress(CSV)
    with tarfile.open(path, "w") as tf:
        info = tarfile.TarInfo("states_2022-06-27-12.csv.gz")
        info.size = len(gz)
        tf.addfile(info, io.BytesIO(gz))
    return path.stat().st_size


def test_valid_archive_verifies(tmp_path) -> None:
    p = tmp_path / "a.csv.tar"
    size = make_archive(p)
    ok, msg = verify(p, size)
    assert ok, msg


def test_missing_file(tmp_path) -> None:
    ok, msg = verify(tmp_path / "nope.csv.tar")
    assert not ok and msg == "missing"


def test_class1_truncated_file_is_rejected(tmp_path) -> None:
    """Right content, wrong length -- caught by the size check."""
    p = tmp_path / "a.csv.tar"
    size = make_archive(p)
    p.write_bytes(p.read_bytes()[: size // 2])
    ok, msg = verify(p, size)
    assert not ok and "size" in msg


def test_class2_right_size_but_not_a_tar_is_rejected(tmp_path) -> None:
    """Exactly the expected length, but the bytes are not a tar (observed on
    hour 07: ranged retry duplicated bytes in one part and shorted another)."""
    p = tmp_path / "a.csv.tar"
    size = make_archive(p)
    p.write_bytes(b"\xff" * size)
    ok, msg = verify(p, size)
    assert not ok and "size" not in msg  # size matched; structure did not


def test_class3_valid_tar_but_corrupt_gzip_is_rejected(tmp_path) -> None:
    """The one that got through: tarfile reads only headers, so an archive whose
    .csv.gz payload is garbage opens fine and fails at decompression (hour 04)."""
    p = tmp_path / "a.csv.tar"
    size = make_archive(p, payload=b"\x1f\x8b" + b"\x00" * 200)  # gzip magic, junk body
    ok, _ = verify(p, size)
    assert not ok, "corrupt gzip payload must be rejected"


def test_truncated_gzip_is_rejected(tmp_path) -> None:
    """A truncated gzip decodes cleanly up to the cut, so the stream must be
    consumed to the end -- a partial read would accept this."""
    full = gzip.compress(CSV * 500)
    p = tmp_path / "a.csv.tar"
    size = make_archive(p, payload=full[: len(full) // 2])
    ok, _ = verify(p, size)
    assert not ok


def test_no_csv_gz_member(tmp_path) -> None:
    p = tmp_path / "a.csv.tar"
    with tarfile.open(p, "w") as tf:
        info = tarfile.TarInfo("README.txt")
        info.size = 4
        tf.addfile(info, io.BytesIO(b"nope"))
    ok, msg = verify(p, p.stat().st_size)
    assert not ok and "no .csv.gz member" in msg
