"""Day-2 commands: reconstruct, inspect-leg.

Kept separate from `__main__.py` purely to keep each module readable as the CLI
grows; the argparse wiring stays in one place.
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import UTC, date, datetime

import polars as pl

from airops.core import identity, trajectory
from airops.pipelines import reconstruct as R
from airops.storage import clickhouse as ch


def _read_observations(client: object, day: date, icao24: str | None = None) -> pl.DataFrame:
    lo, hi = R.day_bounds(day)
    cols = ", ".join(R.OBS_COLUMNS)
    where = f"event_time >= '{lo:%Y-%m-%d %H:%M:%S}' AND event_time < '{hi:%Y-%m-%d %H:%M:%S}'"
    if icao24:
        where = f"icao24 = '{icao24}' AND {where}"
    table = client.query_arrow(f"SELECT {cols} FROM obs_state_vector WHERE {where}")  # type: ignore[attr-defined]
    df = pl.from_arrow(table)
    assert isinstance(df, pl.DataFrame)
    return df


def cmd_reconstruct(args: argparse.Namespace) -> int:
    """Observations -> flight legs. Idempotent: replaces the day's partition."""
    day = date.fromisoformat(args.day)
    client = ch.connect()
    airports = R.load_airports()

    with ch.RunLedger(client, "reconstruct", args.day, R.METHOD_VERSION) as ledger:
        t0 = time.time()
        obs = _read_observations(client, day)
        if obs.is_empty():
            print(f"no observations for {day}; run `ingest --day {day}` first", file=sys.stderr)
            ledger.finish(0, 0, 0, 0, "no observations")
            return 1

        legs, res = R.reconstruct_day(obs, airports)
        processed_at = datetime.now(UTC).replace(microsecond=0, tzinfo=None)
        storage = R.to_storage_frame(legs, processed_at)

        ch.drop_partition(client, "flight_leg", day.strftime("%Y%m%d"))
        inserted = ch.insert_arrow(client, "flight_leg", storage.to_arrow())
        elapsed = time.time() - t0

        ledger.finish(
            res.observations_in,
            inserted,
            sum(res.rejected.values()),
            res.duplicates_removed,
            f"legs_usable={res.legs_usable} legs_with_ades={res.legs_with_ades} "
            f"rejected={res.rejected}",
        )

    print("")
    print(f"{day}  elapsed={elapsed:.1f}s")
    print(f"  observations_in    {res.observations_in:,}")
    print(f"  duplicates_removed {res.duplicates_removed:,}")
    print(f"  rejected           {sum(res.rejected.values()):,}  {res.rejected}")
    print(f"  observations_clean {res.observations_clean:,}")
    print(
        f"  LEGS               {res.legs_total:,}  "
        f"(usable {res.legs_usable:,}, with destination {res.legs_with_ades:,})"
    )
    return 0


def cmd_inspect_leg(args: argparse.Namespace) -> int:
    """Walk one aircraft from raw observations to reconstructed legs, showing
    what each stage did. The Day-2 explainability artefact."""
    day = date.fromisoformat(args.day)
    client = ch.connect()
    raw = _read_observations(client, day, icao24=args.icao24)
    if raw.is_empty():
        print(f"no observations for {args.icao24} on {day}", file=sys.stderr)
        return 1

    print(f"=== {args.icao24} on {day} ===")
    print("")

    # Same code path the pipeline runs -- see trajectory.clean_with_trace.
    final, _stats, trace = trajectory.clean_with_trace(raw)
    for i, (stage, rows, note) in enumerate(trace, start=1):
        print(f"{i}. {stage:<34} {rows:>8,}   {note}")

    sessioned = identity.assign_sessions(final)
    legs = identity.summarise_legs(sessioned)
    legs = identity.associate_airport(legs, R.load_airports())
    print(f"{len(trace) + 1}. {'SESSIONISED into':<34} {legs.height:>8} leg(s)   [inferred]")
    print("")

    with pl.Config(tbl_cols=-1, tbl_width_chars=210, fmt_str_lengths=38):
        print(
            legs.sort("first_seen").select(
                "callsign_mode",
                "first_seen",
                "last_seen",
                pl.col("duration_s").round(0),
                "n_observations",
                pl.col("max_gap_s").round(0),
                pl.col("coverage_ratio").round(3),
                "n_on_ground",
                pl.col("distance_m").round(0).alias("dist_m"),
                "adep_icao",
                "ades_icao",
                "is_usable",
            )
        )
    print("")
    print("leg_id(s):")
    for lid, cs in zip(legs["leg_id"], legs["callsign_mode"], strict=True):
        print(f"  {lid}  {cs or ''}")
    return 0


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    pr = sub.add_parser("reconstruct", help="observations -> flight legs (idempotent)")
    pr.add_argument("--day", required=True, help="YYYY-MM-DD")
    pr.set_defaults(func=cmd_reconstruct)

    pi = sub.add_parser("inspect-leg", help="walk one aircraft through every reconstruction stage")
    pi.add_argument("--icao24", required=True)
    pi.add_argument("--day", required=True, help="YYYY-MM-DD")
    pi.set_defaults(func=cmd_inspect_leg)
