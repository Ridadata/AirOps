"""The systemd units, checked for the mistakes systemd does not complain about.

An `.ini` file accepts any key in any section. systemd then **silently ignores**
a key written in the wrong one -- no error, no warning, and a unit that reviews
as correct while doing nothing of the sort. `systemd-analyze verify` reports it;
reading the file does not, and this project has no systemd in CI.

That is exactly how the crash-loop protection here was lost: `StartLimitIntervalSec`
and `StartLimitBurst` were written under `[Service]`, where they mean nothing.
They were found by running `systemd-analyze verify` on a real Linux host, and
these tests exist so the next reader does not have to.
"""

from __future__ import annotations

import configparser
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
UNITS = REPO / "infrastructure" / "systemd"
COLLECTOR = UNITS / "airops-collector.service"

# Keys systemd only honours in [Unit]. Written under [Service] they are accepted
# by the file format and discarded by the parser.
UNIT_ONLY = {
    "StartLimitIntervalSec",
    "StartLimitBurst",
    "StartLimitAction",
    "Description",
    "Documentation",
    "After",
    "Before",
    "Wants",
    "Requires",
    "ConditionPathExists",
}

# ...and the reverse: keys that mean nothing outside [Service].
SERVICE_ONLY = {
    "ExecStart",
    "ExecStop",
    "Restart",
    "RestartSec",
    "Type",
    "User",
    "WorkingDirectory",
    "EnvironmentFile",
    "KillSignal",
    "TimeoutStopSec",
    "ReadWritePaths",
}


def parsed(path: Path) -> configparser.ConfigParser:
    parser = configparser.ConfigParser(strict=False)
    # systemd keys are case-sensitive; configparser lowercases by default.
    parser.optionxform = str  # type: ignore[method-assign, assignment]
    parser.read_string(path.read_text(encoding="utf-8"))
    return parser


def test_the_units_exist() -> None:
    assert COLLECTOR.exists()
    assert (UNITS / "airops-health.service").exists()
    assert (UNITS / "airops-health.timer").exists()


@pytest.mark.parametrize(
    "path",
    sorted(UNITS.glob("airops-*")),
    ids=lambda p: p.name,
)
def test_no_key_sits_in_a_section_that_ignores_it(path: Path) -> None:
    """REGRESSION. systemd discards these without a word."""
    config = parsed(path)
    offenders = []
    for section in config.sections():
        for key in config[section]:
            if key in UNIT_ONLY and section != "Unit":
                offenders.append(f"{path.name}: [{section}] {key} -- only honoured in [Unit]")
            if key in SERVICE_ONLY and section != "Service":
                offenders.append(f"{path.name}: [{section}] {key} -- only honoured in [Service]")
    assert not offenders, "systemd will silently ignore:\n" + "\n".join(offenders)


def test_the_crash_loop_limit_is_actually_in_force() -> None:
    """The specific loss. Without these the unit retries forever and a crash
    loop is invisible -- which is the opposite of what the comment beside them
    claims."""
    config = parsed(COLLECTOR)
    assert config.has_option("Unit", "StartLimitIntervalSec")
    assert config.has_option("Unit", "StartLimitBurst")
    assert int(config["Unit"]["StartLimitBurst"]) >= 2


def test_restart_is_always_not_on_failure() -> None:
    """A collector that exits cleanly has still stopped collecting, and the data
    does not care why."""
    assert parsed(COLLECTOR)["Service"]["Restart"] == "always"


def test_the_service_runs_until_signalled() -> None:
    """`--duration 0`. A fixed duration would make every clean exit look like a
    restart and bury the restarts that mean something."""
    exec_start = parsed(COLLECTOR)["Service"]["ExecStart"]
    assert "collect-live" in exec_start
    assert "--duration 0" in exec_start


def test_shutdown_is_graceful_and_bounded() -> None:
    """SIGTERM is what the collector listens for: it finishes the poll it is in
    and seals the open segment. Sealing must not be interrupted, so the timeout
    is generous rather than tight."""
    service = parsed(COLLECTOR)["Service"]
    assert service["KillSignal"] == "SIGTERM"
    assert int(service["TimeoutStopSec"]) >= 30


def test_credentials_come_from_a_file_not_the_unit() -> None:
    """A unit file is world-readable. Nothing in these may carry a secret.

    Checked against DIRECTIVES, not against the text. An earlier version grepped
    the whole file for "Environment=" and failed on a comment explaining how to
    override one -- a test that cannot tell configuration from prose will
    eventually be worked around rather than satisfied.
    """
    text = COLLECTOR.read_text(encoding="utf-8")
    directives = [
        line.split("=", 1)[0]
        for line in text.splitlines()
        if "=" in line and not line.lstrip().startswith(("#", ";"))
    ]

    assert "EnvironmentFile" in directives
    for forbidden in ("DD_API_KEY=", "AIROPS_S3_SECRET", "AIROPS_S3_ACCESS_KEY_ID="):
        assert forbidden not in text, f"the unit carries {forbidden}"
    assert "Environment" not in directives, (
        "an inline Environment= directive can leak into `systemctl show`"
    )


def test_the_health_timer_reports_rather_than_restarts() -> None:
    """Deliberately not a watchdog. A full disk, an unreachable bucket and a
    stalled backlog are none of them fixed by restarting, and a watchdog would
    turn one problem into a restart loop on top of it."""
    timer = (UNITS / "airops-health.timer").read_text(encoding="utf-8")
    service = (UNITS / "airops-health.service").read_text(encoding="utf-8")

    assert "WatchdogSec" not in timer + service
    assert parsed(UNITS / "airops-health.service")["Service"]["Type"] == "oneshot"
    assert "Restart=" not in service, "a oneshot check must not restart itself"
