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
mkdir -p "$TMP/bin38" "$TMP/bin39"
# A 3.8 stub: reports 3.8.10 and fails the >= 3.9 probe.
cat > "$TMP/bin38/python3" <<'EOF'
#!/bin/sh
case "${1:-}" in
  --version) echo "Python 3.8.10" ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$TMP/bin38/python3"
ln -s "$(command -v jq)" "$TMP/bin38/jq"
# A 3.9 stub: qualifies for the >= 3.9 floor (the vendored tomli makes 3.9 safe).
cat > "$TMP/bin39/python3" <<'EOF'
#!/bin/sh
case "${1:-}" in
  --version) echo "Python 3.9.6" ;;
  -c) exit 0 ;;
  *) exit 1 ;;
esac
EOF
chmod +x "$TMP/bin39/python3"

PAYLOAD='{"session_id":"11111111-2222-3333-4444-555555555555","cost":{"total_cost_usd":0}}'

render() {  # $1 = PATH, extra env via the caller
  printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$1" sh "$RENDER" 2>/dev/null
}

echo "A. no Python >= 3.9 qualifies (3.8 stub shadows python3) -> visible notice, never blank"
# the stub dir comes FIRST so `command -v python3` finds the 3.8 stub and rejects it;
# /usr/bin stays last so coreutils (dirname, jq) still resolve
OUT="$(render "$TMP/bin38:/bin:/usr/bin")"
has  "notice names the requirement and floor" "$OUT" "cost-tracker: needs Python 3.9+ (found Python 3.8.10)"

echo "B. Python 3.9 now suffices (vendored tomli): real /usr/bin/python3 3.9.6 renders the segment"
OUT="$(render "/usr/bin:/bin")"
has  "today segment renders under 3.9" "$OUT" "today:"
nothas "no notice when a >= 3.9 python exists" "$OUT" "needs Python 3.9+"

echo "C. COST_TRACKER_PYTHON override — invalid values abort loudly naming the variable"
OUT="$(printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$TMP/bin38:/bin:/usr/bin" \
       COST_TRACKER_PYTHON="$TMP/bin38/python3" sh "$RENDER" 2>/dev/null)"
has  "a < 3.9 override is named" "$OUT" "COST_TRACKER_PYTHON"
has  "the notice says < 3.9" "$OUT" "Python < 3.9"
OUT="$(printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$TMP/bin38:/bin:/usr/bin" \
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

echo "F. sourcing with the CALLER's positional args must not exit the parent (regression)"
cat > "$TMP/parent.sh" <<'EOF'
set -- somearg
CT_PYTHON_SOURCED=1
. "$1_DIR/ct-python.sh"
echo SURVIVED
EOF
mkdir -p "$TMP/parentbin" && cp "$SCRIPTS_DIR/ct-python.sh" "$TMP/parentbin/"
OUT="$(sh -c 'set -- x; CT_PYTHON_SOURCED=1; . "'"$TMP"'/parentbin/ct-python.sh"; echo SURVIVED')"
has  "sourced resolver ignores caller positional args and never exits" "$OUT" "SURVIVED"
OUT="$(printf '%s' "$PAYLOAD" | HOME="$TMP" PATH="$TMP/bin38:/bin:/usr/bin:$PATH" sh "$RENDER" stray-token 2>/dev/null)"
nothas "a stray positional arg does not kill the render with ct-python's usage" "$OUT" "unknown argument"

echo
printf 'passed %s, failed %s\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
