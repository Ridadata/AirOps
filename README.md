[![AirOps — Amsterdam Schiphol arrival tracks on June 27, 2022. Flight MJF6B is highlighted in gold.](docs/images/airops.png)](docs/images/airops.png)

<p align="center">
  <a href="https://github.com/Ridadata/AirOps/actions/workflows/ci.yml"><img src="https://github.com/Ridadata/AirOps/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-Polars%20%2B%20Arrow-2563eb?labelColor=0d2345" alt="Python with Polars and Arrow">
  <img src="https://img.shields.io/badge/ClickHouse-dbt-f1b947?labelColor=0d2345" alt="ClickHouse and dbt">
  <img src="https://img.shields.io/badge/FastAPI-Read%20API-00887c?labelColor=0d2345" alt="FastAPI">
</p>

<p align="center">
  <b><a href="#walkthrough">Watch the demo</a> · <a href="#architecture">Architecture</a> · <a href="#validation">Results</a> · <a href="#quickstart">Run locally</a> · <a href="#live-collector">Collector</a> · <a href="#development">Tests</a></b>
</p>

# AirOps

**How long does it take an aircraft to land after it enters an airport’s arrival area?** AirOps reconstructs each approach from archived OpenSky ADS-B reports, adds the weather observed at the time, and compares the result with similar approaches.

| Position reports | Aircraft | Flight legs | Touchdowns | Observed ring entries |
|---:|---:|---:|---:|---:|
| **2,425,647** | **4,970** | **18,796** | **2,555** | **2,519** |

The replay covers two Mondays, June 20 and 27, 2022, at Amsterdam Schiphol, Brussels, Düsseldorf and Cologne Bonn. **Historical data, not live.** For non-commercial research only. Do not use these estimates for flight operations.

## Walkthrough

[![AirOps walkthrough from the Schiphol arrival timeline to MJF6B’s approach, then the validation dashboard](docs/screenshots/walkthrough.gif)](docs/screenshots/walkthrough.gif)

### Follow the gold track

The cover shows traffic approaching Schiphol on June 27. The gold line follows **MJF6B** to runway **18C**, one of **635 arrivals** reconstructed that day.

| In the dashboard | What to look for |
|---|---|
| [Airport timeline](docs/screenshots/airport.png) | Choose Amsterdam Schiphol and select the quarter-hour starting at 09:15 UTC. The weather panel updates with the selected interval. |
| [Arrival list](docs/screenshots/filter.png) | Enable the interval filter, select runway `18C` and search for `MJF6B`. Open the matching row. |
| [Flight reconstruction](docs/screenshots/flight.png) | Compare the altitude profile with the ground track. The shaded window runs from entry into the 40 NM arrival area to the inferred touchdown. |
| [Validation dashboard](docs/screenshots/validation.png) | Switch between the two Mondays. Touchdown timing passed on both days, while daily arrival counts fell outside the accepted range on June 20. |

[![Flight MJF6B approaching Amsterdam Schiphol, with altitude, speed, transit time and ground track](docs/screenshots/flight.png)](docs/screenshots/flight.png)

MJF6B spent **20.5 minutes** inside the Arrival Sequencing and Metering Area (ASMA). That was **9.3 minutes longer** than the reference transit for similar approaches. The comparison alone cannot tell us whether weather, traffic or another factor caused the difference.

<details>
<summary><strong>Open the airport and validation screens at full size</strong></summary>

[![Airport dashboard with interval traffic, ASMA coverage and weather at Schiphol](docs/screenshots/airport.png)](docs/screenshots/airport.png)

[![Comparison of arrival counts and touchdown timing on June 20](docs/screenshots/validation.png)](docs/screenshots/validation.png)

</details>

<details>
<summary><strong>Mobile views of all three screens</strong></summary>

<p align="center">
  <a href="docs/screenshots/airport-mobile.png"><img width="31%" src="docs/screenshots/airport-mobile.png" alt="Mobile airport dashboard"></a>
  <a href="docs/screenshots/flight-mobile.png"><img width="31%" src="docs/screenshots/flight-mobile.png" alt="Mobile flight detail"></a>
  <a href="docs/screenshots/validation-mobile.png"><img width="31%" src="docs/screenshots/validation-mobile.png" alt="Mobile validation dashboard"></a>
</p>

</details>

## Architecture

[![AirOps data flow from historical observations and weather through the canonical contract, ClickHouse, dbt, FastAPI and three views](docs/images/architecture.png)](docs/images/architecture.png)

[Vector diagram](docs/images/architecture.svg) · [Download high-resolution PNG](docs/images/architecture.png)

The dashboard reads flight and weather data from ClickHouse. The runway diagram uses the OurAirports snapshot directly. OPDI and EUROCONTROL supply separate checks on reconstructed flights.

| Stage | What happens | Implementation |
|---|---|---|
| Ingest | Source adapters filter and normalise observations. Pydantic defines the record contract and Arrow moves batches. | [Adapters](airops/adapters/) · [Contract](airops/contracts/) |
| Reconstruct | Python separates flight legs, detects touchdowns, assigns runway strips where evidence permits and estimates ASMA entry. | [Algorithms](airops/core/) · [Pipelines](airops/pipelines/) |
| Aggregate | ClickHouse stores events and weather. dbt builds quarter-hour metrics with sample counts and weather age. | [Migrations](migrations/) · [Airport mart](analytics/dbt_airops/models/marts/airport_interval_15m.sql) |
| Compare | OPDI supplies touchdown references. EUROCONTROL supplies daily arrival counts. Validation rows retain method versions and timestamps. | [Validation](airops/validation/) |
| Serve | FastAPI returns read-only results. The browser renders interactive SVG charts without a frontend build. | [API](services/api/) · [UI](services/ui/) |

**Missing observations stay missing.** For 36 arrivals the aircraft touched down without an observed ring crossing. AirOps leaves their transit times absent. Recording a zero would incorrectly rank those flights among the fastest approaches.

[System reference](docs/learning/SYSTEM_REFERENCE.md) · [Design decisions](docs/adr/) · [ASMA methodology](docs/measurements/asma_transit_and_additional_time.md) · [Reprocessing evidence](docs/measurements/ingest_idempotency.md)

## Validation

On both days, more than **99%** of matched touchdowns were within 30 seconds of the OPDI reference. Counting arrivals was harder. At Cologne Bonn on June 20, AirOps detected **172** arrivals while EUROCONTROL Network Manager reported **204**.

[![Seven of eight airport-days met the pre-registered count threshold. Cologne Bonn on June 20 fell below it.](docs/images/arrival-counts.svg)](docs/measurements/corpus_and_results.md)

The shaded band marks the pre-registered range of 0.85 to 1.05. A ratio of 1 means the daily counts agree. The June 20 Cologne Bonn ratio of **0.8431** falls below the lower bound.

<details>
<summary><strong>Compare touchdown timing, runway strips and daily counts</strong></summary>

| Measurement | June 20 | June 27 |
|---|---:|---:|
| Observations | 1,211,528 | 1,214,119 |
| OPDI eligible touchdowns | 1,198 | 1,384 |
| Matched touchdowns | 1,071 | 1,232 |
| Median signed time difference | +4.3 s | +4.5 s |
| Matched within 30 s | 99.4% | 99.3% |
| Physical strip agreement | 96.2% | 98.3% |
| Airports inside the daily count band | **3 of 4 · Fail** | **4 of 4 · Pass** |

</details>

**What can the comparison establish?** OPDI and AirOps share OpenSky observations. Timing agreement can hide errors common to both. OPDI identifies the physical strip, so runway direction is not externally validated. OPDI also has no 40 NM crossing event to check ASMA entry against.

[Rebuild results](docs/measurements/local-rebuild.md) · [Full tables and SQL](docs/measurements/corpus_and_results.md) · [Touchdown validation](docs/measurements/day3_touchdown_validation.md) · [Arrival counts](docs/measurements/tier_b1_arrival_counts.md)

## Quickstart

**Exploring the project?** The [walkthrough](#walkthrough) and [recorded results](docs/measurements/corpus_and_results.md) open directly on GitHub.

**Setting up a new warehouse?** Follow the [two-day rebuild guide](docs/runbooks/local-replay.md). The source archives are excluded from Git. The guide covers the required inputs, isolated dbt environment and validation checks.

**Already have the local warehouse?** Use Python 3.12 or 3.13 and Docker Compose to start the app.

```bash
git clone https://github.com/Ridadata/AirOps.git
cd AirOps
python -m venv .venv
source .venv/bin/activate  # PowerShell users can run .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
docker compose up -d --wait clickhouse
python -m uvicorn services.api.main:app --host 127.0.0.1 --port 8000
```

Open [the dashboard](http://127.0.0.1:8000/) or [interactive API docs](http://127.0.0.1:8000/docs). Press **Ctrl+K** or **⌘K** to find an airport, callsign or leg ID. To stop, press Ctrl+C and run `docker compose stop clickhouse` to retain the database.

<details>
<summary><strong>Rebuild from cached inputs or replay one airport-day</strong></summary>

After installing dbt in its own environment and preparing the [source files](docs/runbooks/local-replay.md), run the preflight before rebuilding. The build replaces both local day partitions.

```bash
python scripts/rebuild.py
python scripts/rebuild.py --build
```

The recorded June 20 count failure gives the build a nonzero exit after both dates are evaluated. Check the summary before proceeding. To replay an existing day and inspect its checksum, run the following command.

```bash
python -m airops.cli replay --airport EHAM --day 2022-06-27 --speed max
```

</details>

<details>
<summary><strong>Read API examples</strong></summary>

| Request | Response |
|---|---|
| `GET /v1/health` | API process status |
| `GET /v1/ready` | Availability of a populated airport mart |
| `GET /v1/airports` | Airport metadata and dates available |
| `GET /v1/airports/EHAM/intervals?day=2022-06-27` | Quarter-hour counts, weather and ASMA coverage |
| `GET /v1/airports/EHAM/arrivals?day=2022-06-27&limit=2000` | Arrivals, runway assignments and leg IDs |
| `GET /v1/flights/{leg_id}/trajectory` | Observed positions and gaps |
| `GET /v1/validation/summary?day=2022-06-20` | Latest results by metric and airport |

</details>

## Live collector

The optional [collector](services/collector/) writes checksummed frames to disk, seals segments, uploads them and verifies object size before checkpointing. Local copies become eligible for removal only after confirmation and a grace period. The historical replay runs independently.

| Fault introduced during the previous supervised run | Measured recovery |
|---|---|
| Process killed mid-segment | Restarted in 10 s and recovered the open segment |
| Storage unavailable for 41 min | Drained the backlog in 93 s with zero lost or duplicated records |
| Low disk space | Paused collection for 27 min while uploads continued |

The run recorded **98.6%** poll completeness and a **24.6%** source timestamp gap. Successful requests can still return repeated snapshots. [Soak measurements](docs/measurements/supervised_soak.md) · [Storage usage](docs/measurements/r2_cost_and_usage.md)

## Development

**Status: G1–G5 passed. G6 covers cloud deployment and remains open. G7 is a personal learning checkpoint.**

The local replay and browser views are verified. The [R2 test procedure](docs/runbooks/r2-probe.md) has been exercised offline. Live provisioning, raw bucket adoption and billing evidence remain separate. The [learning roadmap](docs/learning/LEARNING_ROADMAP.md) describes the unaided walkthrough.

The suite includes **617** Python unit tests and **53** JavaScript tests, plus integration checks. CI runs all three. The replay determinism tests need a populated mart. A fresh CI warehouse skips those cases.

```bash
python -m pytest tests/unit -q
node --test "tests/ui/*.test.mjs"
python -m pytest tests/integration -m integration -q -rs
python -m ruff check .
python -m mypy airops services
lint-imports
bash tests/offline-probe.sh
```

## Data sources

| Source | Use | Licence |
|---|---|---|
| [OpenSky state-vector archive](https://s3.opensky-network.org/data-samples/states/) | raw observations | Non-commercial research |
| [OpenSky live REST API](https://opensky-network.org/apidoc/) | live collection | Non-commercial research |
| [OPDI v002](https://www.opdi.aero/) (EUROCONTROL PRC × OpenSky) | validation reference | EUROCONTROL open data |
| [EUROCONTROL daily traffic](https://www.eurocontrol.int/) | Tier B1 reference | EUROCONTROL open data |
| [OurAirports](https://ourairports.com/data/) | airports, runway thresholds | Public domain |
| [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) | historical METAR | Academic/public |
