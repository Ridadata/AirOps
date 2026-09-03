# ADR-027 - Airport association uses distance to the nearest RUNWAY, not to the airport reference point

**Status:** accepted (Day 3) - **Supersedes:** the `RUNWAY_VICINITY_M = 8000` heuristic used in the Day-1 OPDI census

## Context

Day 1 associated a landing with an airport by distance from the **airport reference point** (ARP), and needed
an 8 km radius. At 5 km, EHAM coverage collapsed from 96% to 35%. The 8 km value "worked", but nothing
explained why, which made it a magic number.

Measured from OurAirports geometry (`docs/measurements/day3_touchdown_validation.md`):

| EHAM runway | le threshold -> ARP | he threshold -> ARP | midpoint -> ARP |
|---|---|---|---|
| 04/22    | 1,614 m | 2,727 m | 2,002 m |
| 06/24    | 3,070 m | 1,028 m | 1,480 m |
| 09/27    | 1,488 m | 2,494 m | 1,120 m |
| 18C/36C  | 3,010 m | 1,947 m | 1,926 m |
| 18L/36R  | 1,785 m | 2,181 m | 1,043 m |
| **18R/36L (Polderbaan)** | **6,975 m** | 4,353 m | 5,495 m |

Maximum ARP-to-threshold distance at the other three airports: EBBR 2,739 m, EDDL 1,528 m, EDDK 2,002 m.

**The Polderbaan is the explanation.** Its 18R threshold is 6,975 m from the Schiphol ARP - more than twice
as far as any other runway at any of our airports. An aircraft landing on 18R touches down out there, so a
5 km ARP radius excludes it while an 8 km radius happens to include it. It was also EHAM's most-used arrival
runway that day (394 of 1,917 OPDI runway events), so the effect was large rather than marginal.

## Decision

Associate a landing with an airport by **distance to the nearest runway centreline segment**, not to the ARP.

`core.runway.airport_of_nearest_runway()` and `nearest_runway_distance_m()` implement it; the detector uses
`near_runway_runs()` to find where a leg is near any airport's runways.

## Consequences

**Positive.** The threshold stops being airport-specific. A landing aircraft is within tens of metres of a
runway at *every* airport, so one bound (1,000 m in `TouchdownConfig`) works everywhere with no tuning, and
no airport needs a special case. Measured touchdown distances to the assigned centreline are typically
single-digit metres.

The same computation also yields the runway-candidate set for assignment, so association and assignment share
one geometric primitive instead of two inconsistent ones.

**Negative.** It is more expensive: a point-to-segment distance per runway per observation, rather than one
haversine per airport. Measured cost for a full day is 18.7 s over 4,299 candidate legs, which is acceptable;
if it ever is not, the fix is a bounding-box pre-filter, not a return to ARP radii.

**Related correction.** The naive form of this - "nearest runway anywhere in the leg" - is also wrong, and
real data showed it immediately: a leg reconstructed as EDDL -> EHAM starts with the aircraft ON the EDDL
runway (0.4 m), so the global minimum selects the DEPARTURE airport. The detector therefore uses the **last**
near-runway run of the leg. Regression test:
`tests/unit/test_touchdown.py::test_departure_airport_does_not_capture_the_arrival`.
