"""Load OurAirports runway geometry into the core `Runway` model.

Reference-data loading, so it lives outside `airops.core` -- core takes
`Runway` objects and never reads a file.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

import polars as pl

from airops.core.runway import Runway

# Overridable so tests can point at a small committed fixture instead of the
# 16 MB snapshot, which is gitignored and therefore absent in CI. Resolved at
# CALL time: a default bound at import time cannot be redirected.
REFERENCE_DIR_ENV = "AIROPS_REFERENCE_DIR"
DEFAULT_REFERENCE_DIR = Path("data/raw/ourairports")


def reference_dir() -> Path:
    return Path(os.environ.get(REFERENCE_DIR_ENV) or DEFAULT_REFERENCE_DIR)


def runways_csv() -> Path:
    return reference_dir() / "runways.csv"


def airports_csv() -> Path:
    return reference_dir() / "airports.csv"


FT_TO_M = 0.3048


def load_runways(airports: list[str], csv_path: Path | None = None) -> dict[str, list[Runway]]:
    """Runways for the given airports, keyed by ICAO.

    Runways missing either threshold coordinate are skipped: without both ends
    there is no centreline segment, and guessing one from heading and length
    would invent geometry. All 14 runways at our four airports have complete
    thresholds, so nothing is currently lost -- the guard is for the day that
    changes.
    """
    df = pl.read_csv(csv_path or runways_csv(), infer_schema_length=None)
    df = df.filter(
        pl.col("airport_ident").is_in(airports)
        & pl.col("le_latitude_deg").is_not_null()
        & pl.col("le_longitude_deg").is_not_null()
        & pl.col("he_latitude_deg").is_not_null()
        & pl.col("he_longitude_deg").is_not_null()
        & (pl.col("closed") == 0)
    )

    out: dict[str, list[Runway]] = {a: [] for a in airports}
    for r in df.iter_rows(named=True):
        le_hdg = r["le_heading_degT"]
        he_hdg = r["he_heading_degT"]
        # Derive a missing heading from its reciprocal rather than dropping the
        # runway: the two ends of a strip are always 180 deg apart.
        if le_hdg is None and he_hdg is not None:
            le_hdg = (he_hdg + 180.0) % 360.0
        if he_hdg is None and le_hdg is not None:
            he_hdg = (le_hdg + 180.0) % 360.0
        if le_hdg is None or he_hdg is None:
            continue

        length_ft = r["length_ft"]
        out[r["airport_ident"]].append(
            Runway(
                airport_icao=r["airport_ident"],
                le_ident=str(r["le_ident"]),
                he_ident=str(r["he_ident"]),
                le_lat=float(r["le_latitude_deg"]),
                le_lon=float(r["le_longitude_deg"]),
                he_lat=float(r["he_latitude_deg"]),
                he_lon=float(r["he_longitude_deg"]),
                le_heading_deg=float(le_hdg),
                he_heading_deg=float(he_hdg),
                length_m=float(length_ft) * FT_TO_M if length_ft is not None else 0.0,
            )
        )
    return out


def load_airport_positions(
    airports: list[str], csv_path: Path | None = None
) -> dict[str, tuple[float, float, float]]:
    """(lat, lon, elevation_m) per airport reference point.

    Retained for diagnostics and reporting. It is deliberately NOT used to
    decide which airport a landing belongs to -- see
    `core.runway.airport_of_nearest_runway`.
    """
    df = pl.read_csv(csv_path or airports_csv(), infer_schema_length=None).filter(
        pl.col("ident").is_in(airports)
    )
    out: dict[str, tuple[float, float, float]] = {}
    for r in df.iter_rows(named=True):
        elev_ft = r["elevation_ft"]
        out[r["ident"]] = (
            float(r["latitude_deg"]),
            float(r["longitude_deg"]),
            float(elev_ft) * FT_TO_M if elev_ft is not None else 0.0,
        )
    return out


def configured_airports(config_path: Path = Path("config/airports.toml")) -> list[str]:
    return [a["icao"] for a in tomllib.loads(config_path.read_text())["airports"]]
