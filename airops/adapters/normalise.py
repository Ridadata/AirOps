"""The shared normalisation both OpenSky adapters run.

ADR-015/016 promise that the historical and live paths are interchangeable: no
code downstream of the adapter layer may branch on ``source``. A test can only
sample that promise. Putting the bbox filter, the quarantine rules and the
canonical projection in ONE function makes it structural instead -- the two
adapters cannot disagree about what a valid observation becomes, because they
run the same code over the same intermediate.

That intermediate is the archive's raw column vocabulary (``lat``, ``lon``,
``lastposupdate`` and friends, listed in ``RAW_COLUMNS``). Each adapter's only
job is to turn its own encoding into those columns; everything after that is
shared. The archive got to name the intermediate because it was here first, and
because renaming it would rewrite the ``reason`` values already stored in the
quarantine table for no gain.

``lastposupdate`` and the REST API's ``time_position`` are THE SAME QUANTITY --
the instant a position was last valid -- under two names, which is why one
quarantine label covers both sources and why `reason = 'null_lastposupdate'`
remains a meaningful query across the whole table.
"""

from __future__ import annotations

from datetime import date, datetime

import polars as pl

from airops.contracts.adapter import BoundingBox

# The intermediate contract. Both adapters must produce exactly these columns.
RAW_COLUMNS = [
    "time",
    "icao24",
    "lat",
    "lon",
    "velocity",
    "heading",
    "vertrate",
    "callsign",
    "onground",
    "alert",
    "spi",
    "squawk",
    "baroaltitude",
    "geoaltitude",
    "lastposupdate",
    "lastcontact",
]


def to_canonical(
    raw: pl.DataFrame,
    bbox: BoundingBox,
    source_file: str,
    ingested_at: datetime,
    source_value: str,
    day: date,
) -> tuple[pl.DataFrame, pl.DataFrame, int, int, dict[str, int]]:
    """Normalise one raw batch. Returns (canonical, quarantined, n_bbox_filtered,
    n_quarantined, reasons).

    Order matters: bbox filtering comes FIRST because it discards ~97% of rows,
    and there is no point validating rows we are about to throw away. Rows
    outside the bbox are 'filtered', not 'quarantined' -- they are valid data
    that is simply out of scope, and conflating the two would make the
    quarantine table meaningless.
    """
    n_in = raw.height

    # 1. bbox filter (cheap, discards ~97%). Rows with null position cannot be
    #    bbox-tested; they are quarantined below rather than silently dropped.
    has_pos = raw["lat"].is_not_null() & raw["lon"].is_not_null()
    in_bbox = (
        has_pos
        & (raw["lat"] >= bbox.lat_min)
        & (raw["lat"] <= bbox.lat_max)
        & (raw["lon"] >= bbox.lon_min)
        & (raw["lon"] <= bbox.lon_max)
    )
    # Out-of-scope = has a position, but not ours.
    n_bbox_filtered = int((has_pos & ~in_bbox).sum())
    candidate = raw.filter(in_bbox | ~has_pos)

    # 2. quarantine rows that cannot become a valid canonical observation.
    #
    # ONE ordered list drives both the counts and the stored `reason`. It used to
    # drive them separately, and the two orders had drifted: a row failing both
    # the icao24 and the onground rule was COUNTED as invalid_icao24 and STORED
    # as invalid_onground, so the quarantine table could not be reconciled
    # against the run's own statistics. Folding both out of this tuple makes
    # that class of drift unrepresentable rather than merely fixed today.
    #
    # `fill_null(True)` is not decoration. `~col.is_in([...])` evaluates to NULL
    # for a null input, and a null mask sends a row into neither the canonical
    # frame nor the quarantine frame -- it vanishes, and the conservation check
    # fires. Every predicate here must therefore be total.
    rules: tuple[tuple[str, pl.Expr], ...] = (
        # event_time comes from lastposupdate; without it we do not know WHEN
        # the position was valid and the whole record is untrustworthy (7.7% of
        # archive rows). The live API calls the same quantity `time_position`.
        ("null_lastposupdate", pl.col("lastposupdate").is_null()),
        ("null_position", pl.col("lat").is_null() | pl.col("lon").is_null()),
        (
            "invalid_icao24",
            (
                pl.col("icao24").is_null() | ~pl.col("icao24").str.contains(r"^[0-9a-f]{6}$")
            ).fill_null(True),
        ),
        ("invalid_onground", (~pl.col("onground").is_in(["True", "False"])).fill_null(True)),
        # `time` becomes observed_at, which the canonical schema declares NOT
        # NULL. Without this rule a null snapshot time multiplies through to a
        # null and then to 1970-01-01 -- absence rendered as a confident
        # timestamp, which is the one thing this pipeline must never do. The
        # archive has never emitted one; a live response missing its `time`
        # field would.
        ("null_snapshot_time", pl.col("time").is_null()),
    )

    masks = {label: candidate.select(expr.alias("m"))["m"] for label, expr in rules}
    # Explicit dtype: an empty list infers dtype Null, and OR-ing a Null
    # series raises rather than returning the empty boolean mask a
    # zero-row batch needs.
    quarantine_mask = pl.Series([False] * candidate.height, dtype=pl.Boolean)
    for mask in masks.values():
        quarantine_mask = quarantine_mask | mask

    # Reasons are assigned by PRIORITY so each quarantined row is counted
    # exactly once and the dict sums to rows_quarantined. Counting the masks
    # independently double-counts rows that fail several checks (in this
    # corpus a null position always also has a null lastposupdate), which
    # makes the numbers impossible to reconcile.
    reasons: dict[str, int] = {}
    remaining = quarantine_mask
    for label, _ in rules:
        hit = remaining & masks[label]
        c = int(hit.sum())
        if c:
            reasons[label] = c
        remaining = remaining & ~masks[label]

    quarantined = candidate.filter(quarantine_mask)
    good = candidate.filter(~quarantine_mask)

    # The stored reason folds the SAME tuple in the SAME order as the counts
    # above. `otherwise` is unreachable -- every quarantined row matched some
    # rule -- so it names the impossibility rather than guessing a label.
    # Folded from the END so each step is a complete expression: the last rule
    # becomes the innermost `otherwise` and rules[0] the outermost `when`, which
    # is the same priority the counting loop applies. Folding forwards would
    # build the identical chain but change type at every step.
    reason_expr = pl.lit("unclassified")
    for label, expr in reversed(rules):
        reason_expr = pl.when(expr).then(pl.lit(label)).otherwise(reason_expr)

    if quarantined.height:
        q_df = quarantined.select(
            pl.lit(day).alias("day"),
            pl.lit(source_file).alias("source_file"),
            pl.lit(None, dtype=pl.Int64).alias("line_no"),
            reason_expr.alias("reason"),
            pl.concat_str(
                [pl.col(c).cast(pl.Utf8).fill_null("") for c in RAW_COLUMNS], separator=","
            ).alias("raw_row"),
            pl.lit(ingested_at).cast(pl.Datetime("ms", "UTC")).alias("ingested_at"),
        )
    else:
        q_df = pl.DataFrame(
            schema={
                "day": pl.Date,
                "source_file": pl.Utf8,
                "line_no": pl.Int64,
                "reason": pl.Utf8,
                "raw_row": pl.Utf8,
                "ingested_at": pl.Datetime("ms", "UTC"),
            }
        )

    # 3. normalise the survivors into the canonical shape.
    canonical = good.select(
        pl.col("icao24"),
        # 8-char space-padded in the archive; empty becomes NULL.
        pl.col("callsign").str.strip_chars().replace("", None).alias("callsign"),
        pl.col("squawk").str.strip_chars().replace("", None).alias("squawk"),
        # THE canonical clock: when the position was valid.
        (pl.col("lastposupdate") * 1000)
        .cast(pl.Int64)
        .cast(pl.Datetime("ms", "UTC"))
        .alias("event_time"),
        # When OpenSky published the state vector (10 s bucket).
        (pl.col("time") * 1000).cast(pl.Int64).cast(pl.Datetime("ms", "UTC")).alias("observed_at"),
        pl.lit(ingested_at).cast(pl.Datetime("ms", "UTC")).alias("ingested_at"),
        pl.col("lat").alias("latitude"),
        pl.col("lon").alias("longitude"),
        pl.col("baroaltitude").cast(pl.Float32).alias("baro_altitude_m"),
        pl.col("geoaltitude").cast(pl.Float32).alias("geo_altitude_m"),
        (pl.col("onground") == "True").alias("on_ground"),
        pl.col("velocity").cast(pl.Float32).alias("velocity_ms"),
        # OpenSky calls this "heading"; its own README says it is track angle.
        pl.col("heading").cast(pl.Float32).alias("true_track_deg"),
        pl.col("vertrate").cast(pl.Float32).alias("vertical_rate_ms"),
        pl.lit(source_value).alias("source"),
        pl.lit(source_file).alias("source_file"),
    )

    assert canonical.height + quarantined.height + n_bbox_filtered == n_in
    return canonical, q_df, n_bbox_filtered, quarantined.height, reasons
