#!/usr/bin/env bash
# tests/test_statusline_python.sh — the ONE Python resolver (bin/ct-python.sh) used by
# statusline-render.sh / cost-ledger-capture.sh (Task 9, 2026-12-07): cost-tracker code
# needs Python >= 3.11; under a PATH whose bare python3 is Apple 3.9.6 the old code
# exited 0 with EMPTY output and the cost line silently vanished.
#
# Hermetic like the other shell suites; nothing touches the live ledger or real HOME.
# Written for bash 3.2 (/bin/bash on macOS).
set -u
. "$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)/helpers/hermetic_env.inc"
export LC_ALL=C
export PYTHONDONTWRITEBYTECODE=1

SCRIPTS_DIR="$(cd "$(dirname "$0")/../bin" && pwd)"
RENDER="$SCRIPTS_DIR/statusline-render.sh"

PASS=0
FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     expected: %s\n     actual:   %s\n' "$1" "$2" "$3"; }
has()  { case "$2" in *"$3"*) ok "$1" ;; *) bad "$1" "contains: $3" "$2" ;; esac; }
nothas() { case "$2" in *"$3"*) bad "$1" "absent: $3" "$2" ;; *) ok "$1" ;; esac; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# A python3 stub that reports 3.9.6 and refuses everything else (the Apple /usr/bin
# python3 shape the 2026-12-07 report measured).
mkdir -p "$TMP/bin39"
cat > "$TMP/bin39/python3" <<'EOF'
#!/bin/sh
case "${1:-}" in
  --version) echo "Python 3.9.6" ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$TMP/bin39/python3"
# Shadow the versioned names too, so case A stays hermetic even on a host whose
# /usr/bin carries a real python3.11+ (the resolver must skip those stubs).
for v in 3.11 3.12 3.13 3.14 3.15; do cp "$TMP/bin39/python3" "$TMP/bin39/python3.$v"; done
ln -s "$(command -v jq)" "$TMP/bin39/jq"

PAYLOAD='{"session_id":"11111111-2222-3333-4444-555555555555","cost":{"total_cost_usd":0}}'

render() {  # $1 = PATH, extra env via the caller
  printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$1" sh "$RENDER" 2>/dev/null
}

echo "A. no Python >= 3.11 on PATH -> visible notice, never an empty segment"
OUT="$(render "$TMP/bin39:/usr/bin:/bin")"
has  "notice names the requirement" "$OUT" "cost-tracker: needs Python 3.11+ (found Python 3.9.6)"

echo "B. a 3.9 stub first on PATH but a real >= 3.11 later -> normal today segment"
OUT="$(render "$TMP/bin39:$PATH")"
has  "today segment renders" "$OUT" "today:"
nothas "no notice when a >= 3.11 python exists" "$OUT" "needs Python 3.11+"

echo "C. COST_TRACKER_PYTHON override — invalid values abort loudly naming the variable"
OUT="$(printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$TMP/bin39:/usr/bin:/bin" \
       COST_TRACKER_PYTHON="$TMP/bin39/python3" sh "$RENDER" 2>/dev/null)"
has  "a < 3.11 override is named" "$OUT" "COST_TRACKER_PYTHON"
has  "the notice says < 3.11" "$OUT" "Python < 3.11"
OUT="$(printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$TMP/bin39:/usr/bin:/bin" \
       COST_TRACKER_PYTHON="$TMP/no-such-python" sh "$RENDER" 2>/dev/null)"
has  "a non-executable override is named" "$OUT" "not executable"

echo "E. cost-tracker's own stderr skip reason surfaces as the segment (not 2>/dev/null)"
# COST_TRACKER_TODAY=bogus makes the CLI print "cost-tracker: skipped (...)" on stderr,
# exit 0 with empty stdout — exactly the shape the old 2>/dev/null discarded.
OUT="$(printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$TMP/bin39:$PATH" \
       COST_TRACKER_TODAY=bogus sh "$RENDER" 2>/dev/null)"
has  "skip reason becomes the today segment" "$OUT" "cost-tracker: skipped ("

echo "D. resolver direct: --help exits 0, unknown flag exits non-zero"
if sh "$SCRIPTS_DIR/ct-python.sh" --help >/dev/null 2>&1; then ok "ct-python.sh --help exits 0"; else bad "--help" "exit 0" "non-zero"; fi
if sh "$SCRIPTS_DIR/ct-python.sh" --bogus >/dev/null 2>&1; then bad "unknown flag exits non-zero" "non-zero" "0"; else ok "unknown flag exits non-zero"; fi

echo
printf 'passed %s, failed %s\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
