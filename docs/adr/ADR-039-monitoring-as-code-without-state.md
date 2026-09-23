# ADR-039 — Monitoring definitions live in the repo and are applied by a script

**Status:** accepted · **Date:** 2026-09-23 · **Builds on:** ADR-035, ADR-038

## Context

ADR-035 put the instrumentation behind an OTLP boundary and left the dashboard
and monitors as JSON files in `infrastructure/datadog/`. They were *written* as
code and **applied by hand**, which meant the repository described a monitoring
setup nobody could prove existed.

Two things were also missing. There were three monitors where four failure
classes now exist — ADR-038 added a collector that can deliberately pause, and
nothing alerted on it. And there was no way to alert on health at all, because
health was a command that read the disk and never a number that left the
process.

## Decisions

### 1. A script, not the Terraform provider.

The repository already runs Terraform for object storage, so the Datadog
provider would fit the idiom. It would also bring a **second state file** for
five objects, and state is the part of Terraform that costs something to own:
somewhere to keep it, a locking story, and a drift that has to be reconciled
rather than simply overwritten.

`scripts/apply_datadog.py` is idempotent **without state**, by matching each
object on its name: update when it exists, create when it does not. Running it
twice is the same as running it once. If the Datadog surface grows past a
handful of objects, that trade flips and the provider wins.

It lives in `scripts/` because that is the same side of the boundary as
`docker-compose.yml`. It names the vendor, reads the vendor's credentials and
calls the vendor's API — all correct for operational tooling, and none of it
may sit where an application import could reach. A test asserts nothing under
`airops/` or `services/` so much as mentions it.

### 2. Health becomes a number: `airops_health_status`.

0 ok, 1 unknown, 2 degraded, 3 unhealthy — **the same ranks `airops health`
returns as an exit code, from the same function**. A monitor firing at 3 and a
command exiting 2 can never come to mean different things, because neither
computes the ranking itself.

The gauge is passed **the collector's own guard**, not a fresh one. A fresh
`DiskGuard` reads the same free space but has forgotten the hysteresis, so it
would report a merely-degraded disk while collection was actually paused — the
dashboard would show amber through the one event it exists to make visible.

It does not probe the object store. A metrics callback that made a network call
every export interval would turn the exporter into a client of someone else's
uptime, and the store already has signals in pending segments and oldest
pending age. It does not probe writability either: the collector asking about
itself is already writing to that directory.

### 3. Four monitors, mapped to four failure classes.

| | Monitor | Query | Fires after |
|---|---|---|---|
| A | collector stale | `min(last_5m) airops_source_freshness_seconds > 300` | ~10 min of silence |
| B | spool disk critical | `max(last_15m) airops_disk_free_bytes < 2 GiB` | a day before the pause |
| C | remote durability degraded | `min(last_15m) airops_spool_oldest_pending_seconds > 900` | 3 rotation windows |
| D | collector unhealthy | `min(last_15m) airops_health_status >= 3` | 15 min sustained |

**Aggregation direction is the difference between "sustained" and "touched
once".** Freshness, pending age and health all *rise* during a fault, so `min`
over the window means the condition held throughout — `max` would fire on a
single delayed export and then stay lit for the whole window after recovery.
Free disk only *falls*, because raw is never deleted to reclaim space, so `max`
below the threshold is already the most generous reading available.

Every monitor sets `require_full_window`. Without it a partially populated
window pages someone for a condition that has not been observed long enough to
be real.

**B pages before the collector pauses, not after.** The critical threshold is
the guard's *resume* threshold, so the alert arrives with roughly a day of
headroom. The paused state itself is covered by D, where it belongs: a
collector that has stopped taking data is an unhealthy collector, and routing
it through health avoids a fifth monitor that would say the same thing.

**Only A alerts on no data.** A collector reporting nothing is exactly what it
exists for. For the others, no data means nothing is pending or nothing is
wrong, and paging on that makes a healthy idle system indistinguishable from a
fault.

**Degraded never pages.** Conflating it with unhealthy is how an operator
learns to ignore the amber one.

### 4. No notification handle is committed.

Monitor messages carry `@AIROPS_NOTIFY`, substituted from `AIROPS_DD_NOTIFY` at
apply time. With nothing set, the block is **removed** rather than shipped: a
monitor notifying a handle nobody owns is an alert that fires into the void,
which is worse than one that is honestly in-app only, because it looks
configured.

## What the tests can and cannot check

They cannot query the backend. They can check the thing that actually goes
wrong: a monitor whose query names a metric the code no longer emits, and a
threshold tuned in the code and left stale in the alert. Both fail **silently**
— a monitor on a metric nobody emits never fires, and its green tick is
indistinguishable from a healthy system.

So the thresholds are asserted against the constants they were derived from:
the disk alert against `RESUME_BYTES`, the pending-age alert against
`MAX_SEGMENT_SECONDS`, and the health alert against `Status.UNHEALTHY.rank`.
Eight mutations were injected and all eight were caught.

## Rejected

**The Terraform Datadog provider.** See above — state for five objects.

**A fifth monitor for the disk-pressure gauge.** D already covers it, and two
alerts for one condition is how a list of four becomes a list nobody reads.

**Alerting on upload failure counts.** A stalled uploader that stops trying
produces no failures at all: a flat counter looks identical to a healthy idle
one, while age rises without bound. C alerts on age.

**A second dashboard.** One screen was the requirement. Two is how a team ends
up with six, none of which anyone trusts.

**Traces and logs.** §48 mentions traces on the read API. The durability path
needed metrics, and adding a signal nobody reads is cost without a reader.

## Consequences

- One new instrument, `airops_health_status`, and three new dashboard widgets.
- `scripts/apply_datadog.py`, with `--dry-run` that needs no credentials.
- Two new variable **names** in `.env.example`: `DD_APP_KEY` and
  `AIROPS_DD_NOTIFY`. No values.
- `collector_health(..., probe_write=False)` for the metrics path.

## What applying it revealed

Two defects survived the local tests and were caught only by querying the real
account. Both would have rendered an **empty panel**, and an empty panel reads as
"nothing happened" rather than "this never worked" — the same silent-failure
class the tests were written for, in a form the tests could not see.

**The latency widget asked for a percentile.** `p95:` on an OTLP histogram
returns `missing_aggregation` until percentile aggregations are enabled per
metric in the backend, which is a separate, billed setting. `avg:` and `max:`
work by default. `test_no_widget_asks_for_a_percentile` now rejects the class.

**A healthy collector exported `1`, not `0`.** The metrics path does not probe
the object store, so that check was permanently `UNKNOWN` and the worst-check
rule pinned the gauge at rank 1 forever — the dashboard's green state was
unreachable. A structurally permanent `UNKNOWN` carries no information; what it
does is teach the reader to ignore the number. Fixed by excluding the remote
check from the metrics path, which hides nothing: the store already reaches the
gauge through pending segments and oldest pending age.

The lesson is narrower than "test more". A repository test can check that a
query names a metric the code emits; it cannot know which aggregators the
backend will accept for that metric's type. That gap closes by applying the
definitions and reading the result, which is now part of the milestone rather
than left for an incident.

## Limitations

- **Only monitor A has ever evaluated.** `require_full_window` makes a monitor
  wait for its whole window to hold data, and the collector runs here in bursts
  of a few minutes. B, C and D sit at No Data, which none of them alerts on.
  Correct for a supervised service; untested against real data.
- **A alerts on no data, so it fires when the collector is off.** By design — a
  collector reporting nothing is what it exists for — but on a laptop that is
  roughly 15 minutes after every session. A downtime is the remedy until the
  collector runs as a service.
- **No alert reaches a person.** `AIROPS_DD_NOTIFY` is unset, so the monitors
  are in-app only.
- **Upload latency needs sustained volume.** A single-sample distribution in a
  shutdown flush does not materialise in the backend; twelve samples across four
  export windows do. Traced with a local sink: the histogram was on the wire, so
  the app side is correct.
- **Thresholds are reasoned, not tuned against incident history.** There have
  been no incidents to tune against. The windows are deliberately generous.
- **Idempotent by name.** Rename a monitor in the JSON and the apply script
  creates a second one rather than renaming the first. For five objects, a
  manual delete is cheaper than the machinery to avoid it.
