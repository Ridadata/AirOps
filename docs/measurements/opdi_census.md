# OPDI Census — the Day-3 validation population

**This is the Day-1 hard gate.** Its purpose is to fix the Day-3 Tier A sample target *before* any detection
results exist, using measured numbers rather than the planning document's assumptions.

**Data:** OPDI v002 · `flight_list_202206.parquet` (1,307,811 rows) · `flight_events_20220620_20220630.parquet`
(10,953,667 rows) · downloaded 2026-09-01
**Code:** `airops/validation/opdi_census.py`
**Machine-readable:** `docs/measurements/opdi_census.csv`

---

## 1. Headline finding: the plan's assumed events do not exist

The specification (F11) states OPDI provides *"lift-off (T08), 40 NM crossings (T11/T14), touchdown (T17),
runway vacated (T19)"*. **Those T-codes are not the OPDI v002 schema.** The actual event vocabulary is:

| OPDI v002 event type | Count (10-day file, all Europe) |
|---|---|
| `level-start` / `level-end` | 3,682,647 / 2,612,861 |
| `first_seen` / `last_seen` | 438,638 / 438,638 |
| `first-xing-fl50` / `last-xing-fl50` | 283,647 / 283,647 |
| `first-xing-fl70` / `last-xing-fl70` | 280,425 / 280,425 |
| `first-xing-fl100` / `last-xing-fl100` | 279,212 / 279,212 |
| `top-of-climb` / `top-of-descent` | 275,955 / 274,143 |
| `first-xing-fl245` / `last-xing-fl245` | 250,946 / 250,946 |
| `entry-runway` / `exit-runway` | **235,450 / 235,876** |
| `entry-taxiway` / `exit-taxiway` | 206,893 / 199,843 |
| `entry-parking_position` / `exit-parking_position` | 37,522 / 36,892 |
| `take-off` | 22,874 |
| `landing` | **20,523** |
| `entry-apron` / `exit-apron` | 19,523 / 19,457 |
| `entry-threshold` / `exit-threshold` | 3,546 / 3,546 |

Two consequences, both material:

### 1.1 There is NO 40 NM crossing event ❌

The `*-xing-fl*` events are **flight level** crossings — FL50, FL70, FL100, FL245 are *altitudes*, not
distance rings. OPDI v002 contains no distance-from-airport milestone of any kind.

> **Therefore ASMA 40 NM entry cannot be validated against OPDI.** This removes one of the two Tier A event
> types the plan assumed. Options are recorded in §4.

### 1.2 `landing` is too rare to use ❌

Only **134 `landing` events for 1,407 arrivals (9.5%)** at our airports on the sample day. Europe-wide it is
20,523 in 10 days against a traffic level of ~25,000 flights/day. Whatever conditions OPDI requires to emit a
`landing`, they are met for fewer than one arrival in ten.

### 1.3 `entry-runway` near the destination is the usable touchdown reference ✅

Restricted to events within **8 km of the destination airport**, `entry-runway` covers **91% of arrivals** and
additionally carries the runway identifier in its `info` JSON:

```json
{"osm_id":142676596,"osm_aeroway":"runway","osm_ref":"05R/23L", ...}
```

That runway label is a bonus the plan did not anticipate: it gives Day 3 an external reference for **runway
assignment**, not just event timing.

---

## 2. Census — 2022-06-27, the four anchor airports

| date | airport | opdi_arrivals | unique_icao24 | eligible_touchdowns | coverage | asma_crossings | distinct_runways | icao24 ∩ corpus |
|---|---|---|---|---|---|---|---|---|
| 2022-06-27 | EBBR | 276 | 203 | **270** | 97.8% | **0** | 4 | 130 |
| 2022-06-27 | EDDK | 227 | 173 | **152** | 67.0% | **0** | 2 | 80 |
| 2022-06-27 | EDDL | 258 | 188 | **240** | 93.0% | **0** | 3 | 121 |
| 2022-06-27 | EHAM | 646 | 432 | **618** | 95.7% | **0** | 6 | 319 |
| **TOTAL** | | **1,407** | **996** | **1,280** | **91.0%** | **0** | 15 | 650 |

`icao24 ∩ corpus` compares against the **partial** corpus ingested so far (hours 09–15 only), so it is a floor,
not the final overlap.

### 2.1 The 8 km radius was measured, not guessed

| radius | EBBR | EDDK | EDDL | EHAM | total |
|---|---|---|---|---|---|
| 5 km | 98% | 67% | 93% | **35%** | 890/1407 |
| **8 km** | 98% | 67% | 93% | **96%** | **1280/1407** |
| 12 km | 98% | 67% | 93% | 96% | 1280/1407 |
| 20 km | 98% | 67% | 93% | 96% | 1280/1407 |

EHAM jumps 35% → 96% between 5 km and 8 km because Schiphol's **Polderbaan (18R/36L)** — its most-used
arrival runway (391 of 883 EHAM runway events) — lies **~6.5 km from the airport reference point**
(runway threshold 52.3627 N vs ARP 52.3086 N, confirmed in OurAirports). Coverage is then flat to 20 km, so
the threshold is not delicately tuned. A 5 km radius, which is the intuitive choice, would have silently
discarded 61% of Schiphol arrivals.

**EDDK's 67% is a genuine gap**, not a radius artifact — it does not improve at any radius. Cause unknown;
recorded as an open question.

---

## 3. Pre-registered Day-3 sample target

Per the execution plan, the target is set from the corpus **before** results are seen.

| | |
|---|---|
| **Eligible touchdown population** | **1,280 per corpus day** (4 airports) |
| **Plan's requirement** | ≥1,000 matched touchdowns across ≥3 airports, **or** ≥80% of eligible |
| **Target adopted** | **≥1,000 matched touchdowns across ≥3 airports** — reachable from **one** corpus day at a 78% match rate, comfortably from two |
| **Timing thresholds (unchanged, pre-registered)** | touchdown median \|Δt\| ≤ 30 s, p95 ≤ 120 s |
| **Population reporting** | eligible / detected / matched / unmatched-with-reasons is mandatory |

**One corpus day is sufficient for the Tier A sample.** Additional days add margin and let us report per-day
stability, but Day 3 is not blocked on downloading more data.

---

## 4. Consequences for Day 3 — decisions required

| Issue | Options | Recommendation |
|---|---|---|
| **No 40 NM event in OPDI** | (a) compute ASMA entry anyway and report it as *unvalidated* — it is still needed for ASMA transit on Day 4; (b) validate indirectly via `top-of-descent` or `first-xing-fl100`, which are different constructs; (c) drop ASMA entry from Tier A | **(a)** — compute it, use it for Day 4, and state plainly that it has **no external validation**. Substituting a flight-level crossing would be measuring a different thing and calling it ASMA |
| **`landing` unusable** | use `entry-runway` ≤8 km from destination | **adopt**, and document that our "touchdown" is being compared against OPDI's *runway entry*, which is a near-but-not-identical construct (§5) |
| **EDDK 67% coverage** | investigate, or accept and report | **accept and report**; do not exclude the airport — a lower-coverage airport is useful evidence about ADS-B coverage |

---

## 5. What this validation cannot prove

- **`entry-runway` is not exactly touchdown.** It is the moment OPDI places the aircraft inside an OSM runway
  polygon. Real touchdown occurs at the threshold, slightly earlier. A small **systematic positive bias** in
  our Δt is therefore expected, and must be reported as a property of the comparison rather than an error in
  our detector.
- **OPDI is derived from the same OpenSky ADS-B we ingest.** Agreement is an **upper bound on accuracy**, never
  a proof of it. Common-mode failures — receiver gaps, `on_ground` noise — affect both.
- **Coverage is not uniform** (67%–98% by airport), so a pooled match rate hides per-airport variation. Report
  per airport.
