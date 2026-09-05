"""UI display semantics, checked from the same test run as everything else.

Two layers:

1. The JavaScript rules are executed by node's built-in test runner. Node ships
   on GitHub's runners and is present locally, so this is real coverage rather
   than an aspiration -- but it is skipped rather than failed where node is
   absent, since the Python pipeline does not otherwise need it.

2. A static guard on the anti-pattern itself. `value || 0` and `value ?? 0` are
   how a null becomes a confident zero on a screen, and no amount of unit
   testing catches one introduced in a new file. Grepping for it does.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI_DIR = Path("services/ui")
JS_TESTS = Path("tests/ui")


def test_javascript_display_rules() -> None:
    """Run the node test suite for services/ui/format.js."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed; JS display rules not exercised here")

    # Node 22 resolves a bare directory as a module rather than globbing it, so
    # the files are passed explicitly.
    files = sorted(str(p) for p in JS_TESTS.glob("*.test.mjs"))
    assert files, "no JS test files found; this check would pass vacuously"

    result = subprocess.run(
        [node, "--test", *files],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, f"node --test failed:\n{result.stdout}\n{result.stderr}"


# --- static guards -----------------------------------------------------------

# `x || 0`, `x ?? 0`, `Number(x) || 0` -- every shape of "turn absence into a
# number". Deliberately narrow: it targets coalescing to ZERO specifically,
# because coalescing to a string or an empty array is harmless here.
_ZERO_COALESCE = re.compile(r"(\|\||\?\?)\s*0(?![.\d])")


def ui_sources() -> list[Path]:
    return sorted(UI_DIR.glob("*.js"))


def test_there_are_ui_sources_to_check() -> None:
    """A guard that silently checks nothing is worse than no guard -- the
    import-linter taught this project that once already."""
    assert ui_sources(), "no UI sources found; the guards below would pass vacuously"


def strip_comments(line: str) -> str:
    """Drop a trailing line comment, leaving code.

    Needed because these files DOCUMENT the forbidden pattern in prose, and a
    guard that flags its own explanation is a guard nobody keeps. `://` is
    excluded so a URL is not mistaken for a comment start.
    """
    index = 0
    while (index := line.find("//", index)) != -1:
        if index > 0 and line[index - 1] == ":":
            index += 2
            continue
        return line[:index]
    return line


@pytest.mark.parametrize("path", ui_sources(), ids=lambda p: p.name)
def test_ui_never_coalesces_absence_to_zero(path: Path) -> None:
    """THE rule. A missing measurement must not be rendered as 0."""
    offenders = [
        f"{path}:{n}: {line.strip()}"
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if _ZERO_COALESCE.search(strip_comments(line))
    ]
    assert not offenders, "absence coalesced to zero:\n" + "\n".join(offenders)


def test_the_zero_coalesce_guard_actually_matches() -> None:
    """Proves the pattern has teeth rather than passing on everything."""
    assert _ZERO_COALESCE.search("const n = value || 0;")
    assert _ZERO_COALESCE.search("const n = value ?? 0;")
    assert _ZERO_COALESCE.search("x(a ||0)")
    # Not a coalesce to zero, and must not be flagged.
    assert not _ZERO_COALESCE.search("const n = value ?? null;")
    assert not _ZERO_COALESCE.search("if (a || b) {}")
    assert not _ZERO_COALESCE.search("const n = value ?? 0.5;")


def test_absent_values_have_their_own_style() -> None:
    """An absence must be visually distinguishable from a value. If the class
    exists in the markup but not the stylesheet, an em dash renders as ordinary
    text and reads like a measurement."""
    css = (UI_DIR / "style.css").read_text(encoding="utf-8")
    assert ".absent" in css
    assert "--absent" in css


def test_the_replay_banner_is_present() -> None:
    """The corpus is 2022. A viewer who mistakes it for live data misreads
    every number, so the banner is part of correctness, not decoration."""
    html = (UI_DIR / "index.html").read_text(encoding="utf-8").upper()
    assert "REPLAY" in html
    assert "NOT LIVE" in html


def test_every_screen_has_a_container() -> None:
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    for screen in ("screen-airport", "screen-flight", "screen-validation"):
        assert screen in html


def test_comment_stripping_keeps_code_and_drops_prose() -> None:
    """The stripper must not become a way to hide a real offender."""
    assert "b || 0" in strip_comments("const a = b || 0; // fine")
    assert strip_comments("// never write `|| 0` here").strip() == ""
    assert "https://x.y" in strip_comments('const u = "https://x.y"; // note')
