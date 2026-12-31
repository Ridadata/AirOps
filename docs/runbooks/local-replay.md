# Local replay

The API reads the dbt mart. Running migrations alone creates the input tables, so an empty installation still needs the two-day build. The raw corpus is excluded from Git. Use a research copy you are allowed to access.

## Start the local services

From the repository root, use Python 3.12 or 3.13, Docker Compose v2 and a dedicated Python environment. On Windows replace `.venv/bin/python` with `.venv/Scripts/python.exe`, and do the same for the dbt environment.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
python -m venv .venv-dbt
.venv-dbt/bin/python -m pip install "dbt-clickhouse==1.10.2"
docker compose up -d --wait clickhouse
```

The database listens on loopback. Its Docker volume is **airops_clickhouse_data** with the default project name. To use an existing installation, start the API and check `/v1/ready` first. Skip the rebuild if you already have the two days.

## Assemble historical inputs

Use the following paths under `data/raw/`. Keep the source versions together so the reference population stays comparable. Use the [source inspection notes](../measurements/day1_source_inspection.md) and [OPDI census](../measurements/opdi_census.md) when checking coverage.

| Directory | Input |
|---|---|
| `opensky_samples/YYYY-MM-DD/` | OpenSky hourly `states_YYYY-MM-DD-HH.csv.tar`, hours 00–23 for each day |
| `ourairports/` | OurAirports `airports.csv` and `runways.csv` from the research snapshot |
| `opdi/` | OPDI v002 `flight_list_202206.parquet` and `flight_events_20220620_20220630.parquet` |
| `eurocontrol/` | EUROCONTROL PRU `Airport_Traffic.xlsx` or the cached `airport_traffic_anchors.parquet` |
| `iem_metar/` | `ICAO_YYYY-MM-DD.csv` for EHAM, EBBR, EDDL and EDDK |

If the OpenSky or METAR files are missing, these commands fetch them over the network. The archive downloader uses Bash and GNU tools. The OPDI, OurAirports and EUROCONTROL files must be supplied separately from the [source list](../../README.md#data-sources). Run the traffic extraction only when starting from the workbook.

```bash
for day in 2022-06-20 2022-06-27; do
  bash scripts/fetch_day.sh "$day" || exit 1
  .venv/bin/python -m airops.cli fetch-metar --day "$day" || exit 1
done
.venv/bin/python -m airops.cli extract-traffic
```

Check the files before changing the warehouse. The preflight checks names and nonempty files. To check an archive in depth, run `python scripts/verify_archive.py PATH_TO_TAR` to decompress the gzip payload.

```bash
.venv/bin/python scripts/rebuild.py
```

## Rebuild and review the results

**This replaces the two recorded day partitions and rebuilds the dbt tables.** Use an isolated local database if preserving existing results matters. A custom local HTTP port can be selected with `CLICKHOUSE_PORT` for both Python and dbt. Do not run concurrent rebuilds.

```bash
.venv/bin/python scripts/rebuild.py --build
```

The script runs migrations, ingest, reconstruction, event detection, weather loading, a joint ASMA calibration over both Mondays, dbt build and both validation tiers. Supply `--dbt PATH` for a dbt installation outside `.venv-dbt`.

The recorded corpus produces a **nonzero exit** at the end. Check the final summary. Only `validate-tier-b1 2022-06-20` should fail, with EDDK at 172/204. Other failures require investigation. A missing file, broken import or failed dbt test is a build problem. Keep the validation band fixed when investigating measurement differences.

## Open and check the app

```bash
.venv/bin/python -m uvicorn services.api.main:app --host 127.0.0.1 --port 8000
```

- [Process health](http://127.0.0.1:8000/v1/health) responds even before the warehouse is ready.
- [Readiness](http://127.0.0.1:8000/v1/ready) needs a nonempty airport mart. For a 503, check `docker compose ps`, the selected port and the dbt result.
- [Schiphol](http://127.0.0.1:8000/?screen=airport&airport=EHAM&day=2022-06-27) should show 635 arrivals. Select the 09:15 UTC interval, enable the interval checkbox and filter for MJF6B on 18C.
- [Validation](http://127.0.0.1:8000/?screen=validation&day=2022-06-20) should show a failed daily count check. Switch to June 27 to compare.

Use Ctrl+C to stop the API and `docker compose stop clickhouse` to keep the data. **Avoid `make clean` and `docker compose down -v` when preserving the warehouse.**
