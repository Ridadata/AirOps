"""The live REST path, and the two normalisation bugs found while building it.

The equivalence proof lives in test_source_equivalence.py. This file covers what
is specific to the live encoding -- the positional state vector -- plus the
regressions in the shared normaliser that only the live path's wider range of
malformed input exposed.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import polars as pl
import pytest

from airops.adapters.normalise import RAW_COLUMNS, to_canonical
from airops.adapters.opensky_live import OpenSkyLiveAdapter, _to_raw_frame
from airops.contracts.adapter import BoundingBox
from airops.contracts.spool import SEALED_DIR, encode, seal_marker

BBOX = BoundingBox(lat_min=50.0, lat_max=54.0, lon_min=3.0, lon_max=8.0)
INGESTED = datetime(2024, 1, 1, tzinfo=UTC)
SNAPSHOT = 1656288000.0  # 2022-06-27T00:00:00Z

# A complete OpenSky /states/all vector, at Schiphol, inside BBOX.
VECTOR: list[object] = [
    "484d97",  # 0  icao24
    "KLM66J  ",  # 1  callsign, space-padded
    "Netherlands",  # 2  origin_country
    1656288001,  # 3  time_position   <- the canonical clock
    1656288002,  # 4  last_contact
    4.7642,  # 5  longitude   <- note the order
    52.3086,  # 6  latitude
    1200.5,  # 7  baro_altitude (m)
    False,  # 8  on_ground
    128.25,  # 9  velocity (m/s)
    183.5,  # 10 true_track (deg)
    -5.85,  # 11 vertical_rate (m/s)
    None,  # 12 sensors
    1235.0,  # 13 geo_altitude (m)
    "0626",  # 14 squawk, leading zero significant
    False,  # 15 spi
    0,  # 16 position_source
]


def vector(**overrides: object) -> list[object]:
    """A state vector with named fields replaced by index."""
    index = {
        "icao24": 0,
        "callsign": 1,
        "time_position": 3,
        "longitude": 5,
        "latitude": 6,
        "baro_altitude": 7,
        "on_ground": 8,
        "velocity": 9,
        "true_track": 10,
        "vertical_rate": 11,
        "geo_altitude": 13,
        "squawk": 14,
    }
    out = list(VECTOR)
    for key, value in overrides.items():
        out[index[key]] = value
    return out


def normalise(states: list[list[object]], snapshot: float = SNAPSHOT):
    raw = _to_raw_frame(states, snapshot)
    return to_canonical(
        raw, BBOX, "seg-000000-aaaabbbb.frames", INGESTED, "opensky_live", date(2022, 6, 27)
    )


# --- the positional contract -------------------------------------------------


def test_longitude_and_latitude_are_not_swapped() -> None:
    """The archive is (lat, lon); the API is (lon, lat).

    A swap parses cleanly and puts every aircraft in the wrong place, so this is
    asserted against explicit values rather than a round trip.
    """
    canonical, _, _, _, _ = normalise([VECTOR])
    assert canonical["latitude"][0] == pytest.approx(52.3086)
    assert canonical["longitude"][0] == pytest.approx(4.7642)


def test_event_time_comes_from_time_position_not_the_snapshot() -> None:
    """The same rule as the archive: `time` is a bucket, not an observation."""
    canonical, _, _, _, _ = normalise([VECTOR])
    assert canonical["event_time"][0] == datetime(2022, 6, 27, 0, 0, 1, tzinfo=UTC)
    assert canonical["observed_at"][0] == datetime(2022, 6, 27, 0, 0, 0, tzinfo=UTC)


def test_callsign_is_stripped_and_squawk_keeps_its_leading_zero() -> None:
    canonical, _, _, _, _ = normalise([VECTOR])
    assert canonical["callsign"][0] == "KLM66J"
    assert canonical["squawk"][0] == "0626"


def test_json_booleans_become_canonical_booleans() -> None:
    canonical, _, _, _, _ = normalise([vector(on_ground=True)])
    assert canonical["on_ground"][0] is True


def test_true_track_maps_to_true_track_deg() -> None:
    canonical, _, _, _, _ = normalise([VECTOR])
    assert canonical["true_track_deg"][0] == pytest.approx(183.5)


def test_units_are_carried_through_unconverted() -> None:
    """Metres and m/s on both sides. A conversion here would break equivalence."""
    canonical, _, _, _, _ = normalise([VECTOR])
    assert canonical["baro_altitude_m"][0] == pytest.approx(1200.5)
    assert canonical["geo_altitude_m"][0] == pytest.approx(1235.0)
    assert canonical["velocity_ms"][0] == pytest.approx(128.25)
    assert canonical["vertical_rate_ms"][0] == pytest.approx(-5.85)


def test_a_short_vector_is_quarantined_rather_than_raising() -> None:
    """Deployments vary in the optional trailing fields; a truncated vector must
    not take the rest of the segment down with it."""
    _, quarantined, _, n_quar, _ = normalise([VECTOR[:3]])
    assert n_quar == 1
    assert quarantined.height == 1


def test_row_outside_bbox_is_filtered_not_quarantined() -> None:
    _, _, n_bbox, n_quar, _ = normalise([vector(latitude=10.0, longitude=10.0)])
    assert (n_bbox, n_quar) == (1, 0)


def test_null_time_position_is_quarantined_under_the_shared_label() -> None:
    """One concept, one label. `time_position` and `lastposupdate` are the same
    quantity, so `reason = 'null_lastposupdate'` stays queryable across sources.
    """
    _, quarantined, _, n_quar, reasons = normalise([vector(time_position=None)])
    assert n_quar == 1
    assert reasons == {"null_lastposupdate": 1}
    assert quarantined["reason"][0] == "null_lastposupdate"


def test_row_conservation_holds() -> None:
    states = [
        VECTOR,
        vector(latitude=10.0, longitude=10.0),
        vector(time_position=None),
        vector(icao24="NOTHEX"),
    ]
    canonical, quarantined, n_bbox, _n_quar, _ = normalise(states)
    assert canonical.height + quarantined.height + n_bbox == len(states)


def test_the_day_comes_from_the_data_not_the_filename() -> None:
    """A segment is named by SEQUENCE, so its name says nothing about when it
    was collected. Deriving the day from the first record is what lets a segment
    span an hour boundary and still be partitioned correctly."""
    from airops.contracts.spool import segment_day_hour

    payload = json.dumps({"time": SNAPSHOT, "states": [VECTOR]}).encode()
    day, hour = segment_day_hour(Path("seg-000123-deadbeef.frames"), encode(payload))
    assert day == "2022-06-27"
    assert hour == "00"


# --- regressions in the shared normaliser ------------------------------------


def archive_row(**overrides: object) -> pl.DataFrame:
    """A minimal valid intermediate row, in the archive's own vocabulary."""
    base: dict[str, object] = {
        "time": SNAPSHOT,
        "icao24": "484d97",
        "lat": 52.3086,
        "lon": 4.7642,
        "velocity": 128.25,
        "heading": 183.5,
        "vertrate": -5.85,
        "callsign": "KLM66J  ",
        "onground": "False",
        "alert": None,
        "spi": "False",
        "squawk": "0626",
        "baroaltitude": 1200.5,
        "geoaltitude": 1235.0,
        "lastposupdate": SNAPSHOT + 1,
        "lastcontact": SNAPSHOT + 2,
    }
    base.update(overrides)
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
    return pl.DataFrame({k: [base[k]] for k in RAW_COLUMNS}, schema=schema)


def canonicalise(df: pl.DataFrame):
    return to_canonical(
        df, BBOX, "states_2022-06-27-00.csv.tar", INGESTED, "opensky_sample", date(2022, 6, 27)
    )


def test_null_onground_is_quarantined_not_lost() -> None:
    """REGRESSION. `~col.is_in([...])` evaluates to NULL for a null input, and a
    null mask excludes the row from BOTH `filter(mask)` and `filter(~mask)`.

    The row therefore reached neither the canonical frame nor the quarantine
    frame and the conservation assert fired -- a crash on a class of input the
    archive happens never to have produced, but the live API can.
    """
    canonical, quarantined, n_bbox, _n_quar, reasons = canonicalise(archive_row(onground=None))
    assert canonical.height + quarantined.height + n_bbox == 1
    assert reasons == {"invalid_onground": 1}


def test_null_snapshot_time_is_quarantined_not_rendered_as_1970() -> None:
    """REGRESSION. `time` becomes observed_at, declared NOT NULL. A null would
    multiply through to an epoch timestamp: absence displayed as a confident
    value, which is the failure mode this whole pipeline is built against."""
    canonical, quarantined, _, n_quar, reasons = canonicalise(archive_row(time=None))
    assert canonical.height == 0
    assert n_quar == 1
    assert reasons == {"null_snapshot_time": 1}
    assert quarantined["reason"][0] == "null_snapshot_time"


def test_the_counted_reason_matches_the_stored_reason() -> None:
    """REGRESSION. The counting loop and the stored-reason expression were two
    separately-maintained orderings, and they had drifted: a row failing both
    the icao24 and the onground rule was counted as `invalid_icao24` and stored
    as `invalid_onground`, so the quarantine table could not be reconciled
    against the run statistics that described it.
    """
    _, quarantined, _, _, reasons = canonicalise(archive_row(icao24="NOTHEX", onground="maybe"))
    assert reasons == {"invalid_icao24": 1}
    assert quarantined["reason"][0] == "invalid_icao24"


def test_every_quarantined_row_is_classified() -> None:
    """The `otherwise` branch names an impossibility. If it ever appears in the
    table, the rule list and the quarantine mask have diverged."""
    rows = pl.concat(
        [
            archive_row(lastposupdate=None),
            archive_row(lat=None),
            archive_row(icao24="NOTHEX"),
            archive_row(onground=None),
            archive_row(time=None),
        ]
    )
    _, quarantined, _, _, _ = canonicalise(rows)
    assert quarantined.height == 5
    assert "unclassified" not in quarantined["reason"].to_list()


# --- reading segments off disk -----------------------------------------------


def write_segment(root: Path, seq: int, responses: list[dict]) -> Path:
    """A sealed, framed segment, exactly as the collector's spool writes one.

    Sealed because the adapter reads nothing else: an open segment is still
    being appended to, and reading it would mean treating a prefix as the whole
    file -- the failure the marker exists to prevent.
    """
    sealed = root / SEALED_DIR
    sealed.mkdir(parents=True, exist_ok=True)
    path = sealed / f"seg-{seq:06d}-aaaabbbb.frames"
    path.write_bytes(b"".join(encode(json.dumps(r).encode()) for r in responses))
    seal_marker(path).write_text(str(path.stat().st_size))
    return path


def test_parse_reads_a_segment_and_conserves_rows(tmp_path: Path) -> None:
    path = write_segment(
        tmp_path,
        0,
        [
            {"time": SNAPSHOT, "states": [VECTOR, vector(latitude=10.0, longitude=10.0)]},
            {"time": SNAPSHOT + 10, "states": [vector(time_position=None)]},
        ],
    )
    adapter = OpenSkyLiveAdapter(root=tmp_path)
    total_in = total_out = total_bbox = total_quar = 0
    for _canon, _quar, stats in adapter.parse(path, BBOX):
        stats.check_conservation()  # raises if the accounting does not balance
        total_in += stats.rows_in
        total_out += stats.rows_out
        total_bbox += stats.rows_filtered_bbox
        total_quar += stats.rows_quarantined
    assert (total_in, total_out, total_bbox, total_quar) == (3, 1, 1, 1)


def test_a_torn_frame_does_not_lose_the_records_before_it(tmp_path: Path) -> None:
    """A segment cut mid-write keeps everything already fsynced.

    The framing is what makes this precise: the damaged record fails its CRC
    and reading stops there, rather than a reader skipping a mangled line and
    silently continuing past data it could not interpret.
    """
    sealed = tmp_path / SEALED_DIR
    sealed.mkdir(parents=True)
    path = sealed / "seg-000000-aaaabbbb.frames"
    good = encode(json.dumps({"time": SNAPSHOT, "states": [VECTOR]}).encode())
    path.write_bytes(good + encode(b'{"time": 165628801')[:11])
    seal_marker(path).write_text(str(path.stat().st_size))

    adapter = OpenSkyLiveAdapter(root=tmp_path)
    rows = sum(stats.rows_out for _c, _q, stats in adapter.parse(path, BBOX))
    assert rows == 1


def test_local_files_returns_only_sealed_segments(tmp_path: Path) -> None:
    """An OPEN segment is still being written. Returning it would hand the
    pipeline a prefix of a file nobody has finished -- exactly what the restart
    bug used to produce."""
    from airops.contracts.spool import OPEN_DIR

    sealed = write_segment(tmp_path, 0, [{"time": SNAPSHOT, "states": [VECTOR]}])

    unsealed = tmp_path / SEALED_DIR / "seg-000001-ccccdddd.frames"
    unsealed.write_bytes(encode(json.dumps({"time": SNAPSHOT, "states": []}).encode()))
    # no marker written -- it is not sealed

    (tmp_path / OPEN_DIR).mkdir(parents=True, exist_ok=True)
    (tmp_path / OPEN_DIR / "seg-000002-eeeeffff.frames").write_bytes(b"")

    found = OpenSkyLiveAdapter(root=tmp_path).local_files(date(2022, 6, 27))
    assert [p.name for p in found] == [sealed.name]


def test_local_files_filters_by_the_day_in_the_data(tmp_path: Path) -> None:
    today = write_segment(tmp_path, 0, [{"time": SNAPSHOT, "states": [VECTOR]}])
    write_segment(tmp_path, 1, [{"time": SNAPSHOT + 86400, "states": [VECTOR]}])

    found = OpenSkyLiveAdapter(root=tmp_path).local_files(date(2022, 6, 27))
    assert [p.name for p in found] == [today.name]
