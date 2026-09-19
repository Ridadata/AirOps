"""Deterministic replay of one airport-day.

`--speed max` is the ONLY speed, and that is a decision rather than an omission
(execution plan §10, cut list item 8). Paced 1x/10x/60x replay demonstrates
nothing this does not: it makes a reviewer wait to watch numbers that were
already computed. What replay has to prove is that reprocessing a day yields the
same day, and pacing is orthogonal to that.

So the flag exists, takes one value, and refuses the others with the reason.
A `--speed 60` that silently ran at max would be worse than not having the flag.

**ClickHouse is the source of truth.** Replay reads the materialised timeline;
it does not recompute it in Python. A second implementation of the interval
aggregation would be a second thing to keep correct, and the first divergence
between them would be discovered by whoever trusted the wrong one. Determinism
here is therefore a property of the query and the rendering, and it is asserted
by running the whole thing twice and comparing bytes.

Output is labelled REPLAY OF REAL HISTORICAL DATA on every invocation. The
corpus is 2022; a reader who takes it for live operations misreads every number.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import date

import polars as pl

from airops.reference.airports import airport_metadata
from airops.storage import clickhouse as ch

# The one accepted speed. Named so the error message and the parser cannot
# disagree about what is allowed.
SPEED_MAX = "max"

BANNER = "REPLAY OF REAL HISTORICAL DATA"

# Ordered explicitly rather than `SELECT *`: the checksum below is only stable
# if the column set and its order are, and a column added to the mart would
# otherwise silently change every previously reported digest.
COLUMNS = [
    "toDateTime64(interval_start, 0, 'UTC') AS interval_start",
    "arrivals_landed",
    "n_asma_samples",
    "asma_coverage",
    "median_transit_s",
    "mean_additional_asma_s",
    "p90_additional_asma_s",
    "n_fallback_reference",
    "metar_matched",
    "visibility_m",
    "ceiling_ft",
    "wind_dir_deg",
    "wind_speed_kt",
    "is_cavok",
    "qnh_hpa",
    "metar_age_s",
]


def load_timeline(client: object, icao: str, day: date) -> pl.DataFrame:
    """The operator's 15-minute timeline for one airport-day.

    Ordered by interval so the result does not depend on how ClickHouse chose to
    return parts. Without this the checksum is a coin flip across runs.
    """
    sql = (
        f"SELECT {', '.join(COLUMNS)} FROM airport_interval_15m "
        "WHERE airport_icao = %(icao)s AND toDate(interval_start) = %(day)s "
        "ORDER BY interval_start"
    )
    frame = pl.from_arrow(client.query_arrow(sql, {"icao": icao, "day": day}))  # type: ignore[attr-defined]
    assert isinstance(frame, pl.DataFrame)
    return frame


def checksum(frame: pl.DataFrame) -> str:
    """A digest of the timeline that is stable across runs and processes.

    Built from an explicit JSON rendering rather than hashing Arrow buffers:
    buffer layout is an implementation detail of the library version, so an
    upgrade would change the digest without the data changing. What is being
    fingerprinted is the VALUES, and a null must hash differently from a zero
    or the digest cannot detect the one bug this project cares most about.
    """
    payload = json.dumps(
        frame.to_dicts(), sort_keys=True, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def render(frame: pl.DataFrame, icao: str, day: date, name: str | None) -> str:
    """The human-readable timeline. Returned rather than printed so the test can
    compare two replays byte for byte, which is the determinism claim."""
    lines = [
        f"=== {BANNER} ===",
        f"{icao}" + (f" -- {name}" if name else ""),
        f"{day}  |  reconstructed from archived OpenSky ADS-B observations",
        "Not live. Not operational. Speed: max (no pacing -- see module docstring).",
        "",
    ]

    if frame.height == 0:
        # An empty timeline is a real answer and must not look like a failure.
        # It means no arrivals were detected for this airport-day, which for an
        # airport outside the corpus is exactly correct.
        lines += [
            "No intervals stored for this airport-day.",
            "",
            "That is a statement about the corpus, not an error: the pipeline",
            "stores intervals only where arrivals were detected.",
            f"intervals=0  checksum={checksum(frame)}",
        ]
        return "\n".join(lines)

    totals = frame.select(
        pl.col("arrivals_landed").sum().alias("arrivals"),
        pl.col("n_asma_samples").sum().alias("samples"),
    ).row(0, named=True)
    arrivals, samples = totals["arrivals"], totals["samples"]

    lines += [
        f"intervals with traffic  {frame.height}",
        f"arrivals detected       {arrivals:,}",
        # Coverage is recomputed from the totals rather than averaged over
        # intervals: a mean of per-interval ratios weights a quiet interval the
        # same as a busy one and is not the coverage of the day.
        f"asma coverage           {samples:,} of {arrivals:,}"
        + (f"  ({samples / arrivals:.1%})" if arrivals else "  (no arrivals)"),
        "",
        *timeline_table(frame),
        "",
        f"checksum  {checksum(frame)}",
        "",
        "Re-run to reproduce: an identical checksum is the determinism claim.",
        "",
        "'-' means NOT MEASURED, never zero: an interval with no METAR match",
        "and one reporting calm wind are different facts.",
    ]
    return "\n".join(lines)


# (header, width, key, formatter). One table definition, so the header row and
# the body cannot drift apart.
_TABLE: list[tuple[str, int, str, str]] = [
    ("TIME", 5, "interval_start", "time"),
    ("ARR", 4, "arrivals_landed", "int"),
    ("ASMA", 5, "n_asma_samples", "int"),
    ("COV", 5, "asma_coverage", "pct"),
    ("MED_TR", 7, "median_transit_s", "one"),
    ("ADD_MEAN", 9, "mean_additional_asma_s", "one"),
    ("ADD_P90", 8, "p90_additional_asma_s", "one"),
    ("FB", 3, "n_fallback_reference", "int"),
    ("VIS_M", 7, "visibility_m", "int"),
    ("WIND", 10, "wind_speed_kt", "wind"),
    ("QNH", 7, "qnh_hpa", "one"),
    ("MET_AGE", 8, "metar_age_s", "int"),
]

# Absence gets its own glyph. The whole point is that it can never be mistaken
# for a measured zero.
ABSENT = "-"


def _cell(kind: str, value: object, row: dict[str, object]) -> str:
    """Render one cell. A null is ABSENT before anything else is considered."""
    if value is None:
        return ABSENT
    if kind == "time":
        return str(value)[11:16]
    if kind == "pct":
        return f"{float(value):.0%}"  # type: ignore[arg-type]
    if kind == "one":
        return f"{float(value):.1f}"  # type: ignore[arg-type]
    if kind == "wind":
        direction = row.get("wind_dir_deg")
        speed = int(value)  # type: ignore[call-overload]
        # Direction and speed are separately nullable: calm wind is reported
        # with no direction, so a missing bearing is not a missing wind.
        if direction is None:
            return f"{speed}kt"
        return f"{float(direction):03.0f}/{speed}kt"  # type: ignore[arg-type]
    return f"{int(value):,}"  # type: ignore[call-overload]


def timeline_table(frame: pl.DataFrame) -> list[str]:
    """Every row and every column, aligned. No truncation: this is the evidence."""
    header = " ".join(h.rjust(w) for h, w, _, _ in _TABLE)
    rows = [header, "-" * len(header)]
    for row in frame.to_dicts():
        rows.append(" ".join(_cell(kind, row.get(key), row).rjust(w) for _, w, key, kind in _TABLE))
    return rows


def cmd_replay(args: argparse.Namespace) -> int:
    if args.speed != SPEED_MAX:
        print(
            f"--speed {args.speed!r} is not available. The only speed is "
            f"{SPEED_MAX!r}.\n"
            "Paced replay was cut deliberately: it makes a reviewer wait to "
            "watch numbers that were already computed, and proves nothing about "
            "determinism, which is what replay is for."
        )
        return 2

    day = date.fromisoformat(args.day)
    icao = args.airport.upper()

    metadata = airport_metadata()
    if icao not in metadata:
        known = ", ".join(sorted(metadata))
        print(f"unknown airport {icao!r}. Configured airports: {known}")
        return 1

    client = ch.connect()
    frame = load_timeline(client, icao, day)
    print(render(frame, icao, day, metadata[icao].name))
    return 0


def register(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = sub.add_parser("replay", help="deterministic replay of one airport-day")
    parser.add_argument("--airport", required=True, help="ICAO, e.g. EHAM")
    parser.add_argument("--day", required=True, help="YYYY-MM-DD")
    parser.add_argument(
        "--speed",
        default=SPEED_MAX,
        help="only 'max' is available; paced replay was cut deliberately",
    )
    parser.set_defaults(func=cmd_replay)
