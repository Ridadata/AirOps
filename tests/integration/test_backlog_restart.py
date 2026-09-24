"""Restart with a NON-EMPTY backlog, proved by killing a real process.

The earlier restart test started from a clean spool, so it proved that a
restart does not corrupt what is there. It did not prove the case that actually
happens in service: the store was unreachable for a while, segments piled up,
and *then* the collector died. What has to survive that is the backlog -- every
sealed segment, the one that was still open, and the checkpoint's account of
which of them are already off the host.

`Popen.kill()` is `TerminateProcess` on Windows and `SIGKILL` on POSIX. Neither
is catchable, so no `finally`, no `atexit` and no flush runs: the second process
inherits exactly what the disk held at the instant the first one stopped.

Phase 1 points the uploader at a closed port, so the backlog is real rather than
mocked. Phase 2 points it at LocalStack. The store is an emulator (ADR-033) and
this is not a durability claim; it is a claim about reconciliation, and for that
the API semantics are what matter.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from airops.contracts.spool import OPEN_DIR, SEALED_DIR, read_frames, sealed_segments
from services.collector.uploader import CHECKPOINT_NAME, read_checkpoint

pytestmark = pytest.mark.iac

REPO = Path(__file__).resolve().parents[2]
ENDPOINT = "http://localhost:4566"
# A port nothing listens on. ECONNREFUSED is immediate, so the backlog builds at
# the speed of the writer rather than at the speed of a network timeout.
DEAD_ENDPOINT = "http://127.0.0.1:1"
BUCKET = "airops-backlog-test"
BACKLOG_TARGET = 4
TIMEOUT_S = 90.0

# Writes framed records continuously while an upload loop drains beside it --
# the same two-thread arrangement `collect-live` runs in production.
CHILD = """
import json, sys, threading, time
from pathlib import Path
from services.collector.spool import Spool
from services.collector.uploader import Uploader, UploadLoop, s3_client

root, endpoint, bucket = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
# Each run stamps its records with its own range, so the test can tell a
# record the restart re-uploaded from one the restart wrote.
base = int(sys.argv[4])

# Rotate on TIME, as production does, not on size.
#
# An earlier version used a 3 KB size cap. At ~520 bytes a record that seals
# every six writes -- roughly every 120 ms -- so the window in which a segment
# is open was 120 ms wide, and the kill below landed outside it often enough to
# fail on a Linux runner while passing on Windows. Rotating every three seconds
# makes that window three seconds wide instead.
spool = Spool(root, max_bytes=1 << 30, max_seconds=3)
spool.recover()

loop = UploadLoop(
    Uploader(root, bucket, s3_client(endpoint_url=endpoint)),
    idle_interval_s=0.2,
    base_retry_s=0.2,
    max_retry_s=1.0,
)
threading.Thread(target=loop.run, args=(threading.Event(),), daemon=True).start()

i = base
while True:
    spool.append(json.dumps({"time": 1656288000 + i, "seq": i, "pad": "x" * 500}).encode())
    i += 1
    time.sleep(0.02)
"""


@pytest.fixture(scope="module")
def s3():
    boto3 = pytest.importorskip("boto3", reason="dev dependency")
    try:
        with urllib.request.urlopen(f"{ENDPOINT}/_localstack/health", timeout=10) as response:
            json.load(response)["services"]
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        pytest.skip(f"LocalStack not reachable at {ENDPOINT} ({exc}); run `make localstack`")

    client = boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        region_name="us-east-1",
        aws_access_key_id="test",
        aws_secret_access_key="test",
    )
    client.create_bucket(Bucket=BUCKET)
    yield client

    objects = client.list_objects_v2(Bucket=BUCKET).get("Contents", [])
    for obj in objects:
        client.delete_object(Bucket=BUCKET, Key=obj["Key"])
    client.delete_bucket(Bucket=BUCKET)


def spawn(tmp_path: Path, root: Path, endpoint: str, base: int = 0) -> subprocess.Popen[bytes]:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(REPO) + os.pathsep + environment.get("PYTHONPATH", "")
    environment["AIROPS_S3_ACCESS_KEY_ID"] = "test"
    environment["AIROPS_S3_SECRET_ACCESS_KEY"] = "test"
    environment["AIROPS_S3_REGION"] = "us-east-1"
    return subprocess.Popen(
        [sys.executable, str(script), str(root), endpoint, BUCKET, str(base)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        cwd=str(REPO),
        env=environment,
    )


def pending(root: Path) -> list[Path]:
    confirmed = read_checkpoint(root / CHECKPOINT_NAME)
    return [s for s in sealed_segments(root) if s.name not in confirmed]


def wait_for(process: subprocess.Popen[bytes], predicate, what: str) -> None:
    deadline = time.monotonic() + TIMEOUT_S
    while time.monotonic() < deadline:
        if predicate():
            return
        if process.poll() is not None:
            error = (process.stderr.read() if process.stderr else b"").decode(errors="replace")
            pytest.fail(f"child exited early while waiting for {what}: {error}")
        time.sleep(0.1)
    process.kill()
    pytest.fail(f"timed out waiting for {what}")


def open_segment_has_frames(root: Path) -> bool:
    """Whether a segment is open AND already carries a complete frame.

    An empty open file proves nothing: recovery has nothing to recover. What the
    restart has to survive is an open segment holding records the checkpoint has
    never heard of.
    """
    for segment in (root / OPEN_DIR).glob("seg-*.frames"):
        payloads, _ = read_frames(segment.read_bytes())
        if payloads:
            return True
    return False


def records_on_disk(root: Path) -> list[int]:
    """Every sequence number recoverable from the spool, open and sealed."""
    out: list[int] = []
    for directory in (SEALED_DIR, OPEN_DIR):
        for segment in sorted((root / directory).glob("seg-*.frames")):
            payloads, _ = read_frames(segment.read_bytes())
            out.extend(json.loads(p)["seq"] for p in payloads)
    return sorted(out)


def records_in_store(client, keys: list[str]) -> list[int]:
    out: list[int] = []
    for key in keys:
        body = client.get_object(Bucket=BUCKET, Key=key)["Body"].read()
        payloads, _ = read_frames(body)
        out.extend(json.loads(p)["seq"] for p in payloads)
    return sorted(out)


def test_a_backlog_survives_a_kill_and_drains_on_restart(tmp_path: Path, s3) -> None:
    """THE proof this milestone owes.

    Four assertions, in the order an operator would want them answered: nothing
    was lost, nothing was uploaded while unconfirmed, the restart drained what
    was waiting, and nothing arrived twice.
    """
    root = tmp_path / "spool"

    # --- phase 1: the store is unreachable and the backlog builds -------------
    first = spawn(tmp_path, root, DEAD_ENDPOINT)
    wait_for(first, lambda: len(pending(root)) >= BACKLOG_TARGET, "a backlog to build")
    # And wait until a segment is genuinely open with records in it, so the kill
    # lands mid-write rather than in the gap after a seal. Asserting that
    # afterwards without arranging it is how this test failed on one platform
    # and not the other.
    wait_for(first, lambda: open_segment_has_frames(root), "a segment to be open and non-empty")
    first.kill()
    first.wait(timeout=30)

    backlog = pending(root)
    before = records_on_disk(root)

    assert len(backlog) >= BACKLOG_TARGET, "the test did not actually build a backlog"
    assert read_checkpoint(root / CHECKPOINT_NAME) == {}, "something was confirmed while down"
    assert all(s.exists() for s in backlog), "a segment was deleted while unconfirmed"
    assert before, "nothing was collected at all"

    # The kill landed mid-write, so there is an open segment carrying records
    # the checkpoint has never heard of. It is part of the backlog too.
    assert list((root / OPEN_DIR).glob("seg-*.frames")), "no segment was open when the child died"

    # --- phase 2: restart against a store that works -------------------------
    second = spawn(tmp_path, root, ENDPOINT, base=1_000_000)
    wait_for(second, lambda: not pending(root), "the backlog to drain")
    second.kill()
    second.wait(timeout=30)

    confirmed = read_checkpoint(root / CHECKPOINT_NAME)
    keys = [record["key"] for record in confirmed.values()]

    assert len(keys) >= len(backlog), "the restart did not upload everything that was waiting"
    assert len(set(keys)) == len(keys), "two segments were written to the same key"

    # Nothing lost: every record spooled before the kill is now in the store.
    stored = records_in_store(s3, keys)
    assert set(before) <= set(stored), (
        f"{len(set(before) - set(stored))} record(s) spooled before the kill never arrived"
    )

    # Nothing duplicated. Scoped to the records that existed BEFORE the kill,
    # because those are the ones the restart had to decide about: the second run
    # stamps its own records from 1,000,000 so the two cannot be confused.
    from collections import Counter

    repeated = {seq: n for seq, n in Counter(stored).items() if n > 1 and seq < 1_000_000}
    assert not repeated, f"{len(repeated)} pre-kill record(s) arrived more than once"


def test_a_confirmed_segment_is_not_uploaded_again(tmp_path: Path, s3) -> None:
    """Reconciliation is by the checkpoint, not by what is on disk. A segment
    lingering through its deletion grace must not be re-sent every restart --
    that is free of data risk and not free of egress."""
    root = tmp_path / "spool"

    first = spawn(tmp_path, root, ENDPOINT, base=0)
    wait_for(first, lambda: len(read_checkpoint(root / CHECKPOINT_NAME)) >= 2, "uploads to happen")
    first.kill()
    first.wait(timeout=30)

    confirmed = read_checkpoint(root / CHECKPOINT_NAME)
    settled = {name: record["bytes"] for name, record in confirmed.items()}

    second = spawn(tmp_path, root, ENDPOINT, base=1_000_000)
    wait_for(second, lambda: not pending(root), "the second run to settle")
    second.kill()
    second.wait(timeout=30)

    after = read_checkpoint(root / CHECKPOINT_NAME)
    for name, size in settled.items():
        assert after[name]["bytes"] == size, f"{name} was re-uploaded with a different size"

    # One record per segment, not one per upload attempt.
    lines = (root / CHECKPOINT_NAME).read_text().strip().splitlines()
    names = [json.loads(line)["segment"] for line in lines]
    assert len(names) == len(set(names)), "a segment has two checkpoint records"
