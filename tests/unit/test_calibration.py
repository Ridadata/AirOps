"""Reference-time calibration and additional ASMA time.

The reference is the one part of this metric that is ours rather than
EUROCONTROL's, so these tests concentrate on the properties that keep it
honest: the percentile is the pre-specified one, groups too small to support a
percentile fall back instead of publishing a fragile number, the version moves
when anything that changes the answer changes, and negative values survive.
"""

from __future__ import annotations

import polars as pl
import pytest

from airops.core.calibration import (
    MIN_GROUP_SAMPLES,
    REFERENCE_PERCENTILE,
    apply_reference,
    calibrate,
    corpus_version,
)

DAYS = ["2022-06-27"]


def transits(
    *,
    airport: str = "EHAM",
    sector: int = 0,
    runway: str = "18R/36L",
    values: list[float] | None = None,
    n: int = 40,
) -> pl.DataFrame:
    seconds = values if values is not None else [600.0 + 10 * i for i in range(n)]
    return pl.DataFrame(
        {
            "leg_id": [f"leg{i}" for i in range(len(seconds))],
            "airport_icao": [airport] * len(seconds),
            "entry_sector": [sector] * len(seconds),
            "runway_physical": [runway] * len(seconds),
            "transit_s": seconds,
        }
    )


# --- the percentile ----------------------------------------------------------


def test_reference_is_the_pre_specified_percentile() -> None:
    """Not the minimum, not the mean, and not a value fitted to anything."""
    assert REFERENCE_PERCENTILE == 0.20
    values = [float(x) for x in range(100, 200)]
    corpus, _ = calibrate(transits(values=values), DAYS)
    finest = corpus.filter(pl.col("reference_grouping") == "airport_sector_runway")
    assert finest["reference_s"][0] == pytest.approx(pl.Series(values).quantile(0.20), abs=1e-6)


def test_reference_is_robust_to_a_minority_of_slow_arrivals() -> None:
    """Holding detection does not exist, so impeded flights remain in the
    sample. A low percentile is what keeps them from dragging the reference."""
    clean = [600.0] * 40
    contaminated = [*clean, *([3000.0] * 8)]
    a, _ = calibrate(transits(values=clean), DAYS)
    b, _ = calibrate(transits(values=contaminated), DAYS)
    ref_a = a.filter(pl.col("reference_grouping") == "airport_sector")["reference_s"][0]
    ref_b = b.filter(pl.col("reference_grouping") == "airport_sector")["reference_s"][0]
    assert ref_b == pytest.approx(ref_a, abs=1.0)


# --- the sample-size rule ----------------------------------------------------


def test_group_below_the_threshold_is_not_published() -> None:
    corpus, _ = calibrate(transits(n=MIN_GROUP_SAMPLES - 1), DAYS)
    assert corpus.is_empty()


def test_group_exactly_at_the_threshold_is_published() -> None:
    corpus, _ = calibrate(transits(n=MIN_GROUP_SAMPLES), DAYS)
    assert not corpus.is_empty()
    assert corpus["reference_sample_n"].min() == MIN_GROUP_SAMPLES


def test_sample_size_travels_with_every_reference() -> None:
    """A reference without its n is not a result -- the reader cannot tell a
    percentile over 500 arrivals from one over 30."""
    corpus, _ = calibrate(transits(n=45), DAYS)
    assert corpus["reference_sample_n"].min() >= MIN_GROUP_SAMPLES
    assert "reference_sample_n" in corpus.columns


# --- the fallback ladder -----------------------------------------------------


def test_finest_group_wins_when_it_has_enough_samples() -> None:
    frame = transits(n=60)
    corpus, meta = calibrate(frame, DAYS)
    applied = apply_reference(frame, corpus, meta.version)
    assert set(applied["reference_grouping"]) == {"airport_sector_runway"}
    assert not applied["reference_is_fallback"][0]


def test_falls_back_to_sector_when_runway_is_too_thin() -> None:
    """Two runways, neither with 30 arrivals, but 40 between them: the runway
    level is skipped and the sector level carries them."""
    a = transits(runway="18R/36L", n=20)
    b = transits(runway="09/27", n=20).with_columns(
        pl.col("leg_id") + pl.lit("_b"),
    )
    frame = pl.concat([a, b])
    corpus, meta = calibrate(frame, DAYS)
    applied = apply_reference(frame, corpus, meta.version)
    assert set(applied["reference_grouping"]) == {"airport_sector"}


def test_falls_back_to_airport_when_sectors_are_thin() -> None:
    parts = [
        transits(sector=s, runway=f"rw{s}", n=8).with_columns(pl.col("leg_id") + pl.lit(f"_{s}"))
        for s in range(8)
    ]
    frame = pl.concat(parts)
    corpus, meta = calibrate(frame, DAYS)
    applied = apply_reference(frame, corpus, meta.version)
    assert set(applied["reference_grouping"]) == {"airport"}
    assert applied["reference_is_fallback"].all()


def test_airport_level_is_flagged_as_a_fallback_not_a_result() -> None:
    """It pools every arrival direction, so it cannot represent approach
    geometry -- a consumer has to be able to see that it was used."""
    parts = [
        transits(sector=s, runway=f"rw{s}", n=8).with_columns(pl.col("leg_id") + pl.lit(f"_{s}"))
        for s in range(8)
    ]
    applied = apply_reference(
        pl.concat(parts), *(lambda c: (c[0], c[1].version))(calibrate(pl.concat(parts), DAYS))
    )
    assert applied["reference_is_fallback"].all()


def test_arrival_with_no_group_at_any_level_gets_a_null_reference() -> None:
    """Not a zero. A missing reference must not silently become an additional
    time equal to the whole transit."""
    frame = transits(n=40)
    corpus, meta = calibrate(frame, DAYS)
    stranger = transits(airport="LFPG", n=1)
    applied = apply_reference(stranger, corpus, meta.version)
    assert applied["reference_s"][0] is None
    assert applied["additional_asma_s"][0] is None


# --- additional ASMA ---------------------------------------------------------


def test_additional_asma_is_transit_minus_reference() -> None:
    frame = transits(values=[600.0] * 40)
    corpus, meta = calibrate(frame, DAYS)
    applied = apply_reference(frame, corpus, meta.version)
    assert applied["additional_asma_s"][0] == pytest.approx(0.0, abs=1e-6)


def test_negative_additional_asma_is_kept_not_clipped() -> None:
    """By construction about a fifth of arrivals beat their own 20th
    percentile. Clipping at zero would bias every mean upward and hide that the
    reference is a percentile rather than a floor."""
    values = [float(x) for x in range(600, 700)]
    frame = transits(values=values)
    corpus, meta = calibrate(frame, DAYS)
    applied = apply_reference(frame, corpus, meta.version)
    negatives = applied.filter(pl.col("additional_asma_s") < 0)
    assert negatives.height > 0
    assert applied["additional_asma_s"].min() < 0


def test_provenance_is_attached_to_every_row() -> None:
    """Version, grouping and sample size must ride along, or a published figure
    cannot be reproduced later."""
    frame = transits(n=40)
    corpus, meta = calibrate(frame, DAYS)
    applied = apply_reference(frame, corpus, meta.version)
    for column in (
        "reference_corpus_version",
        "reference_grouping",
        "reference_sample_n",
        "reference_s",
    ):
        assert column in applied.columns
        assert applied[column][0] is not None
    assert applied["reference_corpus_version"][0] == meta.version


# --- versioning --------------------------------------------------------------


def test_version_is_stable_for_identical_input() -> None:
    frame = transits(n=40)
    assert corpus_version(frame, DAYS) == corpus_version(frame, DAYS)


def test_version_changes_when_the_transits_change() -> None:
    a = transits(values=[600.0] * 40)
    b = transits(values=[601.0] * 40)
    assert corpus_version(a, DAYS) != corpus_version(b, DAYS)


def test_version_changes_when_the_corpus_days_change() -> None:
    frame = transits(n=40)
    assert corpus_version(frame, ["2022-06-27"]) != corpus_version(
        frame, ["2022-06-20", "2022-06-27"]
    )


def test_version_is_order_independent() -> None:
    """Row order is an artefact of the query, not of the corpus."""
    frame = transits(n=40)
    assert corpus_version(frame, DAYS) == corpus_version(frame.reverse(), DAYS)


def test_meta_records_that_holding_was_not_excluded() -> None:
    """The limitation ships with the corpus rather than living only in prose."""
    _, meta = calibrate(transits(n=40), DAYS)
    assert meta.holding_excluded is False
    assert meta.percentile == REFERENCE_PERCENTILE
    assert meta.min_group_samples == MIN_GROUP_SAMPLES


def test_empty_input_yields_an_empty_corpus_not_a_crash() -> None:
    empty = transits(values=[])
    corpus, meta = calibrate(empty, DAYS)
    assert corpus.is_empty()
    assert meta.n_groups == 0
    assert meta.n_transits == 0
