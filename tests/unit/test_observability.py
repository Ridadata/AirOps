"""The instrumentation layer: that it records, that it cannot break collection,
and that no vendor has leaked into the code.

Measurements are captured with OpenTelemetry's in-memory reader, so these assert
what an exporter would actually ship rather than that a function was called.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from opentelemetry import metrics as otel_metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from airops.obs import metrics

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def reader():
    """A real meter provider writing into memory.

    The provider is global and set once per process, so this installs one on
    first use and reuses it. Tests read deltas rather than absolutes for that
    reason -- see `collected`.
    """
    existing = getattr(otel_metrics, "_AIROPS_TEST_READER", None)
    if existing is None:
        existing = InMemoryMetricReader()
        otel_metrics.set_meter_provider(MeterProvider(metric_readers=[existing]))
        otel_metrics._AIROPS_TEST_READER = existing  # type: ignore[attr-defined]
    return existing


def collected(reader) -> dict[str, float]:
    """Metric name -> summed value, for whatever the reader currently holds."""
    data = reader.get_metrics_data()
    out: dict[str, float] = {}
    if data is None:
        return out
    for resource in data.resource_metrics:
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                total = 0.0
                for point in metric.data.data_points:
                    value = getattr(point, "value", None)
                    total += float(value) if value is not None else float(point.sum)
                out[metric.name] = out.get(metric.name, 0.0) + total
    return out


# --- recording ----------------------------------------------------------------


def test_a_counter_reaches_the_reader(reader) -> None:
    before = collected(reader).get("airops_poll_attempts_total", 0.0)
    metrics.add(metrics.poll_attempts, 1, outcome="success")
    after = collected(reader).get("airops_poll_attempts_total", 0.0)
    assert after == before + 1


def test_a_histogram_reaches_the_reader(reader) -> None:
    metrics.observe(metrics.upload_duration, 0.25)
    assert "airops_upload_duration_seconds" in collected(reader)


def test_attributes_are_carried(reader) -> None:
    """Outcome and reason labels are what make these metrics answerable. A
    counter without them says something broke, not what."""
    metrics.add(metrics.upload_failures, 1, reason="size_mismatch")
    data = reader.get_metrics_data()
    found = [
        point.attributes
        for resource in data.resource_metrics
        for scope in resource.scope_metrics
        for metric in scope.metrics
        if metric.name == "airops_upload_failures_total"
        for point in metric.data.data_points
    ]
    assert any(a.get("reason") == "size_mismatch" for a in found)


# --- instrumentation must never break collection ------------------------------


def test_a_broken_instrument_does_not_raise() -> None:
    """THE rule for a monitoring layer. The collector's job is to not lose
    observations; a counter that raised would turn a monitoring fault into a
    data-collection fault, which is exactly backwards."""

    class Exploding:
        def add(self, *_: object, **__: object) -> None:
            raise RuntimeError("metrics backend is on fire")

    metrics.add(Exploding(), 1)  # must not raise


def test_a_broken_gauge_probe_reports_nothing_rather_than_failing(reader) -> None:
    def broken() -> float:
        raise OSError("disk went away")

    metrics.register_gauge("airops_disk_free_bytes", broken)
    collected(reader)  # forces a collection; must not raise
    metrics.register_gauge("airops_disk_free_bytes", lambda: None)


# --- absence is not zero, here too --------------------------------------------


def test_a_gauge_returning_none_emits_no_point(reader) -> None:
    """The project's central rule, applied to telemetry.

    "No backlog" and "the spool directory is missing" are different facts. A
    gauge that reported 0 for both would let a broken collector look idle on a
    dashboard, which is the monitoring equivalent of rendering a null as zero.
    """
    metrics.register_gauge("airops_spool_pending_segments", lambda: None)
    assert "airops_spool_pending_segments" not in collected(reader)

    metrics.register_gauge("airops_spool_pending_segments", lambda: 3.0)
    assert collected(reader).get("airops_spool_pending_segments") == 3.0


# --- vendor neutrality, enforced ----------------------------------------------

# The one module allowed to know how telemetry leaves the process, plus the
# infrastructure files that configure the agent.
EXPORT_BOUNDARY = {"airops/obs/export.py"}

_VENDOR = re.compile(r"datadog|dd_api_key|dd_site|statsd", re.IGNORECASE)


def python_sources() -> list[Path]:
    found = [
        p
        for directory in ("airops", "services")
        for p in (REPO / directory).rglob("*.py")
        if "__pycache__" not in p.parts
    ]
    assert len(found) >= 40, "source glob is not matching the tree"
    return found


def test_no_vendor_name_appears_in_application_code() -> None:
    """The claim is that swapping the backend touches infrastructure only. This
    is what makes that checkable rather than aspirational.

    Even the export boundary does not name a vendor -- it speaks OTLP to an
    endpoint from the environment. The vendor is named in docker-compose and in
    the dashboard definitions, and nowhere a Python import can reach.
    """
    offenders = []
    for path in python_sources():
        relative = path.relative_to(REPO).as_posix()
        if relative in EXPORT_BOUNDARY:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _VENDOR.search(line):
                offenders.append(f"{relative}:{number}: {line.strip()}")
    assert not offenders, "a monitoring vendor has leaked into application code:\n" + "\n".join(
        offenders
    )


def test_the_vendor_guard_would_catch_a_leak() -> None:
    """Proves the pattern has teeth rather than passing on everything."""
    assert _VENDOR.search("from datadog import statsd")
    assert _VENDOR.search('api_key = os.environ["DD_API_KEY"]')
    assert not _VENDOR.search("from opentelemetry import metrics")


def test_no_secret_is_read_by_application_code() -> None:
    """Credentials belong to the agent, injected into its container from the
    environment. No Python in this repository reads one, so none can log one."""
    offenders = []
    for path in python_sources():
        text = path.read_text(encoding="utf-8")
        for name in ("DD_API_KEY", "DD_APP_KEY", "DD_APPLICATION_KEY"):
            if name in text:
                offenders.append(f"{path.relative_to(REPO).as_posix()}: {name}")
    assert not offenders, "application code touches a vendor credential:\n" + "\n".join(offenders)
