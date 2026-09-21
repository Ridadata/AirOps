#!/usr/bin/env bash
# Terraform, in a container, against the LocalStack fixture.
#
# Containerised rather than invoked from PATH for two reasons:
#
#   1. The toolchain version is pinned identically here and in CI, so a plan
#      that is clean locally cannot differ because someone's Terraform is newer.
#
#   2. On the development machine, a local security product intercepts loopback
#      TLS and breaks Terraform's plugin handshake -- the provider fails with
#      "certificate signed by unknown authority" before it can answer a single
#      call. Inside a container the loopback is the container's own and the
#      handshake completes. Same family of problem as the outbound-TLS runbook,
#      different layer.
#
# The endpoint is the compose service name, not localhost: this runs on the
# compose network, where `localstack` resolves and `127.0.0.1` is the container.
set -euo pipefail

TERRAFORM_VERSION="${TERRAFORM_VERSION:-1.16}"
NETWORK="${TF_NETWORK:-airops_default}"
ENVIRONMENT="${TF_ENVIRONMENT:-local}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
# pwd -W yields a Windows path (C:/...) under Git Bash, which is what the Docker
# daemon needs for a bind mount. Elsewhere plain pwd is already right.
REPO_ROOT="$(pwd -W 2>/dev/null || pwd)"

# Git Bash rewrites container-absolute paths into Windows ones without this.
export MSYS_NO_PATHCONV=1

exec docker run --rm \
  --network "${NETWORK}" \
  -v "${REPO_ROOT}/infrastructure:/infra" \
  -w "/infra/environments/${ENVIRONMENT}" \
  -e TF_VAR_localstack_endpoint="${TF_ENDPOINT:-http://localstack:4566}" \
  -e TF_IN_AUTOMATION=1 \
  "hashicorp/terraform:${TERRAFORM_VERSION}" "$@"
