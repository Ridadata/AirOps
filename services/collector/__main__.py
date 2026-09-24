"""`python -m services.collector` -- the collector's own entry point.

Separate from `airops.cli` so a collector host installs httpx, boto3, pydantic
and OpenTelemetry, and not the analytics stack. See `cli.py` for why that
matters.
"""

from __future__ import annotations

import sys

from services.collector.cli import main

if __name__ == "__main__":
    sys.exit(main())
