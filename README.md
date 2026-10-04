# AirOps

**Open-data aviation operations reconstruction.** How much of an airport's
arrival operational state can be rebuilt from public surveillance and weather
data alone — and how rigorously can that reconstruction be proven correct?

The second half of that question is the point of the project. Reconstructing
flight legs from ADS-B is a known exercise; establishing which of the resulting
numbers you are entitled to believe is not.

> **Research / non-commercial.** OpenSky's licence permits use "solely for the
> purpose of non-profit research, non-profit education, commercial internal
> testing and evaluation of the data, or for government purposes". Not for
> operational use. Not certified for anything.

> **The analytical corpus is a replay.** Two Mondays in June 2022, from OpenSky
> ADS-B archives — **not live, not operational.** A separate live collector
> exists and is the subject of its own evidence below; it feeds the same
> canonical model but no reconstruction in this README depends on it.

**Status: G1–G5 pass. G6 open, G7 re-scoped.**
Architecture: [`project_description.md`](project_description.md) ·
Decisions: [`docs/adr/`](docs/adr/) ·
Evidence: [`docs/measurements/`](docs/measurements/) ·
System reference: [`docs/learning/SYSTEM_REFERENCE.md`](docs/learning/SYSTEM_REFERENCE.md)

| Gate | | |
|---|---|---|
| G1 | Real historical data queryable in ClickHouse | ✅ |
| G2 | Flight legs and trajectories reconstructed | ✅ |
| G3 | Touchdown + ASMA entry compared against OPDI | ✅ |
| G4 | Airport metrics over a real historical day | ✅ |
| G5 | Live OpenSky enters the same canonical model | ✅ |
| G6 | Cloud deploys and destroys via Terraform | ⛔ Terraform for the real bucket is written and CI-validated; apply, import, destroy and a billing export are not done — [ADR-040](docs/adr/ADR-040-terraform-over-real-r2.md) |
| G7 | Every subsystem explicable without AI | ◐ reference written ([`SYSTEM_REFERENCE.md`](docs/learning/SYSTEM_REFERENCE.md)); the explain-it-unaided standard is not something a written document can evidence |

---

## What this is, and what it is not

**It is** a complete pipeline from public archives to validated operational
metrics, plus a live acquisition service whose durability has been tested by
breaking it on purpose.

**It is not:**

- **Not operational, and not certified.** Nothing here should inform a real
  movement.
- **Not production high availability.** One process, one bucket, one region, no
  failover.
- **Not externally validated on runway direction.** OPDI's label names the
  physical strip, so 18R and 36L are indistinguishable to the comparison.
- **Not free of a failing gate.** One of two validation days fails and is
  reported as failing; see Tier B1.
- **Not finished.** G6 is open and the README says which four parts are missing.

---

## Measured results

Every figure below is read from ClickHouse or from a recorded run, never
transcribed. A test fails the build if this file quotes a number
[`docs/measurements/`](docs/measurements/) does not contain.

### Corpus

| Day | Observations | Distinct aircraft |
|---|---|---|
| 2022-06-20 | 1,211,528 | 3,435 |
| 2022-06-27 | 1,214,119 | 3,290 |
| **Total** | **2,425,647** | **4,970** |

Reconstructed: **18,796** flight legs, **2,555** touchdowns, **2,519** ASMA ring
entries. Detail and the SQL:
[`corpus_and_results.md`](docs/measurements/corpus_and_results.md).

**36 arrivals have a touchdown but no observed 40 NM crossing.** Their transit is
stored absent, never as zero — writing zero would have placed them in the fastest
bucket of every chart that reads the column.

### Tier A — touchdown timing against OPDI

Agreement, not accuracy. OPDI derives from the same OpenSky feed this project
ingests, so common-mode error moves both together; this is an upper bound on
correctness, not a measure of it.
[Detail](docs/measurements/day3_touchdown_validation.md).

| Metric | 2022-06-20 | 2022-06-27 |
|---|---|---|
| OPDI eligible | 1,198 | 1,384 |
| **Matched** | **1,071** | **1,232** |
| Median Δt | +4.3 s | +4.5 s |
| p95 \|Δt\| | 19.2 s | 19.3 s |
| Within 30 s | **99.4%** | **99.3%** |

Both days pass, on thresholds unchanged from pre-registration.

### Runway — physical strip only

| Day | Strip agreement | Evaluated | Abstained |
|---|---|---|---|
| 2022-06-20 | 96.2% | 1,065 | 40 |
| 2022-06-27 | 98.3% | 1,229 | 19 |

**Runway direction is not externally validated**, and nothing here claims it is.

### Tier B1 — arrival counts against EUROCONTROL

Pre-registered band: ratio within [0.85, 1.05].
[Detail](docs/measurements/tier_b1_arrival_counts.md).

| Day | Airports inside band | Median ratio | Verdict |
|---|---|---|---|
| 2022-06-20 | 3 of 4 | 0.9827 | **FAIL** |
| 2022-06-27 | 4 of 4 | 0.9829 | PASS |

**One of the two days fails**, on EDDK at 0.8431. The threshold was fixed before
the second day was measured and has not been moved since. A gate adjusted after
seeing the result is not a gate.

### Live acquisition, proven by breaking it

A 65-minute soak under real systemd on Linux, against the live feed and a real
private Cloudflare R2 bucket.
[Detail](docs/measurements/supervised_soak.md).

| What was done to it | What happened |
|---|---|
| `SIGKILL` the running process | restarted in **10 s**; the segment open at the kill was recovered, sealed, uploaded |
| Object store unreachable for **41 min** | backlog of 8 segments, **nothing** confirmed or deleted while down |
| Store restored | drained in **93 s**, **0 records lost, 0 duplicated** |
| Free disk driven below the floor | collection paused for **27 min** and wrote **0 bytes**; uploads continued |
| Service stopped | sealed and drained on `SIGTERM`, exit 0, no segment abandoned |

Over the soak: **363** successful polls, **11,906** state vectors, **98.6%**
completeness, **107.7 MB** peak memory. All four alerts fired on real conditions
and three cleared themselves. Objects were verified byte-identically in the
bucket, frame by frame, with every CRC still passing.

**The acquisition gap over the same window was 24.6%** — and that is the feed's
doing, not the collector's. Reading the source's own timestamps back out of the
stored segments showed it republishing identical snapshots and skipping intervals;
completeness and gap measure different things and the project reports both.

### Off-site durability and cost

Sealed segments upload automatically to a real private R2 bucket. The uploader
needed **no code change** to reach a real provider — its configuration is
`AIROPS_S3_*`, never `R2_*`, so an emulator, R2 and S3 differ only by endpoint.
[Durability](docs/measurements/r2_off_site_durability.md) ·
[Continuous operation](docs/measurements/continuous_durability.md) ·
[Usage and cost](docs/measurements/r2_cost_and_usage.md).

The bucket currently holds **51** objects and **6,600,215** bytes — **0.0660%**
of R2's 10 GB free allowance and **0.0102%** of its monthly write allowance. At
the measured write rate a continuously running collector fills the free tier in
roughly 90 days, and storage binds before operations do.

This is a usage reading, **not an invoice.** No billing period has closed.

---

## Architecture

Historical archives and live collection converge on a single
`CanonicalObservation`. Everything downstream is forbidden from knowing which
source a row came from, and that is enforced twice rather than conventionally: an
import-linter contract forbids the dependency, and an equivalence test encodes
the same observations through both adapters and requires identical canonical
output.

The contract exists in two representations — Pydantic for definition and boundary
validation, Arrow for bulk movement — because Pydantic validates one record well
and a million slowly, while Arrow does the reverse. A parity test fails if they
drift apart.
[Reasoning](docs/measurements/pydantic_vs_arrow.md).

There is no orchestrator. Each stage is a partition-scoped CLI command that
writes a `run_ledger` row, and idempotency comes from deterministic partition
replacement rather than from a scheduler: re-ingesting a day drops that day's
partition and rewrites it.
[Proof](docs/measurements/ingest_idempotency.md).

### The live collector

Its own deployable, because it is the one component whose downtime destroys data
permanently — a poll not made cannot be made later. It installs without the
analytics stack and runs as `python -m services.collector`.

```
poll ─▶ frame(len|crc32|payload) ─▶ append + fsync ─▶ rotate ─▶ seal(.ok)
                                                                   │
                     delete ◀─ grace ◀─ checkpoint ◀─ verify ◀─ PUT
```

Every ordering in that chain is load-bearing. A poll counts as collected only
after its record is fsynced; the seal marker is written last so a crash leaves a
segment unsealed rather than falsely complete; the object key is derived from the
segment's own filename so a re-upload is byte-identical and therefore idempotent;
and a local copy is removed only after the checkpoint confirms it. A crash
between PUT and checkpoint costs a re-upload — the reverse order would cost data.

On restart the spool is truncated to its last CRC-valid frame and sealed. Under
disk pressure the collector **pauses collecting and says so** rather than
deleting anything, with hysteresis so the state cannot flap.
`airops health` answers from the spool on disk, so it reports truthfully on a
collector that is already dead.

---

## Quickstart

```bash
docker compose up -d clickhouse
python -m pip install -e ".[dev]"
python -m airops.cli migrate

bash scripts/fetch_day.sh 2022-06-27
python -m airops.cli ingest        --day 2022-06-27   # idempotent
python -m airops.cli reconstruct   --day 2022-06-27   # legs and trajectories
python -m airops.cli detect-events --day 2022-06-27   # touchdown, ASMA entry
python -m airops.cli compute-asma  --day 2022-06-27   # transit, additional time
python -m airops.cli validate-day3 --day 2022-06-27   # Tier A vs OPDI
python -m airops.cli validate-tier-b1 --day 2022-06-27

python -m airops.cli replay --airport EHAM --day 2022-06-27 --speed max
python -m uvicorn services.api.main:app               # read API + three screens
```

The live collector is separate, and opt-in:

```bash
python -m services.collector collect-live --duration 0   # until signalled
python -m services.collector health --probe-remote       # exit 0/1/2
```

---

## Repository layout

```
airops/contracts/   CanonicalObservation + Arrow schema + adapter protocol  (FROZEN)
airops/core/        pure algorithms, no I/O           (infrastructure-free; boundary enforced)
airops/adapters/    the only source-aware code        (archive, live REST, METAR)
airops/storage/     ClickHouse access, run ledger
airops/validation/  OPDI census, Tier A, Tier B1, ground reference
airops/obs/         metric definitions, the OTLP export boundary, gap measurement
airops/cli/         migrate | ingest | reconstruct | detect-events | compute-asma | replay | ...
services/collector/ poller, write-ahead spool, uploader, disk guard, health  (own entry point)
services/api/       read-only FastAPI over ClickHouse
services/ui/        three screens, no framework and no build step
analytics/          dbt marts and their data tests
infrastructure/     Terraform. environments/local = LocalStack, a TEST FIXTURE and not
                    durability (ADR-033). environments/r2 = the real bucket, import target,
                    prevent_destroy. environments/r2-probe = disposable, for the destroy proof.
                    Plus systemd units and Datadog dashboard/monitor definitions
migrations/         ClickHouse DDL, with engine/partition/order rationale
docs/adr/           decisions, including those forced by real data
docs/measurements/  every number quoted above
docs/runbooks/      failures that cost time, written down
```

---

## Development

```bash
python -m pytest tests/unit -q
python -m pytest tests/integration -m integration -q   # needs ClickHouse up
python -m pytest tests/integration -m iac -q           # needs LocalStack up
node --test "tests/ui/*.test.mjs"
python -m ruff check . && python -m mypy airops services && lint-imports
```

Test suite: **613** Python unit, **51** integration, **49** JavaScript.
CI runs all three, across four jobs; the integration jobs bring up ClickHouse
and LocalStack service containers. Branch coverage of the algorithm modules is
**95%**, measured and published rather than
gated ([detail](docs/measurements/iac_localstack.md)).

Four import-linter contracts are enforced in CI: the read API cannot reach a
write path, the collector shares only the contract package, the read API cannot
reach the collector, and `airops/core` imports no infrastructure at all.

---

## Engineering discipline

These are the project's actual character, and each is mechanised rather than
intended.

**Absence is never zero.** Missing data stays missing — in the model, in
ClickHouse, in the metrics, on the charts. A gauge that cannot measure emits
nothing, because "no backlog" and "the spool is missing" are different facts.

**Pre-registered thresholds are never moved.** One validation day fails and
stays failed.

**Every claim is measured, and the build enforces it.**
`tests/unit/test_readme_honesty.py` fails if this file quotes a number
`docs/measurements/` does not contain, uses classifier vocabulary for what is
agreement, over-states what the runway comparison can see, or uses a superlative
with nothing adjacent to check it. The project's central risk is overclaiming,
and a build failure is the only form of that discipline which survives a
deadline.

**Guards are mutation-tested.** A test that cannot fail is decoration, so the
defect it claims to catch is reintroduced to prove it catches it.

**Run it, don't review it.** Executing the system found what reading it did not:
a systemd unit that parsed cleanly and had no rate limiting, an IAM policy that
would have failed every upload, a drop-in override systemd accepted and silently
ignored, and a retry policy running invisibly beneath the one the code thought it
owned. All are written up in [`docs/adr/`](docs/adr/) and
[`docs/measurements/`](docs/measurements/).

**Every measurement document states what it does not prove.**

---

## Data sources

| Source | Use | Licence |
|---|---|---|
| [OpenSky state-vector archive](https://s3.opensky-network.org/data-samples/states/) | raw observations | Non-commercial research |
| [OpenSky live REST API](https://opensky-network.org/apidoc/) | live collection | Non-commercial research |
| [OPDI v002](https://www.opdi.aero/) (EUROCONTROL PRC × OpenSky) | validation reference | EUROCONTROL open data |
| [EUROCONTROL daily traffic](https://www.eurocontrol.int/) | Tier B1 reference | EUROCONTROL open data |
| [OurAirports](https://ourairports.com/data/) | airports, runway thresholds | Public domain |
| [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) | historical METAR | Academic/public |

**40 NM crossing events in OPDI: 0.** OPDI v002 carries no distance-ring event,
so ASMA entry has no external reference —
[ADR-026](docs/adr/ADR-026-opdi-touchdown-reference.md).

---

## Environment notes

Developed on Python 3.13; `pyproject` targets ≥3.12 and CI runs 3.12. Docker
Desktop on Windows needed `DOCKER_CONFIG` pointed at a credential-store-free
config to pull public images from Git Bash. TLS interception by a local security
product required verifying against the OS trust store — see
[the runbook](docs/runbooks/tls-trust-and-certificate-failures.md); disabling
verification was not acceptable. Terraform runs in a container on that machine
for the same reason.
