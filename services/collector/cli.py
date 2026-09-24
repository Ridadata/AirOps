"""The collector's own command line: `python -m services.collector`.

**Why this is not in `airops/cli/`.** §58 makes the collector an independently
deployable service -- the one component whose downtime destroys data
permanently. That was true of the package and false of the only way to run it:
the umbrella CLI imports polars, pyarrow and clickhouse-connect at module scope,
so a collector host had to carry the entire analytics stack, and any one of
those imports failing at startup took the collector with it.

Everything here runs on httpx, boto3, pydantic and the OpenTelemetry API. A
collector VM installs those and nothing else.

`airops collect-live` and `airops health` still work: the umbrella CLI imports
these same functions rather than keeping copies, so there is one implementation
and two front doors.
"""

from __future__ import annotations

import argparse
import contextlib
import json as jsonlib
import signal
import sys
import threading
import tomllib
from pathlib import Path

from airops import env
from airops.contracts.adapter import BoundingBox
from airops.obs import export
from services.collector.collector import collect
from services.collector.diskguard import FLOOR_BYTES, DiskGuard, thresholds_for
from services.collector.health import collector_health
from services.collector.uploader import Uploader, UploadLoop, configured_bucket, s3_client


def load_bbox(config_path: Path = Path("config/airports.toml")) -> BoundingBox:
    cfg = tomllib.loads(config_path.read_text())["bbox"]
    return BoundingBox(cfg["lat_min"], cfg["lat_max"], cfg["lon_min"], cfg["lon_max"])


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_collect_live(args: argparse.Namespace) -> int:
    """Poll the live feed onto disk and, if a bucket is configured, off it.

    The upload loop runs in a background thread rather than inside the poll
    loop. Uploading inline would put network latency between two polls, and a
    slow store would start costing observations -- the one thing the collector
    must not trade away. The spool is the handoff and is already crash-safe.

    With no bucket configured the collector spools and nothing else, exactly as
    before. Remote storage is opt-in, and its absence is stated rather than
    silently assumed.
    """
    root = Path(args.root)
    bucket = configured_bucket()

    loop: UploadLoop | None = None
    thread: threading.Thread | None = None
    stop = threading.Event()

    # A supervisor stops a service by signalling it, so the signal has to reach
    # the poll loop rather than unwinding the stack from wherever it landed.
    # Setting an event lets collect() finish the poll it is in, seal the open
    # segment and return through the same path a timed run takes -- which is why
    # a restart under systemd is indistinguishable from a clean exit.
    shutdown = threading.Event()

    def _signalled(signum: int, _frame: object) -> None:
        if shutdown.is_set():
            # Asked twice. The operator wants out now; the spool is crash-safe
            # and the next start recovers, so honouring that is not data loss.
            raise KeyboardInterrupt
        shutdown.set()
        print()
        print(f"signal {signum}: finishing the current poll, sealing and draining")

    # SIGBREAK is the Windows equivalent: `taskkill` and `Stop-Process` do not
    # deliver SIGTERM to a Python process there, so without it the graceful path
    # would be unreachable on the platform this is developed on.
    for sig in (
        signal.SIGINT,
        getattr(signal, "SIGTERM", None),
        getattr(signal, "SIGBREAK", None),
    ):
        if sig is not None:
            # Not the main thread, or a platform that does not deliver it.
            # Worth doing without rather than refusing to collect.
            with contextlib.suppress(ValueError, OSError):
                signal.signal(sig, _signalled)

    # 0 means run until stopped. A service has no natural end; a fixed duration
    # would make the supervisor restart the collector on a clean exit and
    # obscure the restarts that mean something.
    duration = float("inf") if args.duration <= 0 else args.duration
    if duration == float("inf"):
        print("duration:     until stopped by a signal (SIGINT/SIGTERM, SIGBREAK on Windows)")

    if bucket and not args.no_upload:
        loop = UploadLoop(Uploader(root, bucket, s3_client()))
        thread = threading.Thread(target=loop.run, args=(stop,), daemon=True, name="uploader")
        thread.start()
        print(f"uploading to:  {bucket} (background)")
    elif args.no_upload:
        print("uploading to:  disabled by --no-upload")
    else:
        print("uploading to:  nothing -- AIROPS_S3_BUCKET is not set, data stays local only")

    try:
        stats, spool = collect(
            load_bbox(),
            root=root,
            duration_s=duration,
            interval_s=args.interval,
            guard=DiskGuard(root, **thresholds_for(int(args.disk_floor_bytes))),
            stop=shutdown,
        )
    finally:
        # Ordering matters. The spool is sealed by collect() before this runs,
        # so the final segment is already eligible; then the loop is stopped and
        # given a bounded chance to drain it. Anything still pending is safe on
        # disk -- the checkpoint decides what has been uploaded, not this.
        if loop is not None and thread is not None:
            stop.set()
            thread.join(timeout=5.0)
            remaining = loop.drain(deadline_s=args.drain_timeout)
            print(
                f"upload:       {loop.uploader.stats.uploaded} segment(s), "
                f"{loop.uploader.stats.bytes_uploaded:,} bytes, "
                f"{loop.retries} retr{'y' if loop.retries == 1 else 'ies'}"
            )
            if remaining:
                # Not an error. Saying it plainly is the point: the operator
                # should know the local copy is still the only one.
                print(
                    f"              {remaining} segment(s) still pending -- "
                    "safe on disk, will upload on the next run"
                )
            if loop.uploader.stats.failures:
                print(
                    "upload errors:"
                    + ", ".join(f"{k}={v}" for k, v in sorted(loop.uploader.stats.failures.items()))
                )

    completeness = stats.completeness
    print(f"polls:        {stats.polls_succeeded}/{stats.polls_attempted}")
    print(f"states:       {stats.states_written:,}")
    print(f"spooled:      {stats.records_spooled} records, {spool.stats.bytes_written:,} bytes")
    print(f"sealed:       {spool.stats.segments_sealed} segment(s)")
    if spool.stats.bytes_recovered or spool.stats.bytes_discarded:
        # Recovery happened, which means a previous run did not shut down
        # cleanly. Saying so is the point -- a silent repair hides the crash.
        print(
            f"recovered:    {spool.stats.bytes_recovered:,} bytes kept, "
            f"{spool.stats.bytes_discarded:,} discarded from a torn segment"
        )
    # Absence is not zero: a run that attempted nothing has no ratio to report.
    print(
        "completeness: "
        + ("not measured (no polls attempted)" if completeness is None else f"{completeness:.1%}")
    )
    if stats.polls_skipped_disk:
        # Loud, and separate from the other failures. This is the one case where
        # the collector chose not to collect, and an operator reading the
        # completeness figure needs to know it was a decision.
        print(
            f"disk:         {stats.polls_skipped_disk} poll(s) SKIPPED -- free space critical, "
            "collection paused while uploads drained"
        )
    if stats.failures:
        print("failures:     " + ", ".join(f"{k}={v}" for k, v in sorted(stats.failures.items())))
    return 0


def cmd_health(args: argparse.Namespace) -> int:
    """Report on the collector by reading its spool, not by asking it.

    Everything here comes off disk, so the answer is truthful whether the
    collector is running, wedged or dead -- and the dead case is the one worth
    asking about. Exit status carries the severity (0 ok, 1 degraded, 2
    unhealthy) so a supervisor or a cron check can branch without parsing.
    """
    root = Path(args.root)
    bucket = configured_bucket()

    client = None
    if args.probe_remote and bucket:
        # Opt-in. A health command that always crossed the network would be slow
        # and would fail offline, turning a local question into a dependency on
        # someone else's uptime.
        try:
            client = s3_client()
        except Exception as exc:  # reported, never raised
            print(f"could not build a client: {type(exc).__name__}", file=sys.stderr)

    health = collector_health(
        root,
        bucket=bucket,
        client=client,
        guard=DiskGuard(root, **thresholds_for(int(args.disk_floor_bytes))),
    )

    if args.json:
        print(jsonlib.dumps(health.as_dict(), indent=2))
    else:
        print(f"status: {health.status.value.upper()}")
        width = max(len(c.name) for c in health.checks)
        for check in health.checks:
            print(f"  {check.name:<{width}}  {check.status.value:<9}  {check.detail}")
    return health.exit_code


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Attach both commands to a parser. Used by this module and by `airops`."""
    pl_ = sub.add_parser("collect-live", help="poll the OpenSky live feed into the durable spool")
    pl_.add_argument(
        "--duration",
        type=float,
        default=3600.0,
        help="seconds to collect; 0 runs until stopped (for a supervised service)",
    )
    pl_.add_argument("--interval", type=float, default=10.0, help="seconds between polls")
    pl_.add_argument("--root", default="data/raw/opensky_live")
    pl_.add_argument(
        "--no-upload",
        action="store_true",
        help="spool locally only, even if a bucket is configured",
    )
    pl_.add_argument(
        "--disk-floor-bytes",
        type=int,
        default=FLOOR_BYTES,
        help=(
            "free-space floor the pressure thresholds are derived from "
            f"(default {FLOOR_BYTES // 1024 // 1024} MiB); raise it on a shared volume"
        ),
    )
    pl_.add_argument(
        "--drain-timeout",
        type=float,
        default=30.0,
        help="seconds to spend uploading the backlog on shutdown",
    )
    pl_.set_defaults(func=cmd_collect_live)

    ph = sub.add_parser("health", help="report collector health from the spool on disk")
    ph.add_argument("--root", default="data/raw/opensky_live")
    ph.add_argument("--json", action="store_true", help="machine-readable output")
    ph.add_argument(
        "--disk-floor-bytes",
        type=int,
        default=FLOOR_BYTES,
        help="must match the collector's, or the two disagree about what critical means",
    )
    ph.add_argument(
        "--probe-remote",
        action="store_true",
        help="also check the object store is reachable (makes a network call)",
    )
    ph.set_defaults(func=cmd_health)


def main(argv: list[str] | None = None) -> int:
    """Entry point for `python -m services.collector`.

    Deliberately small. The umbrella CLI does more -- unicode-safe streams, a
    run ledger, database connections -- none of which a collector needs, and all
    of which would drag the dependencies back in.
    """
    parser = argparse.ArgumentParser(
        prog="airops-collector",
        description="AirOps live collector: poll, spool durably, upload, report health.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    register(sub)
    args = parser.parse_args(argv)

    env.load()
    # The ONE place telemetry is switched on for this service. A no-op unless an
    # OTLP endpoint is configured.
    export.configure(service_name=f"airops-{args.command}")
    try:
        return int(args.func(args))
    finally:
        export.shutdown()


if __name__ == "__main__":
    sys.exit(main())
