# Day 3 — Touchdown Detection and Runway Assignment: Measured Results

**Date:** 2026-09-02 · **Corpus:** 2022-06-27 (24 h, full day) · **Reproduce:**

```bash
python -m airops.cli detect-events  --day 2022-06-27
python -m airops.cli validate-day3  --day 2022-06-27
```

Every number below is measured on real data. OPDI was used **only after inference**, as a judge.

---

## 1. Inputs

| | |
|---|---|
| Observations (canonical) | 1,214,119 |
| Reconstructed legs | 9,432 |
| Candidate arrival legs (usable, reached the ground) | 4,299 |
| Legs skipped (unusable or never on the ground) | 5,133 |
| Runway geometry | 14 runways at 4 airports, OurAirports, SHA-pinned |

## 2. Events produced

| | |
|---|---|
| **Touchdown events** | **1,369** |
| by `descent_termination` | 1,013 (74.0%) |
| by `ground_flag_transition` (fallback) | 356 (26.0%) |
| Legs with no touchdown found | 2,930 |
| Runway direction assigned | 1,329 (97.1%) |
| Runway **abstained** | 40 (2.9%) |
| Runtime | **20.5 s** |

Per airport: EHAM 635 · EBBR 287 · EDDL 251 · EDDK 196.

## 3. Tier A — event-level validation against OPDI

| Population | Count |
|---|---|
| AirOps touchdown events | 1,369 |
| OPDI eligible (`entry-runway` at our airports) | 1,384 |
| **MATCHED (one-to-one)** | **1,232** |
| Unmatched AirOps | 137 |
| Unmatched OPDI | 152 |
| Airports represented | **4** |
| Candidate pairs considered / contested | 1,309 / 77 |
| Match window | ±300 s |

### 3.1 Touchdown timing

`dt = ours − OPDI`. Signed, because a systematic offset between our touchdown and OPDI's *runway entry*
is expected and is information.

| scope | n | median dt | median abs | p90 | p95 | max | ≤30 s | ≤60 s |
|---|---|---|---|---|---|---|---|---|
| **all** | **1,232** | **+4.5 s** | **4.5 s** | **14.6 s** | **19.3 s** | 69.5 s | **99.3%** | 99.9% |
| EBBR | 265 | +4.4 | 4.5 | 14.7 | 19.3 | 34.7 | 99.6% | 100% |
| EDDK | 124 | +9.0 | 9.1 | 15.3 | 20.3 | 28.3 | 100% | 100% |
| EDDL | 240 | +4.7 | 4.7 | 10.9 | 17.1 | 40.0 | 99.2% | 100% |
| EHAM | 603 | +4.2 | 4.2 | 14.6 | 19.6 | 69.5 | 99.0% | 99.8% |

**By detection method** — this is the clearest evidence that rejecting the `on_ground` flag was right:

| method | n | median dt | p90 | p95 | max | ≤30 s |
|---|---|---|---|---|---|---|
| `descent_termination` | 977 | **+4.0 s** | **8.1 s** | **9.5 s** | 40.0 s | **99.9%** |
| `ground_flag_transition` | 255 | +14.4 s | 24.4 s | 28.8 s | 69.5 s | 96.9% |

The altitude-based method is **3.6× more accurate at the median and 3× at p95** than the ground-flag
fallback. The fallback is retained only for legs with no usable altitude data, and its events are labelled so
a consumer can exclude them.

**Sign of the bias.** +4.5 s means our touchdown lands *after* OPDI's `entry-runway`. That is the expected
direction: OPDI marks entry into the runway *polygon*, which an aircraft crosses at the threshold shortly
before wheels touch. ADR-026 predicted "a small systematic positive bias"; the measured value is +4.5 s.

### 3.2 Runway assignment — PHYSICAL strip

**OPDI's `osm_ref` names both ends of a strip** (`"18R/36L"`) — measured: 1,814 of 1,917 labels contain "/".
So an external check can adjudicate the **strip**, not the **direction**.

| scope | evaluated | correct | abstained | accuracy | accuracy excl. abstentions |
|---|---|---|---|---|---|
| **all** | **1,229** | **1,208** | 19 | **98.3%** | **99.8%** |
| EBBR | 265 | 264 | 0 | 99.6% | 99.6% |
| EDDK | 124 | 112 | 11 | 90.3% | 99.1% |
| EDDL | 237 | 237 | 0 | **100.0%** | 100.0% |
| EHAM | 603 | 596 | 7 | 98.8% | **100.0%** |

**Only 2 outright disagreements in 1,229 evaluated events.** Everything else that is not "correct" is an
abstention — the assigner declining to name a runway because the geometry could not separate candidates.
EDDK carries 11 of the 19 abstentions.

### 3.3 Unmatched populations

| airport | unmatched AirOps | unmatched OPDI |
|---|---|---|
| EBBR | 22 | 38 |
| EDDK | **72** | 35 |
| EDDL | 11 | 42 |
| EHAM | 32 | 37 |

EDDK dominates the unmatched-AirOps side (72 of 137), consistent with its lower ADS-B coverage seen since
Day 1 (67% OPDI touchdown coverage in the Day-1 census, and the only airport where we detect *fewer*
landings than OPDI reports).

---

## 4. Gate G3

| Criterion (pre-registered, not adjusted after seeing results) | Required | Measured | Result |
|---|---|---|---|
| Matched touchdown events | ≥ 1,000 | **1,232** | **PASS** |
| Airports represented | ≥ 3 | **4** | **PASS** |

### **GATE G3: PASS**

For context, the spec's original Tier A quality thresholds (§27.2) were touchdown median \|Δt\| ≤ 30 s and
p95 ≤ 120 s. Measured: **median 4.5 s, p95 19.3 s** — inside both by a wide margin. Those thresholds were
fixed before any result was seen and have not been touched.

---

## 5. Determinism

| Check | Result |
|---|---|
| `detect-events` re-run: event count | 1,369 → 1,369 |
| `detect-events` re-run: content checksum | `13790470845283178543` → identical |
| `validate-day3` re-run: metrics | byte-identical |
| Event IDs | UUIDv5 of `(leg_id, "touchdown", method_version)` — no randomness |

---

## 6. What these numbers do NOT establish

- **Not accuracy — agreement.** OPDI is derived from the same OpenSky ADS-B we ingest. Common-mode errors
  (receiver gaps, `on_ground` noise, coverage holes) affect both. Agreement is an **upper bound** on accuracy.
- **Runway direction is unvalidated.** OPDI's label names the strip, so 18R vs 36L has no external reference.
  We predict direction and report it, but no external number supports it.
- **`entry-runway` is not touchdown.** It is entry into a runway polygon. The +4.5 s median is the size of
  that construct difference plus our own error, and the two cannot be separated with this reference.
- **One corpus day.** 1,232 matched events is a solid sample, but it is a single Monday in June 2022.
  Per-airport stability across days is unmeasured.
- **ASMA 40 NM entry is not validated at all** — OPDI v002 contains no distance-ring event (ADR-026).

---

## 7. A bug found, fixed, and measured to have made no difference

Worth recording precisely because the honest outcome is "no improvement".

**Symptom.** Grouping `ground_reference_m` by hour at EHAM showed the median drifting smoothly
(-22.9 m at 04:00 to -68.6 m at 23:00, a ~5.6 hPa pressure fall across the day -- exactly what
self-calibration should look like), but the standard deviation reached **1,066 m** in some hours.

**Root cause.** `estimate_ground_reference_m` took the minimum barometric altitude among samples that were
level (|vr| < 1 m/s) and slow (< 120 m/s), with **no plausibility bound on the altitude itself**. One leg's
window contained three corrupt samples reporting **10,370 m altitude at 71.6 m/s** -- physically impossible,
but level and slow, so they qualified and became the "runway surface". The window's real minimum was
-22.86 m. **137 events (10%) had an implausible ground reference**, up to +10,371 m.

**Fix.** Candidates must additionally lie within 300 m of the LOWEST altitude observed in the window
(`ground_band_above_floor_m`). The flare and rollout happen within ~100 ft of the surface, so the bound is
generous; its job is only to exclude impossible physics.

**Measured effect:**

| | before | after |
|---|---|---|
| implausible ground references | 137 | **25** |
| max ground reference | 10,371 m | **244 m** |
| matched events | 1,232 | 1,232 |
| median timing error | +4.5 s | **+4.5 s** |
| p95 timing error | 19.3 s | **19.3 s** |
| runway accuracy | 98.4% | 98.3% |

**Conclusion: the bug was real but not causal.** The hypothesis that bad ground references were forcing legs
into the weaker ground-flag fallback was WRONG -- those legs fall back for a different reason (no usable
altitude or vertical rate near the ground), and the corrupt reference was merely a misleading recorded value.
The fix is still correct: the stored field is now meaningful, and the estimator no longer accepts impossible
physics. But it bought no accuracy, and claiming otherwise would be false.
