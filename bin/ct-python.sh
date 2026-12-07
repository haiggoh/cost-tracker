#!/usr/bin/env sh
# ct-python.sh — the ONE Python resolver for cost-tracker's shell entry points
# (bin/statusline-render.sh, bin/cost-ledger-capture.sh) — Task 9, 2026-12-07.
#
# cost-tracker's Python code needs Python >= 3.11 (tomllib). Under a PATH whose bare
# python3 is Apple 3.9.6 the old code exited 0 with EMPTY output, so the cost line
# silently vanished. This resolver picks:
#   1. $COST_TRACKER_PYTHON if set — must be executable and report >= 3.11, else the
#      caller aborts the segment with a visible notice naming the variable;
#   2. else the first of /opt/homebrew/bin/python3, python3.15 … python3.11, python3
#      found on PATH that reports >= 3.11;
#   3. none found -> exit 1, and the caller prints
#      "cost-tracker: needs Python 3.11+ (found <version>)" instead of nothing.
#
# Sourced by the two shell scripts (they call ct_python_resolve); run directly it
# prints the resolved interpreter path (or exits 1). POSIX sh, bash-3.2-safe.

case "${1:-}" in
  -h|--help)
    sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
  "")
    ;;
  *)
    printf 'ct-python.sh: unknown argument: %s\nusage: ct-python.sh [-h|--help]\n' "$1" >&2
    exit 2
    ;;
esac

ct_python_ok() {
  # $1 = interpreter candidate: reports >= 3.11?
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null
}

ct_python_resolve() {
  # prints the chosen interpreter; exit 1 when none qualifies (reason on stdout)
  if [ -n "${COST_TRACKER_PYTHON:-}" ]; then
    if [ ! -x "$COST_TRACKER_PYTHON" ]; then
      printf 'cost-tracker: COST_TRACKER_PYTHON=%s is not executable\n' "$COST_TRACKER_PYTHON"
      return 1
    fi
    if ct_python_ok "$COST_TRACKER_PYTHON"; then
      printf '%s\n' "$COST_TRACKER_PYTHON"
      return 0
    fi
    printf 'cost-tracker: COST_TRACKER_PYTHON=%s reports Python < 3.11\n' "$COST_TRACKER_PYTHON"
    return 1
  fi
  # /opt/homebrew/bin/python3 counts only when /opt/homebrew/bin is on PATH (so a
  # restricted PATH like /usr/bin:/bin really exercises the notice path).
  case ":$PATH:" in
    *":/opt/homebrew/bin:"*)
      CANDS="/opt/homebrew/bin/python3 python3.15 python3.14 python3.13 python3.12 python3.11 python3" ;;
    *)
      CANDS="python3.15 python3.14 python3.13 python3.12 python3.11 python3" ;;
  esac
  for cand in $CANDS; do
    command -v "$cand" >/dev/null 2>&1 || continue
    if ct_python_ok "$cand"; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  found=$(python3 --version 2>&1) || found="none"
  printf 'cost-tracker: needs Python 3.11+ (found %s)\n' "$found"
  return 1
}

if [ "${CT_PYTHON_SOURCED:-}" != "1" ]; then
  ct_python_resolve
fi
