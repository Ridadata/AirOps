"""Measure the cost of per-row Pydantic validation vs columnar batch processing.

ADR-021 asserts that instantiating one Pydantic model per row is the wrong tool
for millions of rows. That was an assumption based on arithmetic. This measures
it on REAL rows from the corpus.

Run:  python -m benchmarks.pydantic_vs_arrow
"""

from __future__ import annotations

import gc
import statistics
import sys
import tarfile
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.csv as pacsv

from airops.adapters.opensky_sample import _RAW_TYPES
from airops.contracts.models import CanonicalObservation, Source

N_ROWS = 100_000
RUNS = 3


def load_real_rows(path: Path, n: int) -> pl.DataFrame:
    """Take the first n rows of a real archive -- not synthetic data."""
    with tarfile.open(path, "r") as tf:
        member = next(m.name for m in tf.getmembers() if m.name.endswith(".csv.gz"))
        raw = tf.extractfile(member)
        assert raw is not None
        import gzip

        with gzip.GzipFile(fileobj=raw) as gz:
            reader = pacsv.open_csv(
                gz,
                read_options=pacsv.ReadOptions(block_size=16 << 20),
                convert_options=pacsv.ConvertOptions(
                    column_types=_RAW_TYPES, null_values=[""], strings_can_be_null=True
                ),
            )
            batch = next(iter(reader))
    df = pl.from_arrow(pa.Table.from_batches([batch]))
    assert isinstance(df, pl.DataFrame)
    # keep only rows that can actually become canonical observations, so both
    # approaches do the same amount of real work
    df = df.filter(
        pl.col("lat").is_not_null()
        & pl.col("lon").is_not_null()
        & pl.col("lastposupdate").is_not_null()
        & pl.col("onground").is_in(["True", "False"])
    )
    return df.head(n)


def approach_pydantic(df: pl.DataFrame, ingested_at: datetime) -> int:
    """One validated Pydantic object per row -- the 'obvious' approach."""
    out: list[CanonicalObservation] = []
    for row in df.iter_rows(named=True):
        out.append(
            CanonicalObservation(
                icao24=row["icao24"],
                callsign=row["callsign"],
                squawk=row["squawk"],
                event_time=datetime.fromtimestamp(row["lastposupdate"], UTC),
                observed_at=datetime.fromtimestamp(row["time"], UTC),
                ingested_at=ingested_at,
                latitude=row["lat"],
                longitude=row["lon"],
                baro_altitude_m=row["baroaltitude"],
                geo_altitude_m=row["geoaltitude"],
                on_ground=row["onground"] == "True",
                velocity_ms=row["velocity"],
                true_track_deg=row["heading"],
                vertical_rate_ms=row["vertrate"],
                source=Source.OPENSKY_SAMPLE,
                source_file="bench",
            )
        )
    return len(out)


def approach_columnar(df: pl.DataFrame, ingested_at: datetime) -> int:
    """The same normalisation, expressed as columnar operations."""
    out = df.select(
        pl.col("icao24"),
        pl.col("callsign").str.strip_chars().replace("", None).alias("callsign"),
        pl.col("squawk").str.strip_chars().replace("", None).alias("squawk"),
        (pl.col("lastposupdate") * 1000)
        .cast(pl.Int64)
        .cast(pl.Datetime("ms", "UTC"))
        .alias("event_time"),
        (pl.col("time") * 1000).cast(pl.Int64).cast(pl.Datetime("ms", "UTC")).alias("observed_at"),
        pl.lit(ingested_at).cast(pl.Datetime("ms", "UTC")).alias("ingested_at"),
        pl.col("lat").alias("latitude"),
        pl.col("lon").alias("longitude"),
        pl.col("baroaltitude").cast(pl.Float32).alias("baro_altitude_m"),
        pl.col("geoaltitude").cast(pl.Float32).alias("geo_altitude_m"),
        (pl.col("onground") == "True").alias("on_ground"),
        pl.col("velocity").cast(pl.Float32).alias("velocity_ms"),
        pl.col("heading").cast(pl.Float32).alias("true_track_deg"),
        pl.col("vertrate").cast(pl.Float32).alias("vertical_rate_ms"),
        pl.lit("opensky_sample").alias("source"),
        pl.lit("bench").alias("source_file"),
    )
    return out.height


def peak_rss_mb() -> float | None:
    """Best-effort RSS. tracemalloc only sees Python allocations, which is
    exactly the asymmetry we want to show: Arrow's buffers live outside it."""
    try:
        import resource  # not available on Windows

        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except Exception:
        return None


def main() -> int:
    cfg_path = Path("config/airports.toml")
    tomllib.loads(cfg_path.read_text())  # sanity: config parses
    archives = sorted(Path("data/raw/opensky_samples").glob("*/states_*.csv.tar"))
    if not archives:
        print("no corpus archives found; fetch one first", file=sys.stderr)
        return 1

    df = load_real_rows(archives[0], N_ROWS)
    print(f"benchmark rows: {df.height:,} (real, from {archives[0].name})")
    ingested_at = datetime.now(UTC).replace(microsecond=0)

    results: dict[str, list[float]] = {"pydantic": [], "columnar": []}
    import tracemalloc

    mem: dict[str, float] = {}
    for name, fn in (("pydantic", approach_pydantic), ("columnar", approach_columnar)):
        for run in range(RUNS):
            gc.collect()
            if run == 0:
                tracemalloc.start()
            t0 = time.perf_counter()
            n = fn(df, ingested_at)
            el = time.perf_counter() - t0
            if run == 0:
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                mem[name] = peak / 1024 / 1024
            results[name].append(el)
            print(f"  {name:9s} run {run + 1}: {el:7.3f}s  ({n:,} rows, {n / el:,.0f} rows/s)")

    p = statistics.median(results["pydantic"])
    c = statistics.median(results["columnar"])
    print("\n=== median of 3 ===")
    print(
        f"  pydantic : {p:7.3f}s  {df.height / p:>12,.0f} rows/s   python-heap peak {mem['pydantic']:8.1f} MB"
    )
    print(
        f"  columnar : {c:7.3f}s  {df.height / c:>12,.0f} rows/s   python-heap peak {mem['columnar']:8.1f} MB"
    )
    print(
        f"  speedup  : {p / c:.1f}x     python-heap ratio: {mem['pydantic'] / max(mem['columnar'], 1e-9):.0f}x"
    )
    print("\n  extrapolated to one corpus day (~2.0 M bbox rows):")
    print(
        f"    pydantic {2_000_000 / (df.height / p):6.1f}s   columnar {2_000_000 / (df.height / c):6.1f}s"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
