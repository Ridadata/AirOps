"""The browser's runway projection, checked against the Python it duplicates.

`charts/runway-diagram.js` reimplements the equirectangular projection that
`airops.core.runway.local_xy_m` performs on the pipeline side. Duplicated
geometry across two languages is a genuine risk: nothing about the JavaScript
copy is exercised by the Python suite, and a wrong cosine would draw a plausible
but incorrect airport that no other test could notice.

So the JavaScript is executed by node with real airport coordinates and its
output compared against the Python function's. If the two ever disagree, this
fails -- which is the only reason the duplication is acceptable at all.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from airops.core.runway import local_xy_m
from airops.reference.airports import airport_metadata
from airops.reference.runways import load_runways

REPO = Path(__file__).resolve().parents[2]
DIAGRAM = REPO / "services" / "ui" / "charts" / "runway-diagram.js"

# Metres. ADS-B position error alone is larger than this, and the diagram is
# drawn at roughly 30 m per pixel, so anything inside a metre is invisible --
# but a genuine formula error would be off by kilometres.
TOLERANCE_M = 1.0


def _node_project(points: list[tuple[float, float]], ref: tuple[float, float]) -> list[dict]:
    """Run the browser projection under node and return its output."""
    script = f"""
import {{ projectLocalXY }} from {json.dumps(DIAGRAM.as_uri())};
const pts = {json.dumps(points)};
const [refLat, refLon] = {json.dumps(list(ref))};
console.log(JSON.stringify(pts.map(([lat, lon]) => projectLocalXY(lat, lon, refLat, refLon))));
"""
    result = subprocess.run(
        [shutil.which("node") or "node", "--input-type=module", "-e", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        cwd=REPO,
    )
    assert result.returncode == 0, f"node failed:\n{result.stderr}"
    return list(json.loads(result.stdout))


requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


@requires_node
def test_js_projection_matches_python_for_every_real_runway_threshold() -> None:
    """The real geometry, not synthetic points.

    Every threshold of all fourteen runways at the four anchor airports, each
    projected about its own airport reference point.
    """
    meta = airport_metadata()
    runways = load_runways(list(meta))

    checked = 0
    for icao, airport in meta.items():
        ref = (airport.latitude, airport.longitude)
        points: list[tuple[float, float]] = []
        for runway in runways.get(icao, []):
            points.append((runway.le_lat, runway.le_lon))
            points.append((runway.he_lat, runway.he_lon))
        if not points:
            continue

        js = _node_project(points, ref)
        for (lat, lon), got in zip(points, js, strict=True):
            # local_xy_m takes the REFERENCE first, then the point.
            want_x, want_y = local_xy_m(ref[0], ref[1], lat, lon)
            assert abs(got["x"] - want_x) < TOLERANCE_M, f"{icao} x disagrees at {lat},{lon}"
            assert abs(got["y"] - want_y) < TOLERANCE_M, f"{icao} y disagrees at {lat},{lon}"
            checked += 1

    assert checked >= 24, f"only {checked} thresholds checked; the fixtures are probably empty"


@requires_node
def test_the_cross_check_would_catch_a_wrong_projection() -> None:
    """Proves the comparison can fail.

    A projection that forgot the cosine of latitude -- the single likeliest
    mistake -- is wrong by hundreds of metres at these latitudes, far outside the
    tolerance above.
    """
    ref_lat, ref_lon = 52.30907, 4.763385
    lat, lon = 52.3627, 4.7119
    want_x, _ = local_xy_m(ref_lat, ref_lon, lat, lon)
    naive_x = (lon - ref_lon) * 111_320  # no cos(latitude)
    assert abs(naive_x - want_x) > 100 * TOLERANCE_M
