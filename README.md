# AirOps

**Open-data aviation operations reconstruction.** How much of an airport's arrival operational state can be
rebuilt from public surveillance and weather data alone — and how rigorously can that reconstruction be
proven correct?

> **Research / non-commercial.** OpenSky's data licence permits use "solely for the purpose of non-profit
> research, non-profit education, commercial internal testing and evaluation of the data, or for government
> purposes". Not for operational use. Not certified for anything.

> **This is a replay of archived data.** The corpus is two Mondays in June 2022. Everything below is
> reconstructed from OpenSky ADS-B archives — **not live, not operational.**

**Status: G1–G5 pass. G6 blocked, G7 in progress.** Architecture: [`project_description.md`](project_description.md) ·
Plan: [`execution_plan_7days.md`](execution_plan_7days.md) ·
Learning: [`docs/learning/`](docs/learning/)

| Gate | | |
|---|---|---|
| G1 | Real historical data queryable in ClickHouse | ✅ |
| G2 | Flight legs and trajectories reconstructed | ✅ |
| G3 | Touchdown + ASMA entry compared against OPDI | ✅ |
| G4 | Airport metrics over a real historical day | ✅ |
| G5 | Live OpenSky enters the same canonical model | ✅ |
| G6 | Cloud deploys and destroys via Terraform | ⛔ [ADR-032](docs/adr/ADR-032-cloud-provider-under-a-structural-cost-constraint.md) · IaC verified against an emulator only, [ADR-033](docs/adr/ADR-033-localstack-for-iac-verification.md) |
| G7 | Every subsystem explicable without AI | ◐ reference written ([`SYSTEM_REFERENCE.md`](docs/learning/SYSTEM_REFERENCE.md)); the explain-it-unaided standard is not something a written document can evidence |

---

## What works today

```bash
docker compose up -d clickhouse
python -m airops.cli migrate
bash scripts/fetch_day.sh 2022-06-27
python -m airops.cli ingest --day 2022-06-27          # idempotent
python -m airops.cli reconstruct --day 2022-06-27     # legs and trajectories
python -m airops.cli detect-events --day 2022-06-27   # touchdown, ASMA entry
python -m airops.cli compute-asma --day 2022-06-27    # transit, additional time
python -m airops.cli validate-day3 --day 2022-06-27   # Tier A vs OPDI
python -m airops.cli validate-tier-b1 --day 2022-06-27
python -m airops.cli replay --airport EHAM --day 2022-06-27 --speed max
python -m uvicorn services.api.main:app               # read API + three screens
```

## Measured results

All figures below are read from ClickHouse, not transcribed.
Full detail and the SQL: [`docs/measurements/corpus_and_results.md`](docs/measurements/corpus_and_results.md).

### Corpus

| Day | Observations | Distinct aircraft |
|---|---|---|
| 2022-06-20 | 1,211,528 | 3,435 |
| 2022-06-27 | 1,214,119 | 3,290 |
| **Total** | **2,425,647** | **4,970** |

Reconstructed: **18,796** flight legs, **2,555** touchdowns, **2,519** ASMA ring entries.
36 arrivals have a touchdown but no observed 40 NM crossing; their transit is stored absent, never as zero.

### Tier A — touchdown timing against OPDI ([detail](docs/measurements/day3_touchdown_validation.md))

Agreement, not accuracy. OPDI derives from the same OpenSky feed this project ingests, so common-mode
error moves both together and this is an upper bound on correctness.

| Metric | 2022-06-20 | 2022-06-27 |
|---|---|---|
| OPDI eligible | 1,198 | 1,384 |
| **Matched** | **1,071** | **1,232** |
| Median Δt | +4.3 s | +4.5 s |
| p95 \|Δt\| | 19.2 s | 19.3 s |
| Within 30 s | 99.4% | 99.3% |

Both days pass, on thresholds unchanged from pre-registration.

### Runway — physical strip

| Day | Strip agreement | Evaluated | Abstained |
|---|---|---|---|
| 2022-06-20 | 96.2% | 1,065 | 40 |
| 2022-06-27 | 98.3% | 1,229 | 19 |

OPDI's label names the physical strip, so 18R and 36L are indistinguishable to the comparison.
**Runway direction is not externally validated**, and nothing here claims it is.

### Tier B1 — arrival counts against EUROCONTROL ([detail](docs/measurements/tier_b1_arrival_counts.md))

Pre-registered band: ratio within [0.85, 1.05].

| Day | Airports inside band | Median ratio | Verdict |
|---|---|---|---|
| 2022-06-20 | 3 of 4 | 0.9827 | **FAIL** |
| 2022-06-27 | 4 of 4 | 0.9829 | PASS |

**One of the two days fails**, on EDDK at 0.8431. The threshold was fixed before the second day was
measured and has not been moved since. A gate adjusted after seeing the result is not a gate.

### Live path ([detail](docs/measurements/live_path_equivalence.md))

Historical archives and the live REST feed run through one shared normaliser and are required to produce
identical canonical output — `tests/unit/test_source_equivalence.py`. Measured on the real feed:
4 of 4 polls, 871 state vectors, 221 aircraft, 871 canonical rows, zero quarantined.
152 of those rows carry no barometric altitude and arrive as nulls.

**Durability** ([detail](docs/measurements/live_durability.md)). Every response is framed with a CRC,
appended and fsynced before the poll counts as collected; segments are sealed, uploaded and checkpointed
before any local copy is removed. Measured across a `kill -9` and a restart on the live feed: **4 of 4**
records survived, no segment carried damage, and all **7** records were readable back from the object
store after upload. The store is an emulator — the path is proven, **off-site durability is not**.

**Proven under real systemd** ([detail](docs/measurements/supervised_soak.md)). A 65-minute
supervised soak on Linux: SIGKILL recovered in 10 s with the open segment sealed and uploaded, a
41-minute R2 outage built an 8-segment backlog that drained in **93 s** with **0 lost and 0
duplicated**, 27 minutes of disk-critical pause wrote **0 bytes**, and all four Datadog monitors fired
on real conditions. 34/34 objects verified byte-identical in the bucket.

**Running as a service** ([detail](docs/measurements/live_service_resilience.md)). `collect-live
--duration 0` runs until signalled and seals cleanly on SIGTERM; a systemd unit restarts it. When free
disk reaches 1 GiB the collector **pauses collecting and says so** — §22.2 forbids deleting raw to
reclaim space, and a recorded gap is a known hole where a full disk is an unknown one. `airops health`
answers six questions from the spool on disk, so it works on a collector that is **already dead**.
Proved by killing a collector with a backlog of **4 unconfirmed segments** and restarting it: **0 records
lost, 0 uploaded twice**, drained in 1.4 s.

**40 NM crossing events in OPDI: 0.** OPDI v002 has no distance-ring event, so ASMA entry has no external
reference — see [ADR-026](docs/adr/ADR-026-opdi-touchdown-reference.md).

---

## Architecture in one paragraph

Historical archives and live collection converge on a single `CanonicalObservation` model. Everything
downstream is forbidden from knowing which source a row came from — enforced by an import-linter contract
and by an equivalence test that encodes the same observations twice and requires identical output. The
contract exists in two representations: Pydantic for definition and boundary validation, Arrow for bulk.
Bulk work is columnar; per-flight algorithms are plain readable Python. There is no orchestrator: each
stage is a partition-scoped CLI command that writes a `run_ledger` row, and idempotency comes from
deterministic partition replacement, not from a scheduler.

## Data sources

| Source | Use | Licence |
|---|---|---|
| [OpenSky state-vector archive](https://s3.opensky-network.org/data-samples/states/) | raw observations | Non-commercial research |
| [OpenSky live REST API](https://opensky-network.org/apidoc/) | live collection | Non-commercial research |
| [OPDI v002](https://www.opdi.aero/) (EUROCONTROL PRC × OpenSky) | validation ground truth | EUROCONTROL open data |
| [EUROCONTROL daily traffic](https://www.eurocontrol.int/) | Tier B1 reference | EUROCONTROL open data |
| [OurAirports](https://ourairports.com/data/) | airports, runway thresholds | Public domain |
| [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) | historical METAR | Academic/public |

## Repository layout

```
airops/contracts/   CanonicalObservation + Arrow schema + adapter protocol  (FROZEN)
airops/core/        pure algorithms, no I/O           (infrastructure-free; boundary enforced)
airops/adapters/    the only source-aware code        (archive, live REST, METAR)
airops/storage/     ClickHouse access, run ledger
airops/validation/  OPDI census, Tier A, Tier B1, ground reference
airops/cli/         migrate | ingest | reconstruct | detect-events | compute-asma | replay | health | ...
services/api/       read-only FastAPI over ClickHouse
services/collector/ poller, write-ahead spool, uploader (its own deployable)
airops/obs/         metric definitions, the OTLP export boundary, gap measurement
services/ui/        three screens, no framework and no build step
analytics/          dbt marts and their data tests
infrastructure/     Terraform: object storage, lifecycle, IAM. Verified against LocalStack,
                    which is a TEST FIXTURE and not durability (ADR-033).
                    systemd units and Datadog dashboard/monitor definitions
migrations/         ClickHouse DDL, with engine/partition/order rationale
docs/adr/           decisions, including those forced by real data
docs/measurements/  every number quoted above
```

## Development

```bash
python -m pip install -e ".[dev]"
python -m pytest tests/unit -q
python -m pytest tests/integration -m integration -q   # needs ClickHouse up
python -m ruff check . && python -m mypy airops services && lint-imports
```

Test suite: **613** Python unit, **51** integration, **49** JavaScript. CI runs all three; the
integration jobs bring up ClickHouse and LocalStack service containers. Coverage of the algorithm
modules is **95%**, measured and published rather than gated
([detail](docs/measurements/iac_localstack.md)).

**Continuous off-site durability** ([detail](docs/measurements/continuous_durability.md)). Sealed segments
upload to a real private Cloudflare R2 bucket **automatically**, from a loop running beside the poll loop.
Measured: in a 100 s run, three of four segments were off the host before collection finished; a 60 s
simulated outage produced a 2-segment backlog with zero loss and zero premature deletion, which a restart
reconciled from the checkpoint and uploaded exactly once. The uploader needed **no code change** to reach a
real provider — configuration is `AIROPS_S3_*`, never `R2_*`. This is **not** production HA: one bucket, one
region, no failover, no measured cost, and durability still lags by up to one rotation window.

**Off-site durability, first proof** ([detail](docs/measurements/r2_off_site_durability.md)). Sealed segments upload to
a real private Cloudflare R2 bucket. Measured: a live sample of 669 state vectors sealed, uploaded and
re-downloaded byte-identically with every frame still passing CRC; a second uploader run moved nothing; and
a segment was recovered from R2 after the local copy was made unavailable. The uploader needed **no code
change** to reach a real provider — configuration is `AIROPS_S3_*`, never `R2_*`. This is **not** production
HA: one bucket, one region, no failover, no measured cost. LocalStack remains what CI verifies.

**Observability** ([detail](docs/measurements/observability.md)). The collector emits OpenTelemetry
metrics — poll outcomes, acquisition gap, spool and checkpoint state, upload health, quarantine by reason.
Instrumentation names no vendor: the application speaks OTLP to an endpoint from the environment, and a
profile-gated agent in `docker-compose.yml` is the only place a backend is chosen. A test greps the source
for vendor names and credentials and fails on a hit. Nothing is exported unless an endpoint is configured.

**Honesty check.** `tests/unit/test_readme_honesty.py` fails the build if this file quotes a number that
`docs/measurements/` does not contain, uses classifier vocabulary for what is agreement, over-states what
the runway comparison can actually see, or uses a superlative with nothing adjacent to check it. The project's core risk
is overclaiming, and a build failure is the only form of that discipline which survives a deadline.

**Environment notes.** Developed on Python 3.13 (`pyproject` targets ≥3.12; CI runs 3.12). Docker Desktop
on Windows needed `DOCKER_CONFIG` pointed at a credential-store-free config to pull public images from Git
Bash. TLS interception by a local security product required verifying against the OS trust store — see
[the runbook](docs/runbooks/tls-trust-and-certificate-failures.md); disabling verification was not
acceptable.
