"""ASMA transit, reference calibration and additional time.

The I/O seam. All judgement lives in `airops.core.asma` (transit validity) and
`airops.core.calibration` (the reference); this module pairs stored events,
calls those, and shapes the result for storage.

Events are read back from `flight_event` rather than recomputed. The entry and
the touchdown were produced in one pass by one detector, so pairing them here is
a join on leg_id -- and reading what was actually stored means the transit is
computed from the same rows a reviewer can query, not from a parallel in-memory
version that might differ.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import polars as pl

from airops.core.asma import (
    MAX_PLAUSIBLE_TRANSIT_S,
    MIN_PLAUSIBLE_TRANSIT_S,
    AsmaConfig,
)
from airops.core.calibration import apply_reference, calibrate

METHOD_VERSION = "asma-transit-v1"

# Sector sentinel for corpus rows whose grouping has no sector. Real sectors are
# 0-7, so 255 cannot collide with a genuine value.
NO_SECTOR = 255


@dataclass(frozen=True)
class TransitStats:
    touchdowns: int
    with_entry: int
    usable: int
    by_status: dict[str, int]


def pair_events(events: pl.DataFrame, cfg: AsmaConfig | None = None) -> pl.DataFrame:
    """Pair each touchdown with its ASMA entry and compute the transit.

    EVERY touchdown produces a row, including those with no entry and those
    whose transit is rejected. The eligible population is then the row count and
    the exclusions are a GROUP BY, rather than a shortfall between two numbers
    that a reader has to notice and account for themselves.

    The validity rules are vectorised here rather than looped through
    `core.asma.transit_for`, which is a deliberate duplication of ONE expression
    and is pinned by a test asserting the two agree on the same inputs. The
    alternative -- a Python call per arrival -- would rebuild the same booleans
    a thousand times to no benefit.
    """
    cfg = cfg or AsmaConfig()

    touchdowns = events.filter(pl.col("event_type") == "touchdown").select(
        "leg_id",
        "airport_icao",
        pl.col("event_time").alias("touchdown_time"),
        pl.col("runway_physical"),
    )
    entries = events.filter(pl.col("event_type") == "asma_entry").select(
        "leg_id",
        pl.col("event_time").alias("asma_entry_time"),
        "entry_sector",
        "entry_bearing_deg",
        "bracket_gap_s",
    )

    paired = touchdowns.join(entries, on="leg_id", how="left").with_columns(
        (pl.col("touchdown_time") - pl.col("asma_entry_time"))
        .dt.total_milliseconds()
        .truediv(1000.0)
        .alias("_seconds")
    )

    status = (
        pl.when(pl.col("asma_entry_time").is_null())
        .then(pl.lit("no_asma_entry"))
        .when(pl.col("_seconds") <= 0)
        .then(pl.lit("non_positive_transit"))
        .when(pl.col("bracket_gap_s") > cfg.max_bracket_gap_s)
        .then(pl.lit("entry_in_sampling_gap"))
        .when(pl.col("_seconds") < MIN_PLAUSIBLE_TRANSIT_S)
        .then(pl.lit("implausibly_short"))
        .when(pl.col("_seconds") > MAX_PLAUSIBLE_TRANSIT_S)
        .then(pl.lit("implausibly_long"))
        .otherwise(pl.lit("ok"))
        .alias("status")
    )

    return (
        paired.with_columns(status)
        .with_columns(
            pl.when(pl.col("status") == "ok")
            .then(pl.col("_seconds"))
            .otherwise(None)
            .alias("transit_s")
        )
        .drop("_seconds")
    )


def compute(
    events: pl.DataFrame, days: list[str], cfg: AsmaConfig | None = None
) -> tuple[pl.DataFrame, pl.DataFrame, Any, TransitStats]:
    """Transits, the reference corpus built from them, and additional time.

    The corpus is calibrated on the USABLE transits only, so a rejected arrival
    can never pull a percentile, and is then applied to every arrival -- rejected
    ones simply carry a null additional time alongside the reason they have one.
    """
    paired = pair_events(events, cfg)
    usable = paired.filter(pl.col("status") == "ok")

    corpus, meta = calibrate(
        usable.select("leg_id", "airport_icao", "entry_sector", "runway_physical", "transit_s"),
        days,
    )
    applied = apply_reference(paired, corpus, meta.version)

    counts = paired.group_by("status").agg(pl.len().alias("n")).sort("status")
    by_status = {str(row[0]): int(row[1]) for row in counts.iter_rows()}
    stats = TransitStats(
        touchdowns=paired.height,
        with_entry=int(paired["asma_entry_time"].is_not_null().sum()),
        usable=usable.height,
        by_status=by_status,
    )
    return applied, corpus, meta, stats


def to_storage_frame(applied: pl.DataFrame, processed_at: datetime) -> pl.DataFrame:
    """Shape arrivals for the `arrival_asma` table."""
    if applied.is_empty():
        return pl.DataFrame(schema=_ARRIVAL_SCHEMA)
    return applied.select(
        pl.col("leg_id"),
        pl.col("airport_icao"),
        pl.col("asma_entry_time").dt.replace_time_zone(None).cast(pl.Datetime("ms")),
        pl.col("touchdown_time").dt.replace_time_zone(None).cast(pl.Datetime("ms")),
        pl.col("transit_s").cast(pl.Float64),
        pl.col("entry_sector").cast(pl.UInt8),
        pl.col("entry_bearing_deg").cast(pl.Float32),
        pl.col("runway_physical").fill_null("").cast(pl.Utf8),
        pl.col("status").cast(pl.Utf8),
        pl.col("reference_s").cast(pl.Float64),
        pl.col("reference_sample_n").cast(pl.UInt32),
        pl.col("reference_grouping").fill_null("none").cast(pl.Utf8),
        pl.col("reference_corpus_version").cast(pl.Utf8),
        pl.col("reference_is_fallback").fill_null(value=False).cast(pl.Boolean),
        pl.col("additional_asma_s").cast(pl.Float64),
        pl.lit(METHOD_VERSION).cast(pl.Utf8).alias("method_version"),
        pl.lit(processed_at).cast(pl.Datetime("ms")).alias("processed_at"),
    )


def corpus_storage_frame(corpus: pl.DataFrame, meta: Any, created_at: datetime) -> pl.DataFrame:
    """Shape the reference corpus for `asma_reference_corpus`."""
    if corpus.is_empty():
        return pl.DataFrame(schema=_CORPUS_SCHEMA)
    from datetime import date as _date

    days = [_date.fromisoformat(d) for d in meta.days]
    return corpus.select(
        pl.lit(meta.version).cast(pl.Utf8).alias("corpus_version"),
        pl.col("reference_grouping").cast(pl.Utf8),
        pl.col("airport_icao").cast(pl.Utf8),
        # Sentinels for the sorting key -- see migration 005. A coarse grouping
        # genuinely has no sector or runway; that is a property of the level,
        # not an absent measurement.
        pl.col("entry_sector").fill_null(NO_SECTOR).cast(pl.UInt8),
        pl.col("runway_physical").fill_null("").cast(pl.Utf8),
        pl.col("reference_s").cast(pl.Float64),
        pl.col("reference_sample_n").cast(pl.UInt32),
        pl.lit(meta.percentile).cast(pl.Float32).alias("percentile"),
        pl.lit(meta.min_group_samples).cast(pl.UInt16).alias("min_group_samples"),
        pl.lit(value=meta.holding_excluded).cast(pl.Boolean).alias("holding_excluded"),
        pl.lit(days).cast(pl.List(pl.Date)).alias("corpus_days"),
        pl.lit(created_at).cast(pl.Datetime("ms")).alias("created_at"),
    )


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


_ARRIVAL_SCHEMA: dict[str, Any] = {
    "leg_id": pl.Utf8,
    "airport_icao": pl.Utf8,
    "asma_entry_time": pl.Datetime("ms"),
    "touchdown_time": pl.Datetime("ms"),
    "transit_s": pl.Float64,
    "entry_sector": pl.UInt8,
    "entry_bearing_deg": pl.Float32,
    "runway_physical": pl.Utf8,
    "status": pl.Utf8,
    "reference_s": pl.Float64,
    "reference_sample_n": pl.UInt32,
    "reference_grouping": pl.Utf8,
    "reference_corpus_version": pl.Utf8,
    "reference_is_fallback": pl.Boolean,
    "additional_asma_s": pl.Float64,
    "method_version": pl.Utf8,
    "processed_at": pl.Datetime("ms"),
}

_CORPUS_SCHEMA: dict[str, Any] = {
    "corpus_version": pl.Utf8,
    "reference_grouping": pl.Utf8,
    "airport_icao": pl.Utf8,
    "entry_sector": pl.UInt8,
    "runway_physical": pl.Utf8,
    "reference_s": pl.Float64,
    "reference_sample_n": pl.UInt32,
    "percentile": pl.Float32,
    "min_group_samples": pl.UInt16,
    "holding_excluded": pl.Boolean,
    "corpus_days": pl.List(pl.Date),
    "created_at": pl.Datetime("ms"),
}
