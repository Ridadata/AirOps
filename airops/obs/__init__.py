"""Observability: instrument definitions, the export boundary, and the gap clock.

Three modules, and the split is the point:

* `metrics` defines instruments against the OpenTelemetry API. Application code
  imports this and nothing else to record a measurement.
* `export` is the only place that knows measurements leave the process, and the
  only place an exporter is configured. No vendor is named anywhere else.
* `gap` measures acquisition gaps, which needs real logic rather than a counter
  and is therefore tested on its own.

Nothing here may be imported by `airops.core`: the algorithms are pure, and a
metric call inside one would make a unit test depend on a meter provider. The
import-linter contract enforces it.
"""
