# Corpus and results — measured from ClickHouse

Every figure the README quotes comes from here. Read out of the live database
rather than transcribed from an old run, so the two cannot drift.

Reproduce with `python -m airops.cli query "<sql>"`, or read the stored
validation rows directly. Validation figures are deduplicated with
`LIMIT 1 BY tier, day, scope, metric` ordered by `computed_at DESC`, because
`validation_result` is a plain MergeTree and a re-run appends rather than
replaces.

## Corpus

Two Mondays, chosen for the OPDI overlap window.

| Day | Observations | Distinct aircraft |
|---|---|---|
| 2022-06-20 | 1,211,528 | 3,435 |
| 2022-06-27 | 1,214,119 | 3,290 |
| **Total** | **2,425,647** | **4,970** |

Distinct aircraft do not sum: the same airframe flies on both days.

## Reconstruction

| Quantity | Value |
|---|---|
| Flight legs reconstructed | 18,796 |
| Touchdowns detected | 2,555 |
| ASMA ring entries detected | 2,519 |
| Arrivals with a measured transit | 2,519 |
| Arrivals with additional ASMA time | 2,519 |

36 arrivals have a touchdown but no ASMA entry — the 40 NM crossing was not
observed. They are stored with the transit absent, never with a zero.

## Tier A — touchdown timing against OPDI

Agreement, not accuracy: OPDI is derived from the same OpenSky feed this project
ingests, so common-mode error moves both together and this is an upper bound.

| Metric | 2022-06-20 | 2022-06-27 |
|---|---|---|
| OPDI eligible | 1,198 | 1,384 |
| AirOps events | 1,186 | 1,369 |
| **Matched** | **1,071** | **1,232** |
| Unmatched (ours) | 115 | 137 |
| Unmatched (OPDI) | 127 | 152 |
| Median Δt | +4.3 s | +4.5 s |
| Median \|Δt\| | 4.4 s | 4.5 s |
| p90 \|Δt\| | 14.6 s | 14.6 s |
| p95 \|Δt\| | 19.2 s | 19.3 s |
| Within 30 s | 99.4% | 99.3% |

Both days pass. Thresholds are unchanged from pre-registration.

### Per airport

| Airport | Day | Median Δt | p95 \|Δt\| | n |
|---|---|---|---|---|
| EHAM | 2022-06-20 | 3.6 s | 18.9 s | 624 |
| EHAM | 2022-06-27 | 4.2 s | 19.6 s | 603 |
| EDDL | 2022-06-20 | 4.8 s | 18.1 s | 234 |
| EDDL | 2022-06-27 | 4.7 s | 17.1 s | 240 |
| EBBR | 2022-06-20 | 4.9 s | 24.6 s | 103 |
| EBBR | 2022-06-27 | 4.4 s | 19.3 s | 265 |
| EDDK | 2022-06-20 | 9.1 s | 22.5 s | 110 |
| EDDK | 2022-06-27 | 9.0 s | 20.3 s | 124 |

EBBR's matched population more than doubles between the two Mondays, 103 to 265.
Traffic at EBBR genuinely differed between those dates; detection tracked it.

## Runway — physical strip, not direction

OPDI's label names the physical strip, so 18R and 36L are the same string to the
comparison. **Direction is not externally validated and no figure here claims it
is.**

| Day | Strip agreement | Evaluated | Abstained |
|---|---|---|---|
| 2022-06-20 | 96.2% | 1,065 | 40 |
| 2022-06-27 | 98.3% | 1,229 | 19 |

Abstention is a first-class outcome: where the geometry does not support a
confident assignment, the pipeline declines rather than guessing.

> **Naming defect, recorded not hidden.** The stored metric is called
> `runway_accuracy_pct`. "Accuracy" is the word this project forbids for exactly
> this quantity, and the UI correctly renders it as *runway strip agreement*.
> The metric name is wrong and should be renamed; it is noted here so the
> inconsistency is visible rather than discovered by a reader.

## Tier B1 — arrival counts against EUROCONTROL

Pre-registered acceptance band: ratio within [0.85, 1.05].

| Airport | Day | Detected | Published (NM) | Ratio |
|---|---|---|---|---|
| EHAM | 2022-06-20 | 662 | 680 | 0.9735 |
| EDDL | 2022-06-20 | 245 | 247 | 0.9919 |
| EBBR | 2022-06-20 | 107 | 102 | 1.049 |
| **EDDK** | **2022-06-20** | **172** | **204** | **0.8431** |
| EHAM | 2022-06-27 | 635 | 647 | 0.9815 |
| EDDL | 2022-06-27 | 251 | 255 | 0.9843 |
| EBBR | 2022-06-27 | 287 | 275 | 1.0436 |
| EDDK | 2022-06-27 | 196 | 224 | 0.875 |

| Day | Airports inside band | Median ratio | Verdict |
|---|---|---|---|
| 2022-06-20 | 3 of 4 | 0.9827 | **FAIL** |
| 2022-06-27 | 4 of 4 | 0.9829 | PASS |

**2022-06-20 fails**, on EDDK at 0.8431 against a floor of 0.85. The threshold
was set before the second day was measured and has not been moved. A gate that
is adjusted after seeing the result is not a gate.

## Test suite

| Suite | Count | Runs in CI |
|---|---|---|
| Python unit | 583 | yes |
| Python integration | 51 | yes, against ClickHouse and LocalStack services |
| JavaScript | 49 | yes, `node --test` in its own job |

Four integration tests skip where the dbt mart has not been built, which is what
CI gets from `airops migrate` alone. They skip with a stated reason rather than
failing.
