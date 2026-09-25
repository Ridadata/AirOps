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

### C — remote durability degraded

A **45-minute R2 outage**, created by pointing the uploader at a closed port on
loopback. ECONNREFUSED is immediate, so the backlog grew at the speed of the
writer rather than of a network timeout. Collection continued throughout — only
uploading was broken, which is the property ADR-037 exists to guarantee.

| | |
|---|---|
| Outage began | 22:33:42Z |
| **Backlog maximum** | **8 pending segments** (9 at the moment of restore) |
| **Oldest pending age maximum** | **2,484 s — 41 minutes** |
| Confirmed uploads during the outage | **0** — frozen at 20 for the whole 45 minutes |
| Segments deleted while unconfirmed | **0** — all 28 sealed files still on disk |
| **R2 restored** | **23:19:07Z** |
| **Drain duration** | **93 seconds** for a 9-segment backlog |
| After the drain | pending 0, sealed 29, confirmed 29 |

The drain, cycle by cycle:

```
t+0s   pending=9  oldest=2564s  confirmed=20
t+31s  pending=5  oldest=1345s  confirmed=24
t+62s  pending=1  oldest=151s   confirmed=28
t+93s  pending=0  oldest=0s     confirmed=29
```

**Monitor C produced a graded escalation**, which is what the thresholds were
written for:

```
No Data  →  OK    22:55:10Z   the first segment went pending, so the metric existed
OK       →  Warn  23:05:11Z   min over the window passed 600 s
Warn     →  Alert 23:10:32Z   min over the window passed 900 s
```

Warn came first because C's 15-minute window still held readings below 900 s
(749 s, 873 s). It escalated only once **every** point in the window exceeded the
critical threshold — the anti-transient rule, visible in the timing.

**Monitor D went to Warn at 23:05:57Z** and no further. The backlog pushed health
to DEGRADED (rank 2) because `oldest_pending_age` passed three rotation windows;
it never reached UNHEALTHY, because an unreachable store does not put data at
risk while the disk has room. Degraded warned, unhealthy would have paged, and
the distinction held on real data.

### Zero loss, zero duplication — verified in the bucket

Checked after the drain, and again after the run was frozen:

| | After the drain | Frozen |
|---|---|---|
| Objects verified in real R2 | **30 / 30** | **34 / 34** |
| Frames read back | 757 | **774** |
| Bytes read back | 4,609,478 | **4,692,107** |
| Distinct keys / segments | 30 / 30 | 34 / 34 |
| Sealed but unconfirmed | **0** | **0** |
| Frames failing CRC | **0** | **0** |
| Trailing bytes past the last valid frame | **0** | **0** |

A 41-minute outage with an eight-segment backlog cost nothing.

### A — the scripted stale-service test

The service was stopped with `systemctl stop` — SIGTERM, the graceful path — and
left stopped for twenty minutes.

| | |
|---|---|
| Stop duration | **3 seconds** |
| systemd verdict | `Result=success`, `ExecMainStatus=0`, `inactive/dead` |
| Before | sealed 29, **open 1**, confirmed 29 |
| After | sealed 30, **open 0**, confirmed 30 |
| Open segments abandoned | **0** |

The whole graceful path is in the journal:

```
signal 15: finishing the current poll, sealing and draining
Stopping airops-collector.service...
upload:       10 segment(s), 2,163,613 bytes, 0 retries
polls:        11/11
completeness: 100.0%
```

**Health, asked of a collector that was gone:**

```
status: UNHEALTHY                                    exit=2
  polling             unhealthy  polling has stopped; newest observation 1,255s ago
  spool               ok         spool is present and writable
  disk                ok         942.5 GiB free
  pending_segments    ok         0 sealed segment(s) awaiting upload
  checkpoint_lag      ok         30 sealed, 30 confirmed
  oldest_pending_age  ok         nothing is waiting
```

That is the point of reading from disk: the collector did not exist, and the
report is still specific about why — polling stopped, everything else is fine,
nothing is at risk.

**Monitor A triggered at 23:38:08Z** on no-data, about 15 minutes after the stop,
matching `no_data_timeframe: 15`. The watcher recorded `OK → No Data` at
23:39:09Z on its next poll.

### Monitor clear times

| Monitor | Fired | Cleared |
|---|---|---|
| A collector stale | Warn 01:24:22Z (real 429s), then **No Data 23:38:08Z** (scripted stop) | **OK 22:25:40Z** |
| B spool disk critical | **Alert 22:08:41Z** | **OK 22:25:40Z** |
| C remote durability | Warn 23:05:11Z → **Alert 23:10:32Z** | **did not clear — see below** |
| D collector unhealthy | **Alert 22:07:51Z**, later Warn 23:05:57Z | **OK 22:26:26Z** |

**C did not clear, and that is worth stating rather than glossing.** The drain
emptied the backlog, so `airops_spool_oldest_pending_seconds` stopped being
emitted — absence, not zero, exactly as designed. A monitor with no data cannot
evaluate its way back to OK, so C stayed in Alert. `notify_no_data: false` means
it notified nobody, but the state is sticky.

That is a real limitation of alerting on a metric that only exists while
something is wrong: **the alert fires correctly and clears only when the
condition returns and then resolves.** B and D use continuously-emitted gauges
and cleared on their own within a minute of the condition ending.

The same thing shows in the states left behind once the run was frozen:

| Monitor | State after freezing | Why |
|---|---|---|
| A collector stale | No Data | its metric stops with the collector; the downtime suppresses the notification |
| B spool disk critical | OK | last evaluated state, and `notify_no_data: false` |
| C remote durability | **Alert, latched** | nothing pending, so no metric to evaluate back to OK |
| D collector unhealthy | **Warn, latched** | health stops being emitted with the collector |

**A downtime suppresses notification, not state.** Switching a monitored service
off leaves its monitors showing whatever they last concluded, and for a
condition-only metric that can be an alert nobody can clear. Worth knowing before
reading a dashboard the morning after.

## Freezing the run

The collector was stopped gracefully and the unit **disabled**, so a new session
cannot start it. A Datadog downtime covers `service:airops-collector` while it is
intentionally off, because monitor A alerts on no-data by design and a switched-off
laptop is not an incident.

### Final state

| | |
|---|---|
| Unit | `disabled`, `inactive` |
| Spool | **34 sealed, 0 open, 34 confirmed** |
| Verified in R2 | **34 / 34**, 774 frames, 0 CRC failures |
| Graceful stop | 11 s, `Result=success`, `ExecMainStatus=0` |

### Three more things the closing revealed

**An enabled unit really does come back.** The WSL user session recycled several
times unprompted, and each new session started the unit from
`WantedBy=default.target`. Unplanned, and the only evidence in this run that
`enable` works.

**SIGTERM is unhandled for the first fraction of a second.** One stop landed
350 ms after a start and killed the process outright: `ExecMainStatus=15`, no
seal, an open segment left behind. The handler is installed early in
`collect-live`, but argparse, `env.load()` and `export.configure()` run first.
The cost is a recovery, not data — proven immediately afterwards:

```
recovered:    14,833 bytes kept, 0 discarded from a torn segment
```

The segment abandoned 350 ms into that process's life came back whole.

**A stop that looks graceful may not be.** `stop took 0s` with
`ExecMainStatus=15` is the signature; a real graceful stop took 3 s and 11 s in
the two cases where the handler was installed, and exited 0. Anyone reading
`systemctl stop` as proof of a clean shutdown should check the exit status.

## What is proved, and what is not

| Claim | Status |
|---|---|
| Runs under real systemd on Linux | **proved** — systemd 255 as PID 1, unit enabled and active, 65-minute soak |
| Automatic restart after SIGKILL | **proved** — 10 s downtime, `RestartSec=10`, `Result=success` |
| Crash recovery loses nothing | **proved** — twice, including 14,833 bytes recovered with 0 discarded |
| Graceful stop seals and drains | **proved** — 3 s and 11 s, exit 0, no open segment left |
| spool → upload → R2, autonomous | **proved** — 34/34 objects verified in the real bucket |
| Zero loss / zero duplication under outage | **proved** — 41-minute outage, 8-segment backlog, drained in 93 s |
| Disk policy pauses and says so | **proved** — 27 minutes paused, 0 bytes written, counted not dropped |
| Health works on a dead collector | **proved** — UNHEALTHY, exit 2, named the cause |
| Health timer reports severity | **proved** — exit 2 leaves the unit failed and listed |
| All four monitors evaluate on real data | **proved** — every one fired; B, D and A also cleared |
| Alerts reach a person | **no** — `AIROPS_DD_NOTIFY` unset throughout, deliberately |
| Monitor C can clear itself | **no** — its metric vanishes when the condition ends |
| System unit hardening executed | **no** — `User=`, `ProtectSystem=strict`, `/etc` env file need root |
| Production HA | **not claimed** — one process, one bucket, one region |
| G6 (IaC over the real bucket) | **still partial** — not Terraform-managed, no destroy, no cost measured |

### Remaining limitations

- **The live path has a source ceiling.** Anonymous OpenSky rate-limited after
  roughly 370 polls. Sustained 10-second collection needs FR-01 (OAuth).
- **The acquisition gap is 24.6% and mostly the source's.** Completeness was
  98.6%; the two numbers measure different things and both belong in any claim
  about coverage.
- **Upload latency is invisible at low volume.** A single-sample distribution in a
  shutdown flush does not materialise in the backend.
- **journald carries almost nothing.** Three lines in 65 minutes. With telemetry
  off, a supervised collector is silent.
- **The orchestration, not the collector, was the fragile part.** A 20-hour host
  suspension expired every wall-clock deadline at once and collapsed three
  phases into seconds.

