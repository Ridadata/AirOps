"""Reconstruction stage: observations -> flight legs.

This module is the seam between pure algorithms (`airops.core`, which knows
nothing about databases) and storage. It reads, calls core, and writes. All the
reasoning lives in core; all the I/O lives here.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path

import polars as pl

from airops.core import identity, trajectory

METHOD_VERSION = "reconstruct-v1"

# Columns core needs. Selecting explicitly (rather than SELECT *) keeps the read
# small and makes it obvious what the algorithms actually depend on.
OBS_COLUMNS = [
    "icao24",
    "callsign",
    "event_time",
    "latitude",
    "longitude",
    "baro_altitude_m",
    "geo_altitude_m",
    "on_ground",
    "velocity_ms",
    "true_track_deg",
    "vertical_rate_ms",
]


@dataclass(frozen=True)
class ReconstructResult:
    observations_in: int
    observations_clean: int
    duplicates_removed: int
    rejected: dict[str, int]
    legs_total: int
    legs_usable: int
    legs_with_ades: int


def load_airports(
    config_path: Path = Path("config/airports.toml"),
) -> list[tuple[str, float, float]]:
    cfg = tomllib.loads(config_path.read_text())
    return [(a["icao"], a["lat"], a["lon"]) for a in cfg["airports"]]


def reconstruct_day(
    observations: pl.DataFrame,
    airports: list[tuple[str, float, float]],
    cfg: identity.SessionConfig | None = None,
) -> tuple[pl.DataFrame, ReconstructResult]:
    """Pure orchestration of the core steps. Takes a frame, returns a frame."""
    cfg = cfg or identity.SessionConfig()
    rows_in = observations.height

    clean, clean_stats = trajectory.clean(observations)
    sessionised = identity.assign_sessions(clean, cfg)
    legs = identity.summarise_legs(sessionised, cfg)
    legs = identity.associate_airport(legs, airports)

    result = ReconstructResult(
        observations_in=rows_in,
        observations_clean=clean_stats.rows_out,
        duplicates_removed=clean_stats.duplicates_removed,
        rejected=clean_stats.rejected,
        legs_total=legs.height,
        legs_usable=int(legs["is_usable"].sum()),
        legs_with_ades=int(legs["ades_icao"].is_not_null().sum()),
    )
    return legs, result


def to_storage_frame(legs: pl.DataFrame, processed_at: datetime) -> pl.DataFrame:
    """Shape the leg frame for the `flight_leg` table.

    `ades_icao` / `adep_icao` become EMPTY STRING rather than NULL: they are in
    the table's sorting key and ClickHouse forbids Nullable there. See the
    migration for why that is the right trade rather than allow_nullable_key.
    """
    return legs.select(
        pl.col("leg_id"),
        pl.col("icao24"),
        pl.col("callsign_mode"),
        pl.col("callsigns").fill_null([]),
        pl.col("first_seen"),
        pl.col("last_seen"),
        pl.col("duration_s"),
        pl.col("n_observations").cast(pl.UInt32),
        pl.col("max_gap_s"),
        pl.col("median_dt_s"),
        pl.col("coverage_ratio"),
        pl.col("is_usable"),
        pl.col("first_lat"),
        pl.col("first_lon"),
        pl.col("last_lat"),
        pl.col("last_lon"),
        pl.col("distance_m"),
        pl.col("max_baro_altitude_m"),
        pl.col("min_baro_altitude_m"),
        pl.col("n_on_ground").cast(pl.UInt32),
        pl.col("adep_icao").fill_null(""),
        pl.col("adep_distance_m"),
        pl.col("ades_icao").fill_null(""),
        pl.col("ades_distance_m"),
        pl.lit(METHOD_VERSION).alias("method_version"),
        pl.lit(processed_at).cast(pl.Datetime("ms", "UTC")).alias("processed_at"),
    )


def day_bounds(day: date) -> tuple[datetime, datetime]:
    return datetime.combine(day, dtime.min), datetime.combine(day + timedelta(days=1), dtime.min)
