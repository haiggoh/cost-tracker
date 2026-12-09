#!/usr/bin/env bash
# History-log trim ARCHIVES the dropped head instead of deleting it (plan
# docs/superpowers/plans/2026-12-08-history-archive.md, Task 1). Temp HOME only.
# Written for bash 3.2 (/bin/bash on macOS).
set -u
. "$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)/helpers/hermetic_env.inc"
export LC_ALL=C PYTHONDONTWRITEBYTECODE=1
SCRIPTS_DIR="$(cd "$(dirname "$0")/../bin" && pwd)"

PASS=0
FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     expected: %s\n     actual:   %s\n' "$1" "$2" "$3"; }
is()   { [ "$2" = "$3" ] && ok "$1" || bad "$1" "$3" "$2"; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$TMP/bin"
cp "$SCRIPTS_DIR/cost-ledger-capture.sh" "$TMP/bin/"
printf 'cat > /dev/null; printf RENDERED_OK\n' > "$TMP/bin/statusline-render.sh"
chmod +x "$TMP/bin/statusline-render.sh"
WRAPPER="$TMP/bin/cost-ledger-capture.sh"
SID="11111111-2222-3333-4444-555555555555"
HIST="$TMP/.claude/cost-ledger-history.log"
ARC="$TMP/.claude/cost-ledger-history-$(date -u +%Y-%m).log.gz"

fresh() {   # $1 = number of seed rows
  rm -rf "$TMP/.claude"; mkdir -p "$TMP/.claude/scripts" "$TMP/.claude/cost-ledger"
  i=1; : > "$HIST"
  while [ "$i" -le "$1" ]; do echo "seed $i"; i=$((i+1)); done >> "$HIST"
  cp "$HIST" "$TMP/seed.log"
}
render() {
  printf '{"session_id":"%s","cost":{"total_cost_usd":1.5}}' "$SID" \
    | HOME="$TMP" ANTHROPIC_BASE_URL="" sh "$WRAPPER"
}

echo "T1. trim archives the dropped head — no loss, no duplicate"
fresh 25001
out="$(render)"
is "render output passes through" "$out" "RENDERED_OK"
is "live log trimmed to 20000 lines" "$(wc -l < "$HIST" | tr -d ' ')" "20000"
if [ -f "$ARC" ]; then
  { gzip -dc "$ARC"; cat "$HIST"; } > "$TMP/joined.log"
  { cat "$TMP/seed.log"; tail -n 1 "$HIST"; } > "$TMP/expect.log"
  if cmp -s "$TMP/joined.log" "$TMP/expect.log"; then ok "archive + live == seed + new row"
  else bad "archive + live == seed + new row" "identical" "differs"; fi
else
  bad "archive written" "$ARC" "missing"
fi

echo "T2. only the newest 12 archives are kept"
fresh 25001
m=1; for y in 2000 2001; do for mm in 01 02 03 04 05 06 07 08 09 10 11 12; do
  [ "$m" -le 13 ] && echo old | gzip -c > "$TMP/.claude/cost-ledger-history-$y-$mm.log.gz"; m=$((m+1))
done; done
render > /dev/null
is "12 archives remain" "$(ls "$TMP/.claude/" | grep -c '^cost-ledger-history-.*\.log\.gz$')" "12"
is "the two oldest are gone" "$(ls "$TMP/.claude/" | grep -cE '^cost-ledger-history-2000-0[12]\.log\.gz$')" "0"
is "this month's archive is kept" "$([ -f "$ARC" ] && echo yes || echo no)" "yes"

echo "T3. a failed archive write leaves the live log untrimmed"
fresh 25001
mkdir -p "$ARC"            # a directory where the archive file should go: append fails
out="$(render)"
is "render still passes through" "$out" "RENDERED_OK"
is "live log untouched (seed + new row)" "$(wc -l < "$HIST" | tr -d ' ')" "25002"

echo "T4. concurrent renders never lose a seed row (hist_lock serializes append+trim)"
fresh 25001
i=1; while [ "$i" -le 6 ]; do render > "$TMP/r$i.out" & i=$((i+1)); done; wait
is "all 6 renders passed through" "$(cat "$TMP"/r?.out | tr -d '\n')" "RENDERED_OKRENDERED_OKRENDERED_OKRENDERED_OKRENDERED_OKRENDERED_OK"
{ gzip -dc "$TMP/.claude/"cost-ledger-history-*.log.gz 2>/dev/null; cat "$HIST"; } \
  | grep '^seed ' | awk '{print $2}' | sort -n -u > "$TMP/got.nums"
seq 1 25001 > "$TMP/want.nums"
if cmp -s "$TMP/got.nums" "$TMP/want.nums"; then
  ok "no seed row lost under concurrency (duplicates allowed: equal cum = delta 0)"
else
  bad "no seed row lost under concurrency" "1..25001" \
      "n=$(wc -l < "$TMP/got.nums" | tr -d ' ') first=$(head -1 "$TMP/got.nums") last=$(tail -1 "$TMP/got.nums")"
fi

echo "T5. a stale lockdir (holder killed) does not block append or trim"
fresh 25001
mkdir -p "$HIST.lockd"
touch -t 202001010000 "$HIST.lockd"     # mtime > 2 min old => stale
out="$(render)"
is "render still passes through" "$out" "RENDERED_OK"
is "trim still ran" "$(wc -l < "$HIST" | tr -d ' ')" "20000"
is "lock released afterwards" "$([ -e "$HIST.lockd" ] && echo held || echo free)" "free"

echo "T6. a failed mv after a successful archive append is retried WITHOUT re-archiving the head"
fresh 25001
mkdir -p "$TMP/failmv"
printf '#!/bin/sh\nexit 1\n' > "$TMP/failmv/mv"; chmod +x "$TMP/failmv/mv"
printf '{"session_id":"%s","cost":{"total_cost_usd":1.5}}' "$SID" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="" PATH="$TMP/failmv:$PATH" sh "$WRAPPER" > /dev/null
is "mv failed: live log not shrunk" "$(wc -l < "$HIST" | tr -d ' ')" "25002"
render > /dev/null                      # mv works again: the retry trim
{ gzip -dc "$ARC"; cat "$HIST"; } > "$TMP/joined.log"
{ cat "$TMP/seed.log"; tail -n 2 "$TMP/joined.log"; } > "$TMP/expect.log"
# (two renders in one second write identical rows legitimately, so count, don't uniq)
is "archive + live holds exactly seed + 2 rows (no re-archived head)" "$(wc -l < "$TMP/joined.log" | tr -d ' ')" "25003"
if cmp -s "$TMP/joined.log" "$TMP/expect.log"; then ok "archive + live == seed + both new rows, in order"
else bad "archive + live == seed + both new rows, in order" "identical" "differs"; fi

echo
printf 'passed %s, failed %s\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
