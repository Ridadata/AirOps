"""OPDI census -- measure the eligible validation population BEFORE Day 3.

This exists to answer one question with real numbers: how many OPDI events can
our detections actually be compared against? The Day-3 sample target is derived
from this, and it is fixed before any detection results are seen.

Two findings from Day 1 shape this module, and both contradict the plan:

1. OPDI v002 has NO 40 NM crossing event. Its `*-xing-fl*` events are FLIGHT
   LEVEL crossings (FL50/70/100/245), i.e. altitude, not distance. So ASMA entry
   cannot be validated against OPDI at all -- see the census report.

2. The `landing` event is rare: 134 for 1,407 arrivals (9.5%) on the sample day.
   `entry-runway` restricted to the vicinity of the destination airport is the
   usable touchdown reference (91% coverage), and it additionally carries the
   runway identifier in its `info` JSON.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import polars as pl

# Radius around the destination airport within which an `entry-runway` event is
# taken to be the arrival touchdown.
#
# 8 km, not 5 km: at EHAM the Polderbaan (18R/36L) -- the most-used arrival
# runway -- lies ~6.5 km from the airport reference point, so a 5 km radius
# silently drops 61% of Schiphol arrivals. Coverage jumps 35% -> 96% at 8 km and
# is then flat out to 20 km, so the choice is not delicately tuned.
RUNWAY_VICINITY_M = 8_000

TOUCHDOWN_EVENT = "entry-runway"
LIFTOFF_EVENT = "take-off"


@dataclass(frozen=True)
class CensusConfig:
    airports: list[str]
    airport_pos: dict[str, tuple[float, float]]
    flight_list: Path
    flight_events: Path


def load_config(
    config_path: Path = Path("config/airports.toml"),
) -> tuple[list[str], dict[str, tuple[float, float]]]:
    cfg = tomllib.loads(config_path.read_text())
    icaos = [a["icao"] for a in cfg["airports"]]
    pos = {a["icao"]: (a["lat"], a["lon"]) for a in cfg["airports"]}
    return icaos, pos


def _haversine_m(lat_col: str, lon_col: str, lat0: pl.Expr, lon0: pl.Expr) -> pl.Expr:
    """Great-circle distance in metres, as a Polars expression.

    Spherical earth (R=6371 km). At these distances the ellipsoidal error is
    well under our position uncertainty; see spec 31.3.
    """
    lat1, lon1 = pl.col(lat_col).radians(), pl.col(lon_col).radians()
    la0, lo0 = lat0.radians(), lon0.radians()
    h = ((lat1 - la0) / 2).sin() ** 2 + la0.cos() * lat1.cos() * (((lon1 - lo0) / 2).sin() ** 2)
    return 6_371_000.0 * 2 * pl.arctan2(h.sqrt(), (1 - h).sqrt())


def census(
    day: date,
    flight_list: Path,
    flight_events: Path,
    airports: list[str],
    airport_pos: dict[str, tuple[float, float]],
    observed_icao24: set[str] | None = None,
) -> tuple[pl.DataFrame, dict[str, int]]:
    """Return (per-airport census table, event-type totals for the day)."""
    fl = pl.scan_parquet(flight_list)
    ev = pl.scan_parquet(flight_events)

    arrivals = (
        fl.filter((pl.col("ades").is_in(airports)) & (pl.col("dof").dt.date() == pl.lit(day)))
        .select("id", "icao24", "ades", "typecode", "icao_aircraft_class")
        .collect()
    )
    flight_ids = set(arrivals["id"].to_list())

    events = (
        ev.filter(pl.col("flight_id").is_in(flight_ids))
        .select("flight_id", "type", "event_time", "latitude", "longitude", "info")
        .collect()
        .join(
            arrivals.select("id", "icao24", "ades"), left_on="flight_id", right_on="id", how="left"
        )
    )

    lat0 = pl.col("ades").replace_strict({k: v[0] for k, v in airport_pos.items()}, default=None)
    lon0 = pl.col("ades").replace_strict({k: v[1] for k, v in airport_pos.items()}, default=None)
    events = events.with_columns(_haversine_m("latitude", "longitude", lat0, lon0).alias("dist_m"))

    type_totals = {
        r[0]: r[1] for r in events.group_by("type").agg(pl.len()).sort("type").iter_rows()
    }

    touchdowns = events.filter(
        (pl.col("type") == TOUCHDOWN_EVENT) & (pl.col("dist_m") <= RUNWAY_VICINITY_M)
    )

    per_airport = arrivals.group_by("ades").agg(
        pl.len().alias("opdi_arrivals"),
        pl.col("icao24").n_unique().alias("unique_icao24"),
    )
    td = touchdowns.group_by("ades").agg(
        pl.col("flight_id").n_unique().alias("eligible_touchdowns"),
        pl.col("info").str.extract(r'"osm_ref":"([^"]+)"').n_unique().alias("distinct_runways"),
    )
    out = per_airport.join(td, on="ades", how="left").with_columns(
        pl.col("eligible_touchdowns").fill_null(0),
        pl.col("distinct_runways").fill_null(0),
        pl.lit(str(day)).alias("date"),
        pl.lit(0).alias("asma_crossings"),  # OPDI v002 has none -- see module docstring
    )

    if observed_icao24 is not None:
        overlap = (
            arrivals.with_columns(pl.col("icao24").str.to_lowercase())
            .filter(pl.col("icao24").is_in(list(observed_icao24)))
            .group_by("ades")
            .agg(pl.col("icao24").n_unique().alias("icao24_overlap_with_corpus"))
        )
        out = out.join(overlap, on="ades", how="left").with_columns(
            pl.col("icao24_overlap_with_corpus").fill_null(0)
        )

    out = out.with_columns(
        (100 * pl.col("eligible_touchdowns") / pl.col("opdi_arrivals"))
        .round(1)
        .alias("coverage_pct")
    ).sort("ades")
    return out, type_totals
