# The self-calibrating ground reference, checked against measured pressure

**Corpus:** 2022-06-27 · **Weather:** IEM ASOS archive, raw METAR, 192 reports across 4 airports ·
**Reproduce:**

```bash
python -m airops.cli fetch-metar --day 2022-06-27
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

Hourly median ground reference against hourly median QNH, same airport, same hour:

| airport | hours | correlation | measured slope | physics | error |
|---|---|---|---|---|---|
| EHAM | 23 | **+0.985** | −7.76 m/hPa | −8.23 | 5.7 % |
| EDDL | 19 | **+0.975** | −7.78 m/hPa | −8.23 | 5.5 % |
| EBBR | 24 | **+0.941** | −7.78 m/hPa | −8.23 | 5.5 % |
| EDDK | 18 | **+0.924** | −8.55 m/hPa | −8.23 | 3.9 % |

**A quantity derived entirely from ADS-B altitude reports, with no weather input of any kind, recovers the
barometric pressure relationship to within 6 %.**

The four slopes were computed independently at four airports and agree with each other and with the
physical constant. That is not something a broken estimator does by chance.

## 4. Why the pooled figure is worse, and why it is the wrong number

Pooling all 84 airport-hours gives correlation +0.384 and slope −5.95 — visibly degraded. This is expected
and is not a weakness in the result.

The relationship has an **airport-specific intercept**: the aerodrome's own elevation, which ranges from
−3.35 m at EHAM to +92 m at EDDK. Pooling four different intercepts into one regression forces a single
line through four parallel ones and blurs the slope. The per-airport figures are the correct analysis;
the pooled one is reported here only so that nobody finds it later and reads it as a contradiction.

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
