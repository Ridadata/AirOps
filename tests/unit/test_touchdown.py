"""Touchdown detection tests.

The central case is a synthetic descent built to mimic the real one measured on
aircraft 485874 at EHAM, including the ~30 s lag between actual touchdown and
`on_ground` becoming true.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from airops.core.events import (
    Observation,
    TouchdownConfig,
    detect_touchdown,
    estimate_ground_reference_m,
    near_runway_runs,
)
from airops.core.runway import Runway

T0 = datetime(2022, 6, 27, 5, 0, 0, tzinfo=UTC)

EHAM_18R = Runway("EHAM", "18R", "36L", 52.362701, 4.71193, 52.328602, 4.70884, 183.0, 3.0, 3800.0)
EBBR_07R = Runway("EBBR", "07R", "25L", 50.891399, 4.47444, 50.9021, 4.5169, 68.0, 248.0, 3200.0)
RUNWAYS = {"EHAM": [EHAM_18R], "EBBR": [EBBR_07R]}

GROUND_REF = -15.0  # apparent barometric ground level, as measured at EHAM


def obs(
    t_offset: float,
    lat: float,
    lon: float,
    alt: float | None,
    vr: float | None,
    gs: float | None,
    *,
    on_ground: bool = False,
    stable: bool | None = None,
    track: float | None = 183.0,
) -> Observation:
    return Observation(
        event_time=T0 + timedelta(seconds=t_offset),
        latitude=lat,
        longitude=lon,
        baro_altitude_m=alt,
        geo_altitude_m=None if alt is None else alt + 50,
        on_ground=on_ground,
        on_ground_stable=on_ground if stable is None else stable,
        velocity_ms=gs,
        true_track_deg=track,
        vertical_rate_ms=vr,
    )


def clean_approach() -> list[Observation]:
    """Descent down the 18R centreline, flare, rollout.

    Mirrors the real 485874 trace: altitude flattens at the ground reference and
    speed collapses well BEFORE `on_ground` turns true 30 s later.
    """
    lats = [
        52.3839,
        52.3781,
        52.3723,
        52.3666,
        52.3607,
        52.3547,
        52.3493,
        52.3457,
        52.3435,
        52.3420,
    ]
    alts = [137.2, 106.7, 68.6, 38.1, 7.6, GROUND_REF, GROUND_REF, -7.6, None, None]
    vrs = [-3.6, -3.3, -3.6, -3.3, -3.9, -0.3, 0.0, 0.3, 0.3, 0.3]
    gss = [65.9, 64.4, 63.9, 65.5, 66.9, 64.4, 49.5, 31.9, 26.0, 26.0]
    grounds = [False] * 8 + [True, True]
    return [
        obs(i * 10, lats[i], 4.711, alts[i], vrs[i], gss[i], on_ground=grounds[i])
        for i in range(10)
    ]


# --- happy path -------------------------------------------------------------


def test_clean_descent_detects_touchdown() -> None:
    ev = detect_touchdown("leg1", clean_approach(), RUNWAYS)
    assert ev is not None
    assert ev.airport_icao == "EHAM"
    assert ev.method == "descent_termination"
    assert ev.runway.directional_ident == "18R"


def test_touchdown_precedes_the_ground_flag() -> None:
    """The whole point of not trusting `on_ground`: the flag turns true at
    t+80 s, but the aircraft is on the runway from ~t+45 s."""
    ev = detect_touchdown("leg1", clean_approach(), RUNWAYS)
    flag_time = T0 + timedelta(seconds=80)
    assert ev.event_time < flag_time
    assert (flag_time - ev.event_time).total_seconds() > 20


def test_touchdown_matches_hand_calculation() -> None:
    """At t+40 s the aircraft is 22.6 m above the surface descending at 3.9 m/s,
    so it reaches the surface ~5.8 s later."""
    ev = detect_touchdown("leg1", clean_approach(), RUNWAYS)
    expected = 40 + (7.6 - GROUND_REF) / 3.9
    assert (ev.event_time - T0).total_seconds() == pytest.approx(expected, abs=0.5)


def test_detection_is_deterministic() -> None:
    first = detect_touchdown("leg1", clean_approach(), RUNWAYS)
    for _ in range(5):
        again = detect_touchdown("leg1", clean_approach(), RUNWAYS)
        assert again.event_time == first.event_time
        assert again.event_id == first.event_id
        assert again.runway.directional_ident == first.runway.directional_ident


def test_event_id_is_stable_and_leg_specific() -> None:
    a = detect_touchdown("leg1", clean_approach(), RUNWAYS)
    b = detect_touchdown("leg2", clean_approach(), RUNWAYS)
    assert a.event_id != b.event_id
    assert a.event_id == detect_touchdown("leg1", clean_approach(), RUNWAYS).event_id


# --- noise and missing data -------------------------------------------------


def test_single_ground_flag_flip_does_not_create_a_touchdown() -> None:
    """A lone on_ground=true in cruise must not be read as a landing."""
    o = [obs(i * 10, 52.30 + i * 0.01, 4.7, 5000.0, 0.0, 200.0) for i in range(10)]
    o[5] = obs(50, 52.35, 4.7, 5000.0, 0.0, 200.0, on_ground=True, stable=False)
    assert detect_touchdown("leg", o, RUNWAYS) is None


def test_multiple_ground_air_transitions_yield_one_touchdown() -> None:
    o = clean_approach()
    o[6] = obs(60, 52.3493, 4.711, GROUND_REF, 0.0, 49.5, on_ground=True, stable=False)
    ev = detect_touchdown("leg", o, RUNWAYS)
    assert ev is not None


def test_overflight_produces_no_touchdown() -> None:
    o = [obs(i * 10, 52.30 + i * 0.02, 4.7, 8000.0, 0.0, 220.0) for i in range(10)]
    assert detect_touchdown("leg", o, RUNWAYS) is None


def test_aircraft_already_on_ground_throughout() -> None:
    """A taxi segment contains no descent and must not invent a touchdown."""
    o = [obs(i * 10, 52.34 + i * 0.001, 4.711, None, 0.0, 10.0, on_ground=True) for i in range(10)]
    assert detect_touchdown("leg", o, RUNWAYS) is None


def test_missing_altitude_falls_back_to_the_ground_flag() -> None:
    o = [
        obs(i * 10, lat, 4.711, None, None, gs, on_ground=(i >= 6))
        for i, (lat, gs) in enumerate(
            [
                (52.3839, 66),
                (52.3781, 66),
                (52.3723, 65),
                (52.3666, 65),
                (52.3607, 64),
                (52.3547, 60),
                (52.3493, 40),
                (52.3457, 30),
                (52.3435, 26),
                (52.3420, 26),
            ]
        )
    ]
    ev = detect_touchdown("leg", o, RUNWAYS)
    assert ev is not None
    assert ev.method == "ground_flag_transition"
    assert ev.confidence < 0.95  # the fallback is measurably less trustworthy


def test_missing_vertical_rate_falls_back() -> None:
    o = [
        obs(i * 10, lat, 4.711, alt, None, 60.0, on_ground=(i >= 6))
        for i, (lat, alt) in enumerate(
            [
                (52.3839, 137.2),
                (52.3781, 106.7),
                (52.3723, 68.6),
                (52.3666, 38.1),
                (52.3607, 7.6),
                (52.3547, GROUND_REF),
                (52.3493, None),
                (52.3457, None),
                (52.3435, None),
                (52.3420, None),
            ]
        )
    ]
    ev = detect_touchdown("leg", o, RUNWAYS)
    assert ev is not None and ev.method == "ground_flag_transition"


def test_too_few_observations() -> None:
    assert detect_touchdown("leg", clean_approach()[:2], RUNWAYS) is None


def test_sparse_sampling_widens_uncertainty() -> None:
    """Uncertainty is half the bracket, so coarse sampling must report a wider
    band rather than a falsely precise instant."""
    dense = detect_touchdown("leg", clean_approach(), RUNWAYS)
    sparse_src = clean_approach()
    sparse = [
        Observation(**{**o.__dict__, "event_time": T0 + timedelta(seconds=i * 60)})
        for i, o in enumerate(sparse_src)
    ]
    ev = detect_touchdown("leg", sparse, RUNWAYS)
    assert ev is not None
    assert ev.time_uncertainty_s > dense.time_uncertainty_s


def test_unsorted_input_is_handled() -> None:
    shuffled = list(reversed(clean_approach()))
    assert (
        detect_touchdown("leg", shuffled, RUNWAYS).event_time
        == detect_touchdown("leg", clean_approach(), RUNWAYS).event_time
    )


# --- airport selection ------------------------------------------------------


def test_departure_airport_does_not_capture_the_arrival() -> None:
    """REGRESSION. A real EDDL->EHAM leg begins with the aircraft ON the EDDL
    runway, so taking the globally nearest runway selected the DEPARTURE
    airport (0.4 m) and every later geometric test ran against runways 185 km
    from the landing. The arrival must win because it is the LAST near-runway
    run, not the closest one."""
    departure = [
        obs(-i * 10 - 600, EBBR_07R.le_lat, EBBR_07R.le_lon, None, 0.0, 5.0, on_ground=True)
        for i in range(5)
    ][::-1]
    ev = detect_touchdown("leg", departure + clean_approach(), RUNWAYS)
    assert ev is not None
    assert ev.airport_icao == "EHAM", "arrival airport must win over the departure airport"


def test_near_runway_runs_finds_both_ends_of_a_flight() -> None:
    departure = [
        obs(-i * 10 - 600, EBBR_07R.le_lat, EBBR_07R.le_lon, None, 0.0, 5.0, on_ground=True)
        for i in range(5)
    ][::-1]
    runs = near_runway_runs(departure + clean_approach(), RUNWAYS, 1000.0)
    assert [r[2] for r in runs] == ["EBBR", "EHAM"]


# --- ground reference -------------------------------------------------------


def test_ground_reference_is_the_levelled_off_minimum() -> None:
    gr, method = estimate_ground_reference_m(clean_approach(), TouchdownConfig())
    assert gr == pytest.approx(GROUND_REF)
    assert method == "levelled_off_minimum"


def test_ground_reference_absent_when_nothing_levels_off() -> None:
    o = [obs(i * 10, 52.30 + i * 0.01, 4.7, 5000.0, -5.0, 200.0) for i in range(10)]
    gr, method = estimate_ground_reference_m(o, TouchdownConfig())
    assert gr is None and method == "no_level_low_speed_samples"


def test_corrupt_altitude_sample_does_not_move_the_ground_reference() -> None:
    """A single absurd altitude while level must not become the reference: the
    estimator takes the MINIMUM of level samples, so a spike upward is ignored."""
    o = clean_approach()
    o[6] = obs(60, 52.3493, 4.711, 7078.0, 0.0, 49.5)  # the real 485874 glitch value
    gr, _m = estimate_ground_reference_m(o, TouchdownConfig())
    assert gr == pytest.approx(GROUND_REF)


def test_ground_reference_ignores_impossible_high_altitude_samples() -> None:
    """REGRESSION. Corrupt samples reporting ~10 km altitude at ~72 m/s are
    "level" and "slow", so they qualified as ground-reference candidates and
    became the surface for 137 events (10% of a full day). Those legs then
    failed the descent-termination test and fell back to the less accurate
    ground-flag method. The reference must lie near the LOWEST altitude actually
    observed."""
    o = clean_approach()
    # three corrupt samples: 10 km up, level, and implausibly slow
    o = [*o, obs(200, 52.3420, 4.711, 10370.8, -0.98, 71.6)]
    o = [*o, obs(210, 52.3420, 4.711, 10980.4, -0.98, 71.6)]
    gr, _m = estimate_ground_reference_m(o, TouchdownConfig())
    assert gr == pytest.approx(GROUND_REF), "10 km samples must not define the runway surface"


def test_ground_reference_returns_none_without_altitude() -> None:
    o = [obs(i * 10, 52.34, 4.711, None, 0.0, 10.0, on_ground=True) for i in range(5)]
    gr, method = estimate_ground_reference_m(o, TouchdownConfig())
    assert gr is None and method == "no_altitude_samples"
