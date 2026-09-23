# Observability — what is measured, and what the numbers mean

ADR-035. Metric names come from `project_description` §48, which specified them
before any of this existed; four names are added for the spool, which §48
predates.

## Architecture

```
application code  ──▶  OpenTelemetry API  ──▶  OTLP/HTTP  ──▶  [ agent ]  ──▶  backend
   (names a vendor:        (airops/obs/          (airops/obs/     docker-      Datadog,
    never)                  metrics.py)           export.py)      compose      US5
```

**The application speaks OTLP and stops.** `airops/obs/metrics.py` defines
instruments against the OpenTelemetry API — no SDK, no exporter, no vendor.
`airops/obs/export.py` is the only module that knows measurements leave the
process, and even it names no backend: it reads an endpoint from the
environment. What consumes that endpoint is a compose service.

A test enforces this rather than trusting it:
`test_no_vendor_name_appears_in_application_code` greps every Python file under
`airops/` and `services/` for the vendor's name and fails on a hit. Swapping
Datadog for an OpenTelemetry Collector, a Prometheus bridge, or nothing at all
requires no Python change.

**Off by default.** With `OTEL_EXPORTER_OTLP_ENDPOINT` unset, `configure()`
installs nothing and every instrument is a no-op. A laptop run and CI make no
network calls and need no configuration to understand.

**No credential reaches Python.** The API key belongs to the agent container,
injected from the environment. `test_no_secret_is_read_by_application_code`
asserts no source file mentions one, so none can be logged.

## Metrics

| Metric | Type | Source |
|---|---|---|
| `airops_poll_attempts_total{outcome}` | counter | §48.1 |
| `airops_poll_duration_seconds` | histogram | §48.1 |
| `airops_observations_ingested_total` | counter | §48.2 |
| `airops_acquisition_gap_seconds_total` | counter | §48.2, §22.3 |
| `airops_source_freshness_seconds` | gauge | §48.2 |
| `airops_quarantined_records_total{reason}` | counter | §48.2 |
| `airops_spool_open_segment_bytes` | gauge | §48.1 |
| `airops_spool_sealed_segments` | gauge | §48.1 |
| `airops_spool_bytes_written_total` | counter | new |
| `airops_spool_segments_sealed_total` | counter | new |
| `airops_spool_pending_segments` | gauge | new |
| `airops_spool_oldest_pending_seconds` | gauge | new |
| `airops_checkpoint_lag_segments` | gauge | new |
| `airops_spool_recovery_truncations_total` | counter | new |
| `airops_spool_bytes_discarded_total` | counter | new |
| `airops_spool_crc_failures_total` | counter | new |
| `airops_upload_attempts_total{outcome}` | counter | §48.1 |
| `airops_upload_failures_total{reason}` | counter | §48.1 |
| `airops_upload_duration_seconds` | histogram | §48.1 |
| `airops_upload_bytes_total` | counter | new |
| `airops_disk_free_bytes` | gauge | §48.1 |
| `airops_disk_pressure_critical` | gauge | new (ADR-038) |
| `airops_upload_retries_total` | counter | new (ADR-037) |
| `airops_health_status` | gauge | new (ADR-039) |

**Gauges read the filesystem at collection time**, not a counter in memory. A
restarted collector therefore reports the truth on its first export instead of
starting from zero and lying until it catches up.

**A gauge that cannot measure emits nothing, not zero.** The project's central
rule applied to telemetry: "no backlog" and "the spool directory is missing" are
different facts, and a dashboard rendering both as 0 cannot tell an idle system
from a broken one.

## Acquisition gap — the one with real logic

The gap is the time between one durably spooled observation and the next, minus
the spacing we would have seen anyway.

**The tolerance is `max(poll interval, source cadence)`**, and the second term
is not decoration. Measuring against the poll interval alone over-reports: the
first real run polled every 7 s against a source that publishes every ~10 s, saw
consecutive timestamps 10 s apart, and booked 3 s of "gap" on every single poll.
A perfectly healthy run accumulated missing data that never went missing.
Measured before the fix: **6.0 s** of phantom gap across 4 clean polls. After:
**3.0 s**, and that residual is real.

**Downtime counts.** The clock is seeded from the newest record already in the
spool, so a collector that was off for an hour reports an hour-long gap on its
next success. The data has the same hole whether the feed was down or nobody was
listening, and a metric that only counted the former would flatter the operator
at the data's expense.

**A cold start is not a gap.** An empty spool has no previous observation to
measure a distance from. The first success seeds the clock and adds nothing.

**Expect a small non-zero baseline.** OpenSky's cadence jitters around 10 s, so
spacings of 12–14 s occur normally and each books a few seconds. That is not
noise to be tuned away — those seconds genuinely produced no observation. Read
the metric as *accumulating slowly is normal; a step change is an outage.*

## Verified on a real run

A 22-second collection against the live feed, with an in-memory reader standing
in for the exporter:

| Metric | Value |
|---|---|
| `airops_poll_attempts_total{outcome=success}` | 4 |
| `airops_observations_ingested_total` | 303 |
| `airops_acquisition_gap_seconds_total` | 3.0 |
| `airops_source_freshness_seconds` | 22.4 |
| `airops_spool_bytes_written_total` | 41,031 |
| `airops_spool_sealed_segments` | 1 |
| `airops_spool_pending_segments` | 1 |
| `airops_checkpoint_lag_segments` | 1 |
| `airops_disk_free_bytes` | 17,544,212,480 |
| `airops_poll_duration_seconds` | sum 2.76 s over 4 |

## Alerts — four, deliberately

ADR-039. §48.4 pre-registered both the list and the reason for its length:
*"Alert fatigue is the failure mode that kills single-operator systems, and the
alert list is deliberately shorter than the metric list."* Four failure classes,
four monitors, and nothing fires on a transient.

| | Monitor | Condition | Fires after | Why it pages |
|---|---|---|---|---|
| **A** | collector stale | freshness > 5 min, sustained 5 min | ~10 min | A live observation not captured is gone for good |
| **B** | spool disk critical | free < 2 GiB | a day before the pause | Raw is never deleted to reclaim space, so this cannot self-resolve |
| **C** | remote durability degraded | oldest pending > 15 min | 3 rotation windows | Data is safe locally; off-host durability has stopped |
| **D** | collector unhealthy | `airops_health_status` >= 3, sustained 15 min | 15 min | The catch-all, including a collector that has PAUSED itself |

### Why each is shaped the way it is

**Aggregation direction is the difference between "sustained" and "touched
once".** Freshness, pending age and health all *rise* during a fault, so `min`
over the window means the condition held throughout; `max` would fire on a
single delayed export and then stay lit for the whole window after recovery.
Free disk only *falls* — raw is never deleted to reclaim space — so `max` below
the threshold is already the most generous reading in the window.

Every monitor sets `require_full_window`. A partially populated window can
otherwise page someone for a condition nobody has observed long enough to
believe.

**B pages BEFORE the collector pauses.** Its critical threshold is the guard's
*resume* threshold (2 GiB), so the alert arrives with roughly a day of headroom
above the 1 GiB pause. The paused state is covered by **D**, where it belongs: a
collector that has stopped taking data is an unhealthy collector, and routing it
through health avoids a fifth monitor saying the same thing twice.

**C alerts on AGE, not a failure count**, because a stalled uploader that stops
trying produces no failures at all: a flat counter looks identical to a healthy
idle one, while age rises without bound.

**Only A alerts on no data.** A collector reporting nothing is exactly what it
exists for. Elsewhere no data means nothing is pending or nothing is wrong, and
paging on that makes a healthy idle system indistinguishable from a fault.

**Degraded never pages.** `airops_health_status` is 2 for degraded and 3 for
unhealthy, and only 3 alerts. Degraded means the system is still collecting and
something needs attention; conflating the two is how an operator learns to
ignore the amber one.

§48.4's fourth original alert — credit exhaustion — is still **absent, not
approximated**. It needs OAuth credit accounting that does not exist (FR-01 is
partial), and a monitor on a metric nobody emits would be worse than none.

## Applying the definitions

```bash
python scripts/apply_datadog.py --dry-run      # no credentials needed
DD_API_KEY=... DD_APP_KEY=... AIROPS_DD_NOTIFY=@you python scripts/apply_datadog.py
```

**Applied.** One dashboard and four monitors now exist in the account:

| Object | Id |
|---|---|
| dashboard `AirOps Live Pipeline Health` | `6bt-x97-vz3` |
| A: collector stale | `22678508` |
| B: spool disk critical | `22678509` |
| C: remote durability degraded | `22678510` |
| D: collector unhealthy | `22678511` |

Idempotency is measured, not asserted: the second run reported `updated` against
those same five ids rather than creating duplicates.

Idempotent **without state**: every object is matched by name, updated when it
exists and created when it does not. The Terraform provider was rejected for
five objects — it would bring a second state file, and state is the part of
Terraform that costs something to own (ADR-039).

The script lives in `scripts/`, the same side of the boundary as
`docker-compose.yml`. It names the vendor, reads its credentials and calls its
API; a test asserts that nothing under `airops/` or `services/` mentions it.

**No notification handle is committed.** Messages carry `@AIROPS_NOTIFY`,
substituted from `AIROPS_DD_NOTIFY`. With nothing set the block is *removed*
rather than shipped — a monitor notifying a handle nobody owns is an alert that
fires into the void, which is worse than one honestly in-app only, because it
looks configured.

## What the tests hold

`tests/unit/test_datadog_assets.py` cannot query the backend. It checks what
actually goes wrong, both of which fail **silently**:

- **A monitor or widget naming a metric the code no longer emits.** It never
  fires, and its green tick is indistinguishable from a healthy system.
- **A threshold tuned in the code and left stale in the alert.** The disk
  threshold is asserted against `RESUME_BYTES`, pending age against
  `MAX_SEGMENT_SECONDS`, and health against `Status.UNHEALTHY.rank`.

Plus the alert discipline itself: four monitors, every one with a window of at
least five minutes and `require_full_window`, the right aggregation direction
for each signal, `notify_no_data` on A alone, and no committed handle.

Eight mutations injected, eight caught:

| Mutation | Caught by |
|---|---|
| a monitored metric renamed | `test_every_monitor_queries_a_metric_that_is_emitted` |
| the health metric renamed | same |
| disk alert moved below the pause threshold | `test_the_disk_threshold_pages_before_collection_pauses` |
| stale alert set to fire on one spike | `test_the_rising_signals_use_min_and_the_falling_one_uses_max` |
| alert allowed to fire on a partial window | `test_no_monitor_fires_on_a_transient_failure` |
| degraded starts paging | `test_degraded_does_not_page` |
| a real handle committed | `test_no_notification_handle_is_committed` |
| a dead collector stops alerting | `test_only_the_acquisition_monitor_alerts_on_no_data` |

## Measured — what actually reaches the agent

Three hops, and only two of them are proved here.

**Hop 1, application to OTLP.** A local sink captured the real export through
`airops/obs/export.py`: **one payload, 2,474 bytes, 11 `airops_*` metric
names**, carrying `service.name` and `deployment.environment`. Every metric the
four monitors query was on the wire, including `airops_health_status`.

**Hop 2, OTLP to agent.** That exact payload replayed at the agent's receiver:
**HTTP 200**, 2,474 bytes accepted. `agent status` reports `OTLP — Status:
Enabled, Collector status: Running`.

**Hop 3, agent to account: PROVED.** With an Application Key in place, the
backend was queried directly. **18 `airops_*` metrics active** in the account
after a 200-second live run (20/20 polls, 3,845 state vectors), and every
watched metric returned real points:

| Metric | Points | Last value |
|---|---|---|
| `airops_health_status` | 11 | 0.0 |
| `airops_source_freshness_seconds` | 11 | 24.6 |
| `airops_disk_free_bytes` | 11 | 19,643,174,912 |
| `airops_poll_duration_seconds` | 9 | 0.459 |
| `airops_spool_pending_segments` | 11 | 0.0 |
| `airops_checkpoint_lag_segments` | 11 | 0.0 |
| `airops_disk_pressure_critical` | 11 | 0.0 |

Four counters returned nothing — `airops_upload_retries_total`,
`airops_spool_recovery_truncations_total`, `airops_spool_crc_failures_total` —
because **they were never incremented**, and a counter with no increments emits
nothing. That is the absence-is-not-zero rule reaching all the way to the
backend: an empty series means "this never happened", which a zero would have
misrepresented as "measured, and it was none".

### Two defects only a real account could reveal

Both would have rendered an empty panel, and an empty panel reads as "nothing
happened" rather than "this never worked".

**1. The latency widget asked for a percentile.** It shipped as
`p95:airops_upload_duration_seconds`. OTLP histograms *do* arrive as Datadog
`distribution` metrics — confirmed from the metric metadata — but `p95:` on one
returns `configuration error :: type: missing_aggregation`, because percentile
aggregations must be enabled per metric in the backend and are billed
separately. `avg:` and `max:` work by default and were measured returning real
values. `test_no_widget_asks_for_a_percentile` now rejects the whole class.

**2. A healthy collector exported `1`, not `0`.** The metrics path does not
probe the object store, so that check was permanently `UNKNOWN`, and the
worst-check rule pinned the exported gauge at rank 1 forever. The dashboard's
green state was unreachable. Fixed by excluding the remote check from the
metrics path — nothing is hidden, because the store already reaches the gauge
through pending segments and oldest pending age — and verified in the account:
`avg:airops_health_status` now reads **0.0** across every point.

### Why upload latency can look empty anyway

`airops_upload_duration_seconds` did not reach the account on short runs even
with a valid aggregator, while `airops_upload_attempts_total` recorded at the
same instant did. Traced rather than guessed: a local sink captured the
collector's real payloads and the histogram **was** on the wire, in the final
shutdown flush.

The difference is sample volume. Twelve samples across four export windows
produced four queryable points (avg 1.5, 2.125, 2.75, 3.25) and the metric
entered the catalogue; one sample in one window never materialised. So the
widget is correct for a **running service**, which uploads a segment every five
minutes, and looks empty on a sixty-second laptop run. Worth knowing before
reading it as a fault.

### The disk-pressure policy fired, unplanned

During this milestone the host's free space fell below the critical threshold on
its own, and ADR-038's policy ran for real on a live R2 run:

```
upload:       1 segment(s), 133,413 bytes, 0 retries
polls:        4/4
states:       1,021
completeness: 100.0%
disk:         5 poll(s) SKIPPED -- free space critical, collection paused while uploads drained
failures:     disk_critical=5
```

and `airops health` reported it:

```
disk   unhealthy   842 MiB free (~7.6 days): collection PAUSED, uploads continue; resumes above 2,048 MiB
```

Every part behaved as designed: collection paused, **uploads kept draining**,
nothing was deleted, the skipped polls were counted rather than dropped, and the
health surface named the cause. This was not a staged test.

It also exposed a defect of my own making: wiring the guard into the poll loop
had made **every collector unit test read the host's free disk**, so five tests
named after user agents and bounding boxes failed for a reason none of them
mentioned. Fixed with an explicit test guard, and pinned by
`test_the_collector_suite_does_not_depend_on_the_hosts_free_disk`.

## Limitations

- **Nothing is exported unless someone runs the agent.** The instrumentation is
  live; the pipe is opt-in and currently manual.
- **No traces, no logs.** §48 mentions OpenTelemetry traces on the API; this is
  metrics only, which is what the durability path needed.
- **The acquisition gap is not persisted.** It is a counter in the exporter, not
  a row in ClickHouse, so it cannot yet be rendered on the Validation screen
  beside the data it describes. §22.3 wants gaps "rendered on every chart" —
  that remains undone.
- **Ingest metrics only fire when `airops ingest` runs.** They are not a live
  view of pipeline health, because the pipeline is batch.
- **No alert has ever fired.** The thresholds are pre-registered and reasoned,
  not tuned against observed behaviour, and the first real incident may show one
  of them to be wrong.
- **No alert can reach anyone.** `AIROPS_DD_NOTIFY` is unset, so the monitors
  are in-app only. That is deliberate — a committed handle either leaks an
  address or pages nobody — but alerting is not yet wired to a person.
- **B, C and D have never evaluated.** `require_full_window` means a monitor
  waits for its whole window to hold data, and this machine runs the collector
  in bursts of one to three minutes. They show No Data, which none of them
  alerts on. Correct for a supervised service; it means those three have never
  been exercised against real data.
- **Monitor A will go to No Data whenever the collector is not running**, and A
  is the one monitor that alerts on no data — by design, because a collector
  reporting nothing is what it exists for. On a laptop that fires roughly 15
  minutes after every session ends. A Datadog downtime is the remedy until the
  collector runs as a service.
- **Upload latency needs sustained volume.** A single-sample distribution in a
  shutdown flush does not materialise in the backend; twelve samples across four
  windows do. The panel is empty on short runs for that reason and not because
  the query is wrong.
- **Idempotent by NAME.** Rename a monitor in the JSON and the apply script
  creates a second one rather than renaming the first. For five objects a manual
  delete is cheaper than the machinery to avoid it.

## What is proved, and what is not

Kept separate on purpose, because these are different claims:

| Claim | Status |
|---|---|
| Local resilience: spool, crash recovery, disk policy, health | **proven** — measured, mutation-tested |
| R2 off-site durability | **proven** — real bucket, real uploads, verified read-back |
| Metrics reach the agent | **proven** — on the wire, HTTP 200 |
| Metrics reach the Datadog account | **proven** — 18 metrics active, values queried back |
| Dashboard and monitors exist in Datadog | **done** — five objects, ids recorded, re-apply is idempotent |
| Monitors can reach a person | **no** — `AIROPS_DD_NOTIFY` is unset, so they are in-app only |
| Monitors have been validated against a real fault | **no** — A has evaluated OK; B, C and D have never left No Data |
| systemd unit execution | **not proven** — units written and reviewed, never run |
| Production HA | **not claimed** — one process, one bucket, one region |
| G6 (IaC for the real bucket) | **still partial** — not Terraform-managed, no destroy, no cost measured |
