#!/usr/bin/env bash
# Tests for the two 2026-08-29 fixes to the cost-accounting chain:
#
#   A. cost-ledger-capture.sh — the ENDPOINT-CHANGE GUARD. A session that runs LOCAL and is then
#      resumed ON CLOUD must not book its phantom local cumulative as cloud spend. Field 4 carries
#      the suppressed phantom so a local zero is distinguishable from a not-yet-spent zero.
#   B. budget-tally.py — the rate table must be able to price the model this machine ACTUALLY runs.
#      An unpriceable current model made the reconstruction fallback silently return $0.00 for
#      44.3M tokens, so the "never dropped" guarantee was false.
#
# Everything runs against a temp HOME. Nothing here touches the live ledger, and the wrapper is
# invoked exactly the way the statusLine does: JSON on stdin, renderer output on stdout.
#
# Written for bash 3.2 (/bin/bash on macOS) — no associative arrays, no ${var^^}.
set -u
# Hermetic lane: a vestige in the CALLER's env (a cloud-provider flag 2026-11-27, an
# ambient ANTHROPIC_API_KEY in a free session 2026-11-29) must not decide this suite's
# behaviour — the one scrub list lives in helpers/hermetic_env.inc.
. "$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)/helpers/hermetic_env.inc"

# This machine's locale is comma-decimal (de_DE), which makes awk PRINT "1,07813" and, worse,
# would make it PARSE "40.42" as 40 if any arithmetic were added here. Pin the numeric locale so
# the assertions test the code rather than the environment.
export LC_ALL=C

# This suite loads budget-tally.py via importlib, which otherwise drops a __pycache__ directory
# into ~/.claude/scripts — a stray artifact that was deliberately cleaned out of that dir on
# 2026-08-29. Don't let running the tests litter the thing they test.
export PYTHONDONTWRITEBYTECODE=1

# Resolve the scripts INSIDE this plugin, not the machine's wired copies: a test that
# silently exercises ~/.claude/scripts would pass against code this repo does not ship.
SCRIPTS_DIR="$(cd "$(dirname "$0")/../bin" && pwd)"
WRAPPER="$SCRIPTS_DIR/cost-ledger-capture.sh"
TALLY="$SCRIPTS_DIR/budget-tally.py"
export TALLY

PASS=0
FAIL=0
ok()   { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL+1)); printf '  FAIL %s\n     expected: %s\n     actual:   %s\n' "$1" "$2" "$3"; }
is()   { [ "$2" = "$3" ] && ok "$1" || bad "$1" "$3" "$2"; }

# T2a: credential-like vars read via settings env_key (bin/shared_costs.py:396) sit outside
# the ANTHROPIC_|CLAUDE_|LA_ pattern that derives the scrub list — a child process must see
# them unset even when they are ambient.
n=$(COST_TRACKER_CODEX_TOKEN=sk-ambient OPENAI_API_KEY=sk-ambient bash -c \
    '. "$1/helpers/hermetic_env.inc"; env' _ "$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)" \
    | grep -cE '^(COST_TRACKER_CODEX_TOKEN|OPENAI_API_KEY)=')
is "ambient COST_TRACKER_CODEX_TOKEN/OPENAI_API_KEY are scrubbed for children" "0" "$n"

TMP="$(mktemp -d)"
export TMP   # the B5 guard's Python reads os.environ['TMP']; unexported it KeyError'd and the guard passed vacuously
trap 'rm -rf "$TMP"' EXIT

# A fake renderer stands in for statusline-render.sh so we can prove the passthrough is verbatim.
# Since 0.7.8 the wrapper prefers the renderer NEXT TO ITSELF (settings.json calls the plugin
# checkout directly), so the wrapper runs from a temp copy with the fake as its sibling.
mkdir -p "$TMP/.claude/scripts" "$TMP/.claude/cost-ledger" "$TMP/bin"
cp "$SCRIPTS_DIR/cost-ledger-capture.sh" "$TMP/bin/"
WRAPPER="$TMP/bin/cost-ledger-capture.sh"
cat > "$TMP/bin/statusline-render.sh" <<'EOF'
cat > /dev/null; printf 'RENDERED_OK'
EOF
chmod +x "$TMP/bin/statusline-render.sh"

SID="11111111-2222-3333-4444-555555555555"
LEDGER="$TMP/.claude/cost-ledger/$SID"

# Drive one statusLine render. $1 = reported total_cost_usd, $2 = ANTHROPIC_BASE_URL ("" = cloud).
render() {
  printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID" "$1" \
    | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER"
}

echo "A. cost-ledger-capture.sh — endpoint-change guard"

# --- A1: a LOCAL render records $0 AND remembers the phantom in field 4.
out="$(render 12.5 http://localhost:8000)"
is "local render passes the renderer output through verbatim" "$out" "RENDERED_OK"
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$LEDGER"); is "local render books \$0 (field 2)" "$2" "0"
is "local render remembers the phantom (field 4)" "$4" "12.5"

# --- A2: phantom keeps updating while local; still $0 booked.
render 40.42186999999999 http://127.0.0.1:8001 > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$LEDGER")
is "still \$0 while local" "$2" "0"
is "phantom tracks the latest local cumulative" "$4" "40.42186999999999"

# --- A3: THE REGRESSION. Resumed on cloud: the first cloud render hands over the whole lifetime
# cumulative. Baseline must become the phantom, so today's spend is only the cloud delta.
render 41.5 "" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$LEDGER")
is "cloud render records the real cumulative" "$2" "41.5"
is "baseline re-anchored to the phantom" "$3" "40.42186999999999"
delta="$(awk -v c="$2" -v b="$3" 'BEGIN{printf "%.5f", c-b}')"
is "attributable spend is the CLOUD delta only, not the whole local run" "$delta" "1.07813"
is "field 4 dropped once cloud (3-field record)" "$#" "3"

# --- A4: FALSE-POSITIVE CHECK. An ordinary cloud session that renders BEFORE its first billed
# turn also has cum=0 — the naive "0 -> nonzero" rule would zero its first real turn. It must not.
SID2="99999999-8888-7777-6666-555555555555"
L2="$TMP/.claude/cost-ledger/$SID2"
render2() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID2" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render2 0 ""      # statusline render at session start, nothing spent yet
render2 0.85 ""   # first billed turn
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L2")
is "cloud-zero is NOT treated as a phantom (baseline stays 0)" "$3" "0"
is "first real turn is still counted in full" "$2" "0.85"

# --- A5: the local gate must not fire for a non-local base URL that merely mentions localhost.
SID3="aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
printf '{"session_id":"%s","cost":{"total_cost_usd":3.3}}' "$SID3" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="https://llmgw.example.com/localhost" sh "$WRAPPER" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SID3")
is "remote host containing 'localhost' still books real cost" "$2" "3.3"
is "remote host writes no phantom field" "$#" "3"

# --- A6: history log gets the raw (pre-gate) cost as field 6, so a handoff is legible later.
hist_line="$(grep " $SID " "$TMP/.claude/cost-ledger-history.log" | head -1)"
set -- $hist_line
is "history records the phantom as field 6 while local" "$6" "12.5"
is "history still records the gated cost as field 4" "$4" "0"

# --- A8: CLOUD -> LOCAL. A session that spent on the gateway and then moved to a local lane
# must keep the cloud cumulative it reached. Measured 2026-10-04 on 9bc4ee06: $4.64 of gateway
# spend, then every local render wrote cost 0 and the day reported the session as $0.00.
SID4="44444444-aaaa-bbbb-cccc-dddddddddddd"
L4="$TMP/.claude/cost-ledger/$SID4"
render4() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID4" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render4 4.64 ""
render4 5.10 http://localhost:8000
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L4")
is "cloud->local keeps the cloud cumulative it reached (field 2)" "$2" "4.64"
is "cloud->local still records the phantom (field 4)" "$4" "5.10"
render4 14.37 http://localhost:8000
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L4")
is "cloud cumulative stays frozen while local" "$2" "4.64"

# --- A9: ...and back to CLOUD. Today's spend is the first cloud stretch PLUS what accrues after
# the handoff — not just the second stretch, which re-anchoring on the bare phantom would give.
render4 14.50 ""
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L4")
delta="$(awk -v c="$2" -v b="$3" 'BEGIN{printf "%.2f", c-b}')"
is "local->cloud keeps BOTH cloud stretches (4.64 + 0.13)" "$delta" "4.77"

# --- A10: FREE -> CLOUD resume with a $0 render in between. `claude --resume` on cloud can render
# the statusline BEFORE the resumed lifetime cumulative is restored (cost 0). That cloud render used
# to write a 3-field record and DROP field 4, so the next render — which carries the whole free
# lifetime — had no phantom to re-anchor on and booked all of it as gateway spend.
SID5="55555555-2222-3333-4444-555555555555"
L5="$TMP/.claude/cost-ledger/$SID5"
render5() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID5" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render5 3.0 http://127.0.0.1:4000
render5 5.0 http://127.0.0.1:4000
render5 0 https://llmgw.example.io
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L5")
is "cloud zero after a free stretch keeps the phantom (field 4)" "${4:-}" "5.0"
render5 5.2 https://llmgw.example.io
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L5")
delta="$(awk -v c="$2" -v b="$3" 'BEGIN{printf "%.2f", c-b}')"
is "free->cloud resume books only the cloud delta (0.20), not the free lifetime" "$delta" "0.20"
render5 5.9 https://llmgw.example.io
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L5")
delta="$(awk -v c="$2" -v b="$3" 'BEGIN{printf "%.2f", c-b}')"
is "...and keeps accruing normally afterwards" "$delta" "0.90"
is "phantom is consumed once cloud spend is booked (3 fields)" "$#" "3"

# --- A11: PHANTOM BASELINE (0.14.0). A multi-day LOCAL session must not dump its whole
# lifetime phantom anchor onto the new day. Field 5 carries the phantom INTO the day,
# exactly as field 3 carries the booked cumulative. Measured 2026-10-13: c441f503
# carried ~$73.77 of pre-midnight phantom inside a "~$427 saved today" statusline.
SID6="66666666-0000-0000-0000-000000000001"
L6="$TMP/.claude/cost-ledger/$SID6"
render6() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID6" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
printf '2020-01-01 0 0 73.77\n' > "$L6"   # prior-day local record (legacy 4-field shape)
render6 90.5 http://127.0.0.1:4000
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L6")
is "rollover writes the carried-in phantom as field 5" "${5:-MISSING}" "73.77"
is "rollover keeps the current anchor in field 4" "$4" "90.5"
is "rollover still books \$0 (field 2)" "$2" "0"
render6 91.5 http://127.0.0.1:4000
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L6")
is "same-day render keeps the established phantom baseline" "${5:-MISSING}" "73.77"
is "same-day render keeps the booked baseline" "$3" "0"

# --- A12: legacy SAME-DAY 4-field line (no field 5 yet): the phantom baseline starts at
# 0 — the old behaviour — and self-heals at the next UTC midnight, mirroring the way the
# 2-field legacy rule treats the booked baseline.
SID7="77777777-0000-0000-0000-000000000001"
L7="$TMP/.claude/cost-ledger/$SID7"
render7() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID7" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
printf '%s 0 0 12.0\n' "$(date -u +%F)" > "$L7"
render7 13.0 http://127.0.0.1:4000
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$L7")
is "legacy same-day line gets phantom baseline 0 (old behaviour)" "${5:-MISSING}" "0"
is "legacy same-day line still tracks the anchor" "$4" "13.0"

# --- A12b: COUNTER RESTART (option B). A local session whose counter restarted (phantom
# < frozen_cloud) resuming on cloud with cost < frozen_cloud must set baseline = phantom
# (local-only), NOT the old formula which goes negative → 0 → books the entire phantom
# as cloud spend. The local counter restarted, so phantom does NOT include the frozen
# cloud stretch — phantom and frozen_cloud are independent cumulative counters.
SID7b="77777777-0000-0000-0000-0000000000aa"
L7b="$TMP/.claude/cost-ledger/$SID7b"
render7b() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID7b" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render7b 30.0 https://llmgw.example.io     # cloud: cum=30 (frozen_cloud=30)
render7b 5.0 http://127.0.0.1:4000        # local: counter restarted, phantom=5 (< 30)
render7b 8.0 https://llmgw.example.io     # cloud resume: cost=8 (< 30, still restarted)
set -- $(cat "$L7b")
is "counter-restarted: baseline = phantom (5.0), not 0" "$3" "5.0"
delta="$(awk -v c="$2" -v b="$3" 'BEGIN{printf "%.2f", c-b}')"
is "counter-restarted: day_usd = new cloud spend only (3.00)" "$delta" "3.00"

# --- A13: TRANSITION LOG (0.14.0). Lane changes re-anchor state silently; each LANE
# CHANGE (never each render) appends one line so a wrong re-anchor is diagnosable after
# the fact — the same rationale as the history log (2026-08-08).
TR="$TMP/.claude/cost-ledger-transitions.log"
SID8="88888888-0000-0000-0000-000000000001"
render8() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID8" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render8 5.0 http://127.0.0.1:4000         # local stretch
render8 5.2 ""                            # back on cloud with real cost: guard re-anchors
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SID8")
is "local->cloud re-anchor still sets the cloud-delta baseline" "$3" "5.0"
if grep -q " $SID8 local->cloud " "$TR" 2>/dev/null; then
  ok "local->cloud transition is logged"
else
  bad "local->cloud transition is logged" "a local->cloud line" "$(cat "$TR" 2>/dev/null)"
fi
before=$(grep -c " $SID8 " "$TR" 2>/dev/null || true)
render8 5.9 ""                            # steady cloud render: must NOT log
after=$(grep -c " $SID8 " "$TR" 2>/dev/null || true)
is "steady cloud renders do not log" "$after" "$before"

# --- A14: CLOUD -> LOCAL is logged too (the freeze side of the guard), once.
SID9="99999999-0000-0000-0000-000000000001"
render9() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID9" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render9 4.64 ""
render9 5.10 http://localhost:8000
if grep -q " $SID9 cloud->local " "$TR" 2>/dev/null; then
  ok "cloud->local freeze is logged"
else
  bad "cloud->local freeze is logged" "a cloud->local line" "-"
fi
render9 14.37 http://localhost:8000       # still local: no second line
n=$(grep -c " $SID9 " "$TR" 2>/dev/null || true)
is "steady local renders do not log" "$n" "1"

# --- A15: FREE -> CLOUD with a zero render (the CARRY path) is logged.
SID10="aaaaaaaa-0000-0000-0000-000000000001"
render10() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID10" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render10 5.0 http://127.0.0.1:4000
render10 0 https://llmgw.example.io
if grep -q " $SID10 local->cloud-zero " "$TR" 2>/dev/null; then
  ok "local->cloud-zero carry is logged"
else
  bad "local->cloud-zero carry is logged" "a carry line" "-"
fi

# --- A16: NOISE GUARD. Ordinary single-lane sessions log nothing at all.
SID11="bbbbbbbb-0000-0000-0000-000000000001"
render11() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID11" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
render11 3.3 ""
SID12="cccccccc-0000-0000-0000-000000000001"
printf '{"session_id":"%s","cost":{"total_cost_usd":1.0}}' "$SID12" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="http://127.0.0.1:4000" sh "$WRAPPER" > /dev/null
is "cloud-only session logs no transition" "$(grep -c " $SID11 " "$TR" 2>/dev/null || true)" "0"
is "a session's FIRST render logs no transition" "$(grep -c " $SID12 " "$TR" 2>/dev/null || true)" "0"

# --- A17: RESUMED ON CLOUD WITH THE CLOUD LIFETIME RESTORED (measured 2026-11-23, ec04ea46).
# Cloud to $33.43, then a LOCAL stretch whose counter restarted at 0 (phantom only $1.21), then a
# resume on cloud the next UTC day that reports the frozen cloud cumulative ($33.43) verbatim.
# The phantom is smaller than the frozen figure, so it cannot contain the cloud stretch: the
# re-anchor formula (phantom - frozen + base) dropped the baseline to $1.21 and booked the whole
# pre-switch $33 to the new day. The counter restored the cloud lifetime: keep the baseline.
SID13="dddddddd-0000-0000-0000-000000000001"
L13="$TMP/.claude/cost-ledger/$SID13"
render13() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID13" "$1" \
  | HOME="$TMP" ANTHROPIC_BASE_URL="${2:-}" sh "$WRAPPER" > /dev/null; }
printf '%s\n' "2000-01-01 33.426108 4.944170800000002 1.206540000000001 0" > "$L13"
render13 33.426108 ""                     # resumed on cloud: restored cloud lifetime
# shellcheck disable=SC2046
set -- $(cat "$L13")
is "restored-cloud resume keeps the rolled-over baseline" "$3" "33.426108"
render13 42.42932979999997 ""
# shellcheck disable=SC2046
set -- $(cat "$L13")
delta="$(awk -v c="$2" -v b="$3" 'BEGIN{printf "%.2f", c-b}')"
is "restored-cloud resume books only today's cloud spend" "$delta" "9.00"
if grep -q " $SID13 local->cloud-restored " "$TR" 2>/dev/null; then
  ok "restored-cloud resume is logged as its own transition"
else
  bad "restored-cloud resume is logged as its own transition" "a local->cloud-restored line" \
    "$(grep " $SID13 " "$TR" 2>/dev/null)"
fi

# --- A18: an EMPTY $(date) must never write a malformed row (58 rows, 2026-11-19..22).
FAKEBIN="$TMP/fakebin"; mkdir -p "$FAKEBIN"
SID14="eeeeeeee-0000-0000-0000-000000000001"
HISTF="$TMP/.claude/cost-ledger-history.log"
render14() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$SID14" "$1" \
  | HOME="$TMP" PATH="$FAKEBIN:$PATH" ANTHROPIC_BASE_URL="" sh "$WRAPPER"; }
# (a) only the timestamp format comes back empty: ledger written, NO history row.
cat > "$FAKEBIN/date" <<'EOF'
#!/bin/sh
case "$*" in *T*) exit 0 ;; esac
exec /bin/date "$@"
EOF
chmod +x "$FAKEBIN/date"
render14 2.5 > /dev/null
is "empty timestamp: ledger record still written" "$(cut -d' ' -f2 "$TMP/.claude/cost-ledger/$SID14")" "2.5"
is "empty timestamp: no history row for the render" "$(grep -c "$SID14" "$HISTF" 2>/dev/null || true)" "0"
is "no history row ever starts blank" "$(grep -c '^ ' "$HISTF" 2>/dev/null || true)" "0"
# (b) date fails entirely: no dateless ledger record, statusline still renders.
printf '#!/bin/sh\nexit 0\n' > "$FAKEBIN/date"
out="$(render14 3.0)"
is "date unavailable: statusline still renders" "$out" "RENDERED_OK"
is "date unavailable: prior ledger record left intact" "$(cut -d' ' -f2 "$TMP/.claude/cost-ledger/$SID14")" "2.5"

# --- A7: fail-safe. The passthrough must survive a ledger it cannot write.
chmod 500 "$TMP/.claude/cost-ledger"
out="$(render 99 "")"
is "statusline still renders when the ledger is unwritable" "$out" "RENDERED_OK"
chmod 700 "$TMP/.claude/cost-ledger"

echo
echo "B. budget-tally.py — the live model must be priceable"

price_of() {  # $1 = model id -> "PRICED" or "UNPRICED"
  BUDGET_TALLY_LEDGER_DIR="$TMP/empty" python3 - "$1" <<'PY'
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("bt", os.environ["TALLY"])
bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt)
print("PRICED" if bt.rate_for(sys.argv[1]) else "UNPRICED")
PY
}

is "claude-opus-5 is priceable (the gap that returned \$0 for 44.3M tokens)" "$(price_of claude-opus-5)" "PRICED"
is "bracketed long-context variant normalizes" "$(price_of 'claude-opus-5[1m]')" "PRICED"
is "claude-opus-4-8 still priceable" "$(price_of claude-opus-4-8)" "PRICED"
is "claude-opus-5-5 is priceable (was excluded as unpriced on 2026-09-24)" "$(price_of claude-opus-5-5)" "PRICED"
is "claude-opus-5-5[1m] normalizes" "$(price_of 'claude-opus-5-5[1m]')" "PRICED"
is "claude-fable-5-1 is priceable" "$(price_of claude-fable-5-1)" "PRICED"
is "a dated snapshot id prices as its alias" "$(price_of claude-haiku-4-5-20251001)" "PRICED"
rate_of() {  # $1 = model, $2 = rate key -> $ per MTok
  BUDGET_TALLY_LEDGER_DIR="$TMP/empty" python3 -c '
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("bt", os.environ["TALLY"])
bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt)
print("%.2f" % (bt.rate_for(sys.argv[1])[sys.argv[2]] * 1e6))' "$1" "$2"
}
is "claude-opus-5-5 input is \$4/MTok, not Opus 5's \$5" "$(rate_of claude-opus-5-5 input)" "4.00"
is "claude-opus-5-5 cache read is \$0.20/MTok" "$(rate_of claude-opus-5-5 cache_read)" "0.20"
is "claude-fable-5-1 cache read is \$0.25/MTok" "$(rate_of claude-fable-5-1 cache_read)" "0.25"
is "a genuinely unknown model is still reported" "$(price_of claude-nonexistent-9)" "UNPRICED"

# --- B5: THE RECURRENCE GUARD. Every model id actually present in recent transcripts must be
# priceable. This is what fails at the NEXT model rename, instead of silently tallying $0.
mkdir -p "$TMP/transcripts"
printf '%s\n' '{"message":{"model":"claude-opus-5-5","usage":{"input_tokens":1}}}' > "$TMP/transcripts/t1.jsonl"
unpriced="$(python3 - <<'PY'
import glob, importlib.util, json, os
spec = importlib.util.spec_from_file_location("bt", os.environ["TALLY"])
bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt)
seen, bad = set(), set()
paths = sorted(glob.glob(os.path.join(os.environ["TMP"], "transcripts", "*.jsonl")),
               key=os.path.getmtime, reverse=True)[:25]
for p in paths:
    try:
        with open(p, errors="ignore") as f:
            for line in f:
                if '"model"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                m = (d.get("message") or {}).get("model")
                if m and m not in seen:
                    seen.add(m)
                    if not bt.is_non_billable(m) and bt.rate_for(m) is None:
                        bad.add(m)
    except OSError:
        continue
print(",".join(sorted(bad)))
PY
)"
is "no model id in the 25 most recent transcripts is unpriceable" "${unpriced:-none}" "none"

# --- B6: <synthetic> must be silently non-billable, not reported as a pricing gap.
noise="$(python3 - <<'PY'
import importlib.util, os
spec = importlib.util.spec_from_file_location("bt", os.environ["TALLY"])
bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt)
_t, _p, unknown = bt._price({"<synthetic>": {"input":0,"output":0,"cache_write_5m":0,
                                             "cache_write_1h":0,"cache_read":0}})
print(",".join(sorted(unknown)) or "none")
PY
)"
is "<synthetic> is not reported as an unpriced model" "$noise" "none"

# --- B7: a LOCAL model served under its on-disk path is non-billable, not a pricing gap.
# Regression for the 2026-09-03 recurrence-guard hit: local inference is free compute, and
# reporting it as "unpriced" is how a genuine gap gets lost in permanent noise. The second
# half of the assertion is the one that matters — a bare cloud slug must STILL be reported.
localnoise="$(python3 - <<'PYSNIP'
import importlib.util, os
spec = importlib.util.spec_from_file_location("bt", os.environ["TALLY"])
bt = importlib.util.module_from_spec(spec); spec.loader.exec_module(bt)
zero = {"input":0,"output":0,"cache_write_5m":0,"cache_write_1h":0,"cache_read":0}
_t, _p, unknown = bt._price({"/Users/me/.models/Ornith-1.5-35B-A3B-MLX-4bit": zero,
                             "claude-imaginary-7": zero})
print(",".join(sorted(unknown)) or "none")
PYSNIP
)"
is "a local path-style model id is not reported as unpriced" "$localnoise" "claude-imaginary-7"

. "$(cd "$(dirname "$0")" && pwd)/helpers/markup_section.inc"

# --- 0.9.1: a FREE session (local or remote free-API, both reached via a localhost
# ANTHROPIC_BASE_URL) must not print the cap WARNING — its own turns are $0 and the alarm
# reads as "this session is burning budget". The CONTROL half matters most: the same
# over-threshold ledger on the cloud endpoint must still warn, or the gate proves nothing.
FREE_LEDGER="$TMP/free-ledger"; mkdir -p "$FREE_LEDGER"
printf '%s\t36.00\t0\n' "$(date -u +%F)" > "$FREE_LEDGER/aaaaaaaa-0000-0000-0000-000000000001"
tally_at() {  # $1 = ANTHROPIC_BASE_URL, $2 = mode ("" or --check)
  HOME="$TMP" BUDGET_TALLY_LEDGER_DIR="$FREE_LEDGER" BUDGET_TALLY_PROJECTS_DIR="$TMP/none" \
    BUDGET_TALLY_STAMP="$TMP/stamp-$RANDOM" COST_TRACKER_MARKUP=1 BUDGET_TALLY_CAP_USD=40 ANTHROPIC_BASE_URL="$1" \
    python3 "$TALLY" ${2:+"$2"} 2>&1
}
case "$(tally_at '' '')" in
  *"WARNING"*) ok "control: a cloud session over the threshold still warns" ;;
  *) bad "control: a cloud session over the threshold still warns" "WARNING" "$(tally_at '' '')" ;;
esac
for url in http://localhost:8001 http://127.0.0.1:4141; do
  for mode in '' --check; do
    out="$(tally_at "$url" "$mode")"
    case "$out" in
      *"WARNING"*|*"systemMessage"*) bad "no cap warning in a free session ($url ${mode:-start})" "no warning" "$out" ;;
      *) ok "no cap warning in a free session ($url ${mode:-start})" ;;
    esac
  done
done

# --- 0.5.1: --help is answered, never silently RUN -----------------------------------
# Before this, --help fell through to the SessionStart path and printed a LIVE spend line,
# so probing the script both triggered the work and produced output that read as help.
TALLY="$(cd "$(dirname "$0")" && pwd)/../bin/budget-tally.py"
H="$(python3 "$TALLY" --help 2>&1 </dev/null)"
case "$H" in
  *"tally today's Claude Code API spend"*) ok "--help explains what the script does" ;;
  *) bad "--help explains what the script does" "a purpose line" "$H" ;;
esac
case "$H" in
  *"--check"*) ok "--help documents the --check mode" ;;
  *) bad "--help documents the --check mode" "--check" "$H" ;;
esac
case "$H" in
  *"COST_TRACKER_CAP_USD"*) ok "--help documents the env vars" ;;
  *) bad "--help documents the env vars" "COST_TRACKER_CAP_USD" "$H" ;;
esac
# The tell that it did not RUN: a real run always prints "today's spend ... $<digit>".
# The warning keeps its ledger-only figure — the shared-scope snapshot it could
# have consumed is retired (0.29.0).
tally_shared() {  # $1 = COST_TRACKER_CONFIG_DIR
  HOME="$TMP" BUDGET_TALLY_LEDGER_DIR="$FREE_LEDGER" BUDGET_TALLY_PROJECTS_DIR="$TMP/none" \
    BUDGET_TALLY_STAMP="$TMP/stamp-$RANDOM" COST_TRACKER_MARKUP=1 BUDGET_TALLY_CAP_USD=40 \
    COST_TRACKER_CONFIG_DIR="$1" ANTHROPIC_BASE_URL="" \
    python3 "$TALLY" 2>&1
}
OUT="$(tally_shared "$TMP/no-config")"
case "$OUT" in
  *'$36.00'*) ok "the warning shows the ledger-only figure" ;;
  *) bad "the warning shows the ledger-only figure" "'\$36.00'" "$OUT" ;;
esac
case "$OUT" in
  *shared*) bad "no 'shared' label is ever printed" "no 'shared'" "$OUT" ;;
  *) ok "no 'shared' label is ever printed" ;;
esac

if printf '%s' "$H" | grep -q "today's spend"; then
  bad "--help does not print a live tally" "no live tally" "printed one"
else
  ok "--help does not print a live tally"
fi
python3 "$TALLY" --nope >/dev/null 2>&1
rc=$?   # captured: inside the else branch $? is the [ test's status, not the script's (SC2319)
if [ "$rc" -eq 2 ]; then ok "an unrecognised flag exits 2"; else bad "an unrecognised flag exits 2" "exit 2" "exit $rc"; fi

echo "D. per-key hint field (trailing k=<last4>) on session + history rows"
# The wrapper probes bin/key_identity.py (copied next to it) whose gateway
# allowlist here is just the host_map in the throwaway config dir.
cp "$SCRIPTS_DIR/key_identity.py" "$SCRIPTS_DIR/cost_connection.py" "$TMP/bin/"
KEYCFG="$TMP/.claude/cost-tracker"; mkdir -p "$KEYCFG"
cat > "$KEYCFG/cap.json" <<'JSON'
{"contract": 2, "connection": {"host_map": {"gw-key.example.test": "fake-gw"}}}
JSON

renderk() {  # $1 = sid, $2 = cost, $3 = base url, $4 = token ("" = unset)
  printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$1" "$2" \
    | HOME="$TMP" COST_TRACKER_CONFIG_DIR="$KEYCFG" ANTHROPIC_BASE_URL="$3" \
      ANTHROPIC_AUTH_TOKEN="$4" sh "$WRAPPER"
}

# --- D1: known gateway + token -> session row gets k=<last4> as field 4, history row as field 7.
SIDK="12121212-1212-1212-1212-121212121212"
LK="$TMP/.claude/cost-ledger/$SIDK"
out="$(renderk "$SIDK" 6.25 "https://gw-key.example.test/v1" "sk-fake-00000000wxyz")"
is "D1: passthrough still verbatim with a key hint" "$out" "RENDERED_OK"
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$LK")
is "D1: session row has the hint as a 4th field" "$#" "4"
is "D1: hint field is k=<last4> only" "${4:-MISSING}" "k=wxyz"
is "D1: booked cumulative unchanged" "$2" "6.25"
hist_line="$(grep " $SIDK " "$TMP/.claude/cost-ledger-history.log" | tail -1)"
# shellcheck disable=SC2086  # word splitting IS the record parser (as in A6)
set -- $hist_line
is "D1: history row has the hint as field 7" "${7:-MISSING}" "k=wxyz"

# --- D2: api.openai.com pairing is NOT tagged (URL allowlist, not key shape).
SIDK2="13131313-1313-1313-1313-131313131313"
renderk "$SIDK2" 1.5 "https://api.openai.com/v1" "sk-fake-00000000wxyz" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SIDK2")
is "D2: direct-provider URL gets no hint (3 fields)" "$#" "3"

# --- D3: local lane + token -> no hint (local spend is never a gateway key's).
SIDK3="14141414-1414-1414-1414-141414141414"
renderk "$SIDK3" 8.0 "http://127.0.0.1:4000" "sk-fake-00000000wxyz" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SIDK3")
is "D3: local render keeps the 6-field shape (option B adds frozen_cloud), no hint" "$#" "6"

# --- D4: known gateway but no token -> no hint.
SIDK4="15151515-1515-1515-1515-151515151515"
renderk "$SIDK4" 2.0 "https://gw-key.example.test/v1" "" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SIDK4")
is "D4: gateway without a token env writes no hint" "$#" "3"

# --- D5: unknown host (not in the allowlist) + token -> no hint.
SIDK5="16161616-1616-1616-1616-161616161616"
renderk "$SIDK5" 2.0 "https://unknown.example.net" "sk-fake-00000000wxyz" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SIDK5")
is "D5: unknown host is not a gateway (no hint)" "$#" "3"

# --- D6 (0.26.0): a resumed process renders 0 after a HINTED cloud line. The trailing
# k= token must not be read as field 4 (the local phantom): it fired the local->cloud
# zero-carry and wrote "<day> <cum> <base> k=old <phbase> k=new" — two k= tokens, a
# QUARANTINED ledger line (105 transitions 2026-11-25..29, carried_phantom=k=...).
renderk "$SIDK" 0 "https://gw-key.example.test/v1" "sk-fake-00000000abcd" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$LK")
is "D6: zero render after a hinted line keeps ONE k= token" \
  "$(printf '%s\n' "$@" | grep -c '^k=')" "1"
is "D6: and it is the live key's" "$(printf '%s\n' "$@" | grep '^k=')" "k=abcd"
is "D6: no local->cloud zero-carry is logged for a cloud->cloud resume" \
  "$(grep -c "$SIDK local->cloud-zero" "$TMP/.claude/cost-ledger-transitions.log" 2>/dev/null)" "0"

# --- D7 (2026-12-11): a key-switch-helper launch strips the token env and serves the key
# via apiKeyHelper; the render must still tag the key from the helper's state-cli label
# (those sessions read as "unattributed" before). Fake key store: one row, last-4 "kvsw".
KSDIR="$TMP/keyswitch"; mkdir -p "$KSDIR"; printf 'Fake-Code\n' > "$KSDIR/state-cli"
KSJOY="$TMP/joyia-home"; mkdir -p "$KSJOY"
python3 -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('CREATE TABLE ai_keys(name TEXT, key TEXT)'); c.execute(\"INSERT INTO ai_keys VALUES ('Fake-Code','sk-fake-00000000kvsw')\"); c.commit()" "$KSJOY/joyia.db"
SIDK7="17171717-1717-1717-1717-171717171717"
printf '{"session_id":"%s","cost":{"total_cost_usd":3.5}}' "$SIDK7" \
  | env -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_API_KEY HOME="$TMP" COST_TRACKER_CONFIG_DIR="$KEYCFG" \
    ANTHROPIC_BASE_URL="https://gw-key.example.test/v1" JOYIA_KEYSWITCH_SESSION=1 \
    KEYSWITCH_CONFIG_DIR="$KSDIR" COST_TRACKER_JOYIA_HOME="$KSJOY" sh "$WRAPPER" > /dev/null
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SIDK7")
is "D7: key-switch session (no token env) is tagged from state-cli" "${4:-MISSING}" "k=kvsw"

echo "E. sourced resolver must not see the caller's positional args (regression, 2026-12-08)"
# The wrapper does `set -- <fields>` while reading a prior ledger row; with ct-python.sh
# sourced next to it, the resolver's old top-level arg case saw $1 and `exit 2`ed the
# parent — killing every cloud render after a session's first. Ship the sibling too.
cp "$SCRIPTS_DIR/ct-python.sh" "$TMP/bin/"
chmod +x "$TMP/bin/ct-python.sh"
OUT1="$(render 10.0 "https://llmgw.example.test")"; RC1=$?
H1="$(wc -l < "$TMP/.claude/cost-ledger-history.log" 2>/dev/null || echo 0)"
OUT2="$(render 12.5 "https://llmgw.example.test")"; RC2=$?
H2="$(wc -l < "$TMP/.claude/cost-ledger-history.log" 2>/dev/null || echo 0)"
if [ "$RC1" -eq 0 ] && [ -n "$OUT1" ]; then ok "first cloud render passes through (rc 0, output)"; else bad "first render" "rc 0 + output" "rc $RC1 out ${OUT1:-<empty>}"; fi
if [ "$RC2" -eq 0 ] && [ -n "$OUT2" ]; then ok "SECOND cloud render (prior row exists, set -- ran) still passes through"; else bad "second render" "rc 0 + output" "rc $RC2 out ${OUT2:-<empty>}"; fi
is "second render rewrote the session ledger line with the new cum" \
  "$(tail -1 "$LEDGER" 2>/dev/null | awk '{print $2}')" "12.5"
is "second render appended exactly one history row" "$((H2 - H1))" "1"

# --- LP: a loopback URL whose port has a LIVE local-proxy descriptor (llm-proxies/<port>.json)
# is a proxy to a paid gateway, not a free lane: book the REAL cost. Without one (or with a dead
# one) the old local gate stands.
echo "LP. cost-ledger-capture.sh — a local proxy to a paid gateway books real cost"
cp "$SCRIPTS_DIR/local_proxy.py" "$TMP/bin/"
LPDIR="$TMP/llm-proxies"; mkdir -p "$LPDIR"
sleep 300 & LPPID=$!
LPSTART="$(LC_ALL=C ps -o lstart= -p "$LPPID" | tr -s ' \t' '__' | sed 's/^_//; s/_$//')"
write_lp() {  # $1 = pid
  printf '{"schema":1,"name":"t","port":4135,"pid":%s,"proc_start":"%s","upstream":{"base_url":"https://gw.example.test"},"credential":{"kind":"unknown"},"free_models":[]}' \
    "$1" "$LPSTART" > "$LPDIR/4135.json"
}
render_lp() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$1" "$2" \
  | HOME="$TMP" COST_TRACKER_PROXY_DIR="$LPDIR" ANTHROPIC_BASE_URL="http://127.0.0.1:4135" sh "$WRAPPER" > /dev/null; }
SIDLP="cccccccc-0000-0000-0000-000000000001"
render_lp "$SIDLP" 0
write_lp "$LPPID"
render_lp "$SIDLP" 7.25
# shellcheck disable=SC2046  # word splitting IS the record parser (as in A1)
set -- $(cat "$TMP/.claude/cost-ledger/$SIDLP")
is "a live local-proxy descriptor books the real cost" "$2" "7.25"
SIDLP2="cccccccc-0000-0000-0000-000000000002"
kill "$LPPID" 2>/dev/null; wait "$LPPID" 2>/dev/null
render_lp "$SIDLP2" 4.5
# shellcheck disable=SC2046
set -- $(cat "$TMP/.claude/cost-ledger/$SIDLP2")
is "a DEAD proxy's descriptor keeps the local gate (\$0)" "$2" "0"
rm -f "$LPDIR/4135.json"
SIDLP3="cccccccc-0000-0000-0000-000000000003"
render_lp "$SIDLP3" 4.5
# shellcheck disable=SC2046
set -- $(cat "$TMP/.claude/cost-ledger/$SIDLP3")
is "no descriptor keeps the local gate (\$0)" "$2" "0"
# M2 QC: the DEFAULT dir (what real users hit), a query in the URL, and a bad override.
sleep 300 & LPPID=$!
LPSTART="$(LC_ALL=C ps -o lstart= -p "$LPPID" | tr -s ' \t' '__' | sed 's/^_//; s/_$//')"
mkdir -p "$TMP/xdg/llm-proxies"
LPDIR="$TMP/xdg/llm-proxies"; write_lp "$LPPID"
render_xdg() { printf '{"session_id":"%s","cost":{"total_cost_usd":%s}}' "$1" "$2" \
  | HOME="$TMP" XDG_STATE_HOME="$TMP/xdg" ANTHROPIC_BASE_URL="$3" sh "$WRAPPER" > /dev/null 2>"$TMP/lp.err"; }
SIDLP4="cccccccc-0000-0000-0000-000000000004"
render_xdg "$SIDLP4" 6.5 "http://127.0.0.1:4135"
# shellcheck disable=SC2046
set -- $(cat "$TMP/.claude/cost-ledger/$SIDLP4")
is "the default XDG_STATE_HOME/llm-proxies descriptor books the real cost" "$2" "6.5"
SIDLP5="cccccccc-0000-0000-0000-000000000005"
render_xdg "$SIDLP5" 2.5 "http://127.0.0.1:4135?x=1#f"
# shellcheck disable=SC2046
set -- $(cat "$TMP/.claude/cost-ledger/$SIDLP5")
is "a path or query after the port still finds the descriptor" "$2" "2.5"
SIDLP6="cccccccc-0000-0000-0000-000000000006"
printf '{"session_id":"%s","cost":{"total_cost_usd":3.0}}' "$SIDLP6" \
  | HOME="$TMP" COST_TRACKER_PROXY_DIR="$TMP/nope" ANTHROPIC_BASE_URL="http://127.0.0.1:4135" sh "$WRAPPER" > /dev/null 2>"$TMP/lp.err"
# shellcheck disable=SC2046
set -- $(cat "$TMP/.claude/cost-ledger/$SIDLP6")
is "a set-but-invalid override reads like every Python site: the local gate (\$0)" "$2" "0"
is "…and the bad override is named on stderr" "$(grep -c COST_TRACKER_PROXY_DIR "$TMP/lp.err")" "1"
kill "$LPPID" 2>/dev/null; wait "$LPPID" 2>/dev/null

echo
printf 'passed %s, failed %s\n' "$PASS" "$FAIL"
[ "$FAIL" -eq 0 ]
