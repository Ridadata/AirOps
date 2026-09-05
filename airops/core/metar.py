"""METAR decoding.

Lives in `core` rather than beside a source adapter for one reason: IEM's
historical archive and aviationweather.gov's live feed both deliver the SAME raw
METAR text. One parser therefore serves both paths, which is the dual-path
argument applied to weather -- two decoders would drift apart and the drift
would show up as a difference between historical and live results that had
nothing to do with the weather.

Pure: text in, structure out. No network, no clock.

Scope is deliberately what the metrics actually consume -- pressure, wind,
visibility, ceiling, and whether significant weather was reported. METAR is a
much larger format than this (runway visual range, wind shear, trends, remarks)
and decoding fields nothing reads would be untested code carried forever.

Note that QNH is no longer load-bearing for correctness. Touchdown detection
calibrates its own ground reference per leg, which absorbs the pressure setting
without any weather data at all, so the altitude-correction dependency that the
specification anticipated does not exist. Pressure is still decoded because it
is genuine operational context -- a falling QNH is what a low-pressure system
looks like in the data -- but nothing downstream depends on it being present.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

# Groups are anchored on word boundaries because METAR is space-separated and a
# substring match would happily read "Q1015" out of the middle of a remark.
_WIND = re.compile(r"\b(\d{3}|VRB)(\d{2,3})(?:G(\d{2,3}))?KT\b")
_QNH_HPA = re.compile(r"\bQ(\d{4})\b")
_QNH_INHG = re.compile(r"\bA(\d{4})\b")
_VIS_M = re.compile(r"\b(\d{4})\b")
_CLOUD = re.compile(r"\b(FEW|SCT|BKN|OVC|VV)(\d{3})\b")

# Present-weather codes worth surfacing. Intensity/proximity prefixes (-, +, VC)
# are kept because "heavy rain" and "light rain" are different operationally.
_WX = re.compile(
    r"(?:^|\s)((?:[-+]|VC)?(?:MI|BC|PR|DR|BL|SH|TS|FZ)?"
    r"(?:DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PY|PO|SQ|FC|SS|DS)+)(?=\s|$)"
)

# A ceiling is the lowest BROKEN or OVERCAST layer, or vertical visibility. FEW
# and SCT are not ceilings -- treating them as such would report an obstruction
# where an aircraft has a clear view of the runway.
_CEILING_COVERS = ("BKN", "OVC", "VV")

METHOD_VERSION = "metar-v1"

INHG_TO_HPA = 33.8639
CAVOK_VISIBILITY_M = 10_000


@dataclass(frozen=True)
class MetarObservation:
    station: str
    observed_at: datetime
    qnh_hpa: float | None
    wind_dir_deg: int | None
    wind_speed_kt: int | None
    wind_gust_kt: int | None
    visibility_m: int | None
    ceiling_ft: int | None
    is_cavok: bool
    significant_wx: str | None
    raw: str

    @property
    def wind_is_variable(self) -> bool:
        """Direction reported as VRB: speed is known, direction is not."""
        return self.wind_speed_kt is not None and self.wind_dir_deg is None


def _body(raw: str) -> str:
    """Everything before the RMK section.

    Remarks are free-form and carry number groups that look exactly like the
    fields above -- decoding them is how a parser starts reporting a ceiling
    that was never in the observation.
    """
    return raw.split(" RMK", 1)[0]


def parse_metar(raw: str, station: str, observed_at: datetime) -> MetarObservation:
    """Decode one raw METAR.

    The report time comes from the caller rather than the report's own DDHHMMZ
    group, because that group carries no month or year: resolving it needs a
    calendar context the archive already supplies unambiguously.
    """
    text = _body(raw.strip().upper())
    cavok = " CAVOK" in f" {text}"

    qnh: float | None = None
    if m := _QNH_HPA.search(text):
        qnh = float(m.group(1))
    elif m := _QNH_INHG.search(text):
        # US-format altimeter, e.g. A2992 = 29.92 inHg. European stations use Q,
        # but the same parser serves both paths and the live feed is worldwide.
        qnh = round(int(m.group(1)) / 100.0 * INHG_TO_HPA, 1)

    wind_dir = wind_speed = wind_gust = None
    if m := _WIND.search(text):
        wind_dir = None if m.group(1) == "VRB" else int(m.group(1))
        wind_speed = int(m.group(2))
        wind_gust = int(m.group(3)) if m.group(3) else None

    ceiling: int | None = None
    for cover, height in _CLOUD.findall(text):
        if cover in _CEILING_COVERS:
            feet = int(height) * 100
            ceiling = feet if ceiling is None else min(ceiling, feet)

    visibility: int | None = None
    if cavok:
        # CAVOK asserts visibility of 10 km OR MORE. Recording it as exactly
        # 10,000 m is a floor, not a measurement, and the flag is kept alongside
        # so a consumer can tell the two apart.
        visibility = CAVOK_VISIBILITY_M
        ceiling = None
    else:
        # Skip the wind group before looking for a 4-digit visibility, or
        # "08001KT" contributes "0800" and the airport appears fogged in.
        after_wind = text[m.end() :] if (m := _WIND.search(text)) else text
        if v := _VIS_M.search(after_wind):
            visibility = int(v.group(1))

    wx = None if cavok else [w.strip() for w in _WX.findall(text) if w.strip()]

    return MetarObservation(
        station=station,
        observed_at=observed_at,
        qnh_hpa=qnh,
        wind_dir_deg=wind_dir,
        wind_speed_kt=wind_speed,
        wind_gust_kt=wind_gust,
        visibility_m=visibility,
        ceiling_ft=ceiling,
        is_cavok=cavok,
        significant_wx=" ".join(wx) if wx else None,
        raw=raw.strip(),
    )
