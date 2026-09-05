"""Partition granularity must equal command granularity.

REGRESSION. `weather_observation` was partitioned by MONTH while its loader ran
per day and dropped the partition it was about to rewrite. Loading a second day
of the same month silently destroyed the first -- and silently is the operative
word: dropping a partition that contains more than you meant is a perfectly
valid operation, so nothing failed, nothing warned, and the data was simply
gone. It surfaced only because two days were loaded in a row and the second
count did not add up.

Six call sites each restated the partition-key format independently, which is
what made the mismatch possible in the first place. There is now one mapping,
and these tests hold it against what the migrations actually declare -- so a new
table with a mismatched partition fails the build rather than losing data in
production.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest

from airops.storage.clickhouse import DAY_PARTITION_FORMAT

MIGRATIONS = Path("migrations")

# What each PARTITION BY expression means for a single day's key.
_EXPRESSION_FORMAT = {
    "toYYYYMMDD": "%Y%m%d",
    "toYYYYMM": "%Y%m",
}

_CREATE = re.compile(
    r"CREATE TABLE IF NOT EXISTS\s+airops\.(\w+)(.*?)(?=CREATE TABLE|\Z)",
    re.IGNORECASE | re.DOTALL,
)
_PARTITION = re.compile(r"^\s*PARTITION BY\s+(.+?)\s*$", re.IGNORECASE | re.MULTILINE)


def declared_partitions() -> dict[str, str]:
    """table -> its PARTITION BY expression, as written in the migrations."""
    found: dict[str, str] = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        body = _strip_comments(path.read_text(encoding="utf-8"))
        for table, block in _CREATE.findall(body):
            match = _PARTITION.search(block)
            if match:
                found[table] = match.group(1).strip()
    return found


def _strip_comments(sql: str) -> str:
    """Comments carry the words PARTITION BY in this schema, deliberately, and
    reading them as declarations would make these tests pass on prose."""
    return "\n".join(line.split("--")[0] for line in sql.splitlines())


def expected_format(expression: str) -> str:
    """The day-key format implied by a PARTITION BY expression."""
    if function := re.match(r"(\w+)\s*\(", expression):
        return _EXPRESSION_FORMAT.get(function.group(1), "?")
    # A bare column reference, which for these tables is a Date.
    return "%Y-%m-%d"


def test_every_registered_table_exists_in_the_migrations() -> None:
    declared = declared_partitions()
    missing = set(DAY_PARTITION_FORMAT) - set(declared)
    assert not missing, f"registered but never created: {sorted(missing)}"


# Tables that are partitioned but MUST NOT be day-dropped. `run_ledger` is the
# append-only audit of what every command did; it is deliberately partitioned by
# month, and registering it would arm a per-day drop against the one table whose
# whole purpose is to remember what happened.
NEVER_DAY_DROPPED = {"run_ledger"}


def test_every_partitioned_table_is_registered_or_explicitly_exempt() -> None:
    """A new day-partitioned table without an entry would send the next author
    back to hand-writing a format at the call site -- which is how the original
    defect happened. Exemption has to be deliberate, not accidental."""
    declared = declared_partitions()
    unaccounted = set(declared) - set(DAY_PARTITION_FORMAT) - NEVER_DAY_DROPPED
    assert not unaccounted, f"partitioned but neither registered nor exempt: {sorted(unaccounted)}"


def test_append_only_tables_are_not_registered_for_day_drops() -> None:
    """Registering the audit log would make a routine re-run erase the record of
    previous runs."""
    assert not (NEVER_DAY_DROPPED & set(DAY_PARTITION_FORMAT))


@pytest.mark.parametrize("table", sorted(DAY_PARTITION_FORMAT))
def test_registered_format_matches_the_declared_partition(table: str) -> None:
    expression = declared_partitions()[table]
    assert DAY_PARTITION_FORMAT[table] == expected_format(expression), (
        f"{table} is PARTITION BY {expression} but registered as "
        f"{DAY_PARTITION_FORMAT[table]!r}"
    )


@pytest.mark.parametrize("table", sorted(DAY_PARTITION_FORMAT))
def test_no_day_scoped_table_is_partitioned_coarser_than_a_day(table: str) -> None:
    """THE bug. A monthly partition under a per-day drop destroys every other
    day in the month, without erroring."""
    assert DAY_PARTITION_FORMAT[table] != "%Y%m", (
        f"{table} is partitioned by month but is dropped per day: a re-run "
        "would delete the rest of the month"
    )


def test_a_day_key_round_trips_to_a_single_day() -> None:
    """Two distinct days must produce two distinct keys, or one drop takes both."""
    a, b = date(2022, 6, 20), date(2022, 6, 27)
    for table, fmt in DAY_PARTITION_FORMAT.items():
        assert a.strftime(fmt) != b.strftime(
            fmt
        ), f"{table}: {a} and {b} share a partition key under {fmt!r}"


def test_month_format_would_collide_proving_the_test_has_teeth() -> None:
    """Confirms the check above can actually fail: under a monthly format the
    two corpus Mondays DO collide, which is exactly what went wrong."""
    a, b = date(2022, 6, 20), date(2022, 6, 27)
    assert a.strftime("%Y%m") == b.strftime("%Y%m")
