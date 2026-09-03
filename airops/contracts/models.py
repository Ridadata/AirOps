"""The canonical observation contract.

ONE logical contract, TWO representations:

  * ``CanonicalObservation`` (this file, Pydantic) -- the human-readable
    definition of truth. Used for boundary validation of *samples*, for
    documentation, and for anything where a single record is inspected.

  * ``CANONICAL_SCHEMA`` (arrow_schema.py, PyArrow) -- the bulk representation.
    Used for millions of rows.

They are kept in agreement by ``tests/unit/test_schema_parity.py``. See ADR-021
for why we do not instantiate one Pydantic model per historical row.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field, field_validator


class Source(StrEnum):
    """Where an observation came from.

    Provenance only. No code downstream of the adapter layer may branch on this
    value -- that invariant is what makes the historical and live paths
    interchangeable (ADR-015/016), and it is enforced by the equivalence test.
    """

    OPENSKY_SAMPLE = "opensky_sample"  # historical S3 archive
    OPENSKY_LIVE = "opensky_live"  # live REST collector


class CanonicalObservation(BaseModel):
    """One aircraft state at one instant, normalised across all sources.

    Units are explicit in the field names because the sources disagree:
    OpenSky reports altitude in metres and speed in m/s, while aviation
    convention is feet and knots. We keep SI internally and convert only at the
    presentation edge.
    """

    model_config = {"frozen": True, "extra": "forbid"}

    # --- identity -----------------------------------------------------------
    icao24: str = Field(
        pattern=r"^[0-9a-f]{6}$",
        description="24-bit ICAO transponder address, lowercase hex. Identifies an "
        "AIRFRAME, not a flight. Never a flight identifier on its own.",
    )
    callsign: str | None = Field(
        default=None,
        description="ATC callsign, whitespace-stripped. MAY change mid-flight and is "
        "NOT unique at an instant. Never used as a join or identity key.",
    )
    squawk: str | None = Field(
        default=None,
        description="Transponder code. STRING, not int -- leading zeros are significant "
        "(observed '0626' in the corpus).",
    )

    # --- time (three distinct clocks; see ADR-008) --------------------------
    event_time: datetime = Field(
        description="When the POSITION was valid (UTC). THE canonical clock. "
        "Archive: `lastposupdate`. Live REST: `time_position`.",
    )
    observed_at: datetime = Field(
        description="When the source sampled/published this state (UTC). "
        "Archive: `time` (10s snapshot bucket). Live REST: poll receipt. "
        "`observed_at - event_time` is position staleness.",
    )
    ingested_at: datetime = Field(description="When WE processed the record (UTC).")

    # --- position -----------------------------------------------------------
    latitude: float = Field(ge=-90.0, le=90.0, description="WGS84 degrees")
    longitude: float = Field(ge=-180.0, le=180.0, description="WGS84 degrees")
    baro_altitude_m: float | None = Field(
        default=None,
        description="Barometric altitude in METRES referenced to 1013.25 hPa. This is "
        "PRESSURE altitude, NOT height above the aerodrome. Converting requires QNH.",
    )
    geo_altitude_m: float | None = Field(
        default=None, description="GNSS altitude in METRES above the WGS84 ellipsoid."
    )
    on_ground: bool = Field(
        description="Surface-position indicator from the aircraft. Noisy near touchdown; "
        "never trusted as the sole landing signal."
    )

    # --- kinematics ---------------------------------------------------------
    velocity_ms: float | None = Field(default=None, ge=0.0, description="Ground speed, m/s")
    true_track_deg: float | None = Field(
        default=None,
        ge=0.0,
        lt=360.0,
        description="Track over ground, degrees clockwise from true north",
    )
    vertical_rate_ms: float | None = Field(
        default=None, description="Vertical rate, m/s. Positive = climbing."
    )

    # --- provenance ---------------------------------------------------------
    source: Source
    source_file: str | None = Field(
        default=None, description="Archive file or WAL segment this row came from. Lineage."
    )

    @field_validator("callsign", "squawk", mode="before")
    @classmethod
    def _blank_to_none(cls, v: object) -> object:
        """The corpus encodes missing values as empty strings, and pads callsigns
        to 8 characters with spaces. Normalise both to None."""
        if isinstance(v, str):
            s = v.strip()
            return s or None
        return v
