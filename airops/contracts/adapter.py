"""The source adapter protocol.

Adapters are the ONLY place in the codebase that knows where data came from.
Everything downstream consumes ``CANONICAL_SCHEMA`` batches and must not branch
on ``source`` (ADR-015 / ADR-016).

Adapters yield Arrow ``RecordBatch`` objects rather than rows because the bulk
paths handle millions of records (ADR-021). Single-record inspection is what
``CanonicalObservation`` is for.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Protocol

import pyarrow as pa


@dataclass(frozen=True)
class BoundingBox:
    """Geographic filter applied as early as possible in every adapter."""

    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float

    def contains(self, lat: float, lon: float) -> bool:
        return self.lat_min <= lat <= self.lat_max and self.lon_min <= lon <= self.lon_max


@dataclass
class ParseStats:
    """What happened during a parse. Returned alongside the data so that
    "we ingested N and quarantined M for reasons R" is always answerable.

    Silent dropping is forbidden: rows_in must equal
    rows_out + rows_filtered_bbox + rows_quarantined.
    """

    source_file: str
    rows_in: int = 0
    rows_filtered_bbox: int = 0
    rows_quarantined: int = 0
    rows_out: int = 0
    quarantine_reasons: dict[str, int] | None = None

    def check_conservation(self) -> None:
        """Every input row must be accounted for exactly once."""
        accounted = self.rows_out + self.rows_filtered_bbox + self.rows_quarantined
        if accounted != self.rows_in:
            raise AssertionError(
                f"row conservation violated for {self.source_file}: "
                f"in={self.rows_in} out={self.rows_out} "
                f"bbox_filtered={self.rows_filtered_bbox} quarantined={self.rows_quarantined} "
                f"(accounted={accounted})"
            )


class SourceAdapter(Protocol):
    """Every observation source implements exactly this."""

    name: str

    def local_files(self, day: date) -> list[Path]:
        """Raw artefacts already present on disk for `day`. Fetching is an ops
        concern handled outside the pipeline (see scripts/fetch_day.sh)."""
        ...

    def parse(
        self, path: Path, bbox: BoundingBox
    ) -> Iterator[tuple[pa.RecordBatch, pa.RecordBatch, ParseStats]]:
        """Stream one raw artefact into (canonical_batch, quarantine_batch, stats).

        Must be streaming: never materialise the whole decompressed file.
        """
        ...
