"""Crash boundaries, exercised by actually killing processes.

The spool's promises are all about what survives a death, so they are tested by
dying. `Popen.kill()` is `TerminateProcess` on Windows and `SIGKILL` on POSIX;
neither is catchable, so no `finally`, no `atexit` and no buffer flush runs.

The most important test here is the RESTART one. The previous newline-delimited
spool passed a kill test and still lost data, because the test killed the
collector once and read the corpse -- it never started a second process against
the same directory, which is exactly where the damage happened.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from airops.contracts.spool import (
    OPEN_DIR,
    SEALED_DIR,
    encode,
    is_sealed,
    read_frames,
    valid_prefix_length,
)
from services.collector.spool import Spool

pytestmark = pytest.mark.integration

REPO = Path(__file__).resolve().parents[2]
SPAWN_TIMEOUT_S = 60.0
RECORDS_BEFORE_KILL = 5

# A child that appends framed records forever, so the parent can kill it at an
# arbitrary instant -- including mid-write.
CHILD = """
import json, sys, time
from pathlib import Path
from services.collector.spool import Spool

root = Path(sys.argv[1])
spool = Spool(root, max_bytes=1 << 30, max_seconds=1e9)
spool.recover()
i = 0
while True:
    spool.append(json.dumps({"time": 1656288000 + i, "seq": i, "pad": "x" * 200}).encode())
    i += 1
    time.sleep(0.01)
"""


def spawn(tmp_path: Path, root: Path) -> subprocess.Popen[bytes]:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(REPO) + os.pathsep + environment.get("PYTHONPATH", "")
    return subprocess.Popen(
        [sys.executable, str(script), str(root)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        cwd=str(REPO),
        env=environment,
    )


def open_segment(root: Path) -> Path | None:
    found = sorted((root / OPEN_DIR).glob("seg-*.frames"))
    return found[0] if found else None


def records_in(root: Path) -> list[dict]:
    """Every record recoverable from the whole spool, open and sealed."""
    out: list[dict] = []
    for directory in (SEALED_DIR, OPEN_DIR):
        for segment in sorted((root / directory).glob("seg-*.frames")):
            payloads, _ = read_frames(segment.read_bytes())
            out.extend(json.loads(p) for p in payloads)
    return out


def run_until_written(tmp_path: Path, root: Path, count: int) -> subprocess.Popen[bytes]:
    process = spawn(tmp_path, root)
    deadline = time.monotonic() + SPAWN_TIMEOUT_S
    while time.monotonic() < deadline:
        if len(records_in(root)) >= count:
            return process
        if process.poll() is not None:
            error = (process.stderr.read() if process.stderr else b"").decode(errors="replace")
            process.kill()
            pytest.fail("spool child exited early: " + error)
        time.sleep(0.05)
    process.kill()
    pytest.fail(f"child wrote fewer than {count} records in time")


def abandon(spool: Spool) -> None:
    """Drop the writer's handle WITHOUT sealing -- what a killed process leaves.

    Recovery assumes the previous writer is gone, and on Windows that is not a
    formality: renaming a file another handle still holds raises WinError 32. A
    test that skipped this step would be recovering a spool nobody had stopped
    writing to, which is not the situation recovery exists for.
    """
    if spool._handle is not None:
        spool._handle.close()
        spool._handle = None


# --- the restart regression ---------------------------------------------------


def test_a_restart_does_not_corrupt_the_previous_segment(tmp_path: Path) -> None:
    """THE regression.

    The old newline-delimited spool opened in append mode and never inspected
    the file. A killed writer left a torn line with no trailing newline, and the
    first write after restart was glued onto that fragment -- destroying two
    records and burying an unparseable one in the MIDDLE of the segment, where
    every reader skipped it silently.

    Recovery now truncates to the last verified frame before anything new is
    appended, so a restart cannot corrupt what a previous run wrote.
    """
    root = tmp_path / "spool"

    first = run_until_written(tmp_path, root, RECORDS_BEFORE_KILL)
    before = records_in(root)
    first.kill()
    first.wait(timeout=30)
    if first.stderr:
        first.stderr.close()

    # Restart against the same directory. This is the step the old test never took.
    second = run_until_written(tmp_path, root, len(before) + 3)
    second.kill()
    second.wait(timeout=30)
    if second.stderr:
        second.stderr.close()

    after = records_in(root)

    # Nothing the first run durably wrote was destroyed by the second.
    seqs_before = {r["seq"] for r in before}
    seqs_after = {r["seq"] for r in after}
    assert seqs_before <= seqs_after, "the restart destroyed records the first run had written"

    # And every byte of every segment is a verified frame -- no glued record,
    # nothing unreadable buried in the middle.
    for directory in (SEALED_DIR, OPEN_DIR):
        for segment in sorted((root / directory).glob("seg-*.frames")):
            data = segment.read_bytes()
            assert valid_prefix_length(data) == len(data), f"{segment.name} carries damage"


def test_a_writer_never_appends_onto_a_torn_fragment(tmp_path: Path) -> None:
    """THE old bug, exercised directly.

    Hand-craft exactly what a killed writer leaves: a segment whose last frame
    is half written. Then start a writer against that directory. The old
    collector opened such a file in append mode and glued its next record onto
    the fragment, destroying both.

    Two independent mechanisms now prevent it -- recovery truncates and seals
    the abandoned segment, and a new run allocates a fresh sequence rather than
    reopening anything. This asserts the OUTCOME, so it holds whichever
    mechanism is doing the work, and fails if both are removed.
    """
    root = tmp_path / "spool"
    (root / OPEN_DIR).mkdir(parents=True)
    torn = root / OPEN_DIR / "seg-000000-deadbeef.frames"
    intact = encode(b'{"seq":0}')
    torn.write_bytes(intact + encode(b'{"seq":1}')[:7])  # a write that died

    spool = Spool(root)
    spool.recover()
    spool.append(b'{"seq":2}')
    spool.seal()

    # Every byte of every segment verifies. A glued record would fail here.
    for directory in (SEALED_DIR, OPEN_DIR):
        for segment in sorted((root / directory).glob("seg-*.frames")):
            data = segment.read_bytes()
            assert valid_prefix_length(data) == len(data), f"{segment.name} carries a torn record"

    # The record written before the crash survived; the torn one did not come
    # back as something else.
    recovered = records_in(root)
    seqs = sorted(r["seq"] for r in recovered)
    assert seqs == [0, 2], f"expected the intact record and the new one, got {seqs}"


def test_a_restart_seals_what_the_previous_run_left_open(tmp_path: Path) -> None:
    """A segment a dead process was writing is finished by the next one.

    Leaving it open would hide it from the uploader forever: unsealed means
    "still being written", and nobody is writing it any more.
    """
    root = tmp_path / "spool"
    process = run_until_written(tmp_path, root, RECORDS_BEFORE_KILL)
    process.kill()
    process.wait(timeout=30)
    if process.stderr:
        process.stderr.close()

    assert open_segment(root) is not None, "the killed run left nothing open; test proves nothing"

    Spool(root).recover()

    assert open_segment(root) is None
    sealed = sorted((root / SEALED_DIR).glob("seg-*.frames"))
    assert sealed and all(is_sealed(s) for s in sealed)


def test_a_hard_kill_loses_at_most_the_record_in_flight(tmp_path: Path) -> None:
    """The stated loss bound, measured rather than asserted in a docstring."""
    root = tmp_path / "spool"
    process = run_until_written(tmp_path, root, RECORDS_BEFORE_KILL)
    before = len(records_in(root))
    process.kill()
    process.wait(timeout=30)
    if process.stderr:
        process.stderr.close()

    after = len(records_in(root))
    assert after >= before, "records that were already fsynced went missing"

    data = (open_segment(root) or Path(os.devnull)).read_bytes()
    lost = len(data) - valid_prefix_length(data)
    assert lost >= 0
    # At most one partial frame can be outstanding, because each append is
    # fsynced before the next begins.
    assert lost <= 8 + 4096, f"{lost} bytes unaccounted for -- more than one record in flight"


# --- durability mechanics -----------------------------------------------------


def test_append_fsyncs_every_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The fsync IS the loss bound. Without it a record lives in the page cache
    and a host power loss takes it, while §22.3 claims otherwise -- so it is
    spied on rather than assumed."""
    calls: list[int] = []
    real_fsync = os.fsync

    def spy(fd: int) -> None:
        calls.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)

    spool = Spool(tmp_path / "spool")
    spool.append(b'{"a":1}')
    spool.append(b'{"a":2}')

    assert len(calls) >= 2, "an append did not reach stable storage"


def test_recovery_truncates_a_torn_tail(tmp_path: Path) -> None:
    root = tmp_path / "spool"
    spool = Spool(root)
    spool.append(b'{"a":1}')
    spool.append(b'{"a":2}')
    segment = open_segment(root)
    assert segment is not None
    good = segment.stat().st_size

    abandon(spool)
    with segment.open("ab") as handle:  # a write that died partway
        handle.write(encode(b'{"a":3}')[:6])

    recovered = Spool(root)
    stats = recovered.recover()

    assert stats.bytes_discarded == 6
    assert stats.bytes_recovered == good
    payloads, _ = read_frames(sorted((root / SEALED_DIR).glob("*.frames"))[0].read_bytes())
    assert payloads == [b'{"a":1}', b'{"a":2}']


def test_recovery_stops_at_damage_in_the_middle(tmp_path: Path) -> None:
    """Corruption before the end is not skipped. Everything after it is
    discarded, because a reader cannot know whether what follows is a real frame
    or a coincidence."""
    root = tmp_path / "spool"
    spool = Spool(root)
    spool.append(b'{"a":1}')
    first = open_segment(root)
    assert first is not None
    boundary = first.stat().st_size
    spool.append(b'{"a":2}')
    spool.append(b'{"a":3}')

    abandon(spool)
    data = bytearray(first.read_bytes())
    data[boundary + 10] ^= 0xFF
    first.write_bytes(bytes(data))

    Spool(root).recover()

    payloads, _ = read_frames(sorted((root / SEALED_DIR).glob("*.frames"))[0].read_bytes())
    assert payloads == [b'{"a":1}']


def test_an_unsealed_segment_is_never_offered_as_complete(tmp_path: Path) -> None:
    """`is_sealed` requires the marker AND a matching size. Either alone would
    let a partial file be treated as finished."""
    root = tmp_path / "spool"
    spool = Spool(root)
    spool.append(b'{"a":1}')
    segment = open_segment(root)
    assert segment is not None
    assert not is_sealed(segment)

    sealed = spool.seal()
    assert sealed is not None and is_sealed(sealed)

    # A marker that disagrees with the file is not a seal.
    sealed.with_name(sealed.name + ".ok").write_text("999999")
    assert not is_sealed(sealed)


def test_an_empty_segment_is_removed_rather_than_sealed(tmp_path: Path) -> None:
    """An empty segment uploaded as if it were data would overstate coverage."""
    root = tmp_path / "spool"
    spool = Spool(root)
    spool._open_new()
    assert spool.seal() is None
    assert sorted((root / SEALED_DIR).glob("*.frames")) == []


def test_sequence_numbers_never_repeat_across_restarts(tmp_path: Path) -> None:
    """Two segments sharing a sequence would upload to the same object key and
    silently overwrite each other."""
    root = tmp_path / "spool"
    names: set[str] = set()
    for _ in range(4):
        spool = Spool(root)
        spool.recover()
        spool.append(b'{"a":1}')
        sealed = spool.seal()
        assert sealed is not None
        names.add(sealed.name)

    assert len(names) == 4
    seqs = sorted(int(n.split("-")[1]) for n in names)
    assert seqs == [0, 1, 2, 3]
