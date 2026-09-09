# ADR-031 — One normaliser for both sources, so equivalence is structural

**Status:** accepted · **Date:** 2026-09-09 · **Implements:** execution plan 5.5 / 5.6 · **Depends on:** ADR-015, ADR-016

## Context

ADR-015/016 make the claim the rest of this project leans on: no code downstream
of the adapter layer may branch on `source`, so the historical and live paths are
interchangeable. It is why a Tier A figure measured on 2022 archives is supposed
to say anything about a live feed. `Source.OPENSKY_LIVE` has existed in the
frozen contract since day one, and `CanonicalObservation`'s docstring already
promised the invariant was "enforced by the equivalence test".

There was no live adapter and no equivalence test.

The obvious implementation — write `OpenSkyLiveAdapter` alongside
`OpenSkySampleAdapter`, each with its own bbox filter, quarantine rules and
canonical projection — would have duplicated about 130 lines of the most
correctness-critical code in the repository. Two copies of a rule drift. The
equivalence test would then be sampling agreement between two independent
implementations rather than establishing it.

## Decision

**The bbox filter, the quarantine rules and the canonical projection live in one
function, `airops/adapters/normalise.to_canonical`, which both adapters call.**

Each adapter's only job is to turn its own encoding into a shared intermediate:
the archive's raw column vocabulary (`lat`, `lon`, `lastposupdate` and the rest
of `RAW_COLUMNS`). Everything after that point is literally the same code.

The archive's vocabulary won because it was there first and because renaming it
would rewrite `reason` values already stored in the quarantine table for no
gain.

## Consequences

**Equivalence becomes structural rather than tested.** The two adapters cannot
disagree about what a valid observation becomes, because there is only one
implementation of "becomes". `tests/unit/test_source_equivalence.py` still
exists and still matters — it proves each adapter maps its encoding into the
intermediate correctly, which is exactly the part that is not shared.

**One quarantine vocabulary spans both sources.** `lastposupdate` and the REST
API's `time_position` are the same quantity — the instant a position was last
valid — under two names, so both quarantine under `null_lastposupdate` and
`WHERE reason = 'null_lastposupdate'` stays meaningful across the whole table.

**A wider input space now runs through shared code.** The archive is one
well-behaved CSV; the REST API returns positional arrays of varying length with
JSON nulls anywhere. Two latent defects in the shared path surfaced immediately
(below). That is the trade being accepted deliberately: shared code is exercised
by the union of both sources' failure modes, which is a feature.

**The intermediate is a real coupling.** Adding a third source means mapping
into the archive's column names, which will read oddly if that source is nothing
like a CSV. The alternative — a neutral intermediate — costs a rewrite of the
archive adapter and its twelve tests to buy naming aesthetics. Revisit if a
third source actually arrives.

## Two defects the shared path exposed

Both were pre-existing in the archive adapter, both latent because the archive
happens never to produce the input that triggers them.

**1. A null `onground` made rows vanish.** `~col.is_in([...])` evaluates to NULL
for a null input, and a null mask excludes a row from *both* `filter(mask)` and
`filter(~mask)`. The row reached neither the canonical frame nor the quarantine
frame, and the row-conservation assert fired. Every predicate in the rule list is
now total via `fill_null(True)`.

**2. The counted reason and the stored reason disagreed.** The counting loop
ordered its rules `null_lastposupdate, null_position, invalid_icao24,
invalid_onground`; the expression that wrote `reason` into the table ordered them
`null_lastposupdate, null_position, invalid_onground, invalid_icao24`. A row
failing both the icao24 and the onground rule was *counted* as `invalid_icao24`
and *stored* as `invalid_onground`, so the quarantine table could not be
reconciled against the run statistics describing it. Both are now folded out of
one ordered tuple, which makes the drift unrepresentable rather than fixed.

A third hole was closed while the rules were open: a null snapshot `time` becomes
`observed_at`, which the canonical schema declares NOT NULL, and would have
rendered as 1970-01-01 — absence displayed as a confident timestamp. It is now
`null_snapshot_time`.

## What equivalence does not cover

**Timestamp resolution differs and always will.** The archive's `lastposupdate`
is a float carrying sub-second precision; the REST API's `time_position` is an
integer second. Equivalence holds at 1 s granularity, not below it. This is a
property of the sources, not of the code, and it is asserted explicitly in
`test_timestamp_resolution_is_the_one_documented_difference` so a future fixture
using fractional seconds fails with an explanation rather than a puzzle.

**The live feed is a sample, not an archive.** A collector polling every 10 s
sees what OpenSky publishes at that instant. The archive is the same feed after
OpenSky's own consolidation. Equivalent *transformation* is not equivalent
*coverage*, and no test here claims otherwise.
