# Day 2

## What exists now

Observations become **flight legs**. The pure-algorithm layer (`airops/core/`) exists and is enforced
infrastructure-free by the import-linter contract.

| Piece | State |
|---|---|
| `core/geodesy.py` | haversine, bearing, angular difference, destination point — scalar **and** Polars-expression forms, asserted to agree |
| `core/trajectory.py` | dedup → plausibility → impossible-jump → ground debounce, with a shared trace |
| `core/identity.py` | vectorised sessionisation, `leg_id` (UUIDv5), leg summary, airport association |
| `pipelines/reconstruct.py` | the seam: reads, calls core, writes |
| `migrations/002_flight_leg.sql` | `ReplacingMergeTree`, `ORDER BY (ades_icao, first_seen, leg_id)` |
| `cli/day2.py` | `airops reconstruct`, `airops inspect-leg` |
| tests | **72 passing** (was 35) |

**Measured on the full corpus day (2022-06-27):**

| | |
|---|---|
| Observations in | 1,214,119 |
| Rejected | 148 (142 implausible altitude, 6 impossible jumps) |
| **Legs reconstructed** | **9,432** in **1.5 s** |
| Usable (≥5 observations) | 9,250 |
| With a destination airport | 3,596 |
| Idempotency | re-run → identical count and content checksum |

**Sanity check against OPDI** (which we do not use as an input):

| | EBBR | EDDK | EDDL | EHAM | total |
|---|---|---|---|---|---|
| Our landings | 342 | 201 | **259** | 707 | 1,509 |
| OPDI arrivals | 276 | 227 | **258** | 646 | 1,407 |
| ratio | 1.24 | 0.89 | **1.004** | 1.09 | **1.072** |

"Landing" here is a crude heuristic — a usable leg that was both airborne (>300 m) and on the ground, ending
within 10 km of the airport. Day 3 replaces it with real touchdown detection. Being within 7% of an
independent dataset on a heuristic is a good sign, not a result.

## Draw the data flow

```mermaid
flowchart TB
    CH[("obs_state_vector<br/>1.21M rows")] --> READ["read one day<br/>11 columns only"]
    READ --> DEDUP["deduplicate<br/>(icao24, event_time)"]
    DEDUP --> PLAUS["plausibility filter<br/>altitude / velocity / vertical rate / null-island"]
    PLAUS --> STEPS["annotate steps<br/>dt_s, step_m, implied_ms<br/>(per aircraft, shifted)"]
    STEPS --> JUMP["impossible-jump rejection<br/>ONLY within 900 s"]
    JUMP --> DEB["ground-state debounce<br/>majority vote, window 5"]
    DEB --> SESS{"new leg?"}
    SESS -->|"first obs<br/>OR gap > 900 s<br/>OR airborne after<br/>≥300 s on ground"| BOUND["leg_index += 1"]
    SESS -->|otherwise| SAME["same leg"]
    BOUND --> AGG["summarise per leg"]
    SAME --> AGG
    AGG --> ID["leg_id = UUIDv5(icao24 ‖ first_seen_ms)"]
    ID --> APT["nearest airport ≤10 km<br/>at first/last position"]
    APT --> DROP["DROP PARTITION"] --> LEG[("flight_leg<br/>9,432 rows")]
```

**In plain language.** We read one day of observations for eleven columns only. Repeated observations of the
same aircraft at the same instant collapse first — otherwise every derived speed would divide by zero. Rows
that are physically impossible (altitude above 16 km, speed above 350 m/s, position at 0,0) are dropped and
counted by reason. Then, per aircraft in time order, we compute the step to the previous sample: how long,
how far, and therefore how fast. A step implying an impossible speed is a decoding glitch and gets dropped —
**but only if the two samples are close in time**, because across a long coverage gap a big jump is real. The
aircraft's `on_ground` flag is then debounced by majority vote over five samples, since it flickers.

Sessionisation walks each aircraft and starts a new leg when it sees the aircraft for the first time, when
more than fifteen minutes have passed, or when the aircraft becomes airborne after at least five minutes on
the ground. That last rule is what separates two consecutive flights of the same airframe. Legs are then
aggregated, given a deterministic id derived from the aircraft and its first-seen time, and matched to the
nearest airport within 10 km of where they start and end.

## Three important things learned

1. **A single corrupt sample can restructure the output.** Aircraft 485874 emitted one `on_ground=false`
   sample — with a nonsense 7,079 m altitude — while taxiing at Schiphol at 15 m/s. The take-off rule read it
   as a departure and split one taxi into two legs. Across the day this cost 203 spurious legs
   (9,635 → 9,432). Detection rules must be robust to single-sample noise, not just to the average case.

2. **Two rules can silently fight each other.** The impossible-jump filter deletes samples implying >400 m/s;
   the "teleport" session rule needed to *see* those samples. As written, the filter would have deleted every
   row the rule fired on, so the rule could never trigger. Fixed by bounding the filter to short intervals —
   a big displacement over an hour is a coverage gap, not a glitch.

3. **`coverage_ratio` must not know its source.** Defining it against a fixed nominal cadence would bake in
   "10 s" (archive) or "25 s" (live), breaking ADR-016. Defining it against the leg's *own* median interval
   makes a uniformly-sampled leg score 1.0 at any rate — there is a test for exactly this.

## Important code paths

| File | Key functions | Purpose |
|---|---|---|
| `airops/core/geodesy.py` | `haversine_m` / `haversine_expr`, `angular_difference_deg` | Distance and bearing; scalar form explains, expression form runs |
| `airops/core/trajectory.py` | `clean_with_trace`, `debounce_ground_state`, `reject_impossible_jumps` | Cleaning, in one shared definition |
| `airops/core/identity.py` | `assign_sessions`, `summarise_legs`, `leg_id_for` | Where a "flight" is invented |
| `airops/pipelines/reconstruct.py` | `reconstruct_day`, `to_storage_frame` | The I/O seam |
| `airops/cli/day2.py` | `cmd_reconstruct`, `cmd_inspect_leg` | Commands |
| `migrations/002_flight_leg.sql` | — | Why `ORDER BY (ades_icao, …)` differs from observations |

## One thing to modify manually tomorrow

Change `SessionConfig.max_gap_s` from 900 to 300 and to 1800, re-run `reconstruct`, and tabulate leg count
and the landings-vs-OPDI ratio at each. That sweep is the beginning of the threshold-sensitivity analysis the
spec promises, and it will show whether 900 s was a good guess or merely a plausible one.

## One thing to break intentionally tomorrow

In `identity.assign_sessions`, change `on_ground_stable` back to the raw `on_ground` and re-run
`inspect-leg --icao24 485874`. Watch the KLM34Z arrival split in two at 05:10:59. Then find the offending
observation in `obs_state_vector` and explain, from the row itself, why the plausibility filter did not catch
it — the altitude was inside the allowed range but inconsistent with the aircraft's own state.

## What AI generated that I do not understand yet

- [ ] **Polars `.over()` with window functions.** I use `.shift().over("icao24")` and
      `.cum_sum().over("icao24")` throughout and they work, but I could not explain how Polars evaluates a
      window expression, or whether it relies on the frame already being sorted.
- [ ] **`rolling_mean(center=True)` at group edges.** The debounce uses `min_samples=1`; I have not verified
      what happens to the first and last two rows of each aircraft.
- [ ] **`ReplacingMergeTree` in practice.** I wrote in the migration that dedup is eventual and that a query
      needing exactly one row per leg must use `FINAL`. I have not observed the duplicate-visible window, so I
      am repeating an argument rather than holding one. *(Carried over from Day 1 — still unresolved.)*
- [ ] **Why `distance_m` uses `.slice(1)`.** I skip the first step of each leg because its `dt_s` belongs to
      the previous leg; I should confirm this is right by hand on a two-leg aircraft.
- [ ] **Arrow ↔ ClickHouse `Array(String)` mapping** for the `callsigns` column — it round-trips, but I have
      not checked what happens to nulls inside the list.

## Five questions I must be able to answer

1. Why is `deduplicate` the first step and not the last, and what specifically breaks if it runs after
   `annotate_steps`?
2. The impossible-jump filter and the session-boundary rules disagreed about the same rows. What was the
   conflict, and why is bounding the filter by time the right resolution rather than raising the speed limit?
3. `coverage_ratio` is defined against the leg's own median interval rather than a fixed cadence. What
   architectural rule forces that, and what would break if I hard-coded 10 seconds?
4. Our landing count is 7% above OPDI's arrival count overall but 24% above at EBBR and 11% *below* at EDDK.
   Give two plausible explanations for the spread and say how you would distinguish them.
5. `leg_id` is UUIDv5 of `(icao24, first_seen_ms)`. What property does that give reprocessing, and what
   happens to the id if the sessionisation thresholds change?
