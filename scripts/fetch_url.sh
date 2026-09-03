#!/usr/bin/env bash
# Generic resumable parallel-range fetch. Same technique as fetch_hour.sh --
# see docs/measurements/day1_source_inspection.md 1.2 for why ranges beat a
# plain GET against these hosts.
# Usage: scripts/fetch_url.sh URL DEST_PATH [parts]
set -uo pipefail
URL="${1:?}"; OUT="${2:?}"; PARTS="${3:-6}"
mkdir -p "$(dirname "$OUT")"
SIZE=$(curl -sSIL "$URL" | tr -d '\r' | awk '/^[Cc]ontent-[Ll]ength:/ {print $2}' | tail -1)
[ -z "$SIZE" ] && { echo "no Content-Length for $URL"; exit 1; }
if [ -f "$OUT" ] && [ "$(stat -c%s "$OUT")" = "$SIZE" ]; then echo "already complete: $OUT ($SIZE B)"; exit 0; fi
TMP="${OUT}.parts${PARTS}"; mkdir -p "$TMP"   # keyed by PARTS: a different
# split produces different part boundaries, and mixing them corrupts the output.
CHUNK=$(( (SIZE + PARTS - 1) / PARTS ))
for i in $(seq 0 $((PARTS-1))); do
  S=$((i*CHUNK)); E=$((S+CHUNK-1)); [ $E -ge $SIZE ] && E=$((SIZE-1))
  P="$TMP/p$i"; HAVE=0; [ -f "$P" ] && HAVE=$(stat -c%s "$P"); WANT=$((E-S+1))
  if [ "$HAVE" -lt "$WANT" ]; then
    curl -sSL --retry 5 --retry-delay 3 --retry-all-errors -r $((S+HAVE))-$E \
      $( [ "$HAVE" -gt 0 ] && echo "--append" ) -o "$P" "$URL" &
  fi
done
wait
cat "$TMP"/p* > "$OUT"; GOT=$(stat -c%s "$OUT")
if [ "$GOT" = "$SIZE" ]; then rm -rf "$TMP"; echo "OK $OUT ($GOT B)"; else
  echo "INCOMPLETE $GOT/$SIZE (parts kept for resume in $TMP)"; rm -f "$OUT"; exit 1; fi
