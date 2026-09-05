# The self-calibrating ground reference, checked against measured pressure

**Corpus:** 2022-06-27 · **Weather:** IEM ASOS archive, raw METAR, 192 reports across 4 airports ·
**Reproduce:**

```bash
python -m airops.cli fetch-metar --day 2022-06-27
python -m airops.cli validate-ground-reference --day 2022-06-27
```

---

## 1. The gap this closes

Touchdown detection works by estimating, per leg, the barometric altitude that corresponds to the runway
surface — the lowest reading among samples that have stopped descending and slowed down. That estimate
absorbs the local pressure setting without needing any weather data, which is why the QNH dependency the
specification anticipated (§30.2) never materialised.

It was also **completely unvalidated**. Tier A scores touchdown *times* against OPDI, but the ground
reference is an intermediate quantity that no external dataset publishes. It could have been systematically
wrong in a way that partially cancelled elsewhere, and nothing in the project would have noticed.

Downloading real METAR makes a check possible for the first time. If the estimate is genuinely tracking
atmospheric pressure, it must move with measured QNH — and not just in the same direction, but at the
**rate physics dictates**.

## 2. The prediction

For a fixed physical surface, the barometric altitude reported against the 1013.25 hPa standard is

```
h_baro  =  elevation  +  (1013.25 - QNH_hPa) x 8.23 m/hPa
```

So regressing our estimated ground reference on measured QNH must yield a slope of **−8.23 m/hPa**. This
number was not fitted to anything — it is the barometric scale height near sea level, fixed before looking.

## 3. Result

**A correction to the first version of this page.** It reported a correlation of +0.985 beside a slope of
−7.76 m/hPa for what looked like the same pair of variables, which cannot both be true. The numbers were
each right and the *table* was wrong: the correlation had been computed against the **prediction**, itself a
decreasing function of QNH, while the slope was computed against **QNH** directly. Two different
x-variables in adjacent columns. Both are now shown, each labelled with what it is against, and the
identity linking them is asserted in code (`assert_sign_consistency`) rather than trusted to a reader.

Hourly median ground reference against hourly median QNH, same airport, same hour:

| airport | hours | corr vs **QNH** | corr vs **prediction** | slope | physics | error |
|---|---|---|---|---|---|---|
| EHAM | 23 | **−0.985** | +0.985 | −7.76 m/hPa | −8.23 | 5.7 % |
| EDDL | 19 | **−0.975** | +0.975 | −7.78 m/hPa | −8.23 | 5.5 % |
| EBBR | 24 | **−0.941** | +0.941 | −7.78 m/hPa | −8.23 | 5.4 % |
| EDDK | 18 | **−0.924** | +0.924 | −8.55 m/hPa | −8.23 | 3.9 % |

The two correlation columns are the same fact seen through a sign flip, and always sum to zero exactly.
The physically meaningful statement is the **negative** one: *higher pressure, lower reported altitude for
a fixed surface* — which is also the sign of the slope.

**A quantity derived entirely from ADS-B altitude reports, with no weather input of any kind, recovers the
barometric pressure relationship to within 6 %.**

The four slopes were computed independently at four airports and agree with each other and with the
physical constant. That is not something a broken estimator does by chance.

## 4. Why the pooled figure is worse, and why it is the wrong number

Pooling all 84 airport-hours gives a slope of −5.95 and a correlation against the prediction of +0.384 —
visibly degraded. This is expected and is not a weakness in the result.

The relationship has an **airport-specific intercept**: the aerodrome's own elevation, which ranges from
−3.35 m at EHAM to +92 m at EDDK. Pooling four different intercepts forces a single line through four
parallel ones. Two separate tests pin the mechanism: at a shared pressure range, pooling leaves the slope
intact but collapses the correlation, because the scatter becomes "which airport is this"; where the
pressure ranges also differ, the fitted line is dragged across the gap between intercepts and the gradient
itself goes wrong.

The per-airport figures are the correct analysis. The pooled one is recorded here only so nobody finds it
later and reads it as a contradiction.

## 5. What this does and does not establish

**Does:** the ground reference responds to real atmospheric pressure at close to the correct physical rate,
at four airports independently. The self-calibration is doing what it claims.

**Does not:**

- **This is not an accuracy figure.** A ~6 % slope error is not the same as a 6 % error in any individual
  ground reference, and no per-leg error is measured here. METAR is issued half-hourly at the aerodrome
  reference point; our estimate is per-leg at the runway. The two are not measuring quite the same thing.
- **It says nothing about touchdown timing** — that is Tier A, and it already passed separately.
- **One day, four airports.** The relationship should hold on any day and it has been checked on one.
- **The residual is not explained.** All three of the western airports come in at −7.8 rather than −8.23,
  which is a consistent bias rather than noise, and this measurement does not say where it comes from.
  Candidates include the half-hourly METAR resolution against continuously varying pressure, the
  difference between the reference point and the runway, and the ~25 m quantisation of reported barometric
  altitude. Untested.
- **The sign error above was a reporting defect, not a computational one**, but it was published and had to
  be caught by a reader. The regression tests in `test_ground_reference.py` now assert the sign of the
  slope, the sign of each correlation, and the identity between them, so the same class of mistake fails
  the build rather than reaching a report.
