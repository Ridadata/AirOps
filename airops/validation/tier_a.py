"""Tier A: event-level validation of AirOps touchdowns against OPDI.

OPDI IS A JUDGE, NOT A FEATURE SOURCE. Nothing in this module is imported by
`airops.core` or by the detection pipeline; it runs strictly after inference.
The import-linter contract keeps that structural, not merely intentional.

WHAT OPDI CAN AND CANNOT ADJUDICATE
-----------------------------------
* **Touchdown timing** -- against `entry-runway`, the moment OPDI places the
  aircraft inside an OSM runway polygon. That is NEAR touchdown but not
  identical to it, so a systematic offset is expected and is reported as a
  signed bias rather than hidden inside an absolute error.

* **Physical runway** -- `info.osm_ref` is the OSM `ref` of the runway way,
  e.g. `"18R/36L"`. Measured: 1,814 of 1,917 labels contain "/", i.e. they name
  the STRIP, not the landing direction.

* **Runway direction -- NOT VALIDATABLE.** Because the label is the strip, an
  external check cannot tell 18R from 36L. Our directional prediction is
  reported, but it is honestly marked as having no external reference.

`info` also carries `osm_airport` and `osn_icao24`, so matching needs neither a
distance radius nor a join through the flight list.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

import polars as pl

# Two events are candidates for the same physical landing only within this
# window. 300 s is deliberately generous: it is wide enough that a genuine miss
# cannot hide as "just outside the window", so unmatched really means unmatched.
MATCH_WINDOW_S = 300.0


@dataclass
class MatchResult:
    matched: pl.DataFrame
    unmatched_airops: pl.DataFrame
    unmatched_opdi: pl.DataFrame
    stats: dict[str, object] = field(default_factory=dict)


def normalise_physical_ident(ref: str | None) -> str | None:
    """Canonical form of a physical runway label.

    OSM may write a strip either way round ("18R/36L" or "36L/18R"), and so may
    OurAirports. Sorting the two ends makes the comparison order-independent, so
    a correct answer is never scored wrong because two sources disagree about
    which end to write first.
    """
    if not ref or ref == "nan":
        return None
    parts = [p.strip() for p in ref.split("/") if p.strip()]
    if not parts:
        return None
    return "/".join(sorted(parts))


def load_opdi_touchdowns(
    day: date,
    airports: list[str],
    flight_events: Path,
    flight_list: Path,
) -> pl.DataFrame:
    """OPDI `entry-runway` events that represent arrivals at our airports.

    Airport comes from the event's own `info.osm_airport`, which is
    authoritative. An earlier approach filtered by distance from the airport
    reference point and needed an 8 km radius to avoid discarding most Schiphol
    Polderbaan arrivals; using the label removes the radius entirely.
    """
    fl = (
        pl.scan_parquet(flight_list)
        .filter(pl.col("ades").is_in(airports) & (pl.col("dof").dt.date() == pl.lit(day)))
        .select("id", "icao24", "ades", "flt_id")
        .collect()
    )
    ids = set(fl["id"].to_list())

    ev = (
        pl.scan_parquet(flight_events)
        .filter(pl.col("flight_id").is_in(ids) & (pl.col("type") == "entry-runway"))
        .select("flight_id", "event_time", "latitude", "longitude", "info")
        .collect()
    )

    parsed = []
    for r in ev.iter_rows(named=True):
        try:
            info = json.loads(r["info"])
        except (json.JSONDecodeError, TypeError):
            info = {}
        parsed.append(
            {
                "opdi_flight_id": r["flight_id"],
                "opdi_time": r["event_time"],
                "opdi_lat": r["latitude"],
                "opdi_lon": r["longitude"],
                "opdi_airport": info.get("osm_airport"),
                "opdi_runway_raw": info.get("osm_ref"),
                "opdi_icao24": (info.get("osn_icao24") or "").strip().lower() or None,
            }
        )
    df = pl.DataFrame(parsed) if parsed else pl.DataFrame(schema={"opdi_flight_id": pl.Int64})
    if df.is_empty():
        return df

    df = df.join(
        fl.select(pl.col("id").alias("opdi_flight_id"), pl.col("icao24").alias("fl_icao24")),
        on="opdi_flight_id",
        how="left",
    ).with_columns(
        # Prefer the event's own icao24; fall back to the flight list.
        opdi_icao24=pl.coalesce(pl.col("opdi_icao24"), pl.col("fl_icao24").str.to_lowercase()),
        opdi_runway=pl.col("opdi_runway_raw").map_elements(
            normalise_physical_ident, return_dtype=pl.Utf8
        ),
        # OPDI stores naive microsecond timestamps. Aviation event data is UTC
        # by convention and OPDI documents its milestones in UTC, so we label
        # them UTC explicitly rather than letting a naive/aware comparison fail
        # or, worse, silently succeed against a local-time assumption.
        opdi_time=pl.col("opdi_time").cast(pl.Datetime("ms")).dt.replace_time_zone("UTC"),
    )
    return df.filter(pl.col("opdi_airport").is_in(airports)).drop("fl_icao24")


def match_events(
    airops: pl.DataFrame,
    opdi: pl.DataFrame,
    window_s: float = MATCH_WINDOW_S,
) -> MatchResult:
    """One-to-one matching of AirOps touchdowns to OPDI entry-runway events.

    Key: `(icao24, airport)` plus temporal proximity. Neither identifier alone
    is a flight identity -- one airframe lands several times a day, and callsign
    is not unique either -- so the pair localises the candidate set and time
    resolves within it.

    Strategy: build every candidate pair inside the window, sort by |dt|, and
    greedily accept, marking BOTH sides used. That makes the result one-to-one
    by construction, so an airframe with two landings an hour apart cannot have
    both matched to the same OPDI event, nor one AirOps event claim two.

    Greedy-by-|dt| is not provably optimal in the assignment sense, but with a
    300 s window and landings spaced by many minutes the candidate sets are
    almost always singletons; the number of contested pairs is reported so the
    assumption is checkable rather than assumed.
    """
    if airops.is_empty() or opdi.is_empty():
        return MatchResult(
            pl.DataFrame(), airops, opdi, {"note": "one side empty", "contested_pairs": 0}
        )

    a = airops.with_row_index("a_idx")
    o = opdi.with_row_index("o_idx")

    pairs = (
        a.join(
            o,
            left_on=["icao24", "airport_icao"],
            right_on=["opdi_icao24", "opdi_airport"],
            how="inner",
        )
        .with_columns(
            dt_s=(pl.col("event_time") - pl.col("opdi_time")).dt.total_milliseconds() / 1000.0
        )
        .filter(pl.col("dt_s").abs() <= window_s)
        .with_columns(abs_dt=pl.col("dt_s").abs())
        .sort("abs_dt")
    )

    used_a: set[int] = set()
    used_o: set[int] = set()
    keep: list[int] = []
    contested = 0
    for i, row in enumerate(pairs.iter_rows(named=True)):
        if row["a_idx"] in used_a or row["o_idx"] in used_o:
            contested += 1
            continue
        used_a.add(row["a_idx"])
        used_o.add(row["o_idx"])
        keep.append(i)

    matched = pairs[keep] if keep else pl.DataFrame(schema=pairs.schema)
    unmatched_a = a.filter(~pl.col("a_idx").is_in(list(used_a)))
    unmatched_o = o.filter(~pl.col("o_idx").is_in(list(used_o)))

    return MatchResult(
        matched=matched,
        unmatched_airops=unmatched_a,
        unmatched_opdi=unmatched_o,
        stats={
            "candidate_pairs": pairs.height,
            "contested_pairs": contested,
            "window_s": window_s,
        },
    )


def timing_metrics(matched: pl.DataFrame, by: str | None = None) -> pl.DataFrame:
    """Signed-error distribution. Signed, not absolute, because a systematic
    offset between our touchdown and OPDI's runway entry is expected and is
    information -- collapsing it into |dt| would hide it."""
    aggs = [
        pl.len().alias("n"),
        pl.col("dt_s").median().round(1).alias("median_dt_s"),
        pl.col("dt_s").abs().median().round(1).alias("median_abs_dt_s"),
        pl.col("dt_s").abs().quantile(0.90).round(1).alias("p90_abs_dt_s"),
        pl.col("dt_s").abs().quantile(0.95).round(1).alias("p95_abs_dt_s"),
        pl.col("dt_s").abs().max().round(1).alias("max_abs_dt_s"),
        (100 * (pl.col("dt_s").abs() <= 30).mean()).round(1).alias("within_30s_pct"),
        (100 * (pl.col("dt_s").abs() <= 60).mean()).round(1).alias("within_60s_pct"),
    ]
    return matched.group_by(by).agg(aggs).sort(by) if by else matched.select([a for a in aggs])


def runway_metrics(matched: pl.DataFrame, by: str | None = None) -> pl.DataFrame:
    """Physical-runway accuracy on matched events with a usable OPDI label.

    Only the PHYSICAL strip is scored. OPDI's label names both ends of the
    runway, so it cannot adjudicate direction -- see the module docstring.
    """
    scored = matched.filter(pl.col("opdi_runway").is_not_null()).with_columns(
        ours=pl.col("runway_physical").map_elements(normalise_physical_ident, return_dtype=pl.Utf8)
    )
    scored = scored.with_columns(
        correct=(pl.col("ours").is_not_null() & (pl.col("ours") == pl.col("opdi_runway"))),
        abstained=pl.col("ours").is_null(),
    )
    aggs = [
        pl.len().alias("evaluated"),
        pl.col("correct").sum().alias("correct"),
        pl.col("abstained").sum().alias("abstained"),
        (100 * pl.col("correct").mean()).round(1).alias("accuracy_pct"),
        (100 * (pl.col("correct").sum() / (pl.len() - pl.col("abstained").sum()).clip(1)))
        .round(1)
        .alias("accuracy_excl_abstain_pct"),
    ]
    return scored.group_by(by).agg(aggs).sort(by) if by else scored.select(aggs)


def runway_confusion(matched: pl.DataFrame, top: int = 12) -> pl.DataFrame:
    """Where the runway assignment disagrees, and with what."""
    scored = matched.filter(pl.col("opdi_runway").is_not_null()).with_columns(
        ours=pl.col("runway_physical").map_elements(normalise_physical_ident, return_dtype=pl.Utf8)
    )
    wrong = scored.filter(pl.col("ours").is_not_null() & (pl.col("ours") != pl.col("opdi_runway")))
    return (
        wrong.group_by(["airport_icao", "ours", "opdi_runway"])
        .agg(pl.len().alias("n"))
        .sort("n", descending=True)
        .head(top)
    )


def within(t: datetime, other: datetime, seconds: float) -> bool:
    return abs((t - other).total_seconds()) <= seconds


__all__ = [
    "MATCH_WINDOW_S",
    "MatchResult",
    "load_opdi_touchdowns",
    "match_events",
    "normalise_physical_ident",
    "runway_confusion",
    "runway_metrics",
    "timedelta",
    "timing_metrics",
]
