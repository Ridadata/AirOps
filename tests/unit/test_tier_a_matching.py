"""Tier A matching tests.

The matcher's job is to be *conservative*: it must never invent a match, never
let one event be claimed twice, and never let a genuine miss disappear. These
tests pin exactly that.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import polars as pl

from airops.validation.tier_a import match_events, normalise_physical_ident, runway_metrics

T0 = datetime(2022, 6, 27, 12, 0, 0, tzinfo=UTC)


def airops(rows: list[dict]) -> pl.DataFrame:
    base = {
        "event_id": "e1",
        "leg_id": "l1",
        "airport_icao": "EHAM",
        "event_time": T0,
        "detection_method": "descent_termination",
        "confidence": 0.9,
        "runway_ident": "18R",
        "runway_physical": "18R/36L",
        "runway_reason": "ok",
        "icao24": "484559",
    }
    return pl.DataFrame([{**base, **r} for r in rows])


def opdi(rows: list[dict]) -> pl.DataFrame:
    base = {
        "opdi_flight_id": 1,
        "opdi_time": T0,
        "opdi_lat": 52.35,
        "opdi_lon": 4.71,
        "opdi_airport": "EHAM",
        "opdi_runway_raw": "18R/36L",
        "opdi_icao24": "484559",
        "opdi_runway": "18R/36L",
    }
    return pl.DataFrame([{**base, **r} for r in rows])


# --- normalisation ----------------------------------------------------------


def test_physical_ident_is_order_independent() -> None:
    """OSM and OurAirports may write a strip either way round; a correct answer
    must not be scored wrong because of that."""
    assert normalise_physical_ident("18R/36L") == normalise_physical_ident("36L/18R")


def test_normalisation_handles_missing_and_nan() -> None:
    assert normalise_physical_ident(None) is None
    assert normalise_physical_ident("nan") is None
    assert normalise_physical_ident("") is None


def test_single_ended_label_survives() -> None:
    assert normalise_physical_ident("09") == "09"


# --- matching ---------------------------------------------------------------


def test_exact_one_to_one_match() -> None:
    res = match_events(airops([{}]), opdi([{}]))
    assert res.matched.height == 1
    assert res.unmatched_airops.height == 0
    assert res.unmatched_opdi.height == 0


def test_event_just_inside_the_window_matches() -> None:
    res = match_events(airops([{}]), opdi([{"opdi_time": T0 + timedelta(seconds=299)}]))
    assert res.matched.height == 1


def test_event_just_outside_the_window_does_not_match() -> None:
    res = match_events(airops([{}]), opdi([{"opdi_time": T0 + timedelta(seconds=301)}]))
    assert res.matched.height == 0
    assert res.unmatched_airops.height == 1
    assert res.unmatched_opdi.height == 1


def test_nearest_in_time_wins_among_competing_candidates() -> None:
    """Two OPDI events for the same airframe inside the window: the closer one
    must win and the other must be reported unmatched, not silently dropped."""
    res = match_events(
        airops([{}]),
        opdi(
            [
                {"opdi_flight_id": 1, "opdi_time": T0 + timedelta(seconds=200)},
                {"opdi_flight_id": 2, "opdi_time": T0 + timedelta(seconds=10)},
            ]
        ),
    )
    assert res.matched.height == 1
    assert res.matched["opdi_flight_id"][0] == 2
    assert res.unmatched_opdi.height == 1


def test_one_opdi_event_cannot_be_claimed_twice() -> None:
    """Two AirOps events near one OPDI event: exactly one match."""
    res = match_events(
        airops(
            [
                {"event_id": "a", "event_time": T0 + timedelta(seconds=5)},
                {"event_id": "b", "event_time": T0 + timedelta(seconds=100)},
            ]
        ),
        opdi([{}]),
    )
    assert res.matched.height == 1
    assert res.matched["event_id"][0] == "a"
    assert res.unmatched_airops.height == 1


def test_two_landings_of_one_airframe_match_separately() -> None:
    """An airframe landing twice in a day must produce two distinct matches --
    icao24 alone is not a flight identity, so time has to resolve it."""
    later = T0 + timedelta(hours=4)
    res = match_events(
        airops([{"event_id": "a"}, {"event_id": "b", "event_time": later}]),
        opdi([{"opdi_flight_id": 1}, {"opdi_flight_id": 2, "opdi_time": later}]),
    )
    assert res.matched.height == 2
    assert set(res.matched["event_id"]) == {"a", "b"}


def test_airports_are_isolated() -> None:
    """Same airframe, same instant, different airports: must not match."""
    res = match_events(airops([{"airport_icao": "EHAM"}]), opdi([{"opdi_airport": "EBBR"}]))
    assert res.matched.height == 0


def test_different_aircraft_do_not_match() -> None:
    res = match_events(airops([{"icao24": "484559"}]), opdi([{"opdi_icao24": "4ba8c8"}]))
    assert res.matched.height == 0


def test_unmatched_counts_are_conserved() -> None:
    a = airops([{"event_id": f"e{i}", "event_time": T0 + timedelta(hours=i)} for i in range(5)])
    o = opdi([{"opdi_flight_id": i, "opdi_time": T0 + timedelta(hours=i)} for i in range(3)])
    res = match_events(a, o)
    assert res.matched.height + res.unmatched_airops.height == a.height
    assert res.matched.height + res.unmatched_opdi.height == o.height


def test_empty_sides_are_handled() -> None:
    empty = pl.DataFrame(schema=airops([{}]).schema)
    res = match_events(empty, opdi([{}]))
    assert res.matched.height == 0 and res.unmatched_opdi.height == 1


def test_matching_is_deterministic() -> None:
    a = airops([{"event_id": f"e{i}", "event_time": T0 + timedelta(minutes=i)} for i in range(4)])
    o = opdi([{"opdi_flight_id": i, "opdi_time": T0 + timedelta(minutes=i)} for i in range(4)])
    first = match_events(a, o).matched.sort("event_id")["opdi_flight_id"].to_list()
    for _ in range(3):
        assert match_events(a, o).matched.sort("event_id")["opdi_flight_id"].to_list() == first


# --- runway scoring ---------------------------------------------------------


def test_runway_accuracy_counts_abstentions_separately() -> None:
    """An abstention is not a wrong answer and must not be scored as one -- but
    it is not a correct answer either, so both rates are reported."""
    matched = match_events(
        airops(
            [
                {"event_id": "a", "runway_physical": "18R/36L"},
                {"event_id": "b", "runway_physical": "", "event_time": T0 + timedelta(hours=1)},
            ]
        ),
        opdi([{"opdi_flight_id": 1}, {"opdi_flight_id": 2, "opdi_time": T0 + timedelta(hours=1)}]),
    ).matched
    m = runway_metrics(matched)
    assert m["evaluated"][0] == 2
    assert m["correct"][0] == 1
    assert m["abstained"][0] == 1
    assert m["accuracy_pct"][0] == 50.0
    assert m["accuracy_excl_abstain_pct"][0] == 100.0


def test_wrong_runway_is_counted_wrong() -> None:
    matched = match_events(
        airops([{"runway_physical": "09/27"}]), opdi([{"opdi_runway": "18R/36L"}])
    ).matched
    m = runway_metrics(matched)
    assert m["correct"][0] == 0 and m["accuracy_pct"][0] == 0.0


def test_reversed_label_still_scores_correct() -> None:
    matched = match_events(
        airops([{"runway_physical": "36L/18R"}]), opdi([{"opdi_runway": "18R/36L"}])
    ).matched
    m = runway_metrics(matched)
    assert m["correct"][0] == 1
