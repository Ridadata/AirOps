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

from airops.contracts.adapter import BoundingBox, ParseStats
from airops.contracts.arrow_schema import CANONICAL_SCHEMA, QUARANTINE_SCHEMA
from airops.contracts.models import Source

# Columns as they appear in the archive CSV, in order.
RAW_COLUMNS = [
    "time",
    "icao24",
    "lat",
    "lon",
    "velocity",
    "heading",
    "vertrate",
    "callsign",
    "onground",
    "alert",
    "spi",
    "squawk",
    "baroaltitude",
    "geoaltitude",
    "lastposupdate",
    "lastcontact",
]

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
        """Normalise one raw batch. Returns (canonical, quarantined, n_bbox_filtered,
        n_quarantined, reasons).

        Order matters: bbox filtering comes FIRST because it discards ~97% of rows,
        and there is no point validating rows we are about to throw away. Rows
        outside the bbox are 'filtered', not 'quarantined' -- they are valid data
        that is simply out of scope, and conflating the two would make the
        quarantine table meaningless.
        """
        n_in = raw.height

        # 1. bbox filter (cheap, discards ~97%). Rows with null position cannot be
        #    bbox-tested; they are quarantined below rather than silently dropped.
        has_pos = raw["lat"].is_not_null() & raw["lon"].is_not_null()
        in_bbox = (
            has_pos
            & (raw["lat"] >= bbox.lat_min)
            & (raw["lat"] <= bbox.lat_max)
            & (raw["lon"] >= bbox.lon_min)
            & (raw["lon"] <= bbox.lon_max)
        )
        # Out-of-scope = has a position, but not ours.
        n_bbox_filtered = int((has_pos & ~in_bbox).sum())
        candidate = raw.filter(in_bbox | ~has_pos)

        # 2. quarantine rows that cannot become a valid canonical observation.
        reasons: dict[str, int] = {}
        bad_pos = candidate["lat"].is_null() | candidate["lon"].is_null()
        # event_time comes from lastposupdate; without it we do not know WHEN the
        # position was valid, and the whole record is untrustworthy (7.7% of rows).
        bad_time = candidate["lastposupdate"].is_null()
        bad_icao = candidate["icao24"].is_null() | ~candidate["icao24"].str.contains(
            r"^[0-9a-f]{6}$"
        )
        bad_ground = ~candidate["onground"].is_in(["True", "False"])

        quarantine_mask = bad_pos | bad_time | bad_icao | bad_ground

        # Reasons are assigned by PRIORITY so each quarantined row is counted
        # exactly once and the dict sums to rows_quarantined. Counting the masks
        # independently double-counts rows that fail several checks (in this
        # corpus a null position always also has a null lastposupdate), which
        # makes the numbers impossible to reconcile.
        remaining = quarantine_mask
        for label, mask in (
            ("null_lastposupdate", bad_time),
            ("null_position", bad_pos),
            ("invalid_icao24", bad_icao),
            ("invalid_onground", bad_ground),
        ):
            hit = remaining & mask
            c = int(hit.sum())
            if c:
                reasons[label] = c
            remaining = remaining & ~mask

        quarantined = candidate.filter(quarantine_mask)
        good = candidate.filter(~quarantine_mask)

        # Build the quarantine frame with a select on the quarantined rows themselves.
        # Reason is assigned by priority: a row missing lastposupdate is reported as
        # that, even if it also has a null position, so the counts stay interpretable.
        if quarantined.height:
            q_df = quarantined.select(
                pl.lit(_day_from_filename(source_file)).alias("day"),
                pl.lit(source_file).alias("source_file"),
                pl.lit(None, dtype=pl.Int64).alias("line_no"),
                pl.when(pl.col("lastposupdate").is_null())
                .then(pl.lit("null_lastposupdate"))
                .when(pl.col("lat").is_null() | pl.col("lon").is_null())
                .then(pl.lit("null_position"))
                .when(~pl.col("onground").is_in(["True", "False"]))
                .then(pl.lit("invalid_onground"))
                .otherwise(pl.lit("invalid_icao24"))
                .alias("reason"),
                pl.concat_str(
                    [pl.col(c).cast(pl.Utf8).fill_null("") for c in RAW_COLUMNS], separator=","
                ).alias("raw_row"),
                pl.lit(ingested_at).cast(pl.Datetime("ms", "UTC")).alias("ingested_at"),
            )
        else:
            q_df = pl.DataFrame(
                schema={
                    "day": pl.Date,
                    "source_file": pl.Utf8,
                    "line_no": pl.Int64,
                    "reason": pl.Utf8,
                    "raw_row": pl.Utf8,
                    "ingested_at": pl.Datetime("ms", "UTC"),
                }
            )

        # 3. normalise the survivors into the canonical shape.
        canonical = good.select(
            pl.col("icao24"),
            # 8-char space-padded in the archive; empty becomes NULL.
            pl.col("callsign").str.strip_chars().replace("", None).alias("callsign"),
            pl.col("squawk").str.strip_chars().replace("", None).alias("squawk"),
            # THE canonical clock: when the position was valid.
            (pl.col("lastposupdate") * 1000)
            .cast(pl.Int64)
            .cast(pl.Datetime("ms", "UTC"))
            .alias("event_time"),
            # When OpenSky published the state vector (10 s bucket).
            (pl.col("time") * 1000)
            .cast(pl.Int64)
            .cast(pl.Datetime("ms", "UTC"))
            .alias("observed_at"),
            pl.lit(ingested_at).cast(pl.Datetime("ms", "UTC")).alias("ingested_at"),
            pl.col("lat").alias("latitude"),
            pl.col("lon").alias("longitude"),
            pl.col("baroaltitude").cast(pl.Float32).alias("baro_altitude_m"),
            pl.col("geoaltitude").cast(pl.Float32).alias("geo_altitude_m"),
            (pl.col("onground") == "True").alias("on_ground"),
            pl.col("velocity").cast(pl.Float32).alias("velocity_ms"),
            # OpenSky calls this "heading"; its own README says it is track angle.
            pl.col("heading").cast(pl.Float32).alias("true_track_deg"),
            pl.col("vertrate").cast(pl.Float32).alias("vertical_rate_ms"),
            pl.lit(self.source.value).alias("source"),
            pl.lit(source_file).alias("source_file"),
        )

        assert canonical.height + quarantined.height + n_bbox_filtered == n_in
        return canonical, q_df, n_bbox_filtered, quarantined.height, reasons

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
