#!/usr/bin/env bash
# Fetch OpenSky historical state-vector archives.
#
# Why a shell script rather than Python: this is an ops concern, not a pipeline
# concern. curl already does resumable, parallel, range-aware HTTP correctly.
# Reimplementing that in Python would be strictly worse code for zero benefit.
# The pipeline (`airops ingest`) reads whatever files exist on disk; it does not
# care how they got there. That is the boundary.
#
# Idempotent: a file whose local size already equals the remote Content-Length
# is skipped. Partial files are resumed with `curl -C -`.
#
# Usage: scripts/fetch_corpus.sh 2022-06-27 [workers] [hour ...]
set -uo pipefail

DAY="${1:?usage: fetch_corpus.sh YYYY-MM-DD [workers] [hour ...]}"
WORKERS="${2:-6}"
shift 2 2>/dev/null || shift 1
HOURS=("$@")
if [ ${#HOURS[@]} -eq 0 ]; then
  # Priority order: midday first (busiest arrival banks), then outward.
  HOURS=(12 13 11 14 10 15 09 16 08 17 07 18 06 19 05 20 04 21 03 22 02 23 01 00)
fi

BASE="https://s3.opensky-network.org/data-samples/states/${DAY}"
DEST="data/raw/opensky_samples/${DAY}"
mkdir -p "$DEST"

fetch_one() {
  local h="$1"
  local name="states_${DAY}-${h}.csv.tar"
  local url="${BASE}/${h}/${name}"
  local out="${DEST}/${name}"

  local remote
  remote=$(curl -sSI "$url" | tr -d '\r' | awk '/^[Cc]ontent-[Ll]ength:/ {print $2}')
  if [ -z "$remote" ]; then echo "[$h] SKIP: no Content-Length (missing?)"; return 1; fi

  local local_sz=0
  [ -f "$out" ] && local_sz=$(stat -c%s "$out")

  if [ "$local_sz" = "$remote" ]; then echo "[$h] ok (already complete, $remote B)"; return 0; fi

  curl -sS -C - --retry 5 --retry-delay 5 --retry-all-errors -o "$out" "$url"
  local_sz=$(stat -c%s "$out" 2>/dev/null || echo 0)
  if [ "$local_sz" = "$remote" ]; then echo "[$h] done ($remote B)"; else echo "[$h] INCOMPLETE ($local_sz/$remote)"; return 1; fi
}
export -f fetch_one; export DAY BASE DEST

printf '%s\n' "${HOURS[@]}" | xargs -P "$WORKERS" -I{} bash -c 'fetch_one "$@"' _ {}
echo "=== fetch_corpus done for $DAY ==="
ls -la "$DEST"
