"""The autonomous upload loop: backoff, retry, shutdown, and what it refuses.

Deterministic throughout -- a seeded RNG, a fake clock and a fake client, so a
retry schedule is asserted rather than waited for. The loop's job is to keep
trying without ever putting data at risk, and the tests that matter are the ones
about the second half of that.
"""

from __future__ import annotations

import json
import random
import threading
from pathlib import Path
from typing import Any

import pytest

from services.collector.spool import Spool
from services.collector.uploader import (
    BASE_RETRY_S,
    MAX_RETRY_S,
    Uploader,
    UploadLoop,
    backoff_delay,
    read_checkpoint,
)

BUCKET = "test-bucket"


class FakeS3:
    """An object store that can be told to fail."""

    def __init__(self, fail_times: int = 0) -> None:
        self.objects: dict[str, bytes] = {}
        self.fail_times = fail_times
        self.put_calls = 0

    def put_object(self, *, Bucket: str, Key: str, Body: bytes) -> None:
        self.put_calls += 1
        if self.fail_times > 0:
            self.fail_times -= 1
            raise ConnectionError("object store unreachable")
        self.objects[Key] = Body

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, int]:
        return {"ContentLength": len(self.objects[Key])}


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def time(self) -> float:
        return self.now


def sealed(root: Path, count: int = 1) -> list[Path]:
    out = []
    for i in range(count):
        spool = Spool(root)
        spool.append(json.dumps({"time": 1656288000 + i, "seq": i}).encode())
        segment = spool.seal()
        assert segment is not None
        out.append(segment)
    return out


def loop_for(root: Path, client: Any, **kwargs: Any) -> UploadLoop:
    uploader = Uploader(root, BUCKET, client, clock=FakeClock())
    return UploadLoop(uploader, rng=random.Random(0), clock=FakeClock(), **kwargs)


# --- backoff ------------------------------------------------------------------


def test_a_healthy_loop_pays_nothing() -> None:
    """The common path must not be taxed by machinery that exists for failure."""
    assert backoff_delay(0) == 0.0


def test_the_delay_grows_and_then_stops_growing() -> None:
    """The BOUND matters more than the exponent. Unbounded, a store that was
    briefly unreachable gets retried an hour after it came back, while the local
    disk fills in the meantime."""
    rng = random.Random(1)
    ceilings = [max(backoff_delay(n, rng=rng) for _ in range(200)) for n in (1, 2, 3, 10, 20)]
    assert ceilings[0] < ceilings[1] < ceilings[2]
    assert all(c <= MAX_RETRY_S for c in ceilings)
    # By attempt 10 the curve has already hit the cap and cannot exceed it.
    assert ceilings[3] <= MAX_RETRY_S
    assert ceilings[4] <= MAX_RETRY_S


def test_full_jitter_spreads_the_retries() -> None:
    """A uniform draw from [0, ceiling], not ceiling plus a wobble. A
    deterministic curve means every retry after a shared outage lands at the
    same instant."""
    rng = random.Random(2)
    draws = [backoff_delay(4, rng=rng) for _ in range(200)]
    ceiling = min(MAX_RETRY_S, BASE_RETRY_S * 2**3)

    assert all(0.0 <= d <= ceiling for d in draws)
    assert min(draws) < ceiling * 0.2, "no short delays -- this is not full jitter"
    assert max(draws) > ceiling * 0.8, "no long delays -- the ceiling is unreachable"


# --- the cycle ----------------------------------------------------------------


def test_a_clean_cycle_uploads_everything_pending(tmp_path: Path) -> None:
    root = tmp_path / "spool"
    sealed(root, 3)
    client = FakeS3()
    loop = loop_for(root, client)

    assert loop.run_cycle() == 0
    assert len(client.objects) == 3
    assert loop.uploader.pending() == []


def test_one_bad_segment_does_not_block_the_others(tmp_path: Path) -> None:
    """Stopping at the first failure would let a single poisoned segment hold up
    everything behind it, and the backlog would grow for a reason nobody could
    see from the counters."""
    root = tmp_path / "spool"
    sealed(root, 3)
    client = FakeS3(fail_times=1)  # the first PUT fails, the rest succeed
    loop = loop_for(root, client)

    assert loop.run_cycle() == 1
    assert len(client.objects) == 2


def test_failures_raise_the_backoff_and_success_resets_it(tmp_path: Path) -> None:
    root = tmp_path / "spool"
    sealed(root, 1)
    client = FakeS3(fail_times=2)
    loop = loop_for(root, client)

    loop.run_cycle()
    assert loop.consecutive_failures == 1
    loop.run_cycle()
    assert loop.consecutive_failures == 2
    loop.run_cycle()  # succeeds
    assert loop.consecutive_failures == 0


def test_a_retry_eventually_succeeds_and_checkpoints_once(tmp_path: Path) -> None:
    """THE retry property. A transient outage costs attempts, never data, and
    never a duplicate checkpoint record."""
    root = tmp_path / "spool"
    segments = sealed(root, 1)
    client = FakeS3(fail_times=3)
    loop = loop_for(root, client)

    for _ in range(4):
        loop.run_cycle()

    assert client.put_calls == 4
    assert loop.uploader.pending() == []
    confirmed = read_checkpoint(root / "checkpoint.jsonl")
    assert list(confirmed) == [segments[0].name]


def test_an_empty_cycle_clears_the_backoff(tmp_path: Path) -> None:
    """Nothing pending is a healthy state, not an unchanged one. Leaving the
    backoff raised would make the next real segment wait for no reason."""
    root = tmp_path / "spool"
    loop = loop_for(root, FakeS3())
    loop.consecutive_failures = 5

    assert loop.run_cycle() == 0
    assert loop.consecutive_failures == 0


# --- what the loop refuses ----------------------------------------------------


def test_an_open_segment_is_never_uploaded(tmp_path: Path) -> None:
    """THE invariant. An open segment is still being appended to; uploading it
    would publish a prefix of a file nobody has finished."""
    root = tmp_path / "spool"
    spool = Spool(root)
    spool.append(json.dumps({"time": 1656288000}).encode())  # left OPEN

    client = FakeS3()
    loop = loop_for(root, client)

    assert loop.uploader.pending() == []
    assert loop.run_cycle() == 0
    assert client.objects == {}


def test_a_failed_upload_leaves_the_segment_on_disk(tmp_path: Path) -> None:
    """Backpressure. Segments accumulate when the store is unreachable; raw is
    never deleted to reclaim space."""
    root = tmp_path / "spool"
    segments = sealed(root, 2)
    loop = loop_for(root, FakeS3(fail_times=99))

    loop.run_cycle()

    assert all(s.exists() for s in segments)
    assert len(loop.uploader.pending()) == 2


def test_nothing_is_deleted_without_a_checkpoint(tmp_path: Path) -> None:
    """A successful upload must never cause premature local loss. Deletion
    requires the checkpoint AND the grace; neither alone is enough."""
    root = tmp_path / "spool"
    segments = sealed(root, 1)
    loop = loop_for(root, FakeS3(fail_times=99))

    loop.run_cycle()
    assert loop.uploader.cleanup() == 0
    assert segments[0].exists()


# --- the loop survives its own failures ---------------------------------------


def test_an_exception_in_a_cycle_does_not_kill_the_loop(tmp_path: Path) -> None:
    """An exception escaping the loop would kill the upload thread silently and
    leave the collector spooling into a backlog nobody was draining."""

    class Exploding:
        def put_object(self, **_: object) -> None:
            raise RuntimeError("something unexpected")

    root = tmp_path / "spool"
    sealed(root, 1)
    # Backoff neutralised so the loop spins fast. The backoff itself is
    # asserted separately; what is under test here is that a raised
    # exception does not end the thread.
    loop = loop_for(root, Exploding(), idle_interval_s=0.0, base_retry_s=0.0, max_retry_s=0.0)

    stop = threading.Event()
    thread = threading.Thread(target=loop.run, args=(stop,), daemon=True)
    thread.start()
    # Let it turn over a few times, then ask it to stop.
    for _ in range(50):
        if loop.cycles >= 2:
            break
        threading.Event().wait(0.01)
    stop.set()
    thread.join(timeout=5.0)

    assert not thread.is_alive(), "the loop did not stop when asked"
    assert loop.cycles >= 2, "the loop died on its first exception"


def test_stopping_is_immediate_rather_than_up_to_an_interval_late(tmp_path: Path) -> None:
    """The wait is on the event, not a sleep. A shutdown that took a full idle
    interval would look like a hang."""
    root = tmp_path / "spool"
    loop = loop_for(root, FakeS3(), idle_interval_s=3600.0)

    stop = threading.Event()
    thread = threading.Thread(target=loop.run, args=(stop,), daemon=True)
    thread.start()
    stop.set()
    thread.join(timeout=5.0)

    assert not thread.is_alive()


# --- shutdown -----------------------------------------------------------------


def test_drain_uploads_the_backlog_on_shutdown(tmp_path: Path) -> None:
    root = tmp_path / "spool"
    sealed(root, 3)
    client = FakeS3()
    loop = loop_for(root, client)

    assert loop.drain() == 0
    assert len(client.objects) == 3


def test_drain_does_not_busy_loop_against_a_failing_store(tmp_path: Path) -> None:
    """REGRESSION, found on a real run.

    An earlier drain looped with no delay between cycles. Against an unreachable
    store it spun as fast as the CPU allowed: a measured 60 s run recorded 1,698
    retries for two segments, which is not retrying, it is hammering.
    """
    root = tmp_path / "spool"
    sealed(root, 2)

    class CountingClock(FakeClock):
        def __init__(self) -> None:
            super().__init__()
            self.slept = 0.0

        def sleep(self, seconds: float) -> None:
            self.slept += seconds
            self.now += seconds

    clock = CountingClock()
    uploader = Uploader(root, BUCKET, FakeS3(fail_times=999), clock=FakeClock())
    loop = UploadLoop(
        uploader, rng=random.Random(3), clock=clock, base_retry_s=1.0, max_retry_s=4.0
    )

    loop.drain(deadline_s=10.0)

    # A handful of cycles over ten seconds, not thousands.
    assert loop.cycles <= 12, f"drain span {loop.cycles} cycles -- it is busy-looping"
    assert clock.slept > 0, "drain never waited between failed cycles"


def test_drain_gives_up_rather_than_hanging(tmp_path: Path) -> None:
    """A shutdown that blocks forever on an unreachable store is worse than one
    that leaves a backlog: the data is safe either way, and the operator is
    told."""
    root = tmp_path / "spool"
    sealed(root, 2)
    loop = loop_for(root, FakeS3(fail_times=99))

    assert loop.drain(deadline_s=0.0) == 2


def test_drain_reports_what_is_still_pending(tmp_path: Path) -> None:
    """The number is the point. An operator needs to know the local copy is
    still the only one."""
    root = tmp_path / "spool"
    sealed(root, 2)
    loop = loop_for(root, FakeS3(fail_times=1))

    remaining = loop.drain(deadline_s=5.0)
    assert remaining == 0
    assert loop.uploader.stats.uploaded == 2


@pytest.mark.parametrize("failures", [1, 2, 5, 40])
def test_the_delay_is_always_within_the_bound(failures: int) -> None:
    rng = random.Random(7)
    assert all(0.0 <= backoff_delay(failures, rng=rng) <= MAX_RETRY_S for _ in range(100))


# --- the client must not run a second retry policy -----------------------------


def test_the_client_does_not_retry_behind_the_loop() -> None:
    """MEASURED DEFECT, found by a supervised soak.

    One upload took 75-78 s while `airops_upload_retries_total` recorded nothing
    at all. `s3_client()` passed no `Config`, so botocore applied its defaults --
    60 s timeouts and legacy retry mode with up to five attempts -- and every one
    of those internal attempts was invisible to the counter, which only ever
    counts the loop's own cycles.

    `UploadLoop` already owns a retry policy: bounded exponential backoff with
    full jitter. A second policy underneath it duplicated that and hid it, so a
    store that was slow-but-retrying looked healthy in the retry metric while
    latency quietly rose.
    """
    pytest.importorskip("boto3", reason="dev dependency")
    from services.collector.uploader import s3_client

    config = s3_client(endpoint_url="http://127.0.0.1:1").meta.config

    assert config.retries["total_max_attempts"] == 1, (
        "botocore is retrying behind the loop; those attempts are never counted"
    )


def test_a_request_cannot_hang_longer_than_the_bound() -> None:
    """A stuck PUT must not hold the loop while the local backlog grows.
    Measured segments upload in 2-6 s, so a request still running after 30 s is
    not slow, it is stuck."""
    pytest.importorskip("boto3", reason="dev dependency")
    from services.collector.uploader import CONNECT_TIMEOUT_S, READ_TIMEOUT_S, s3_client

    config = s3_client(endpoint_url="http://127.0.0.1:1").meta.config

    assert config.connect_timeout == CONNECT_TIMEOUT_S
    assert config.read_timeout == READ_TIMEOUT_S
    # The whole point: bounded, and well inside one rotation window, so a stuck
    # request cannot outlive the segment that follows it.
    from services.collector.spool import MAX_SEGMENT_SECONDS

    assert CONNECT_TIMEOUT_S + READ_TIMEOUT_S < MAX_SEGMENT_SECONDS
