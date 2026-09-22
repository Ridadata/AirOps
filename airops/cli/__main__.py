"""AirOps command line.

There is no orchestrator in V1 (ADR-020). Each pipeline stage is an explicit,
partition-scoped command that writes a `run_ledger` row. Idempotency comes from
deterministic partition replacement plus deterministic deduplication -- not from
a scheduler.

Day 1: migrate, ingest, opdi-census, query.
Day 2: reconstruct, inspect-leg.
Day 3: detect-events, inspect-touchdown, validate-day3.
"""

from __future__ import annotations

import argparse
import contextlib
import json as jsonlib
import signal
import sys
import threading
import time
import tomllib
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path

import polars as pl
import pyarrow as pa

from airops import env
from airops.adapters.opensky_live import OpenSkyLiveAdapter
from airops.adapters.opensky_sample import OpenSkySampleAdapter
from airops.cli import day2, day3, metrics, replay
from airops.contracts.adapter import BoundingBox, SourceAdapter
from airops.contracts.arrow_schema import CANONICAL_SCHEMA, QUARANTINE_SCHEMA
from airops.obs import export
from airops.obs import metrics as obs
from airops.storage import clickhouse as ch
from services.collector.collector import collect
from services.collector.diskguard import DiskGuard
from services.collector.health import collector_health
from services.collector.uploader import (
    Uploader,
    UploadLoop,
    configured_bucket,
    s3_client,
)

METHOD_VERSION = "ingest-v1"


def load_bbox(config_path: Path = Path("config/airports.toml")) -> BoundingBox:
    cfg = tomllib.loads(config_path.read_text())["bbox"]
    return BoundingBox(cfg["lat_min"], cfg["lat_max"], cfg["lon_min"], cfg["lon_max"])


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------


def cmd_migrate(args: argparse.Namespace) -> int:
    client = ch.connect(database="default")
    applied = ch.apply_migrations(client)
    print(f"applied migrations: {applied}")
    return 0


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
            guard=DiskGuard(root),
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

    health = collector_health(root, bucket=bucket, client=client)

    if args.json:
        print(jsonlib.dumps(health.as_dict(), indent=2))
    else:
        print(f"status: {health.status.value.upper()}")
        width = max(len(c.name) for c in health.checks)
        for check in health.checks:
            print(f"  {check.name:<{width}}  {check.status.value:<9}  {check.detail}")
    return health.exit_code


def cmd_ingest(args: argparse.Namespace) -> int:
    day = date.fromisoformat(args.day)
    bbox = load_bbox()

    # The only place in the pipeline that knows which source this is. Everything
    # after this line consumes CANONICAL_SCHEMA batches and cannot tell the two
    # apart -- that is ADR-015/016, and tests/unit/test_source_equivalence.py is
    # what holds it to account.
    adapter: SourceAdapter
    if args.source == "opensky-live":
        adapter = OpenSkyLiveAdapter()
        hint = f"airops collect-live --duration 3600 (writes segments for {day})"
    else:
        adapter = OpenSkySampleAdapter()
        hint = f"scripts/fetch_day.sh {day}"

    files = adapter.local_files(day)
    if not files:
        print(f"no local {args.source} artefacts for {day}. Fetch first: {hint}", file=sys.stderr)
        return 1
    print(f"{day}: {len(files)} {args.source} file(s)")

    client = ch.connect()

    with ch.RunLedger(client, "ingest", args.day, METHOD_VERSION) as ledger:
        t0 = time.time()
        canon_frames: list[pl.DataFrame] = []
        quar_frames: list[pl.DataFrame] = []
        rows_in = rows_filtered = rows_quarantined = 0

        for path in files:
            for canon_b, quar_b, st in adapter.parse(path, bbox):
                rows_in += st.rows_in
                rows_filtered += st.rows_filtered_bbox
                rows_quarantined += st.rows_quarantined
                obs.add(obs.observations_ingested, st.rows_in, source=args.source)
                for reason, count in (st.quarantine_reasons or {}).items():
                    obs.add(obs.quarantined_records, count, reason=reason)
                if canon_b.num_rows:
                    canon_frames.append(pl.from_arrow(pa.Table.from_batches([canon_b])))  # type: ignore[arg-type]
                if quar_b.num_rows:
                    quar_frames.append(pl.from_arrow(pa.Table.from_batches([quar_b])))  # type: ignore[arg-type]
            print(
                f"  parsed {path.name}: in={rows_in:,} bbox_kept={sum(f.height for f in canon_frames):,}"
            )

        if not canon_frames:
            print("no rows in bbox; nothing to insert")
            ledger.finish(rows_in, 0, rows_quarantined, rows_filtered, "no bbox rows")
            return 0

        df = pl.concat(canon_frames)
        pre_dedup = df.height

        # Restrict to the partition being written. OpenSky carries positions
        # forward for up to 300 s, so a file for day D can contain an event_time
        # from late on D-1. Those rows belong to another partition; writing them
        # here would make `--day D` non-idempotent (it would touch D-1's
        # partition, which a re-run of D-1 would then drop). We exclude and COUNT
        # them so the loss is visible rather than silent.
        lo = datetime.combine(day, dtime.min)
        hi = datetime.combine(day + timedelta(days=1), dtime.min)
        in_day = (df["event_time"].dt.replace_time_zone(None) >= lo) & (
            df["event_time"].dt.replace_time_zone(None) < hi
        )
        rows_out_of_partition = int((~in_day).sum())
        df = df.filter(in_day)

        # Deduplicate on the canonical identity of an observation. The archive
        # repeats a position across snapshot buckets until a newer one arrives
        # (16.6% of bbox rows in the measured hour), so this is not optional.
        df = df.unique(subset=["icao24", "event_time"], keep="first", maintain_order=True)
        rows_dedup = pre_dedup - rows_out_of_partition - df.height

        # Idempotency: replace whole partitions rather than upserting rows.
        # BOTH tables must be dropped -- an early version dropped only
        # obs_state_vector, so re-running doubled the quarantine table while the
        # observation count looked correct. Partial idempotency is worse than
        # none, because it hides the defect behind a number that checks out.
        ch.drop_day_partition(client, "obs_state_vector", day)
        ch.drop_day_partition(client, "quarantine_observation", day)
        inserted = ch.insert_arrow(client, "obs_state_vector", df.to_arrow().cast(CANONICAL_SCHEMA))

        q_inserted = 0
        if quar_frames and not args.skip_quarantine:
            qdf = pl.concat(quar_frames)
            q_inserted = ch.insert_arrow(
                client, "quarantine_observation", qdf.to_arrow().cast(QUARANTINE_SCHEMA)
            )

        elapsed = time.time() - t0
        ledger.finish(
            rows_in,
            inserted,
            rows_quarantined,
            rows_filtered,
            f"dedup_removed={rows_dedup} out_of_partition={rows_out_of_partition}",
        )

    print(
        f"\n{day}  elapsed={elapsed:.1f}s\n"
        f"  rows_in            {rows_in:,}\n"
        f"  bbox_filtered      {rows_filtered:,}\n"
        f"  quarantined        {rows_quarantined:,}  (inserted {q_inserted:,})\n"
        f"  dedup_removed      {rows_dedup:,}\n"
        f"  out_of_partition   {rows_out_of_partition:,}\n"
        f"  INSERTED           {inserted:,}"
    )
    return 0


def cmd_opdi_census(args: argparse.Namespace) -> int:
    """Measure the eligible OPDI validation population for a day (Day-1 gate)."""
    from airops.validation.opdi_census import census, load_config

    day = date.fromisoformat(args.day)
    airports, pos = load_config()
    client = ch.connect()
    observed = {
        r[0] for r in client.query("SELECT DISTINCT icao24 FROM obs_state_vector").result_rows
    }

    table, type_totals = census(
        day,
        Path(args.flight_list),
        Path(args.flight_events),
        airports,
        pos,
        observed_icao24=observed,
    )
    with pl.Config(tbl_cols=-1, tbl_width_chars=200):
        print(table)
    print()
    print(
        f"TOTAL eligible touchdowns: {table['eligible_touchdowns'].sum():,} "
        f"of {table['opdi_arrivals'].sum():,} arrivals"
    )
    print(f"icao24 in ingested corpus: {len(observed):,}")
    print("\nOPDI event types present for these flights (top 12):")
    for name, n in sorted(type_totals.items(), key=lambda kv: -kv[1])[:12]:
        print(f"  {name:28s} {n:>8,}")
    if args.out:
        table.write_csv(args.out)
        print(f"written {args.out}")
    return 0


def cmd_query(args: argparse.Namespace) -> int:
    client = ch.connect()
    res = client.query(args.sql)
    cols = res.column_names
    print(" | ".join(cols))
    print("-" * (sum(len(c) for c in cols) + 3 * len(cols)))
    for row in res.result_rows[: args.limit]:
        print(" | ".join(str(v) for v in row))
    return 0


# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    # Every command here prints evidence -- Polars tables drawn with box characters,
    # and airport data carrying non-ASCII names. On Windows, stdout falls back to
    # the ANSI code page whenever it is not a console, so redirecting `validate`
    # into a file or a pipe crashed with UnicodeEncodeError halfway through the
    # results. A command whose output cannot be captured is not usable as evidence.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    p = argparse.ArgumentParser(prog="airops", description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("migrate", help="apply ClickHouse migrations").set_defaults(func=cmd_migrate)

    pi = sub.add_parser("ingest", help="archive -> canonical -> ClickHouse (idempotent)")
    pi.add_argument(
        "--source", default="opensky-sample", choices=["opensky-sample", "opensky-live"]
    )
    pi.add_argument("--day", required=True, help="YYYY-MM-DD")
    pi.add_argument("--skip-quarantine", action="store_true", help="do not write quarantine rows")
    pi.set_defaults(func=cmd_ingest)

    pc = sub.add_parser("opdi-census", help="measure the eligible OPDI validation population")
    pc.add_argument("--day", required=True)
    pc.add_argument("--flight-list", default="data/raw/opdi/flight_list_202206.parquet")
    pc.add_argument(
        "--flight-events", default="data/raw/opdi/flight_events_20220620_20220630.parquet"
    )
    pc.add_argument("--out", default="docs/measurements/opdi_census.csv")
    pc.set_defaults(func=cmd_opdi_census)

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
        "--probe-remote",
        action="store_true",
        help="also check the object store is reachable (makes a network call)",
    )
    ph.set_defaults(func=cmd_health)

    day2.register(sub)
    day3.register(sub)
    metrics.register(sub)
    replay.register(sub)

    pq = sub.add_parser("query", help="run a SQL query")
    pq.add_argument("sql")
    pq.add_argument("--limit", type=int, default=50)
    pq.set_defaults(func=cmd_query)

    args = p.parse_args(argv)

    # Before anything reads the environment. The real environment still wins --
    # `.env` never overrides an injected value -- so this is a developer
    # convenience that CI and a deployed process simply do not have.
    env.load()

    # The ONE place telemetry is switched on. No-op unless an OTLP endpoint is
    # configured, so a laptop run and CI make no network calls and need no
    # configuration to understand.
    export.configure(service_name=f"airops-{args.command}")
    try:
        return int(args.func(args))
    finally:
        export.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
