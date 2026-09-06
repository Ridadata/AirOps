"""UI display semantics, checked from the same test run as everything else.

Three layers:

1. The JavaScript display rules are executed by node's built-in test runner.
   Node ships on GitHub's runners and is present locally, so this is real
   coverage rather than an aspiration -- but it is skipped rather than failed
   where node is absent, since the Python pipeline does not otherwise need it.

2. Static guards on the anti-patterns themselves. `value || 0` is how a null
   becomes a confident zero on a screen, and no amount of unit testing catches
   one introduced in a new file. Grepping for it does.

3. A resolver that follows every asset href and import specifier to a real
   file. This is the guard whose absence would have been most expensive: with
   the UI split across thirteen modules, deleting one and forgetting to update
   its importer leaves the entire page blank while every other assertion here
   stays green.

EVERY glob below is recursive AND has a count floor. A non-recursive glob after
a directory split is the classic way a guard keeps passing while checking almost
nothing.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

# Anchored on the repository, not the working directory: these run from CI, from
# an IDE and from a subdirectory, and a CWD-relative path silently finds nothing
# in two of those three.
REPO = Path(__file__).resolve().parents[2]
UI_DIR = REPO / "services" / "ui"
JS_TESTS = REPO / "tests" / "ui"

# Floors, so a future move cannot quietly empty these collections.
MIN_UI_SOURCES = 10
MIN_JS_TEST_FILES = 1
MIN_STYLESHEETS = 3


def ui_sources() -> list[Path]:
    """Every UI module, at any depth."""
    return sorted(UI_DIR.rglob("*.js"))


def js_test_files() -> list[Path]:
    return sorted(JS_TESTS.rglob("*.test.mjs"))


# --- the JavaScript suite ----------------------------------------------------


def test_javascript_display_rules() -> None:
    """Run the node test suite for the UI's display rules."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed; JS display rules not exercised here")

    files = [str(p) for p in js_test_files()]
    assert len(files) >= MIN_JS_TEST_FILES, "no JS test files found; this would pass on nothing"

    result = subprocess.run(
        [node, "--test", *files],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        cwd=REPO,
    )
    assert result.returncode == 0, f"node --test failed:\n{result.stdout}\n{result.stderr}"


# --- absence is never zero ---------------------------------------------------

# `x || 0`, `x ?? 0`, and the compound-assignment forms. Narrow on purpose: it
# targets coalescing to ZERO, because coalescing to a string or an empty array
# is harmless here.
_ZERO_COALESCE = re.compile(r"(\|\|=?|\?\?=?)\s*0(?![.\d])")


def strip_comments(source: str) -> str:
    """Remove comments before scanning for the anti-pattern.

    Necessary because these files DOCUMENT the forbidden pattern in prose, and a
    guard that flags its own explanation is a guard someone will weaken. Block
    comments are stripped too: the module headers here are JSDoc, and the first
    one to mention the rule would otherwise fail the build.

    A mid-line `/* note */ || 0` still gets caught, so this is strictly stronger
    than the line-comment-only version it replaces.
    """
    source = re.sub(r"/\*.*?\*/", " ", source, flags=re.DOTALL)
    out = []
    for line in source.splitlines():
        index = 0
        while (index := line.find("//", index)) != -1:
            # `://` is a URL, not a comment.
            if index > 0 and line[index - 1] == ":":
                index += 2
                continue
            line = line[:index]
            break
        out.append(line)
    return "\n".join(out)


def test_there_are_enough_ui_sources_to_check() -> None:
    """A guard that silently checks nothing is worse than no guard."""
    found = ui_sources()
    assert len(found) >= MIN_UI_SOURCES, (
        f"expected at least {MIN_UI_SOURCES} UI modules, found {len(found)}: "
        "the glob is probably no longer matching the tree"
    )


@pytest.mark.parametrize("path", ui_sources(), ids=lambda p: p.relative_to(UI_DIR).as_posix())
def test_ui_never_coalesces_absence_to_zero(path: Path) -> None:
    """THE rule. A missing measurement must not be rendered as 0."""
    offenders = [
        f"{path.relative_to(REPO).as_posix()}:{n}: {line.strip()}"
        for n, line in enumerate(strip_comments(path.read_text(encoding="utf-8")).splitlines(), 1)
        if _ZERO_COALESCE.search(line)
    ]
    assert not offenders, "absence coalesced to zero:\n" + "\n".join(offenders)


def test_the_zero_coalesce_guard_actually_matches() -> None:
    """Proves the pattern has teeth rather than passing on everything."""
    assert _ZERO_COALESCE.search("const n = value || 0;")
    assert _ZERO_COALESCE.search("const n = value ?? 0;")
    assert _ZERO_COALESCE.search("x(a ||0)")
    assert _ZERO_COALESCE.search("total ||= 0;")
    assert _ZERO_COALESCE.search("total ??= 0;")
    # Not coalescing to zero, and must not be flagged.
    assert not _ZERO_COALESCE.search("const n = value ?? null;")
    assert not _ZERO_COALESCE.search("if (a || b) {}")
    assert not _ZERO_COALESCE.search("const n = value ?? 0.5;")


def test_comment_stripping_keeps_code_and_drops_prose() -> None:
    """The stripper must not become a way to hide a real offender."""
    assert "b || 0" in strip_comments("const a = b || 0; // fine")
    assert strip_comments("// never write `|| 0` here").strip() == ""
    assert strip_comments("/** never write `|| 0` here */").strip() == ""
    assert "https://x.y" in strip_comments('const u = "https://x.y"; // note')
    # A comment must not hide code that follows it on the same line.
    assert "b || 0" in strip_comments("const a = /* note */ b || 0;")


# --- styling of absence ------------------------------------------------------


def linked_stylesheets() -> list[Path]:
    """The stylesheets index.html actually loads.

    Read from the document rather than globbing the directory. A glob would pass
    on a stylesheet nothing links -- precisely the failure this guard exists to
    catch, since an unreachable `.absent` rule means an em dash renders in body
    colour and reads like a measurement.
    """
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    hrefs = re.findall(r'<link[^>]+rel="stylesheet"[^>]+href="([^"]+)"', html)
    return [UI_DIR / h.removeprefix("/ui/") for h in hrefs]


def test_absent_values_have_their_own_style() -> None:
    """An absence must be visually distinguishable from a value."""
    sheets = linked_stylesheets()
    assert len(sheets) >= MIN_STYLESHEETS, "no stylesheets linked; this would pass on nothing"
    for sheet in sheets:
        assert sheet.exists(), f"index.html links {sheet}, which does not exist"
    css = "\n".join(s.read_text(encoding="utf-8") for s in sheets)
    assert ".absent" in css
    assert "--absent" in css


def test_stylesheets_are_linked_not_imported() -> None:
    """`@import` chaining would hide stylesheets from the guard above.

    A constraint on the CSS, not a preference: if base.css pulled in the others,
    `linked_stylesheets()` would see one file and the check would quietly shrink.
    """
    for sheet in linked_stylesheets():
        assert "@import" not in sheet.read_text(encoding="utf-8"), (
            f"{sheet.name} uses @import; link it from index.html instead"
        )


# --- the shell's non-negotiable markup ---------------------------------------


def test_the_historical_status_is_in_static_markup() -> None:
    """The corpus is 2022. A viewer who mistakes it for live data misreads every
    number, so the statement must survive a JavaScript exception -- which means
    it has to be in the document, not rendered by a module.

    The full-width alert strip was replaced by a designed status pill in the
    hero, but that pill is drawn by `shell.js`. The GUARANTEE therefore moved to
    the footer rather than being dropped with the banner: what is asserted here
    is the property, not the old markup.
    """
    html = (UI_DIR / "index.html").read_text(encoding="utf-8").upper()
    assert "HISTORICAL" in html, "no static statement that this data is historical"
    assert "NOT LIVE" in html, "no static statement that this data is not live"
    assert "NOT OPERATIONAL" in html


def test_the_hero_status_pill_exists_alongside_it() -> None:
    """The visible treatment is the pill; the footer is the fallback. Both must
    be present, or the redesign has either lost the honesty or lost the
    prominence."""
    shell = (UI_DIR / "shell.js").read_text(encoding="utf-8")
    assert "status-pill" in shell
    assert "Historical OpenSky data" in shell

    styled = any(
        ".status-pill" in sheet.read_text(encoding="utf-8") for sheet in linked_stylesheets()
    )
    assert styled, "the pill has no styling; it would read as plain text"


def test_every_screen_has_a_static_container() -> None:
    html = (UI_DIR / "index.html").read_text(encoding="utf-8")
    for screen in ("screen-airport", "screen-flight", "screen-validation"):
        assert f'id="{screen}"' in html


def test_hidden_actually_hides() -> None:
    """`.page` sets `display: flex`, which beats the `hidden` attribute's default
    from the UA stylesheet. Without an explicit override the two inactive screens
    stay in flow as empty padded boxes -- a band of dead space under the hero on
    every page, which is exactly what happened."""
    css = "\n".join(s.read_text(encoding="utf-8") for s in linked_stylesheets())
    assert re.search(r"\[hidden\]\s*\{[^}]*display:\s*none", css), (
        "no [hidden] { display: none } rule; an author display rule beats the UA default"
    )


# --- everything the page loads must exist ------------------------------------


def _document_references() -> list[tuple[Path, str]]:
    """(referrer, url) for every asset the HTML pulls in."""
    html_path = UI_DIR / "index.html"
    html = html_path.read_text(encoding="utf-8")
    return [(html_path, u) for u in re.findall(r'(?:src|href)="(/ui/[^"]+)"', html)]


def _module_asset_references() -> list[tuple[Path, str]]:
    """(referrer, url) for every `/ui/...` asset a module names in a string.

    The resolver below already followed hrefs in the HTML and import specifiers
    between modules, but an asset referenced from JavaScript sat in neither set.
    The navbar logo is exactly that: delete the file and the brand becomes a
    broken-image icon while every assertion here stays green -- the same shape of
    hole the resolver was written to close, one layer further in.
    """
    out: list[tuple[Path, str]] = []
    for path in ui_sources():
        source = strip_comments(path.read_text(encoding="utf-8"))
        for url in re.findall(r"/ui/[A-Za-z0-9._/-]+", source):
            out.append((path, url))
    return out


def _module_imports() -> list[tuple[Path, str]]:
    """(importer, specifier) for every static and dynamic ES import."""
    out: list[tuple[Path, str]] = []
    pattern = re.compile(r"""(?:from|import)\s*\(?\s*["']([^"']+)["']""")
    for path in ui_sources():
        for spec in pattern.findall(strip_comments(path.read_text(encoding="utf-8"))):
            if spec.startswith((".", "/")):
                out.append((path, spec))
    return out


def _resolve(referrer: Path, spec: str) -> Path:
    if spec.startswith("/ui/"):
        return UI_DIR / spec.removeprefix("/ui/")
    return (referrer.parent / spec).resolve()


def test_every_reference_resolves_to_a_real_file() -> None:
    """Nothing else in this suite follows a path.

    Delete a module, forget the importer, and the browser 404s the entry point:
    the page renders a header, a banner and three empty sections while every
    other assertion here passes. The blast radius is "the whole UI is dead" and
    the detection was "someone opens a browser".

    Case is compared explicitly against the directory listing, because
    `Path.exists()` is case-insensitive on Windows and CI runs on Linux -- so
    `runway-Diagram.js` would pass locally and 404 in production.
    """
    references = _document_references() + _module_imports() + _module_asset_references()
    assert len(references) >= 16, "suspiciously few references; the scan is probably broken"

    broken: list[str] = []
    for referrer, spec in references:
        target = _resolve(referrer, spec)
        parent = target.parent
        if not parent.is_dir() or target.name not in os.listdir(parent):
            broken.append(f"{referrer.relative_to(REPO).as_posix()} -> {spec}")
    assert not broken, "unresolvable references (missing file or wrong case):\n" + "\n".join(broken)


def test_the_resolver_would_catch_a_broken_reference() -> None:
    """Proves the check above can fail."""
    missing = _resolve(UI_DIR / "index.html", "/ui/does-not-exist.js")
    assert missing.name not in os.listdir(missing.parent)


def test_ui_modules_use_the_js_extension() -> None:
    """`.mjs` under services/ui would be served with an unmapped MIME type on
    Windows, and the browser refuses a module script it cannot type."""
    assert not list(UI_DIR.rglob("*.mjs")), "use .js for served modules"
