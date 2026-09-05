"""ClickHouse access.

Two things live here and nothing else: applying migrations, and moving Arrow
batches in and out. No business logic -- `airops.core` must never import this
module, and the import-linter contract in pyproject.toml enforces that.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import clickhouse_connect
import pyarrow as pa
from clickhouse_connect.driver.client import Client

DEFAULT_SETTINGS = {
    "host": os.environ.get("CLICKHOUSE_HOST", "localhost"),
    "port": int(os.environ.get("CLICKHOUSE_PORT", "8123")),
    "username": os.environ.get("CLICKHOUSE_USER", "airops"),
    "password": os.environ.get("CLICKHOUSE_PASSWORD", "airops"),
    "database": os.environ.get("CLICKHOUSE_DB", "airops"),
}


def connect(**overrides: Any) -> Client:
    settings = {**DEFAULT_SETTINGS, **overrides}
    return clickhouse_connect.get_client(**settings)


def apply_migrations(client: Client, migrations_dir: Path = Path("migrations")) -> list[str]:
    """Apply every .sql file in order. Statements are idempotent
    (CREATE ... IF NOT EXISTS), so re-running is safe and is the normal case."""
    applied: list[str] = []
    for path in sorted(migrations_dir.glob("*.sql")):
        for stmt in split_statements(path.read_text()):
            client.command(stmt)
        applied.append(path.name)
    return applied


def split_statements(sql: str) -> list[str]:
    """Split a .sql file into executable statements.

    Comments are stripped BEFORE splitting on ';'. Splitting first is the
    obvious approach and it is wrong: a semicolon inside a `--` comment (this
    file's own migration had one, in prose) silently produces a fragment that
    the server then rejects with a baffling syntax error.

    Our DDL contains no string literals with `--` or `;` in them, so line-level
    comment stripping is sufficient here; a general SQL parser is not warranted.
    """
    lines = []
    for line in sql.splitlines():
        idx = line.find("--")
        lines.append(line if idx == -1 else line[:idx])
    return [s.strip() for s in chr(10).join(lines).split(";") if s.strip()]


def insert_arrow(client: Client, table: str, batch: pa.RecordBatch | pa.Table) -> int:
    """Insert an Arrow batch directly.

    clickhouse-connect serialises Arrow to ClickHouse's native format without a
    per-row Python round trip, which is the whole point of keeping the pipeline
    columnar end to end (ADR-021).
    """
    table_obj = batch if isinstance(batch, pa.Table) else pa.Table.from_batches([batch])
    if table_obj.num_rows == 0:
        return 0
    client.insert_arrow(table, table_obj)
    return int(table_obj.num_rows)


def drop_partition(client: Client, table: str, partition: str) -> None:
    """Drop one partition. This is how a re-run becomes idempotent: the whole
    day is removed and rewritten, rather than attempting row-level upserts.

    Prefer `drop_day_partition`, which cannot be handed the wrong key format.
    """
    client.command(f"ALTER TABLE {table} DROP PARTITION {partition!r}")


# How each table's PARTITION BY expression renders ONE DAY as a partition key.
#
# This mapping exists because it went wrong. Every `--day` command drops the
# partition it is about to rewrite, so the partition granularity must equal the
# command granularity. `weather_observation` was partitioned by MONTH while its
# loader dropped per day, and loading a second day of the same month silently
# destroyed the first -- with no error, because dropping a partition that
# contains more than you meant is a perfectly valid operation.
#
# Six call sites each restated the format independently, which is what made the
# mismatch possible. There is now one place to be right, and a test asserts it
# agrees with what the migrations actually declare.
DAY_PARTITION_FORMAT: dict[str, str] = {
    "obs_state_vector": "%Y%m%d",  # toYYYYMMDD(event_time)
    "quarantine_observation": "%Y-%m-%d",  # partitioned by a Date column
    "flight_leg": "%Y%m%d",  # toYYYYMMDD(first_seen)
    "flight_event": "%Y%m%d",  # toYYYYMMDD(event_time)
    "arrival_asma": "%Y%m%d",  # toYYYYMMDD(touchdown_time)
    "weather_observation": "%Y%m%d",  # toYYYYMMDD(observed_at)
    "validation_result": "%Y%m%d",  # toYYYYMMDD(day)
}


def drop_day_partition(client: Client, table: str, day: date) -> None:
    """Drop exactly the partition holding one day of `table`.

    Raises for an unknown table rather than guessing a format: a wrong key
    either fails loudly (good) or drops more than intended (silent data loss),
    and the second is what actually happened.
    """
    try:
        fmt = DAY_PARTITION_FORMAT[table]
    except KeyError:
        raise KeyError(
            f"no partition-key format registered for {table!r}. Add it to "
            "DAY_PARTITION_FORMAT alongside the table's PARTITION BY expression."
        ) from None
    drop_partition(client, table, day.strftime(fmt))


# ---------------------------------------------------------------------------
# run ledger
# ---------------------------------------------------------------------------


class RunLedger:
    """Records what each CLI command did. Replaces an orchestrator's run
    history (ADR-020) -- observable, restartable, auditable, one table."""

    def __init__(self, client: Client, command: str, partition_key: str, method_version: str):
        self.client = client
        self.run_id = uuid.uuid4()
        self.command = command
        self.partition_key = partition_key
        self.method_version = method_version
        self.started_at = datetime.now(UTC).replace(tzinfo=None)

    def __enter__(self) -> RunLedger:
        self._write(status="running", finished=None, counts=(0, 0, 0, 0), notes="")
        return self

    def finish(
        self,
        rows_in: int,
        rows_out: int,
        rows_quarantined: int,
        rows_filtered: int,
        notes: str = "",
    ) -> None:
        self._counts = (rows_in, rows_out, rows_quarantined, rows_filtered)
        self._notes = notes

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        counts = getattr(self, "_counts", (0, 0, 0, 0))
        notes = getattr(self, "_notes", "")
        status = "ok" if exc_type is None else "failed"
        if exc_type is not None:
            notes = f"{type(exc).__name__}: {exc}"[:500]
        self._write(
            status=status,
            finished=datetime.now(UTC).replace(tzinfo=None),
            counts=counts,
            notes=notes,
        )

    def _write(
        self, status: str, finished: datetime | None, counts: tuple[int, int, int, int], notes: str
    ) -> None:
        self.client.insert(
            "run_ledger",
            [
                [
                    self.run_id,
                    self.command,
                    self.partition_key,
                    self.method_version,
                    self.started_at,
                    finished,
                    status,
                    counts[0],
                    counts[1],
                    counts[2],
                    counts[3],
                    notes,
                ]
            ],
            column_names=[
                "run_id",
                "command",
                "partition_key",
                "method_version",
                "started_at",
                "finished_at",
                "status",
                "rows_in",
                "rows_out",
                "rows_quarantined",
                "rows_filtered",
                "notes",
            ],
        )


def iter_batches(client: Client, query: str, batch_size: int = 100_000) -> Iterator[pa.Table]:
    """Stream a query result as Arrow tables."""
    with client.query_arrow_stream(query) as stream:
        for batch in stream:
            yield pa.Table.from_batches([batch]) if isinstance(batch, pa.RecordBatch) else batch
