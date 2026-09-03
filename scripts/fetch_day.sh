#!/usr/bin/env bash
# Fetch a full day, ONE HOUR AT A TIME using parallel range parts.
#
# Sequential across hours (not parallel): OpenSky throttles per connection but
# caps aggregate, so N parts on ONE file reaches ~375 KB/s whereas N whole-file
# downloads share the same ceiling and leave every file incomplete for hours.
#
# MULTIPLE PASSES: connection resets from this host are frequent (observed
# repeatedly on Day 1). A single pass permanently skips any hour that failed, so
# we loop until every hour is verified complete or the pass budget is spent.
# Each pass resumes from surviving parts, so a retry is cheap.
#
# An hour counts as done only when it has a .ok marker, which fetch_hour.sh
# writes after BOTH the byte length matches Content-Length AND the file opens as
# a tar containing the .csv.gz member. Size alone is not sufficient: a ranged
# retry can duplicate bytes in one part and short another, giving a file of
# exactly the right size that is byte-misaligned garbage.
set -uo pipefail

DAY="${1:?usage: fetch_day.sh YYYY-MM-DD [parts] [max_passes]}"
PARTS="${2:-4}"
MAX_PASSES="${3:-8}"
DEST="data/raw/opensky_samples/${DAY}"
ALL_HOURS="12 13 11 14 10 15 09 16 08 17 07 18 06 19 05 20 04 21 03 22 02 23 01 00"

for pass in $(seq 1 "$MAX_PASSES"); do
  TODO=""
  for H in $ALL_HOURS; do
    [ -f "${DEST}/states_${DAY}-${H}.csv.tar.ok" ] || TODO="$TODO $H"
  done

  if [ -z "$TODO" ]; then
    echo "=== all 24 hours verified complete for $DAY ==="
    exit 0
  fi

  echo "=== pass ${pass}/${MAX_PASSES}: $(echo "$TODO" | wc -w) hour(s) remaining:$TODO ==="
  for H in $TODO; do
    bash scripts/fetch_hour.sh "$DAY" "$H" "$PARTS" || true
  done
done

DONE=$(ls "${DEST}"/*.ok 2>/dev/null | wc -l)
echo "=== pass budget spent: ${DONE}/24 hours verified for $DAY ==="
