# Continuous live durability — measured

ADR-037. The last manual step between a sealed local segment and remote storage
is gone. Everything below was run against the live OpenSky feed and the real R2
bucket.

## Lifecycle, before and after

**Before.** `collect()` polled, framed, fsynced, rotated and sealed — and
stopped. `Uploader.run_once()` existed and **no application code ever called
it**. Segments reached `sealed/` and waited for a person.

```
poll → frame → fsync → rotate → seal → [ a human runs the uploader ]  → R2
```

**After.** An upload loop runs in a background thread beside the poll loop,
draining sealed segments while collection continues.

```
poll → frame → fsync → rotate → seal ─┐
                                      ├─ UploadLoop ─ PUT → verify → checkpoint → grace → delete
                          (spool = handoff)
```

**Why a thread rather than inline in the poll loop.** Uploading between polls
would put network latency on the path between two observations, and a slow store
would start costing data — the one thing the collector must not trade away. The
spool is already crash-safe and sealed segments are immutable, so the only state
the loop touches that anyone else does is the checkpoint, which nothing else
writes. No lock is taken and none is needed; a seal in flight has no `.ok`
marker yet and is simply not picked up.

## Uploads happen during collection, not at the end

A 100-second run rotating every 20 s:

| When | Segment | Size | |
|---|---|---|---|
| t+27.3 s | `seg-000000-52196597` | 26,710 B | **during collection** |
| t+53.4 s | `seg-000001-8cee8c2b` | 39,885 B | **during collection** |
| t+75.1 s | `seg-000002-79c47a31` | 26,815 B | **during collection** |
| t+101.6 s | `seg-000003-5c7b32c3` | 41,494 B | at shutdown (final seal) |

10 polls, 10 successes, 1,036 state vectors, 21 cycles, **0 retries, 0 pending
after drain**. Three of four segments were off the host before collection had
finished.

## Outage, restart, reconciliation

The store was made unreachable for the whole of a 60-second collection, then
restored.

| Phase | Result |
|---|---|
| **1.** Collect with the store down | 6/6 polls, 619 states, **2 segments sealed** |
| | uploaded: **0** · checkpoint records: **0** |
| | every segment still on disk: **yes** |
| **2.** Restart with the store reachable | pending at restart: **2** → uploaded: **2** → pending: **0** |
| **3.** Verify remotely | both byte-identical, 3 frames each, **CRC valid** |
| **4.** Third run | pending 0, uploaded **0** |

Nothing was lost, nothing was deleted while unconfirmed, and nothing was
uploaded twice. Backpressure behaved as §22.2 requires: segments accumulated and
raw was never deleted to reclaim space.

## A defect this run exposed

Phase 1 recorded **1,698 retries in 60 seconds** for two segments — roughly 28
per second. That is not retrying, it is hammering.

The cause was `drain()`, which looped with no delay between cycles. The
`run()` loop backed off correctly; the shutdown path did not, and against an
unreachable store it spun as fast as the CPU allowed.

Fixed by applying the same bounded backoff inside `drain`, capped by the
remaining deadline so shutdown still finishes on time. Re-measured under an
identical 60-second outage:

| | Before | After |
|---|---|---|
| Retries | **1,698** | **16** |
| Cycles | — | 22 |
| Data intact | yes | yes |

`test_drain_does_not_busy_loop_against_a_failing_store` pins it.

## Backoff

Bounded exponential with **full jitter** — a uniform draw from `[0, ceiling]`
rather than a fixed curve plus a wobble, so retries after a shared outage do not
all land on the same instant. Base 5 s, ceiling 300 s. A healthy loop computes a
delay of exactly zero, so the common path pays nothing for machinery that exists
for failure.

## Metrics, measured on a clean 70-second run

| Metric | Value |
|---|---|
| `airops_poll_attempts_total{outcome=success}` | 7 |
| `airops_observations_ingested_total` | 637 |
| `airops_acquisition_gap_seconds_total` | 14.0 |
| `airops_source_freshness_seconds` | 20.2 |
| `airops_spool_bytes_written_total` | 83,209 |
| `airops_spool_segments_sealed_total` | 3 |
| `airops_upload_attempts_total{outcome=success}` | 3 |
| `airops_upload_bytes_total` | 83,209 |
| `airops_upload_duration_seconds` | sum 3.35 s over 3 |
| **`airops_spool_pending_segments`** | **0** |
| **`airops_checkpoint_lag_segments`** | **0** |

`airops_upload_retries_total` is absent from that list because there were no
retries, and a counter with no increments emits nothing. Pending and checkpoint
lag returning to **zero** is what healthy looks like: everything sealed is
off the host.

---

# Can the live path be called continuously durable?

**Yes, with the scope stated.** Sealed segments reach off-site storage without
human involvement; an outage produces a backlog rather than loss; a restart
reconciles from the checkpoint; and re-uploads are idempotent. Every one of
those is measured above rather than argued.

**What that does not mean:**

- **Not production HA.** One bucket, one region, one account, no failover. R2
  replicates internally; this project has measured none of it.
- **Durability lags by up to one rotation window.** A segment is only eligible
  once sealed, so the newest observations live on local disk alone until then.
  §22.3 already states this bound; the upload loop does not change it, it only
  removes the wait *after* sealing. **Since ADR-038 the window is 5 minutes, not
  15** — see `live_service_resilience.md` for the measurement behind that.
- **One process.** If the collector is not running, nothing uploads. There is no
  supervisor, no restart policy, no service unit. **Closed by ADR-038.**
- **The backlog has no upper bound.** Segments accumulate until the disk fills,
  which is correct per §22.2 but means a long outage eventually becomes a disk
  problem. **ADR-038 bounds what that costs**: collection pauses at 1 GiB free
  and the pause is counted, rather than the spool writing until the filesystem
  refuses.
- **Cost is still unmeasured.** 0.08 MiB of a 10 GiB free tier, no billing
  period completed.
- **CI still verifies only the emulator.** The R2 suite skips without
  credentials.

**G6 remains partial** for the same three reasons as before: the bucket is not
Terraform-managed, no destroy has been exercised, and no cost has been measured.
Continuous durability was never what G6 asked for — it asked for IaC.
