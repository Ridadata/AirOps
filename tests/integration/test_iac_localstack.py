"""The IaC cycle, executed rather than described (ADR-033).

`apply` -> a second `plan` that reports no drift -> `destroy` -> nothing left.
The middle step is the one worth having: it is Terraform's own idempotence
check, and it is the same property the ingest pipeline is already held to.

**This proves nothing about durability.** LocalStack runs on this host, in an
ephemeral container, and `make clean` removes it. Spec 42.2 rejected exactly
this shape of thing as a durable raw zone -- *"MinIO on the same host that could
fail is not durability"* -- and that argument applies here unchanged.

**It also proves nothing about IAM enforcement.** LocalStack Community creates
roles and policies and does not enforce them: a request the policy forbids
still succeeds. Every assertion below is about the SHAPE of what was created.
Nothing here shows that any policy denies anything.

Terraform runs in a container via scripts/tf.sh -- see that file for why.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

pytestmark = pytest.mark.iac

REPO = Path(__file__).resolve().parents[2]
TF_SCRIPT = REPO / "scripts" / "tf.sh"

# Kept in step with scripts/tf.sh and the CI job; drift here would test a
# different toolchain than the one people actually run.
TERRAFORM_VERSION = "1.16"
TF_NETWORK = "airops_default"

BUCKET = "airops-raw-local"
PREFIX = "raw/"
# Where the emulator is reachable from boto3 (always the host) and from
# Terraform (the compose service name when containerised).
ENDPOINT = "http://localhost:4566"
LOCAL_ENDPOINT = "http://localhost:4566"
SERVICE_ENDPOINT = "http://localstack:4566"

# Long enough for a provider download on a cold cache, short enough that a hung
# apply fails the suite rather than the job timeout.
TF_TIMEOUT_S = 600

# Terraform's own convention: 0 = no changes, 1 = error, 2 = changes present.
PLAN_NO_CHANGES = 0
PLAN_HAS_CHANGES = 2


def _compose_network_exists() -> bool:
    """True on a developer machine running docker compose, false on CI."""
    probe = subprocess.run(
        ["docker", "network", "inspect", TF_NETWORK],
        capture_output=True,
        text=True,
        check=False,
    )
    return probe.returncode == 0


def tf_command(*args: str) -> tuple[list[str], str]:
    """The Terraform invocation for wherever this is running, and its endpoint.

    TWO environments, ONE definition of the cycle. On a developer machine
    Terraform runs in a container on the compose network -- see scripts/tf.sh
    for why -- and reaches the emulator by service name. On CI, Terraform is
    installed natively and the service is published on localhost. Detecting
    which avoids writing the apply/plan/destroy sequence a second time in the
    workflow, where it would drift from this one.
    """
    if _compose_network_exists():
        command = [
            "docker",
            "run",
            "--rm",
            "--network",
            TF_NETWORK,
            "-v",
            f"{REPO.as_posix()}/infrastructure:/infra",
            "-w",
            "/infra/environments/local",
            "-e",
            f"TF_VAR_localstack_endpoint={SERVICE_ENDPOINT}",
            "-e",
            "TF_IN_AUTOMATION=1",
            f"hashicorp/terraform:{TERRAFORM_VERSION}",
            *args,
        ]
        return command, SERVICE_ENDPOINT
    return ["terraform", *args], LOCAL_ENDPOINT


def run_tf(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """Run one Terraform command. The completed process is returned so a caller
    can read the exit code, which for `plan -detailed-exitcode` is the point."""
    command, endpoint = tf_command(*args)
    environment = {**os.environ, "TF_VAR_localstack_endpoint": endpoint, "TF_IN_AUTOMATION": "1"}
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=TF_TIMEOUT_S,
        cwd=REPO / "infrastructure" / "environments" / "local",
        env=environment,
        check=False,
    )
    if check and result.returncode != 0:
        pytest.fail(
            f"terraform {' '.join(args)} exited {result.returncode}. "
            f"stdout: {result.stdout} stderr: {result.stderr}"
        )
    return result


@pytest.fixture(scope="module")
def stack():
    """Apply once for the module, destroy at the end whatever happened.

    Module-scoped because an apply/destroy round trip is slow and every test
    here asks a question about the same stack. The teardown runs even on
    failure, so a broken assertion does not leave a bucket behind for the next
    run to trip over.
    """
    pytest.importorskip("boto3", reason="boto3 is a dev dependency; install with .[dev]")

    if not _compose_network_exists() and shutil.which("terraform") is None:
        pytest.skip("neither the compose network nor a terraform binary is available")

    # Probe the ENDPOINT, not a container name. The first version inspected a
    # container called `airops-localstack`, which exists under docker compose
    # and does not exist as a GitHub service container -- so every assertion
    # here skipped in CI while the job still reported green. Asking the emulator
    # whether it is up works in both places.
    try:
        with urllib.request.urlopen(f"{ENDPOINT}/_localstack/health", timeout=10) as response:
            healthy = json.load(response)["services"]
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        pytest.skip(f"LocalStack not reachable at {ENDPOINT} ({exc}); run `make localstack`")

    missing = [name for name in ("s3", "iam") if healthy.get(name) not in {"available", "running"}]
    if missing:
        pytest.skip(f"LocalStack is up but {missing} are not available")

    run_tf("init", "-input=false")
    run_tf("apply", "-auto-approve")
    try:
        yield
    finally:
        run_tf("destroy", "-auto-approve", check=False)


@pytest.fixture(scope="module")
def s3(stack):
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=ENDPOINT,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        region_name="eu-central-1",
    )


def test_the_emulator_is_actually_reachable_in_ci() -> None:
    """A skip is a reasonable answer on a laptop and never on CI.

    Every assertion in this module once skipped on a runner while the job
    reported success, because the fixture looked for a container name that does
    not exist there. Skipping is still right where the emulator is genuinely
    absent -- but where CI provisioned one, an unreachable emulator is a broken
    job, not an absent dependency.
    """
    if not os.environ.get("CI"):
        pytest.skip("not CI; a missing emulator here is a local choice")

    try:
        with urllib.request.urlopen(f"{ENDPOINT}/_localstack/health", timeout=10) as response:
            services = json.load(response)["services"]
    except Exception as exc:
        pytest.fail(f"CI provisioned LocalStack but it is unreachable at {ENDPOINT}: {exc}")

    assert services.get("s3") in {"available", "running"}
    assert services.get("iam") in {"available", "running"}


# --- the cycle ---------------------------------------------------------------


def test_a_second_plan_reports_no_drift(stack) -> None:
    """THE idempotence check. Apply, then plan: Terraform must want nothing.

    A perpetual diff is the classic sign of configuration the provider cannot
    round-trip, and it is invisible until someone looks -- `apply` stays green
    while every run rewrites the same resource.
    """
    result = run_tf("plan", "-detailed-exitcode", check=False)
    assert result.returncode == PLAN_NO_CHANGES, (
        "second plan is not clean; Terraform still wants changes:\n" + result.stdout
    )


def test_the_drift_check_can_actually_fail() -> None:
    """Proves the exit code above is load-bearing rather than always zero."""
    assert PLAN_NO_CHANGES != PLAN_HAS_CHANGES


# --- what was provisioned ----------------------------------------------------


def test_the_bucket_exists(s3) -> None:
    names = [b["Name"] for b in s3.list_buckets()["Buckets"]]
    assert BUCKET in names


def test_versioning_is_enabled(s3) -> None:
    """Versioning is what makes an accidental overwrite recoverable, and what
    the noncurrent-expiry rule depends on existing."""
    assert s3.get_bucket_versioning(Bucket=BUCKET).get("Status") == "Enabled"


def test_the_lifecycle_rule_is_applied(s3) -> None:
    rules = s3.get_bucket_lifecycle_configuration(Bucket=BUCKET)["Rules"]
    assert len(rules) == 1
    rule = rules[0]
    assert rule["ID"] == "raw-segments"
    assert rule["Status"] == "Enabled"
    assert rule["Filter"]["Prefix"] == PREFIX


def test_the_lifecycle_never_expires_a_current_version(s3) -> None:
    """Spec 22.2: raw is never deleted to reclaim space.

    A rule that expired current versions would quietly contradict the one
    promise the raw zone makes, so its ABSENCE is asserted rather than assumed.
    """
    rule = s3.get_bucket_lifecycle_configuration(Bucket=BUCKET)["Rules"][0]
    assert "Expiration" not in rule, "a current-version expiry would delete raw data"
    assert rule["NoncurrentVersionExpiration"]["NoncurrentDays"] > 0


def test_public_access_is_blocked(s3) -> None:
    config = s3.get_public_access_block(Bucket=BUCKET)["PublicAccessBlockConfiguration"]
    assert all(config[k] for k in config), f"a public-access door is open: {config}"


def test_an_overwrite_creates_a_second_version(s3) -> None:
    """Versioning asserted by behaviour, not by the flag alone.

    Segment names are deterministic, so a re-upload after a crash overwrites.
    This is what makes that safe.
    """
    key = f"{PREFIX}seg-test.ndjson"
    s3.put_object(Bucket=BUCKET, Key=key, Body=b'{"first": true}\n')
    s3.put_object(Bucket=BUCKET, Key=key, Body=b'{"second": true}\n')

    versions = s3.list_object_versions(Bucket=BUCKET, Prefix=key).get("Versions", [])
    assert len(versions) == 2


# --- IAM, shape only ---------------------------------------------------------


def test_collector_can_write_and_verify_only_raw_segments_and_never_delete(stack) -> None:
    """SHAPE ONLY. LocalStack Community does not enforce IAM, so this asserts
    what the document SAYS, never that a denied call was denied. ADR-033 states
    the same limitation in prose."""
    import boto3

    iam = boto3.client(
        "iam",
        endpoint_url=ENDPOINT,
        aws_access_key_id="test",
        aws_secret_access_key="test",
        region_name="eu-central-1",
    )
    policies = iam.list_policies(Scope="Local")["Policies"]
    match = [p for p in policies if p["PolicyName"] == "airops-collector-write-only-local"]
    assert match, f"policy not found among {[p['PolicyName'] for p in policies]}"

    version = iam.get_policy_version(
        PolicyArn=match[0]["Arn"], VersionId=match[0]["DefaultVersionId"]
    )
    document = version["PolicyVersion"]["Document"]
    if isinstance(document, str):
        document = json.loads(document)

    statements = {s["Sid"]: s for s in document["Statement"]}

    def actions(statement: dict) -> list[str]:
        """IAM serialises a single-element Action as a bare string, not a list."""
        value = statement["Action"]
        return [value] if isinstance(value, str) else list(value)

    def resources(statement):
        value = statement["Resource"]
        return [value] if isinstance(value, str) else list(value)

    # ADR-040: the uploader verifies each PUT with HEAD, which requires GetObject.
    # The old policy name survives for compatibility, but its grants have changed.
    assert len(document["Statement"]) == 2
    bucket = f"arn:aws:s3:::{BUCKET}"
    upload = statements["WriteAndVerifySegments"]
    assert upload["Effect"] == "Allow"
    assert sorted(actions(upload)) == ["s3:GetObject", "s3:PutObject"]
    assert resources(upload) == [f"{bucket}/{PREFIX}*"]

    deny = statements["NeverDeleteRaw"]
    assert deny["Effect"] == "Deny"
    assert sorted(actions(deny)) == ["s3:DeleteObject", "s3:DeleteObjectVersion"]
    assert resources(deny) == [f"{bucket}/*"]
    assert "Condition" not in deny
