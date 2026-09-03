# AirOps — 7-Day Execution Plan

**Companion to `project_description.md`.** That document holds domain research, architecture reasoning,
schemas and algorithms. This one is the build plan.

| | |
|---|---|
| **Version** | **2.0 — scope-compressed** (v1.0 was over-scoped for the hour budget) |
| **Date** | 2026-09-01 |
| **Budget** | 7 days × ~11–12 h ≈ **80 hours** |
| **Objective** | **Minimum system, maximum engineering depth and external evidence** |
| **Method** | AI-assisted implementation + structured reverse-engineering |
| **Hard constraints** | Real data only · €0 recurring personal cloud spend · every published number measured |

---

## 0. What changed in v2.0, and why

The product thesis is unchanged. The scope is cut hard.

| # | Change | Rationale |
|---|---|---|
| 1 | **Dagster removed from V1** | Already-known technology; integration overhead without new learning. Replaced by explicit CLI + Make + a `run_ledger` table. Post-V1 |
| 2 | **Arrow/Polars for bulk, Pydantic for contracts** | Instantiating ~5 M Pydantic models per corpus day costs ~30–60 s and ~10× memory *per iteration*. Columnar does it in seconds |
| 3 | **Day 1 = one Monday** | Prove source→canonical→ClickHouse end to end before scaling to 3–6 days |
| 4 | **Corpus-aware validation target** | The eligible OPDI population is measured on Day 1, not assumed. Sample targets adapt; **timing thresholds never do** |
| 5 | **ASMA calibration simplified** | `(airport, entry_sector)`, optionally + runway. Wake stratification and the 5-level ladder → post-V1 |
| 6 | **Tier B2 can never block V1** | Monday-sampled vs full-month is preliminary by construction |
| 7 | **3 UI screens** | Airport (with airport selector), Flight, Validation |
| 8 | **Replay = `--speed max` only** | Deterministic reprocessing. Paced replay → post-V1 |
| 9 | **5 learning docs + 7 checkpoints** | Down from 17 docs. No documentation for its own sake |
| 10 | **15 DoD criteria** | Down from 29. Each must serve a gate |
| 11 | **No new platform technology** | ClickHouse, dbt, Terraform, Azure (learning gaps) + Python, FastAPI, Docker (risk reduction). Nothing else |

**Net effect:** roughly 25 hours removed — orchestration integration, two UI screens, paced replay, twelve
learning documents, and the deep ASMA stratification.

---

## 1. The unlock: why seven days is possible at all

The old critical path was **calendar time**. Historical data replaces it.

### 1.1 OpenSky publishes free, downloadable raw state vectors

```
https://s3.opensky-network.org/data-samples/states/YYYY-MM-DD/HH/states_YYYY-MM-DD-HH.csv.tar
```

| Property | Value |
|---|---|
| Cadence | One full day per week (**Mondays**) |
| Coverage | **2017-06 → 2022-06-27** [confirmed by S3 listing] |
| Resolution | **10 s** — finer than live polling at 25 s |
| Columns | `time, icao24, lat, lon, velocity, heading, vertrate, callsign, onground, alert, spi, squawk, baroaltitude, geoaltitude, lastposupdate, lastcontact` |
| Size | ~60–150 MB/hour, **~2.5–3.5 GB/day** |
| Access | **Direct HTTPS. No Trino, no approval, no credentials.** |

This is *raw observations*, not derived events — a legitimate pipeline input, not a shortcut around the work.

### 1.2 The overlap window

| Dataset | Coverage |
|---|---|
| OpenSky samples (**input**) | 2017-06 → **2022-06-27** |
| OPDI events (**ground truth**) | **2022-01** → 2026-07 |
| **Overlap** | **25 Mondays, 2022-01-03 → 2022-06-27** |

Raw positions *and* an independent implementation's events, for the same flights. That is Tier A, available
on Day 3 instead of Day 60.

**Bonus:** the archive is 10 s and live polling is 25 s, so downsampling the corpus measures **how detection
accuracy degrades with cadence** — turning the spec's cadence argument into evidence, for free.

### 1.3 Historical weather

aviationweather.gov keeps 30 days, so 2022 METAR comes from the **Iowa Environmental Mesonet ASOS archive**
(free, keyless, worldwide, raw METAR text — we parse QNH ourselves, and QNH matters: at 980 hPa the altitude
correction is −896 ft, larger than any detection threshold).

### 1.4 Limitations this corpus imposes — stated in the README, not discovered by a reviewer

| Limitation | Consequence |
|---|---|
| **Mondays only** | No weekday variation; reference times are Monday-derived |
| **2022 traffic levels** | Tier B compares 2022-to-2022, so this is correct, not a flaw |
| **Monday sample vs monthly published figure** | **Tier B2 is preliminary and cannot block V1** |
| **Archive ends 2022-06** | Live collection covers "recent"; the paths are explicitly separate |

---

## 2. Architecture decisions specific to this plan

### 2.1 No orchestrator in V1 — CLI + `run_ledger`

Dagster is genuinely the right long-term choice (spec §16.5) and stays post-V1. For seven days it costs
integration time and teaches nothing new. **ADR-020.**

```bash
airops fetch-corpus  --day 2022-06-27          # download + verify archive files
airops ingest        --day 2022-06-27          # archive → canonical → ClickHouse
airops reconstruct   --day 2022-06-27          # observations → legs + trajectories
airops events        --day 2022-06-27          # legs → touchdown, ASMA entry, runway
airops calibrate     --corpus-version v1       # reference times from the corpus
airops metrics       --day 2022-06-27          # ASMA + 15-min intervals + weather
airops validate      --tier a|b1|b2            # external comparison
airops replay        --airport EHAM --day ... --speed max
airops collect                                  # live collector (long-running)
```

Wrapped by `make ingest DAY=…` etc. Every command writes a **`run_ledger`** row:

```sql
CREATE TABLE run_ledger (
    run_id UUID, command LowCardinality(String), partition_key String,
    method_version LowCardinality(String), started_at DateTime64(3,'UTC'),
    finished_at Nullable(DateTime64(3,'UTC')), status Enum8('running'=1,'ok'=2,'failed'=3),
    rows_in UInt64, rows_out UInt64, rows_quarantined UInt64, notes String
) ENGINE = MergeTree ORDER BY (command, partition_key, started_at);
```

That single table preserves what actually mattered about orchestration — **idempotent, observable,
restartable, auditable** — at a fraction of the cost. Idempotency comes from deterministic IDs +
`ReplacingMergeTree`, not from the scheduler.

### 2.2 Two representations of one schema — Arrow for volume, Pydantic for contract

**ADR-021.** Instantiating a Pydantic model per row for ~5 M rows/day costs ~30–60 s and roughly 10× the
memory of the underlying data — **per iteration**, on the loop you will run dozens of times while tuning
algorithms. That is the difference between a 5-second and a 5-minute feedback cycle.

| Layer | Representation | Where |
|---|---|---|
| **Contract** | `CanonicalObservation` (Pydantic) — the human-readable definition of truth | `airops/contracts/models.py` |
| **Bulk** | `CANONICAL_SCHEMA` (`pyarrow.Schema`) + Polars for parse/filter/transform | `airops/contracts/arrow_schema.py` |
| **Boundary validation** | Pydantic validates a **random sample (default 1 000 rows/file)** plus every row that fails a vectorised plausibility check | `airops/adapters/validate.py` |
| **Per-leg algorithms** | Small typed records (`NamedTuple`), hundreds of rows per leg | `airops/core/` |

**Consistency is tested, not trusted:** `test_schema_parity` asserts the Pydantic model and the Arrow schema
agree on field names, types and nullability. One schema, two representations, one test.

**The vectorise/readable boundary:**

| Stage | Volume | Representation | Why |
|---|---|---|---|
| Parse, bbox filter, dedup, sort, plausibility, **sessionisation** | millions of rows | **Polars / Arrow** | Vectorised set operations; row-at-a-time Python would dominate runtime |
| Touchdown, ASMA entry, runway, holding, confidence | **hundreds of rows per leg** | **Plain Python + NamedTuple** | These are the algorithms that must be *readable and defensible*. Vectorising them would obscure the interesting part for no measurable gain |

> **Vectorise the volume; keep the intelligence readable.** Both halves stay pure functions — data in, data
> out, no I/O — so both stay unit-testable in milliseconds.

Polars is built on Arrow, so this is one ecosystem, not two dependencies. Neither is a *platform*: no server,
no ops, no deployment surface. Handoff to ClickHouse is `insert_arrow` — zero-copy, no intermediate CSV.

### 2.3 Dual-path canonical model (unchanged from the spec)

```mermaid
flowchart TB
    H1["OpenSky archive<br/>Mondays · 10 s · 2022"] --> A1["OpenSkySampleAdapter<br/>Polars streaming"]
    H2["IEM METAR archive"] --> A3["IemMetarLoader"]
    L1["OpenSky REST live<br/>OAuth2 · 25 s"] --> L2["Collector + WAL"] --> A2["OpenSkyLiveAdapter"]

    A1 --> CANON[("CANONICAL OBSERVATION<br/>Arrow schema · source-tagged")]
    A2 --> CANON
    A3 --> WX[("weather_obs")]

    CANON --> R1["ingest → reconstruct → events"]
    R1 --> R2["calibrate → metrics"]
    WX --> R2
    R1 --> VAL["validate: Tier A / B1"]
    GT["OPDI events<br/>EUROCONTROL daily"] --> VAL
    R2 --> CH[("ClickHouse + dbt marts")] --> API["FastAPI → 3 screens"]
    VAL --> CH
```

**The invariant:** no code downstream of the canonical model may branch on `source`. Enforced by (a) an
**equivalence test** — identical observations tagged `opensky_sample` and `opensky_live` must produce
byte-identical reconstruction — and (b) an **import-linter** rule keeping `airops/core/` free of
infrastructure imports.

---

## 3. Interface freeze — Day 1 morning, before anything parallel

A schema change on Day 4 invalidates work everywhere at once. These are written **by hand, by you**.

```python
# airops/contracts/models.py — FROZEN. Changes require an explicit decision + blast-radius note.
class Source(str, Enum):
    OPENSKY_SAMPLE = "opensky_sample"
    OPENSKY_LIVE   = "opensky_live"

class CanonicalObservation(BaseModel):
    """Contract definition. NOT instantiated per row in bulk paths — see ADR-021."""
    icao24: str = Field(pattern=r"^[0-9a-f]{6}$")
    event_time: datetime            # UTC. THE canonical clock.
    latitude: float                 # WGS84
    longitude: float
    baro_altitude_m: float | None   # pressure alt @1013.25 — NOT height above field
    geo_altitude_m: float | None
    on_ground: bool
    velocity_ms: float | None
    true_track_deg: float | None
    vertical_rate_ms: float | None
    callsign: str | None            # NEVER an identity key
    squawk: str | None
    source: Source                  # provenance only — no algorithm may branch on it
    ingested_at: datetime
    source_file: str | None
```

```python
# airops/contracts/arrow_schema.py — FROZEN, parity-tested against the model above
CANONICAL_SCHEMA = pa.schema([
    ("icao24",           pa.string()),
    ("event_time",       pa.timestamp("ms", tz="UTC")),
    ("latitude",         pa.float64()),
    ("longitude",        pa.float64()),
    ("baro_altitude_m",  pa.float32()),
    ("geo_altitude_m",   pa.float32()),
    ("on_ground",        pa.bool_()),
    ("velocity_ms",      pa.float32()),
    ("true_track_deg",   pa.float32()),
    ("vertical_rate_ms", pa.float32()),
    ("callsign",         pa.string()),
    ("squawk",           pa.string()),
    ("source",           pa.dictionary(pa.int8(), pa.string())),
    ("ingested_at",      pa.timestamp("ms", tz="UTC")),
    ("source_file",      pa.string()),
])
```

Also frozen Day 1: `SourceAdapter` protocol · `core/` function signatures · ClickHouse DDL (`migrations/`) ·
API response models.

**DDL amendments vs the spec:** add `source` and `source_file`; **drop the 90-day TTL** (the corpus is 2022);
add `reference_corpus_version` to `arrival_asma`; add `run_ledger` and `validation_result`.

---

## 4. Work packages

Disjoint file ownership. No two agents edit the same file. Contracts are human-owned.

| Agent | Package | Owns | Definition of done |
|---|---|---|---|
| **A** | Adapters + reference | `airops/adapters/`, `airops/reference/` | Streams one Monday to canonical Arrow, bbox-filtered, idempotent; sample validation wired |
| **B** | Storage + dbt | `airops/storage/`, `migrations/`, `analytics/dbt_airops/` | Migrations from zero; `insert_arrow` load; two runs = identical counts; dbt tests green |
| **C** | Core algorithms | `airops/core/` | Pure; ≥85 % coverage; golden-file tests; **zero infra imports** |
| **D** | Validation | `airops/validation/` | Tier A + B1 harnesses; eligible/matched/unmatched populations reported |
| **E** | CLI + live collector | `airops/cli/`, `services/collector/` | Commands idempotent + ledgered; collector survives `kill -9` |
| **F** | API + UI | `services/api/`, `services/ui/` | 3 screens on real data; provenance in every response |
| **G** | Infra + CI | `infrastructure/`, `.github/workflows/` | `terraform apply` from zero; destroy leaves nothing billable |

**Rules.** Contracts before code · one agent, one branch, one package · agents never edit
`airops/contracts/` · every package ships its own tests · **integration is yours** — that is where the
learning is.

---

## 5. Gates

| Gate | Statement | Day |
|---|---|---|
| **G1** | Real historical data queryable in ClickHouse | 1 |
| **G2** | Flight legs and trajectories reconstructed | 2 |
| **G3** | **Touchdown + ASMA entry externally compared against OPDI, with measured counts and Δt** | **3 ⭐** |
| **G4** | Airport metrics over a real historical day | 4 |
| **G5** | Live OpenSky enters the same canonical model | 5 |
| **G6** | Azure deploys and destroys via Terraform | 6 |
| **G7** | You can explain every subsystem without AI | 7 |

If a task does not serve a gate, it is not in V1.

---

## 6. Day-by-day

### DAY 1 — Contracts, one Monday, end to end · ~12 h

**Objective:** G1 — real 2022 observations queryable in ClickHouse, via **one** corpus day.

**Prerequisites:** Docker Desktop · Python 3.12 · ~40 GB free · **Azure for Students signup started now**
(institutional email verification can take hours; do not discover this on Day 6).

#### Hour 0 — background download + two verifications

```bash
# ONE day first. Everything else waits behind proving this path works.
DAY=2022-06-27
for h in $(seq -w 0 23); do
  curl -fsSL --create-dirs -o "data/raw/opensky_samples/$DAY/states_$DAY-$h.csv.tar" \
    "https://s3.opensky-network.org/data-samples/states/$DAY/$h/states_$DAY-$h.csv.tar" &
done; wait

# VERIFY 1 — inner structure is undocumented. Look before writing a parser.
tar tvf data/raw/opensky_samples/2022-06-27/states_2022-06-27-12.csv.tar
```

**VERIFY 2 — the eligible OPDI population (the highest-priority unknown in the project).** Download one OPDI
event file covering 2022-06-27 and count T14 (40 NM) and T17 (touchdown) events at EHAM/EBBR/EDDL/EDDK.

```bash
airops opdi-census --days 2022-06-27 --airports EHAM,EBBR,EDDL,EDDK
# → docs/measurements/opdi_census.md : eligible events per airport per day
```

**This number defines the Day-3 target (§7).** If it is thin, the response is to add corpus Mondays — not to
discover the problem on Day 3.

#### Main track (you)

| # | Task | Output |
|---|---|---|
| 1.1 | **Freeze contracts by hand** — Pydantic model, Arrow schema, adapter protocol, `core/` signatures, DDL | The artefact you must fully own |
| 1.2 | Repo skeleton, `pyproject.toml`, ruff/mypy/pytest, pre-commit, **import-linter rule for `core/`** | Buildable repo |
| 1.3 | `docker-compose.yml`: ClickHouse only | `docker compose up` works |
| 1.4 | `config/airports.yaml` — bbox lat 49.5–54.5, lon 3.0–8.0; EHAM, EBBR, EDDL, EDDK | Frozen scope |
| 1.5 | ADR-015…021 (dual path · canonical model · corpus calibration · Mondays-only · replay · **no orchestrator** · **Arrow/Pydantic split**) | `docs/adr/` |

#### Parallel agents
- **A:** `OpenSkySampleAdapter` — Polars lazy CSV scan, **bbox filter pushed down during extraction** (never
  materialise the global frame), cast to `CANONICAL_SCHEMA`, sample-validate 1 000 rows via Pydantic. Plus
  `OurAirportsLoader`, `IemMetarLoader`.
- **B:** migrations, `insert_arrow` loader, `run_ledger`.
- **G:** CI skeleton — cheap, unblocks every later merge.

#### Verification

```bash
make ingest DAY=2022-06-27
clickhouse-client -q "
  SELECT count(), uniqExact(icao24), min(event_time), max(event_time)
  FROM obs_state_vector WHERE toDate(event_time)='2022-06-27'"
make ingest DAY=2022-06-27      # idempotency: identical counts
```

**Expected [estimate — Day 1 measures]:** ~4–6 M rows, ~4 000–6 000 distinct `icao24`, full UTC day.

#### Exit criteria
✅ One Monday queryable · ✅ contracts frozen · ✅ **OPDI census written** · ✅ ingest idempotent ·
✅ CI green · ✅ 2–5 more Mondays downloading in background.

#### Cuts if behind
Skip IEM (add Day 3 — QNH is only needed for touchdown). Skip OSM polygons entirely (not needed in V1).

---

### DAY 2 — Flight reconstruction · ~12 h

**Objective:** G2 — observations become legs and trajectories.

| # | Task | Detail |
|---|---|---|
| 2.1 | Dedup + ordering | On `(icao24, event_time)`, vectorised; expose the duplicate rate |
| 2.2 | Plausibility filter | Spec §27.1 bounds, vectorised; failures **quarantined to a table**, not dropped; Pydantic validates the failures to produce readable reasons |
| 2.3 | Impossible-jump rejection | Implied speed > 400 m/s |
| 2.4 | **Sessionisation** (vectorised) | Gap > 900 s · ground-cycle ≥ 300 s · teleport > 40 NM. Polars `over(icao24)` window; `leg_id = UUIDv5(icao24 ‖ first_seen_ms)` |
| 2.5 | Gap annotation | `max_gap_s`, `coverage_ratio` — **never interpolate** |
| 2.6 | Destination association | Nearest airport at last observation, distance-gated, with confidence |
| 2.7 | Identity | `callsign_mode` + variants; callsign never a key |

#### Parallel agents
- **C:** `core/geodesy.py`, `core/identity.py`, `core/trajectory.py` + unit tests.
- **E:** **start the live collector** — OAuth2, WAL spool, metrics. Starting today yields ~5 days of live
  evidence by Day 7.

#### Verification

```bash
make reconstruct DAY=2022-06-27
airops inspect-leg --icao24 484ba1 --day 2022-06-27
```

Prints raw → dedup → filter → leg boundaries → trajectory summary, with provenance at each step.

#### Exit criteria
✅ Legs for a full Monday · ✅ one aircraft traceable end to end · ✅ leg count sanity-checked against the
OPDI flight list · ✅ collector running.

#### Cuts if behind
Destination association → nearest airport within 10 NM. Skip `callsign_variants`.

---

### DAY 3 — Event inference + Tier A ⭐ · ~12 h

**The critical milestone. If this works, AirOps has proven its technical thesis. Everything after Day 3
productizes it.**

| # | Task | Detail |
|---|---|---|
| 3.1 | QNH correction | `h_AAL = baro_m + (QNH−1013.25)×8.23 − field_elev_m`, from IEM METAR |
| 3.2 | **ASMA 40 NM entry** | Last inbound crossing of 74 080 m, **time-interpolated**; entry bearing → 45° octant |
| 3.3 | **Touchdown** | Three signals, require two (spec §30.3); interpolate `h_AAL → 0`; `time_uncertainty_s = (t_next−t_prev)/2` |
| 3.4 | Runway assignment | Perpendicular distance + heading; **abstain when the margin is thin** |
| 3.5 | Confidence + `method_version` | Spec §36; stamped on every inferred row |
| 3.6 | **Tier A harness** | Match on `(icao24, type, \|Δt\| ≤ 300 s)`, same UTC day, each OPDI event matched once |
| 3.7 | **Cadence sensitivity** | Downsample 10 s → 25 s → 60 s, re-run detection, tabulate |

#### The deliverable

```
=== Tier A — touchdown, corpus 2022-06-27 + 2 days, EHAM/EBBR/EDDL/EDDK ===
eligible OPDI events        : N        (from Day-1 census)
detected by AirOps          : N
matched (|Δt| <= 300 s)     : N   (x% of eligible)
unmatched — no detection    : N   (reasons: coverage gap / low confidence / ...)
unmatched — no OPDI event   : N
median Δt / p95 Δt          : Xs / Ys
within ±30 s / ±60 s        : x% / y%

cadence   n       match_rate   median_Δt   p95_Δt
10 s      …       …            …           …
25 s      …       …            …           …
60 s      …       …            …           …
```

*Layout only — every cell measured.*

#### Success condition — corpus-aware sample, fixed quality

| Component | Rule |
|---|---|
| **Sample** | **≥1 000 matched touchdown events across ≥3 airports**, *or* **≥80 % of the eligible population** if the corpus cannot supply 1 000. Determined by the Day-1 census, **before** results are seen |
| **Quality (pre-registered, never changed)** | touchdown median \|Δt\| **≤ 30 s**, p95 **≤ 120 s**; ASMA entry median **≤ 45 s** |
| **Population reporting** | Eligible / detected / matched / unmatched-with-reasons is **mandatory**, whatever the numbers say |

> **The discipline that matters:** the *sample size* target adapts to what the corpus actually contains. The
> *timing thresholds* are fixed in advance and never moved after seeing results. If touchdown misses, iterate
> the algorithm or report the achieved figure honestly with the claim lowered — never adjust the threshold.

#### Parallel agents
- **C:** `core/lifecycle.py`, `core/confidence.py` + golden-file tests on hand-computed series.
- **D:** Tier A harness + unmatched-case analysis.
- **E:** collector hardening; `kill -9` recovery test.

#### Exit criteria
✅ **Tier A touchdown table from real data, population fully reported** · ✅ ASMA entry detected ·
✅ cadence sensitivity measured · ✅ caveats written beside every number.

#### Cuts if behind
Holding → post-V1. Lift-off → cut (arrivals are the story). Cadence sweep → 10 s and 25 s only.
**Never cut Tier A.**

---

### DAY 4 — Airport metrics · ~12 h

**Objective:** G4 — one real airport-day produces an interpretable operational timeline.

| # | Task | Detail |
|---|---|---|
| 4.1 | ASMA transit | `touchdown − asma_entry` per arrival |
| 4.2 | **Reference calibration (simplified)** | 20th percentile per **`(airport, entry_sector)`**; refine to `(airport, entry_sector, runway)` **only where n ≥ 30**; fall back to `(airport)`. Holding-flagged arrivals excluded. Emits a **versioned `reference_corpus`** recording `reference_grouping` and `reference_sample_n` |
| 4.3 | Additional ASMA time | `transit − reference`, always published with its sample count |
| 4.4 | 15-min intervals | Arrivals, inbound demand (40 NM), coverage ratio |
| 4.5 | Weather join | Nearest valid METAR with explicit `metar_age_s` |
| 4.6 | **dbt marts** | staging → intermediate → marts; `not_null`, `accepted_values`, relationships + domain singular tests |
| 4.7 | **Tier B1** ⭐ | Our daily arrivals per airport vs **EUROCONTROL daily airport traffic, exact same dates** |
| 4.8 | Tier B2 *(optional)* | Monday-sampled monthly ASMA vs published monthly — **preliminary, never blocking** |

**Wake-category stratification and the 5-level fallback ladder are post-V1.** Two levels (optionally three)
over 4 airports × 8 sectors = 32 groups is ample: EHAM alone contributes ~150 arrivals per sector per Monday.

**Tier B1 is the sleeper.** EUROCONTROL publishes *daily* airport traffic, so we compare against the same
exact dates — no sampling mismatch, no methodology gap. It converts `coverage_ratio` from self-reported into
**externally validated**.

#### Verification

```bash
make metrics DAY=2022-06-27
airops replay --airport EHAM --day 2022-06-27 --speed max
make validate TIER=b1
```

#### Exit criteria
✅ One airport-day → interpretable timeline · ✅ dbt builds green · ✅ **Tier B1 measured** ·
✅ reference corpus versioned with sample counts reported.

#### Cuts if behind
Degradation detector → plain threshold, no evidence assembly. Tier B2 → skip entirely. Inbound demand → 40 NM only.

---

### DAY 5 — Product + live path · ~12 h

**Objective:** G5 — usable, and live data enters the same canonical model.

| # | Task | Detail |
|---|---|---|
| 5.1 | FastAPI read API | Every response carries `provenance_class`, `method_version`, `n_samples`, `coverage_ratio` |
| 5.2 | **Screen 1 — Airport** | Airport selector (all four), interval timeline, weather strip, coverage/gap markers, degradation inline |
| 5.3 | **Screen 2 — Flight** | Trajectory, event timeline with confidence, ASMA transit vs reference |
| 5.4 | **Screen 3 — Validation** | Tier A populations + Δt, cadence table, Tier B1 ratios, B2 marked preliminary |
| 5.5 | **Live adapter** | `OpenSkyLiveAdapter` → same canonical schema |
| 5.6 | **Equivalence test** ⭐ | Identical observations tagged sample vs live → byte-identical reconstruction. **This test is the architecture's proof** |

**No network screen, no incident screen** — multi-airport selection lives inside Screen 1; degradation
evidence lives inside it too.

**Replay is `--speed max` only** — deterministic reprocessing, which is just the pipeline over a date range.
Paced 1×/10×/60× replay is post-V1 unless everything else is finished. Output is always labelled
**"REPLAY OF REAL HISTORICAL DATA"**.

#### Exit criteria
✅ 3 screens on real data · ✅ **equivalence test green** · ✅ live collector has ≥3 days with a measured
completeness figure.

#### Cuts if behind
Flight map → static polyline. Screen 3 → generated Markdown report.

---

### DAY 6 — Cloud, IaC, CI · ~10 h · **hard time-boxed**

**Objective:** G6. Azure must not eat the day.

| Pri | Task | Cut? |
|---|---|---|
| 1 | Remote state bootstrap (storage account + container, blob-lease locking) | Never |
| 2 | `raw-storage` module: soft delete, versioning, lifecycle | Never |
| 3 | **GitHub Actions OIDC federation** — no stored secret | Never |
| 4 | Upload corpus + WAL segments to Blob; wire the reader path | Never |
| 5 | RBAC least privilege; write-only SAS for the collector | Never |
| 6 | Budget + cost alerts | Never |
| 7 | `terraform destroy` workflow + stale-RG check | Never |
| 8 | Key Vault for the OpenSky secret | Cut if >45 min |
| 9 | Any burst compute | **Cut first — default is: do not build it** |

Items 1–7 already teach providers, state, locking, dependencies, IAM, federation and cost control. A running
container in Azure teaches almost nothing extra and risks the day.

#### Exit criteria
✅ `terraform apply` from zero · ✅ CI authenticates with no stored secret · ✅ destroy leaves nothing
billable · ✅ measured cost recorded.

---

### DAY 7 — Harden, measure, understand · ~12 h

**No new features.**

#### Morning — evidence (~5 h)

| # | Task |
|---|---|
| 7.1 | Integration and data-quality fixes |
| 7.2 | **Failure injection:** `kill -9` the collector mid-write · corrupt an altitude column · re-run a partition twice · expire a SAS · stop ClickHouse mid-load |
| 7.3 | **Benchmarks:** ingest throughput, reconstruction time/day, ClickHouse p50/p95 on 3 real queries, API p95. Fixed hardware, 3 runs, median with min/max |
| 7.4 | Idempotency proof: reprocess a Monday → identical counts and checksums |
| 7.5 | README — **measured numbers only**, estimates labelled |
| 7.6 | 5 runbooks: collector down · quota exhausted · ClickHouse rebuild · failed re-run · cost anomaly |

#### Afternoon — the reverse-engineering pass (~7 h)

Write the **five** learning documents (§8), run the experiments, answer every question **without AI**, and
empty each checkpoint's "do not trust yet" ledger.

#### Exit criteria
✅ All 7 gates · ✅ README numbers measured · ✅ 5 learning docs + 7 checkpoints · ✅ ledger empty ·
✅ **G7: you can whiteboard the system cold.**

---

## 7. Critical path

**Sequential (cannot be parallelised):**

```
Day1 contracts → adapter → ClickHouse (1 Monday)
   ↓
Day2 dedup → filter → sessionise → legs
   ↓
Day3 QNH → ASMA entry + touchdown → runway → TIER A          ⭐ thesis proven here
   ↓
Day4 calibrate → additional ASMA → intervals → dbt → TIER B1
   ↓
Day5 API → 3 screens → live adapter → equivalence test
   ↓
Day6 Terraform → Azure → CI
   ↓
Day7 harden → measure → understand
```

**Off the critical path (parallel, any time after Day 1):** corpus download (days 2–6 of the corpus) ·
live collector (Agent E, Day 2) · dbt marts (Agent B, Day 4) · CI (Agent G, Day 1) · Terraform modules
(Agent G, from Day 4).

**Slack:** ~4 h total. Day 3 is the likely overrun and holds first claim on it.

---

## 8. Learning system — 5 documents + 7 checkpoints

```
docs/learning/
├── LEARNING_ROADMAP.md
├── 01-system-and-dataflow.md          # architecture, canonical model, Arrow vs Pydantic, CLI+ledger
├── 02-aviation-temporal-geospatial.md # ADS-B, QNH, ASMA, identity, event/processing time, geodesy
├── 03-columnar-clickhouse-dbt.md      # Arrow memory → MergeTree storage → dbt transformation
├── 04-azure-and-terraform.md          # state, locking, drift, RBAC vs SAS, OIDC, cost
├── 05-reliability-and-validation.md   # WAL, idempotency, failure modes, the three validation tiers
└── checkpoints/day-1.md … day-7.md    # short, daily, mandatory
```

Each topic covers **theory** *and* **this project's implementation**, citing real files, tables and query
output. Checkpoints are short — the ten-item template, half a page.

**Item 10 of every checkpoint — "what the AI implemented that I do not yet trust" — is the most important
line written each day.** Day 7 exists to empty it.

**Do not write documentation for its own sake.** Five documents that are genuinely understood beat seventeen
that are skimmed.

---

## 9. Definition of Done — 15 criteria

Every criterion serves a gate. **No criterion depends on time passing.**

| # | Criterion | Gate | Evidence |
|---|---|---|---|
| 1 | ≥1 corpus Monday ingested (target 3), bbox-filtered, with reference data and METAR loaded | Real data | Row counts by date |
| 2 | Eligible OPDI event population measured and published | Real data | `docs/measurements/opdi_census.md` |
| 3 | Canonical model implemented; **Arrow/Pydantic schema-parity test green** | Real data | Test output |
| 4 | Flight legs and trajectories reconstructed; **gaps explicit, never interpolated** | Reconstruction | Leg table + `inspect-leg` |
| 5 | Touchdown and ASMA entry inferred with confidence and `method_version` | Reconstruction | Event table |
| 6 | **Tier A: eligible / detected / matched / unmatched reported**, with median and p95 Δt | **Validation ⭐** | Validation table |
| 7 | **Tier A sample:** ≥1 000 matched touchdowns across ≥3 airports, or ≥80 % of eligible; **timing thresholds unchanged from pre-registration** | **Validation ⭐** | Validation table |
| 8 | **Cadence sensitivity measured** (10 s / 25 s / 60 s) | Validation | Sensitivity table |
| 9 | **Tier B1: our daily arrivals vs EUROCONTROL daily traffic, same dates** | Validation | Validation table |
| 10 | Additional ASMA time from a **versioned reference corpus**, sample counts published | Airport metrics | ASMA table + `reference_corpus_version` |
| 11 | 15-min intervals with weather and coverage; **one airport-day replayable via `--speed max`** | Airport metrics | `replay` output |
| 12 | **Live OpenSky enters the same canonical model**; equivalence test green; collector survives `kill -9` within its stated loss bound | Live path | Test + fault injection |
| 13 | **Reprocessing idempotent** (same partition twice → identical output); ClickHouse and dbt used meaningfully; 3 UI screens on real data | Airport metrics / live | Test, `EXPLAIN`, `dbt build`, screenshots |
| 14 | **`terraform apply` from zero; destroy leaves nothing billable; €0 personal recurring spend** | IaC | CI job + cost export |
| 15 | **5 learning docs + 7 checkpoints complete; every "do not trust yet" item resolved; README numbers all measured; no synthetic business data** | **Understanding ⭐** | `docs/learning/` + CI honesty check |

**Tier B2 is absent by design.** It is optional, preliminary, and may never block V1.

---

## 10. Cut list, in firing order

1. Go-around detection
2. Lift-off events
3. Holding detection
4. Tier B2 · Tier C
5. Degradation evidence assembly → plain threshold
6. Any Azure burst compute
7. Screen 3 → generated Markdown report
8. Flight map → static polyline
9. Corpus → 1 Monday only
10. Runway refinement in calibration → `(airport, entry_sector)` only

**Never cuttable:** canonical model · sessionisation · touchdown detection · **Tier A** · Tier B1 ·
idempotent reprocessing · Terraform remote state · the learning checkpoints.

---

## 11. Risks

| # | Risk | L | I | Mitigation |
|---|---|---|---|---|
| R1 | **OPDI event density too thin at our airports** | M | **High** | **Day-1 census before committing.** Add corpus Mondays; widen airports if needed |
| R2 | Tar inner structure differs from assumption | M | Low | `tar tvf` Hour 0 |
| R3 | Day 3 overruns | **H** | **High** | 4 h slack claims Day 3 first; holding and lift-off pre-designated cuts |
| R4 | AI-generated code subtly wrong | **H** | **High** | Golden-file tests on hand-computed values; the ledger; Day 7 verification |
| R5 | Azure consumes Day 6 | M | Med | Hard time-box; items 1–7 only; burst compute not built by default |
| R6 | IEM lacks these stations | M | Med | NOAA ISD; worst case run without QNH and flag reduced confidence |
| R7 | Bbox volume far above estimate | L | Med | Filter during extraction; 1 Monday suffices for V1 |
| R8 | Scope creep (ML, K8s, orchestrator, more airports) | M | High | Not in V1. Not negotiable |

---

## 12. Portfolio statement — claims only if demonstrated

> Built AirOps, an open-data aviation operations platform that reconstructs airport arrival behaviour from
> real ADS-B trajectories and aviation weather. Implemented temporal and geospatial flight reconstruction —
> vectorised sessionisation over Arrow, ASMA 40 NM entry and touchdown inference with QNH-corrected altitude
> and runway assignment — and validated event timing against EUROCONTROL/OpenSky's independently-derived OPDI
> dataset across N matched events, measuring how detection accuracy degrades with sampling cadence. Validated
> arrival counts against EUROCONTROL's published daily airport traffic on matching dates. Modelled airport
> metrics in ClickHouse and dbt, ingested historical archives and live OpenSky through one canonical data
> model proven equivalent by test, and provisioned Azure entirely through Terraform at €0 recurring cost.

Every claim maps to a DoD row.

---

## 13. Not in the 7-day V1

| Deferred | Why |
|---|---|
| **Dagster / any orchestrator** | ADR-020 — known technology, integration cost, no new learning |
| **Wake-category ASMA stratification, 5-level fallback** | Two levels suffice at this corpus size |
| **Paced replay (1×/10×/60×)** | `--speed max` proves determinism; pacing is demo polish |
| **Network + incident screens** | Folded into the Airport screen |
| Machine learning | Corpus is 25 non-consecutive Mondays — not a defensible temporal evaluation |
| Kubernetes / AKS / ArgoCD | Nothing in the workload requires it |
| Holding, lift-off, go-around as published metrics | Cut list 1–3 |
| Second ADS-B source | Reliability polish before the core is proven |
| More than 4 airports | Validate 4 properly first |
| OSM airport polygons | Not needed for arrivals; runway geometry comes from OurAirports |
| Tier B2 / Tier C as requirements | Optional and preliminary by construction |
