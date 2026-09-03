# AirOps

**Open-data aviation operations reconstruction.** How much of an airport's arrival operational state can be
rebuilt from public surveillance and weather data alone — and how rigorously can that reconstruction be
proven correct?

> **Research / non-commercial.** OpenSky's data licence permits use "solely for the purpose of non-profit
> research, non-profit education, commercial internal testing and evaluation of the data, or for government
> purposes". Not for operational use. Not certified for anything.

**Status: Day 1 of 7 complete.** Architecture: [`project_description.md`](project_description.md) ·
Plan: [`execution_plan_7days.md`](execution_plan_7days.md) ·
Learning: [`docs/learning/`](docs/learning/)

---

## What works today

Real historical OpenSky state vectors → canonical observations → ClickHouse, idempotently.

```bash
docker compose up -d clickhouse
python -m airops.cli migrate
bash scripts/fetch_day.sh 2022-06-27          # ~3.5 GB, ~3 h  (see measurements below)
python -m airops.cli ingest --day 2022-06-27  # idempotent
python -m airops.cli query "SELECT count(), uniqExact(icao24) FROM obs_state_vector"
python -m airops.cli opdi-census --day 2022-06-27
```

## Measured results

All figures below are **measured**, on real data, on 2026-09-01. Nothing here is estimated.
Full detail: [`docs/measurements/`](docs/measurements/).

### Ingest — 2022-06-27, hours 09–15, four NW-European airports

| Metric | Value |
|---|---|
| Raw rows read | 17,732,678 |
| Out of bounding box | 15,899,856 |
| Quarantined (no `lastposupdate`) | 1,351,664 |
| Duplicates removed | 67,362 (~16%) |
| **Canonical rows in ClickHouse** | **413,796** |
| Distinct aircraft | 1,924 |
| Wall time | ~21 s |
| Adapter throughput | ~1.0 M raw rows/s |
| **Idempotency** | two runs → identical row counts and identical content checksums, both tables |

### Source characteristics ([detail](docs/measurements/day1_source_inspection.md))

| Metric | Value |
|---|---|
| OpenSky S3, single connection | 87 KB/s |
| OpenSky S3, 6 parallel byte-ranges of one file | **375 KB/s** |
| Archive hour, compressed / decompressed | 171 MB / 469 MB (2.73:1) |
| Rows per archive hour (global) | 2,858,582 |
| Rows inside our bbox | 2.94% of global |
| Rows with no `lastposupdate` | 7.73% |
| Duplicate rate in bbox | 16.6% |

### Pydantic vs columnar ([detail](docs/measurements/pydantic_vs_arrow.md))

| Approach | Throughput | Python-heap peak |
|---|---|---|
| Pydantic, one model per row | 105,019 rows/s | 139.7 MB |
| Columnar (Polars/Arrow) | 21,333,704 rows/s | ~0 MB |
| **Speedup** | **203×** (with all output columns consumed) | |

### ClickHouse `ORDER BY` — same query, same rows returned

| Table | `ORDER BY` | Granules read | Rows read | Bytes read |
|---|---|---|---|---|
| `obs_state_vector` | `(icao24, event_time)` | **1 / 51** | **8,192** | **16 KiB** |
| `obs_reversed` | `(event_time, icao24)` | 51 / 51 | 413,796 | 808 KiB |

### OPDI validation population ([detail](docs/measurements/opdi_census.md))

| airport | arrivals | eligible touchdowns | coverage |
|---|---|---|---|
| EHAM | 646 | 618 | 95.7% |
| EBBR | 276 | 270 | 97.8% |
| EDDL | 258 | 240 | 93.0% |
| EDDK | 227 | 152 | 67.0% |
| **total** | **1,407** | **1,280** | **91.0%** |

**40 NM crossing events: 0.** OPDI v002 has no distance-ring event, so ASMA entry has no external
reference — see [ADR-026](docs/adr/ADR-026-opdi-touchdown-reference.md).

---

## Architecture in one paragraph

Historical archives and (later) live collection converge on a single `CanonicalObservation` model. Everything
downstream is forbidden from knowing which source a row came from — enforced by an import-linter contract and,
from Day 5, an equivalence test. The contract exists in two representations: Pydantic for definition and
boundary validation, Arrow for bulk. Bulk work is columnar; per-flight algorithms will be plain readable
Python. There is no orchestrator: each stage is a partition-scoped CLI command that writes a `run_ledger` row,
and idempotency comes from deterministic partition replacement, not from a scheduler.

## Data sources

| Source | Use | Licence |
|---|---|---|
| [OpenSky state-vector archive](https://s3.opensky-network.org/data-samples/states/) | raw observations | Non-commercial research ([LICENSE.txt](data/raw/opensky_samples/) ships in every archive) |
| [OPDI v002](https://www.opdi.aero/) (EUROCONTROL PRC × OpenSky) | validation ground truth | EUROCONTROL open data |
| [OurAirports](https://ourairports.com/data/) | airports, runway thresholds | Public domain |
| [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) | historical METAR (Day 3) | Academic/public |

## Repository layout

```
airops/contracts/   CanonicalObservation + Arrow schema + adapter protocol  (FROZEN)
airops/core/        pure algorithms, no I/O            (empty until Day 2; boundary enforced)
airops/adapters/    the only source-aware code
airops/storage/     ClickHouse access, run ledger
airops/validation/  OPDI census; Tier A harness on Day 3
airops/cli/         migrate | ingest | opdi-census | query
migrations/         ClickHouse DDL, with engine/partition/order rationale
scripts/            resumable parallel-range fetchers
benchmarks/         pydantic_vs_arrow
docs/adr/           decisions, incl. three forced by real data on Day 1
docs/measurements/  every number quoted above
docs/learning/      reverse-engineering checkpoints
```

## Development

```bash
python -m pip install -e ".[dev]"
python -m pytest tests/unit -q     # 27 tests
python -m ruff check . && python -m mypy airops && lint-imports
```

**Environment notes.** Developed on Python 3.13 (`pyproject` targets ≥3.12; CI runs 3.12). `make` is not
installed on the dev machine, so every Makefile target is a thin wrapper over a `python -m airops.cli`
command you can run directly. Docker Desktop on Windows needed `DOCKER_CONFIG` pointed at a credential-store-free
config to pull public images from Git Bash.
