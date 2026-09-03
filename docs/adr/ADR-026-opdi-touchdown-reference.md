# ADR-026 — `entry-runway` is the OPDI touchdown reference; ASMA entry has no external validation

**Status:** accepted (Day 1) · **Supersedes:** spec F11 event list · **Evidence:** `docs/measurements/opdi_census.md`

## Context

The specification (F11) assumed OPDI provides "lift-off (T08), 40 NM crossings (T11/T14), touchdown (T17),
runway vacated (T19)". The Day-1 census inspected OPDI v002 directly. Those T-codes are not its schema.

Measured, for the 1,407 arrivals at our four airports on 2022-06-27:

| candidate | count | coverage |
|---|---|---|
| `landing` | 134 | 9.5% |
| `entry-runway` within 8 km of destination | **1,280** | **91.0%** |
| any 40 NM / distance-ring event | **0** | **none exists** |

The `*-xing-fl*` events are **flight level** crossings (FL50/70/100/245) -- altitude, not distance.

## Decision

1. **Touchdown reference := `entry-runway` restricted to <= 8 km from the destination airport.**
   8 km, not the intuitive 5 km: EHAM's Polderbaan (18R/36L), its most-used arrival runway, lies ~6.5 km
   from the airport reference point. At 5 km, EHAM coverage is 35%; at 8 km it is 96%, and it is then flat
   out to 20 km, so the threshold is not delicately tuned.
2. **ASMA 40 NM entry will be computed but reported as UNVALIDATED.** It is still required for ASMA transit
   time on Day 4.
3. `landing` is not used.

## Consequences

**Positive.** 1,280 eligible touchdowns per corpus day means the pre-registered Day-3 target (>=1,000 matched
across >=3 airports) is reachable from a **single** corpus day. `entry-runway` also carries the runway
identifier in its `info` JSON (`"osm_ref":"05R/23L"`), giving Day 3 an external reference for **runway
assignment** that the plan never anticipated.

**Negative -- and this must be stated wherever the result appears.** `entry-runway` is not touchdown. It is
the moment OPDI places the aircraft inside an OSM runway polygon; real touchdown occurs at the threshold,
slightly earlier. A **small systematic positive bias** in our reported Delta-t is therefore expected, and is a
property of the comparison, not an error in our detector.

Half of the planned Tier A (the 40 NM crossing) is simply not externally checkable with available data.
Substituting a flight-level crossing would be measuring a different physical quantity and calling it ASMA.
Recorded as an open question: EUROCONTROL's published ASMA figures remain a Day-4 metric-level check.
