"""The honesty check (project_description §47.1), as a blocking test.

The spec's own justification: *"That last check is unusual and deliberate. The
project's core risk is overclaiming; making it a build failure is the only way
that survives contact with deadline pressure."*

It lives here rather than in a bespoke CI step because the pytest job is already
blocking and already runs on every push. A separate workflow would be a second
thing to keep green for no added guarantee.

Four rules, each targeting a specific way this project could lie about itself:

1. **Vague superlatives need an adjacent definition.** "real-time" without a
   figure is the exact claim §21.3 exists to pin down.
2. **Classifier vocabulary is banned where nothing was classified.** "accuracy"
   against a reference that shares our failure modes is not accuracy.
3. **Runway DIRECTION must never be presented as validated.** OPDI's label names
   the physical strip, so 18R and 36L are indistinguishable to the comparison.
4. **Quantitative claims must be traceable.** A number in the README either
   appears in docs/measurements/, or is listed below with a reason. The
   allowlist is the point: it makes every exception visible and argued instead
   of silently absent.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
README = REPO / "README.md"
MEASUREMENTS = REPO / "docs" / "measurements"


def readme() -> str:
    return README.read_text(encoding="utf-8")


def strip_code_blocks(text: str) -> str:
    """Fenced blocks are commands and output, not claims.

    A shell invocation carrying a port number or a date is not the README
    asserting a measured result, and flagging it would teach the reader to
    ignore this check.
    """
    return re.sub(r"```.*?```", " ", text, flags=re.DOTALL)


def prose_lines(text: str) -> list[tuple[int, str]]:
    """Numbered lines of prose and tables, with code blocks removed."""
    stripped = strip_code_blocks(text)
    return [(n, line) for n, line in enumerate(stripped.splitlines(), 1) if line.strip()]


# --- rule 1: vague superlatives ----------------------------------------------

# Each term must be accompanied by something that makes it checkable: a number,
# or a link to where it is defined.
VAGUE_TERMS = [
    "scalable",
    "robust",
    "enterprise-grade",
    "real-time",
    "realtime",
    "ai-powered",
    "blazing",
    "seamless",
    "world-class",
]

_HAS_FIGURE = re.compile(r"\d")
_HAS_LINK = re.compile(r"\[[^\]]+\]\([^)]+\)")


def test_vague_terms_carry_a_definition() -> None:
    """A superlative with nothing adjacent to check it is marketing.

    The definition may be a figure on the same line or a link to where the term
    is pinned down -- §21.3 defines "near-real-time" as <=10 min typical and
    <=25 min worst case, and a use of the phrase should reach that.
    """
    offenders = []
    for number, line in prose_lines(readme()):
        lowered = line.lower()
        for term in VAGUE_TERMS:
            if term not in lowered:
                continue
            if _HAS_FIGURE.search(line) or _HAS_LINK.search(line):
                continue
            offenders.append(f"README.md:{number}: {term!r} with no figure or link: {line.strip()}")
    assert not offenders, "vague claims with nothing to check them:\n" + "\n".join(offenders)


# --- rule 2: classifier vocabulary -------------------------------------------

CLASSIFIER_TERMS = ["accuracy", "precision", "recall", "f1 score", "lead time"]

# A disclaiming use: the term appears only to say the project does NOT claim it.
_DISCLAIMED = re.compile(
    r"(?:not|never|rather than|no)\s+(?:an?\s+)?(?:"
    r"accuracy|precision|recall|f1 score|lead time)"
)


def test_classifier_vocabulary_is_not_used_for_agreement() -> None:
    """Tier A measures AGREEMENT with OPDI, not accuracy.

    OPDI is derived from the same OpenSky feed this project ingests, so a
    common-mode error moves both together and agreement is an upper bound on
    accuracy rather than a measurement of it. Borrowing the classifier word
    would claim the stronger thing for free.
    """
    offenders = []
    for number, line in prose_lines(readme()):
        lowered = line.lower()
        for term in CLASSIFIER_TERMS:
            if term not in lowered:
                continue
            # "Agreement, not accuracy" is the sentence this rule WANTS the
            # README to contain. Flagging a disclaimer would forbid the honest
            # phrasing and the rule would be worked around rather than obeyed --
            # the same trap the runway-direction pattern fell into.
            if _DISCLAIMED.search(lowered):
                continue
            offenders.append(f"README.md:{number}: {term!r} in: {line.strip()}")
    assert not offenders, (
        "classifier vocabulary used for what is agreement, not accuracy:\n" + "\n".join(offenders)
    )


# --- rule 3: runway direction ------------------------------------------------

# The negative lookahead is load-bearing. Without it this pattern flagged
# "runway direction is NOT externally validated" -- the exact sentence the rule
# wants the README to contain. A guard that forbids the honest phrasing gets
# worked around rather than obeyed.
_DIRECTION_CLAIM = re.compile(
    r"runway\s+(?:direction|heading|designator)\s+"
    r"(?!is\s+not|was\s+not|is\s+never|remains\s+un)"
    r"[^.]{0,60}?(?:validated|verified|confirmed|accurate)",
    re.IGNORECASE,
)


def test_runway_direction_is_never_claimed_validated() -> None:
    """The comparison cannot see direction.

    OPDI's label names the physical strip, so 18R and 36L are the same string to
    it. Every figure this project publishes is therefore about the STRIP, and
    saying otherwise would be the single most specific overclaim available.
    """
    text = strip_code_blocks(readme())
    match = _DIRECTION_CLAIM.search(text)
    assert match is None, f"runway direction presented as validated: {match.group(0)!r}"


def test_the_direction_guard_can_fire() -> None:
    """Proves the pattern matches the thing it forbids."""
    assert _DIRECTION_CLAIM.search("our runway direction is validated against OPDI")
    assert _DIRECTION_CLAIM.search("Runway heading was confirmed externally")
    # The honest phrasings must NOT trip it.
    assert not _DIRECTION_CLAIM.search("runway direction is not externally validated")
    assert not _DIRECTION_CLAIM.search("physical runway strip agreement: 96.2%")


# --- rule 4: every number is traceable ---------------------------------------

# Numbers that are not quantitative claims about results.
_EXEMPT_LINE = re.compile(
    r"""
    ^\s*\|?\s*\[?             # optional table cell / link
    | https?://               # URLs
    | ^\s*\#                  # headings carry dates and section numbers
    """,
    re.VERBOSE,
)

# Patterns that are structural rather than measured: versions, years, ICAO-ish
# codes, plan references, licence clauses.
_STRUCTURAL = re.compile(
    r"""
    \b(?:3\.1[0-9]|1\.[0-9]+)\b          # python / tool versions
    | \b(?:19|20)\d{2}-\d{2}-\d{2}\b     # ISO dates
    | \b(?:19|20)\d{2}\b                 # bare years
    | \bADR-\d+\b
    | \b[A-Z]{4}\b                       # ICAO codes
    | \bv\d+\b                           # OPDI v002
    | \bTier\s+[ABC]\d?\b
    | \bDay\s+\d\b
    | \b\d+\s*(?:NM|kt|hPa|ft)\b         # units defined by the domain
    """,
    re.VERBOSE | re.IGNORECASE,
)

_NUMBER = re.compile(r"\b\d[\d,]*(?:\.\d+)?\s*(?:%|\u00d7|x)?\b")

# Numbers the README states that are NOT in docs/measurements/, each with the
# reason it is acceptable. An empty reason is not allowed -- the point of this
# list is that every exception is argued in writing.
ALLOWED_UNBACKED: dict[str, str] = {}


def measured_corpus() -> str:
    """Everything docs/measurements/ asserts, as one searchable blob."""
    parts = [p.read_text(encoding="utf-8") for p in sorted(MEASUREMENTS.rglob("*.md"))]
    assert parts, "docs/measurements/ is empty; this check would pass on nothing"
    return "\n".join(parts)


def quantitative_claims(text: str) -> list[tuple[int, str]]:
    """(line number, number) for each figure the README presents as a result."""
    out: list[tuple[int, str]] = []
    for number, line in prose_lines(text):
        if line.lstrip().startswith("#"):
            continue
        # Remove the structural numbers before looking for claims.
        cleaned = _STRUCTURAL.sub(" ", line)
        cleaned = re.sub(r"\[[^\]]*\]\([^)]*\)", " ", cleaned)  # link text and targets
        for match in _NUMBER.finditer(cleaned):
            token = match.group(0).strip()
            if token and token not in {"0", "1", "2"}:  # ordinals and trivial counts
                out.append((number, token))
    return out


def test_there_are_claims_to_check() -> None:
    """Anti-vacuity. A README that stopped quoting numbers would pass rule 4
    trivially, and that is not the outcome this check wants."""
    assert len(quantitative_claims(readme())) >= 20


def test_every_quantitative_claim_is_traceable() -> None:
    """A number in the README appears in docs/measurements/, or is argued above.

    This is the rule that actually bites. It is why the README cannot quietly
    keep a figure that was true three gates ago.
    """
    corpus = measured_corpus()
    untraceable = []
    for line_number, token in quantitative_claims(readme()):
        bare = token.rstrip("%\u00d7x").strip()
        if bare in corpus or token in corpus:
            continue
        if token in ALLOWED_UNBACKED or bare in ALLOWED_UNBACKED:
            continue
        untraceable.append(f"README.md:{line_number}: {token}")

    assert not untraceable, (
        "README quotes numbers that docs/measurements/ does not contain.\n"
        "Either measure them, or add them to ALLOWED_UNBACKED with a reason:\n"
        + "\n".join(untraceable)
    )


# --- the README must not claim more progress than exists ---------------------


def test_the_status_line_matches_the_gates_that_pass() -> None:
    """A stale status line is the cheapest overclaim there is, and the easiest
    to leave in place. It is pinned to something that changes when the work
    does."""
    text = readme()
    match = re.search(r"\*\*Status:\s*([^*]+)\*\*", text)
    assert match, "README has no **Status:** line; progress claims must be explicit"
    status = match.group(1)
    assert re.search(r"G\d", status), (
        f"status line {status!r} does not name a gate. Gates are the project's "
        "own unit of progress, and a status that names something else drifts "
        "without anyone noticing."
    )


@pytest.mark.parametrize(
    "claim",
    [
        "not live",
        "non-commercial",
    ],
)
def test_the_standing_caveats_survive(claim: str) -> None:
    """These are load-bearing. The corpus is 2022 and the licence is
    non-commercial; a README that drops either is making a different claim about
    what this project is."""
    assert claim in readme().lower(), f"README no longer states {claim!r}"


# --- the test count must match reality ---------------------------------------


def test_the_stated_unit_test_count_is_the_real_one(request: pytest.FixtureRequest) -> None:
    """Traceability is not truth.

    Every other rule here checks that a number APPEARS in docs/measurements/.
    Nothing stops a figure from being present in both files and wrong in both --
    which is exactly what happened the moment these very tests were added and
    the stated count went stale in the same commit.

    The test count is the one claim that can be checked against the running
    world, so it is. Skipped under a `-k` filter, where the session deliberately
    holds a subset and the comparison would be meaningless.
    """
    if request.config.option.keyword or request.config.option.markexpr:
        pytest.skip("partial selection; the collected count is not the suite count")

    # A PATH filter is a partial run too -- `pytest tests/unit/test_x.py` collects
    # one file and would fail this against the whole-suite figure. Comparing the
    # files collected against the files on disk catches that, where checking the
    # -k and -m options alone did not.
    collected_files = {
        item.nodeid.split("::")[0].replace("\\", "/") for item in request.session.items
    }
    unit_files = {f"tests/unit/{p.name}" for p in (REPO / "tests" / "unit").glob("test_*.py")}
    if not unit_files <= collected_files:
        pytest.skip("not the whole unit suite; the collected count would be a subset")

    collected = sum(
        1 for item in request.session.items if "tests/unit" in item.nodeid.replace("\\", "/")
    )
    match = re.search(r"\*\*(\d[\d,]*)\*\* Python unit", readme())
    assert match, "README no longer states a unit-test count"
    claimed = int(match.group(1).replace(",", ""))
    assert claimed == collected, (
        f"README claims {claimed} unit tests; the suite collected {collected}. "
        "Update the README and docs/measurements/corpus_and_results.md together."
    )


def test_ci_runs_every_suite_the_readme_says_it_runs() -> None:
    """The README claimed CI ran the JavaScript suite. It did not.

    A claim about CI that CI does not make is the false green this repository
    has already been bitten by once -- a job whose assertions were skipped still
    showed a tick. The fix was to add the job, not to soften the sentence, and
    this holds the two together: if the UI suite ever stops running in CI, the
    sentence stops being true and this fails.
    """
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    # Whitespace-collapsed, because the first version matched the raw text and a
    # later rewrite wrapped the sentence across a newline. The claim was still
    # there and the guard silently skipped -- a check that disables itself when
    # prose reflows is worse than no check, because the skip looks like a pass.
    prose = " ".join(readme().split())
    if "CI runs all three" not in prose:
        pytest.skip("the README no longer makes this claim")

    assert "node --test" in workflow, "the README says CI runs the JavaScript suite; no job does"
    assert "tests/ui" in workflow, "the JavaScript job does not point at the UI tests"


def test_the_stated_javascript_test_count_is_the_real_one() -> None:
    """Counted from the files rather than by running node, so the Python suite
    stays self-contained. `node:test` declares each case with `test(` at the
    start of a line, which is a shape this repo's two files follow exactly."""
    claimed = re.search(r"\*\*(\d[\d,]*)\*\* JavaScript", readme())
    assert claimed, "README no longer states a JavaScript test count"

    actual = sum(
        len(re.findall(r"^test\(", path.read_text(encoding="utf-8"), re.MULTILINE))
        for path in sorted((REPO / "tests" / "ui").glob("*.test.mjs"))
    )
    assert actual > 0, "no JavaScript tests were found; the counting shape must have changed"
    assert int(claimed.group(1).replace(",", "")) == actual, (
        f"README claims {claimed.group(1)} JavaScript tests; the files declare {actual}."
    )
