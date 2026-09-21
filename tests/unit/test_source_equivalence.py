"""THE architecture test (execution plan 5.6).

ADR-015/016 make one claim: no code downstream of the adapter layer may branch
on ``source``, so the historical and live paths are interchangeable. Everything
else in this project leans on it -- it is why a validation figure measured on
2022 archives is supposed to mean anything about a live feed.

The claim is only worth what proves it. Here the SAME observations are encoded
twice, once as an OpenSky archive CSV and once as a REST response, pushed
through their respective adapters, and required to produce identical canonical
output.

What "identical" excludes, and why each exclusion is legitimate:

* ``source`` and ``source_file`` -- provenance. Recording where a row came from
  is the point of provenance; if these matched, the pipeline could not tell you
  which feed a number came from.
* ``ingested_at`` -- wall-clock at parse time, not a property of the
  observation.

Nothing else is excluded. If a future change makes the live path round a value
or convert a unit differently, this test fails, and it should.
"""

from __future__ import annotations

import gzip
import io
import json
import tarfile
from datetime import date
from pathlib import Path

import polars as pl
import pyarrow as pa

from airops.adapters.normalise import RAW_COLUMNS
from airops.adapters.opensky_live import OpenSkyLiveAdapter
from airops.adapters.opensky_sample import OpenSkySampleAdapter
from airops.contracts.adapter import BoundingBox
from airops.contracts.spool import SEALED_DIR, encode, seal_marker

BBOX = BoundingBox(lat_min=50.0, lat_max=54.0, lon_min=3.0, lon_max=8.0)
DAY = date(2022, 6, 27)
SNAPSHOT = 1656288000  # 2022-06-27T00:00:00Z

# Provenance is the only thing the two paths are permitted to disagree about.
PROVENANCE_COLUMNS = ["source", "source_file", "ingested_at"]


# --- one set of observations, described once ---------------------------------


OBSERVATIONS: list[dict[str, object]] = [
    {
        "icao24": "484d97",
        "callsign": "KLM66J",
        "squawk": "0626",
        "time_position": SNAPSHOT + 1,
        "last_contact": SNAPSHOT + 2,
        "lat": 52.3086,
        "lon": 4.7642,
        "baro_altitude": 1200.5,
        "geo_altitude": 1235.0,
        "on_ground": False,
        "velocity": 128.25,
        "true_track": 183.5,
        "vertical_rate": -5.85,
    },
    {
        # On the ground, and carrying nulls in the optional measurements -- the
        # case where "absence must survive the adapter" actually bites.
        "icao24": "4851ad",
        "callsign": "TRA19V",
        "squawk": None,
        "time_position": SNAPSHOT + 3,
        "last_contact": SNAPSHOT + 3,
        "lat": 52.3105,
        "lon": 4.7683,
        "baro_altitude": None,
        "geo_altitude": None,
        "on_ground": True,
        "velocity": 0.0,
        "true_track": None,
        "vertical_rate": None,
    },
    {
        # Negative barometric altitude. Schiphol sits below sea level and the
        # archive genuinely carries values like this; a clamp on either path
        # would show up here.
        "icao24": "48415f",
        "callsign": "EXS48GR",
        "squawk": "1000",
        "time_position": SNAPSHOT + 5,
        "last_contact": SNAPSHOT + 6,
        "lat": 52.3000,
        "lon": 4.7800,
        "baro_altitude": -30.48,
        "geo_altitude": -15.0,
        "on_ground": False,
        "velocity": 71.08,
        "true_track": 41.0,
        "vertical_rate": -0.325,
    },
    {
        # Outside the bbox: both paths must FILTER it, not quarantine it.
        "icao24": "3c6444",
        "callsign": "DLH9LF",
        "squawk": "2000",
        "time_position": SNAPSHOT + 7,
        "last_contact": SNAPSHOT + 7,
        "lat": 40.0,
        "lon": 12.0,
        "baro_altitude": 9639.3,
        "geo_altitude": 9547.86,
        "on_ground": False,
        "velocity": 232.88,
        "true_track": 98.26,
        "vertical_rate": 4.55,
    },
    {
        # No position timestamp: both paths must QUARANTINE it, under the same
        # label, because it is the same defect wearing two field names.
        "icao24": "484123",
        "callsign": "KLM90Z",
        "squawk": "0777",
        "time_position": None,
        "last_contact": SNAPSHOT + 9,
        "lat": 52.32,
        "lon": 4.77,
        "baro_altitude": 800.0,
        "geo_altitude": 820.0,
        "on_ground": False,
        "velocity": 100.0,
        "true_track": 12.0,
        "vertical_rate": -2.0,
    },
]


# --- encode them the way each source would -----------------------------------


def _csv_cell(value: object) -> str:
    """The archive encodes a missing value as an empty field."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    return str(value)


def write_archive(tmp_path: Path) -> Path:
    """Encode as the historical archive does: a tar holding a gzipped CSV.

    The extra members matter -- the real archive carries LICENSE.txt and
    README.txt alongside the data, and the adapter selects by name rather than
    position. Including them keeps this fixture honest about the format.
    """
    header = ",".join(RAW_COLUMNS)
    lines = [header]
    for observation in OBSERVATIONS:
        row = {
            "time": SNAPSHOT,
            "icao24": observation["icao24"],
            "lat": observation["lat"],
            "lon": observation["lon"],
            "velocity": observation["velocity"],
            # The archive's column is named `heading` but carries track angle.
            "heading": observation["true_track"],
            "vertrate": observation["vertical_rate"],
            # 8-char space padding, as the archive writes it.
            "callsign": f"{observation['callsign']:<8}",
            "onground": observation["on_ground"],
            "alert": False,
            "spi": False,
            "squawk": observation["squawk"],
            "baroaltitude": observation["baro_altitude"],
            "geoaltitude": observation["geo_altitude"],
            "lastposupdate": observation["time_position"],
            "lastcontact": observation["last_contact"],
        }
        lines.append(",".join(_csv_cell(row[c]) for c in RAW_COLUMNS))

    csv_bytes = ("\n".join(lines) + "\n").encode("utf-8")
    gz_bytes = gzip.compress(csv_bytes)

    directory = tmp_path / "archive" / DAY.isoformat()
    directory.mkdir(parents=True)
    path = directory / f"states_{DAY.isoformat()}-00.csv.tar"
    with tarfile.open(path, "w") as tf:
        for name, payload in (
            (f"states_{DAY.isoformat()}-00.csv.gz", gz_bytes),
            ("LICENSE.txt", b"CC BY-SA 4.0\n"),
            ("README.txt", b"OpenSky state vectors\n"),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))

    # The adapter refuses archives without a verified-size marker.
    path.with_suffix(path.suffix + ".ok").write_text(str(path.stat().st_size))
    return path


def write_live_segment(tmp_path: Path) -> Path:
    """Encode as the REST collector does: NDJSON of /states/all responses."""
    states = []
    for observation in OBSERVATIONS:
        states.append(
            [
                observation["icao24"],
                f"{observation['callsign']:<8}",
                "Netherlands",
                observation["time_position"],
                observation["last_contact"],
                observation["lon"],  # index 5 -- longitude first
                observation["lat"],  # index 6
                observation["baro_altitude"],
                observation["on_ground"],
                observation["velocity"],
                observation["true_track"],
                observation["vertical_rate"],
                None,
                observation["geo_altitude"],
                observation["squawk"],
                False,
                0,
            ]
        )

    # A SEALED, FRAMED segment -- the shape the collector's spool now writes.
    # The framing is part of the live encoding, so the equivalence claim has to
    # survive it: a frame round-trip that altered any value would show here.
    directory = tmp_path / "live" / SEALED_DIR
    directory.mkdir(parents=True)
    path = directory / "seg-000000-aaaabbbb.frames"
    path.write_bytes(encode(json.dumps({"time": SNAPSHOT, "states": states}).encode()))
    seal_marker(path).write_text(str(path.stat().st_size))
    return path


# --- run both paths ----------------------------------------------------------


def _collect(batches) -> tuple[pl.DataFrame, pl.DataFrame, dict[str, int]]:
    canon, quar = [], []
    totals = {"rows_in": 0, "rows_out": 0, "bbox": 0, "quarantined": 0}
    for canon_b, quar_b, stats in batches:
        stats.check_conservation()
        totals["rows_in"] += stats.rows_in
        totals["rows_out"] += stats.rows_out
        totals["bbox"] += stats.rows_filtered_bbox
        totals["quarantined"] += stats.rows_quarantined
        if canon_b.num_rows:
            canon.append(pl.from_arrow(pa.Table.from_batches([canon_b])))
        if quar_b.num_rows:
            quar.append(pl.from_arrow(pa.Table.from_batches([quar_b])))
    empty = pl.DataFrame()
    return (
        pl.concat(canon) if canon else empty,
        pl.concat(quar) if quar else empty,
        totals,
    )


def both_paths(tmp_path: Path):
    archive = write_archive(tmp_path)
    segment = write_live_segment(tmp_path)
    sample = _collect(OpenSkySampleAdapter(root=tmp_path / "archive").parse(archive, BBOX))
    live = _collect(OpenSkyLiveAdapter(root=tmp_path / "live").parse(segment, BBOX))
    return sample, live


def comparable(df: pl.DataFrame) -> pl.DataFrame:
    """Drop provenance, then sort so batch boundaries cannot affect the result."""
    return df.drop(PROVENANCE_COLUMNS).sort(["icao24", "event_time"])


# --- the proof ---------------------------------------------------------------


def test_the_two_paths_produce_identical_canonical_observations(tmp_path: Path) -> None:
    """THE equivalence test. Same observations, two encodings, one result."""
    (sample_canon, _, _), (live_canon, _, _) = both_paths(tmp_path)

    assert sample_canon.height == 3, "fixture drift: expected 3 in-bbox valid rows"
    assert comparable(sample_canon).equals(comparable(live_canon))


def test_the_two_paths_agree_on_the_schema(tmp_path: Path) -> None:
    """Equality of values is not equality of types. A float32 on one path and a
    float64 on the other would compare equal here and diverge in storage."""
    (sample_canon, _, _), (live_canon, _, _) = both_paths(tmp_path)
    assert sample_canon.schema == live_canon.schema


def test_the_two_paths_agree_on_what_is_out_of_scope(tmp_path: Path) -> None:
    """A row outside the bbox is FILTERED on both paths, never quarantined --
    otherwise the quarantine table would mean different things per source."""
    (_, _, sample_totals), (_, _, live_totals) = both_paths(tmp_path)
    assert sample_totals["bbox"] == live_totals["bbox"] == 1


def test_the_two_paths_agree_on_what_is_broken(tmp_path: Path) -> None:
    """Same defect, same label, whichever field name the source used for it."""
    (_, sample_quar, sample_totals), (_, live_quar, live_totals) = both_paths(tmp_path)
    assert sample_totals["quarantined"] == live_totals["quarantined"] == 1
    assert (
        sample_quar["reason"].to_list() == live_quar["reason"].to_list() == ["null_lastposupdate"]
    )


def test_the_two_paths_agree_on_row_conservation(tmp_path: Path) -> None:
    (_, _, sample_totals), (_, _, live_totals) = both_paths(tmp_path)
    for totals in (sample_totals, live_totals):
        assert totals["rows_out"] + totals["bbox"] + totals["quarantined"] == totals["rows_in"]
    assert sample_totals == live_totals


def test_absence_survives_both_adapters_identically(tmp_path: Path) -> None:
    """The null-carrying observation must arrive as nulls on both paths.

    This is the project's central rule at the earliest point it can be broken:
    an adapter that defaulted a missing altitude to 0.0 would still pass every
    other test in this file, because the two paths would agree on the wrong
    value.
    """
    (sample_canon, _, _), (live_canon, _, _) = both_paths(tmp_path)
    for frame in (sample_canon, live_canon):
        row = frame.filter(pl.col("icao24") == "4851ad")
        assert row.height == 1
        assert row["baro_altitude_m"][0] is None
        assert row["geo_altitude_m"][0] is None
        assert row["true_track_deg"][0] is None
        assert row["vertical_rate_ms"][0] is None


def test_provenance_actually_differs(tmp_path: Path) -> None:
    """The exclusion list must be earning its place.

    If `source` were identical on both paths, the test above would be comparing
    two runs of the same thing and would prove nothing.
    """
    (sample_canon, _, _), (live_canon, _, _) = both_paths(tmp_path)
    assert set(sample_canon["source"].to_list()) == {"opensky_sample"}
    assert set(live_canon["source"].to_list()) == {"opensky_live"}
    assert sample_canon["source_file"][0].endswith(".csv.tar")
    assert live_canon["source_file"][0].endswith(".frames")


def test_the_comparison_would_notice_a_divergence(tmp_path: Path) -> None:
    """Proves the equality assertion can fail.

    An equivalence test that cannot fail is decoration. Perturb one value on one
    path and the comparison must reject it.
    """
    (sample_canon, _, _), (live_canon, _, _) = both_paths(tmp_path)
    nudged = live_canon.with_columns(
        pl.when(pl.col("icao24") == "484d97")
        .then(pl.col("latitude") + 0.001)
        .otherwise(pl.col("latitude"))
        .alias("latitude")
    )
    assert not comparable(sample_canon).equals(comparable(nudged))


def test_timestamp_resolution_is_the_one_documented_difference(tmp_path: Path) -> None:
    """The archive's `lastposupdate` is a float; the API's `time_position` is an
    integer second. Equivalence therefore holds at 1 s granularity, not below
    it, and this fixture uses integral seconds so the test measures the
    transformation rather than the resolution.

    Asserting it here keeps the limitation from being quietly forgotten: if a
    future fixture uses fractional seconds, this is the test that explains why
    the paths stopped matching.
    """
    (sample_canon, _, _), _ = both_paths(tmp_path)
    for event_time in sample_canon["event_time"].to_list():
        assert event_time.microsecond == 0
