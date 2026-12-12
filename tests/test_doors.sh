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
ERR=$(mktemp)
trap 'rm -f "$STEPS" "$ERR"' EXIT
printf 'true\n' > "$STEPS"

probe() { # <name> <cmd>
  name=$1; cmd=$2
  # stderr is kept: a sandbox refusal (e.g. the account is in the admin group while
  # Privileges is on) must name itself instead of showing as an empty FAIL
  out=$(floor-sandbox.sh macos "$STEPS" --probe "$cmd" 2>"$ERR" | tail -1)
  [ -n "$out" ] || out="no verdict — sandbox said: $(tail -1 "$ERR")"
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

# Direct (non-sandbox) cases: floor-sandbox refuses admin accounts, these must run anywhere.
# NOPY = a PATH with the usual tools and no python3; DOOR_SHIM_PYTHON=/nonexist so the
# /usr/bin/python3 fallback is excluded too — i.e. "no Python on this machine".
NOPY=$(mktemp -d "${TMPDIR:-/tmp}/ct-nopy.XXXXXX")
for t in dirname basename uname awk sed tr head tail id date mkdir cat env grep cut wc ls readlink printf; do
  [ -x "/usr/bin/$t" ] && ln -s "/usr/bin/$t" "$NOPY/$t"
done
HOOK="$ROOT/hooks/session-end-reconcile.py"

# D1 (2026-12-12 review of 0.30.6): no HOME + no Python, hook mode -> ONE reason, exit 0
# (was: 'HOME: unbound variable', exit 1 — the uv rediscovery block expanded $HOME under set -u).
out=$(env -i PATH="/bin:$NOPY" DOOR_SHIM_PYTHON=/nonexist /bin/sh "$ROOT/bin/ct-door" --hook "$HOOK" </dev/null 2>&1); rc=$?
case "$rc:$out" in
  0:*needs\ Python*) printf 'ok   hook without HOME: rc 0, one reason\n' ;;
  *) printf 'FAIL hook without HOME: rc %s: %s\n' "$rc" "$out"; fail=1 ;;
esac

# D2 (pins the 0.30.6 repair): a private uv from an earlier interactive run is rediscovered
# in hook mode, without asking, and its Python runs the hook.
FAKE=$(mktemp -d "${TMPDIR:-/tmp}/ct-fakeuv.XXXXXX")
UVV=$(sed -n 's/^DOOR_UV_VERSION=//p' "$ROOT/lib/door/door-uv.sh")
mkdir -p "$FAKE/uv-$UVV"
# answers the _door_python_ok version probe on -c, runs the hook otherwise
printf '#!/bin/sh\ncase "$1" in -c) echo 3.11.0 ;; *) echo FAKE_PY_RAN "$@" ;; esac\n' > "$FAKE/fakepython"
printf '#!/bin/sh\n[ "$1 $2 $3" = "python find >=3.9" ] && echo "%s/fakepython"\n' "$FAKE" > "$FAKE/uv-$UVV/uv"
chmod +x "$FAKE/fakepython" "$FAKE/uv-$UVV/uv"
out=$(env -i PATH="/bin:$NOPY" HOME="$FAKE" DOOR_HOME="$FAKE" DOOR_SHIM_PYTHON=/nonexist /bin/sh "$ROOT/bin/ct-door" --hook "$HOOK" </dev/null 2>&1); rc=$?
case "$rc:$out" in
  0:*FAKE_PY_RAN*) printf 'ok   private uv python rediscovered in hook mode\n' ;;
  *) printf 'FAIL private uv rediscovery: rc %s: %s\n' "$rc" "$out"; fail=1 ;;
esac

# D3 (unfixed-nits, 0.30.6): a uv-found Python that FAILS _door_python_ok must not be run —
# here it reports a sub-floor 3.8 (and would exit 1 if run anyway), so D3 pins BOTH the
# version check and the not-runnable case: the door falls through to its one needs-Python
# reason instead of handing the hook to the bad interpreter. DOOR_SESSION is unique so the
# once-per-session reason mark is not the one D1 already wrote.
BAD=$(mktemp -d "${TMPDIR:-/tmp}/ct-baduv.XXXXXX")
mkdir -p "$BAD/uv-$UVV"
printf '#!/bin/sh\ncase "$1" in -c) echo 3.8.0 ;; *) exit 1 ;; esac\n' > "$BAD/badpython"
printf '#!/bin/sh\n[ "$1 $2 $3" = "python find >=3.9" ] && echo "%s/badpython"\n' "$BAD" > "$BAD/uv-$UVV/uv"
chmod +x "$BAD/badpython" "$BAD/uv-$UVV/uv"
out=$(env -i PATH="/bin:$NOPY" HOME="$BAD" DOOR_HOME="$BAD" DOOR_SHIM_PYTHON=/nonexist DOOR_SESSION="d3-$$" /bin/sh "$ROOT/bin/ct-door" --hook "$HOOK" </dev/null 2>&1); rc=$?
case "$rc:$out" in
  0:*needs\ Python*) printf 'ok   broken uv python rejected, one reason\n' ;;
  *) printf 'FAIL broken uv python not rejected: rc %s: %s\n' "$rc" "$out"; fail=1 ;;
esac
rm -rf "$NOPY" "$FAKE" "$BAD"

rm -f "$STEPS"
if [ "$fail" -eq 0 ]; then
  echo "all doors WORKS/REASON at the base floor"
fi
exit "$fail"
