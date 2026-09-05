"""Persist validation results so they can be served rather than transcribed.

Tier A and Tier B1 previously printed to a terminal and were copied by hand into
a measurement document. A Validation screen built on that would be displaying
numbers a human retyped -- which is precisely the unverifiable claim this
project exists to avoid. Writing them makes the screen a query.

Insert-only. A result is a measurement taken at a point in time against a
specific method version; overwriting it would erase the record of what was
claimed and when, which is the one thing a validation history is for.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

import polars as pl

# 'all' rather than NULL for the pooled scope: it sits in the sorting key, and
# an explicit token is easier to query than a null check.
POOLED_SCOPE = "all"


@dataclass(frozen=True)
class Result:
    """One measured number, with the population behind it."""

    scope: str
    metric: str
    value: float
    n: int
    # Only pre-registered gate criteria carry a verdict. Descriptive metrics
    # leave this NULL rather than inventing a pass/fail for a number that was
    # never a threshold.
    passed: bool | None = None


_SCHEMA: dict[str, Any] = {
    "tier": pl.Utf8,
    "day": pl.Date,
    "scope": pl.Utf8,
    "metric": pl.Utf8,
    "value": pl.Float64,
    "n": pl.UInt64,
    "passed": pl.Boolean,
    "method_version": pl.Utf8,
    "computed_at": pl.Datetime("ms"),
}


def to_frame(
    tier: str,
    day: date,
    results: list[Result],
    method_version: str,
    computed_at: datetime | None = None,
) -> pl.DataFrame:
    """Shape results for `validation_result`. Pure: no client, no clock unless
    one is not supplied."""
    if not results:
        return pl.DataFrame(schema=_SCHEMA)
    stamp = (computed_at or datetime.now(UTC)).replace(tzinfo=None)
    return pl.DataFrame(
        [
            {
                "tier": tier,
                "day": day,
                "scope": r.scope,
                "metric": r.metric,
                "value": float(r.value),
                "n": int(r.n),
                "passed": r.passed,
                "method_version": method_version,
                "computed_at": stamp,
            }
            for r in results
        ],
        schema=_SCHEMA,
    )


def record(
    client: Any,
    tier: str,
    day: date,
    results: list[Result],
    method_version: str,
) -> int:
    """Write results for one tier and day. Returns rows inserted."""
    from airops.storage import clickhouse as ch

    frame = to_frame(tier, day, results, method_version)
    if frame.is_empty():
        return 0
    return int(ch.insert_arrow(client, "validation_result", frame.to_arrow()))
