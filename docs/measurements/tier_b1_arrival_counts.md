# Tier B1 — arrival counts against EUROCONTROL published traffic

**Corpus:** 2022-06-27 (24 h) · **Reference release:** EUROCONTROL PRU, V.1.0, published 2026-08-14,
covering 2018-01-01 → 2026-07-31 · **Reproduce:**

```bash
python -m airops.cli extract-traffic
python -m airops.cli validate-tier-b1 --day 2022-06-27
```

Every number below is measured. The reference was downloaded from the publisher and was not consulted
during detection — Tier B1, like Tier A, runs strictly after inference.

---

## 1. What this tier answers that Tier A cannot

Tier A compared 1,232 matched touchdowns and showed their timing agrees with OPDI to a median of +4.5 s.
It is silent about **arrivals we never detected at all**: an event that was never produced cannot be
matched, and a matcher scoring only what it was given will happily report excellent agreement on a
fraction of the traffic.

Only a complete external count closes that gap. EUROCONTROL publishes exactly that — daily, per airport,
for the same dates the corpus covers. No sampling mismatch, no methodology gap, same dates on both sides.

## 2. The reference carries two official counts, not one

| Column | Reporter |
|---|---|
| `FLT_ARR_1` | **Network Manager** |
| `FLT_ARR_IFR_2` | **Airport Operator** |

They are independent, and **they do not agree with each other**. Choosing whichever flattered us would be
indefensible, so both ratios are reported and the Network Manager column was named the primary in advance,
because it is the network-wide reporter and therefore consistent across all four airports.

Their spread is also the only honest scale for reading our own. Across all 365 days of 2022:

| airport | days | median % diff | median abs % | max abs % |
|---|---|---|---|---|
| EBBR | 365 | +0.85 | 0.85 | 5.24 |
| EDDK | 365 | −1.35 | 1.54 | **8.94** |
| EDDL | 365 | −0.45 | 0.46 | 4.49 |
| EHAM | 365 | 0.00 | 0.00 | **9.22** |

**Two authorities counting the same runway on the same day differ by up to 9 %.** That is the context in
which our own deviation should be read.

## 3. Result

| airport | detected | NM | APT | ratio NM | ratio APT | diff |
|---|---|---|---|---|---|---|
| EBBR | 287 | 275 | 278 | **1.044** | 1.032 | +12 |
| EDDK | 196 | 224 | 222 | **0.875** | 0.883 | −28 |
| EDDL | 251 | 255 | 253 | **0.984** | 0.992 | −4 |
| EHAM | 635 | 647 | 646 | **0.982** | 0.983 | −12 |

**Median detection ratio: 0.983.**

### Gate

| Criterion (pre-registered in §27.2, unchanged) | Required | Measured | Result |
|---|---|---|---|
| Detection ratio per airport | ∈ [0.85, 1.05] | 0.875 – 1.044, **4/4 inside** | **PASS** |

### **TIER B1: PASS**

## 4. Reading the two ends of the range

**EDDK at 0.875 is the weakest, and it is the same airport that has been weakest since day one.** The
census measured 67 % OPDI touchdown coverage there, and it was the only airport where we detected fewer
landings than OPDI reported, contributing 72 of 137 unmatched events in Tier A. Three independent
measurements now point at the same thing: **ADS-B receiver coverage at Cologne/Bonn is genuinely thinner
than at the other three.** That is a property of the observation network, not a defect in the detector,
and it is consistent enough to state as a known limit rather than a mystery.

**EBBR at 1.044 is over-detection, and the direction is expected.** The reference counts **IFR movements
only**; ADS-B sees VFR general aviation as well. Finding slightly more arrivals than an IFR-only count is
the predicted direction of error, not evidence of double-counting. It is not proof either — this
measurement cannot separate genuine VFR traffic from a duplicate leg, and that separation is not attempted
here.

## 5. What this does NOT establish

- **Counts, not correctness.** A ratio near 1.0 says we found roughly the right *number* of arrivals. It
  says nothing about whether they were the *right* ones or timed correctly — that is Tier A. A system with
  perfect counts and badly wrong touchdown times would pass this and fail that.
- **One day.** Four airport-days. The 2022 source-disagreement table spans a year; **our own ratio does
  not.** Per-day stability is unmeasured.
- **The band was not derived from anything.** [0.85, 1.05] was pre-registered in the specification before
  any of these numbers existed, and it has not been touched. But it was chosen by judgement, not fitted to
  a distribution — passing it means "within a range we committed to in advance", not "within statistical
  tolerance".
- **The VFR explanation for EBBR is a hypothesis**, offered because its direction is predictable. It has
  not been tested, and no attempt was made to identify which 12 arrivals are surplus.
