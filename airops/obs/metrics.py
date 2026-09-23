"""Instrument definitions. OpenTelemetry API only — no SDK, no exporter, no vendor.

Application code imports this module and nothing else to record a measurement.
Where those measurements *go* is decided once, at a process entry point, by
`airops.obs.export`. Nothing here knows whether an exporter exists, and nothing
in the repository mentions a monitoring vendor outside that one module and the
compose file.

**Names come from project_description §48**, not from this file's imagination.
That section already specified `airops_poll_attempts_total{outcome}`,
`airops_spool_sealed_segments`, `airops_acquisition_gap_seconds_total` and the
rest; inventing a parallel vocabulary would leave the spec describing a system
that does not exist. Four names are added for things §48 did not anticipate —
checkpoint lag, oldest pending segment, recovery truncations and CRC failures —
because the spool it describes had not been built when it was written.

**Instrumentation must never change behaviour.** A metric call that raised would
turn a monitoring fault into a data-collection fault, which is the wrong way
round: the collector's job is to not lose observations, and a broken exporter is
not a reason to stop. Recording is therefore failure-isolated at the call site
(`safely`), and the whole layer is a no-op when no exporter is configured.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from typing import Any

from opentelemetry import metrics

log = logging.getLogger(__name__)

METER_NAME = "airops.collector"

_meter = metrics.get_meter(METER_NAME)


def add(instrument: Any, value: float, **attributes: str) -> None:
    """Record a counter or histogram value, isolated from failure.

    Preferred over a bare `safely(lambda: ...)` at call sites: the value is
    passed as an argument rather than captured, so a call inside a loop cannot
    close over a variable that has moved on by the time it runs.
    """
    safely(lambda: instrument.add(value, attributes or None))


def observe(instrument: Any, value: float, **attributes: str) -> None:
    """Record a histogram measurement, isolated from failure."""
    safely(lambda: instrument.record(value, attributes or None))


def safely(record: Callable[[], Any]) -> None:
    """Run a metric call, swallowing anything it raises.

    The collector must not lose an observation because a counter misbehaved.
    Failures are logged at debug: loud enough to find when looking, quiet enough
    that a broken exporter cannot drown the operational output.
    """
    try:
        record()
    except Exception:
        log.debug("metric recording failed", exc_info=True)


# --- acquisition (§48.1, §48.2) ----------------------------------------------

poll_attempts = _meter.create_counter(
    "airops_poll_attempts_total",
    description="Polls attempted, by outcome. A poll is 'success' only once its response is durably spooled.",
)

poll_duration = _meter.create_histogram(
    "airops_poll_duration_seconds",
    unit="s",
    description="Wall time for one /states/all call.",
)

observations_ingested = _meter.create_counter(
    "airops_observations_ingested_total",
    description="State vectors received from the source, before any filtering.",
)

acquisition_gap = _meter.create_counter(
    "airops_acquisition_gap_seconds_total",
    unit="s",
    description=(
        "Seconds during which no observation was captured, beyond the expected poll interval. "
        "Monotonic. Includes time the collector was not running, because the data has a hole either way."
    ),
)

# --- the spool (§48.1, plus what §48 predates) --------------------------------

spool_bytes_written = _meter.create_counter(
    "airops_spool_bytes_written_total",
    unit="By",
    description="Framed bytes appended and fsynced.",
)

spool_segments_sealed = _meter.create_counter(
    "airops_spool_segments_sealed_total",
    description="Segments closed and published as complete.",
)

spool_recovery_truncations = _meter.create_counter(
    "airops_spool_recovery_truncations_total",
    description=(
        "Segments truncated during recovery. Non-zero means a previous run did not shut down cleanly; "
        "a silent repair would hide the crash."
    ),
)

spool_bytes_discarded = _meter.create_counter(
    "airops_spool_bytes_discarded_total",
    unit="By",
    description="Bytes dropped by recovery because they were not a complete, verified frame.",
)

spool_crc_failures = _meter.create_counter(
    "airops_spool_crc_failures_total",
    description=(
        "Frames that failed their checksum. A torn tail is expected after a crash; a sustained rate "
        "means the storage underneath is damaging data."
    ),
)

# --- upload (§48.1) -----------------------------------------------------------

upload_attempts = _meter.create_counter(
    "airops_upload_attempts_total",
    description="Segment uploads attempted, by outcome.",
)

upload_failures = _meter.create_counter(
    "airops_upload_failures_total",
    description="Segment uploads that did not result in a checkpoint record, by reason.",
)

upload_retries = _meter.create_counter(
    "airops_upload_retries_total",
    description=(
        "Upload attempts that failed and will be tried again. Distinct from upload_failures_total, "
        "which counts the failures themselves: a rising retry count with a flat pending count is a "
        "store that is slow, while both rising together is one that is down."
    ),
)

upload_duration = _meter.create_histogram(
    "airops_upload_duration_seconds",
    unit="s",
    description="Wall time to PUT one segment and verify it.",
)

upload_bytes = _meter.create_counter(
    "airops_upload_bytes_total",
    unit="By",
    description="Bytes confirmed into object storage.",
)

# --- ingest quality (§48.2) ---------------------------------------------------

quarantined_records = _meter.create_counter(
    "airops_quarantined_records_total",
    description="Observations that could not become canonical, by reason.",
)


# --- observable state ---------------------------------------------------------
#
# Gauges, not counters: these answer "what is true now", and the answer is read
# from the filesystem at collection time rather than tracked in memory. A
# process that restarts therefore reports the truth immediately instead of
# starting from zero and lying until it catches up.

_gauge_callbacks: dict[str, Callable[[], float | None]] = {}


def _observe(name: str) -> Callable[[Any], Sequence[metrics.Observation]]:
    def callback(_options: Any) -> Sequence[metrics.Observation]:
        source = _gauge_callbacks.get(name)
        if source is None:
            return []
        try:
            value = source()
        except Exception:
            log.debug("gauge %s failed", name, exc_info=True)
            return []
        # None means "not measurable right now", which is not the same as zero
        # and must not be reported as it. An empty observation is the honest
        # answer -- the series simply has no point for this interval.
        return [] if value is None else [metrics.Observation(value)]

    return callback


def register_gauge(name: str, source: Callable[[], float | None]) -> None:
    """Attach a probe to an observable gauge.

    Returning None from `source` reports nothing for that interval rather than
    zero. "No sealed segments pending" and "the spool directory is missing" are
    different facts, and a dashboard that renders both as 0 cannot tell an idle
    system from a broken one.
    """
    _gauge_callbacks[name] = source


spool_open_segment_bytes = _meter.create_observable_gauge(
    "airops_spool_open_segment_bytes",
    unit="By",
    callbacks=[_observe("airops_spool_open_segment_bytes")],
    description="Size of the segment currently being written.",
)

spool_sealed_segments = _meter.create_observable_gauge(
    "airops_spool_sealed_segments",
    callbacks=[_observe("airops_spool_sealed_segments")],
    description="Sealed segments on disk, uploaded or not.",
)

spool_pending_segments = _meter.create_observable_gauge(
    "airops_spool_pending_segments",
    callbacks=[_observe("airops_spool_pending_segments")],
    description="Sealed segments the checkpoint does not yet confirm. This is what is still at risk.",
)

spool_oldest_pending_seconds = _meter.create_observable_gauge(
    "airops_spool_oldest_pending_seconds",
    unit="s",
    callbacks=[_observe("airops_spool_oldest_pending_seconds")],
    description=(
        "Age of the oldest segment awaiting upload. The single best indicator that the upload path has "
        "stopped: it rises without bound while counters merely stay flat."
    ),
)

checkpoint_lag = _meter.create_observable_gauge(
    "airops_checkpoint_lag_segments",
    callbacks=[_observe("airops_checkpoint_lag_segments")],
    description="Sealed segments minus checkpointed ones.",
)

source_freshness = _meter.create_observable_gauge(
    "airops_source_freshness_seconds",
    unit="s",
    callbacks=[_observe("airops_source_freshness_seconds")],
    description="Seconds since the newest durably spooled observation.",
)

health_status = _meter.create_observable_gauge(
    "airops_health_status",
    callbacks=[_observe("airops_health_status")],
    description=(
        "Worst health check, as a rank: 0 ok, 1 unknown, 2 degraded, 3 unhealthy. Ordered so a "
        "single threshold separates 'needs attention' from 'data is at risk now'; the numbers are "
        "the same ones `airops health` returns as an exit code, from the same function, so the "
        "dashboard and the command can never disagree."
    ),
)

disk_critical = _meter.create_observable_gauge(
    "airops_disk_pressure_critical",
    callbacks=[_observe("airops_disk_pressure_critical")],
    description=(
        "1 while collection is PAUSED for disk pressure, 0 otherwise. The pause is a deliberate, "
        "recorded gap rather than a silent drop, so it needs to be visible next to the gap counter."
    ),
)

disk_free_bytes = _meter.create_observable_gauge(
    "airops_disk_free_bytes",
    unit="By",
    callbacks=[_observe("airops_disk_free_bytes")],
    description="Free space on the spool volume. Raw is never deleted to reclaim space, so this only falls.",
)
