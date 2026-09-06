"""Airport identity: names, cities, countries, IATA codes.

Two sources, deliberately layered.

`config/airports.toml` is AUTHORITATIVE for *which* airports exist -- it is the
project's scope, frozen on day one, and the pipeline is built around exactly
those four. The OurAirports snapshot is authoritative for what they are CALLED,
because it carries the full name, the municipality, the ISO country and the
IATA code that the config never had.

Everything here is cached. The OurAirports airports file is ~12 MB and Polars
infers its schema by scanning the whole thing; doing that inside an HTTP handler
would put a full-file scan on every page load. The snapshot is content-hash
pinned and does not change under a running process, so a process-lifetime cache
is correct rather than merely convenient.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import polars as pl

from airops.reference.runways import FT_TO_M, airports_csv

CONFIG_PATH = Path("config/airports.toml")

# Base offset for regional-indicator symbols: 'A' -> U+1F1E6. Two of them spell
# a flag, so a country code renders as an emoji flag with no image asset and no
# network. Fonts that lack the glyph fall back to showing the two letters, which
# is a legible degradation rather than a broken image.
_REGIONAL_INDICATOR_A = 0x1F1E6


@dataclass(frozen=True)
class AirportMeta:
    """One airport's identity, as opposed to its geometry or its traffic."""

    icao: str
    name: str
    latitude: float
    longitude: float
    elevation_m: float
    municipality: str | None = None
    iso_country: str | None = None
    iata: str | None = None

    @property
    def flag(self) -> str | None:
        """The country's flag as regional-indicator characters, or None.

        Returns text, not an image: no asset to ship, no request to make, and it
        degrades to the two-letter code on fonts without the glyph.
        """
        code = (self.iso_country or "").strip().upper()
        if len(code) != 2 or not code.isalpha():
            return None
        return "".join(chr(_REGIONAL_INDICATOR_A + ord(c) - ord("A")) for c in code)


@lru_cache(maxsize=1)
def _config(config_path: str = str(CONFIG_PATH)) -> tuple[dict[str, object], ...]:
    """The `[[airports]]` table, cached. Scope lives here, not in a CSV."""
    return tuple(tomllib.loads(Path(config_path).read_text(encoding="utf-8"))["airports"])


@lru_cache(maxsize=1)
def _ourairports(csv_path: str | None = None) -> dict[str, dict[str, object]]:
    """Identity columns from the OurAirports snapshot, keyed by ICAO.

    Returns an empty mapping when the snapshot is absent rather than raising:
    the config already carries a usable name, so a missing reference file should
    degrade the UI's labelling, not break the API.
    """
    path = Path(csv_path) if csv_path else airports_csv()
    if not path.exists():
        return {}
    idents = [str(a["icao"]) for a in _config()]
    frame = pl.read_csv(path, infer_schema_length=None).filter(pl.col("ident").is_in(idents))
    return {str(r["ident"]): dict(r) for r in frame.iter_rows(named=True)}


@lru_cache(maxsize=1)
def airport_metadata() -> dict[str, AirportMeta]:
    """Identity for every configured airport, keyed by ICAO."""
    rich = _ourairports()
    out: dict[str, AirportMeta] = {}
    for entry in _config():
        icao = str(entry["icao"])
        extra = rich.get(icao, {})

        def _text(key: str, source: dict[str, object] = extra) -> str | None:
            value = source.get(key)
            text = str(value).strip() if value is not None else ""
            return text or None

        out[icao] = AirportMeta(
            icao=icao,
            # Prefer the fuller OurAirports name ("Amsterdam Airport Schiphol")
            # over the config's short label ("Amsterdam Schiphol"), falling back
            # to the config and finally to the code itself.
            name=_text("name") or str(entry.get("name") or icao),
            latitude=float(entry["lat"]),  # type: ignore[arg-type]
            longitude=float(entry["lon"]),  # type: ignore[arg-type]
            elevation_m=float(entry.get("elevation_m") or 0.0),  # type: ignore[arg-type]
            municipality=_text("municipality"),
            iso_country=_text("iso_country"),
            iata=_text("iata_code"),
        )
    return out


@lru_cache(maxsize=1)
def elevation_m(icao: str) -> float:
    """Field elevation in metres, from the snapshot where available."""
    row = _ourairports().get(icao, {})
    feet = row.get("elevation_ft")
    if feet is None:
        return airport_metadata()[icao].elevation_m
    return float(feet) * FT_TO_M  # type: ignore[arg-type]
