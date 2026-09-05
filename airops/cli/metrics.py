"""Airport-metric commands: validate-tier-b1.

Named for what it holds rather than for the day it was written on. The older
`day2`/`day3` modules predate that and are a build diary leaking into the
package layout -- a reader learns nothing from `cli/day3.py` about what is in it.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl

from airops.core.metar import METHOD_VERSION as METAR_METHOD_VERSION
from airops.reference.runways import configured_airports
from airops.storage import clickhouse as ch


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def cmd_load_metar(args: argparse.Namespace) -> int:
    """Decoded METAR -> ClickHouse, idempotent per day.

    Storage, not decoding: the parser is `airops.core.metar` and is shared with
    the live path.
    """
    from airops.adapters import iem_metar as W
    from airops.core.metar import __name__ as _metar_module  # noqa: F401

    day = date.fromisoformat(args.day)
    airports = configured_airports()
    client = ch.connect()

    observations = W.load_observations(airports, day)
    if not observations:
        print(f"no cached METAR for {day}; run `fetch-metar --day {day}` first", file=sys.stderr)
        return 1

    frame = W.to_frame(observations).with_columns(
        pl.col("observed_at").dt.replace_time_zone(None).cast(pl.Datetime("ms")),
        pl.col("wind_dir_deg").cast(pl.UInt16),
        pl.col("wind_speed_kt").cast(pl.UInt8),
        pl.col("wind_gust_kt").cast(pl.UInt8),
        pl.col("visibility_m").cast(pl.UInt32),
        pl.col("ceiling_ft").cast(pl.UInt32),
        pl.col("qnh_hpa").cast(pl.Float32),
        pl.lit(METAR_METHOD_VERSION).alias("method_version"),
        pl.lit(_utc_now()).cast(pl.Datetime("ms")).alias("ingested_at"),
    )
    frame = frame.with_columns(
        pl.Series("raw", [o.raw for o in observations], dtype=pl.Utf8)
    ).select(
        "station",
        "observed_at",
        "qnh_hpa",
        "wind_dir_deg",
        "wind_speed_kt",
        "wind_gust_kt",
        "visibility_m",
        "ceiling_ft",
        "is_cavok",
        "significant_wx",
        "raw",
        "method_version",
        "ingested_at",
    )

    ch.drop_day_partition(client, "weather_observation", day)
    inserted = ch.insert_arrow(client, "weather_observation", frame.to_arrow())
    print(f"{day}: {inserted:,} reports loaded for {', '.join(airports)}")
    print(
        frame.group_by("station")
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


def cmd_compute_asma(args: argparse.Namespace) -> int:
    """Transits, reference calibration and additional ASMA time.

    The corpus spans every day given, because a reference time is a property of
    approach geometry rather than of one Monday; the arrivals are then written
    per day.
    """
    from airops.pipelines import asma as A

    days = [d.strip() for d in args.days.split(",") if d.strip()]
    client = ch.connect()

    events = pl.from_arrow(
        client.query_arrow(
            "SELECT toString(leg_id) AS leg_id, event_type, airport_icao, event_time, "
            "runway_physical, entry_sector, entry_bearing_deg, bracket_gap_s "
            "FROM flight_event FINAL WHERE toDate(event_time) IN ("
            + ",".join(f"'{d}'" for d in days)
            + ")"
        )
    )
    assert isinstance(events, pl.DataFrame)
    if events.is_empty():
        print(f"no events for {days}; run detect-events first", file=sys.stderr)
        return 1

    applied, corpus, meta, stats = A.compute(events, days)
    now = A.utc_now()

    for day in days:
        part = applied.filter(pl.col("touchdown_time").dt.date().cast(pl.Utf8) == day)
        ch.drop_day_partition(client, "arrival_asma", date.fromisoformat(day))
        frame = A.to_storage_frame(part, now)
        if not frame.is_empty():
            ch.insert_arrow(client, "arrival_asma", frame.to_arrow())

    corpus_frame = A.corpus_storage_frame(corpus, meta, now)
    if not corpus_frame.is_empty():
        ch.insert_arrow(client, "asma_reference_corpus", corpus_frame.to_arrow())

    print(f"=== ASMA TRANSIT + ADDITIONAL TIME, days={days} ===")
    print("")
    print("POPULATION  (every landing appears; exclusions are named, not missing)")
    print(f"  touchdowns (eligible)  {stats.touchdowns:,}")
    print(f"  with an ASMA entry     {stats.with_entry:,}")
    print(f"  USABLE TRANSITS        {stats.usable:,}")
    for status, n in sorted(stats.by_status.items(), key=lambda kv: -kv[1]):
        print(f"    {status:24} {n:,}")
    print("")
    print(f"REFERENCE CORPUS  version={meta.version}")
    print(f"  percentile             {meta.percentile}   (pre-specified, not fitted)")
    print(f"  min group samples      {meta.min_group_samples}")
    print(f"  groups published       {meta.n_groups}")
    print(f"  holding excluded       {meta.holding_excluded}  (detection not built)")
    print(f"  corpus days            {list(meta.days)}")
    print("")
    print(
        corpus.group_by("reference_grouping")
        .agg(
            pl.len().alias("groups"),
            pl.col("reference_sample_n").min().alias("n_min"),
            pl.col("reference_sample_n").max().alias("n_max"),
            pl.col("reference_s").median().round(1).alias("median_ref_s"),
        )
        .sort("reference_grouping")
    )
    print("")
    print("ADDITIONAL ASMA TIME per airport (negative values retained)")
    print(
        applied.filter(pl.col("additional_asma_s").is_not_null())
        .group_by("airport_icao")
        .agg(
            pl.len().alias("n"),
            pl.col("additional_asma_s").median().round(1).alias("median_s"),
            pl.col("additional_asma_s").quantile(0.9).round(1).alias("p90_s"),
            (pl.col("additional_asma_s") < 0).sum().alias("negative"),
            pl.col("reference_is_fallback").sum().alias("fallback_ref"),
        )
        .sort("airport_icao")
    )
    return 0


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

    # Persist so the Validation screen reads a measurement, not a transcription.
    from airops.validation import store as S

    rows: list[S.Result] = [
        # DESCRIPTIVE, with no verdict of its own. The gate is per airport, so
        # attaching the tier-wide result here labelled a median of 0.983 as
        # "fail" on one day and the identical 0.983 as "pass" on another -- the
        # number was right and the badge beside it contradicted it. The tier
        # verdict is derived from the per-airport rows below.
        S.Result(
            S.POOLED_SCOPE,
            "median_ratio_nm",
            float(result["median_ratio_nm"]),
            int(ratios.height),
        ),
        S.Result(
            S.POOLED_SCOPE, "airports_inside_band", float(result["inside_band"]), ratios.height
        ),
    ]
    for row in ratios.iter_rows(named=True):
        scope = str(row["airport_icao"])
        detected = int(row["detected"] or 0)
        inside = row["ratio_nm"] is not None and V.RATIO_LOW <= row["ratio_nm"] <= V.RATIO_HIGH
        rows.append(S.Result(scope, "detected", float(detected), detected))
        if row["arr_nm"] is not None:
            rows.append(S.Result(scope, "published_nm", float(row["arr_nm"]), int(row["arr_nm"])))
        if row["ratio_nm"] is not None:
            # Per-airport ratio carries the gate verdict, because the gate is
            # per airport: a passing median hides a failing airport.
            rows.append(
                S.Result(scope, "ratio_nm", float(row["ratio_nm"]), detected, passed=inside)
            )
        if row["ratio_apt"] is not None:
            rows.append(S.Result(scope, "ratio_apt", float(row["ratio_apt"]), detected))

    written = S.record(client, "B1", day, rows, "tier-b1-v1")
    print(f"  ({written} validation rows recorded)")
    return 0 if result["passed"] else 1


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    pe = sub.add_parser("extract-traffic", help="cache EUROCONTROL daily traffic for the anchors")
    pe.add_argument("--xlsx", default=str(Path("data/raw/eurocontrol/Airport_Traffic.xlsx")))
    pe.add_argument(
        "--out", default=str(Path("data/raw/eurocontrol/airport_traffic_anchors.parquet"))
    )
    pe.set_defaults(func=cmd_extract_traffic)

    pl_ = sub.add_parser("load-metar", help="decoded METAR -> ClickHouse (idempotent)")
    pl_.add_argument("--day", required=True, help="YYYY-MM-DD")
    pl_.set_defaults(func=cmd_load_metar)

    pa = sub.add_parser("compute-asma", help="transits, reference corpus, additional ASMA time")
    pa.add_argument("--days", required=True, help="comma-separated YYYY-MM-DD")
    pa.set_defaults(func=cmd_compute_asma)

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
