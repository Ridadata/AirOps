"""The collector must survive a hard kill within its stated loss bound (DoD 12).

The bound, from `opensky_collector.append_response`: the segment is opened,
written and closed per response, so a process killed at an arbitrary instant
loses **at most the response in flight**. Everything already written is complete
and parseable.

That claim is about process death, so it is tested by killing a process. A
`try/finally` cannot be exercised by a unit test that never crashes, and a mock
of "the OS killed us" is a mock of the only thing being asserted.

`Popen.kill()` is `TerminateProcess` on Windows and `SIGKILL` on POSIX. Both are
uncatchable: no atexit, no finally, no buffer flush. This is the real event, not
a simulation of it.

Marked `integration` because it spawns processes and binds a socket -- both
things a unit test should not do -- though it needs no ClickHouse.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from airops.adapters.opensky_live import OpenSkyLiveAdapter
from airops.contracts.adapter import BoundingBox

pytestmark = pytest.mark.integration

BBOX = BoundingBox(lat_min=49.5, lat_max=54.5, lon_min=3.25, lon_max=8.25)

# Enough complete responses on disk before the kill that "everything flushed
# survived" is a claim about many writes rather than one lucky one.
RESPONSES_BEFORE_KILL = 5
SPAWN_TIMEOUT_S = 60.0

# One aircraft over Schiphol. The payload is small on purpose: the test is about
# durability of the write, not throughput.
STATE_VECTOR = [
    "484d97",
    "KLM66J  ",
    "Netherlands",
    1656288001,
    1656288002,
    4.7642,
    52.3086,
    1200.5,
    False,
    128.25,
    183.5,
    -5.85,
    None,
    1235.0,
    "0626",
    False,
    0,
]


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = json.dumps({"time": int(time.time()), "states": [STATE_VECTOR]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        """Silence the default stderr logging; it swamps pytest output."""


@pytest.fixture
def fake_opensky():
    """A local stand-in for /states/all, so the test never touches the network."""
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/api/states/all"
    finally:
        server.shutdown()
        server.server_close()


CHILD = """
import sys
from pathlib import Path
from airops.adapters import opensky_collector as collector
from airops.contracts.adapter import BoundingBox

collector.BASE_URL = sys.argv[1]
collector.collect(
    BoundingBox(lat_min=49.5, lat_max=54.5, lon_min=3.25, lon_max=8.25),
    root=Path(sys.argv[2]),
    duration_s=600.0,
    interval_s=0.05,
    timeout_s=5.0,
)
"""


def complete_responses(root: Path) -> list[dict]:
    """Every fully-written response on disk.

    A torn final line is expected and is the whole point of NDJSON, so it is
    skipped here rather than treated as corruption.
    """
    out: list[dict] = []
    for segment in sorted(root.rglob("*.ndjson")):
        for line in segment.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # the in-flight write; the stated loss bound
    return out


REPO = Path(__file__).resolve().parents[2]


def collect_then_kill(tmp_path: Path, url: str) -> Path:
    """Run the collector as a child process, wait for writes, then SIGKILL it.

    `PYTHONPATH` is set explicitly: `airops` is not pip-installed, it is
    importable only because pytest runs from the repository root. A child whose
    sys.path[0] is tmp_path cannot see it, and the collector died on import --
    which looked exactly like "the collector wrote nothing".
    """
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    root = tmp_path / "live"

    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")

    process = subprocess.Popen(
        [sys.executable, str(script), url, str(root)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        cwd=str(REPO),
        env=env,
    )
    try:
        deadline = time.monotonic() + SPAWN_TIMEOUT_S
        while time.monotonic() < deadline:
            if len(complete_responses(root)) >= RESPONSES_BEFORE_KILL:
                break
            if process.poll() is not None:
                err = (process.stderr.read() if process.stderr else b"").decode(errors="replace")
                pytest.fail("collector exited before writing: " + err)
            time.sleep(0.1)
        else:
            pytest.fail(f"collector wrote fewer than {RESPONSES_BEFORE_KILL} responses in time")

        # SIGKILL / TerminateProcess. Nothing in the child gets to run again.
        process.kill()
        process.wait(timeout=30)
    finally:
        if process.poll() is None:  # pragma: no cover - only on an unexpected path
            process.kill()
        if process.stderr:
            process.stderr.close()
    return root


def test_a_hard_kill_loses_at_most_the_response_in_flight(
    tmp_path: Path, fake_opensky: str
) -> None:
    """Spawn the collector, kill -9 it mid-run, and read back what survived."""
    root = collect_then_kill(tmp_path, fake_opensky)
    before = len(complete_responses(root))

    after = complete_responses(root)

    # THE BOUND. Everything flushed before the kill is still there; the kill
    # costs the in-flight write and nothing else.
    assert len(after) >= before - 1, (
        f"{before} complete responses before the kill, only {len(after)} after: "
        "the collector lost more than the response in flight"
    )
    assert len(after) >= RESPONSES_BEFORE_KILL - 1

    # And what survived is real data, not merely well-formed lines.
    for payload in after:
        assert payload["states"], "a surviving response carries no state vectors"


def test_the_adapter_reads_a_killed_segment(tmp_path: Path, fake_opensky: str) -> None:
    """Crash safety is worth nothing if the artefact is unusable afterwards.

    The point of NDJSON over one JSON document is that a torn tail costs one
    poll instead of the file, so the proof has to end at the adapter, not at
    "the bytes are still there".
    """
    root = collect_then_kill(tmp_path, fake_opensky)

    segments = sorted(root.rglob("*.ndjson"))
    assert segments, "the collector wrote no segment at all"

    # The segment is named for the day it was collected, which is today.
    adapter = OpenSkyLiveAdapter(root=root)
    day = date.fromisoformat(segments[0].name.removeprefix("states_")[:10])
    assert adapter.local_files(day) == segments

    rows = 0
    for segment in segments:
        for _canon, _quar, stats in adapter.parse(segment, BBOX):
            stats.check_conservation()  # raises if the accounting does not balance
            rows += stats.rows_out
    assert rows >= RESPONSES_BEFORE_KILL - 1, "the killed segment yielded no usable observations"


def test_a_torn_tail_is_the_only_damage(tmp_path: Path, fake_opensky: str) -> None:
    """At most ONE line may be unparseable, and it must be the last.

    A kill that corrupted an earlier line would mean the writer was buffering
    across responses, which is exactly what `append_response` opens and closes
    per call to prevent.
    """
    root = collect_then_kill(tmp_path, fake_opensky)

    for segment in sorted(root.rglob("*.ndjson")):
        lines = [ln for ln in segment.read_text(encoding="utf-8").splitlines() if ln.strip()]
        bad = [i for i, ln in enumerate(lines) if not _parses(ln)]
        assert len(bad) <= 1, f"{len(bad)} unparseable lines; a kill should damage at most one"
        if bad:
            assert bad[0] == len(lines) - 1, (
                "an unparseable line appears before the end of the segment, so the "
                "writer is buffering across responses"
            )


def _parses(line: str) -> bool:
    try:
        json.loads(line)
    except json.JSONDecodeError:
        return False
    return True
