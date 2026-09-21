"""The export boundary. The only module that knows metrics leave the process.

**This is where vendor-neutrality is actually enforced.** The application speaks
OTLP and stops there. Whatever consumes that — a Datadog Agent, an OpenTelemetry
Collector, Prometheus via a bridge, nothing at all — is an infrastructure
decision expressed in docker-compose and environment variables, not in Python.
Grep the source tree for the vendor's name and this module will not be among the
hits.

**Off by default, deliberately.** With no `OTEL_EXPORTER_OTLP_ENDPOINT` set,
`configure()` installs nothing and every instrument becomes a no-op. A developer
running the collector on a laptop gets no network calls, no background thread
and no configuration to understand; CI gets the same. Telemetry is something you
switch on, not something you have to switch off.

**No credentials pass through here.** The OTLP endpoint is a plain address on a
trusted network — typically a sidecar agent on localhost. The vendor API key is
held by that agent, injected from the environment into its container, and never
read, logged or referenced by this process. `configure()` logs the endpoint it
is sending to and nothing else, because an endpoint is not a secret and a header
might be.
"""

from __future__ import annotations

import logging
import os
from typing import Any

log = logging.getLogger(__name__)

# How often measurements are shipped. 60 s is chosen against the collector's
# 10 s poll: fine enough that a stall is visible within a dashboard refresh,
# coarse enough that the exporter is not itself a workload.
DEFAULT_EXPORT_INTERVAL_MS = 60_000

_configured = False


def configure(
    *,
    service_name: str = "airops-collector",
    endpoint: str | None = None,
    export_interval_ms: int | None = None,
) -> bool:
    """Install an OTLP meter provider if one is configured. Returns whether it did.

    Idempotent: calling it twice leaves the first provider in place rather than
    stacking a second exporter onto the same instruments.
    """
    global _configured
    if _configured:
        return True

    target = endpoint or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not target:
        log.debug("no OTLP endpoint configured; metrics are a no-op")
        return False

    try:
        from opentelemetry import metrics
        from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
        from opentelemetry.sdk.resources import Resource
    except ImportError:
        # The SDK is optional. Without it the API still works and records
        # nothing, which is the correct degradation for a monitoring layer.
        log.warning("OTLP endpoint is set but the OpenTelemetry SDK is not installed")
        return False

    interval = export_interval_ms or int(
        os.environ.get("OTEL_METRIC_EXPORT_INTERVAL", DEFAULT_EXPORT_INTERVAL_MS)
    )

    resource = Resource.create(
        {
            "service.name": service_name,
            # Distinguishes a laptop run from a deployed one on the same
            # dashboard, which matters the first time someone is confused about
            # why a metric moved.
            "deployment.environment": os.environ.get("AIROPS_ENV", "local"),
        }
    )
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(endpoint=f"{target.rstrip('/')}/v1/metrics"),
        export_interval_millis=interval,
    )
    metrics.set_meter_provider(MeterProvider(resource=resource, metric_readers=[reader]))

    _configured = True
    # The endpoint, and nothing else. Headers may carry credentials.
    log.info("metrics exporting to %s every %d ms", target, interval)
    return True


def shutdown() -> None:
    """Flush pending measurements. Called on a clean exit; a crash skips it.

    Losing the final export window is acceptable in a way that losing an
    observation is not -- the spool is the durable record, and metrics describe
    it rather than being it.
    """
    try:
        from opentelemetry import metrics

        provider: Any = metrics.get_meter_provider()
        if hasattr(provider, "shutdown"):
            provider.shutdown()
    except Exception:
        log.debug("metric provider shutdown failed", exc_info=True)
