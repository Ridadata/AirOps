#!/usr/bin/env bash
# Fetch ONE hourly archive using parallel byte-range requests.
#
# Why: OpenSky's S3 throttles per-connection (~87 KB/s measured) but aggregates
# across connections (~300 KB/s measured with 4-6). Splitting a single file into
# N ranges and concatenating is therefore ~3.4x faster than a plain GET, and is
# the difference between 33 min and 10 min per hourly file.
#
# Idempotent: skips if the local file already matches remote Content-Length.
set -uo pipefail
DAY="${1:?usage: fetch_hour.sh YYYY-MM-DD HH [parts]}"
H="${2:?}"; PARTS="${3:-6}"
NAME="states_${DAY}-${H}.csv.tar"
URL="https://s3.opensky-network.org/data-samples/states/${DAY}/${H}/${NAME}"
DEST="data/raw/opensky_samples/${DAY}"; OUT="${DEST}/${NAME}"; TMP="${DEST}/.parts_${H}_p${PARTS}"   # keyed by PARTS: a different split has
# different part boundaries, so mixing parts from two splits concatenates
# misaligned bytes into a file that can still be exactly the right SIZE.
mkdir -p "$DEST"

SIZE=$(curl -sSI "$URL" | tr -d '\r' | awk '/^[Cc]ontent-[Ll]ength:/ {print $2}')
[ -z "$SIZE" ] && { echo "[$H] no Content-Length"; exit 1; }
if [ -f "$OUT" ] && [ "$(stat -c%s "$OUT")" = "$SIZE" ]; then echo "[$H] already complete ($SIZE B)"; exit 0; fi

mkdir -p "$TMP"
CHUNK=$(( (SIZE + PARTS - 1) / PARTS ))
for i in $(seq 0 $((PARTS-1))); do
  S=$((i*CHUNK)); E=$((S+CHUNK-1)); [ $E -ge $SIZE ] && E=$((SIZE-1))
  P="$TMP/p$i"
  # resume each part independently
  HAVE=0; [ -f "$P" ] && HAVE=$(stat -c%s "$P")
  WANT=$((E-S+1))
  if [ "$HAVE" -lt "$WANT" ]; then
    curl -sS --retry 5 --retry-delay 3 --retry-all-errors -r $((S+HAVE))-$E -o "$P" $( [ "$HAVE" -gt 0 ] && echo "--append" ) "$URL" &
  fi
done
wait

# Validate every part length before concatenating.
CHUNK_BAD=0
for i in $(seq 0 $((PARTS-1))); do
  S=$((i*CHUNK)); E=$((S+CHUNK-1)); [ $E -ge $SIZE ] && E=$((SIZE-1))
  WANT=$((E-S+1)); P="$TMP/p$i"
  HAVE=0; [ -f "$P" ] && HAVE=$(stat -c%s "$P")
  if [ "$HAVE" != "$WANT" ]; then
    echo "[$H] part $i is $HAVE, expected $WANT -- discarding it"
    rm -f "$P"; CHUNK_BAD=1
  fi
done
if [ "$CHUNK_BAD" = "1" ]; then
  echo "[$H] INCOMPLETE (bad parts discarded; re-run to resume)"; rm -f "$OUT" "${OUT}.ok"; exit 1
fi

cat "$TMP"/p* > "$OUT"
GOT=$(stat -c%s "$OUT")
if [ "$GOT" = "$SIZE" ]; then
  rm -rf "$TMP"
  # Completion marker. `ingest` reads ONLY files that have one, so a truncated
  # archive can never be mistaken for a complete one.
  # Full integrity check: decompress the whole member. Size and tar-structure
  # checks both proved insufficient -- see scripts/verify_archive.py.
  if ! VERIFY_MSG=$(python scripts/verify_archive.py "$OUT" "$SIZE" 2>&1); then
    echo "[$H] CORRUPT ($VERIFY_MSG) -- removing, parts discarded"
    rm -f "$OUT" "${OUT}.ok"; rm -rf "$TMP"; exit 1
  fi
  echo "$SIZE" > "${OUT}.ok"
  echo "[$H] OK $GOT B (structure verified)"
else
  # MUST remove the partial output. A truncated .csv.tar is the dangerous case:
  # gzip decodes a truncated stream happily, yielding valid rows up to the cut,
  # so ingest would silently produce a partial hour with no error at all.
  # Parts are kept so the next run resumes rather than restarting.
  rm -f "$OUT" "${OUT}.ok"
  echo "[$H] INCOMPLETE $GOT/$SIZE (removed; parts kept in $TMP for resume)"
  exit 1
fi
