"""The `.env` loader.

Small, but it sits in front of every credential the process uses, so the rules
that matter are the ones about what it must NOT do: override a real environment
variable, invent a value from a malformed line, or turn an empty placeholder
into a present-but-blank credential.
"""

from __future__ import annotations

import os
from pathlib import Path

from airops.env import load, parse

# --- parsing ------------------------------------------------------------------


def test_a_simple_assignment() -> None:
    assert parse("AIROPS_S3_BUCKET=airops-raw") == {"AIROPS_S3_BUCKET": "airops-raw"}


def test_comments_and_blank_lines_are_ignored() -> None:
    text = "\n# a comment\n\nA=1\n   # indented comment\nB=2\n"
    assert parse(text) == {"A": "1", "B": "2"}


def test_an_export_prefix_is_tolerated() -> None:
    """What a shell user writes out of habit."""
    assert parse("export AIROPS_S3_REGION=auto") == {"AIROPS_S3_REGION": "auto"}


def test_surrounding_quotes_are_stripped() -> None:
    assert parse("A='x'\nB=\"y\"") == {"A": "x", "B": "y"}


def test_an_unpaired_quote_is_left_alone() -> None:
    """Removing it would silently change the value, and a secret that differs
    from what was pasted fails in a way nobody can debug."""
    assert parse('A="unclosed') == {"A": '"unclosed'}


def test_a_value_may_contain_equals_and_hash() -> None:
    """Base64 and generated secrets contain both. Splitting on every `=` or
    treating `#` as a comment mid-value would corrupt them."""
    assert parse("A=abc=def#ghi") == {"A": "abc=def#ghi"}


def test_a_line_without_an_assignment_is_skipped() -> None:
    """Skipped rather than guessed at. A malformed line becoming a variable with
    an empty value is worse than it being absent."""
    assert parse("not an assignment\nA=1") == {"A": "1"}


def test_an_empty_key_is_skipped() -> None:
    assert parse("=value\nA=1") == {"A": "1"}


# --- loading ------------------------------------------------------------------


def test_a_missing_file_is_not_an_error(tmp_path: Path) -> None:
    """The normal case in CI and in any deployed process."""
    assert load(tmp_path / "nope.env") == []


def test_values_reach_the_environment(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("AIROPS_TEST_VALUE", raising=False)
    path = tmp_path / ".env"
    path.write_text("AIROPS_TEST_VALUE=loaded\n", encoding="utf-8")

    assert load(path) == ["AIROPS_TEST_VALUE"]
    assert os.environ["AIROPS_TEST_VALUE"] == "loaded"


def test_the_real_environment_always_wins(tmp_path: Path, monkeypatch) -> None:
    """THE rule.

    A `.env` that could override an injected credential would be a way to change
    a deployed process's behaviour by leaving a file on disk. The file is a
    developer convenience; the environment is the authority.
    """
    monkeypatch.setenv("AIROPS_TEST_VALUE", "from-the-environment")
    path = tmp_path / ".env"
    path.write_text("AIROPS_TEST_VALUE=from-the-file\n", encoding="utf-8")

    assert load(path) == []
    assert os.environ["AIROPS_TEST_VALUE"] == "from-the-environment"


def test_override_is_available_but_off_by_default(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("AIROPS_TEST_VALUE", "from-the-environment")
    path = tmp_path / ".env"
    path.write_text("AIROPS_TEST_VALUE=from-the-file\n", encoding="utf-8")

    assert load(path, override=True) == ["AIROPS_TEST_VALUE"]
    assert os.environ["AIROPS_TEST_VALUE"] == "from-the-file"


def test_an_empty_value_is_treated_as_unset(tmp_path: Path, monkeypatch) -> None:
    """`.env.example` ships with `AIROPS_S3_ACCESS_KEY_ID=`. Copying it without
    filling that in must leave the variable genuinely absent, so the failure is
    "no credentials configured" rather than a baffling auth error."""
    monkeypatch.delenv("AIROPS_TEST_VALUE", raising=False)
    path = tmp_path / ".env"
    path.write_text("AIROPS_TEST_VALUE=\n", encoding="utf-8")

    assert load(path) == []
    assert "AIROPS_TEST_VALUE" not in os.environ


def test_only_names_are_returned(tmp_path: Path, monkeypatch) -> None:
    """The caller logs what was loaded. It must not be able to log a secret by
    doing so."""
    monkeypatch.delenv("AIROPS_TEST_SECRET", raising=False)
    path = tmp_path / ".env"
    path.write_text("AIROPS_TEST_SECRET=hunter2\n", encoding="utf-8")

    returned = load(path)
    assert returned == ["AIROPS_TEST_SECRET"]
    assert "hunter2" not in str(returned)


# --- the template itself ------------------------------------------------------

REPO = Path(__file__).resolve().parents[2]


def test_the_template_carries_no_values() -> None:
    """`.env.example` is committed. Every credential-ish entry in it must be
    empty, or a real secret reaches the repository the next time someone fills
    one in and forgets which file they were editing.
    """
    template = REPO / ".env.example"
    assert template.is_file()

    secretish = ("KEY", "SECRET", "TOKEN", "PASSWORD")
    offenders = [
        name
        for name, value in parse(template.read_text(encoding="utf-8")).items()
        if value and any(word in name.upper() for word in secretish)
    ]
    assert not offenders, f"the committed template holds values for: {offenders}"


def test_the_template_documents_every_variable_the_code_reads() -> None:
    """A variable the code reads but the template omits is one a newcomer
    discovers by reading source, which is how a setting ends up unset in a
    deployment nobody tested."""
    template = parse((REPO / ".env.example").read_text(encoding="utf-8"))
    required = {
        "AIROPS_S3_ENDPOINT",
        "AIROPS_S3_BUCKET",
        "AIROPS_S3_REGION",
        "AIROPS_S3_ACCESS_KEY_ID",
        "AIROPS_S3_SECRET_ACCESS_KEY",
        "OTEL_EXPORTER_OTLP_ENDPOINT",
    }
    assert required <= set(template)
