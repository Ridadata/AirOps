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

## Alerts — three, deliberately

§48.4 pre-registered both the list and the reason for its length: *"Alert
fatigue is the failure mode that kills single-operator systems, and the alert
list is deliberately shorter than the metric list."*

| Monitor | Condition | Why it pages |
|---|---|---|
| Acquisition stopped | freshness > 5 min | A live observation not captured is gone for good |
| Uploads stalled | oldest pending > 15 min (3 rotation windows) | Data is safe locally, but off-host durability has stopped |
| Spool volume filling | disk free < 2 GiB | Raw is never deleted to reclaim space, so this cannot self-resolve. Pages a day before collection pauses at 1 GiB (ADR-038) |

§48.4's fourth — credit exhaustion — is **absent, not approximated**. It needs
OAuth credit accounting that does not exist (FR-01 is still partial), and a
monitor on a metric nobody emits would be worse than none.

**"Uploads stalled" alerts on AGE, not on a failure count**, because a stalled
uploader that stops trying produces no failures at all: a flat counter looks
identical to a healthy idle one, while age rises without bound.

**"Acquisition stopped" has `notify_no_data: true`**; the others do not. A
collector reporting nothing is the exact condition that alert exists for,
whereas no data for "oldest pending" means nothing is pending, which is good.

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
