"""The collector's accounting, driven by a fake clock and a fake transport.

No network. `httpx.MockTransport` exercises the real client -- headers, params,
status handling -- against scripted responses, and a fake clock makes a
"one hour" run finish instantly and deterministically.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from airops.contracts.adapter import BoundingBox
from airops.contracts.spool import SEALED_DIR, read_frames
from services.collector import collector as collector_module
from services.collector.collector import CollectionStats, collect
from services.collector.diskguard import DiskGuard

BBOX = BoundingBox(lat_min=50.0, lat_max=54.0, lon_min=3.0, lon_max=8.0)


class FakeClock:
    """Monotonic time the test controls. `sleep` advances it instead of waiting."""

    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def never_pauses(root: Path) -> DiskGuard:
    """A real guard whose thresholds no filesystem can fall below.

    Without this every test here reads the HOST's free disk, and the suite
    starts failing on a developer machine that happens to be full -- which is
    how this was found: collection paused, no request was made, and tests named
    after user agents and bounding boxes failed for a reason nothing in them
    mentioned. A unit test must not depend on the disk it runs on. Tests that
    are ABOUT disk pressure inject their own guard.
    """
    return DiskGuard(root, low_bytes=0, critical_bytes=-1, resume_bytes=0)


def run_with(responses, tmp_path: Path, duration_s: float = 30.0, **kwargs) -> CollectionStats:
    """Drive `collect` against scripted responses.

    The scripted list is consumed in order; the last entry repeats, so a test
    only has to describe the part it cares about.
    """
    kwargs.setdefault("guard", never_pauses(tmp_path))
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        index = min(calls["n"], len(responses) - 1)
        calls["n"] += 1
        return responses[index](request)

    transport = httpx.MockTransport(handler)
    real_client = httpx.Client

    def patched(*args, **client_kwargs):
        client_kwargs.pop("verify", None)
        return real_client(*args, transport=transport, **client_kwargs)

    original = httpx.Client
    httpx.Client = patched  # type: ignore[misc]
    try:
        stats, _spool = collect(
            BBOX, root=tmp_path, duration_s=duration_s, interval_s=10.0, clock=FakeClock(), **kwargs
        )
        return stats
    finally:
        httpx.Client = original  # type: ignore[misc]


def ok(states: list | None = None):
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"time": 1656288000, "states": states or []})

    return respond


def status(code: int):
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(code, json={})

    return respond


def boom(exc: Exception):
    def respond(request: httpx.Request) -> httpx.Response:
        raise exc

    return respond


# --- accounting --------------------------------------------------------------


def test_completeness_is_none_before_anything_is_attempted() -> None:
    """Absence is not zero, here as everywhere else. A collector that never ran
    has no completeness to report, and 0.0 would be a measurement claim."""
    assert CollectionStats().completeness is None


def test_completeness_is_the_measured_success_ratio(tmp_path: Path) -> None:
    stats = run_with([ok(), ok(), status(503)], tmp_path, duration_s=30.0)
    assert stats.polls_attempted == 3
    assert stats.polls_succeeded == 2
    assert stats.completeness == pytest.approx(2 / 3)


def test_a_failed_poll_is_counted_by_reason_not_retried_away(tmp_path: Path) -> None:
    """A failure is a gap in the record. Retrying until something arrives would
    report perfect coverage for a feed that was down."""
    stats = run_with([status(429)], tmp_path, duration_s=30.0)
    assert stats.polls_succeeded == 0
    assert stats.failures == {"http_429": 3}
    assert stats.completeness == 0.0


def test_a_transport_error_is_recorded_and_the_loop_continues(tmp_path: Path) -> None:
    stats = run_with(
        [boom(httpx.ConnectError("no route")), ok([["484d97"]])], tmp_path, duration_s=30.0
    )
    assert stats.failures == {"ConnectError": 1}
    assert stats.polls_succeeded == 2


def test_states_are_counted_across_polls(tmp_path: Path) -> None:
    stats = run_with([ok([["a"], ["b"]]), ok([["c"]])], tmp_path, duration_s=30.0)
    assert stats.states_written == 4  # 2 + 1 + 1 (last response repeats)


# --- what lands on disk ------------------------------------------------------


def test_a_successful_poll_lands_in_a_sealed_segment(tmp_path: Path) -> None:
    """The collector seals on shutdown, so a finished run leaves nothing open.

    An open segment is invisible to both the adapter and the uploader, which is
    correct while writing and wrong once the process has exited.
    """
    run_with([ok([["484d97"]])], tmp_path, duration_s=30.0)

    sealed = sorted((tmp_path / SEALED_DIR).glob("seg-*.frames"))
    assert len(sealed) == 1
    payloads, _ = read_frames(sealed[0].read_bytes())
    assert len(payloads) == 3  # three polls in a 30 s run at 10 s
    assert json.loads(payloads[0])["states"] == [["484d97"]]


def test_responses_are_spooled_verbatim(tmp_path: Path) -> None:
    """The segment is the raw artefact. A normalised form here would make a
    parser bug found later unreplayable."""
    run_with([ok([["484d97", "KLM66J  "]])], tmp_path, duration_s=10.0)

    sealed = sorted((tmp_path / SEALED_DIR).glob("seg-*.frames"))
    payloads, _ = read_frames(sealed[0].read_bytes())
    assert json.loads(payloads[0]) == {"time": 1656288000, "states": [["484d97", "KLM66J  "]]}


def test_a_poll_is_counted_successful_only_after_it_is_durable(tmp_path: Path) -> None:
    """REGRESSION. `polls_succeeded` used to be incremented BEFORE the write, so
    a poll that stored nothing still counted toward completeness -- the figure
    measured HTTP rather than durability. Every counted success must now have a
    record on disk behind it."""
    stats = run_with([ok([["484d97"]])], tmp_path, duration_s=30.0)

    payloads: list[bytes] = []
    for segment in sorted((tmp_path / SEALED_DIR).glob("seg-*.frames")):
        payloads.extend(read_frames(segment.read_bytes())[0])
    assert len(payloads) == stats.polls_succeeded


def test_a_spool_write_failure_is_a_gap_not_a_crash(tmp_path: Path, monkeypatch) -> None:
    """REGRESSION. An OSError from a full disk matched none of the except
    clauses and ended the run. §22.2 says segments accumulate under
    backpressure; dying on the first ENOSPC is the opposite of accumulating."""
    from services.collector.spool import Spool

    def explode(self: Spool, payload: bytes) -> int:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Spool, "append", explode)
    stats = run_with([ok([["484d97"]])], tmp_path, duration_s=30.0)

    assert stats.polls_attempted == 3
    assert stats.polls_succeeded == 0, "nothing was written, so nothing may be claimed"
    assert stats.failures == {"spool_OSError": 3}


def test_the_written_segment_is_readable_by_the_adapter(tmp_path: Path) -> None:
    """The collector and the adapter must agree about the format. They are
    written apart, so this is the seam where a disagreement would hide."""
    from airops.adapters.opensky_live import OpenSkyLiveAdapter

    vector = [
        "484d97", "KLM66J  ", "Netherlands", 1656288001, 1656288002,
        4.7642, 52.3086, 1200.5, False, 128.25, 183.5, -5.85, None,
        1235.0, "0626", False, 0,
    ]  # fmt: skip
    run_with([ok([vector])], tmp_path, duration_s=10.0)

    adapter = OpenSkyLiveAdapter(root=tmp_path)
    segments = sorted((tmp_path / SEALED_DIR).glob("seg-*.frames"))
    rows = sum(st.rows_out for seg in segments for _c, _q, st in adapter.parse(seg, BBOX))
    assert rows == 1


def test_the_bbox_is_sent_to_the_server(tmp_path: Path) -> None:
    """Server-side filtering is what keeps the quota useful; if the params were
    dropped the collector would still 'work' and burn its allowance on Europe."""
    seen: list[httpx.URL] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json={"time": 1656288000, "states": []})

    run_with([record], tmp_path, duration_s=10.0)
    assert seen
    params = dict(seen[0].params)
    assert params["lamin"] == "50.0"
    assert params["lamax"] == "54.0"
    assert params["lomin"] == "3.0"
    assert params["lomax"] == "8.0"


def test_the_client_identifies_itself(tmp_path: Path) -> None:
    seen: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent", ""))
        return httpx.Response(200, json={"time": 1656288000, "states": []})

    run_with([record], tmp_path, duration_s=10.0)
    assert seen and seen[0].startswith("AirOps/")


def test_no_segment_is_written_when_every_poll_fails(tmp_path: Path) -> None:
    """An empty run must leave no artefact at all -- an empty segment would read
    downstream as 'an hour with no traffic' rather than 'an hour we missed'."""
    run_with([status(500)], tmp_path, duration_s=20.0)
    assert not list(tmp_path.rglob("*.ndjson"))


def test_the_collector_verifies_tls_against_the_os_trust_store() -> None:
    """Not `verify=False`. The interception on this machine is real, and the fix
    is to trust the store the rest of the machine trusts -- see
    docs/runbooks/tls-trust-and-certificate-failures.md."""
    import inspect

    source = inspect.getsource(collector_module.collect)
    assert "verify=default_ssl_context()" in source
    assert "verify=False" not in source
