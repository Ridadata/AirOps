# ADR-038 — The collector becomes a supervised service that can refuse to collect

**Status:** accepted · **Date:** 2026-09-22 · **Builds on:** ADR-034, ADR-037

## Context

ADR-037 closed the gap between sealing and uploading, and ended by naming three
things it had not closed:

> **One process, no supervisor.** If the collector is not running, nothing
> uploads. … **The backlog is unbounded by design.** Segments accumulate until
> the disk fills … and only the `disk_free_bytes` alert is watching.

Those are the next failure modes, and a third sits underneath both: there was
**no way to ask the collector how it was doing**. `/v1/health` belongs to the
read API and answers `{"status": "ok"}` unconditionally; it knows nothing about
the spool. A collector that had been dead for six hours looked exactly like one
that was working.

## Decisions

### 1. Disk pressure pauses collection. It never deletes anything.

§22.2 is categorical — raw is never deleted to reclaim space — so the only lever
left is whether to keep writing. The collector stops collecting and says so.

A recorded gap is a known hole in the data. A full disk is an unknown one: the
spool's own write fails mid-frame, the checkpoint cannot be appended, and
anything else on the volume starts failing too. One of those is recoverable and
legible; the other is an incident.

**Uploads continue while collection is paused**, which is the entire point — the
backlog drains, free space returns, and collection resumes on its own.

The check happens **before** the HTTP request, not after. Fetching a response we
cannot store would spend quota to produce nothing, and would force the poll to
be counted as a success that wrote nothing — the exact accounting error §22.3
was fixed to avoid.

### 2. Hysteresis is not a refinement.

A single threshold at the boundary flaps: one segment uploads, space crosses
back, collection resumes, one segment is written, space crosses down again.
Resuming requires **twice** the headroom that pausing did.

### 3. The thresholds are the larger of a runway target and an absolute floor.

| State | Target | Floor | Effective | Behaviour |
|---|---|---|---|---|
| `LOW` | 2 days | 4 GiB | **4 GiB** | warn, keep collecting |
| `RESUME` | 1 day | 2 GiB | **2 GiB** | leave `CRITICAL` only above this |
| `CRITICAL` | 6 hours | 1 GiB | **1 GiB** | pause collecting, keep uploading |

Runway alone was wrong. Six hours of spool is about 29 MB, and a volume with
29 MB free is in trouble for reasons that have nothing to do with us: the rename
that seals a segment, the checkpoint append, and the operating system all need
room.

Raising the critical floor without raising the low one would make `LOW`
unreachable — `check` tests critical first, so the collector would go from OK
straight to paused with no warning in between. The constructor rejects that
ordering, and a test drives it.

### 4. An unmeasurable disk still collects.

`UNKNOWN` is not `CRITICAL`. A failure to *measure* free space is not evidence
of pressure, and refusing to collect because `statvfs` misbehaved would turn a
monitoring fault into a data-loss decision. This is the same rule
`airops.obs.metrics` already follows when a probe returns `None`.

### 5. Health is read from disk, never from the running process.

A health check that needed the collector's memory could only report on a
collector that was alive — precisely the case that does not need checking.
`airops health` derives everything from the spool directory and the checkpoint,
so it answers truthfully whether the collector is running, wedged or dead.

Six questions, one command, exit status carrying the severity (0 ok / 1 degraded
/ 2 unhealthy) so a supervisor or cron check can branch without parsing.

**Degraded and unhealthy are different.** Degraded means the system is still
collecting and something needs attention; unhealthy means data is at risk now.
Conflating them is how an operator learns to ignore the amber one. An
unreachable object store is therefore **degraded**: the backlog grows and
uploads resume, and what turns that into a real problem is the disk, which has
its own check.

The remote probe is **opt-in**. A health command that always crossed the network
would be slow, would fail offline, and would turn a local question into a
dependency on someone else's uptime.

### 6. systemd is the supervisor, and `--duration 0` is what it supervises.

The machine already runs an init system. A process manager, a container
orchestrator or a cron wrapper would each be a new thing to install, configure
and keep alive — to do what PID 1 does already.

`--duration 0` runs until signalled. A fixed duration would make every clean
exit look like a restart and bury the restarts that mean something among them.

`Restart=always`, not `on-failure`: a collector that exits cleanly has still
stopped collecting, and the data does not care why. `StartLimitBurst=5` stops a
crash loop and leaves the unit **failed and visible** — the spool is crash-safe,
so stopping costs a gap, and a reported gap beats one that is retried forever in
silence.

SIGTERM sets an event rather than unwinding the stack, so the collector finishes
the poll it is in, seals the open segment, and returns through the same path a
timed run takes. That is why a restart under systemd is indistinguishable from a
clean exit. A second signal is honoured immediately — the spool recovers, so
respecting an operator who wants out now is not data loss.

### 7. Rotation drops from 15 minutes to 5.

Measured: 11.0–13.4 KB per response at the default 10 s cadence, so the 32 MiB
size cap takes **7 to 8 hours** to fill. Time is the only trigger that ever
fires, which makes the window the thing that sets local-only exposure.

| Window | Segment | PUTs/day | % of R2 free Class A |
|---|---|---|---|
| 15 min | 1,176 KiB | 96 | 0.29% |
| **5 min** | **392 KiB** | **288** | **0.86%** |
| 1 min | 78 KiB | 1,440 | 4.32% |

Five minutes cuts worst-case local-only exposure threefold for an extra 0.57% of
a free-tier allowance. One minute buys another fivefold reduction for objects
small enough that per-request overhead starts to dominate.

The size cap **stays**, unreachable at today's volume, because the bbox is a
configuration value. Widen it enough and the cap becomes the binding one.

## What this corrects in the spec

§22.2 states "~48 MB/day, a 32 GB disk holds **~640 days**". That assumes the
zstd step ADR-034 deliberately rejected. Uncompressed, the measured rate gives
**roughly 280–340 days** on the same disk. The order of magnitude survives; the
number did not, and the pressure thresholds plan against the measured one.

## Rejected

**Deleting old raw to reclaim space.** §22.2 forbids it, and rightly: the
backlog is the data.

**Kubernetes, Celery, a process manager, a queue.** The spool is the queue and
systemd is the supervisor. Neither needed inventing.

**A systemd watchdog.** A watchdog restarts a process that stops reporting. The
failure modes here — a full disk, an unreachable bucket, a stalled backlog — are
not fixed by restarting, and would become a restart loop on top of the original
problem. `airops-health.timer` reports; it does not act.

**Blocking on `append` until space returns.** Backpressure that blocks the poll
loop stalls the uploader's only source of progress signals and hides the pause
from every counter.

**An HTTP health endpoint on the collector.** It would need a server, a port and
a listener inside the one process whose death is the thing being detected. A
command that reads the disk works on a corpse.

## Consequences

- One new counted outcome, `polls_skipped_disk`, and one new gauge,
  `airops_disk_pressure_critical`. A pause is loud in the run summary and
  separate from the other failures, because it is the one case where the
  collector *chose* not to collect.
- `airops health [--json] [--probe-remote]`, with exit codes.
- `infrastructure/systemd/` holds the collector unit plus a health timer.
- Worst-case local-only exposure falls from 15 minutes to 5.

## What running it on real systemd corrected

The unit was written and reviewed here and **run** later, in the supervised soak
(`docs/measurements/supervised_soak.md`). Two things were wrong.

**`StartLimitIntervalSec` and `StartLimitBurst` were under `[Service]`.**
systemd accepts any key in any section and silently discards one written in the
wrong place, so the crash-loop protection described above did not exist.
`systemd-analyze verify` reports it; reading the file does not. Now in `[Unit]`,
and `tests/unit/test_systemd_units.py` rejects the whole class of
wrong-section keys.

**The unit pointed at `airops.cli`, which drags in the analytics stack.** §58
makes the collector independently deployable, and its only entry point imported
polars, pyarrow and clickhouse-connect at module scope — so a collector host
carried all three and any of them failing at import took the collector with it.
`ExecStart` now uses `python -m services.collector`.

**The threshold flag is real now.** This ADR said "the constructor takes all
three thresholds", which was true in Python and unreachable from a command line.
`--disk-floor-bytes` scales all three together, which is also what keeps them
ordered.

## Limitations

- **The floor is a guess about the volume, not a measurement of it.** 1 GiB is
  a conventional figure, not a derived one. A shared volume with a noisy
  neighbour would want more; `--disk-floor-bytes` is how to raise it.
- **The system unit's hardening has still never run.** `User=airops`,
  `ProtectSystem=strict`, `ReadWritePaths=` and `EnvironmentFile=/etc/…` need
  root to install, and the soak host had no passwordless sudo. They are verified
  by `systemd-analyze verify` and by unit tests, and that is a weaker claim than
  having run them.
- **journald carries almost nothing.** A 65-minute supervised run produced three
  log lines. That is deliberate — the collector reports through metrics — but
  with telemetry switched off a supervised collector is silent for an hour at a
  time, and an operator tailing the journal learns only that it started.
- **`shutil.disk_usage` reports the filesystem, not a quota.** Inside a
  container with a volume quota smaller than the filesystem, the guard will see
  space that the process cannot use.
- **systemd is POSIX.** The Windows path is NSSM or a Scheduled Task with
  restart-on-failure. The collector's own behaviour is identical because the
  restart contract is the spool, not the supervisor.
- **Nothing pages anyone.** Health is exposed and alertable; whether an operator
  is told at 03:00 is a Datadog monitor, not this ADR.
- **A single collector is still assumed.** Two processes against one spool
  directory would race on sequence allocation. Nothing needs that yet.
