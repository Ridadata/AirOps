"""Airport-metric commands: validate-tier-b1.

Named for what it holds rather than for the day it was written on. The older
`day2`/`day3` modules predate that and are a build diary leaking into the
package layout -- a reader learns nothing from `cli/day3.py` about what is in it.
"""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

import polars as pl

from airops.reference.runways import configured_airports
from airops.storage import clickhouse as ch


def cmd_validate_ground_reference(args: argparse.Namespace) -> int:
    """Check the self-calibrated ground reference against measured pressure.

    Validation-only: nothing here feeds back into the detector.
    """
    from airops.adapters import iem_metar as W
    from airops.validation import ground_reference as G

    day = date.fromisoformat(args.day)
    airports = configured_airports()
    client = ch.connect()

    ours = pl.from_arrow(
        client.query_arrow(
            # The alias must NOT reuse the column name: ClickHouse then sees the
            # aggregate in WHERE and rejects the query (ILLEGAL_AGGREGATION).
            "SELECT airport_icao, toHour(event_time) AS hr, "
            "median(ground_reference_m) AS ground_ref_median "
            "FROM flight_event FINAL "
            f"WHERE event_type = 'touchdown' AND toDate(event_time) = '{day}' "
            "AND ground_reference_m IS NOT NULL GROUP BY airport_icao, hr"
        )
    )
    assert isinstance(ours, pl.DataFrame)

    weather = (
        W.to_frame(W.load_observations(airports, day))
        .with_columns(pl.col("observed_at").dt.hour().alias("hr"))
        .group_by("station", "hr")
        .agg(pl.col("qnh_hpa").median().alias("qnh_hpa"))
    )
    paired = ours.join(weather, left_on=["airport_icao", "hr"], right_on=["station", "hr"])

    responses = G.pressure_response(paired, ground_reference_col="ground_ref_median")
    for r in responses:
        G.assert_sign_consistency(r)

    print(f"=== GROUND REFERENCE vs MEASURED PRESSURE, {day} ===")
    print("")
    print("Physics: a fixed surface reports LOWER barometric altitude as QNH rises,")
    print(f"so the slope must be about -{G.BAROMETRIC_SCALE_M_PER_HPA} m/hPa and the")
    print("correlation against QNH must be NEGATIVE. The correlation against the")
    print("prediction is the same fact through a sign flip, so it is positive.")
    print("")
    print(G.to_frame(responses))
    print("")
    ok = all(r.signs_are_physical for r in responses)
    print(f"  signs physical at every airport : {'YES' if ok else 'NO'}")
    return 0 if ok and responses else 1


def cmd_fetch_metar(args: argparse.Namespace) -> int:
    """Cache historical METAR for the anchor airports, one UTC day at a time."""
    from airops.adapters import iem_metar as W

    day = date.fromisoformat(args.day)
    airports = configured_airports()
    for station in airports:
        stats = W.fetch_day(station, day)
        origin = "cached" if stats.from_cache else "fetched"
        print(f"  {station}  {stats.reports:3d} reports  ({origin})")

    obs = W.load_observations(airports, day)
    decoded = W.to_frame(obs)
    print("")
    print(f"decoded {decoded.height} reports for {day}")
    if decoded.height:
        print(
            decoded.select("station", "qnh_hpa", "wind_speed_kt", "visibility_m", "ceiling_ft")
            .group_by("station")
            .agg(
                pl.len().alias("n"),
                pl.col("qnh_hpa").min().alias("qnh_min"),
                pl.col("qnh_hpa").max().alias("qnh_max"),
                pl.col("visibility_m").min().alias("vis_min_m"),
                pl.col("ceiling_ft").min().alias("ceil_min_ft"),
            )
            .sort("station")
        )
    return 0


def cmd_extract_traffic(args: argparse.Namespace) -> int:
    """Cache the anchor airports out of EUROCONTROL's published workbook."""
    from airops.validation import tier_b1 as V

    airports = configured_airports()
    n = V.extract_anchor_traffic(airports, Path(args.xlsx), Path(args.out))
    print(f"kept {n:,} airport-days for {', '.join(airports)} -> {args.out}")
    return 0


def cmd_validate_tier_b1(args: argparse.Namespace) -> int:
    """Tier B1: our detected arrivals vs EUROCONTROL's published daily traffic.

    Like Tier A, this runs strictly after inference and feeds nothing back.
    """
    from airops.validation import tier_b1 as V

    day = date.fromisoformat(args.day)
    airports = configured_airports()
    client = ch.connect()

    ours = pl.from_arrow(
        client.query_arrow(
            "SELECT airport_icao, count() AS detected FROM flight_event FINAL "
            f"WHERE event_type = 'touchdown' AND toDate(event_time) = '{day}' "
            "GROUP BY airport_icao ORDER BY airport_icao"
        )
    )
    assert isinstance(ours, pl.DataFrame)
    ours = ours.with_columns(pl.col("detected").cast(pl.Int64))

    reference = V.load_reference(day, airports)
    if reference.is_empty():
        print(f"No published traffic for {day}. Nothing to compare against.")
        return 1

    ratios = V.detection_ratios(ours, reference)
    result = V.gate(ratios)

    print(f"=== TIER B1 -- arrival counts vs EUROCONTROL published traffic, {day} ===")
    print("")
    print("DETECTION RATIO  (ours / published)")
    print(ratios)
    print("")
    print("Two independent official reporters. NM = Network Manager (the")
    print("pre-registered primary), APT = Airport Operator. For scale, this is")
    print(f"how far apart those two are from EACH OTHER across all of {day.year}:")
    print(V.source_disagreement(airports, day.year))
    print("")
    print("=== GATE (pre-registered, not adjusted after seeing results) ===")
    lo, hi = result["band"]
    print(f"  ratio in [{lo}, {hi}] : {result['inside_band']}/{result['airports']} airports")
    print(f"  median ratio (NM)    : {result['median_ratio_nm']}")
    print(f"  TIER B1: {'PASS' if result['passed'] else 'FAIL'}")
    return 0 if result["passed"] else 1


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    pe = sub.add_parser("extract-traffic", help="cache EUROCONTROL daily traffic for the anchors")
    pe.add_argument("--xlsx", default=str(Path("data/raw/eurocontrol/Airport_Traffic.xlsx")))
    pe.add_argument(
        "--out", default=str(Path("data/raw/eurocontrol/airport_traffic_anchors.parquet"))
    )
    pe.set_defaults(func=cmd_extract_traffic)

    pg = sub.add_parser(
        "validate-ground-reference", help="ground reference vs measured QNH (sign-checked)"
    )
    pg.add_argument("--day", required=True, help="YYYY-MM-DD")
    pg.set_defaults(func=cmd_validate_ground_reference)

    pm = sub.add_parser("fetch-metar", help="cache historical METAR for the anchor airports")
    pm.add_argument("--day", required=True, help="YYYY-MM-DD")
    pm.set_defaults(func=cmd_fetch_metar)

    pv = sub.add_parser("validate-tier-b1", help="Tier B1: arrival counts vs EUROCONTROL")
    pv.add_argument("--day", required=True, help="YYYY-MM-DD")
    pv.set_defaults(func=cmd_validate_tier_b1)
