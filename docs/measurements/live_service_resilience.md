# Live service resilience — measured

ADR-038. Three failure modes, addressed and then driven rather than argued.
Every number below came from a run on this machine; the live figures are against
the real Cloudflare R2 bucket and the real OpenSky feed.

## 1. Disk exhaustion — what the collector does when space runs out

**Before.** An `airops_disk_free_bytes` gauge, and no behaviour. The collector
wrote until the filesystem refused, at which point `append` raised `OSError`,
the poll was counted as a failure, and the next poll did the same thing again.
§22.2 forbids deleting raw to reclaim space, so nothing would ever recover
without a person.

**After.** A guard with three states and hysteresis, checked **before** each
request.

| State | Threshold | Behaviour |
|---|---|---|
| `OK` | above 4 GiB | collect |
| `LOW` | 4 GiB | collect, and say the backlog is not draining |
| `CRITICAL` | 1 GiB | **pause collecting, keep uploading** |
| resume | 2 GiB | leave `CRITICAL` — twice the pause threshold |
| `UNKNOWN` | — | **collect**; see below |

Each threshold is the larger of a runway target (2 days / 6 hours / 1 day) and
an absolute floor. Runway alone was wrong: six hours of spool is about 29 MB,
and a volume with 29 MB free is in trouble for reasons that have nothing to do
with us — the rename that seals a segment and the checkpoint append both need
room.

**`UNKNOWN` still collects.** A failure to *measure* free space is not evidence
of pressure. Treating it as full would turn a monitoring fault into a data-loss
decision.

**A pause is recorded, not silent.** `polls_skipped_disk` counts them, a
`disk_critical` failure is recorded, `airops_disk_pressure_critical` goes to 1,
and the run summary prints the count on its own line. A gap the collector chose
is still a gap, and an operator reading a completeness figure needs to know it
was a decision.

### Mutation-tested

Five deliberate defects, each reintroduced and each caught:

| Defect injected | Caught by |
|---|---|
| `should_collect` always True | `test_critical_stops_collecting` |
| hysteresis removed (single threshold) | `test_recovery_needs_more_headroom_than_the_pause_did` |
| unmeasurable disk treated as full | `test_unmeasurable_free_space_still_collects` |
| overall health = best check, not worst | `test_local_only_is_not_reported_as_fully_healthy` |
| empty backlog reported as age 0 | `test_no_backlog_is_not_an_age_of_zero` |

## 2. Process death — restart with a NON-EMPTY backlog

The existing restart test started from a clean spool. It proved a restart does
not corrupt what is there; it did not prove the case that actually happens — the
store was unreachable, segments piled up, and *then* the collector died.

Phase 1 points the uploader at a closed port so the backlog is real, and the
process is killed with `TerminateProcess`/`SIGKILL`: no `finally`, no `atexit`,
no flush. Phase 2 restarts against LocalStack.

| Phase 1 — store unreachable, then `kill -9` | |
|---|---|
| sealed segments | **4** |
| open segment at the moment of death | **1** |
| pending (unconfirmed) | **4** |
| records recoverable from the spool | **22** |
| bytes on disk | 12,090 |
| checkpoint records | **0** |
| segments still on disk | **4 / 4** |

| Phase 2 — restart against a reachable store | |
|---|---|
| pending at restart | **4** |
| time to drain | **1.4 s** |
| objects confirmed | 8 |
| distinct keys | 8 (no collisions) |
| **pre-kill records lost** | **0** |
| **pre-kill records uploaded twice** | **0** |
| pending after | **0** |

The two runs stamp their records with different sequence ranges, so a record the
restart *re-uploaded* cannot be confused with one the restart *wrote* — the
first version of this test passed vacuously for exactly that reason and was
fixed before it was believed.

`test_a_confirmed_segment_is_not_uploaded_again` covers the other direction: a
segment lingering through its deletion grace is not re-sent on every restart.

## 3. Health and readiness — a real supervised run

`airops health` derives everything from the spool directory and the checkpoint.
A health check that needed the collector's memory could only report on a
collector that was alive, which is the one case nobody needs to ask about.

A live run against R2, `--duration 0`, stopped with a signal:

```
duration:     until stopped by a signal (SIGINT/SIGTERM, SIGBREAK on Windows)
uploading to:  airops-raw (background)

signal 21: finishing the current poll, sealing and draining
upload:       1 segment(s), 88,280 bytes, 0 retries
polls:        8/8
states:       671
spooled:      8 records, 88,280 bytes
sealed:       1 segment(s)
completeness: 100.0%
```

| | Result |
|---|---|
| ran without exiting | **78 s** (a timed run would have ended) |
| exit code after the signal | **0** |
| open segments left behind | **0** |
| sealed on disk / confirmed | **1 / 1** |
| uploaded to real R2 | 88,280 bytes |

Health, asked **while it was running**, with `--probe-remote`:

```
status: OK   exit=0
  polling             ok   polling; newest observation 18s ago
  spool               ok   spool is present and writable
  disk                ok   5.0 GiB free (~32 days)
  pending_segments    ok   0 sealed segment(s) awaiting upload
  checkpoint_lag      ok   0 sealed, 0 confirmed
  oldest_pending_age  ok   nothing is waiting
  object_store        ok   airops-raw reachable
```

and after the clean stop, `checkpoint_lag` reading `1 sealed, 1 confirmed`.

### The six questions, and the thresholds behind them

| Check | Degraded | Unhealthy |
|---|---|---|
| polling (freshness of newest observation) | 60 s | 300 s |
| spool (writable, present) | — | not writable / innards missing |
| disk | `LOW` | `CRITICAL` |
| pending segments | > 2 | — |
| oldest pending age | 3 windows (15 min) | 12 windows (60 min) |
| checkpoint lag | > 2 | — |
| object store | unreachable | — |

The pending-age thresholds are written as multiples of the rotation window, not
as numbers, so changing rotation cannot silently leave them describing the old
policy — which is exactly what a hard-coded `900` would have done when the
window moved to five minutes.

**Exit status carries the severity**: 0 ok, 1 degraded, 2 unhealthy. A fresh
install exits **0** — `UNKNOWN`, not `UNHEALTHY` — because a collector that has
never run is not a broken one, and a deleted spool deserves an alarm that a
first install does not.

**An unreachable store is degraded, not unhealthy.** It loses nothing: the
backlog grows and uploads resume. What turns it into a real problem is the disk,
and the disk has its own check.

## 4. Supervisor

`infrastructure/systemd/airops-collector.service`, plus a health timer. systemd
because the machine already runs an init system; a process manager or an
orchestrator would be a new thing to install and keep alive to do what PID 1
does already.

- `ExecStart=… collect-live --duration 0` — runs until signalled, so a clean
  exit is not manufactured every hour to hide the restarts that mean something.
- `Restart=always` — a collector that exits cleanly has still stopped
  collecting.
- `StartLimitBurst=5` in 5 minutes — a crash loop stops the unit and leaves it
  **failed and visible**. The spool is crash-safe, so stopping costs a gap, and
  a reported gap beats one retried forever in silence.
- `EnvironmentFile=-/etc/airops/collector.env` — credentials come from a file
  systemd reads, never from the unit and never from the repository.
- `ProtectSystem=strict`, `ReadWritePaths=/opt/airops/data` — the collector
  writes its spool and talks to one HTTPS endpoint. Nothing else.

`airops-health.timer` runs the check every 15 minutes. It is deliberately **not**
a systemd watchdog: the failure modes here are not fixed by restarting, and a
watchdog would turn one problem into a restart loop on top of it.

## 5. Rotation: 15 minutes → 5

Measured across two runs at the default 10 s cadence:

| Sample | Bytes | Records | B/record | B/s | MB/day |
|---|---|---|---|---|---|
| earlier session, 17 segments | 775,956 | 58 | 13,379 | 1,338 | 115.6 |
| live R2 run | 88,280 | 8 | 11,035 | 1,104 | 95.3 |

Traffic over the bbox varies with time of day, so the honest figure is a range:
**1,100–1,340 B/s, 95–116 MB/day**.

**The 32 MiB size cap never fires.** It takes 7–8 hours to fill, so time is the
only rotation trigger that ever runs — and the window is therefore what sets how
long the newest data lives on local disk alone.

| Window | Segment (upper rate) | PUTs/day | % of R2 free Class A |
|---|---|---|---|
| 15 min | 1,176 KiB | 96 | 0.29% |
| **5 min** | **392 KiB** | **288** | **0.86%** |
| 1 min | 78 KiB | 1,440 | 4.32% |

**Recommendation, applied: 5 minutes.** It cuts worst-case local-only exposure
threefold for an extra 0.57% of a free-tier allowance. One minute buys another
fivefold reduction, but for objects small enough that per-request overhead
starts to dominate, and for a request rate that would matter if the bbox grew.

The size cap stays, unreachable at today's volume, because the bbox is a
configuration value.

### A correction to §22.2

> "At ~48 MB/day, a 32 GB disk holds **~640 days**."

That assumes the zstd step ADR-034 deliberately rejected. Uncompressed, the
measured rate gives **277–336 days** on the same disk. The order of magnitude
survives; the number did not, and the disk thresholds plan against the measured
one.

---

## What is addressed, and what is not

**Addressed**

- Disk exhaustion has an explicit, hysteretic policy that preserves data rather
  than dropping it, and the pause is counted and visible.
- Process death has a supervisor, a graceful stop, and a restart proven against
  a non-empty backlog with zero loss and zero duplication.
- Health is answerable from outside the process, for all six things asked for,
  with severity in the exit status.

**Not addressed**

- **The floor is a convention, not a measurement.** 1 GiB is the usual figure
  for "do not let a filesystem go below this", not something derived from this
  workload.
- **`shutil.disk_usage` reports the filesystem, not a quota.** In a container
  with a volume quota smaller than the filesystem, the guard sees space the
  process cannot use.
- **The disk pause has never fired in anger.** It is tested by injecting free
  space, not by filling a disk.
- **systemd is POSIX.** The units are written and reviewed; they have not been
  run under systemd, because this machine is Windows. The collector's own
  behaviour is identical either way — the restart contract is the spool, not the
  supervisor — but "the unit file works" is an untested claim.
- **Nothing pages anyone.** Health is exposed and alertable; whether an operator
  hears about it at 03:00 is a Datadog monitor, not this milestone.
- **Still one collector, one bucket, one region.** Two processes against one
  spool directory would race on sequence allocation.
- **G6 remains partial** for the same three reasons as before: the bucket is not
  Terraform-managed, no destroy has been exercised, and no cost has been
  measured.
