"""Endpoint behaviour, with the database stubbed.

The query layer is replaced so CI can exercise routing, validation, status
codes and the JSON contract without a ClickHouse container. What is NOT tested
here is whether the SQL is right -- that needs a real database and is covered by
running the pipeline. Keeping the two apart is deliberate: a test that needs
infrastructure to check a 404 is a test that will be skipped.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient

from services.api import main

DAY = "2022-06-27"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(main, "_known_airports", lambda: ["EHAM", "EBBR", "EDDL", "EDDK"])
    monkeypatch.setattr(main, "_corpus_version", lambda: "ac8245adda782f4e")
    return TestClient(main.app)


def stub_rows(monkeypatch: pytest.MonkeyPatch, responder: Any) -> None:
    monkeypatch.setattr(main, "_rows", responder)


def interval_row(**overrides: object) -> dict:
    base = {
        "interval_start": datetime(2022, 6, 27, 6, 0, tzinfo=UTC),
        "arrivals_landed": 13,
        "n_asma_samples": 13,
        "mean_additional_asma_s": 191.1,
        "p90_additional_asma_s": 343.9,
        "median_transit_s": 900.0,
        "asma_coverage": 1.0,
        "n_fallback_reference": 0,
        "metar_matched": True,
        "visibility_m": 10000,
        "ceiling_ft": None,
        "wind_dir_deg": 90,
        "wind_speed_kt": 2,
        "wind_gust_kt": None,
        "is_cavok": False,
        "significant_wx": None,
        "qnh_hpa": 1015.0,
        "metar_age_s": 300,
    }
    return {**base, **overrides}


# --- health and routing ------------------------------------------------------


def test_health(client: TestClient) -> None:
    assert client.get("/v1/health").json() == {"status": "ok"}


def test_unknown_airport_is_404_not_an_empty_timeline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty 200 would be indistinguishable from "this airport had no
    arrivals", which is a different and far more interesting statement."""
    stub_rows(monkeypatch, lambda sql: [])
    response = client.get(f"/v1/airports/LFPG/intervals?day={DAY}")
    assert response.status_code == 404
    assert "LFPG" in response.json()["detail"]


def test_airport_code_is_case_insensitive(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_rows(monkeypatch, lambda sql: [interval_row()])
    assert client.get(f"/v1/airports/eham/intervals?day={DAY}").json()["airport_icao"] == "EHAM"


def test_missing_day_is_rejected(client: TestClient) -> None:
    assert client.get("/v1/airports/EHAM/intervals").status_code == 422


def test_malformed_day_is_rejected(client: TestClient) -> None:
    assert client.get("/v1/airports/EHAM/intervals?day=not-a-date").status_code == 422


# --- the timeline ------------------------------------------------------------


def test_timeline_shape(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_rows(monkeypatch, lambda sql: [interval_row(), interval_row(arrivals_landed=17)])
    body = client.get(f"/v1/airports/EHAM/intervals?day={DAY}").json()
    assert body["totals"]["arrivals_landed"] == 30
    assert len(body["intervals"]) == 2
    assert body["provenance"]["reference_corpus_version"] == "ac8245adda782f4e"


def test_timeline_nulls_survive_json_serialisation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rule has to hold through the wire format, not just in Python. A
    serialiser that drops nulls hands the UI a missing key, which is where
    `?? 0` gets written."""
    stub_rows(
        monkeypatch,
        lambda sql: [interval_row(mean_additional_asma_s=None, metar_matched=False)],
    )
    interval = client.get(f"/v1/airports/EHAM/intervals?day={DAY}").json()["intervals"][0]
    assert "mean_additional_asma_s" in interval
    assert interval["mean_additional_asma_s"] is None
    assert interval["weather"]["matched"] is False
    assert interval["weather"]["visibility_m"] is None


def test_day_with_no_arrivals_returns_empty_not_zeroes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_rows(monkeypatch, lambda sql: [])
    body = client.get("/v1/airports/EHAM/intervals?day=2022-01-01").json()
    assert body["intervals"] == []
    assert body["totals"]["asma_coverage"] is None


def test_state_returns_the_latest_interval(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_rows(
        monkeypatch,
        lambda sql: [
            interval_row(interval_start=datetime(2022, 6, 27, 6, 0, tzinfo=UTC)),
            interval_row(interval_start=datetime(2022, 6, 27, 21, 45, tzinfo=UTC)),
        ],
    )
    body = client.get(f"/v1/airports/EHAM/state?day={DAY}").json()
    assert body["latest"]["interval_start"].startswith("2022-06-27T21:45")


# --- flights -----------------------------------------------------------------


def test_flight_id_must_be_a_uuid(client: TestClient) -> None:
    """Rejected before it reaches SQL."""
    assert client.get("/v1/flights/not-a-uuid").status_code == 400


def test_unknown_flight_is_404(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_rows(monkeypatch, lambda sql: [])
    response = client.get("/v1/flights/03253b31-902f-5de9-ac62-7778b9c7afb9")
    assert response.status_code == 404


def test_flight_detail_includes_events_and_asma(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    leg = {
        "leg_id": "03253b31-902f-5de9-ac62-7778b9c7afb9",
        "icao24": "484559",
        "callsign_mode": "KLM123",
        "first_seen": datetime(2022, 6, 27, 13, 0, tzinfo=UTC),
        "last_seen": datetime(2022, 6, 27, 14, 30, tzinfo=UTC),
        "n_observations": 420,
        "max_gap_s": 40,
        "coverage_ratio": 0.97,
        "ades_icao": "EHAM",
    }
    event = {
        "event_type": "touchdown",
        "event_time": datetime(2022, 6, 27, 14, 21, tzinfo=UTC),
        "latitude": 52.36,
        "longitude": 4.71,
        "detection_method": "descent_termination",
        "confidence": 0.98,
        "runway_ident": "18R",
        "runway_physical": "18R/36L",
        "runway_reason": "ok",
    }
    asma = {
        "status": "ok",
        "transit_s": 1931.7,
        "additional_asma_s": 1200.0,
        "reference_s": 731.7,
        "reference_sample_n": 191,
        "reference_grouping": "airport_sector_runway",
        "reference_is_fallback": False,
        "entry_sector": 5,
    }

    def responder(sql: str) -> list[dict]:
        if "flight_leg" in sql:
            return [leg]
        if "flight_event" in sql:
            return [event]
        return [asma]

    stub_rows(monkeypatch, responder)
    body = client.get(f"/v1/flights/{leg['leg_id']}").json()
    assert body["callsign"] == "KLM123"
    assert body["events"][0]["runway_ident"] == "18R"
    assert body["asma"]["transit_s"] == pytest.approx(1931.7)
    assert body["asma"]["reference_is_fallback"] is False
    assert body["coverage_ratio"] == pytest.approx(0.97)


def test_trajectory_reports_gaps(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    leg = {
        "leg_id": "03253b31-902f-5de9-ac62-7778b9c7afb9",
        "icao24": "484559",
        "first_seen": datetime(2022, 6, 27, 13, 0, tzinfo=UTC),
        "last_seen": datetime(2022, 6, 27, 14, 30, tzinfo=UTC),
        "max_gap_s": 620,
        "coverage_ratio": 0.71,
    }
    point = {
        "event_time": datetime(2022, 6, 27, 13, 0, tzinfo=UTC),
        "latitude": 52.9,
        "longitude": 4.7,
        "baro_altitude_m": 3000.0,
        "velocity_ms": 180.0,
        "vertical_rate_ms": -5.0,
        "on_ground": False,
    }
    stub_rows(monkeypatch, lambda sql: [leg] if "flight_leg" in sql else [point])
    body = client.get(f"/v1/flights/{leg['leg_id']}/trajectory").json()
    assert body["max_gap_s"] == 620
    assert body["coverage_ratio"] == pytest.approx(0.71)
    assert body["n_points"] == 1


# --- validation --------------------------------------------------------------


def test_validation_summary_groups_and_gates(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = [
        {
            "tier": "B1",
            "day": date(2022, 6, 20),
            "scope": "EDDK",
            "metric": "ratio_nm",
            "value": 0.8431,
            "n": 172,
            "passed": False,
            "method_version": "tier-b1-v1",
            "computed_at": datetime(2026, 9, 5, 10, 0, tzinfo=UTC),
        },
        {
            "tier": "B1",
            "day": date(2022, 6, 20),
            "scope": "EHAM",
            "metric": "ratio_nm",
            "value": 0.9735,
            "n": 662,
            "passed": True,
            "method_version": "tier-b1-v1",
            "computed_at": datetime(2026, 9, 5, 10, 0, tzinfo=UTC),
        },
    ]
    stub_rows(monkeypatch, lambda sql: rows)
    body = client.get("/v1/validation/summary").json()
    assert body["tiers"][0]["gate_passed"] is False
    assert body["caveats"]


def test_validation_caveats_are_present_even_with_no_results(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_rows(monkeypatch, lambda sql: [])
    body = client.get("/v1/validation/summary").json()
    assert body["tiers"] == []
    assert len(body["caveats"]) >= 3


# --- the read-only guarantee -------------------------------------------------


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_no_write_methods_are_exposed(client: TestClient, method: str) -> None:
    """The API is read-only. An import contract stops it reaching a write path;
    this stops it offering one."""
    response = getattr(client, method)(f"/v1/airports/EHAM/intervals?day={DAY}")
    assert response.status_code == 405


def test_openapi_declares_only_get_operations(client: TestClient) -> None:
    spec = client.get("/openapi.json").json()
    verbs = {verb for path in spec["paths"].values() for verb in path}
    assert verbs == {"get"}


def test_validation_query_takes_the_latest_whole_row(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REGRESSION, twice.

    `validation_result` is insert-only, so re-running validation leaves several
    rows per metric and serving all of them showed one metric twice with
    contradictory verdicts.

    The obvious fix, argMax, was the WRONG one: it skips NULLs, so a metric
    whose verdict was corrected TO null kept its old non-null verdict forever --
    a median of 0.983 went on rendering as "fail" after the gate was removed
    from it. LIMIT BY takes the whole latest row, nulls included.
    """
    seen: list[str] = []

    def responder(sql: str) -> list[dict]:
        seen.append(sql)
        return []

    stub_rows(monkeypatch, responder)
    client.get("/v1/validation/summary")
    sql = " ".join(seen)
    assert "LIMIT 1 BY" in sql, "validation must take the latest whole row per metric"
    assert "argMax" not in sql, "argMax skips NULLs and would resurrect stale verdicts"


def test_null_verdict_is_preserved_not_inherited(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A descriptive metric must render without a verdict even when other
    metrics in the same tier carry one."""
    rows = [
        {
            "tier": "B1",
            "day": date(2022, 6, 20),
            "scope": "all",
            "metric": "median_ratio_nm",
            "value": 0.9827,
            "n": 4,
            "passed": None,
            "method_version": "tier-b1-v1",
            "computed_at": datetime(2026, 9, 5, 12, 0, tzinfo=UTC),
        },
        {
            "tier": "B1",
            "day": date(2022, 6, 20),
            "scope": "EDDK",
            "metric": "ratio_nm",
            "value": 0.8431,
            "n": 172,
            "passed": False,
            "method_version": "tier-b1-v1",
            "computed_at": datetime(2026, 9, 5, 12, 0, tzinfo=UTC),
        },
    ]
    stub_rows(monkeypatch, lambda sql: rows)
    body = client.get("/v1/validation/summary").json()
    metrics = {m["metric"]: m["passed"] for m in body["tiers"][0]["metrics"]}
    assert metrics["median_ratio_nm"] is None
    assert metrics["ratio_nm"] is False
    assert body["tiers"][0]["gate_passed"] is False


# --- arrivals, runways, search ------------------------------------------------


def arrival_row(**overrides: object) -> dict:
    base = {
        "leg_id": "03253b31-902f-5de9-ac62-7778b9c7afb9",
        "icao24": "484559",
        "callsign": "KLM90Z",
        "touchdown_time": datetime(2022, 6, 27, 14, 21, tzinfo=UTC),
        "detection_method": "descent_termination",
        "confidence": 0.97,
        "runway_ident": "18R",
        "runway_physical": "18R/36L",
        "runway_reason": "ok",
        "asma_status": "ok",
        "transit_s": 1020.6,
        "additional_asma_s": 241.8,
        "entry_sector": 5,
    }
    return {**base, **overrides}


def test_arrivals_returns_leg_ids_that_can_be_opened(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The whole point of the endpoint: the Airport screen can link to a flight
    instead of asking a user to paste a UUID."""
    stub_rows(monkeypatch, lambda sql: [arrival_row()])
    body = client.get(f"/v1/airports/EHAM/arrivals?day={DAY}").json()
    assert body["returned"] == 1
    assert body["arrivals"][0]["leg_id"] == "03253b31-902f-5de9-ac62-7778b9c7afb9"
    assert body["arrivals"][0]["callsign"] == "KLM90Z"


def test_arrivals_keeps_landings_that_produced_no_transit(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A landing with no ASMA entry must still be listed, with the reason -- a
    shortfall between "arrivals" and "arrivals shown" invites the reader to
    guess the flattering explanation."""
    stub_rows(
        monkeypatch,
        lambda sql: [
            arrival_row(asma_status="no_asma_entry", transit_s=None, additional_asma_s=None)
        ],
    )
    row = client.get(f"/v1/airports/EHAM/arrivals?day={DAY}").json()["arrivals"][0]
    assert row["asma_status"] == "no_asma_entry"
    assert row["transit_s"] is None
    assert row["additional_asma_s"] is None


def test_arrivals_renders_an_abstained_runway_as_null_with_a_reason(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_rows(
        monkeypatch,
        lambda sql: [
            arrival_row(runway_ident="", runway_physical="", runway_reason="margin_too_small")
        ],
    )
    row = client.get(f"/v1/airports/EHAM/arrivals?day={DAY}").json()["arrivals"][0]
    assert row["runway_ident"] is None
    assert row["runway_reason"] == "margin_too_small"


def test_arrivals_reports_truncation_explicitly(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A silently clipped list is how a table starts under-reporting an airport.
    The handler over-fetches by one so it can say so."""
    stub_rows(monkeypatch, lambda sql: [arrival_row() for _ in range(3)])
    body = client.get(f"/v1/airports/EHAM/arrivals?day={DAY}&limit=2").json()
    assert body["returned"] == 2
    assert body["truncated"] is True


def test_arrivals_rejects_an_unknown_airport(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_rows(monkeypatch, lambda sql: [])
    assert client.get(f"/v1/airports/LFPG/arrivals?day={DAY}").status_code == 404


def test_runway_geometry_does_not_claim_clickhouse_provenance(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE honesty check for this endpoint. Runway geometry is read from the
    OurAirports snapshot; a response inheriting the default "clickhouse" source
    would be a false traceability claim in the one project that cannot afford
    one."""
    body = client.get("/v1/airports/EHAM/runways").json()
    assert body["provenance"]["source"] == "ourairports-snapshot"
    assert body["provenance"]["source"] != "clickhouse"


def test_runway_geometry_returns_both_thresholds(client: TestClient) -> None:
    body = client.get("/v1/airports/EHAM/runways").json()
    assert body["runways"], "EHAM has six runways in the snapshot"
    first = body["runways"][0]
    for field in ("le_latitude", "le_longitude", "he_latitude", "he_longitude", "length_m"):
        assert isinstance(first[field], float)


def test_airports_now_carry_their_identity(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`name` was declared from the start and never populated -- every airport
    rendered as a bare ICAO code."""
    stub_rows(monkeypatch, lambda sql: [])
    body = client.get("/v1/airports").json()
    eham = next(a for a in body if a["airport_icao"] == "EHAM")
    assert eham["name"]
    assert eham["iso_country"] == "NL"
    assert eham["iata"] == "AMS"


def test_search_rejects_unsafe_input_without_touching_the_database(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The API's standing invariant is that no free text reaches the database.
    A term outside the safe alphabet must return empty, not a query."""
    queries: list[str] = []
    stub_rows(monkeypatch, lambda sql: queries.append(sql) or [])
    body = client.get("/v1/search?q=' OR 1=1--").json()
    assert body["hits"] == []
    assert not queries, "an unsafe term must never reach the database"


def test_search_finds_an_airport_by_code(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_rows(monkeypatch, lambda sql: [])
    hits = client.get("/v1/search?q=EHAM").json()["hits"]
    assert any(h["kind"] == "airport" and h["params"]["airport"] == "EHAM" for h in hits)


def test_search_hits_carry_navigation_parameters(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A hit that cannot be navigated to is decoration."""
    stub_rows(monkeypatch, lambda sql: [])
    for hit in client.get("/v1/search?q=AMS").json()["hits"]:
        assert hit["screen"] in {"airport", "flight", "validation"}
        assert hit["params"]


def test_ready_requires_data(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_rows(monkeypatch, lambda sql: [])
    assert client.get("/v1/ready").status_code == 503
    assert client.get("/v1/health").status_code == 200


def test_ready_reports_populated_mart(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    stub_rows(monkeypatch, lambda sql: [interval_row()])
    assert client.get("/v1/ready").json() == {"status": "ready"}


def test_database_failure_is_actionable_and_redacted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unavailable() -> None:
        raise main.ClickHouseError("internal database details")

    monkeypatch.setattr(main, "_client", unavailable)
    response = client.get("/v1/airports")
    assert response.status_code == 503
    assert "local-replay.md" in response.text
    assert "internal database details" not in response.text
