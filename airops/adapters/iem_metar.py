"""Historical METAR from the Iowa Environmental Mesonet ASOS archive.

aviationweather.gov keeps 30 days. The corpus is 2022, so the live source cannot
supply its weather and this archive does. It is free, keyless and worldwide, and
it serves the RAW METAR text -- which is what makes it interchangeable with the
live feed rather than a second format to decode (see `airops.core.metar`).

Rate limiting here is by IP and not published as a number, so the polite path is
the only sensible one: one request per station per day range, cached to disk, and
never re-fetched for a day already held. Four airports over a handful of corpus
days is a few dozen requests in total.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import polars as pl

from airops.adapters.tls import default_ssl_context
from airops.core.metar import MetarObservation, parse_metar

BASE_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
CACHE_DIR = Path("data/raw/iem_metar")

# Identify the client. The service asks politely rather than enforcing it, which
# is exactly why it should be honoured.
USER_AGENT = "AirOps/0.1 (open-data aviation research; non-commercial)"


@dataclass(frozen=True)
class FetchStats:
    station: str
    day: date
    reports: int
    from_cache: bool


def _cache_path(station: str, day: date, cache_dir: Path = CACHE_DIR) -> Path:
    """The single definition of where a cached day lives."""
    return cache_dir / f"{station}_{day.isoformat()}.csv"


def fetch_day(
    station: str,
    day: date,
    cache_dir: Path = CACHE_DIR,
    timeout_s: float = 90.0,
) -> FetchStats:
    """Raw METAR for one station and one UTC day, cached verbatim.

    The response is stored exactly as received. Storing the raw text rather than
    a parsed form means a parser fix can be re-applied to history without going
    back to the network -- the same reason the state-vector archive keeps the
    bytes it was sent.
    """
    path = _cache_path(station, day, cache_dir)
    if path.exists() and path.stat().st_size > 0:
        return FetchStats(station, day, _count_rows(path), from_cache=True)

    end = day + timedelta(days=1)
    params: dict[str, str | list[str]] = {
        "station": station,
        "data": "metar",
        "year1": str(day.year),
        "month1": str(day.month),
        "day1": str(day.day),
        "year2": str(end.year),
        "month2": str(end.month),
        "day2": str(end.day),
        "tz": "UTC",
        "format": "onlycomma",
        "latlon": "no",
        "direct": "no",
        # 3 = routine METAR, 4 = SPECI. SPECI is issued when conditions change
        # significantly between routine reports, which is precisely the weather
        # a degraded arrival period would occur in -- excluding it would drop
        # the observations that matter most.
        "report_type": ["3", "4"],
    }
    with httpx.Client(
        timeout=timeout_s,
        headers={"User-Agent": USER_AGENT},
        verify=default_ssl_context(),
    ) as client:
        response = client.get(BASE_URL, params=params)
        response.raise_for_status()
        body = response.text

    cache_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return FetchStats(station, day, _count_rows(path), from_cache=False)


def _count_rows(path: Path) -> int:
    with path.open(encoding="utf-8") as fh:
        return max(0, sum(1 for _ in fh) - 1)


def load_observations(
    stations: list[str], day: date, cache_dir: Path = CACHE_DIR
) -> list[MetarObservation]:
    """Decode every cached report for one day.

    Rows the archive marks with a missing report are skipped rather than
    decoded into a row of nulls: an absent observation and an observation of
    nothing are different, and only the first is true here.
    """
    out: list[MetarObservation] = []
    for station in stations:
        path = _cache_path(station, day, cache_dir)
        if not path.exists():
            continue
        frame = pl.read_csv(path, columns=["station", "valid", "metar"], try_parse_dates=False)
        for row in frame.iter_rows(named=True):
            raw = (row["metar"] or "").strip()
            if not raw or raw == "M":
                continue
            observed = datetime.strptime(row["valid"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            out.append(parse_metar(raw, row["station"], observed))
    return sorted(out, key=lambda o: (o.observed_at, o.station))


def to_frame(observations: list[MetarObservation]) -> pl.DataFrame:
    """Decoded reports as a frame, ready to join onto airport intervals."""
    if not observations:
        return pl.DataFrame(
            schema={
                "station": pl.String,
                "observed_at": pl.Datetime("us", "UTC"),
                "qnh_hpa": pl.Float64,
                "wind_dir_deg": pl.Int64,
                "wind_speed_kt": pl.Int64,
                "wind_gust_kt": pl.Int64,
                "visibility_m": pl.Int64,
                "ceiling_ft": pl.Int64,
                "is_cavok": pl.Boolean,
                "significant_wx": pl.String,
            }
        )
    return pl.DataFrame(
        [
            {
                "station": o.station,
                "observed_at": o.observed_at,
                "qnh_hpa": o.qnh_hpa,
                "wind_dir_deg": o.wind_dir_deg,
                "wind_speed_kt": o.wind_speed_kt,
                "wind_gust_kt": o.wind_gust_kt,
                "visibility_m": o.visibility_m,
                "ceiling_ft": o.ceiling_ft,
                "is_cavok": o.is_cavok,
                "significant_wx": o.significant_wx,
            }
            for o in observations
        ]
    )
