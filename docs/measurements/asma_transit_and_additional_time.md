# ASMA entry, transit and additional time — measured

**Corpus:** 2022-06-20 and 2022-06-27 (two full Mondays) · **Reference corpus version:** `ac8245adda782f4e`
**Reproduce:**

```bash
python -m airops.cli detect-events  --day 2022-06-20
python -m airops.cli detect-events  --day 2022-06-27
python -m airops.cli compute-asma   --days 2022-06-20,2022-06-27
python -m airops.cli validate-day3     --day 2022-06-27   # Tier A
python -m airops.cli validate-tier-b1  --day 2022-06-27   # Tier B1
```

---

## 1. The algorithm, in plain language

An aircraft enters the ASMA when it crosses a circle of 40 NM (74,080 m) drawn around the airport. We know
each aircraft's position every ten seconds, so we compute its distance from the airport at each one and look
for the moment that distance falls from *outside* the circle to *inside* it. The crossing lies somewhere
between those two samples, so we take the straight line between them and find the point exactly 74,080 m
out; the time is the same fraction of the way through the gap.

Three details carry all the judgement:

**Which crossing, when there are several.** An aircraft held or vectored outside the ring crosses it more
than once. We take the **last** one before landing, because the transit is meant to measure time spent
inside the terminal area, not time spent waiting to reach it. The first crossing and the count are stored
alongside, so the size of that choice is a query rather than an argument. It affected **16 of 2,519**
arrivals.

**Where the circle is centred.** On the aerodrome reference point — which is the opposite of how we decide
*which airport* a landing belongs to, where the reference point was the wrong landmark and runway geometry
replaced it. There is no contradiction: the ASMA cylinder is *defined* around the reference point by the
metric being reimplemented, so using anything else would measure a different quantity under EUROCONTROL's
name.

**Gaps are not crossings.** If the two samples straddling the ring are far apart, the "crossing" is a line
drawn through a hole in the data. The event is still emitted — dropping it would bias the population toward
well-covered aircraft — but it carries `bracket_gap_s` as a queryable number and is excluded from published
transits. On this corpus, at 10-second resolution, **zero** entries fell into that category.

## 2. Populations

| | 2022-06-20 | 2022-06-27 | total |
|---|---|---|---|
| Touchdowns (eligible) | 1,186 | 1,369 | **2,555** |
| ASMA entry detected | 1,177 | 1,342 | **2,519** |
| — no inbound crossing | 9 | 15 | 24 |
| — too few observations before touchdown | 0 | 12 | 12 |
| **Usable transits** | **1,177** | **1,342** | **2,519** |
| rejected as implausible | 0 | 0 | **0** |

**98.6 % of landings produced a usable transit.** The 36 that did not are overwhelmingly legs whose ADS-B
coverage begins *inside* the 40 NM ring — an abstention, not a failure, and counted as one.

No transit was rejected by the plausibility bounds. The floor is derived rather than chosen: 74,080 m at a
generous 200 m/s ceiling on terminal ground speed gives **370 s**, below which a "transit" would need a
speed no arrival holds. That nothing hit it is a mild positive result about the pairing.

## 3. Reference corpus `ac8245adda782f4e`

20th percentile per group, **pre-specified and not fitted to EUROCONTROL**. 42 groups across three levels:

| grouping | groups | n min | n max | reference range |
|---|---|---|---|---|
| `airport_sector_runway` | 24 | 32 | 191 | 623–943 s |
| `airport_sector` | 14 | 33 | 539 | 628–829 s |
| `airport` (fallback) | 4 | 361 | 1,287 | 663–686 s |

The spread is the point. At the finest level references range over **5 minutes** between groups, so approach
geometry genuinely matters; the airport-level fallback compresses that to 23 seconds, which is why it is
flagged `reference_is_fallback` on every row that uses it.

**Holding arrivals are NOT excluded**, because holding detection does not exist. This is recorded on the
corpus itself (`holding_excluded = false`), not only in prose. The 20th percentile is chosen partly to
tolerate it — a minority of impeded flights cannot move a low percentile far — but that is mitigation, not
a fix.

## 4. Additional ASMA time

`additional_asma = transit − reference(group)`. **Negative values are stored as computed.**

| day | airport | n | median | p90 | min | negative |
|---|---|---|---|---|---|---|
| 06-20 | EBBR | 105 | 25.5 s | 303.1 s | −215.6 s | 36 |
| 06-20 | EDDK | 169 | 68.3 s | 332.3 s | −152.9 s | 30 |
| 06-20 | EDDL | 244 | **145.8 s** | 395.0 s | −153.7 s | 44 |
| 06-20 | EHAM | 659 | 52.5 s | 221.8 s | −94.0 s | 135 |
| 06-27 | EBBR | 273 | 58.1 s | 170.3 s | −124.9 s | 41 |
| 06-27 | EDDK | 192 | 60.0 s | 280.3 s | −109.4 s | 48 |
| 06-27 | EDDL | 249 | 59.9 s | 286.1 s | −163.8 s | 51 |
| 06-27 | EHAM | 628 | 81.5 s | 348.9 s | −220.0 s | 105 |

**An internal consistency check falls out of this.** A 20th-percentile reference predicts that ~20 % of
arrivals beat it. Measured across the four airports: **18.6 %, 19.3 %, 20.4 %, 21.6 %.** Nothing was tuned
to produce that — it is what a correctly applied percentile does, and it would not hold if the grouping or
the subtraction were wrong.

Clipping those negatives at zero would raise every published mean and hide that the reference is a
percentile rather than a floor, so they are kept.

## 5. Validation, both days

### Tier A — touchdown timing vs OPDI

| | 2022-06-20 | 2022-06-27 |
|---|---|---|
| Matched | 1,071 | 1,232 |
| Median Δt | **+4.3 s** | **+4.5 s** |
| p95 \|Δt\| | 19.2 s | 19.3 s |
| Within 30 s | 99.4 % | 99.3 % |
| Airports | 4 | 4 |
| **Gate G3** | **PASS** | **PASS** |

**The second day is the real test here, and the detector is stable to within 0.2 s at the median.**

### Tier B1 — arrival counts vs EUROCONTROL

| day | EBBR | EDDK | EDDL | EHAM | result |
|---|---|---|---|---|---|
| 2022-06-20 | 1.049 | **0.843** | 0.992 | 0.974 | **FAIL** (3/4 inside) |
| 2022-06-27 | 1.044 | 0.875 | 0.984 | 0.982 | **PASS** (4/4 inside) |

**Tier B1 fails on 2022-06-20.** EDDK detection is 0.843 against a pre-registered floor of 0.85 — a shortfall
of 32 arrivals out of 204. The threshold was fixed before either day was processed and **has not been
touched**. The honest statement is that the gate holds on one corpus day and fails on the other, at the
airport that has been weakest in every measurement since the first census.

**A real operational event turned up in the second day, and the system tracked it.** EUROCONTROL's published
arrivals at EBBR fall from 275 on 06-27 to **102** on 06-20 — a 63 % reduction. Our detection followed it
almost exactly (287 → 107), holding a ratio of 1.044 → 1.049. Whatever caused the reduction, two independent
counts agree on it, and the detector did not need to be told.

## 6. Determinism

Re-running `detect-events` on both days and `compute-asma` across both, then hashing the tables:

| table | rows | checksum identical |
|---|---|---|
| `flight_event` | 5,074 | **yes** |
| `arrival_asma` | 2,555 | **yes** |
| `asma_reference_corpus` | 42 | **yes** |

## 7. What this does NOT establish

- **ASMA entry has no external judge.** OPDI v002 carries no distance-ring event, so unlike touchdown this
  event cannot be scored against anything. Its tests verify the geometry — that the interpolated point lands
  *on* the ring, that the crossing time matches a hand calculation — which is verification, not validation.
  **Every additional-ASMA figure above inherits an unmeasured error from this end of the transit.**
- **The reference is ours, not EUROCONTROL's.** They publish the transit definition, not the estimator. The
  20th percentile, the 45° octants and the three-level ladder are our choices, documented and versioned, and
  a like-for-like comparison against their published figures has not been attempted here.
- **45° octants are a documented deviation.** EUROCONTROL uses airport-specific entry sectors aligned to real
  arrival routes; those definitions are not public.
- **Two Mondays.** Enough to show the touchdown detector is stable across days and enough to expose a Tier B1
  failure that one day hid. Not enough for a seasonal or day-of-week claim, and the corpus is Mondays only.
- **The vectorised transit rules are a second implementation** of the scalar ones, kept honest by an
  equivalence test over every branch. That test is the only thing preventing drift, and it would not catch a
  new status added to both implementations incorrectly in the same way.
- **The EBBR traffic reduction is not explained here**, only observed in two independent sources. No cause is
  claimed.
