# Live path — measured, not assumed

Execution plan 5.5 / 5.6. Everything below was measured on this machine; the
commands are given so it can be repeated.

## What was run

```
airops collect-live --duration 32 --interval 10 --root <scratch>
```

against the project bbox (49.5–54.5 N, 3.25–8.25 E), then parsed with
`OpenSkyLiveAdapter` and compared to `CANONICAL_SCHEMA`.

## Collection

| Measure | Value |
|---|---|
| Polls attempted | 4 |
| Polls succeeded | 4 |
| **Measured completeness** | **100.0%** |
| State vectors written | 871 |
| Segment size on disk | 114 kB (NDJSON, 4 lines) |

Completeness is `polls_succeeded / polls_attempted`, recorded by the collector
rather than inferred afterwards. A run that attempts nothing reports **not
measured**, never 0.0 — `CollectionStats.completeness` returns `None`, because a
collector that never ran has no completeness and zero would be a measurement
claim.

## Parse

| Measure | Value |
|---|---|
| Rows in | 871 |
| Rows out (canonical) | 871 |
| Filtered (outside bbox) | 0 |
| Quarantined | 0 |
| Distinct aircraft | 221 |
| `event_time` span | 13:03:38 → 13:09:16 UTC |
| Schema equals `CANONICAL_SCHEMA` | yes |

Zero bbox-filtered rows is expected, not suspicious: the collector asks the API
for the same bounds the pipeline enforces, so the server has already done the
filtering. The adapter filters again anyway — the API's bounds and ours are not
required to agree, and the pipeline's bbox is the authority.

## Absence survived

| Field | Null rows (of 871) |
|---|---|
| `baro_altitude_m` | 152 |
| `geo_altitude_m` | 163 |
| `true_track_deg` | 0 |

**17% of live rows arrive with no barometric altitude**, overwhelmingly aircraft
on the ground. Those are nulls in the canonical output, not zeros. This is the
project's central rule tested at the earliest point it can be broken, on real
data rather than a fixture — an adapter that coalesced a missing altitude to
`0.0` would place 152 aircraft at sea level.

## Equivalence

`tests/unit/test_source_equivalence.py` encodes one set of observations twice —
as an archive `.csv.tar` and as a REST response — runs both adapters, and
requires identical canonical output. `source`, `source_file` and `ingested_at`
are excluded, and a test asserts those three genuinely differ so the exclusion
list cannot quietly hide a comparison of something with itself.

The proof was checked by mutation. Each of these was introduced deliberately and
each was caught:

| Mutation | Caught by |
|---|---|
| `IDX_LATITUDE` / `IDX_LONGITUDE` swapped | equivalence + 3 live-adapter tests |
| Canonical clock taken from `last_contact` instead of `time_position` | 3 equivalence tests |
| `_field(...) or 0.0` on a missing altitude | equality test **and** the absence test |

## The one documented difference

The archive's `lastposupdate` is a **float** with sub-second precision. The REST
API's `time_position` is an **integer** second. Live timestamps therefore have
~1 s resolution where archive timestamps have milliseconds.

This is a property of the two sources, not of this code, and it cannot be fixed
from here. It is asserted in
`test_timestamp_resolution_is_the_one_documented_difference` so that a future
fixture using fractional seconds fails with an explanation attached.

## Crash safety (DoD 12)

The collector's stated loss bound, from `append_response`: the segment is
opened, written and closed per response, so a process killed at an arbitrary
instant loses **at most the response in flight**.

That is a claim about process death, so it is tested by killing a process.
`tests/integration/test_collector_crash_safety.py` spawns the real collector
against a local stand-in for `/states/all`, waits until at least five complete
responses are on disk, then calls `Popen.kill()` -- `TerminateProcess` on
Windows, `SIGKILL` on POSIX. Neither is catchable: no `atexit`, no `finally`,
no buffer flush.

Three properties are asserted after the kill:

| Property | Why it matters |
|---|---|
| Everything flushed before the kill is still there | this is the bound |
| The adapter parses the killed segment and the row accounting balances | a durable but unreadable artefact is worthless |
| At most one line is unparseable, and it is the **last** | damage earlier in the file would mean the writer buffers across responses |

Verified by mutation: replacing the open/close-per-write with a long-lived
1 MiB buffered handle fails **all three** tests. Restoring it passes all three.

## Reprocessing (DoD 13)

Covered separately in [ingest_idempotency.md](ingest_idempotency.md).

## What this does not establish

- **Equivalent transformation is not equivalent coverage.** A 10 s poll sees
  what OpenSky publishes at that instant; the archive is the same feed after
  OpenSky's consolidation. Nothing here compares the two populations.
- **32 seconds is not 3 days.** The execution plan's exit criterion asks for a
  live collector with **≥3 days** of measured completeness. That figure does not
  exist yet and cannot be manufactured — it needs three days of wall-clock. What
  is established is that the path runs, and that the accounting reporting it is
  itself tested.
- **No live data has been ingested into ClickHouse.** `airops ingest --source
  opensky-live` is wired and the adapter satisfies the same protocol, but the
  corpus and every validation figure in this repository remain 2022 archive
  data.
