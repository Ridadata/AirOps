#!/usr/bin/env bash
# Run the real wrapper against a shell function. Never initialize a provider.
set -euo pipefail
cd "$(dirname "$0")/.."
work=$(mktemp -d)
export TMPDIR="$work"
export TRACE="$work/commands"
export CLOUDFLARE_ACCOUNT_ID=00000000000000000000000000000000
export CLOUDFLARE_API_TOKEN=offline-placeholder
terraform() {
  [[ $PWD == "$TMPDIR"/airops-iac-probe-* && ${TF_VAR_probe_bucket_name:-} == airops-iac-probe-* ]] || return 9
  echo "$1" >> "$TRACE"
  if [[ $1 == plan && $* == *-detailed-exitcode* && -n ${DRIFT:-} ]]; then return 2; fi
  if [[ $1 == apply && -n ${FAIL_APPLY:-} ]]; then return 1; fi
  return 0
}
export -f terraform
: > "$TRACE"
bash scripts/check-r2-probe.sh
test ! -s "$TRACE"
bash scripts/check-r2-probe.sh --run-disposable-probe
test "$(paste -sd ' ' "$TRACE")" = "init validate plan apply plan destroy state"
: > "$TRACE"
if DRIFT=1 bash scripts/check-r2-probe.sh --run-disposable-probe; then exit 1; fi
test "$(paste -sd ' ' "$TRACE")" = "init validate plan apply plan destroy state"
: > "$TRACE"
if FAIL_APPLY=1 bash scripts/check-r2-probe.sh --run-disposable-probe; then exit 1; fi
test "$(paste -sd ' ' "$TRACE")" = "init validate plan apply destroy state"
