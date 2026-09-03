# ADR-028 - Touchdown is inferred from descent termination, not from the `on_ground` flag

**Status:** accepted (Day 3) - **Evidence:** `docs/measurements/day3_touchdown_validation.md` 3.1

## Context

The obvious touchdown rule is "the first observation with `on_ground = true`". Measured on a real EHAM
arrival (aircraft 485874, KLM34Z, 2022-06-27), that rule is badly biased:

```
05:04:59   baro   7.6 m   vr -3.9 m/s   gs 66.9 m/s   on_ground=false
05:05:09   baro -15.2 m   vr -0.3 m/s   gs 64.4 m/s   on_ground=false   <- on the runway
05:05:19   baro -15.2 m   vr  0.0 m/s   gs 49.5 m/s   on_ground=false   <- braking hard
05:05:29   baro  -7.6 m   vr  0.3 m/s   gs 31.9 m/s   on_ground=false
05:05:39   baro   null                  gs 26.0 m/s   on_ground=TRUE    <- flag finally set
```

Altitude flattens and ground speed collapses from 05:05:09, but the flag does not set until 05:05:39 -
about **30 s late**, which is the entire size of the accuracy target.

A second obstacle: **altitude goes null the moment `on_ground` becomes true** (63 of 67 ground samples null
in that leg), so the ground level cannot be read off the on-ground samples.

A third: `baro_altitude_m` is pressure altitude at 1013.25 hPa, not height above the field. Correcting it
needs the local QNH, which is not ingested yet.

## Decision

1. **Detect touchdown as descent termination**: the bracket where the aircraft is above the surface at
   sample `a`, at or below it at `b`, still descending at `a`, and over a runway.
2. **Estimate the surface per leg**, as the minimum barometric altitude among slow, level, still-airborne
   samples near that airport. Self-calibrating, so it absorbs the QNH offset with no external data.
3. **Refine the instant by projecting the aircraft's own descent rate** to the surface:
   `t = t_a + height_above_surface / |vertical_rate|`, clamped to the bracket.
4. Keep the ground flag as **corroboration and as a fallback** when altitude or vertical rate is missing.

## Consequences

Measured on 1,232 OPDI-matched events:

| method | n | median dt | p95 | within 30 s |
|---|---|---|---|---|
| `descent_termination` | 978 | **+4.0 s** | **9.5 s** | 99.9% |
| `ground_flag_transition` | 254 | +14.4 s | 28.8 s | 96.9% |

The altitude method is 3.6x better at the median. The fallback still meets the pre-registered threshold, so
it is kept rather than discarded, but every event records which method produced it so a consumer can exclude
the weaker population.

**Negative.** The method needs both altitude and vertical rate; 25.9% of events fall back. It also assumes
the descent rate at `a` holds to the surface - true over a ~10 s bracket, less so if sampling were coarser,
which is why the estimate is clamped to the bracket.

**Rejected alternatives.** Interpolating altitude linearly between `a` and `b` degenerates to "return `b`",
because `b` is typically the sample that *defined* the ground reference - it reported touchdown up to a full
sample interval late. Using `geo_altitude` (GNSS) would avoid the QNH problem but needs a geoid correction
(~45 m in the Netherlands) and is missing more often than barometric altitude.
