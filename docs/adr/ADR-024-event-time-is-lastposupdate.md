# ADR-024 — `event_time` comes from `lastposupdate`, not `time`

**Status:** accepted (Day 1) · **Supersedes:** nothing · **Evidence:** `docs/measurements/day1_source_inspection.md` §1.5

## Context

The OpenSky archive CSV has two candidate timestamps for "when was this aircraft here":

| column | what it actually is |
|---|---|
| `time` | the snapshot bucket, quantised to exactly 10 s |
| `lastposupdate` | the instant the position was measured (float seconds) |

The planning documents did not specify which maps to the canonical `event_time`, because the archive's
column semantics had never been inspected.

OpenSky's own bundled `README.txt` settles it:

> **lastposupdate** — "This unix timestamp indicates the **age of the position**. The position of the state
> vector above was already 87.64 seconds old at the time when the state vector was created (time) and
> **should not be used any longer**."
>
> "OpenSky **continues generating state vectors for 300 seconds after the last contact**."

Measured on hour 2022-06-27 12:00 (2,858,582 rows): mean `time − lastposupdate` = **20.4 s**; only 85.1% of
in-bbox rows are within 15 s; 291 rows exceed 300 s.

## Decision

- `event_time` := `lastposupdate` — the canonical clock.
- `observed_at` := `time` — the source's snapshot instant.
- Deduplicate on **`(icao24, event_time)`**.
- Rows with a null `lastposupdate` are **quarantined**, not defaulted to `time` (7.73% of rows).

## Consequences

**Positive.** OpenSky carries a stale position forward across snapshot buckets until a newer one arrives.
Using `time` would attribute one physical position to many different instants — fabricating observations and
rendering an aircraft *stationary* in the reconstructed trajectory, which would corrupt every downstream
event (touchdown interpolation, holding detection, ASMA transit). With `lastposupdate`, those carried-forward
repeats become exact duplicates and collapse under dedup: **16.6% of in-bbox rows** in the measured hour.

`observed_at − event_time` is retained as a first-class staleness measure rather than being discarded.

**Negative.** We lose 7.73% of rows that have no `lastposupdate`. That is the correct trade: a position whose
measurement time is unknown cannot be placed on a trajectory, and guessing would silently inject error.

**Note.** This independently confirms the spec's existing dedup rule `(icao24, time_position)` — the archive
shows *why* it was right, which the spec asserted without evidence.
