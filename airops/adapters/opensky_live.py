"""Adapter for the OpenSky live REST collector.

The live path is deliberately shaped like the historical one: a collector writes
raw artefacts to disk, and this adapter parses them offline. Fetching is an ops
concern (``services.collector``), exactly as it is for the
archive, which is what keeps ``parse`` pure, replayable and testable without a
network.

What the REST API gives us, and how it differs from the archive:

1. ``/states/all`` returns positional arrays, not named columns. The index map
   below is the whole contract, and it is easy to get wrong in one specific way:
   the archive is (lat, lon) while the API is **(lon, lat)** -- indices 5 and 6,
   in that order. A swap here would put every aircraft in the wrong hemisphere
   and still parse cleanly, so it has its own regression test.

2. ``time_position`` (index 3) is the same quantity the archive calls
   ``lastposupdate``: the instant the position was last valid. It -- not the
   response's ``time`` -- is the canonical clock, for the same reason as in the
   archive: ``time`` is a snapshot bucket, and OpenSky carries a position
   forward for up to 300 s after last contact. Using it would invent
   observations.

3. Units already agree. Altitudes are metres, velocity and vertical rate are
   m/s, track is degrees -- identical to the archive. There is no conversion on
   this path, which is a precondition for the equivalence test rather than a
   happy accident.

4. **``time_position`` is an integer.** The archive's ``lastposupdate`` is a
   float carrying sub-second precision. The live path therefore has ~1 s
   timestamp resolution where the archive has milliseconds. This is a real,
   permanent difference in fidelity between the two sources; it is recorded in
   docs/measurements/live_path_equivalence.md rather than papered over.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pyarrow as pa

from airops.adapters.normalise import RAW_COLUMNS, to_canonical
from airops.contracts.adapter import BoundingBox, ParseStats
from airops.contracts.arrow_schema import CANONICAL_SCHEMA, QUARANTINE_SCHEMA
from airops.contracts.models import Source
from airops.contracts.spool import read_frames, sealed_segments, segment_day_hour

# The positional contract of OpenSky's /states/all state vector. Named here once
# so that no other line in this file contains a bare integer index.
IDX_ICAO24 = 0
IDX_CALLSIGN = 1
IDX_TIME_POSITION = 3
IDX_LAST_CONTACT = 4
IDX_LONGITUDE = 5
IDX_LATITUDE = 6
IDX_BARO_ALTITUDE = 7
IDX_ON_GROUND = 8
IDX_VELOCITY = 9
IDX_TRUE_TRACK = 10
IDX_VERTICAL_RATE = 11
IDX_GEO_ALTITUDE = 13
IDX_SQUAWK = 14
IDX_SPI = 15

# A state vector shorter than this is truncated and cannot be read positionally.
MIN_STATE_FIELDS = IDX_SPI + 1

# Rows accumulated before a batch is emitted. Matches the archive adapter's
# intent -- bound peak memory to one batch, not one file.
BATCH_ROWS = 200_000


def _field(state: list[object], index: int) -> object:
    """Positional read that tolerates the optional trailing fields.

    OpenSky appends ``category`` (index 17) only on some deployments, so vectors
    legitimately vary in length at the tail. Reading past the end returns None
    -- which flows into the normal quarantine rules -- instead of raising and
    killing the whole segment for one malformed line.
    """
    return state[index] if index < len(state) else None


def _to_raw_frame(states: list[list[object]], snapshot_time: float) -> pl.DataFrame:
    """One API response's state vectors -> the shared intermediate columns.

    This is the adapter's entire job. Everything after it is the same code the
    archive runs, which is what makes the two paths equivalent by construction
    rather than by coincidence.
    """
    rows: list[dict[str, object]] = []
    for state in states:
        on_ground = _field(state, IDX_ON_GROUND)
        spi = _field(state, IDX_SPI)
        rows.append(
            {
                # The snapshot bucket, mirroring the archive's `time` column.
                "time": snapshot_time,
                "icao24": _field(state, IDX_ICAO24),
                "lat": _field(state, IDX_LATITUDE),
                "lon": _field(state, IDX_LONGITUDE),
                "velocity": _field(state, IDX_VELOCITY),
                # The archive column is called `heading` but holds track angle;
                # the API names the same quantity honestly.
                "heading": _field(state, IDX_TRUE_TRACK),
                "vertrate": _field(state, IDX_VERTICAL_RATE),
                "callsign": _field(state, IDX_CALLSIGN),
                # The archive encodes these as the strings "True"/"False"; JSON
                # gives real booleans. The intermediate is the archive's, so the
                # booleans are rendered into it -- a null stays null so that a
                # missing flag is quarantined rather than silently read as False.
                "onground": None if on_ground is None else str(bool(on_ground)),
                # Not carried in the canonical schema; present so the quarantine
                # `raw_row` reconstruction covers every intermediate column.
                "alert": None,
                "spi": None if spi is None else str(bool(spi)),
                "squawk": _field(state, IDX_SQUAWK),
                "baroaltitude": _field(state, IDX_BARO_ALTITUDE),
                "geoaltitude": _field(state, IDX_GEO_ALTITUDE),
                # THE canonical clock. Same quantity as the archive's
                # lastposupdate, one second of resolution instead of a
                # millisecond.
                "lastposupdate": _field(state, IDX_TIME_POSITION),
                "lastcontact": _field(state, IDX_LAST_CONTACT),
            }
        )

    schema = {
        "time": pl.Float64,
        "icao24": pl.Utf8,
        "lat": pl.Float64,
        "lon": pl.Float64,
        "velocity": pl.Float64,
        "heading": pl.Float64,
        "vertrate": pl.Float64,
        "callsign": pl.Utf8,
        "onground": pl.Utf8,
        "alert": pl.Utf8,
        "spi": pl.Utf8,
        "squawk": pl.Utf8,
        "baroaltitude": pl.Float64,
        "geoaltitude": pl.Float64,
        "lastposupdate": pl.Float64,
        "lastcontact": pl.Float64,
    }
    if not rows:
        return pl.DataFrame(schema=schema)
    return pl.DataFrame(rows, schema=schema).select(RAW_COLUMNS)


class OpenSkyLiveAdapter:
    """Collected live state vectors -> canonical Arrow batches."""

    name = "opensky_live"
    source = Source.OPENSKY_LIVE

    def __init__(self, root: Path = Path("data/raw/opensky_live")) -> None:
        self.root = root

    def local_files(self, day: date) -> list[Path]:
        """SEALED segments whose data falls on `day`.

        A `.ok` marker is required, exactly as the archive adapter requires one.
        An earlier version of this method argued the opposite -- that a
        line-delimited segment needs no completeness marker because a torn write
        only ever costs the final line. That argument was wrong in a specific
        way: a collector killed mid-write and then RESTARTED appended straight
        onto the fragment, leaving an unreadable record in the middle of the
        file where a reader skipped it silently. Sealing is now how "finished"
        is known, and an open segment is never read.

        The day is taken from each segment's first record rather than from its
        filename, because a segment is named by sequence and may span an hour
        boundary.
        """
        sealed = sealed_segments(self.root)
        wanted = day.isoformat()
        return [s for s in sealed if segment_day_hour(s)[0] == wanted]

    def _stream_raw_frames(self, data: bytes) -> Iterator[pl.DataFrame]:
        """Yield intermediate frames without materialising the segment.

        Responses are accumulated until BATCH_ROWS, so one enormous segment
        costs one batch of memory rather than its whole decoded self.
        """
        pending: list[list[object]] = []
        pending_time: float | None = None

        # read_frames stops at the first frame that does not verify, so a torn
        # tail costs that record and nothing before it. A sealed segment should
        # never be damaged -- the seal marker agrees with the byte count -- but
        # reading defensively costs nothing and the alternative is trusting a
        # file this process did not write.
        records, _ = read_frames(data)
        for raw_record in records:
            try:
                payload = json.loads(raw_record)
            except json.JSONDecodeError:
                continue
            snapshot_time = float(payload.get("time") or 0.0)
            states = payload.get("states") or []
            # Every state in one response shares that response's snapshot
            # time, so a batch may only span responses with the same value
            # if we track it per row -- which _to_raw_frame does by taking
            # the time as an argument. Flush when the time changes so each
            # frame is internally consistent.
            if pending and pending_time != snapshot_time:
                yield _to_raw_frame(pending, pending_time or 0.0)
                pending = []
            pending_time = snapshot_time
            pending.extend(states)

            if len(pending) >= BATCH_ROWS:
                yield _to_raw_frame(pending, snapshot_time)
                pending = []

        if pending:
            yield _to_raw_frame(pending, pending_time or 0.0)

    def parse(
        self, path: Path, bbox: BoundingBox
    ) -> Iterator[tuple[pa.RecordBatch, pa.RecordBatch, ParseStats]]:
        source_file = path.name
        ingested_at = datetime.now(UTC).replace(microsecond=0)
        # Read once. The day is derived from the first record rather than the
        # filename: a segment is named by SEQUENCE, so its name says nothing
        # about which day it observed.
        data = path.read_bytes()
        day = date.fromisoformat(segment_day_hour(path, data)[0])

        for raw in self._stream_raw_frames(data):
            canonical, quarantined, n_bbox, n_quar, reasons = to_canonical(
                raw, bbox, source_file, ingested_at, self.source.value, day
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
