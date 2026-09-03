"""Trajectory cleaning and sessionisation tests.

Built on small hand-constructed frames so each test states one rule. Several
encode defects found on the real corpus and name the aircraft they came from.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl
import pytest

from airops.core import identity, trajectory

T0 = datetime(2022, 6, 27, 12, 0, 0, tzinfo=UTC)
EHAM_LAT, EHAM_LON = 52.308601, 4.763890


def frame(rows: list[dict]) -> pl.DataFrame:
    """Build an observation frame; unspecified fields get sane defaults."""
    base = {
        "icao24": "484559",
        "callsign": "KLM30Q",
        "event_time": T0,
        "latitude": EHAM_LAT,
        "longitude": EHAM_LON,
        "baro_altitude_m": 1000.0,
        "geo_altitude_m": 1000.0,
        "on_ground": False,
        "velocity_ms": 100.0,
        "true_track_deg": 90.0,
        "vertical_rate_ms": 0.0,
    }
    return pl.DataFrame([{**base, **r} for r in rows])


def track(n: int, *, step_s: int = 10, on_ground: bool = False, **kw) -> list[dict]:
    """n observations at a fixed cadence, drifting slightly east so steps are
    non-zero (a stationary track would make implied speed identically zero)."""
    return [
        {
            "event_time": T0 + timedelta(seconds=i * step_s),
            "longitude": EHAM_LON + i * 0.001,
            "on_ground": on_ground,
            **kw,
        }
        for i in range(n)
    ]


# --- cleaning ---------------------------------------------------------------


def test_deduplicate_collapses_same_aircraft_same_instant() -> None:
    df = frame([{"event_time": T0}, {"event_time": T0}, {"event_time": T0 + timedelta(seconds=10)}])
    out, n = trajectory.deduplicate(df)
    assert out.height == 2 and n == 1


def test_deduplicate_keeps_different_aircraft_at_same_instant() -> None:
    df = frame([{"icao24": "484559"}, {"icao24": "4ba8c8"}])
    out, n = trajectory.deduplicate(df)
    assert out.height == 2 and n == 0


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("baro_altitude_m", 99_999.0, "implausible_altitude"),
        ("baro_altitude_m", -5_000.0, "implausible_altitude"),
        ("velocity_ms", 5_000.0, "implausible_velocity"),
        ("vertical_rate_ms", 500.0, "implausible_vertical_rate"),
    ],
)
def test_plausibility_filter_rejects(field: str, value: float, reason: str) -> None:
    df = frame([{}, {field: value}])
    kept, _rej, reasons = trajectory.apply_plausibility_filter(df)
    assert kept.height == 1
    assert reasons == {reason: 1}


def test_null_island_is_rejected() -> None:
    """(0,0) is the classic uninitialised-GPS value, in the Atlantic."""
    df = frame([{}, {"latitude": 0.0, "longitude": 0.0}])
    kept, _rej, reasons = trajectory.apply_plausibility_filter(df)
    assert kept.height == 1 and reasons == {"null_island": 1}


def test_plausibility_reasons_sum_to_rejected_count() -> None:
    """Priority assignment: a row failing several checks is counted once."""
    df = frame([{}, {"baro_altitude_m": 99_999.0, "velocity_ms": 5_000.0}])
    _kept, rejected, reasons = trajectory.apply_plausibility_filter(df)
    assert sum(reasons.values()) == rejected.height == 1


def test_impossible_jump_rejected_when_samples_are_close_in_time() -> None:
    rows = track(3)
    rows[2]["longitude"] = 40.0  # ~2500 km away, 10 s later
    kept, n = trajectory.reject_impossible_jumps(trajectory.annotate_steps(frame(rows)))
    assert n == 1 and kept.height == 2


def test_large_displacement_across_a_long_gap_is_kept() -> None:
    """Beyond JUMP_WINDOW_S a big displacement is a coverage gap, not a glitch.
    Deleting it would remove the very row that starts the next leg."""
    rows = track(2)
    rows[1]["event_time"] = T0 + timedelta(seconds=3600)
    rows[1]["longitude"] = 40.0
    kept, n = trajectory.reject_impossible_jumps(trajectory.annotate_steps(frame(rows)))
    assert n == 0 and kept.height == 2


def test_clean_conserves_rows() -> None:
    rows = [*track(10), {"baro_altitude_m": 99_999.0, "event_time": T0 + timedelta(seconds=200)}]
    _out, stats = trajectory.clean(frame(rows))
    stats.check_conservation()


def test_debounce_absorbs_a_single_ground_flicker() -> None:
    """Corpus defect: aircraft 485874 taxiing at Schiphol emitted one
    on_ground=false sample between on_ground=true samples ten seconds apart."""
    rows = track(9, on_ground=True)
    rows[4]["on_ground"] = False
    out = trajectory.debounce_ground_state(trajectory.annotate_steps(frame(rows)))
    assert out["on_ground"][4] is False  # raw value preserved for Day-3 detection
    assert out["on_ground_stable"].to_list() == [True] * 9


def test_debounce_preserves_a_real_transition() -> None:
    """A sustained ground->air change must survive the debounce."""
    rows = track(6, on_ground=True) + [
        {**r, "on_ground": False} for r in track(6, on_ground=False)[:6]
    ]
    for i, r in enumerate(rows):
        r["event_time"] = T0 + timedelta(seconds=i * 10)
    out = trajectory.debounce_ground_state(trajectory.annotate_steps(frame(rows)))
    stable = out["on_ground_stable"].to_list()
    assert stable[0] is True and stable[-1] is False


# --- identity ---------------------------------------------------------------


def test_leg_id_is_deterministic() -> None:
    a = identity.leg_id_for("484559", 1656331200000)
    b = identity.leg_id_for("484559", 1656331200000)
    assert a == b, "same inputs must give the same id, or reprocessing duplicates"


def test_leg_id_differs_by_aircraft_and_by_time() -> None:
    base = identity.leg_id_for("484559", 1656331200000)
    assert base != identity.leg_id_for("4ba8c8", 1656331200000)
    assert base != identity.leg_id_for("484559", 1656331210000)


def sessionise(rows: list[dict], cfg: identity.SessionConfig | None = None) -> pl.DataFrame:
    clean, _ = trajectory.clean(frame(rows))
    return identity.assign_sessions(clean, cfg)


def test_continuous_track_is_one_leg() -> None:
    assert sessionise(track(30))["leg_index"].n_unique() == 1


def test_long_gap_splits_the_leg() -> None:
    rows = track(10)
    for r in rows[5:]:
        r["event_time"] += timedelta(seconds=1200)  # > max_gap_s
    assert sessionise(rows)["leg_index"].n_unique() == 2


def test_gap_just_under_threshold_does_not_split() -> None:
    rows = track(10)
    for r in rows[5:]:
        r["event_time"] += timedelta(seconds=800)  # < max_gap_s = 900
    assert sessionise(rows)["leg_index"].n_unique() == 1


def test_takeoff_after_a_long_ground_period_starts_a_new_leg() -> None:
    """Arrival, 10 min on the ground, then departure = two legs."""
    rows = [
        *[{**r, "on_ground": False} for r in track(10)],
        *[
            {
                "event_time": T0 + timedelta(seconds=100 + i * 30),
                "on_ground": True,
                "longitude": EHAM_LON + 0.01,
            }
            for i in range(20)  # 600 s on the ground
        ],
        *[
            {
                "event_time": T0 + timedelta(seconds=800 + i * 10),
                "on_ground": False,
                "longitude": EHAM_LON + 0.02 + i * 0.001,
            }
            for i in range(10)
        ],
    ]
    assert sessionise(rows)["leg_index"].n_unique() == 2


def test_brief_ground_contact_does_not_split() -> None:
    """A touch-and-go or a short on_ground blip is not a turnaround."""
    rows = (
        track(10)
        + [
            {
                "event_time": T0 + timedelta(seconds=100 + i * 10),
                "on_ground": True,
                "longitude": EHAM_LON + 0.01,
            }
            for i in range(3)  # only 20 s on the ground
        ]
        + [
            {
                "event_time": T0 + timedelta(seconds=140 + i * 10),
                "on_ground": False,
                "longitude": EHAM_LON + 0.02 + i * 0.001,
            }
            for i in range(10)
        ]
    )
    assert sessionise(rows)["leg_index"].n_unique() == 1


def test_sessionisation_is_order_independent() -> None:
    """Shuffling the input must not change the result: ordering is established
    inside the pipeline, not assumed from the caller."""
    rows = track(30)
    ordered = sessionise(rows)
    shuffled = sessionise(list(reversed(rows)))
    assert ordered["leg_index"].to_list() == shuffled["leg_index"].to_list()


# --- leg summary ------------------------------------------------------------


def test_coverage_ratio_is_one_for_uniform_sampling() -> None:
    legs = identity.summarise_legs(sessionise(track(30)))
    assert legs["coverage_ratio"][0] == pytest.approx(1.0, abs=1e-9)


def test_coverage_ratio_drops_when_there_is_a_hole() -> None:
    rows = track(20)
    for r in rows[10:]:
        r["event_time"] += timedelta(seconds=600)  # a hole, but under max_gap_s
    legs = identity.summarise_legs(sessionise(rows))
    assert legs.height == 1
    assert legs["coverage_ratio"][0] < 0.8


def test_coverage_ratio_is_rate_independent() -> None:
    """The archive samples at 10 s and the live collector at 25 s. A uniformly
    sampled leg must score 1.0 either way -- core must not know the source."""
    fast = identity.summarise_legs(sessionise(track(30, step_s=10)))
    slow = identity.summarise_legs(sessionise(track(30, step_s=25)))
    assert fast["coverage_ratio"][0] == pytest.approx(slow["coverage_ratio"][0], abs=1e-9)


def test_short_legs_are_flagged_unusable() -> None:
    legs = identity.summarise_legs(sessionise(track(3)))
    assert legs["is_usable"][0] is False


def test_callsign_is_an_attribute_not_a_key() -> None:
    """Two callsigns on one continuous track stay one leg; both are recorded."""
    rows = track(20)
    for r in rows[10:]:
        r["callsign"] = "KLM33G"
    legs = identity.summarise_legs(sessionise(rows))
    assert legs.height == 1
    assert set(legs["callsigns"][0].to_list()) == {"KLM30Q", "KLM33G"}


def test_airport_association_gates_on_distance() -> None:
    airports = [("EHAM", EHAM_LAT, EHAM_LON)]
    near = identity.associate_airport(identity.summarise_legs(sessionise(track(10))), airports)
    assert near["ades_icao"][0] == "EHAM"

    far_rows = [{**r, "longitude": 30.0, "latitude": 60.0} for r in track(10)]
    far = identity.associate_airport(identity.summarise_legs(sessionise(far_rows)), airports)
    assert far["ades_icao"][0] is None
