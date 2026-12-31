<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="services/ui/assets/logo-dark.webp">
    <img src="services/ui/assets/logo-light.webp" alt="AirOps" width="224">
  </picture>
</p>

<h1 align="center">Airport arrivals reconstructed from open data</h1>

<p align="center">
  <a href="https://github.com/Ridadata/AirOps/actions/workflows/ci.yml"><img src="https://github.com/Ridadata/AirOps/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/Python-Arrow%20%2B%20Polars-245edb" alt="Python, Arrow and Polars">
  <img src="https://img.shields.io/badge/ClickHouse-dbt-e8ae31" alt="ClickHouse and dbt">
  <img src="https://img.shields.io/badge/FastAPI-Read%20API-0a9383" alt="FastAPI">
</p>

<p align="center">
  <a href="#screens">Screens</a> · <a href="#architecture">Architecture</a> · <a href="#quickstart">Quickstart</a> · <a href="#validation">Validation</a> · <a href="#live-collector">Collector</a> · <a href="#development">Development</a>
</p>

AirOps reconstructs aircraft approaches from archived ADS-B position reports. Pick an airport, inspect a busy quarter-hour, then follow an individual flight from its entry into the arrival area to its inferred touchdown.

[![Amsterdam Schiphol arrival dashboard with daily traffic, ASMA coverage, weather and the interval timeline](docs/screenshots/airport.png)](docs/screenshots/airport.png)

| Observations | Aircraft | Flight legs | Touchdowns | Observed ring entries |
|---:|---:|---:|---:|---:|
| **2,425,647** | **4,970** | **18,796** | **2,555** | **2,519** |

> **Historical replay, not live.** The screens cover June 20 and 27, 2022 at Amsterdam Schiphol, Brussels, Düsseldorf and Cologne Bonn. This is a non-commercial research project. Do not use these estimates for flight operations.

## Screens

### Airport · Find an arrival

On June 27, Schiphol recorded **635 reconstructed arrivals**. Select a bar to see the weather for that interval. Under **Arrivals**, filter by callsign, aircraft address, runway or the selected quarter-hour. Try `MJF6B` on runway `18C` at 09:15 UTC.

[![The arrivals list filtered to MJF6B on runway 18C](docs/screenshots/filter.png)](docs/screenshots/filter.png)

### Flight · Inspect the approach

[![MJF6B flight view showing its altitude, ground speed, ASMA window and ground track](docs/screenshots/flight.png)](docs/screenshots/flight.png)

The Arrival Sequencing and Metering Area (ASMA) starts at a **40 NM** ring around the airport. MJF6B spent **20.5 minutes** between entry and touchdown, **9.3 minutes** above its reference transit. That difference is a comparison with similar approaches. It cannot establish why the flight took longer.

### Validation · Check the evidence

[![June 20 validation dashboard showing touchdown comparisons, a failed count check at Cologne Bonn and measurement limits](docs/screenshots/validation.png)](docs/screenshots/validation.png)

On June 20, touchdown timing passed its gate while daily arrival counts failed at Cologne Bonn. Switch to June 27 to see a day when both passed. [Read the comparison](#validation).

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

## Quickstart

Use Python 3.12 or 3.13 and Docker Compose. The commands below assume a populated local warehouse. For a **fresh installation**, follow the [two-day rebuild guide](docs/runbooks/local-replay.md) first. The research archives are excluded from Git.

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

## Validation

| Measurement | June 20 | June 27 |
|---|---:|---:|
| Observations | 1,211,528 | 1,214,119 |
| OPDI eligible touchdowns | 1,198 | 1,384 |
| Matched touchdowns | 1,071 | 1,232 |
| Median signed time difference | +4.3 s | +4.5 s |
| Matched within 30 s | 99.4% | 99.3% |
| Physical strip agreement | 96.2% | 98.3% |
| Airports inside the daily count band | **3 of 4 · Fail** | **4 of 4 · Pass** |

**What failed?** At EDDK on June 20, AirOps detected 172 arrivals against 204 reported by EUROCONTROL Network Manager. The ratio of **0.8431** fell below the pre-registered lower bound of **0.85**. The threshold remains unchanged.

**What can the comparison establish?** OPDI and AirOps share OpenSky observations. Timing agreement can hide errors common to both. OPDI identifies the physical strip, so runway direction is not externally validated. OPDI also has no 40 NM crossing event to check ASMA entry against.

[Rebuild results](docs/measurements/local-rebuild.md) · [Full tables and SQL](docs/measurements/corpus_and_results.md) · [Touchdown validation](docs/measurements/day3_touchdown_validation.md) · [Arrival counts](docs/measurements/tier_b1_arrival_counts.md)

## Live collector

The optional [collector](services/collector/) writes checksummed frames to disk, seals segments, uploads them and verifies object size before checkpointing. Local copies become eligible for removal only after confirmation and a grace period. The historical replay runs independently.

| Fault introduced during the previous supervised run | Measured recovery |
|---|---|
| Process killed mid-segment | Restarted in 10 s and recovered the open segment |
| Storage unavailable for 41 min | Drained the backlog in 93 s with zero lost or duplicated records |
| Low disk space | Paused collection for 27 min while uploads continued |

The run recorded **98.6%** poll completeness and a **24.6%** source timestamp gap. Successful requests can still return repeated snapshots. [Soak measurements](docs/measurements/supervised_soak.md) · [Storage usage](docs/measurements/r2_cost_and_usage.md)

## Development

**Status: G1–G5 passed. G6 remains open. G7 is a personal learning checkpoint.**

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
