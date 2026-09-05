"""Unimpeded reference times, and additional ASMA time.

Additional ASMA time is the published metric this project reimplements:

    additional_asma = observed_transit - unimpeded_reference(group)

EUROCONTROL defines the observed transit precisely and describes the reference
as a statistical approximation from a reference sample, without publishing the
exact rule. The reference is therefore OURS, and this module is where that
judgement lives -- so it is versioned, its sample sizes travel with every figure
it produces, and the grouping that produced each number is recorded on the row.

THE PERCENTILE IS PRE-SPECIFIED. The 20th percentile was fixed in the
specification before any transit had been computed, and it is not tuned against
EUROCONTROL's published figures. Fitting it to them would turn an independent
reimplementation into a curve fit, and the agreement that followed would mean
nothing. If the sensitivity of the result to that choice is wanted, it is a
sweep to report, never a knob to turn until the answer improves.

Why a percentile and not the minimum: the minimum is one aircraft with a
tailwind and a straight-in, which is a sample of size one dressed as a
statistic. The 20th percentile is a good-but-not-exceptional transit and is
robust to a minority of impeded flights in the sample -- which matters here,
because holding detection does not exist yet and no holding exclusion is
applied. That is a known limitation, not an oversight, and it is recorded on
every corpus this module builds.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

import polars as pl

# Pre-specified in project_description.md 33.2. Not fitted.
REFERENCE_PERCENTILE = 0.20

# Below this a percentile is not a statistic. Groups that cannot reach it fall
# back to a coarser grouping rather than publishing a fragile number.
MIN_GROUP_SAMPLES = 30

# Most specific first. Each arrival takes the finest level its group reached.
GROUPING_LADDER: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("airport_sector_runway", ("airport_icao", "entry_sector", "runway_physical")),
    ("airport_sector", ("airport_icao", "entry_sector")),
    ("airport", ("airport_icao",)),
)

# The coarsest level is a fallback, not a result: it pools every arrival
# direction at an airport, so it cannot represent approach geometry at all.
LOW_CONFIDENCE_GROUPING = "airport"


@dataclass(frozen=True)
class CorpusMeta:
    version: str
    percentile: float
    min_group_samples: int
    n_transits: int
    n_groups: int
    days: tuple[str, ...]
    holding_excluded: bool


def corpus_version(transits: pl.DataFrame, days: list[str]) -> str:
    """Content hash of the inputs AND the parameters that shaped them.

    Two corpora with the same version must be byte-identical in effect. That
    means the percentile and the sample threshold are part of the hash: changing
    either produces different reference times from the same transits, and a
    version that did not move would make an old figure irreproducible.
    """
    digest = hashlib.sha256()
    digest.update(
        json.dumps(
            {
                "percentile": REFERENCE_PERCENTILE,
                "min_group_samples": MIN_GROUP_SAMPLES,
                "ladder": [name for name, _ in GROUPING_LADDER],
                "days": sorted(days),
            },
            sort_keys=True,
        ).encode()
    )
    ordered = transits.sort(["airport_icao", "entry_sector", "transit_s"])
    for row in ordered.select("airport_icao", "entry_sector", "transit_s").iter_rows():
        digest.update(f"{row[0]}|{row[1]}|{row[2]:.3f}".encode())
    return digest.hexdigest()[:16]


def calibrate(transits: pl.DataFrame, days: list[str]) -> tuple[pl.DataFrame, CorpusMeta]:
    """Build the reference corpus from observed transits.

    `transits` holds only usable ones -- rejected arrivals never reach here, so
    an impossible transit cannot pull a percentile.

    Every level of the ladder is computed and kept, not just the level each
    arrival ends up using. A reviewer asking "what would the coarser reference
    have been for this flight?" gets an answer, and the fallback structure is
    inspectable rather than implicit in a chain of joins.
    """
    # Pin the grouping-key types before anything else. An empty input frame
    # infers Null-typed columns, and the ladder then builds one level whose
    # runway column is Null and another whose padding is String, which fails to
    # stack. Casting up front makes an empty day behave exactly like a full one
    # instead of raising a schema error at the concat.
    transits = transits.with_columns(
        pl.col("airport_icao").cast(pl.String),
        *([pl.col("entry_sector").cast(pl.Int64)] if "entry_sector" in transits.columns else []),
        *(
            [pl.col("runway_physical").cast(pl.String)]
            if "runway_physical" in transits.columns
            else []
        ),
    )

    frames: list[pl.DataFrame] = []
    for name, keys in GROUPING_LADDER:
        if any(k not in transits.columns for k in keys):
            continue
        grouped = (
            transits.group_by(keys)
            .agg(
                pl.col("transit_s").quantile(REFERENCE_PERCENTILE).alias("reference_s"),
                pl.len().alias("reference_sample_n"),
            )
            .filter(pl.col("reference_sample_n") >= MIN_GROUP_SAMPLES)
            .with_columns(pl.lit(name).alias("reference_grouping"))
        )
        # Normalise the shape so every level stacks into one corpus table.
        for column in ("entry_sector", "runway_physical"):
            if column not in grouped.columns:
                grouped = grouped.with_columns(
                    pl.lit(None, dtype=pl.Int64 if column == "entry_sector" else pl.String).alias(
                        column
                    )
                )
        frames.append(
            grouped.select(
                "reference_grouping",
                "airport_icao",
                "entry_sector",
                "runway_physical",
                "reference_s",
                "reference_sample_n",
            )
        )

    corpus = (
        pl.concat(frames)
        if frames
        else pl.DataFrame(
            schema={
                "reference_grouping": pl.String,
                "airport_icao": pl.String,
                "entry_sector": pl.Int64,
                "runway_physical": pl.String,
                "reference_s": pl.Float64,
                "reference_sample_n": pl.UInt32,
            }
        )
    )

    meta = CorpusMeta(
        version=corpus_version(transits, days),
        percentile=REFERENCE_PERCENTILE,
        min_group_samples=MIN_GROUP_SAMPLES,
        n_transits=transits.height,
        n_groups=corpus.height,
        days=tuple(sorted(days)),
        # Stated explicitly rather than left to be inferred: holding detection
        # is not built, so no holding arrivals were removed from this sample.
        holding_excluded=False,
    )
    return corpus.sort(["reference_grouping", "airport_icao", "entry_sector"]), meta


def apply_reference(transits: pl.DataFrame, corpus: pl.DataFrame, version: str) -> pl.DataFrame:
    """Attach the finest available reference to each arrival, and subtract.

    NEGATIVE VALUES ARE KEPT. An arrival faster than the 20th percentile of its
    own group is not an error -- by construction about a fifth of them are, and
    clipping at zero would bias every mean upward while hiding that the
    reference is a percentile rather than a floor. The specification asks for a
    difference, so a difference is what is stored.
    """
    result = transits
    resolved_ref = pl.lit(None, dtype=pl.Float64)
    resolved_n = pl.lit(None, dtype=pl.UInt32)
    resolved_grouping = pl.lit(None, dtype=pl.String)

    # Coarsest first, so each finer join overwrites it where it matched: the
    # most specific group that reached the sample threshold wins.
    for name, keys in reversed(GROUPING_LADDER):
        if any(k not in transits.columns for k in keys):
            continue
        level = corpus.filter(pl.col("reference_grouping") == name).select(
            *keys,
            pl.col("reference_s").alias(f"_ref_{name}"),
            pl.col("reference_sample_n").alias(f"_n_{name}"),
        )
        if level.is_empty():
            continue
        result = result.join(level, on=list(keys), how="left")
        resolved_ref = (
            pl.when(pl.col(f"_ref_{name}").is_not_null())
            .then(pl.col(f"_ref_{name}"))
            .otherwise(resolved_ref)
        )
        resolved_n = (
            pl.when(pl.col(f"_ref_{name}").is_not_null())
            .then(pl.col(f"_n_{name}"))
            .otherwise(resolved_n)
        )
        resolved_grouping = (
            pl.when(pl.col(f"_ref_{name}").is_not_null())
            .then(pl.lit(name))
            .otherwise(resolved_grouping)
        )

    result = result.with_columns(
        resolved_ref.alias("reference_s"),
        resolved_n.alias("reference_sample_n"),
        resolved_grouping.alias("reference_grouping"),
        pl.lit(version).alias("reference_corpus_version"),
    ).with_columns(
        (pl.col("transit_s") - pl.col("reference_s")).alias("additional_asma_s"),
        (pl.col("reference_grouping") == LOW_CONFIDENCE_GROUPING).alias("reference_is_fallback"),
    )
    return result.drop([c for c in result.columns if c.startswith(("_ref_", "_n_"))])
