"""The bulk (columnar) representation of the canonical observation contract.

This is the SAME logical contract as ``CanonicalObservation``; it exists because
instantiating one Pydantic object per row is the wrong tool for millions of rows
(ADR-021, measured in docs/measurements/pydantic_vs_arrow.md).

Parity with the Pydantic model is asserted by tests/unit/test_schema_parity.py.
"""

from __future__ import annotations

import pyarrow as pa

# Field order here is the physical column order used everywhere downstream.
CANONICAL_SCHEMA: pa.Schema = pa.schema(
    [
        pa.field("icao24", pa.string(), nullable=False),
        pa.field("callsign", pa.string(), nullable=True),
        pa.field("squawk", pa.string(), nullable=True),
        pa.field("event_time", pa.timestamp("ms", tz="UTC"), nullable=False),
        pa.field("observed_at", pa.timestamp("ms", tz="UTC"), nullable=False),
        pa.field("ingested_at", pa.timestamp("ms", tz="UTC"), nullable=False),
        pa.field("latitude", pa.float64(), nullable=False),
        pa.field("longitude", pa.float64(), nullable=False),
        pa.field("baro_altitude_m", pa.float32(), nullable=True),
        pa.field("geo_altitude_m", pa.float32(), nullable=True),
        pa.field("on_ground", pa.bool_(), nullable=False),
        pa.field("velocity_ms", pa.float32(), nullable=True),
        pa.field("true_track_deg", pa.float32(), nullable=True),
        pa.field("vertical_rate_ms", pa.float32(), nullable=True),
        pa.field("source", pa.string(), nullable=False),
        pa.field("source_file", pa.string(), nullable=True),
    ]
)

# Rows that cannot be coerced into CANONICAL_SCHEMA are not dropped: they are
# written here with a reason, so "we ingested N and quarantined M" is always
# answerable. See ADR-016 / spec 26.2 -- validation never silently discards.
QUARANTINE_SCHEMA: pa.Schema = pa.schema(
    [
        pa.field("day", pa.date32(), nullable=False),
        pa.field("source_file", pa.string(), nullable=False),
        pa.field("line_no", pa.int64(), nullable=True),
        pa.field("reason", pa.string(), nullable=False),
        pa.field("raw_row", pa.string(), nullable=False),
        pa.field("ingested_at", pa.timestamp("ms", tz="UTC"), nullable=False),
    ]
)

# Documented, intentional representation differences between the two encodings.
# These are the cases where Python and Arrow types cannot map literally 1:1.
REPRESENTATION_NOTES: dict[str, str] = {
    "source": (
        "Pydantic: Source(str, Enum) for exhaustiveness. Arrow: plain string. "
        "Arrow's dictionary<string> would be the closer analogue but complicates "
        "concatenation of batches with differing dictionaries, so we store the "
        "string and let ClickHouse apply LowCardinality on the storage side."
    ),
    "baro_altitude_m": (
        "Pydantic: float (Python float = C double). Arrow: float32. ADS-B barometric "
        "altitude is quantised to 25 ft (~7.6 m); float32 gives ~7 significant digits, "
        "far beyond the sensor's precision. Halves the column's memory."
    ),
    "geo_altitude_m": "As baro_altitude_m.",
    "velocity_ms": "As baro_altitude_m: sensor precision does not justify float64.",
    "true_track_deg": "As baro_altitude_m.",
    "vertical_rate_ms": "As baro_altitude_m.",
    "latitude": (
        "Kept float64 deliberately. float32 gives ~1.5 m resolution at these latitudes, "
        "which is a meaningful fraction of runway-assignment tolerance (perpendicular "
        "distance thresholds are in the tens of metres)."
    ),
    "longitude": "As latitude.",
    "event_time": (
        "Pydantic: datetime (microsecond precision). Arrow: timestamp('ms'). The source "
        "publishes millisecond precision at best (e.g. lastposupdate=...198.674), so "
        "milliseconds lose nothing real."
    ),
    "observed_at": "As event_time.",
    "ingested_at": "As event_time.",
}
