#!/usr/bin/env bash
# No provider initialization, network calls or credentials unless explicitly enabled.
set -euo pipefail
cd "$(dirname "$0")/.."
src=infrastructure/environments/r2-probe
for file in main.tf versions.tf providers.tf .terraform.lock.hcl; do
  test -s "$src/$file" || { echo "Missing $src/$file" >&2; exit 1; }
done
if [[ $# == 0 ]]; then
  echo "Offline preflight only. No provider calls."
  echo "Live sequence: fresh state -> create one empty probe -> no drift -> destroy -> check state."
  exit 0
fi
if [[ $# != 1 || $1 != --run-disposable-probe ]]; then
  echo "Usage: bash scripts/check-r2-probe.sh [--run-disposable-probe]" >&2
  exit 2
fi
[[ ${CLOUDFLARE_ACCOUNT_ID:-} =~ ^[[:xdigit:]]{32}$ ]] || { echo "Invalid account ID" >&2; exit 2; }
: "${CLOUDFLARE_API_TOKEN:?Provide a scoped management token through the environment}"
command -v terraform >/dev/null
# Do not inherit another root's workspace, state paths, command flags or variables.
while read -r key; do
  case "$key" in TF_*|CLOUDFLARE_API_KEY|CLOUDFLARE_EMAIL) unset "$key";; esac
done < <(compgen -e)
umask 077
work=$(mktemp -d "${TMPDIR:-/tmp}/airops-iac-probe-XXXXXXXXXX")
cp "$src"/{main.tf,providers.tf,versions.tf,.terraform.lock.hcl} "$work/"
export TF_VAR_account_id="$CLOUDFLARE_ACCOUNT_ID"
export TF_VAR_probe_bucket_name
TF_VAR_probe_bucket_name="airops-iac-probe-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:16])')"
echo "Probe: $TF_VAR_probe_bucket_name"
echo "Private working directory (retain until cleanup verified): $work"
cd "$work"
terraform init -input=false -lockfile=readonly
terraform validate
terraform plan -input=false -out=create.tfplan
cleanup() {
  trap - EXIT
  terraform destroy -input=false -auto-approve || {
    echo "Cleanup failed. Inspect the probe and retained state in $work immediately." >&2
    exit 1
  }
  terraform state list > remaining.txt || exit 1
  if [[ -s remaining.txt ]]; then
    echo "Resources remain in probe state." >&2
    exit 1
  fi
  echo "Probe state is empty. Independently verify bucket absence and billing in the dashboard."
}
trap cleanup EXIT
terraform apply -input=false create.tfplan
terraform plan -input=false -detailed-exitcode