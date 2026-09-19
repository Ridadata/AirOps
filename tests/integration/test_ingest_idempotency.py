"""Reprocessing the same partition twice must change nothing (DoD 13).

This is the property the whole re-run story rests on. `airops ingest --day D`
is advertised as safe to repeat -- after a crash, after a fix, after a fetch
that turned out to be incomplete -- and "safe to repeat" is worth exactly as
much as a test that repeats it.

It runs against REAL ClickHouse, because the property is not a property of the
Python code. Idempotency here is implemented by dropping and replacing whole
partitions, so what is being tested is the interaction between the partition key,
the drop and the insert. A mock would assert that the code calls the functions
the code calls.

**Safety.** The migrations qualify every table as `airops.`, so there is no
separate test database to hide in. The test therefore uses a day the corpus does
not contain and asserts that day is empty before it writes anything. If someone
later ingests 2022-06-13 for real, this test fails loudly rather than dropping
their partition.

**What "identical" excludes.** `ingested_at` is wall-clock at parse time and is
different on a re-run by definition -- that is what the column is for. Every
other column, and every row, must match.
"""

from __future__ import annotations

import argparse
import gzip
import io
import tarfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import polars as pl
import pytest

from airops.adapters.normalise import RAW_COLUMNS
from airops.cli import __main__ as cli
from airops.storage import clickhouse as ch

pytestmark = pytest.mark.integration

# A Monday the corpus does not contain. The two real days are 2022-06-20 and
# 2022-06-27; this is the week before both.
TEST_DAY = date(2022, 6, 13)
# UTC explicitly. `datetime(...).timestamp()` reads local time, which on a
# CEST machine put every row two hours into the PREVIOUS day -- ingest then
# excluded them all as out-of-partition and stored nothing.
EPOCH = int(datetime(2022, 6, 13, tzinfo=UTC).timestamp())

# Schiphol, inside the configured bbox.
LAT, LON = 52.3086, 4.7642

TABLES = ("obs_state_vector", "quarantine_observation")


def _cell(value: object) -> str:
    return "" if value is None else str(value)


def _row(
    icao24: str,
    offset: int,
    *,
    valid_time: bool = True,
    lat: float = LAT,
    lon: float = LON,
) -> str:
    """One archive CSV line. `valid_time=False` drops lastposupdate, which is
    what makes a row quarantine bait.

    An explicit flag rather than `lastposupdate=None`: None had to mean both
    "use the offset" and "write an empty field", so the row meant to be
    malformed came out perfectly valid and the quarantine assertions all
    measured nothing.
    """
    values = {
        "time": EPOCH + offset,
        "icao24": icao24,
        "lat": lat,
        "lon": lon,
        "velocity": 128.25,
        "heading": 183.5,
        "vertrate": -5.85,
        "callsign": f"{'KLM' + icao24[:3]:<8}",
        "onground": False,
        "alert": False,
        "spi": False,
        "squawk": "0626",
        "baroaltitude": 1200.5,
        "geoaltitude": 1235.0,
        "lastposupdate": EPOCH + offset if valid_time else None,
        "lastcontact": EPOCH + offset,
    }
    return ",".join(_cell(values[c]) for c in RAW_COLUMNS)


def write_archive(root: Path) -> None:
    """A synthetic hour exercising every path ingest has.

    Deliberately not a clean file. Each of these is a branch that could break
    idempotency in its own way, and a fixture containing only well-formed rows
    would prove the easy case only.
    """
    lines = [",".join(RAW_COLUMNS)]
    lines.append(_row("484d97", 10))
    lines.append(_row("4851ad", 20))
    # Same (icao24, event_time) twice: the archive repeats a position across
    # snapshot buckets, and ingest deduplicates. If dedup were order-dependent
    # the two runs could keep different copies.
    lines.append(_row("484d97", 10))
    # A row whose event_time belongs to the PREVIOUS day. Ingest excludes it
    # from this partition; if it did not, re-running D would write into D-1 and
    # a later re-run of D-1 would drop rows D had put there.
    lines.append(_row("48415f", -3600))
    # Outside the bbox: filtered, never stored.
    lines.append(_row("3c6444", 30, lat=40.0, lon=12.0))
    # No lastposupdate: quarantined. This row is the important one -- an early
    # version dropped only obs_state_vector, so a second run DOUBLED the
    # quarantine table while the observation count still looked correct.
    lines.append(_row("484123", 40, valid_time=False))

    directory = root / TEST_DAY.isoformat()
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"states_{TEST_DAY.isoformat()}-00.csv.tar"
    payload = gzip.compress(("\n".join(lines) + "\n").encode("utf-8"))
    with tarfile.open(path, "w") as tf:
        info = tarfile.TarInfo(f"states_{TEST_DAY.isoformat()}-00.csv.gz")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    # The adapter ignores archives with no verified-size marker.
    path.with_suffix(path.suffix + ".ok").write_text(str(path.stat().st_size))


def snapshot(client, table: str) -> pl.DataFrame:
    """Everything stored for the test day, minus the column that must differ.

    Sorted explicitly: MergeTree does not promise row order across inserts, and
    an unsorted comparison would fail for a reason that has nothing to do with
    idempotency.
    """
    column = "event_time" if table == "obs_state_vector" else "day"
    rows = client.query_arrow(
        f"SELECT * FROM {table} WHERE toDate({column}) = %(d)s", {"d": TEST_DAY}
    )
    frame = pl.from_arrow(rows)
    assert isinstance(frame, pl.DataFrame)
    if frame.height == 0:
        return frame
    frame = frame.drop("ingested_at")
    return frame.sort(by=sorted(frame.columns))


@pytest.fixture
def client():
    try:
        connection = ch.connect()
        connection.query("SELECT 1")
    except Exception as exc:  # pragma: no cover - environment dependent
        pytest.skip(f"ClickHouse unavailable: {exc}")

    # Refuse to run if the chosen day holds real data. Better to fail than to
    # drop a partition someone spent an hour ingesting.
    for table, column in (("obs_state_vector", "event_time"), ("quarantine_observation", "day")):
        existing = connection.query(
            f"SELECT count() FROM {table} WHERE toDate({column}) = %(d)s", {"d": TEST_DAY}
        ).result_rows[0][0]
        assert existing == 0, (
            f"{table} already holds {existing} rows for {TEST_DAY}; this test would "
            "drop them. Pick a different TEST_DAY."
        )
    try:
        yield connection
    finally:
        # The previous day is cleaned too. If the out-of-partition guard ever
        # breaks, rows land in D-1 -- and a teardown that only knew about D
        # would leave them there, so the NEXT run of this suite would fail on
        # its own residue rather than on the defect.
        for table in TABLES:
            for day in (TEST_DAY, TEST_DAY - timedelta(days=1)):
                ch.drop_day_partition(connection, table, day)


def ingest_once(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """Run the real ingest command against the synthetic archive."""
    from airops.adapters.opensky_sample import OpenSkySampleAdapter

    monkeypatch.setattr(cli, "OpenSkySampleAdapter", lambda: OpenSkySampleAdapter(root=root))
    args = argparse.Namespace(
        day=TEST_DAY.isoformat(), source="opensky-sample", skip_quarantine=False
    )
    assert cli.cmd_ingest(args) == 0


def test_reprocessing_a_partition_changes_nothing(
    client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """THE idempotency test. Same input twice, identical stored output."""
    root = tmp_path / "archives"
    write_archive(root)

    ingest_once(monkeypatch, root)
    first = {table: snapshot(client, table) for table in TABLES}
    # Without this the test compares two empty frames and passes having proved
    # nothing -- which is exactly what it did on the first run, because a
    # local-time epoch had pushed every row out of the partition.
    assert first["obs_state_vector"].height > 0, "nothing was stored; the test would be vacuous"
    assert first["quarantine_observation"].height > 0, "nothing quarantined; fixture drift"

    ingest_once(monkeypatch, root)
    second = {table: snapshot(client, table) for table in TABLES}

    for table in TABLES:
        assert first[table].equals(second[table]), f"{table} differs after reprocessing"


def test_the_quarantine_table_does_not_double(
    client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """REGRESSION, recorded in cmd_ingest's own comment.

    An early version dropped only obs_state_vector. Re-running then doubled the
    quarantine table while the observation count stayed right -- partial
    idempotency, which is worse than none, because the number a reviewer checks
    is the one that still looks correct.
    """
    root = tmp_path / "archives"
    write_archive(root)

    ingest_once(monkeypatch, root)
    first = snapshot(client, "quarantine_observation").height
    assert first == 1, "fixture drift: expected exactly one quarantined row"

    ingest_once(monkeypatch, root)
    assert snapshot(client, "quarantine_observation").height == first


def test_the_observation_count_is_stable_and_deduplicated(
    client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Six CSV rows in; two observations stored, on both runs.

    One duplicate, one row belonging to the previous day, one outside the bbox
    and one quarantined -- so this number only holds if every exclusion path is
    applied identically the second time.
    """
    root = tmp_path / "archives"
    write_archive(root)

    ingest_once(monkeypatch, root)
    assert snapshot(client, "obs_state_vector").height == 2

    ingest_once(monkeypatch, root)
    assert snapshot(client, "obs_state_vector").height == 2


def test_the_previous_day_is_never_touched(
    client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The out-of-partition row must not land in D-1.

    If ingest wrote it there, re-running D-1 later would drop rows that D had
    inserted -- idempotency per-day would hold while the corpus quietly lost
    data across days.
    """
    root = tmp_path / "archives"
    write_archive(root)
    previous = TEST_DAY - timedelta(days=1)

    before = client.query(
        "SELECT count() FROM obs_state_vector WHERE toDate(event_time) = %(d)s", {"d": previous}
    ).result_rows[0][0]
    ingest_once(monkeypatch, root)
    after = client.query(
        "SELECT count() FROM obs_state_vector WHERE toDate(event_time) = %(d)s", {"d": previous}
    ).result_rows[0][0]

    assert after == before == 0


def test_the_run_ledger_records_both_runs(
    client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The data is idempotent; the AUDIT LOG is not, and must not be.

    Two runs happened. A ledger that collapsed them would lose the fact that the
    partition was rewritten, which is exactly what someone investigating a
    surprising number needs to see.
    """
    root = tmp_path / "archives"
    write_archive(root)

    # RunLedger writes a 'running' row on entry and a terminal row on exit, so
    # a run is two rows. Counting the completed ones is what "both runs were
    # recorded" actually means.
    query = (
        "SELECT countIf(status = 'ok') FROM run_ledger "
        "WHERE command = 'ingest' AND partition_key = %(d)s"
    )
    before = client.query(query, {"d": TEST_DAY.isoformat()}).result_rows[0][0]

    ingest_once(monkeypatch, root)
    ingest_once(monkeypatch, root)

    after = client.query(query, {"d": TEST_DAY.isoformat()}).result_rows[0][0]
    assert after == before + 2
