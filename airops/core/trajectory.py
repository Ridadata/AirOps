"""Cleaning observations before they become flight legs. Pure functions.

Order matters and is deliberate:

    dedup -> sort -> plausibility filter -> impossible-jump rejection

Deduplication comes first because the archive repeats a carried-forward position
across snapshot buckets (~16% of rows, see ADR-024), and those repeats would
otherwise produce zero-distance/zero-time steps that make every derived speed
either 0 or a division by zero.

Impossible-jump rejection comes last because it is defined in terms of
*consecutive* samples, so it can only be evaluated once the ordering is settled.

Nothing here interpolates or smooths. Gaps are annotated, never filled -- a
filled gap is indistinguishable from real data downstream, and the whole point
of `coverage_ratio` is to let a metric say "I do not have enough here".
"""

from __future__ import annotations

from dataclasses import dataclass

import polars as pl

from airops.core.geodesy import haversine_expr

# Plausibility bounds. These are physical limits on a civil transport aircraft,
# not statistical outlier rules -- a value outside them is wrong, not unusual.
MAX_ALTITUDE_M = 16_000.0  # ~52 500 ft; above any civil airliner's ceiling
MIN_ALTITUDE_M = -500.0  # below sea level: Dead Sea aerodromes exist, -500 is generous
MAX_VELOCITY_MS = 350.0  # ~680 kt ground speed
MAX_VERTICAL_RATE_MS = 50.0  # ~9 800 ft/min
MAX_IMPLIED_SPEED_MS = 400.0  # ~780 kt between consecutive samples

# An implied speed over the limit only means "glitch" when the two samples are
# CLOSE IN TIME. Across a long coverage gap a large displacement is expected and
# legitimate -- the aircraft really did fly there, we just did not see it. So the
# jump filter is restricted to short intervals, and long intervals are left for
# sessionisation to split into separate legs.
#
# Without this restriction the two rules fight: the jump filter would delete
# exactly the rows that mark the start of a new leg, and the "teleport" session
# boundary could never fire.
JUMP_WINDOW_S = 900.0

# `on_ground` is broadcast by the aircraft and flickers. Observed on the corpus:
# aircraft 485874 taxiing at Schiphol emitted a single on_ground=false sample
# (with a nonsense baro_altitude of 7079 m) between two on_ground=true samples
# ten seconds apart. Sessionisation read that as a take-off and split one taxi
# into two legs.
#
# So session rules use a DEBOUNCED ground state: a majority vote over a small
# centred window. An isolated flicker is outvoted; a real take-off, where the
# aircraft stays airborne for minutes, is unaffected.
#
# 5 samples is ~50 s in the archive (10 s cadence) and ~2 min live (25 s). Both
# are far shorter than any real ground phase, so no genuine transition is lost.
GROUND_DEBOUNCE_SAMPLES = 5


@dataclass(frozen=True)
class CleanStats:
    """Every rejected row is counted by reason. Silent dropping is forbidden:
    rows_in must equal rows_out + sum(rejected)."""

    rows_in: int
    rows_out: int
    duplicates_removed: int
    rejected: dict[str, int]

    def check_conservation(self) -> None:
        total = self.rows_out + self.duplicates_removed + sum(self.rejected.values())
        if total != self.rows_in:
            raise AssertionError(
                f"row conservation violated: in={self.rows_in} out={self.rows_out} "
                f"dupes={self.duplicates_removed} rejected={self.rejected} (total={total})"
            )


def deduplicate(df: pl.DataFrame) -> tuple[pl.DataFrame, int]:
    """Collapse repeated observations of the same aircraft at the same instant.

    `(icao24, event_time)` is the identity of an observation: the same aircraft
    cannot be in two places at one instant, so a second row for that key is the
    archive repeating a carried-forward position, not new information.
    """
    before = df.height
    out = df.unique(subset=["icao24", "event_time"], keep="first", maintain_order=True)
    return out, before - out.height


def apply_plausibility_filter(
    df: pl.DataFrame,
) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, int]]:
    """Drop physically impossible rows, counted by reason.

    Reasons are assigned by PRIORITY so each row is counted once and the counts
    reconcile with the row total -- counting each condition independently
    double-counts rows that fail more than one.
    """
    bad_alt = pl.col("baro_altitude_m").is_not_null() & (
        (pl.col("baro_altitude_m") > MAX_ALTITUDE_M) | (pl.col("baro_altitude_m") < MIN_ALTITUDE_M)
    )
    bad_vel = pl.col("velocity_ms").is_not_null() & (pl.col("velocity_ms") > MAX_VELOCITY_MS)
    bad_vr = pl.col("vertical_rate_ms").is_not_null() & (
        pl.col("vertical_rate_ms").abs() > MAX_VERTICAL_RATE_MS
    )
    # (0, 0) is in the Atlantic and is the classic "uninitialised GPS" value.
    null_island = (pl.col("latitude").abs() < 1e-9) & (pl.col("longitude").abs() < 1e-9)

    labelled = df.with_columns(
        pl.when(null_island)
        .then(pl.lit("null_island"))
        .when(bad_alt)
        .then(pl.lit("implausible_altitude"))
        .when(bad_vel)
        .then(pl.lit("implausible_velocity"))
        .when(bad_vr)
        .then(pl.lit("implausible_vertical_rate"))
        .otherwise(pl.lit(""))
        .alias("_reject_reason")
    )
    rejected = labelled.filter(pl.col("_reject_reason") != "")
    kept = labelled.filter(pl.col("_reject_reason") == "").drop("_reject_reason")

    counts = {r[0]: r[1] for r in rejected.group_by("_reject_reason").agg(pl.len()).iter_rows()}
    return kept, rejected, counts


def annotate_steps(df: pl.DataFrame) -> pl.DataFrame:
    """Add per-aircraft step metrics: time delta, distance, implied speed.

    Requires the frame sorted by (icao24, event_time). The first row of each
    aircraft has null deltas by construction -- there is no previous sample --
    and downstream code must treat null as "unknown", never as zero.
    """
    return (
        df.sort(["icao24", "event_time"])
        .with_columns(
            prev_lat=pl.col("latitude").shift().over("icao24"),
            prev_lon=pl.col("longitude").shift().over("icao24"),
            prev_on_ground=pl.col("on_ground").shift().over("icao24"),
            dt_s=(pl.col("event_time").diff().dt.total_milliseconds() / 1000.0).over("icao24"),
        )
        .with_columns(
            step_m=haversine_expr(
                pl.col("prev_lat"), pl.col("prev_lon"), pl.col("latitude"), pl.col("longitude")
            )
        )
        .with_columns(
            # Guard the division: dedup guarantees dt_s != 0 within an aircraft, but
            # a defensive null keeps a future bug from producing an infinity that
            # silently propagates into the session boundaries.
            implied_ms=pl.when(pl.col("dt_s") > 0)
            .then(pl.col("step_m") / pl.col("dt_s"))
            .otherwise(None)
        )
    )


def debounce_ground_state(df: pl.DataFrame, window: int = GROUND_DEBOUNCE_SAMPLES) -> pl.DataFrame:
    """Add `on_ground_stable`: `on_ground` with isolated flicker removed.

    Majority vote over a centred rolling window, per aircraft. The RAW
    `on_ground` is kept untouched -- Day 3 touchdown detection uses it as one of
    its three corroborating signals, and it must see the unsmoothed value.
    """
    return df.with_columns(
        on_ground_stable=(
            pl.col("on_ground")
            .cast(pl.Float64)
            .rolling_mean(window_size=window, center=True, min_samples=1)
            .over("icao24")
            >= 0.5
        )
    ).with_columns(
        prev_on_ground_stable=pl.col("on_ground_stable").shift().over("icao24"),
    )


def reject_impossible_jumps(df: pl.DataFrame) -> tuple[pl.DataFrame, int]:
    """Drop samples that imply an impossible ground speed from the previous one.

    These are position glitches (bad decode, spoofed address collision). They
    are dropped rather than starting a new leg, because a single bad point
    between two good ones is noise, not a new flight.

    Only applies within JUMP_WINDOW_S. Beyond that the displacement is a coverage
    gap, and splitting it into two legs (sessionisation) is the correct response,
    not deleting the row.

    NOTE the limitation, which is real and worth knowing: this is a single pass.
    Dropping row N does not recompute row N+1's step against row N-1, so a run
    of consecutive glitches is only partly cleaned. Measured on the corpus this
    affects a negligible number of rows; if that changes, the fix is to iterate
    to a fixed point, not to widen the threshold.
    """
    before = df.height
    kept = df.filter(
        pl.col("implied_ms").is_null()
        | (pl.col("implied_ms") <= MAX_IMPLIED_SPEED_MS)
        | (pl.col("dt_s") > JUMP_WINDOW_S)  # a gap, not a glitch -- see JUMP_WINDOW_S
    )
    return kept, before - kept.height


def clean_with_trace(
    df: pl.DataFrame,
) -> tuple[pl.DataFrame, CleanStats, list[tuple[str, int, str]]]:
    """Full cleaning pipeline, returning a trace of what each stage did.

    `clean()` and the `inspect-leg` walkthrough BOTH go through here, so the
    explanation a human reads can never drift from the pipeline that actually
    runs. An earlier version had inspect-leg re-implement the sequence, and it
    promptly went stale when a stage was added.
    """
    rows_in = df.height
    trace: list[tuple[str, int, str]] = [("raw observations", rows_in, "[observed]")]

    deduped, n_dupes = deduplicate(df)
    trace.append(("dedup (icao24, event_time)", deduped.height, f"-{n_dupes:,} repeats"))

    kept, _rejected, reasons = apply_plausibility_filter(deduped)
    trace.append(("plausibility filter", kept.height, str(reasons or "{}")))

    stepped = annotate_steps(kept)
    final, n_jumps = reject_impossible_jumps(stepped)
    trace.append(("impossible-jump rejection", final.height, f"-{n_jumps:,}  [derived]"))

    final = debounce_ground_state(final)
    trace.append(("ground-state debounce", final.height, f"window={GROUND_DEBOUNCE_SAMPLES}"))

    if n_jumps:
        reasons["impossible_jump"] = n_jumps
    stats = CleanStats(
        rows_in=rows_in, rows_out=final.height, duplicates_removed=n_dupes, rejected=reasons
    )
    stats.check_conservation()
    return final, stats, trace


def clean(df: pl.DataFrame) -> tuple[pl.DataFrame, CleanStats]:
    """Full cleaning pipeline. Returns the clean frame and an audit of what went."""
    final, stats, _trace = clean_with_trace(df)
    return final, stats
