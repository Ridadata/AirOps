# ADR-037 — Uploads run beside the poll loop, in a thread, with bounded retry

**Status:** accepted · **Date:** 2026-09-22 · **Builds on:** ADR-034, ADR-036

## Context

ADR-034 built the spool and uploader; ADR-036 pointed them at a real R2 bucket.
Both worked, and between them sat a person: `Uploader.run_once()` existed and
**no application code called it**. Segments reached `sealed/` and waited.

That is not a small gap. "Durable" meant "durable if somebody remembers", and
the window between sealing and uploading was unbounded.

## Decision

**A background thread drains sealed segments while the collector polls.**

Not inline in the poll loop: uploading between polls would put network latency
on the path between two observations, and a slow store would start costing data
— the one thing the collector must not trade away.

Not a separate process, queue or scheduler either. The spool is already the
handoff and it is already crash-safe. A queue here would be a second durable
store in front of a durable store.

**No lock is taken, and none is needed.** Sealed segments are immutable; the
only state the loop touches that anyone else does is the checkpoint, which
nothing else writes. A seal in flight has no `.ok` marker yet and is simply not
picked up — the same rule that already stopped the pipeline reading an open
segment.

## Retry

Bounded exponential backoff with **full jitter**: a uniform draw from
`[0, ceiling]` rather than a curve plus a wobble, because a deterministic
schedule means every retry after a shared outage lands at the same instant. Base
5 s, ceiling 300 s.

**The bound matters more than the exponent.** Unbounded, a store that was
briefly unreachable gets retried an hour after it came back while the local disk
fills.

A healthy loop computes a delay of exactly zero, so the common path pays nothing
for machinery that exists for failure.

**One failing segment does not block the others.** A cycle tries everything
pending; stopping at the first failure would let a single poisoned segment hold
up the whole backlog, growing for a reason invisible in the counters.

## What the loop must never do, and how that is held

| Invariant | Mechanism |
|---|---|
| Never upload an open segment | `is_sealed` requires the `.ok` marker AND a matching size |
| Never delete before confirmation | deletion needs a checkpoint record AND the grace period |
| Never lose data to an outage | a failed upload leaves the segment pending and on disk |
| Never upload twice | the object key is derived from the segment's own filename |
| Never die silently | `run()` catches everything; an escaped exception would kill the thread and leave the collector spooling into a backlog nobody drains |

Each has a test that drives the failure rather than asserting the happy path.

## A defect the first real run exposed

The shutdown drain looped with **no delay between cycles**. `run()` backed off
correctly; `drain()` did not, and against an unreachable store it spun as fast
as the CPU allowed — a measured 60-second outage recorded **1,698 retries** for
two segments.

Fixed by applying the same backoff inside `drain`, capped by the remaining
deadline so shutdown still finishes on time. Re-measured under an identical
outage: **16 retries**. Data was intact in both cases; the defect was waste and
noise, not loss, but a retry counter two orders of magnitude out would have made
the metric useless for spotting a real problem.

## Consequences

- `collect-live` uploads by default when a bucket is configured, and says so on
  startup. With no bucket it spools locally and **states that plainly** rather
  than silently doing less than the operator expects.
- `--no-upload` exists for a deliberately local run.
- Shutdown is bounded: the loop stops, drains for `--drain-timeout` seconds, and
  reports anything still pending. A backlog at exit is not an error — the data
  is safe and the next run will take it — but the operator is told.
- One new metric, `airops_upload_retries_total`. Distinct from
  `upload_failures_total`: retries rising with pending flat is a slow store,
  both rising is one that is down.

## Rejected

**A queue, broker or scheduler.** The spool is the queue, it is crash-safe, and
it survives restarts. Anything else would be a second durable store in front of
a durable store.

**Uploading inline between polls.** Trades observations for simplicity, and
observations are the thing that cannot be re-fetched.

**Unbounded retry.** See above.

**Deleting on upload success rather than on checkpoint.** The ordering exists
precisely so a crash between PUT and checkpoint costs a re-upload rather than
data.

## Limitations

- **Durability still lags by up to one rotation window.** A segment is eligible
  only once sealed, so the newest observations live on local disk alone until
  then. §22.3 already stated that bound; this removes the wait *after* sealing,
  not before it. *(ADR-038 cut the window from 15 minutes to 5 on measured
  evidence.)*
- **One process, no supervisor.** If the collector is not running, nothing
  uploads. *(Closed by ADR-038: a systemd unit, `--duration 0`, and a graceful
  stop on SIGTERM.)*
- **The backlog is unbounded by design.** Segments accumulate until the disk
  fills, which §22.2 requires, but a long outage eventually becomes a disk
  problem and only the `disk_free_bytes` alert is watching. *(Closed by ADR-038:
  the collector pauses collecting at 1 GiB and says so, rather than writing
  until the filesystem refuses.)*
