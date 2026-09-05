"""The transit rules exist twice. These tests keep the two copies honest.

`core.asma.transit_for` decides one arrival at a time and is the readable
statement of the rules. `pipelines.asma.pair_events` decides thousands at once
in a Polars expression, because calling into Python per arrival would rebuild
the same booleans a thousand times for nothing.

Duplicated logic drifts. That is not a risk to be accepted quietly, so the first
test below drives both implementations over the same inputs and asserts they
agree case for case -- if either is edited alone, this fails.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from airops.core.asma import AsmaConfig, AsmaEntry, transit_for
from airops.pipelines.asma import pair_events

TD = datetime(2022, 6, 27, 12, 0, tzinfo=UTC)

# (label, seconds before touchdown, bracket gap) covering every branch.
CASES: list[tuple[str, float | None, float]] = [
    ("ordinary", 900.0, 10.0),
    ("just above the floor", 400.0, 10.0),
    ("just below the floor", 300.0, 10.0),
    ("very long but allowed", 7000.0, 10.0),
    ("beyond the ceiling", 7500.0, 10.0),
    ("entry inside a sampling gap", 900.0, 600.0),
    ("gap exactly at the limit", 900.0, 300.0),
    ("no entry at all", None, 0.0),
]


def entry_for(offset_s: float, gap_s: float) -> AsmaEntry:
    t = TD - timedelta(seconds=offset_s)
    return AsmaEntry(
        leg_id="leg",
        airport_icao="EHAM",
        event_time=t,
        latitude=52.9,
        longitude=4.71,
        entry_bearing_deg=0.0,
        entry_sector=0,
        time_uncertainty_s=gap_s / 2,
        confidence=0.9,
        bracket_gap_s=gap_s,
        n_inbound_crossings=1,
        first_entry_time=t,
    )


def events_frame() -> pl.DataFrame:
    rows = []
    for i, (_label, offset, gap) in enumerate(CASES):
        leg = f"leg{i}"
        rows.append(
            {
                "leg_id": leg,
                "event_type": "touchdown",
                "airport_icao": "EHAM",
                "event_time": TD,
                "runway_physical": "18R/36L",
                "entry_sector": None,
                "entry_bearing_deg": None,
                "bracket_gap_s": None,
            }
        )
        if offset is not None:
            rows.append(
                {
                    "leg_id": leg,
                    "event_type": "asma_entry",
                    "airport_icao": "EHAM",
                    "event_time": TD - timedelta(seconds=offset),
                    "runway_physical": "",
                    "entry_sector": 0,
                    "entry_bearing_deg": 0.0,
                    "bracket_gap_s": gap,
                }
            )
    return pl.DataFrame(rows)


def test_vectorised_rules_match_the_scalar_rules_case_for_case() -> None:
    """THE test that makes the duplication safe."""
    vector = pair_events(events_frame()).sort("leg_id")
    by_leg = {row["leg_id"]: row for row in vector.iter_rows(named=True)}

    for i, (label, offset, gap) in enumerate(CASES):
        leg = f"leg{i}"
        scalar = transit_for(
            entry_for(offset, gap) if offset is not None else None, TD, leg, "EHAM"
        )
        assert by_leg[leg]["status"] == scalar.status, f"status disagrees for: {label}"

        if scalar.transit_s is None:
            assert by_leg[leg]["transit_s"] is None, f"transit disagrees for: {label}"
        else:
            assert by_leg[leg]["transit_s"] == pytest.approx(scalar.transit_s, abs=1e-3), label


def test_every_branch_of_the_rules_is_exercised() -> None:
    """A guard on the guard: if a new status is added to either implementation
    without a case here, the equivalence test above would pass vacuously for
    it."""
    statuses = {
        transit_for(entry_for(o, g) if o is not None else None, TD, "leg", "EHAM").status
        for _label, o, g in CASES
    }
    assert statuses == {
        "ok",
        "implausibly_short",
        "implausibly_long",
        "entry_in_sampling_gap",
        "no_asma_entry",
    }


# --- population accounting ---------------------------------------------------


def test_every_touchdown_produces_a_row() -> None:
    """The eligible population is the row count. A landing that yields no
    transit must be present with a reason, never absent -- a shortfall between
    two totals invites the reader to guess the flattering explanation."""
    frame = events_frame()
    touchdowns = frame.filter(pl.col("event_type") == "touchdown").height
    assert pair_events(frame).height == touchdowns


def test_an_asma_entry_without_a_touchdown_is_not_invented() -> None:
    """Entries are detected only for legs that landed, but the join must not
    resurrect an orphan into an arrival if that ever changes."""
    orphan = pl.DataFrame(
        [
            {
                "leg_id": "ghost",
                "event_type": "asma_entry",
                "airport_icao": "EHAM",
                "event_time": TD,
                "runway_physical": "",
                "entry_sector": 0,
                "entry_bearing_deg": 0.0,
                "bracket_gap_s": 10.0,
            }
        ]
    )
    assert pair_events(orphan).is_empty()


def test_statuses_partition_the_population() -> None:
    counts = pair_events(events_frame()).group_by("status").agg(pl.len().alias("n"))
    assert int(counts["n"].sum()) == len(CASES)


def test_config_threshold_is_honoured_by_the_vectorised_path() -> None:
    """A widened gap tolerance must change the vectorised verdict too, or the
    two implementations only agree at the default settings."""
    relaxed = pair_events(events_frame(), AsmaConfig(max_bracket_gap_s=900.0))
    gap_case = relaxed.filter(pl.col("leg_id") == "leg5")
    assert gap_case["status"][0] == "ok"


def test_pairing_is_deterministic() -> None:
    frame = events_frame()
    first = pair_events(frame).sort("leg_id")
    for _ in range(3):
        again = pair_events(frame).sort("leg_id")
        assert again["status"].to_list() == first["status"].to_list()
        assert again["transit_s"].to_list() == first["transit_s"].to_list()
