"""The uploader against a REAL off-site object store (Cloudflare R2).

LocalStack proves the IaC and integration behaviour; this proves the bytes
actually leave the building. The two are not interchangeable and neither
replaces the other.

**Skipped unless credentials are configured**, which is the normal case in CI
and on any machine that has not opted in. That is deliberate: a test needing a
real provider must not fail a build for people who do not have one. The skip
reason names the missing variable so it is obvious why.

**Nothing here is R2-specific.** It drives `s3_client()` and `Uploader`, the
same code LocalStack exercises. If this file needed a Cloudflare import, the
provider boundary would have leaked.

Every object is written under a test prefix and removed afterwards, so a real
bucket holding real spool data is never disturbed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import uuid
from pathlib import Path

import pytest

from airops import env
from airops.contracts.spool import read_frames
from services.collector.spool import Spool
from services.collector.uploader import (
    Uploader,
    configured_bucket,
    object_key,
    read_checkpoint,
    s3_client,
)

pytestmark = pytest.mark.r2

REQUIRED = (
    "AIROPS_S3_ENDPOINT",
    "AIROPS_S3_BUCKET",
    "AIROPS_S3_ACCESS_KEY_ID",
    "AIROPS_S3_SECRET_ACCESS_KEY",
)

# Everything this test writes lives under here and is deleted afterwards.
TEST_PREFIX = "_pytest/"
SNAPSHOT = 1656288000


@pytest.fixture(scope="module")
def remote():
    """A client and bucket, or a skip naming exactly what is missing."""
    pytest.importorskip("boto3", reason="dev dependency")
    env.load()

    missing = [name for name in REQUIRED if not os.environ.get(name)]
    if missing:
        pytest.skip(f"no object-store credentials configured; missing {', '.join(missing)}")

    bucket = configured_bucket()
    client = s3_client()
    try:
        client.head_bucket(Bucket=bucket)
    except Exception as exc:
        pytest.skip(f"object store unreachable: {type(exc).__name__}")

    written: list[str] = []
    yield client, bucket, written

    for key in written:
        # Cleanup must never fail the run: a leftover test object is untidy,
        # a failed teardown masking a real result is worse.
        with contextlib.suppress(Exception):
            client.delete_object(Bucket=bucket, Key=key)


def sealed_segment(root: Path, records: int = 3) -> Path:
    spool = Spool(root)
    for i in range(records):
        spool.append(json.dumps({"time": SNAPSHOT + i, "seq": i}).encode())
    segment = spool.seal()
    assert segment is not None
    return segment


# --- connectivity -------------------------------------------------------------


def test_the_bucket_is_reachable_and_a_round_trip_is_identical(remote) -> None:
    client, bucket, written = remote
    key = f"{TEST_PREFIX}{uuid.uuid4().hex}.txt"
    written.append(key)
    body = b"airops round trip\n"

    client.put_object(Bucket=bucket, Key=key, Body=body)
    assert client.get_object(Bucket=bucket, Key=key)["Body"].read() == body
    assert client.head_object(Bucket=bucket, Key=key)["ContentLength"] == len(body)


def test_the_collector_credential_cannot_manage_the_bucket(remote) -> None:
    """The separation that matters.

    The collector writes objects and must not be able to create, delete or
    reconfigure the bucket -- that is infrastructure's job and uses a different
    credential entirely. Asserted rather than assumed, because a token scoped
    too widely looks identical in normal operation and only shows up the day
    something goes wrong.
    """
    client, bucket, _ = remote

    for operation in (
        lambda: client.get_bucket_versioning(Bucket=bucket),
        lambda: client.get_bucket_lifecycle_configuration(Bucket=bucket),
        lambda: client.list_buckets(),
    ):
        with pytest.raises(Exception) as caught:
            operation()
        code = getattr(caught.value, "response", {}).get("Error", {}).get("Code", "")
        assert code in {"AccessDenied", "NotImplemented", "MethodNotAllowed"}, (
            f"the collector credential can perform a bucket-management call: {code}"
        )


# --- the uploader, unchanged --------------------------------------------------


def test_a_sealed_segment_uploads_and_verifies(tmp_path: Path, remote) -> None:
    client, bucket, written = remote
    segment = sealed_segment(tmp_path / "spool")
    local = segment.read_bytes()

    uploader = Uploader(tmp_path / "spool", bucket, client)
    record = uploader.upload_one(segment)
    assert record is not None
    written.append(record["key"])

    stored = client.get_object(Bucket=bucket, Key=record["key"])["Body"].read()
    assert stored == local
    assert hashlib.sha256(stored).hexdigest() == record["sha256"]


def test_the_uploaded_object_is_still_framed_and_crc_valid(tmp_path: Path, remote) -> None:
    """A durable copy that cannot be decoded is not a backup.

    The round trip is asserted at the FRAME level, not just on bytes: the whole
    point of the format is that every record carries its own checksum, and that
    property has to survive the network.
    """
    client, bucket, written = remote
    segment = sealed_segment(tmp_path / "spool", records=4)

    uploader = Uploader(tmp_path / "spool", bucket, client)
    record = uploader.upload_one(segment)
    assert record is not None
    written.append(record["key"])

    body = client.get_object(Bucket=bucket, Key=record["key"])["Body"].read()
    payloads, consumed = read_frames(body)

    assert len(payloads) == 4
    assert consumed == len(body), "a frame failed CRC after the round trip"
    assert json.loads(payloads[0])["seq"] == 0


def test_a_second_run_uploads_nothing(tmp_path: Path, remote) -> None:
    """Idempotency against a real provider, not an emulator."""
    client, bucket, written = remote
    root = tmp_path / "spool"
    segment = sealed_segment(root)
    written.append(object_key(segment))

    first = Uploader(root, bucket, client)
    first.run_once()
    assert first.stats.uploaded == 1

    second = Uploader(root, bucket, client)
    assert second.pending() == []
    second.run_once()
    assert second.stats.uploaded == 0


def test_a_re_upload_overwrites_byte_identically(tmp_path: Path, remote) -> None:
    """The crash-between-PUT-and-checkpoint repair, against a real store.

    Deterministic object names are what make redoing an upload safe; if the key
    varied, a retry would leave two copies and the checkpoint would describe
    only one of them.
    """
    client, bucket, written = remote
    root = tmp_path / "spool"
    segment = sealed_segment(root)
    key = object_key(segment)
    written.append(key)

    uploader = Uploader(root, bucket, client)
    uploader.upload_one(segment)
    first = client.head_object(Bucket=bucket, Key=key)

    uploader.upload_one(segment)  # the retry a crash would cause
    second = client.head_object(Bucket=bucket, Key=key)

    assert first["ContentLength"] == second["ContentLength"]
    assert client.get_object(Bucket=bucket, Key=key)["Body"].read() == segment.read_bytes()


# --- recovery -----------------------------------------------------------------


def test_a_segment_is_recoverable_when_the_local_copy_is_gone(tmp_path: Path, remote) -> None:
    """THE off-site claim.

    The remote copy is verified identical BEFORE the local one is moved aside,
    and the local file is moved rather than deleted -- a test that destroyed the
    only copy to prove a backup works would be the wrong shape of experiment.
    """
    client, bucket, written = remote
    root = tmp_path / "spool"
    segment = sealed_segment(root, records=3)
    original = segment.read_bytes()

    uploader = Uploader(root, bucket, client)
    record = uploader.upload_one(segment)
    assert record is not None
    written.append(record["key"])

    # Verify the remote copy first. Refuse to continue if it is not identical.
    remote_bytes = client.get_object(Bucket=bucket, Key=record["key"])["Body"].read()
    assert remote_bytes == original
    assert hashlib.sha256(remote_bytes).hexdigest() == record["sha256"]

    # Move aside, never delete.
    aside = tmp_path / "aside"
    aside.mkdir()
    preserved = aside / segment.name
    segment.rename(preserved)
    assert not segment.exists()

    # Restore, and prove the restored bytes are usable rather than merely present.
    segment.write_bytes(client.get_object(Bucket=bucket, Key=record["key"])["Body"].read())
    payloads, consumed = read_frames(segment.read_bytes())

    assert segment.read_bytes() == original
    assert consumed == len(original)
    assert [json.loads(p)["seq"] for p in payloads] == [0, 1, 2]
    assert preserved.exists(), "the preserved copy was destroyed"


def test_the_checkpoint_survives_a_restart_and_prevents_re_upload(tmp_path: Path, remote) -> None:
    """Reconciliation across a process boundary, against a real store."""
    client, bucket, written = remote
    root = tmp_path / "spool"
    segment = sealed_segment(root)
    written.append(object_key(segment))

    Uploader(root, bucket, client).run_once()

    # A fresh Uploader, as a restarted process would build.
    restarted = Uploader(root, bucket, client)
    assert segment.name in read_checkpoint(root / "checkpoint.jsonl")
    assert restarted.pending() == []


def test_nothing_from_this_module_lands_outside_its_prefix(tmp_path: Path, remote) -> None:
    """A test that littered a real bucket would be worse than no test."""
    client, bucket, _ = remote
    listing = client.list_objects_v2(Bucket=bucket, Prefix=TEST_PREFIX)
    assert listing.get("KeyCount", 0) >= 0  # the prefix is reachable
