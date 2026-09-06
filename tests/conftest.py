"""Point the reference loaders at a committed fixture.

The real OurAirports snapshot is 16 MB and lives under `data/`, which is
gitignored -- so it simply does not exist in CI. Four tests that read runway
geometry and airport identity failed there while passing locally, which is the
worst shape a test can have: green on the machine that wrote it, red on the one
that matters.

Skipping them would have been the easy fix and the wrong one. A test that only
runs where the data happens to be present is a test nobody runs. Instead
`tests/fixtures/reference/` holds the four anchor airports and their fourteen
runways -- 3 kB, extracted from the same snapshot -- and every test session
reads that. It exercises the same code paths against the same values.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

FIXTURE_REFERENCE = Path(__file__).resolve().parent / "fixtures" / "reference"


@pytest.fixture(autouse=True, scope="session")
def _use_fixture_reference_data() -> None:
    """Redirect reference lookups for the whole session.

    Set as an environment variable rather than by monkeypatching a module
    constant, because the API resolves these paths at call time and the caches
    below are process-wide.
    """
    os.environ.setdefault("AIROPS_REFERENCE_DIR", str(FIXTURE_REFERENCE))

    # These loaders are lru_cached for the life of the process. Clearing them
    # here means the redirect applies even if something imported and called them
    # during collection.
    from airops.reference import airports as ref_airports

    ref_airports.airport_metadata.cache_clear()
    ref_airports._ourairports.cache_clear()
    ref_airports._config.cache_clear()
