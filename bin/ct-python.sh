#!/usr/bin/env sh
# ct-python.sh — the ONE Python resolver for cost-tracker's shell entry points
# (bin/statusline-render.sh, bin/cost-ledger-capture.sh) — Task 9, 2026-12-07.
#
# The goal: the cost/limit line must never silently VANISH. Under a PATH whose bare
# python3 is Apple 3.9.6 the old code exited 0 with EMPTY output (it needed >= 3.11 for
# tomllib). Since the vendored tomli layer (bin/toml_compat.py) cost-tracker's code runs
# on Python 3.9 too (the 3.9 suite is green), so the floor is 3.9 and the absent case
# shows a notice naming the requirement instead of nothing.
#
# Resolution order: $COST_TRACKER_PYTHON if set (must be executable and report >= 3.9,
# else the caller aborts the segment with a visible notice naming the variable); else
# the first of Homebrew python3 (only when /opt/homebrew/bin is on PATH),
# python3.15..python3.9, then python3 on PATH that reports >= 3.9. None found -> the
# TODAY segment reads "cost-tracker: needs Python 3.9+ (found <version>)".
#
# SOURCED (the two shell scripts set CT_PYTHON_SOURCED=1): only the functions are
# defined; argument handling and help are SKIPPED, so a caller's positional parameters
# can never reach the resolver's arg parser (a `set -- $var` in the caller would
# otherwise `exit 2` the parent — seen live on every cloud render after the first).
# POSIX sh, bash-3.2-safe.

if [ "${CT_PYTHON_SOURCED:-}" != "1" ]; then
case "${1:-}" in
  -h|--help)
    cat <<'USAGE'
ct-python.sh — resolve the Python interpreter cost-tracker's shell code runs.

usage: ct-python.sh [-h|--help]

Sourced (CT_PYTHON_SOURCED=1) by bin/statusline-render.sh and bin/cost-ledger-capture.sh,
which call ct_python_resolve (prints the interpreter; exit 1 with a reason line when none
qualifies). Run directly it prints the resolved interpreter path, or the reason and exits 1.

Environment:
  COST_TRACKER_PYTHON   if set: THE interpreter to use. Must be executable and report
                        Python >= 3.9, otherwise the caller shows a visible notice naming
                        this variable (an invalid override never falls through).
  The search order otherwise: /opt/homebrew/bin/python3 (only when its directory is on
  PATH), python3.15 down to python3.9, then python3 — the first reporting >= 3.9.
USAGE
    exit 0
    ;;
  "")
    ;;
  *)
    printf 'ct-python.sh: unknown argument: %s\nusage: ct-python.sh [-h|--help]\n' "$1" >&2
    exit 2
    ;;
esac
fi

ct_python_ok() {
  # $1 = interpreter candidate: reports >= 3.9?
  "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null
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
    printf 'cost-tracker: COST_TRACKER_PYTHON=%s reports Python < 3.9\n' "$COST_TRACKER_PYTHON"
    return 1
  fi
  # /opt/homebrew/bin/python3 counts only when /opt/homebrew/bin is on PATH (so a
  # restricted PATH like /usr/bin:/bin really exercises the notice path).
  case ":$PATH:" in
    *":/opt/homebrew/bin:"*)
      CANDS="/opt/homebrew/bin/python3 python3.15 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9 python3" ;;
    *)
      CANDS="python3.15 python3.14 python3.13 python3.12 python3.11 python3.10 python3.9 python3" ;;
  esac
  for cand in $CANDS; do
    command -v "$cand" >/dev/null 2>&1 || continue
    if ct_python_ok "$cand"; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  found=$(python3 --version 2>&1) || found="none"
  printf 'cost-tracker: needs Python 3.9+ (found %s)\n' "$found"
  return 1
}

if [ "${CT_PYTHON_SOURCED:-}" != "1" ]; then
  ct_python_resolve
fi