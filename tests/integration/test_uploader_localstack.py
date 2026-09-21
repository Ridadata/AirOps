"""Upload, checkpoint, reconcile and cleanup, against a real object store.

Real in the sense that matters here: a live S3 API with real semantics, served
by the LocalStack fixture. It is NOT durability -- same host, ephemeral
container (ADR-033) -- but it is the only way to test that a crash between the
PUT and the checkpoint recovers without losing or duplicating anything.

Every test drives the failure it names. A crash is simulated by doing the PUT
and then not writing the checkpoint, which is precisely the window the ordering
was chosen to make survivable.
"""

from __future__ import annotations

import contextlib
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from airops.contracts.spool import encode, seal_marker
from services.collector.spool import Spool
from services.collector.uploader import (
    Uploader,
    object_key,
    read_checkpoint,
)

pytestmark = pytest.mark.iac

ENDPOINT = "http://localhost:4566"
BUCKET = "airops-spool-test"
SNAPSHOT = 1656288000  # 2022-06-27T00:00:00Z


class FrozenClock:
    """Time the test moves, so the deletion grace can be crossed deliberately."""

    def __init__(self, now: float = 1_000_000.0) -> None:
        self.now = now

    def time(self) -> float:
        return self.now


@pytest.fixture(scope="module")
def s3():
    boto3 = pytest.importorskip("boto3", reason="dev dependency")
    try:
        with urllib.request.urlopen(f"{ENDPOINT}/_localstack/health", timeout=10) as response:
            services = json.load(response)["services"]
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        pytest.skip(f"LocalStack not reachable at {ENDPOINT} ({exc}); run `make localstack`")
    if services.get("s3") not in {"available", "running"}:
        pytest.skip("LocalStack is up but s3 is not available")

    client = boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        region_name="eu-central-1",
    )
    with contextlib.suppress(client.exceptions.BucketAlreadyOwnedByYou):
        client.create_bucket(
            Bucket=BUCKET,
            CreateBucketConfiguration={"LocationConstraint": "eu-central-1"},
        )
    yield client


def make_spool(root: Path, records: int = 2) -> Path:
    """One sealed segment carrying `records` framed responses."""
    spool = Spool(root)
    for i in range(records):
        spool.append(json.dumps({"time": SNAPSHOT + i, "seq": i}).encode())
    sealed = spool.seal()
    assert sealed is not None
    return sealed


def uploader(root: Path, client, clock: FrozenClock | None = None) -> Uploader:
    return Uploader(root, BUCKET, client, grace_seconds=3600, clock=clock or FrozenClock())


# --- the happy path -----------------------------------------------------------


def test_a_sealed_segment_is_uploaded_and_checkpointed(tmp_path: Path, s3) -> None:
    root = tmp_path / "spool"
    segment = make_spool(root)

    up = uploader(root, s3)
    record = up.upload_one(segment)

    assert record is not None
    assert record["segment"] == segment.name
    stored = s3.get_object(Bucket=BUCKET, Key=record["key"])["Body"].read()
    assert stored == segment.read_bytes()

    assert read_checkpoint(up.checkpoint_path)[segment.name]["key"] == record["key"]


def test_the_object_key_is_partitioned_by_the_data_not_the_clock(tmp_path: Path) -> None:
    """A segment retried tomorrow still belongs to the hour it observed."""
    root = tmp_path / "spool"
    segment = make_spool(root)
    assert object_key(segment).startswith("raw/opensky/states/dt=2022-06-27/hour=00/")


def test_an_open_segment_is_refused(tmp_path: Path, s3) -> None:
    """Uploading an unsealed segment would publish a prefix of a file nobody has
    finished -- a partial artefact treated as complete."""
    root = tmp_path / "spool"
    spool = Spool(root)
    spool.append(b'{"a":1}')
    open_path = sorted((root / "open").glob("seg-*.frames"))[0]

    up = uploader(root, s3)
    assert up.upload_one(open_path) is None
    assert up.stats.failures == {"not_sealed": 1}


# --- crash boundaries ---------------------------------------------------------


def test_a_crash_between_put_and_checkpoint_is_repaired_by_re_upload(tmp_path: Path, s3) -> None:
    """THE window the ordering exists for.

    The PUT succeeded and the process died before recording it. On restart the
    segment is still pending -- the checkpoint is the only record of success --
    so it is uploaded again. The key is derived from the segment's own name, so
    the second PUT overwrites the first byte-identically.
    """
    root = tmp_path / "spool"
    segment = make_spool(root)
    key = object_key(segment)

    # The interrupted run: upload, then die before the checkpoint.
    s3.put_object(Bucket=BUCKET, Key=key, Body=segment.read_bytes())

    up = uploader(root, s3)
    assert up.pending() == [segment], "an unrecorded upload must still be pending"

    up.run_once()

    confirmed = read_checkpoint(up.checkpoint_path)
    assert len(confirmed) == 1, "the re-upload must not produce two checkpoint records"
    assert s3.get_object(Bucket=BUCKET, Key=key)["Body"].read() == segment.read_bytes()


def test_a_confirmed_segment_is_not_uploaded_twice(tmp_path: Path, s3) -> None:
    root = tmp_path / "spool"
    segment = make_spool(root)

    up = uploader(root, s3)
    up.run_once()
    assert up.stats.uploaded == 1
    assert up.pending() == [], f"{segment.name} is still pending after a confirmed upload"

    again = uploader(root, s3)
    again.run_once()
    assert again.stats.uploaded == 0, "a checkpointed segment was re-uploaded"


def test_a_torn_checkpoint_line_costs_one_re_upload_and_nothing_else(tmp_path: Path, s3) -> None:
    """The checkpoint is append-only and fsynced, so a crash can only damage its
    last line. Dropping that line causes a re-upload, which is idempotent --
    the failure mode is deliberately the harmless direction."""
    root = tmp_path / "spool"
    first = make_spool(root)
    second = make_spool(root)

    up = uploader(root, s3)
    up.run_once()
    assert len(read_checkpoint(up.checkpoint_path)) == 2

    # Tear the final line, as a kill mid-write would.
    text = up.checkpoint_path.read_text(encoding="utf-8")
    up.checkpoint_path.write_text(text[: text.rindex("\n") - 20], encoding="utf-8")

    confirmed = read_checkpoint(up.checkpoint_path)
    assert first.name in confirmed, "an earlier record was lost to a torn tail"
    assert second.name not in confirmed

    recovered = uploader(root, s3)
    assert recovered.pending() == [second]


# --- cleanup ------------------------------------------------------------------


def test_nothing_is_deleted_before_the_checkpoint_confirms_it(tmp_path: Path, s3) -> None:
    """Deleting on upload alone would lose data whenever the checkpoint write
    was the thing that failed."""
    root = tmp_path / "spool"
    segment = make_spool(root)

    clock = FrozenClock()
    up = uploader(root, s3, clock)
    clock.now += 10_000  # long past the grace

    assert up.cleanup() == 0
    assert segment.exists(), "an unconfirmed segment was deleted"


def test_a_confirmed_segment_is_deleted_only_after_the_grace(tmp_path: Path, s3) -> None:
    root = tmp_path / "spool"
    segment = make_spool(root)

    clock = FrozenClock()
    up = uploader(root, s3, clock)
    up.run_once()

    assert up.cleanup() == 0, "deleted before the grace had passed"
    assert segment.exists()

    clock.now += 3601
    assert up.cleanup() == 1
    assert not segment.exists()
    assert not seal_marker(segment).exists(), "the seal marker outlived its segment"


def test_a_failed_upload_leaves_the_segment_on_disk(tmp_path: Path) -> None:
    """Backpressure. An unreachable store means segments accumulate; §22.2 is
    explicit that raw is never deleted to reclaim space."""

    class Broken:
        def put_object(self, **_: object) -> None:
            raise ConnectionError("object store unreachable")

    root = tmp_path / "spool"
    segment = make_spool(root)
    assert segment.exists()

    up = Uploader(root, BUCKET, Broken(), clock=FrozenClock())
    up.run_once()

    assert up.stats.uploaded == 0
    assert up.stats.failures == {"ConnectionError": 1}
    assert segment.exists()
    assert up.pending() == [segment], "the segment must stay pending until it lands"


def test_a_put_that_stores_nothing_is_not_checkpointed(tmp_path: Path) -> None:
    """A 200 that stored the wrong thing must not be recorded as success --
    the read-back is what catches it, and a checkpoint would authorise deletion."""

    class Lying:
        def put_object(self, **_: object) -> None:
            return None

        def head_object(self, **_: object) -> dict[str, int]:
            return {"ContentLength": 0}

    root = tmp_path / "spool"
    segment = make_spool(root)

    up = Uploader(root, BUCKET, Lying(), clock=FrozenClock())
    assert up.upload_one(segment) is None
    assert up.stats.failures == {"size_mismatch": 1}
    assert read_checkpoint(up.checkpoint_path) == {}


def test_the_uploaded_bytes_are_exactly_the_segment(tmp_path: Path, s3) -> None:
    """No transformation on the way out. The raw artefact is what gets stored,
    so a parser bug found later is replayable against what actually arrived."""
    root = tmp_path / "spool"
    segment = make_spool(root, records=5)

    up = uploader(root, s3)
    record = up.upload_one(segment)
    assert record is not None

    stored = s3.get_object(Bucket=BUCKET, Key=record["key"])["Body"].read()
    assert stored == segment.read_bytes()
    assert stored.startswith(encode(json.dumps({"time": SNAPSHOT, "seq": 0}).encode())[:4])
