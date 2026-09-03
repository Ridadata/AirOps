"""Flight identity: turning observations of an AIRFRAME into FLIGHT LEGS.

The central problem: nothing in the data identifies a flight.

* `icao24` identifies an **airframe**. One airframe flies many legs a day.
* `callsign` is an **ATC callsign** -- space-padded, sometimes changed in
  flight, reused across days, and not unique at an instant. It is never a key
  here; it is carried as an attribute.
* A flight number is not broadcast at all.

So a leg is a **synthesised** entity: a contiguous run of observations of one
airframe that we judge to be a single flight. `leg_id` is derived
deterministically from `(icao24, first_seen)`, both of which come from immutable
raw data -- so reprocessing the same input reproduces the same identifiers, and
idempotency does not depend on a database sequence.

All functions here are pure. Sessionisation is expressed columnar because it
runs over millions of rows; per-leg reasoning (Day 3) will be plain Python.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

import polars as pl

# Stable namespace for leg_id. Fixed forever: changing it would silently
# renumber every leg ever produced.
LEG_NAMESPACE = uuid.UUID("6f9619ff-8b86-d011-b42d-00c04fc964ff")


@dataclass(frozen=True)
class SessionConfig:
    """Thresholds that decide where one flight ends and the next begins.

    These are tunable parameters to be validated against OPDI flight lists, not
    magic numbers. Their sensitivity is a documented Day-2/3 experiment.
    """

    # A gap longer than this means we lost the aircraft; whatever comes next is
    # treated as a new leg. 15 min comfortably exceeds any coverage hole inside
    # our bbox while being far shorter than the quickest realistic turnaround.
    max_gap_s: float = 900.0

    # Minimum continuous time on the ground for a subsequent departure to count
    # as a NEW leg rather than a continuation. 5 min is shorter than any real
    # turnaround, so this splits genuine consecutive flights while tolerating
    # brief on_ground flicker during rollout.
    min_ground_s: float = 300.0

    # A leg must have at least this many observations to be usable. Two points
    # cannot describe a trajectory and cannot support event interpolation.
    min_observations: int = 5


def leg_id_for(icao24: str, first_seen_epoch_ms: int) -> uuid.UUID:
    """Deterministic leg identifier.

    UUIDv5 (namespace + name -> SHA-1) rather than uuid4, because the SAME
    inputs must produce the SAME id on every reprocessing run. That is what lets
    a re-run replace a partition instead of duplicating it.
    """
    return uuid.uuid5(LEG_NAMESPACE, f"{icao24}:{first_seen_epoch_ms}")


def assign_sessions(df: pl.DataFrame, cfg: SessionConfig | None = None) -> pl.DataFrame:
    """Split each aircraft's observations into legs.

    Expects the output of `trajectory.clean` (sorted, deduplicated, with
    `dt_s` / `prev_on_ground` already computed).

    A new leg starts when ANY of:

      1. it is the aircraft's first observation;
      2. the gap since the previous observation exceeds `max_gap_s`;
      3. the aircraft has just become airborne after being continuously on the
         ground for at least `min_ground_s`.

    Rule 3 is what separates two consecutive flights of the same airframe that
    are otherwise continuously tracked. It deliberately requires a *duration*,
    not merely a transition: `on_ground` flickers during landing rollout, and a
    bare false->true->false test would shred one arrival into several legs.
    """
    cfg = cfg or SessionConfig()

    # Runs of constant ground state, per aircraft. Uses the DEBOUNCED state:
    # a single flickered on_ground sample would otherwise look like a take-off
    # and split one taxi into two legs (observed on aircraft 485874).
    with_runs = df.with_columns(
        _ground_change=(
            (pl.col("on_ground_stable") != pl.col("prev_on_ground_stable"))
            | pl.col("prev_on_ground_stable").is_null()
        )
    ).with_columns(_ground_run=pl.col("_ground_change").cum_sum().over("icao24"))

    # Duration of the run each row belongs to, then the PREVIOUS run's duration
    # carried to the first row of the next run by a shift.
    with_runs = with_runs.with_columns(
        _run_duration_s=(
            (pl.col("event_time").max() - pl.col("event_time").min())
            .dt.total_milliseconds()
            .over(["icao24", "_ground_run"])
            / 1000.0
        )
    ).with_columns(_prev_run_duration_s=pl.col("_run_duration_s").shift().over("icao24"))

    # DEBOUNCED state, not raw. A single flickered on_ground=false sample would
    # otherwise read as a take-off: observed on aircraft 485874, where one bad
    # sample (on_ground=false with a nonsense 7079 m altitude, while taxiing at
    # 15 m/s) split one Schiphol taxi into two legs.
    took_off_after_turnaround = (
        ~pl.col("on_ground_stable")
        & pl.col("prev_on_ground_stable").fill_null(False)
        & (pl.col("_prev_run_duration_s") >= cfg.min_ground_s)
    )

    new_leg = (
        pl.col("prev_on_ground_stable").is_null()  # first observation of this aircraft
        | (pl.col("dt_s") > cfg.max_gap_s)
        | took_off_after_turnaround
    )

    return (
        with_runs.with_columns(_new_leg=new_leg)
        .with_columns(leg_index=pl.col("_new_leg").cum_sum().over("icao24"))
        .drop(
            "_ground_change", "_ground_run", "_run_duration_s", "_prev_run_duration_s", "_new_leg"
        )
    )


def summarise_legs(df: pl.DataFrame, cfg: SessionConfig | None = None) -> pl.DataFrame:
    """Aggregate sessionised observations into one row per leg.

    `coverage_ratio` deserves explanation. It answers "what fraction of this
    leg's elapsed time did we actually observe, at this leg's own typical
    cadence?":

        coverage_ratio = (n_obs - 1) * median_dt / duration

    Defining it against the leg's OWN median interval rather than a fixed
    nominal rate is deliberate: the historical archive samples at 10 s and the
    live collector at 25 s, and `core` must not know which source it is looking
    at (ADR-016). A uniformly-sampled leg scores 1.0 regardless of its rate; a
    leg with a hole scores below 1.0 because its span exceeds what its own
    cadence accounts for.
    """
    cfg = cfg or SessionConfig()

    legs = (
        df.group_by(["icao24", "leg_index"])
        .agg(
            first_seen=pl.col("event_time").min(),
            last_seen=pl.col("event_time").max(),
            n_observations=pl.len(),
            # dt_s of the FIRST row of a leg is the gap from the previous leg,
            # which is not a gap within this leg -- so gap statistics skip it.
            max_gap_s=pl.col("dt_s").slice(1).max(),
            median_dt_s=pl.col("dt_s").slice(1).median(),
            n_on_ground=pl.col("on_ground").sum(),
            first_lat=pl.col("latitude").first(),
            first_lon=pl.col("longitude").first(),
            last_lat=pl.col("latitude").last(),
            last_lon=pl.col("longitude").last(),
            max_baro_altitude_m=pl.col("baro_altitude_m").max(),
            min_baro_altitude_m=pl.col("baro_altitude_m").min(),
            distance_m=pl.col("step_m").slice(1).sum(),
            callsigns=pl.col("callsign").drop_nulls().unique(),
            callsign_mode=pl.col("callsign").drop_nulls().mode().first(),
        )
        .with_columns(
            duration_s=(pl.col("last_seen") - pl.col("first_seen")).dt.total_milliseconds() / 1000.0
        )
        .with_columns(
            coverage_ratio=pl.when(pl.col("duration_s") > 0)
            .then(
                (
                    (pl.col("n_observations") - 1) * pl.col("median_dt_s") / pl.col("duration_s")
                ).clip(0.0, 1.0)
            )
            .otherwise(None),
            is_usable=pl.col("n_observations") >= cfg.min_observations,
        )
    )

    # leg_id is computed here, on the aggregated table (thousands of rows), not
    # per observation (millions) -- the same volume argument as ADR-021.
    ids = [
        str(leg_id_for(icao, int(ts.timestamp() * 1000)))
        for icao, ts in zip(legs["icao24"], legs["first_seen"], strict=True)
    ]
    return legs.with_columns(leg_id=pl.Series("leg_id", ids)).drop("leg_index")


def associate_airport(
    legs: pl.DataFrame,
    airports: list[tuple[str, float, float]],
    max_distance_m: float = 10_000.0,
) -> pl.DataFrame:
    """Attach a likely departure/destination airport to each leg.

    Nearest configured airport to the leg's first/last position, gated on
    distance. A leg that merely overflies our bbox ends far from any airport and
    correctly gets nothing.

    `max_distance_m` defaults to 10 km, not the intuitive 5 km, for the reason
    found in the OPDI census: EHAM's Polderbaan (18R/36L) -- its most-used
    arrival runway -- is ~6.5 km from the airport reference point, so an
    aircraft that has just landed there sits well outside a 5 km radius.
    """
    from airops.core.geodesy import haversine_m

    def nearest(lat: float | None, lon: float | None) -> tuple[str | None, float | None]:
        if lat is None or lon is None:
            return None, None
        best_icao, best_d = None, float("inf")
        for icao, alat, alon in airports:
            d = haversine_m(lat, lon, alat, alon)
            if d < best_d:
                best_icao, best_d = icao, d
        if best_d > max_distance_m:
            return None, best_d
        return best_icao, best_d

    adep, adep_d, ades, ades_d = [], [], [], []
    for row in legs.select("first_lat", "first_lon", "last_lat", "last_lon").iter_rows():
        a, ad = nearest(row[0], row[1])
        b, bd = nearest(row[2], row[3])
        adep.append(a)
        adep_d.append(ad)
        ades.append(b)
        ades_d.append(bd)

    return legs.with_columns(
        adep_icao=pl.Series("adep_icao", adep, dtype=pl.Utf8),
        adep_distance_m=pl.Series("adep_distance_m", adep_d, dtype=pl.Float64),
        ades_icao=pl.Series("ades_icao", ades, dtype=pl.Utf8),
        ades_distance_m=pl.Series("ades_distance_m", ades_d, dtype=pl.Float64),
    )
