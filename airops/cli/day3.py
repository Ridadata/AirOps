"""Day-3 commands: detect-events, inspect-touchdown, validate-day3."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

from airops.core.asma import detect_asma_entry, transit_for
from airops.core.events import TouchdownConfig, detect_touchdown
from airops.pipelines import events as E
from airops.pipelines import reconstruct as R
from airops.reference.runways import (
    configured_airports,
    load_airport_positions,
    load_runways,
)
from airops.storage import clickhouse as ch
from airops.validation import store as S

OBS_SELECT = [*R.OBS_COLUMNS, "on_ground_stable"]


def _load_day(client: Any, day: date) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Observations (cleaned, with derived columns) and legs for one day."""
    from airops.core import trajectory

    lo, hi = R.day_bounds(day)
    cols = ", ".join(R.OBS_COLUMNS)
    raw = pl.from_arrow(
        client.query_arrow(
            f"SELECT {cols} FROM obs_state_vector "
            f"WHERE event_time >= '{lo:%Y-%m-%d %H:%M:%S}' AND event_time < '{hi:%Y-%m-%d %H:%M:%S}'"
        )
    )
    assert isinstance(raw, pl.DataFrame)
    clean, _stats = trajectory.clean(raw)

    legs = pl.from_arrow(
        client.query_arrow(
            "SELECT toString(leg_id) AS leg_id, icao24, first_seen, last_seen, is_usable, n_on_ground, "
            "n_observations, ades_icao FROM flight_leg FINAL "
            f"WHERE first_seen >= '{lo:%Y-%m-%d %H:%M:%S}' AND first_seen < '{hi:%Y-%m-%d %H:%M:%S}'"
        )
    )
    assert isinstance(legs, pl.DataFrame)
    return clean, legs


def cmd_detect_events(args: argparse.Namespace) -> int:
    """Legs -> touchdown events with runway assignment. Idempotent."""
    day = date.fromisoformat(args.day)
    client = ch.connect()
    airports = configured_airports()
    runways = load_runways(airports)
    # The ring is centred on the aerodrome reference point, which is where the
    # published metric defines it -- unlike airport ASSOCIATION, which uses
    # runway geometry (ADR-027).
    positions = load_airport_positions(airports)

    with ch.RunLedger(client, "detect-events", args.day, E.METHOD_VERSION) as ledger:
        t0 = time.time()
        obs, legs = _load_day(client, day)
        if legs.is_empty():
            print(f"no legs for {day}; run `reconstruct --day {day}` first", file=sys.stderr)
            ledger.finish(0, 0, 0, 0, "no legs")
            return 1

        evs, asma, st = E.detect_for_day(obs, legs, runways, positions, TouchdownConfig())
        frame = E.to_storage_frame(evs, E.utc_now(), asma)

        ch.drop_day_partition(client, "flight_event", day)
        inserted = (
            ch.insert_arrow(client, "flight_event", frame.to_arrow()) if not frame.is_empty() else 0
        )
        elapsed = time.time() - t0

        ledger.finish(
            st.legs_considered,
            inserted,
            0,
            st.legs_no_touchdown,
            f"methods={st.by_method} airports={st.by_airport} "
            f"rwy_assigned={st.runway_assigned} rwy_abstained={st.runway_abstained} "
            f"asma_entries={st.asma_detected} asma_reasons={st.asma_by_reason}",
        )

    print("")
    print(f"{day}  elapsed={elapsed:.1f}s")
    print(f"  candidate legs      {st.legs_considered:,}  (skipped {st.legs_skipped_unusable:,})")
    print(f"  no touchdown found  {st.legs_no_touchdown:,}")
    print(f"  EVENTS              {st.events_detected:,}")
    print(f"  by method           {st.by_method}")
    print(f"  by airport          {st.by_airport}")
    print(f"  runway assigned     {st.runway_assigned:,}   abstained {st.runway_abstained:,}")
    print("")
    print(f"  ASMA ENTRIES        {st.asma_detected:,}")
    print(f"  by outcome          {st.asma_by_reason}")
    print(f"  wide bracket        {st.asma_wide_bracket:,}  (crossing fell inside a sampling gap)")
    print(f"  re-entered the ring {st.asma_re_entered:,}  (left and came back before landing)")
    return 0


def cmd_inspect_touchdown(args: argparse.Namespace) -> int:
    """Explain ONE touchdown by re-running the real detector and printing its
    trace plus the surrounding observations.

    Calls `core.events.detect_touchdown` -- the same function the pipeline uses.
    No detection logic is duplicated here (the Day-2 lesson: an inspector that
    re-implements the pipeline goes stale the moment a stage is added).
    """
    client = ch.connect()
    leg = pl.from_arrow(
        client.query_arrow(
            "SELECT toString(leg_id) AS leg_id, icao24, first_seen, last_seen FROM flight_leg FINAL "
            f"WHERE leg_id = '{args.leg_id}'"
        )
    )
    assert isinstance(leg, pl.DataFrame)
    if leg.is_empty():
        print(f"no such leg: {args.leg_id}", file=sys.stderr)
        return 1
    row = leg.row(0, named=True)

    from airops.core import trajectory

    cols = ", ".join(R.OBS_COLUMNS)
    raw = pl.from_arrow(
        client.query_arrow(
            f"SELECT {cols} FROM obs_state_vector WHERE icao24 = '{row['icao24']}' "
            f"AND event_time >= '{row['first_seen']:%Y-%m-%d %H:%M:%S.%f}' "
            f"AND event_time <= '{row['last_seen']:%Y-%m-%d %H:%M:%S.%f}'"
        )
    )
    assert isinstance(raw, pl.DataFrame)
    clean, _ = trajectory.clean(raw)
    obs = E.observations_from_frame(clean)
    runways = load_runways(configured_airports())

    ev = detect_touchdown(str(row["leg_id"]), obs, runways)
    print(f"=== leg {row['leg_id']}  aircraft {row['icao24']} ===")
    print(f"    {row['first_seen']} .. {row['last_seen']}   {clean.height} observations")
    print("")
    if ev is None:
        print("  NO TOUCHDOWN DETECTED")
        print("  (leg never comes within the runway-proximity band, or never")
        print("   terminates a descent there -- an overflight or a departure)")
        return 0

    print(f"  TOUCHDOWN   {ev.event_time}   +/- {ev.time_uncertainty_s:.1f}s")
    print(f"  position    {ev.latitude:.6f}, {ev.longitude:.6f}")
    print(f"  airport     {ev.airport_icao}")
    print(f"  method      {ev.method}")
    print(f"  confidence  {ev.confidence}")
    print(f"  ground ref  {ev.ground_reference_m} m (barometric, self-calibrated)")
    print(f"  track/speed {ev.track_deg} deg / {ev.speed_ms} m/s")
    print("")
    r = ev.runway
    if r is None:
        print("  RUNWAY ASSIGNMENT: none produced")
        return 0
    print("  RUNWAY ASSIGNMENT")
    print(f"    selected      {r.directional_ident or '(abstained)'}   reason={r.reason}")
    print(f"    physical      {r.physical_ident}")
    print(f"    centreline    {r.distance_to_centreline_m:.1f} m")
    if r.heading_difference_deg is not None:
        print(f"    heading diff  {r.heading_difference_deg:.1f} deg")
    print(f"    margin        {r.margin:.0f} m to runner-up")
    print("    candidates    " + ", ".join(f"{i}@{d:.0f}m" for i, d in r.alternatives))
    print("")
    print("  SIGNALS")
    for k, v in ev.signals.items():
        print(f"    {'OK ' if v else '-- '} {k}")
    print("")
    print("  TRACE")
    for t in ev.trace:
        print(f"    . {t}")
    print("")

    # ASMA entry, explained by the SAME detector the pipeline runs -- not a
    # reimplementation. An inspector that recomputes the answer its own way
    # explains a system that does not exist.
    positions = load_airport_positions(configured_airports())
    position = positions.get(ev.airport_icao)
    if position is None:
        print("  ASMA ENTRY: no reference point for this airport")
    else:
        entry, reason = detect_asma_entry(
            str(row["leg_id"]), obs, ev.airport_icao, position[0], position[1], ev.event_time
        )
        if entry is None:
            print(f"  ASMA ENTRY: none produced   reason={reason}")
            print("  (usually coverage that begins inside the 40 NM ring, which")
            print("   is an abstention rather than a failure)")
        else:
            transit = transit_for(entry, ev.event_time, str(row["leg_id"]), ev.airport_icao)
            print(f"  ASMA ENTRY  {entry.event_time}   +/- {entry.time_uncertainty_s:.1f}s")
            print(f"    position      {entry.latitude:.6f}, {entry.longitude:.6f}")
            print(
                f"    bearing       {entry.entry_bearing_deg:.1f} deg -> sector {entry.entry_sector}"
            )
            print(f"    bracket gap   {entry.bracket_gap_s:.1f} s")
            print(f"    confidence    {entry.confidence:.3f}")
            print(f"    crossings     {entry.n_inbound_crossings} inbound", end="")
            print(f"   (first at {entry.first_entry_time})" if entry.re_entered else "")
            print("")
            print("    TRACE")
            for t in entry.trace:
                print(f"      . {t}")
            print("")
            shown = f"{transit.transit_s:.1f} s" if transit.transit_s is not None else "-"
            print(f"    TRANSIT       {shown}   status={transit.status}")
    print("")
    print("  OBSERVATIONS AROUND TOUCHDOWN")
    near = clean.filter(
        (pl.col("event_time") >= ev.event_time - pl.duration(seconds=60))
        & (pl.col("event_time") <= ev.event_time + pl.duration(seconds=60))
    )
    with pl.Config(tbl_cols=-1, tbl_width_chars=200, tbl_rows=30):
        print(
            near.select(
                "event_time",
                "on_ground",
                "on_ground_stable",
                pl.col("baro_altitude_m").round(1),
                pl.col("vertical_rate_ms").round(1),
                pl.col("velocity_ms").round(1),
                pl.col("true_track_deg").round(0),
                pl.col("latitude").round(5),
                pl.col("longitude").round(5),
            )
        )
    return 0


def cmd_validate_day3(args: argparse.Namespace) -> int:
    """Tier A: compare AirOps touchdowns to OPDI.

    Runs strictly AFTER inference. Nothing computed here is fed back into the
    detector, and `airops.core` does not import this module.
    """
    from airops.validation import tier_a as V

    day = date.fromisoformat(args.day)
    airports = configured_airports()
    client = ch.connect()

    ours = pl.from_arrow(
        client.query_arrow(
            "SELECT toString(e.event_id) AS event_id, toString(e.leg_id) AS leg_id, "
            "e.airport_icao, e.event_time, e.detection_method, e.confidence, "
            "e.runway_ident, e.runway_physical, e.runway_reason, l.icao24 "
            "FROM flight_event e FINAL "
            "INNER JOIN (SELECT toString(leg_id) AS leg_id, icao24 FROM flight_leg FINAL) l "
            "ON toString(e.leg_id) = l.leg_id "
            f"WHERE e.event_type = 'touchdown' AND toDate(e.event_time) = '{day}'"
        )
    )
    assert isinstance(ours, pl.DataFrame)

    opdi = V.load_opdi_touchdowns(day, airports, Path(args.flight_events), Path(args.flight_list))
    res = V.match_events(ours, opdi)
    m = res.matched
    n_airports = m["airport_icao"].n_unique() if m.height else 0

    print(f"=== TIER A -- touchdown validation, {day} ===")
    print("")
    print("POPULATION")
    print(f"  AirOps touchdown events      {ours.height:,}")
    print(f"  OPDI eligible (entry-runway) {opdi.height:,}")
    print(f"  MATCHED                      {m.height:,}")
    print(f"  unmatched AirOps             {res.unmatched_airops.height:,}")
    print(f"  unmatched OPDI               {res.unmatched_opdi.height:,}")
    print(f"  airports represented         {n_airports}")
    print(f"  matcher                      {res.stats}")
    if m.is_empty():
        print("")
        print("NO MATCHES -- cannot report metrics")
        return 1

    with pl.Config(tbl_cols=-1, tbl_width_chars=200):
        print("")
        print("TOUCHDOWN TIMING  (dt = ours - OPDI; negative = we detect earlier)")
        print(V.timing_metrics(m))
        print("")
        print(V.timing_metrics(m, by="airport_icao"))
        print("")
        print("by detection method:")
        print(V.timing_metrics(m, by="detection_method"))
        print("")
        print("RUNWAY -- PHYSICAL strip only. OPDI's label names both ends of the")
        print("          runway, so runway DIRECTION has no external reference.")
        print(V.runway_metrics(m))
        print("")
        print(V.runway_metrics(m, by="airport_icao"))
        conf = V.runway_confusion(m)
        if conf.height:
            print("")
            print("disagreements (ours vs OPDI):")
            print(conf)
        print("")
        if res.unmatched_airops.height:
            print("UNMATCHED AirOps by airport:")
            print(
                res.unmatched_airops.group_by("airport_icao")
                .agg(pl.len().alias("n"))
                .sort("airport_icao")
            )
        if res.unmatched_opdi.height:
            print("UNMATCHED OPDI by airport:")
            print(
                res.unmatched_opdi.group_by("opdi_airport")
                .agg(pl.len().alias("n"))
                .sort("opdi_airport")
            )

    ok_n, ok_a = m.height >= 1000, n_airports >= 3
    print("")
    print("=== GATE G3 (pre-registered, not adjusted after seeing results) ===")
    print(f"  matched touchdowns >= 1000 : {m.height:,}   {'PASS' if ok_n else 'FAIL'}")
    print(f"  airports >= 3              : {n_airports}      {'PASS' if ok_a else 'FAIL'}")
    print(f"  GATE G3: {'PASS' if (ok_n and ok_a) else 'FAIL'}")

    # Persist, so the Validation screen queries a measurement instead of
    # displaying one a human retyped from this terminal.
    written = S.record(
        client, "A", day, _tier_a_results(ours, opdi, res, m, n_airports, V), E.METHOD_VERSION
    )
    print(f"  ({written} validation rows recorded)")
    return 0


def _tier_a_results(
    ours: pl.DataFrame,
    opdi: pl.DataFrame,
    res: Any,
    matched: pl.DataFrame,
    n_airports: int,
    V: Any,
) -> list[S.Result]:
    """Flatten the Tier A report into storable rows.

    Populations are recorded alongside the metrics deliberately: a median
    timing error without eligible/detected/matched beside it is a number
    without a denominator, and the screen must not be able to show one without
    the other.
    """
    total = matched.height
    out = [
        S.Result(S.POOLED_SCOPE, "airops_events", float(ours.height), ours.height),
        S.Result(S.POOLED_SCOPE, "opdi_eligible", float(opdi.height), opdi.height),
        S.Result(S.POOLED_SCOPE, "matched", float(total), total, passed=total >= 1000),
        S.Result(
            S.POOLED_SCOPE,
            "unmatched_airops",
            float(res.unmatched_airops.height),
            res.unmatched_airops.height,
        ),
        S.Result(
            S.POOLED_SCOPE,
            "unmatched_opdi",
            float(res.unmatched_opdi.height),
            res.unmatched_opdi.height,
        ),
        S.Result(S.POOLED_SCOPE, "airports", float(n_airports), n_airports, passed=n_airports >= 3),
    ]

    overall = V.timing_metrics(matched)
    for column in (
        "median_dt_s",
        "median_abs_dt_s",
        "p90_abs_dt_s",
        "p95_abs_dt_s",
        "within_30s_pct",
    ):
        if column in overall.columns:
            out.append(S.Result(S.POOLED_SCOPE, column, float(overall[column][0]), total))

    per_airport = V.timing_metrics(matched, by="airport_icao")
    for row in per_airport.iter_rows(named=True):
        scope, n = str(row["airport_icao"]), int(row["n"])
        for column in ("median_dt_s", "p95_abs_dt_s", "within_30s_pct"):
            if row.get(column) is not None:
                out.append(S.Result(scope, column, float(row[column]), n))

    runway = V.runway_metrics(matched)
    for column in ("evaluated", "correct", "abstained", "accuracy_pct"):
        if column in runway.columns:
            out.append(
                S.Result(S.POOLED_SCOPE, f"runway_{column}", float(runway[column][0]), total)
            )

    # Per-airport runway agreement. Already computed and printed to the terminal
    # but never stored, so a screen could only show one pooled number for four
    # airports with visibly different coverage. Storing it invents nothing -- it
    # is the same measurement, kept.
    for row in V.runway_metrics(matched, by="airport_icao").iter_rows(named=True):
        scope = str(row["airport_icao"])
        evaluated = int(row.get("evaluated") or 0)
        for column in ("evaluated", "correct", "abstained", "accuracy_pct"):
            if row.get(column) is not None:
                out.append(S.Result(scope, f"runway_{column}", float(row[column]), evaluated))
    return out


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    pd_ = sub.add_parser("detect-events", help="legs -> touchdown events (idempotent)")
    pd_.add_argument("--day", required=True, help="YYYY-MM-DD")
    pd_.set_defaults(func=cmd_detect_events)

    pi = sub.add_parser("inspect-touchdown", help="explain one touchdown, with trace")
    pi.add_argument("--leg-id", required=True)
    pi.set_defaults(func=cmd_inspect_touchdown)

    pv = sub.add_parser("validate-day3", help="Tier A: compare touchdowns to OPDI")
    pv.add_argument("--day", required=True, help="YYYY-MM-DD")
    pv.add_argument("--flight-list", default="data/raw/opdi/flight_list_202206.parquet")
    pv.add_argument(
        "--flight-events", default="data/raw/opdi/flight_events_20220620_20220630.parquet"
    )
    pv.set_defaults(func=cmd_validate_day3)
