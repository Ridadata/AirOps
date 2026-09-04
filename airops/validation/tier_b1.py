"""Tier B1 -- day-matched arrival counts against EUROCONTROL published traffic.

This is the validation that turns `coverage_ratio` from a number the system
reports about itself into one an outside authority reports about it. Tier A
established that the touchdowns we detect are timed correctly; it said nothing
about the ones we never detected at all. Only a comparison against a complete
external count can do that, and EUROCONTROL publishes exactly that, daily, per
airport, for the same dates the corpus covers.

Why this comparison is strong where Tier B2 is preliminary: both sides are
daily, both cover the same airports, and both cover the SAME DATES. There is no
sampling mismatch to argue about and no methodology gap to characterise.

TWO OFFICIAL COLUMNS, NOT ONE. The published file carries arrivals from two
independent reporters: the Network Manager (`FLT_ARR_1`) and the Airport
Operator (`FLT_ARR_IFR_2`). They do not agree with each other. Picking whichever
flatters us would be indefensible, so both ratios are reported, and their spread
is the yardstick: it says how much two authoritative sources counting the same
runway on the same day differ, which is the only honest scale for judging how
close ours is.

WHAT THIS CANNOT PROVE. A ratio near 1.0 says we found about the right NUMBER of
arrivals. It says nothing about whether they were the right ones, or timed
correctly -- that is Tier A's job, and a system with perfect counts and badly
wrong touchdown times would pass this and fail that. The two are complementary
and neither substitutes for the other.

The reference counts IFR movements only. ADS-B sees VFR general aviation too, so
a ratio slightly ABOVE 1.0 is an expected direction of error rather than an
anomaly, and is not evidence of double-counting on its own.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import polars as pl

# Pre-registered in project_description.md 27.2, before any of these numbers
# existed. Not adjusted after seeing results, and not to be.
RATIO_LOW = 0.85
RATIO_HIGH = 1.05

TRAFFIC_XLSX = Path("data/raw/eurocontrol/Airport_Traffic.xlsx")
ANCHOR_PARQUET = Path("data/raw/eurocontrol/airport_traffic_anchors.parquet")

# Columns as published. The suffixes are EUROCONTROL's own and mean the
# reporting source, not a version: _1 is Network Manager, _2 is Airport Operator.
_COL_DATE, _COL_ICAO = 3, 4
_COL_DEP_NM, _COL_ARR_NM = 7, 8
_COL_DEP_APT, _COL_ARR_APT = 10, 11


def extract_anchor_traffic(
    airports: list[str],
    xlsx: Path = TRAFFIC_XLSX,
    out: Path = ANCHOR_PARQUET,
) -> int:
    """Stream the published workbook, keeping only the anchor airports.

    The DATA sheet is ~481 MB of XML holding every European airport since 2018,
    and streaming it takes about a minute. Everything we will ever need from it
    is four airports, so it is filtered once and cached as Parquet; the workbook
    itself is never read again by the pipeline.

    openpyxl's read-only mode is used deliberately: loading this workbook the
    ordinary way materialises the whole sheet.
    """
    import openpyxl  # local: only needed for this one-off extraction

    keep = set(airports)
    wb = openpyxl.load_workbook(xlsx, read_only=True, data_only=True)
    try:
        rows = wb["DATA"].iter_rows(values_only=True)
        next(rows)  # header
        kept = [
            {
                "flt_date": r[_COL_DATE],
                "apt_icao": r[_COL_ICAO],
                "arr_nm": r[_COL_ARR_NM],
                "arr_apt": r[_COL_ARR_APT],
                "dep_nm": r[_COL_DEP_NM],
                "dep_apt": r[_COL_DEP_APT],
            }
            for r in rows
            if r[_COL_ICAO] in keep
        ]
    finally:
        wb.close()

    out.parent.mkdir(parents=True, exist_ok=True)
    pl.DataFrame(kept).with_columns(pl.col("flt_date").cast(pl.Date)).write_parquet(out)
    return len(kept)


def load_reference(day: date, airports: list[str], path: Path = ANCHOR_PARQUET) -> pl.DataFrame:
    """Published arrival counts for one date."""
    return (
        pl.read_parquet(path)
        .filter((pl.col("flt_date") == day) & pl.col("apt_icao").is_in(airports))
        .select("apt_icao", "arr_nm", "arr_apt")
        .sort("apt_icao")
    )


def detection_ratios(ours: pl.DataFrame, reference: pl.DataFrame) -> pl.DataFrame:
    """Our detected arrivals against both published counts.

    `ours` is (airport_icao, detected). A full outer join is used on purpose: an
    airport we detected nothing at must appear as a zero rather than vanish from
    the table, which is exactly the failure this tier exists to catch.
    """
    joined = ours.join(
        reference.rename({"apt_icao": "airport_icao"}), on="airport_icao", how="full", coalesce=True
    ).with_columns(pl.col("detected").fill_null(0))

    return joined.with_columns(
        (pl.col("detected") / pl.col("arr_nm")).round(4).alias("ratio_nm"),
        (pl.col("detected") / pl.col("arr_apt")).round(4).alias("ratio_apt"),
        (pl.col("detected") - pl.col("arr_nm")).alias("diff_nm"),
    ).sort("airport_icao")


def source_disagreement(
    airports: list[str], year: int, path: Path = ANCHOR_PARQUET
) -> pl.DataFrame:
    """How far apart the two OFFICIAL sources are, over a full year.

    This is the context that makes our own deviation interpretable. Without it,
    "we are 2% below the published figure" sounds like an error; with it, the
    reader can see whether two authorities counting the same airport on the same
    day routinely differ by more than that.
    """
    df = (
        pl.read_parquet(path)
        .filter(pl.col("apt_icao").is_in(airports) & (pl.col("flt_date").dt.year() == year))
        .drop_nulls(["arr_nm", "arr_apt"])
        .with_columns(
            ((pl.col("arr_apt") - pl.col("arr_nm")) / pl.col("arr_nm") * 100).alias("pct")
        )
    )
    return (
        df.group_by("apt_icao")
        .agg(
            pl.len().alias("days"),
            pl.col("pct").median().round(2).alias("median_pct"),
            pl.col("pct").abs().median().round(2).alias("median_abs_pct"),
            pl.col("pct").abs().max().round(2).alias("max_abs_pct"),
        )
        .sort("apt_icao")
    )


def _median(df: pl.DataFrame, column: str) -> float:
    """Polars' median is typed as any scalar it could return; narrow it here so
    the call site stays readable and an empty frame yields 0.0 rather than None."""
    value = df[column].median() if df.height else None
    return round(float(value), 4) if isinstance(value, (int, float)) else 0.0


def gate(ratios: pl.DataFrame) -> dict[str, Any]:
    """Pre-registered acceptance: every airport's ratio inside [0.85, 1.05].

    Judged against the Network Manager column, chosen in advance as the primary
    because it is the network-wide reporter and so is consistent across all four
    airports. The Airport Operator ratio is reported alongside and is not the
    criterion -- naming the primary after seeing both would be choosing the
    answer.
    """
    inside = ratios.filter(
        pl.col("ratio_nm").is_between(RATIO_LOW, RATIO_HIGH, closed="both")
    ).height
    return {
        "airports": ratios.height,
        "inside_band": inside,
        "outside_band": ratios.height - inside,
        "median_ratio_nm": _median(ratios, "ratio_nm"),
        "band": (RATIO_LOW, RATIO_HIGH),
        "passed": inside == ratios.height and ratios.height > 0,
    }
