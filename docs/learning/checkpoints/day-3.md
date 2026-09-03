# Day 3

## What exists now

Touchdown inference and runway assignment, validated event-by-event against OPDI.

| Piece | State |
|---|---|
| `core/runway.py` | runway model, point-to-segment geometry, two-stage assignment (strip then direction) |
| `core/events.py` | touchdown detection by descent termination, self-calibrating ground reference |
| `reference/runways.py` | OurAirports geometry -> `Runway` objects |
| `pipelines/events.py` | I/O seam |
| `validation/tier_a.py` | one-to-one OPDI matcher, timing and runway metrics |
| `migrations/003_flight_event.sql` | event table |
| `cli/day3.py` | `detect-events`, `inspect-touchdown`, `validate-day3` |
| tests | **125 passing** (was 72) |

**Measured, 2022-06-27:** 1,369 touchdowns from 4,299 candidate legs in 18.7 s.
**1,232 matched to OPDI across 4 airports. Median timing error +4.5 s, p95 19.3 s, 99.3% within 30 s.**
**Physical runway accuracy 98.4% (99.8% excluding abstentions).**
**GATE G3: PASS.**

## Draw the data flow

```mermaid
flowchart TB
    LEG[("flight_leg<br/>9,432")] --> CAND{"usable AND<br/>touched ground?"}
    CAND -->|no, 5,133| SKIP["skipped"]
    CAND -->|yes, 4,299| OBS["observations for the leg"]
    OBS --> RUNS["near_runway_runs()<br/>where is this leg near a runway?"]
    RUNS --> LAST["take the LAST run<br/>(the arrival, not the departure)"]
    LAST --> GREF["estimate ground reference<br/>min baro of level+slow samples"]
    GREF --> BRK{"bracket straddling<br/>the surface,<br/>still descending?"}
    BRK -->|yes, 74%| PROJ["project descent rate:<br/>t = t_a + height / |vr|"]
    BRK -->|no, 26%| FLAG["fallback:<br/>ground-flag transition"]
    PROJ --> POS["interpolate lat/lon"]
    FLAG --> POS
    POS --> RWY["assign_runway()<br/>1. nearest centreline segment<br/>2. end whose heading matches track"]
    RWY --> EV[("flight_event<br/>1,369")]
    EV -.after inference only.-> VAL["Tier A matcher<br/>(icao24, airport) + |dt| <= 300 s<br/>one-to-one, greedy by |dt|"]
    OPDI[("OPDI entry-runway<br/>1,384")] -.-> VAL
    VAL --> M["1,232 matched<br/>median +4.5 s"]
```

**In plain language.** We only look at legs that could contain a landing: usable, and touching the ground at
some point. For each, we find where the aircraft came near any airport's runways and take the **last** such
stretch — because a leg that flew EDDL→EHAM *starts* sitting on an EDDL runway, and the arrival is what we
want. Within that stretch we work out what barometric altitude corresponds to the runway surface, by taking
the lowest reading among samples where the aircraft had stopped descending and slowed down. That absorbs the
pressure-setting offset without needing weather data.

Touchdown is then the moment the aircraft reaches that surface: we find the pair of samples that straddles it
while still descending, and project the aircraft's own descent rate forward to the crossing. The `on_ground`
flag is deliberately *not* the trigger — it runs about 30 seconds late — but we do check it agrees soon
after, along with whether the aircraft decelerated and whether it was over a runway.

Runway assignment is two separate questions. Which strip: whichever centreline segment the touchdown point is
closest to, refusing to answer if two candidates are within 150 m of each other. Which direction: of that
strip's two ends, the one whose landing heading is closest to the aircraft's track — 18R and 36L are the same
tarmac but 180° apart, so a track settles it.

Only then does OPDI appear, to score what we produced.

## Three important things learned

1. **The obvious signal was the wrong one, and the data said so before any code was written.** Reading one
   real approach by hand showed `on_ground` lagging touchdown by ~30 s — the entire size of the accuracy
   target. Building on altitude instead produced a median error of 4.0 s versus 14.4 s for the flag-based
   fallback, measured over 1,232 events. Inspecting one trajectory carefully was worth more than any amount
   of algorithm tuning would have been.

2. **A magic number usually means the model is wrong one level down.** Day 1's `RUNWAY_VICINITY_M = 8000`
   worked but explained nothing. The geometry explains it: EHAM's Polderbaan threshold is 6,975 m from the
   airport reference point while every other runway at every one of our airports is within 3,070 m. Measuring
   to the *runway* instead of the *airport point* removes the tuning entirely — one bound now works at all
   four airports.

3. **Abstention is a result, not a gap.** The runway assigner refuses to answer when two candidates are
   within 150 m. That produced 18 abstentions out of 1,229, and turned what would have been coin-flip guesses
   into an honest "unknown" — accuracy is 98.4% counting abstentions as failures, 99.8% excluding them, and
   **both numbers are reported** so the reader can decide which they care about.

## Important code paths

| File | Key functions | Purpose |
|---|---|---|
| `airops/core/events.py` | `detect_touchdown`, `estimate_ground_reference_m`, `near_runway_runs` | The detector |
| `airops/core/runway.py` | `assign_runway`, `point_to_segment_m`, `airport_of_nearest_runway` | Geometry and assignment |
| `airops/validation/tier_a.py` | `match_events`, `timing_metrics`, `runway_metrics` | The judge — imported by nothing upstream |
| `airops/pipelines/events.py` | `detect_for_day`, `to_storage_frame` | I/O seam |
| `airops/cli/day3.py` | `cmd_detect_events`, `cmd_inspect_touchdown`, `cmd_validate_day3` | Commands |

## One thing to modify manually tomorrow

In `TouchdownConfig`, change `surface_tolerance_m` from 5.0 to 25.0, re-run `detect-events` and
`validate-day3`, and watch the median timing error move. 25 m is roughly the quantisation of barometric
altitude reporting, so this asks: how much of our 4.5 s median error is the detector, and how much is the
resolution of the altitude field itself? Predict the direction of the change before running it.

## One thing to break intentionally tomorrow

In `detect_touchdown`, change `runs[-1]` to `runs[0]` — take the *first* near-runway run instead of the last.
Re-run and watch touchdowns get attributed to departure airports. Then check what happens to the Tier A match
rate, and explain why the airport is part of the matching key rather than just the time.

## What AI generated that I do not understand yet

- [ ] **Why `contested_pairs` is 77.** The matcher reports 77 candidate pairs rejected because one side was
      already claimed. I have not looked at whether those are genuine near-simultaneous landings by the same
      airframe or a symptom of something else.
- [ ] **The confidence formula's weights** (0.4 sampling / 0.3 geometry / 0.3 corroboration). They are
      plausible but not derived from anything; I have not checked whether confidence correlates with actual
      timing error.
- [ ] **Polars `map_elements` performance and semantics** in `normalise_physical_ident` — it works, but I do
      not know whether it round-trips nulls the way I assume.
- [ ] **`ReplacingMergeTree` + `FINAL`** — now used in three queries. Still repeating the argument rather
      than having watched the duplicate-visible window. *(Carried from Day 1 and Day 2 — genuinely overdue.)*
- [ ] **Why 2,930 legs yield no touchdown.** Most should be departures and overflights, but I have not
      sampled them to confirm there is no systematic miss hiding in there.

## Five questions I must be able to answer

1. Why does using `first on_ground = true` as touchdown bias the result, in which direction, and by roughly
   how much? Quote the measurement.
2. What is the "ground reference", why is it estimated per leg rather than taken from the airport's published
   elevation, and why can it not be read from the on-ground samples?
3. Why did a 5 km airport radius work at EBBR, EDDL and EDDK but fail at EHAM? Answer from the runway
   geometry, not from the coverage number.
4. Runway 18R and 36L are the same strip. What decides between them, and what would happen to the ASMA
   reference-time model if that decision were wrong half the time?
5. The matcher keys on `(icao24, airport)` plus time. Why is neither `icao24` nor callsign alone sufficient,
   and what specifically prevents one OPDI event being matched to two of our events?
