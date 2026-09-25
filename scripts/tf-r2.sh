#!/usr/bin/env bash
# Terraform against REAL Cloudflare R2, in a container.
#
# Containerised for the same reason as scripts/tf.sh: the toolchain version is
# pinned, and a local security product on this machine breaks Terraform's plugin
# gRPC handshake over loopback.
#
# SAFETY. This script refuses to run `destroy` in the `r2` environment. That
# environment manages the raw zone, which holds the only copy of every
# observation collected so far; `prevent_destroy` on the resource would already
# stop it, and this stops it one layer earlier where the error message can
# explain why. Destroy is for `r2-probe`, whose whole purpose is to be destroyed.
#
#   CLOUDFLARE_API_TOKEN=... scripts/tf-r2.sh r2       plan
#   CLOUDFLARE_API_TOKEN=... scripts/tf-r2.sh r2-probe apply -auto-approve
set -euo pipefail

TERRAFORM_VERSION="${TERRAFORM_VERSION:-1.16}"
ENVIRONMENT="${1:?usage: tf-r2.sh <r2|r2-probe> <terraform args...>}"
shift

case "$ENVIRONMENT" in
  r2|r2-probe) ;;
  *) echo "unknown environment '$ENVIRONMENT' (expected r2 or r2-probe)" >&2; exit 2 ;;
esac

if [ "$ENVIRONMENT" = "r2" ]; then
  for arg in "$@"; do
    if [ "$arg" = "destroy" ]; then
      cat >&2 <<'REFUSED'
REFUSED: `destroy` in the r2 environment.

That environment manages airops-raw, which holds the only copy of every
observation collected so far. The destroy proof DoD 14 asks for belongs in
r2-probe, which exists to be destroyed and shares no state with this one:

    scripts/tf-r2.sh r2-probe destroy
REFUSED
      exit 1
    fi
  done
fi

: "${CLOUDFLARE_API_TOKEN:?set CLOUDFLARE_API_TOKEN (needs: Workers R2 Storage Write)}"

cd "$(dirname "${BASH_SOURCE[0]}")/.."
REPO_ROOT="$(pwd -W 2>/dev/null || pwd)"
export MSYS_NO_PATHCONV=1

# The token is passed as an environment variable and never as an argument, so it
# cannot appear in this machine's process list.
docker run --rm -i \
  -v "${REPO_ROOT}:/work" \
  -w "/work/infrastructure/environments/${ENVIRONMENT}" \
  -e CLOUDFLARE_API_TOKEN \
  -e TF_VAR_account_id="${CLOUDFLARE_ACCOUNT_ID:-}" \
  -e TF_VAR_probe_bucket_name="${AIROPS_PROBE_BUCKET:-}" \
  "hashicorp/terraform:${TERRAFORM_VERSION}" "$@"
