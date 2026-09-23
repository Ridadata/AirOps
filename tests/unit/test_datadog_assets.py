"""The dashboard and the monitors, checked against the code that feeds them.

These definitions are JSON that lives in the repository and is applied to a
backend nobody can query from a test. What *can* be checked is the thing that
actually goes wrong: a monitor whose query names a metric no longer emitted, or
a threshold that was tuned in the code and left stale in the alert. Both fail
silently and look healthy — a monitor on a metric nobody emits never fires, and
its green tick is indistinguishable from a system that is fine.

The observability doc already stated the rule: *"a monitor on a metric nobody
emits would be worse than none."* This is what holds it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from services.collector.diskguard import RESUME_BYTES
from services.collector.health import Status
from services.collector.spool import MAX_SEGMENT_SECONDS

REPO = Path(__file__).resolve().parents[2]
DEFINITIONS = REPO / "infrastructure" / "datadog"
DASHBOARD = DEFINITIONS / "dashboard-airops-live-pipeline-health.json"
MONITORS = sorted((DEFINITIONS / "monitors").glob("*.json"))

METRIC = re.compile(r"\bairops_[a-z0-9_]+\b")

# The signals the milestone asked the dashboard to carry. Written out rather
# than derived: the point is that a widget cannot quietly go missing.
REQUIRED_SIGNALS = {
    "airops_poll_attempts_total",
    "airops_source_freshness_seconds",
    "airops_acquisition_gap_seconds_total",
    "airops_disk_free_bytes",
    "airops_disk_pressure_critical",
    "airops_spool_pending_segments",
    "airops_spool_oldest_pending_seconds",
    "airops_spool_bytes_written_total",
    "airops_upload_attempts_total",
    "airops_upload_retries_total",
    "airops_upload_duration_seconds",
    "airops_checkpoint_lag_segments",
    "airops_spool_recovery_truncations_total",
    "airops_spool_crc_failures_total",
    "airops_health_status",
}


def emitted_metrics() -> set[str]:
    """Every instrument name the application actually declares."""
    source = (REPO / "airops" / "obs" / "metrics.py").read_text(encoding="utf-8")
    names = set(re.findall(r'"(airops_[a-z0-9_]+)"', source))
    assert len(names) >= 20, "the instrument glob stopped matching; this test would pass vacuously"
    return names


def queries(widget: dict[str, Any]) -> list[str]:
    out = []
    definition = widget.get("definition", {})
    for request in definition.get("requests", []) or []:
        if isinstance(request, dict) and request.get("q"):
            out.append(request["q"])
    return out


def dashboard() -> dict[str, Any]:
    return json.loads(DASHBOARD.read_text(encoding="utf-8"))


def monitors() -> list[dict[str, Any]]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in MONITORS]


# --- the definitions must describe metrics that exist -------------------------


def test_every_monitor_queries_a_metric_that_is_emitted() -> None:
    """THE check. A monitor on a metric nobody emits never fires, and its green
    tick is indistinguishable from a healthy system."""
    known = emitted_metrics()
    offenders = [
        f"{m['name']}: {name}"
        for m in monitors()
        for name in METRIC.findall(m["query"])
        if name not in known
    ]
    assert not offenders, "a monitor watches a metric the code does not emit:\n" + "\n".join(
        offenders
    )


def test_every_dashboard_widget_queries_a_metric_that_is_emitted() -> None:
    """A widget with no data looks like a quiet system, not a broken query."""
    known = emitted_metrics()
    offenders = [
        f"{w['definition'].get('title', '(untitled)')}: {name}"
        for w in dashboard()["widgets"]
        for query in queries(w)
        for name in METRIC.findall(query)
        if name not in known
    ]
    assert not offenders, "a widget plots a metric the code does not emit:\n" + "\n".join(offenders)


def test_the_guard_would_catch_a_renamed_metric() -> None:
    """Proves the check has teeth rather than passing on everything."""
    known = emitted_metrics()
    assert "airops_source_freshness_seconds" in known
    assert "airops_source_freshness_secs" not in known


def test_the_dashboard_carries_every_signal_the_milestone_asked_for() -> None:
    plotted = {
        name for w in dashboard()["widgets"] for q in queries(w) for name in METRIC.findall(q)
    }
    missing = REQUIRED_SIGNALS - plotted
    assert not missing, f"the dashboard is missing: {sorted(missing)}"


def test_the_dashboard_has_the_name_it_was_asked_to_have() -> None:
    assert dashboard()["title"] == "AirOps Live Pipeline Health"


def test_there_is_exactly_one_dashboard() -> None:
    """One screen was the requirement. Two dashboards is how a team ends up with
    six, none of which anyone trusts."""
    assert len(list(DEFINITIONS.glob("dashboard-*.json"))) == 1


# --- thresholds must not drift from the code ----------------------------------


def named(prefix: str) -> dict[str, Any]:
    return next(m for m in monitors() if m["name"].startswith(f"AirOps {prefix}"))


def test_the_disk_threshold_pages_before_collection_pauses() -> None:
    """The alert exists to arrive while there is still headroom to act in. If it
    were set at or below the pause threshold it would be telling the operator
    about a gap that had already started."""
    from services.collector.diskguard import CRITICAL_BYTES

    critical = named("B")["options"]["thresholds"]["critical"]
    assert critical == RESUME_BYTES, "the disk alert no longer matches the guard's resume threshold"
    assert critical > CRITICAL_BYTES, "the alert fires only after collection has already paused"


def test_the_pending_age_threshold_follows_the_rotation_window() -> None:
    """One window of waiting is normal -- a segment cannot upload before it is
    sealed. The alert has to be a multiple of the window, or changing rotation
    silently leaves it describing the old policy."""
    critical = named("C")["options"]["thresholds"]["critical"]
    assert critical == 3 * MAX_SEGMENT_SECONDS
    assert critical > MAX_SEGMENT_SECONDS, "one rotation window is normal, not an alert"


def test_the_health_threshold_is_the_rank_the_code_uses() -> None:
    """The monitor and `airops health` must mean the same thing by unhealthy."""
    options = named("D")["options"]["thresholds"]
    assert options["critical"] == Status.UNHEALTHY.rank
    assert options["warning"] == Status.DEGRADED.rank


def test_degraded_does_not_page() -> None:
    """Degraded means the system is still collecting and something needs
    attention. Paging on it is how an operator learns to ignore the amber one."""
    assert named("D")["query"].endswith(f">= {Status.UNHEALTHY.rank}")


# --- alert discipline ---------------------------------------------------------


def test_there_are_only_four_monitors() -> None:
    """Section 48.4: the alert list is deliberately shorter than the metric
    list, because alert fatigue is what kills single-operator systems."""
    assert len(MONITORS) == 4
    assert {m["name"][7] for m in monitors()} == {"A", "B", "C", "D"}


def test_no_monitor_fires_on_a_transient_failure() -> None:
    """Every alert evaluates over a window and requires that window to be full.
    Without it, a single delayed export or one bad `statvfs` reading pages
    someone at 03:00 for a condition that had already cleared."""
    for monitor in monitors():
        window = re.match(r"(min|max|avg|sum)\(last_(\d+)m\)", monitor["query"])
        assert window, f"{monitor['name']} has no evaluation window: {monitor['query']}"
        assert int(window.group(2)) >= 5, f"{monitor['name']} evaluates over less than 5 minutes"
        assert monitor["options"]["require_full_window"], (
            f"{monitor['name']} can fire on a partially populated window"
        )


def test_the_rising_signals_use_min_and_the_falling_one_uses_max() -> None:
    """Aggregation direction is the difference between 'sustained' and 'touched
    once'. Freshness, pending age and health all RISE during a fault, so `min`
    over the window means the condition held throughout. Free disk only FALLS --
    raw is never deleted to reclaim space -- so `max` below the threshold is
    already the most generous reading in the window."""
    for prefix in ("A", "C", "D"):
        assert named(prefix)["query"].startswith("min(last_"), f"{prefix} can fire on one spike"
    assert named("B")["query"].startswith("max(last_")


def test_only_the_acquisition_monitor_alerts_on_no_data() -> None:
    """A collector reporting nothing is exactly what monitor A exists for. For
    the others, no data means nothing is pending or nothing is wrong -- paging
    on that would make a healthy idle system indistinguishable from a fault."""
    assert named("A")["options"]["notify_no_data"] is True
    for prefix in ("B", "C", "D"):
        assert named(prefix)["options"]["notify_no_data"] is False


@pytest.mark.parametrize("path", MONITORS, ids=lambda p: p.stem)
def test_every_monitor_says_what_to_do_about_it(path: Path) -> None:
    """A page that states a number and not a next step wastes the one thing an
    alert is for."""
    message = json.loads(path.read_text(encoding="utf-8"))["message"]
    assert len(message) > 200, "the message is too short to be actionable"
    assert "airops" in message.lower(), "no command is suggested"


# --- the boundary holds -------------------------------------------------------


def test_the_apply_script_is_outside_the_application_packages() -> None:
    """It names the vendor, reads its credentials and talks to its API -- all of
    which is fine for operational tooling and none of which may sit where an
    application import could reach it. `scripts/` is the same side of the
    boundary as docker-compose.yml."""
    script = REPO / "scripts" / "apply_datadog.py"
    assert script.exists()
    assert not (REPO / "airops" / "apply_datadog.py").exists()

    importers = [
        p.relative_to(REPO).as_posix()
        for directory in ("airops", "services")
        for p in (REPO / directory).rglob("*.py")
        if "__pycache__" not in p.parts and "apply_datadog" in p.read_text(encoding="utf-8")
    ]
    assert not importers, f"application code reaches the vendor tooling: {importers}"


def test_no_notification_handle_is_committed() -> None:
    """A target is a property of whoever is on call, not of the repository.
    Hard-coding one would either leak an address or silently page nobody."""
    for path in MONITORS:
        message = json.loads(path.read_text(encoding="utf-8"))["message"]
        handles = re.findall(r"@[\w.+-]+@?[\w.-]*", message)
        assert handles == ["@AIROPS_NOTIFY"], f"{path.name} carries a real handle: {handles}"


def test_the_placeholder_is_never_shipped_as_written() -> None:
    """Applied unsubstituted it would create a monitor notifying a handle nobody
    owns -- an alert that fires into the void, which is worse than one that is
    honestly in-app only, because it looks configured."""
    import os

    from scripts.apply_datadog import NOTIFY_PLACEHOLDER, resolve_notification

    body = json.loads(MONITORS[0].read_text(encoding="utf-8"))
    assert NOTIFY_PLACEHOLDER in body["message"], "the fixture no longer exercises the path"

    previous = os.environ.pop("AIROPS_DD_NOTIFY", None)
    try:
        assert NOTIFY_PLACEHOLDER not in resolve_notification(dict(body))["message"]

        os.environ["AIROPS_DD_NOTIFY"] = "@ops@example.com"
        resolved = resolve_notification(dict(body))["message"]
        assert NOTIFY_PLACEHOLDER not in resolved
        assert "@ops@example.com" in resolved
    finally:
        os.environ.pop("AIROPS_DD_NOTIFY", None)
        if previous is not None:
            os.environ["AIROPS_DD_NOTIFY"] = previous


def test_no_widget_asks_for_a_percentile() -> None:
    """MEASURED DEFECT, found only by querying the real account.

    The latency widget shipped as `p95:airops_upload_duration_seconds`. OTLP
    histograms do arrive as Datadog `distribution` metrics, but `p95:` on one
    returns a configuration error -- `missing_aggregation` -- until percentile
    aggregations are enabled per metric in the backend, which is a separate,
    billed setting.

    So the panel rendered EMPTY, and an empty latency panel reads as "no uploads
    happened" rather than "this query never worked". `avg:` and `max:` are
    queryable by default and say the same thing about a single-digit series.
    """
    offenders = [
        f"{w['definition'].get('title', '(untitled)')}: {q}"
        for w in dashboard()["widgets"]
        for q in queries(w)
        if re.search(r"\bp\d{2,3}:", q)
    ]
    assert not offenders, (
        "a widget asks for a percentile aggregation, which is unconfigured by default "
        "and renders an empty panel:\n" + "\n".join(offenders)
    )


def test_the_percentile_guard_would_catch_a_reintroduction() -> None:
    assert re.search(r"\bp\d{2,3}:", "p95:airops_upload_duration_seconds{*}")
    assert re.search(r"\bp\d{2,3}:", "p999:x{*}")
    assert not re.search(r"\bp\d{2,3}:", "avg:airops_upload_duration_seconds{*}")


def test_a_healthy_collector_can_report_zero(tmp_path: Path) -> None:
    """MEASURED DEFECT, also found in the account: the exported gauge sat at 1
    (UNKNOWN) on a perfectly healthy collector, because the metrics path does
    not probe the object store and the worst-check rule picked that up.

    A structurally permanent UNKNOWN carries no information. What it does is make
    the dashboard's green state unreachable and teach the reader to ignore the
    number.
    """
    import json as jsonlib

    from services.collector.health import collector_health
    from services.collector.spool import Spool
    from tests.unit.test_disk_pressure import PLENTY, FakeDisk

    spool = Spool(tmp_path)
    spool.append(jsonlib.dumps({"time": 1_700_000_000}).encode())
    spool.seal()

    health = collector_health(
        tmp_path,
        now=1_700_000_005,
        guard=FakeDisk(tmp_path, PLENTY),
        probe_write=False,
        include_remote=False,
    )
    assert health.status.rank == 0, f"a healthy collector exports {health.status.rank}, not 0"
