"""Adapter for the OpenSky historical state-vector archive.

Everything source-specific about the historical path lives here. The design is
driven by measurements in docs/measurements/day1_source_inspection.md; the
non-obvious decisions are:

1. The tar holds THREE members (.csv.gz, LICENSE.txt, README.txt), so the CSV is
   extracted by name. Seeking past the tar header and gunzipping "works" on the
   first member and then runs into LICENSE.txt.

2. ``event_time`` comes from ``lastposupdate``, NOT ``time``. OpenSky's own
   README: ``time`` is a 10-second snapshot bucket, and OpenSky "continues
   generating state vectors for 300 seconds after the last contact" -- carrying
   the last known position forward. Using ``time`` would invent observations:
   one position attributed to many instants, i.e. a stationary aircraft.

3. Reading is streamed through ``pyarrow.csv.open_csv`` batch by batch. The
   decompressed hour is 469 MB and only ~2.9% of rows are inside the bbox, so
   filtering per batch keeps peak memory proportional to one batch, not the file.

4. ``squawk`` is forced to string: it is a 4-digit octal code where leading zeros
   are significant ("0626"). Reading it as an integer corrupts it.
"""

from __future__ import annotations

import gzip
import tarfile
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.csv as pacsv

from airops.adapters.normalise import to_canonical
from airops.contracts.adapter import BoundingBox, ParseStats
from airops.contracts.arrow_schema import CANONICAL_SCHEMA, QUARANTINE_SCHEMA
from airops.contracts.models import Source

# Read everything we care about as strings and convert explicitly. Arrow's type
# inference would guess bool for "True"/"False" and int for squawk; both guesses
# are wrong for our purposes and would be silent.
_RAW_TYPES = {
    "time": pa.float64(),
    "icao24": pa.string(),
    "lat": pa.float64(),
    "lon": pa.float64(),
    "velocity": pa.float64(),
    "heading": pa.float64(),
    "vertrate": pa.float64(),
    "callsign": pa.string(),
    "onground": pa.string(),
    "alert": pa.string(),
    "spi": pa.string(),
    "squawk": pa.string(),
    "baroaltitude": pa.float64(),
    "geoaltitude": pa.float64(),
    "lastposupdate": pa.float64(),
    "lastcontact": pa.float64(),
}

READ_BATCH_ROWS = 200_000


def _day_from_filename(name: str) -> date:
    """states_2022-06-27-12.csv.tar -> date(2022, 6, 27).

    The archive filename is the authoritative partition key for quarantined
    rows: a quarantined row may have no usable event_time at all (that is often
    why it was quarantined), so it cannot be partitioned by its own content.
    """
    stem = name.removeprefix("states_")
    return date.fromisoformat(stem[:10])


class OpenSkySampleAdapter:
    """Historical OpenSky state-vector archives -> canonical Arrow batches."""

    name = "opensky_sample"
    source = Source.OPENSKY_SAMPLE

    def __init__(self, root: Path = Path("data/raw/opensky_samples")) -> None:
        self.root = root

    def local_files(self, day: date) -> list[Path]:
        """Archives for `day` that are VERIFIED COMPLETE.

        A file is complete only if it has a sibling `.ok` marker written by the
        fetch script after the downloaded size matched the remote
        Content-Length. Anything else is ignored and reported.

        This is not belt-and-braces. A truncated `.csv.tar` is the genuinely
        dangerous failure: gzip decodes a truncated stream without complaining,
        yielding valid rows up to the cut point, so ingest would silently
        produce a partial hour and every downstream count would be quietly
        wrong. Three such files were produced on Day 1 by an interrupted fetch.
        """
        d = self.root / day.isoformat()
        found = sorted(d.glob(f"states_{day.isoformat()}-*.csv.tar"))
        complete, incomplete = [], []
        for f in found:
            marker = f.with_suffix(f.suffix + ".ok")
            if marker.exists() and marker.read_text().strip() == str(f.stat().st_size):
                complete.append(f)
            else:
                incomplete.append(f)
        if incomplete:
            names = ", ".join(f.name for f in incomplete)
            print(f"  WARNING: ignoring {len(incomplete)} unverified archive(s): {names}")
        return complete

    # -- reading -----------------------------------------------------------

    @staticmethod
    def _csv_member_name(tf: tarfile.TarFile) -> str:
        for m in tf.getmembers():
            if m.name.endswith(".csv.gz"):
                return m.name
        raise ValueError("no .csv.gz member found in archive")

    def _stream_batches(self, path: Path) -> Iterator[pa.RecordBatch]:
        """Yield raw (unconverted) CSV batches without materialising the file."""
        with tarfile.open(path, "r") as tf:
            member = self._csv_member_name(tf)
            raw = tf.extractfile(member)
            if raw is None:
                raise ValueError(f"could not extract {member} from {path}")
            with gzip.GzipFile(fileobj=raw) as gz:
                reader = pacsv.open_csv(
                    gz,
                    read_options=pacsv.ReadOptions(block_size=32 << 20),
                    parse_options=pacsv.ParseOptions(delimiter=","),
                    convert_options=pacsv.ConvertOptions(
                        column_types=_RAW_TYPES,
                        # The archive encodes missing values as empty strings.
                        null_values=[""],
                        strings_can_be_null=True,
                    ),
                )
                yield from reader

    # -- transformation ----------------------------------------------------

    def _to_canonical(
        self, raw: pl.DataFrame, bbox: BoundingBox, source_file: str, ingested_at: datetime
    ) -> tuple[pl.DataFrame, pl.DataFrame, int, int, dict[str, int]]:
        """Delegate to the shared projection -- see airops/adapters/normalise.py.

        The archive contributes one thing the live path cannot: the day for
        quarantined rows comes from the FILENAME, because a row is often
        quarantined precisely for having no usable timestamp of its own.
        """
        return to_canonical(
            raw,
            bbox,
            source_file,
            ingested_at,
            self.source.value,
            _day_from_filename(source_file),
        )

    # -- public ------------------------------------------------------------

    def parse(
        self, path: Path, bbox: BoundingBox
    ) -> Iterator[tuple[pa.RecordBatch, pa.RecordBatch, ParseStats]]:
        source_file = path.name
        ingested_at = datetime.now(UTC).replace(microsecond=0)

        for raw_batch in self._stream_batches(path):
            raw = pl.from_arrow(raw_batch)
            assert isinstance(raw, pl.DataFrame)
            canonical, quarantined, n_bbox, n_quar, reasons = self._to_canonical(
                raw, bbox, source_file, ingested_at
            )
            stats = ParseStats(
                source_file=source_file,
                rows_in=raw.height,
                rows_filtered_bbox=n_bbox,
                rows_quarantined=n_quar,
                rows_out=canonical.height,
                quarantine_reasons=reasons,
            )
            stats.check_conservation()
            yield (
                canonical.to_arrow().cast(CANONICAL_SCHEMA).to_batches()[0]
                if canonical.height
                else pa.RecordBatch.from_pylist([], schema=CANONICAL_SCHEMA),
                quarantined.to_arrow().cast(QUARANTINE_SCHEMA).to_batches()[0]
                if quarantined.height
                else pa.RecordBatch.from_pylist([], schema=QUARANTINE_SCHEMA),
                stats,
            )
