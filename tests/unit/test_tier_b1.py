"""Tier B1 scoring tests.

The failure this tier exists to catch is arrivals we never detected at all, so
the tests concentrate on the cases where a missing thing must stay visible: an
airport with no detections must appear as a zero rather than disappear from the
join, and the gate must fail on it.
"""

from __future__ import annotations

import polars as pl

from airops.validation.tier_b1 import RATIO_HIGH, RATIO_LOW, detection_ratios, gate


def ours(rows: dict[str, int]) -> pl.DataFrame:
    return pl.DataFrame(
        {"airport_icao": list(rows), "detected": list(rows.values())},
        schema={"airport_icao": pl.String, "detected": pl.Int64},
    )


def reference(rows: dict[str, tuple[int, int]]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "apt_icao": list(rows),
            "arr_nm": [v[0] for v in rows.values()],
            "arr_apt": [v[1] for v in rows.values()],
        },
        schema={"apt_icao": pl.String, "arr_nm": pl.Int64, "arr_apt": pl.Int64},
    )


def test_ratio_is_ours_over_published() -> None:
    r = detection_ratios(ours({"EHAM": 635}), reference({"EHAM": (647, 646)}))
    assert r["ratio_nm"][0] == 0.9815
    assert r["ratio_apt"][0] == 0.983
    assert r["diff_nm"][0] == -12


def test_both_official_sources_are_reported() -> None:
    """Never collapse the two reporters into one number: they disagree, and
    which one is used has to be visible rather than chosen quietly."""
    r = detection_ratios(ours({"EDDK": 196}), reference({"EDDK": (224, 222)}))
    assert r["ratio_nm"][0] != r["ratio_apt"][0]


def test_airport_with_no_detections_survives_the_join() -> None:
    """THE case this tier exists for. An inner join would drop the airport and
    the report would look complete while hiding a total detection failure."""
    r = detection_ratios(ours({"EHAM": 600}), reference({"EHAM": (620, 620), "EDDK": (224, 222)}))
    assert set(r["airport_icao"]) == {"EHAM", "EDDK"}
    eddk = r.filter(pl.col("airport_icao") == "EDDK")
    assert eddk["detected"][0] == 0
    assert eddk["ratio_nm"][0] == 0.0


def test_gate_fails_when_any_airport_is_outside_the_band() -> None:
    r = detection_ratios(
        ours({"EHAM": 600, "EDDK": 100}), reference({"EHAM": (620, 620), "EDDK": (224, 222)})
    )
    result = gate(r)
    assert not result["passed"]
    assert result["outside_band"] == 1


def test_gate_passes_only_when_every_airport_is_inside() -> None:
    r = detection_ratios(
        ours({"EHAM": 635, "EDDL": 251}), reference({"EHAM": (647, 646), "EDDL": (255, 253)})
    )
    result = gate(r)
    assert result["passed"]
    assert result["inside_band"] == 2


def test_over_detection_beyond_the_band_also_fails() -> None:
    """The band is two-sided. Finding far MORE arrivals than the authority
    published is as much a defect as finding too few."""
    r = detection_ratios(ours({"EHAM": 900}), reference({"EHAM": (620, 620)}))
    assert not gate(r)["passed"]


def test_band_edges_are_inclusive() -> None:
    r = detection_ratios(
        ours({"A": int(RATIO_LOW * 1000), "B": int(RATIO_HIGH * 1000)}),
        reference({"A": (1000, 1000), "B": (1000, 1000)}),
    )
    assert gate(r)["passed"]


def test_empty_input_does_not_pass_vacuously() -> None:
    """Zero airports is not a green result -- it is a broken run."""
    result = gate(detection_ratios(ours({}), reference({})))
    assert not result["passed"]
    assert result["median_ratio_nm"] == 0.0
