"""Rebuild both recorded Mondays from the local archive. Never contacts a data provider."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

DAYS = ("2022-06-20", "2022-06-27")
ROOT = Path(__file__).resolve().parents[1]


def inputs() -> list[Path]:
    raw = ROOT / "data/raw"
    files = [
        raw / "ourairports/airports.csv",
        raw / "ourairports/runways.csv",
        raw / "opdi/flight_list_202206.parquet",
        raw / "opdi/flight_events_20220620_20220630.parquet",
        raw / "eurocontrol/airport_traffic_anchors.parquet",
    ]
    for day in DAYS:
        files.extend(
            raw / "opensky_samples" / day / f"states_{day}-{hour:02d}.csv.tar" for hour in range(24)
        )
        files.extend(
            raw / "iem_metar" / f"{station}_{day}.csv"
            for station in ("EHAM", "EBBR", "EDDL", "EDDK")
        )
    return files


def run(*args: str) -> None:
    print("+ airops", *args, flush=True)
    subprocess.run([sys.executable, "-m", "airops.cli", *args], cwd=ROOT, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", action="store_true", help="replace the two local day partitions")
    parser.add_argument("--dbt", help="path to the isolated dbt executable")
    args = parser.parse_args()
    if os.getenv("CLICKHOUSE_HOST", "localhost") not in {"localhost", "127.0.0.1", "::1"}:
        parser.error("This command only targets local ClickHouse.")
    if os.getenv("CLICKHOUSE_DB", "airops") != "airops":
        parser.error("Migrations and marts require the airops database.")
    missing = [p for p in inputs() if not p.is_file() or not p.stat().st_size]
    if missing:
        for path in missing:
            print("Missing or empty:", path.relative_to(ROOT))
        return 1
    print("All required files present. See docs/runbooks/local-replay.md for verification.")
    if not args.build:
        return 0
    binary = "Scripts/dbt.exe" if os.name == "nt" else "bin/dbt"
    dbt = shutil.which(args.dbt or str(ROOT / ".venv-dbt" / binary))
    if not dbt:
        parser.error("Install dbt-clickhouse in .venv-dbt or supply --dbt.")
    run("migrate")
    for day in DAYS:
        for stage in ("ingest", "reconstruct", "detect-events", "load-metar"):
            run(stage, "--day", day)
    run("compute-asma", "--days", ",".join(DAYS))
    project = ROOT / "analytics/dbt_airops"
    subprocess.run(
        [str(Path(dbt).resolve()), "build", "--profiles-dir", str(project)],
        cwd=project,
        env={**os.environ, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false"},
        check=True,
    )
    failures = []
    for day in DAYS:
        for stage in ("validate-day3", "validate-tier-b1"):
            try:
                run(stage, "--day", day)
            except subprocess.CalledProcessError:
                failures.append(f"{stage} {day}")
    if failures:
        print("Non-zero validation exits. Review the results above:", ", ".join(failures))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
