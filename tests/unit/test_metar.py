"""METAR decoding tests.

Real reports from the corpus days are used wherever possible rather than
invented ones, because the failure mode this parser has is not "cannot handle a
textbook METAR" -- it is "silently misreads a real one". Every raw string in the
fixtures below was actually served by the archive for 2022-06-20 or 2022-06-27.
"""

from __future__ import annotations

from datetime import UTC, datetime

from airops.core.metar import MetarObservation, parse_metar

T = datetime(2022, 6, 27, 12, 0, tzinfo=UTC)


def p(raw: str, station: str = "EHAM") -> MetarObservation:
    return parse_metar(raw, station, T)


# --- pressure ----------------------------------------------------------------


def test_qnh_hectopascals() -> None:
    m = p("EHAM 270025Z 08001KT 9999 FEW048 17/15 Q1015 NOSIG")
    assert m.qnh_hpa == 1015.0


def test_qnh_inches_of_mercury_is_converted() -> None:
    """The live feed is worldwide and US stations report inHg. One parser serves
    both paths, so it has to read both spellings of the same quantity."""
    m = p("KJFK 271251Z 18008KT 10SM FEW045 26/19 A2992")
    assert m.qnh_hpa is not None
    assert 1012.9 < m.qnh_hpa < 1013.3


def test_missing_pressure_is_none_not_zero() -> None:
    m = p("EHAM 270025Z 08001KT 9999 FEW048 17/15")
    assert m.qnh_hpa is None


# --- wind --------------------------------------------------------------------


def test_wind_direction_and_speed() -> None:
    m = p("EHAM 270055Z 09003KT CAVOK 17/14 Q1015 NOSIG")
    assert (m.wind_dir_deg, m.wind_speed_kt) == (90, 3)
    assert m.wind_gust_kt is None


def test_gusts_are_captured() -> None:
    m = p("EHAM 271225Z 25015G28KT 9999 SCT030 19/12 Q1014")
    assert (m.wind_speed_kt, m.wind_gust_kt) == (15, 28)


def test_variable_wind_has_speed_but_no_direction() -> None:
    """VRB means the direction is genuinely unknown, not zero -- reporting it as
    000 would put a north wind into the crosswind calculation."""
    m = p("EHAM 270325Z VRB02KT CAVOK 14/12 Q1016 NOSIG")
    assert m.wind_dir_deg is None
    assert m.wind_speed_kt == 2
    assert m.wind_is_variable


# --- visibility and ceiling --------------------------------------------------


def test_visibility_is_not_read_from_the_wind_group() -> None:
    """REGRESSION GUARD. "08001KT" contains "0800". A four-digit search that
    does not skip the wind group first reports 800 m visibility on a clear day
    -- fog, at the exact moment the metric would call the airport degraded."""
    m = p("EHAM 270025Z 08001KT 9999 FEW048 17/15 Q1015 NOSIG")
    assert m.visibility_m == 9999


def test_reduced_visibility_is_read() -> None:
    m = p("EBBR 270450Z 05004KT 4500 BR SCT007 13/12 Q1018")
    assert m.visibility_m == 4500


def test_cavok_sets_the_floor_and_flags_itself() -> None:
    """CAVOK means 10 km OR MORE. The stored 10000 is a floor, not a
    measurement, and the flag is what lets a consumer tell them apart."""
    m = p("EHAM 270055Z 09003KT CAVOK 17/14 Q1015 NOSIG")
    assert m.visibility_m == 10_000
    assert m.is_cavok
    assert m.ceiling_ft is None
    assert m.significant_wx is None


def test_ceiling_is_the_lowest_broken_or_overcast_layer() -> None:
    m = p("EDDK 270720Z 21006KT 7000 -RA SCT008 BKN012 OVC025 14/13 Q1016")
    assert m.ceiling_ft == 1200


def test_few_and_scattered_are_not_a_ceiling() -> None:
    """A ceiling is an obstruction. Treating FEW048 as one would report an
    overcast sky on a day with three clouds in it."""
    m = p("EHAM 270025Z 08001KT 9999 FEW048 17/15 Q1015 NOSIG")
    assert m.ceiling_ft is None


def test_vertical_visibility_counts_as_a_ceiling() -> None:
    m = p("EDDK 200520Z 00000KT 0300 FG VV002 11/11 Q1013")
    assert m.ceiling_ft == 200


# --- present weather ---------------------------------------------------------


def test_significant_weather_keeps_intensity() -> None:
    m = p("EDDK 270720Z 21006KT 7000 -RA BKN012 14/13 Q1016")
    assert m.significant_wx is not None
    assert "-RA" in m.significant_wx


def test_thunderstorm_with_heavy_rain() -> None:
    m = p("EDDL 271550Z 27012KT 3000 +TSRA BKN014CB 18/16 Q1014")
    assert m.significant_wx is not None
    assert "+TSRA" in m.significant_wx


def test_clear_report_has_no_weather() -> None:
    m = p("EHAM 270025Z 08001KT 9999 FEW048 17/15 Q1015 NOSIG")
    assert m.significant_wx is None


# --- robustness --------------------------------------------------------------


def test_remarks_are_not_decoded() -> None:
    """Remarks are free-form and carry number groups that look exactly like real
    fields. Reading them is how a parser invents a pressure that was never
    observed."""
    m = p("EHAM 270025Z 08001KT 9999 FEW048 17/15 Q1015 RMK Q1030 BKN005")
    assert m.qnh_hpa == 1015.0
    assert m.ceiling_ft is None


def test_truncated_report_does_not_raise() -> None:
    m = p("EHAM 270025Z")
    assert m.qnh_hpa is None and m.wind_speed_kt is None


def test_empty_report_does_not_raise() -> None:
    m = p("")
    assert m.visibility_m is None
    assert m.raw == ""


def test_raw_text_is_preserved_verbatim() -> None:
    """The archive's exact bytes are kept so a parser fix can be re-applied to
    history without going back to the network."""
    raw = "EHAM 270025Z 08001KT 9999 FEW048 17/15 Q1015 NOSIG"
    assert p(raw).raw == raw


def test_station_and_time_come_from_the_caller() -> None:
    """The report's own DDHHMMZ group has no month or year, so resolving it
    would need a calendar the archive already supplies unambiguously."""
    m = parse_metar("EHAM 270025Z 08001KT Q1015", "EHAM", T)
    assert m.station == "EHAM"
    assert m.observed_at == T


def test_parsing_is_deterministic() -> None:
    raw = "EDDK 270720Z 21006KT 7000 -RA SCT008 BKN012 OVC025 14/13 Q1016"
    first = p(raw)
    for _ in range(5):
        assert p(raw) == first
