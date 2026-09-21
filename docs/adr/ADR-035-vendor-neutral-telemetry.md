# ADR-035 — Telemetry speaks OTLP; the vendor lives in docker-compose

**Status:** accepted · **Date:** 2026-09-21 · **Implements:** §48 · **Relates to:** ADR-034

## Context

The durability path is built and tested, which means there is finally something
worth watching: spool age, checkpoint lag, upload health, acquisition gaps.
Before this, observability was genuinely zero — no metrics, no structured
logging, nothing. §48 had specified the metric names for a system that did not
emit any of them.

A monitoring backend is now available. The risk that comes with one is that its
SDK spreads through the code: a `statsd` import in the collector, a decorator on
the uploader, a client in the spool — and the backend stops being a choice.

## Decision

**Instrument against the OpenTelemetry API. Export OTLP to an endpoint from the
environment. Let a compose service decide what that endpoint is.**

Three modules, and the split is the whole design:

- `airops/obs/metrics.py` — instrument definitions, OTel **API only**. This is
  what application code imports.
- `airops/obs/export.py` — the only module that knows measurements leave the
  process. It reads `OTEL_EXPORTER_OTLP_ENDPOINT` and installs an SDK provider,
  or installs nothing.
- `airops/obs/gap.py` — acquisition gap measurement, which is real logic rather
  than a counter and is therefore tested on its own.

The backend is a `datadog-agent` service in `docker-compose.yml`, profile-gated
so it never starts by accident, receiving OTLP on 4318 and forwarding to US5.
Replacing it with an OpenTelemetry Collector, a Prometheus bridge or nothing
requires no Python change.

**Metric names come from §48**, not from this file's imagination. Inventing a
parallel vocabulary would have left the specification describing a system that
does not exist.

## Why this is enforced rather than promised

A test greps every file under `airops/` and `services/` for the vendor's name
and for `DD_API_KEY`, and fails on a hit. The export boundary is the only
exemption, and it does not name a vendor either.

Without that test this ADR would be a good intention. With it, the claim
"swapping the backend touches infrastructure only" is checkable.

## Design decisions worth their own sentence

**Instrumentation must never break collection.** Every metric call is
failure-isolated. The collector's job is not to lose observations; a counter
that raised would turn a monitoring fault into a data-collection fault, which is
exactly the wrong way round.

**Off by default.** No endpoint means no provider, no background thread and no
network calls. Telemetry is switched on, not switched off.

**Gauges read the filesystem, not memory.** A restarted collector reports the
truth on its first export rather than starting from zero. And a gauge that
cannot measure emits **nothing, not zero** — the same rule the UI follows for a
missing observation, applied to telemetry, because a dashboard that renders "no
spool directory" and "no backlog" identically cannot tell a broken collector
from an idle one.

**Three alerts, not twelve.** §48.4 pre-registered both the list and the reason:
*"Alert fatigue is the failure mode that kills single-operator systems."* Its
fourth alert, credit exhaustion, is absent rather than approximated — it needs
accounting that does not exist.

## Rejected

**A vendor SDK.** It would work, and it would make the backend permanent.

**Instrumenting `airops.core`.** The algorithms are pure and have no operational
state to report; a metric call inside one would make a unit test depend on a
meter provider. An import-linter contract now forbids it.

**Traces.** §48 mentions them for the API. Metrics are what the durability path
needed, and a trace nobody reads is cost without information.

**Tuning the gap metric to read zero.** The first real run showed a non-zero
baseline from source jitter. The honest response is to explain the baseline, not
to widen a tolerance until the number looks tidy.

## Consequences

- Three OpenTelemetry packages become runtime dependencies. No vendor SDK does.
- The dashboard and monitors are versioned JSON in `infrastructure/datadog/`,
  reviewable in a pull request rather than clicked into a web console.
- Applying them is manual. A Terraform provider exists but would require an API
  key and an application key at apply time, and this project does not hold
  credentials it can avoid holding.
- The acquisition gap is now measured, which §22.3 has wanted since it was
  written.
