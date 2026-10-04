"""The guards that keep Terraform away from the raw zone.

`airops-raw` holds the only copy of every observation collected so far. The
configuration that manages it is written so that destroying it takes several
deliberate mistakes rather than one, and these tests are what stop those
protections being removed by a later edit that looked harmless.

Read as HCL text rather than parsed: Terraform's syntax has no stable Python
parser, and the properties worth asserting here are coarse enough that presence
and absence are the whole question.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
ENVIRONMENTS = REPO / "infrastructure" / "environments"
REAL = ENVIRONMENTS / "r2"
PROBE = ENVIRONMENTS / "r2-probe"
RUNNER = REPO / "scripts" / "tf-r2.sh"

RAW_BUCKET = "airops-raw"


def hcl(directory: Path) -> str:
    """Every .tf file in one environment, concatenated."""
    files = sorted(directory.glob("*.tf"))
    assert files, f"no Terraform found in {directory}"
    return "\n".join(f.read_text(encoding="utf-8") for f in files)


def directives(text: str) -> list[str]:
    """Non-comment `key = value` lines, so prose cannot satisfy or break a test."""
    out = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "//")):
            continue
        if "=" in stripped:
            out.append(stripped)
    return out


# --- the two environments stay separate -------------------------------------


def test_the_real_and_probe_environments_are_separate_directories() -> None:
    """THE safety property, and the reason it is a directory split rather than a
    flag: a `terraform destroy` in the probe cannot reach the raw bucket because
    the raw bucket is not in that state. Nothing has to be read or remembered
    for that to hold."""
    assert REAL.is_dir()
    assert PROBE.is_dir()
    assert REAL != PROBE


def test_the_probe_environment_never_mentions_the_raw_bucket() -> None:
    """The environment whose whole purpose is to be destroyed must not know the
    name of the one that must not be."""
    text = hcl(PROBE)
    assert RAW_BUCKET not in text, "the disposable environment references the raw zone"


def test_the_probe_bucket_name_is_validated() -> None:
    """A mistyped variable would otherwise point the destroy proof at whatever
    was typed. The validation turns that into a plan-time error."""
    text = hcl(PROBE)
    assert "validation {" in text
    assert "airops-iac-probe-" in text
    assert 'startswith(var.probe_bucket_name, "airops-iac-probe-")' in text


# --- the raw zone cannot be destroyed ---------------------------------------


def test_the_raw_bucket_prevents_destroy() -> None:
    """Terraform errors rather than prompting. A prompt is something somebody
    hurries past; an error is not."""
    assert "prevent_destroy = true" in hcl(REAL)


def test_nothing_enables_force_destroy_on_the_raw_bucket() -> None:
    """`cloudflare_r2_bucket` has no such argument today. If a future provider
    version adds one, this fails rather than letting it be set quietly."""
    for line in directives(hcl(REAL)):
        assert not re.match(r"force_destroy\s*=\s*true", line), (
            f"force_destroy enabled in the real environment: {line}"
        )


def test_the_runner_refuses_destroy_in_the_real_environment() -> None:
    """A third layer, where the error message can explain why. The guard is in
    the script rather than only in the resource so the refusal arrives before
    Terraform is even started."""
    text = RUNNER.read_text(encoding="utf-8")
    assert "REFUSED" in text
    assert 'if [ "$arg" = "destroy" ]' in text
    assert "r2-probe" in text, "the refusal must say where destroy does belong"


# --- the lifecycle resource cannot overwrite silently -----------------------


def test_the_lifecycle_resource_is_off_by_default() -> None:
    """`cloudflare_r2_bucket_lifecycle` cannot be imported, so enabling it makes
    Terraform CREATE a configuration that replaces whatever rules the bucket
    already has. On a bucket holding the only copy of the data, a resource that
    can only overwrite is not something to default to on."""
    text = hcl(REAL)
    assert "count = var.manage_lifecycle ? 1 : 0" in text
    match = re.search(r'variable "manage_lifecycle".*?default\s*=\s*(\w+)', text, re.DOTALL)
    assert match, "manage_lifecycle has no default"
    assert match.group(1) == "false", "manage_lifecycle must default to false"


def test_the_lifecycle_rule_never_deletes() -> None:
    """§22.2: raw is never deleted to reclaim space. The provider offers
    `delete_objects_transition`; this configuration declines it, and the absence
    is a policy rather than an oversight."""
    text = hcl(REAL)
    assert "storage_class_transitions" in text, "the transition rule is missing entirely"
    assert "delete_objects_transition" not in [d.split("=")[0].strip() for d in directives(text)]
    # Belt and braces: the phrase must not appear as a configured block either.
    assert not re.search(r"^\s*delete_objects_transition\s*=", text, re.M)


def test_the_transition_age_is_in_seconds_not_days() -> None:
    """R2 takes an age in SECONDS where S3 takes days. A silent factor-of-86,400
    error would move objects to cold storage thirty seconds after upload instead
    of thirty days."""
    text = hcl(REAL)
    assert "24 * 60 * 60" in text, "the days-to-seconds conversion is missing"


# --- no credential is committed or even referenced --------------------------


@pytest.mark.parametrize("directory", [REAL, PROBE], ids=["r2", "r2-probe"])
def test_the_api_token_is_never_referenced_in_hcl(directory: Path) -> None:
    """The provider reads CLOUDFLARE_API_TOKEN from the environment itself, so
    naming it in HCL would only create somewhere for it to leak: a variable can
    be echoed by `terraform console`, written into a .tfvars file, or captured
    in a plan file.

    Checked against DIRECTIVES. `providers.tf` names the variable in a comment
    precisely in order to explain why nothing reads it, and a test that cannot
    tell configuration from the prose explaining it would forbid documenting the
    decision at all. That mistake has already been made twice in this
    repository; the third time it is a lesson rather than a surprise.
    """
    for line in directives(hcl(directory)):
        assert "CLOUDFLARE_API_TOKEN" not in line, f"the token is referenced: {line}"
        assert not re.match(r"api_token\s*=", line), (
            f"the provider block takes a token argument: {line}"
        )


@pytest.mark.parametrize("directory", [REAL, PROBE], ids=["r2", "r2-probe"])
def test_no_secret_shaped_value_is_committed(directory: Path) -> None:
    """Nothing in these files may carry a credential, including a default."""
    text = hcl(directory)
    for forbidden in ("AIROPS_S3_SECRET", "AIROPS_S3_ACCESS_KEY_ID", "DD_API_KEY"):
        assert forbidden not in text
    # A 32+ character hex run would be an account id or a key left behind.
    leaked = [d for d in directives(text) if re.search(r"[0-9a-f]{32,}", d, re.IGNORECASE)]
    assert not leaked, f"a long hex literal is committed: {leaked}"


def test_the_account_id_has_no_default() -> None:
    """Account-specific, so a default would either be wrong for everyone else or
    be this account's id committed to a public repository."""
    text = hcl(REAL)
    match = re.search(r'variable "account_id"\s*\{(.*?)\n\}', text, re.DOTALL)
    assert match, "account_id variable not found"
    # Directives, not prose: the description says in words that there is no
    # default, and the first version of this test failed on that sentence.
    assert not any(re.match(r"default\s*=", line) for line in directives(match.group(1))), (
        "account_id must not have a default"
    )


# --- CI sees these files ----------------------------------------------------


def test_ci_validates_both_real_environments() -> None:
    """A configuration nothing validates drifts into being unparseable, and the
    first person to find out is whoever next needs it in a hurry."""
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "r2 r2-probe" in workflow or ("r2-probe" in workflow and "validate" in workflow)
    assert "-backend=false" in workflow, "init in CI must not look for operator state"
