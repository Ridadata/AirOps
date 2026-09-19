"""One airport-day, replayed twice, byte for byte (DoD 11).

The unit tests cover the rendering rules against a hand-built frame. This one
covers the claim the command actually prints -- *"Re-run to reproduce: an
identical checksum is the determinism claim"* -- against the real corpus, which
means the query, the ordering and ClickHouse's part in it are all included.

Read-only throughout. Replay never writes, so unlike the idempotency suite this
needs no guard against clobbering a partition.
"""

from __future__ import annotations

import argparse
from datetime import date

import pytest

from airops.cli.replay import SPEED_MAX, checksum, cmd_replay, load_timeline
from airops.storage import clickhouse as ch

pytestmark = pytest.mark.integration

# Both corpus Mondays. Parametrised rather than picking one, so a day-specific
# ordering bug cannot hide behind the other.
CORPUS_DAYS = [date(2022, 6, 20), date(2022, 6, 27)]
ICAO = "EHAM"


@pytest.fixture
def client():
    try:
        connection = ch.connect()
        connection.query("SELECT 1")
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"ClickHouse unavailable: {exc}")

    # airport_interval_15m is a dbt mart, NOT a migration. A ClickHouse that has
    # only had `airops migrate` run against it -- which is exactly what CI gets
    # -- does not have this table at all, and every query below would raise
    # UNKNOWN_TABLE rather than skip. Checked once, here, so the reason is
    # stated instead of inferred from a stack trace.
    exists = connection.query(
        "SELECT count() FROM system.tables WHERE database = currentDatabase() "
        "AND name = 'airport_interval_15m'"
    ).result_rows[0][0]
    if not exists:
        pytest.skip("airport_interval_15m not built (run `make dbt`); replay has nothing to read")
    return connection


def stored_days(client) -> set[date]:
    rows = client.query(
        "SELECT DISTINCT toDate(interval_start) FROM airport_interval_15m "
        "WHERE airport_icao = %(icao)s",
        {"icao": ICAO},
    ).result_rows
    return {r[0] for r in rows}


@pytest.mark.parametrize("day", CORPUS_DAYS, ids=lambda d: d.isoformat())
def test_replaying_a_day_twice_gives_the_same_checksum(client, day: date) -> None:
    if day not in stored_days(client):
        pytest.skip(f"{day} not ingested in this environment")

    first = load_timeline(client, ICAO, day)
    second = load_timeline(client, ICAO, day)

    assert first.height > 0, "empty timeline would make this test vacuous"
    assert checksum(first) == checksum(second)
    assert first.equals(second)


def test_two_different_days_do_not_collide(client) -> None:
    """A digest identical across days would mean it was fingerprinting the
    schema rather than the data -- which is how a checksum comes to certify
    nothing while looking like rigour."""
    available = stored_days(client)
    if not set(CORPUS_DAYS) <= available:
        pytest.skip("both corpus days are needed for this comparison")

    digests = {day: checksum(load_timeline(client, ICAO, day)) for day in CORPUS_DAYS}
    assert len(set(digests.values())) == 2


def test_the_command_runs_clean_over_the_corpus(client, capsys: pytest.CaptureFixture[str]) -> None:
    """End to end through cmd_replay, so the argument handling and the metadata
    lookup are exercised rather than just the query."""
    day = next((d for d in CORPUS_DAYS if d in stored_days(client)), None)
    if day is None:
        pytest.skip("no corpus day ingested in this environment")

    args = argparse.Namespace(airport=ICAO, day=day.isoformat(), speed=SPEED_MAX)
    assert cmd_replay(args) == 0

    out = capsys.readouterr().out
    assert "REPLAY OF REAL HISTORICAL DATA" in out
    assert "checksum" in out
    # Lower-case ICAO must reach the same partition; the command upper-cases it.
    args_lower = argparse.Namespace(airport=ICAO.lower(), day=day.isoformat(), speed=SPEED_MAX)
    assert cmd_replay(args_lower) == 0
    assert capsys.readouterr().out == out
