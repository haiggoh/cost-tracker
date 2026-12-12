#!/bin/sh
# test_doors.sh — every door listed in README "Requirements and floor" must probe WORKS or
# REASON at the base floor (never CRASH, never SILENT). Run: sh tests/test_doors.sh
# The probe classifier (floor-sandbox.sh): WORKS = exit 0 + stdout; REASON = non-zero +
# a stderr line naming the dependency or an install command; SILENT/CRASH fail here.
set -u
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/.." && pwd)
fail=0
STEPS=$(mktemp)
printf 'true\n' > "$STEPS"

probe() { # <name> <cmd>
  name=$1; cmd=$2
  out=$(floor-sandbox.sh macos "$STEPS" --probe "$cmd" 2>/dev/null | tail -1)
  case $out in
    WORKS*) printf 'ok   %s: %s\n' "$name" "$out" ;;  # classifier: exit 0 + non-empty stdout
    REASON*)
      # M3 F04: a REASON verdict must carry the reason text on the verdict line —
      # a bare "REASON <rc>" would let a silent failure pass as a reason
      case $out in
        *needs*|*install*|*run\ *) printf 'ok   %s: %s\n' "$name" "$out" ;;
        *) printf 'FAIL %s: REASON without reason text: %s\n' "$name" "$out"; fail=1 ;;
      esac ;;
    *) printf 'FAIL %s: %s\n' "$name" "$out"; fail=1 ;;
  esac
}

probe cli          "sh '$ROOT/bin/cost-tracker' --help"
probe session-hook "sh '$ROOT/bin/ct-door' --hook '$ROOT/hooks/session-end-reconcile.py'"
probe ledger       "sh '$ROOT/bin/cost-ledger-capture.sh'"
probe changelog    "sh '$ROOT/bin/ct-door' '$ROOT/bin/changelog-prepend.py' --help"
probe resolve      "sh '$ROOT/bin/cost-tracker-resolve.sh' --help"
probe statusline   "sh '$ROOT/bin/statusline-render.sh'"

rm -f "$STEPS"
if [ "$fail" -eq 0 ]; then
  echo "all doors WORKS/REASON at the base floor"
fi
exit "$fail"
