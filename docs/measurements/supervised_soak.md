# Supervised live soak — measured

The collector run as a real service, on real Linux, under real systemd, against
the real OpenSky feed and the real Cloudflare R2 bucket, for over an hour — then
deliberately broken four ways to see whether the monitoring says so.

Everything below is measured. Where something could not be proven, it says so
and says why.

## The host

| | |
|---|---|
| OS | Ubuntu 24.04 under WSL2, kernel 6.6.87.2-1 |
| systemd | **255**, PID 1, `is-system-running: running` |
| Python | 3.12.3 |
| Object store | real Cloudflare R2, bucket `airops-raw` |
| Telemetry | real Datadog US5, via the agent's OTLP receiver |

**A user unit, not a system unit.** `sudo` needs a password on this host, so the
collector ran under the per-user systemd manager. That is still real systemd on
real Linux: PID 1 is systemd, the user manager is a real systemd instance, and
`Restart=`, `RestartSec=`, `StartLimit*`, `KillSignal=` and journald all behave
identically. What it does **not** exercise is the system unit's `User=airops`,
`ProtectSystem=strict`, `ReadWritePaths=` and `EnvironmentFile=/etc/…`. Those
were verified statically instead — see below — and remain the one part of the
unit that has been reviewed rather than run.

## Two defects found before the service would start

**`systemd-analyze verify` found rate limiting that did not exist.**
`StartLimitIntervalSec` and `StartLimitBurst` were under `[Service]`. systemd
accepts any key in any section and **silently ignores** one written in the wrong
place:

```
airops-collector.service:55: Unknown key name 'StartLimitIntervalSec' in section 'Service', ignoring.
```

So the crash-loop protection the comment beside them described was not in force.
Moved to `[Unit]`, and `tests/unit/test_systemd_units.py` now rejects any key in
a section that ignores it. There is no error message for this failure, so reading
the file cannot catch it and this project runs no systemd in CI.

**Installing the collector required the analytics stack.** §58 makes the
collector independently deployable — the one component whose downtime destroys
data permanently — and that was true of `services/collector/` and false of the
only way to run it. `airops/cli/__main__.py` imports polars, pyarrow and
clickhouse-connect at module scope, so a collector host carried all three and any
one of them failing at import took the collector with it.

`python -m services.collector` now runs `collect-live` and `health` on httpx,
boto3, pydantic and the OpenTelemetry API. Measured on the Linux host:

```
collector imports ok; analytics stack pulled in: none
```

pyarrow still comes in, from the frozen adapter protocol whose `RecordBatch` type
is genuinely part of the shared contract.

After the fix, all three units verify clean:

```
airops-collector.service: CLEAN
airops-health.service:    CLEAN
airops-health.timer:      CLEAN
```

## Phase 1 — the soak

`systemctl --user enable --now airops-collector` and then left alone for
**3,900 seconds — 65 minutes**. One deliberate interruption, described in phase 2.

| | |
|---|---|
| Runtime | **65 min** (`ActiveState=active` throughout) |
| Restarts | 1, the deliberate one |
| CPU consumed | **2.804 s** over the first 31 min — about 0.15% of one core |
| Peak memory | **107.7 MB** |
| Segments sealed | **14** |
| Checkpoint records | **14** |
| Spool bytes written | 1,563,319 |
| Bytes uploaded | 1,514,373 |

**Rotation fired on time, every time.** Seals at 01:09, 01:14, 01:19, 01:24,
01:29 — five-minute intervals, matching ADR-038's change from fifteen. The 32 MiB
size cap never came close, as predicted.

### The poll accounting

| | |
|---|---|
| Polls succeeded | **363** |
| Polls failed | **5** |
| Polls skipped for disk pressure | **0** (never incremented, so never emitted) |
| Completeness | **98.6%** |
| Observations (state vectors) | **11,906** |

### Uploads, autonomous throughout

| | |
|---|---|
| Uploads succeeded | **13** |
| Uploads failed | **0** (never incremented) |
| Retries | **0** (never incremented) |
| Max pending segments | **1** |
| Max checkpoint lag | **1** |

Pending and lag peaking at 1 and returning to 0 is what healthy looks like: a
segment seals, is uploaded within the same minute, and is confirmed. Nothing ever
waited for a second cycle.

### Verified in the bucket, not just in the checkpoint

Every checkpoint record was checked against real R2 — object retrieved, size
compared, frames re-parsed:

| | |
|---|---|
| Objects verified | **14 / 14** |
| Frames read back | **368** |
| Bytes read back | **1,578,433** |
| Distinct object keys | 14 (no collisions) |
| Local vs remote bytes | identical for every segment |
| Frames failing CRC | **0** |
| Trailing bytes after the last valid frame | **0** |

### The acquisition gap is 24.6%, and that is the source's doing

The metric recorded **974 seconds** of gap across 66 minutes. That is far more
than 5 failed polls can explain, so the feed's own timestamps were read back out
of the segments:

| Advance between consecutive feed timestamps | Count |
|---|---|
| **0 s** (identical snapshot republished) | 20 |
| 1–9 s | 113 |
| **10 s** (the nominal cadence) | 82 |
| 11–25 s | 145 |
| 39 s, 44 s, 79 s, 119 s | 1 each |

Sum of advance beyond the 10-second tolerance: **931 s**, which accounts for
essentially all of the 974 s the metric reported.

**So completeness and acquisition gap measure different things, and both are
needed.** The collector fetched and durably stored 363 of 368 responses — 98.6%.
The *data* still has a quarter of its wall-clock time unrepresented, because the
anonymous feed does not publish a fresh snapshot every ten seconds. §22.3 asked
for a gap metric precisely so that this could not be hidden behind a completeness
figure, and this is the first run where the two diverge visibly.

It is also a concrete argument for FR-01 (OAuth): registered OpenSky access has a
documented higher update rate, and the gap is the number that would improve.

### What journald carried

Three lines, for 65 minutes:

```
systemd[349]: Started airops-collector.service - AirOps live OpenSky collector.
python[411]: duration:     until stopped by a signal (SIGINT/SIGTERM, SIGBREAK on Windows)
python[411]: uploading to:  airops-raw (background)
```

That is by design — the collector reports through metrics, not logs — but it is
worth stating plainly: **with telemetry switched off, a supervised collector is
silent for an hour at a time.** An operator tailing the journal learns only that
it started.


## Phase 2 — SIGKILL and automatic restart

At t+1800 s the main process was killed with **SIGKILL**, which is
uncatchable: no `finally`, no `atexit`, no seal, no metric flush.

systemd's account:

```
01:35:41 airops-collector.service: Main process exited, code=killed, status=9/KILL
01:35:41 airops-collector.service: Failed with result 'signal'.
01:35:41 airops-collector.service: Consumed 2.804s CPU time, 107.7M memory peak, 0B memory swap peak.
01:35:51 airops-collector.service: Scheduled restart job, restart counter is at 1.
01:35:51 Started airops-collector.service - AirOps live OpenSky collector.
```

| | |
|---|---|
| Downtime | **10 seconds** — exactly `RestartSec=10` |
| New state | `ActiveState=active`, `SubState=running`, `Result=success` |
| `NRestarts` | 1 |
| Pre-kill | 6 sealed, 1 open, 6 confirmed |
| Post-restart | **7 sealed, 1 open, 7 confirmed** |

### What happened to the segment that was open

`seg-000006-bc0bae7f.frames` was being appended to when the process died. On
restart, recovery truncated it to its last CRC-valid frame, sealed it, and the
upload loop confirmed it — 22,509 bytes, in the bucket. The new process then
opened `seg-000007`, continuing the sequence rather than colliding with it.

`airops_spool_recovery_truncations_total` recorded **nothing**, which is the
right answer: the last frame happened to be complete, so there was nothing to
truncate. A counter that had reported 0 would have claimed a measurement.

Verified against R2 immediately afterwards: **7/7 objects, 169 frames, 0 lost, 0
duplicated**, including the recovered segment.

### The restart is visible in the monitoring, and did not page

| Metric | Value across the restart |
|---|---|
| `airops_source_freshness_seconds` | peaked at **121.4 s** |
| `airops_health_status` | reached **2 (DEGRADED)**, then back to 0 |
| Monitor D (`>= 3` sustained 15 min) | **did not fire** |

That is the anti-transient property working on real data rather than in a test: a
ten-second restart produced a real, visible, bounded degradation, and no alert.


## Phase 3 — the health timer, run rather than reviewed

The health service and timer had been verified statically and never executed. A
oneshot unit whose exit status is the entire point is worth running once.

| Case | `Result` | `ExecMainStatus` | `ActiveState` |
|---|---|---|---|
| healthy spool | `success` | 0 | inactive (oneshot complete) |
| critical spool | `exit-code` | **2** | **failed** |

The failing case appears in `systemctl --user --failed`, which is the claim the
unit's comment makes. journald carried the full report both times, including
`object_store ok — airops-raw reachable` from `--probe-remote` against the real
bucket, and `checkpoint_lag ok — 10 sealed, 10 confirmed`.

The timer started and activated the service on schedule.

## Two things the run did not plan for

Both are worth more than the phases that were planned.

### The source rate-limited us, and the collector said so correctly

Shortly after the soak the journal recorded:

```
failures:     ConnectError=2, http_429=64
```

**64 HTTP 429s.** Anonymous OpenSky access carries a credit budget —
`x-rate-limit-remaining` reads about 400 — and roughly one hour of polling every
ten seconds exhausts it. 363 successful polls is close to the ceiling, so the
soak found the limit by reaching it.

The collector's behaviour under that was exactly what it was built for:

| | |
|---|---|
| Process | stayed up; 429 is a counted failure, not a crash |
| Failure accounting | `http_429=64`, named by status code |
| Successful polls | dropped to 0 — honestly reported, not smoothed |
| `airops_source_freshness_seconds` | climbed 137 → 435 → 615 s |
| `airops_health_status` | went to **3 (UNHEALTHY)** |
| Monitor A | went to **Warn** at 01:24:22Z |

So monitor A fired on a real external fault before its scripted test, which is
better evidence than the scripted test would have been: acquisition genuinely
stopped, and the monitoring said so.

**This is a hard ceiling on the live path**, and the most concrete argument yet
for FR-01 (OAuth). Registered access has both a higher credit budget and a higher
update rate — the two numbers this run is worst at.

### The host slept for 20 hours in the middle, and nothing was lost

The machine suspended mid-run. On resume, Windows and WSL agreed on the time and
about **20.6 hours** had passed.

Durability was untouched:

| | |
|---|---|
| Objects verified in R2 after resume | **16 / 16** |
| Frames read back | **397** |
| Frames failing CRC | **0** |
| Sealed but unconfirmed | **0** |
| Duplicate keys | **0** |

A 20-hour suspension mid-run cost nothing, which is a better durability datapoint
than any of the planned ones.

**The orchestration was not so lucky.** Every phase script computed its deadline
as `start + duration` against the wall clock, so on resume all three deadlines
had already passed and phases C, B/D and A each collapsed into seconds. The
evidence from that pass was discarded and the phases re-run, with waits bounded
by a poll count as well as a clock.

That is a real lesson about wall-clock orchestration on a laptop, and it is the
same class of mistake as trusting `sleep` to mean elapsed time. It says nothing
about the collector, which kept its own accounting correctly throughout.

## Phase 4 — the four failure modes

Each was driven, not simulated. `AIROPS_DD_NOTIFY` stayed unset throughout, so
every alert below is in-app only: nothing was sent to anyone.

### B — disk critical, without filling a disk

The spool was moved onto `/run/user/1000`, the session tmpfs, which on this host
is **988 MiB**. That is a real filesystem with a real capacity: `statvfs` returns
genuinely low free space and the guard reads the same syscall it always does.
Nothing was injected and no filesystem was put at risk.

```
PHASE B/D free on /run/user/1000: 1035153408 bytes (987 MiB)
PHASE B/D monitor B threshold is 2 GiB = 2147483648 bytes
PHASE B/D below the alert threshold: YES
```

Held for **27 minutes**. Every probe in that window returned the same thing:

```
health=unhealthy | 987 MiB free (~9.0 days): collection PAUSED,
                   uploads continue; resumes above 2,048 MiB
```

| Signal | Value throughout |
|---|---|
| `airops_disk_free_bytes` | 1.035e9 — 47 points, none at or above the threshold |
| `airops_disk_pressure_critical` | **1** |
| `airops_health_status` | **3 (UNHEALTHY)** |
| `poll_attempts{outcome:skipped_disk}` | 2 per interval — counted, not dropped |
| tmpfs used | **20 K, unchanged for 27 minutes** |

That last row is the one that matters: **the collector wrote nothing while
paused.** The pause is a real refusal to collect, not a warning printed while the
writes continue.

The run summary named it separately from the other failures, which is the point
of giving it its own counter:

```
disk:         3 poll(s) SKIPPED -- free space critical, collection paused while uploads drained
failures:     disk_critical=3
```

**Monitor B: OK → Alert at 22:08:41Z.** 47 clean points across its 15-minute
window, `require_full_window` satisfied.

### D — collector unhealthy

D was not driven separately, and did not need to be: a paused collector *is* an
unhealthy collector, which is exactly why ADR-039 routed the paused state through
health rather than giving it a fifth monitor. `airops_health_status` sat at 3 for
the whole 27 minutes.

**Monitor D: OK → Alert at 22:07:51Z** — 50 seconds before B, because D's
`min(last_15m) >= 3` window filled first.

Worth stating what did *not* happen: the 10-second restart in phase 2 pushed
health to **2 (DEGRADED)** and D stayed OK. It alerts on 3, sustained. A
transient degradation and a real fault produced different outcomes on real data.

### A — collector stale

This fired before its scripted test, for a better reason than the test would have
given. See "The source rate-limited us" above: 64 HTTP 429s, successful polls to
zero, freshness climbing 137 → 435 → 615 s, health to 3, and

**Monitor A: OK → Warn at 01:24:22Z.**

Acquisition genuinely stopped and the monitoring said so. The scripted
stopped-service test follows below for completeness, but this is the evidence
that counts, because nobody arranged it.

<!--PHASE_C-->

<!--PHASE_A-->

## What is proved, and what is not

<!--CLAIMS-->
