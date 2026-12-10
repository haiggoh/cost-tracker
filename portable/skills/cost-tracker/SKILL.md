---
name: cost-tracker
description: "Use when reporting, reconciling, or reasoning about Claude Code API spend — today's cost, a session's cost, whether a budget cap is close, what local offload saved, or why two spend figures disagree. Also use before writing any dollar figure about token spend into a message, a note, or a status line, and when the cost ledger looks wrong (a total that exceeds the cap, a session counted twice, a figure that dropped). ALSO use whenever the daily budget cap has changed, was raised or lowered, or the user says the cap is wrong / out of date — that is a `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' cap --learn`, which re-reads the cap from the gateway's own refusal message. ALSO use when spend looks systematically LOW against a budget, when a gateway or LiteLLM account bills more than the reported figure, or the user asks why the cap is hit earlier than the total suggests — that is the fee/gap pair: `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' fee` shows the published factor, `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' calibrate --learn-gap` measures an unexplained one. Do NOT use for non-spend statusline work or for gateway auth problems."
---

# cost-tracker

## Shared host accounting

For Claude Code + Codex together, run `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report --today --combined`
(or `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' statusline --combined`). The three columns and JSON `shared`
object name each host and the combined token-derived estimate. Quote coverage and
UTC refresh time with the total. Exit 2 means incomplete; missing data is not zero.
Gateway billing/reserved spend and per-key membership remain unverified. An explicit
`--refresh-prices` queries the existing endpoint price cache without inference.
See README "Shared Claude Code and Codex daily estimate" for storage and overrides.

## The one rule

**Every dollar figure names its own membership.** An unlabelled figure is not a
minor style problem; it is the failure mode this tool was built after.

(The 2026-08-10 membership incident that motivated this rule: [docs/history-and-incidents.md](../../docs/history-and-incidents.md).)

| Axis | Means | Never |
|---|---|---|
| `session` | one session's LIFETIME cost, possibly across several UTC days | called "today" |
| `today` | gateway spend across ALL sessions with an entry on one UTC day | assumed to exclude the current session |
| `local` | localhost inference — free compute, reported as savings | added to cloud spend |

The status line's session-lifetime `$cost` and this segment's `today:` each say their
axis out loud for exactly that reason.

## NEVER quote a raw spend number from the ledger or a JSON field

**Read this even if you read nothing else on this page.**

Stored numbers are **list price**; a reselling gateway bills **more**, so a stored
number under-reports what the user is charged.

**So: do not read spend out of `~/.claude/cost-ledger/*`, out of a transcript's
`total_cost_usd`, or out of a `cloud_usd` JSON field, and put it in front of the
user. Run the command instead:**

```bash
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' statusline    # one line, correct
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report        # the full table, correct
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report --today  # today's spend, correct
```

Every one of these applies the markup for you. **Whatever they print is the number
to say. Nothing else is.**

| If you want | Run this | Do NOT |
|---|---|---|
| today's spend | `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' statusline` | `cat` a ledger file and add it up |
| a session's cost | `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report` | read `total_cost_usd` from the transcript |
| is the cap close? | `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' statusline` | compare a raw total to `$40` yourself |

### Which axis a figure is on

The recording stays at list price — the canonical measurement — and the markup is
applied on top at every user-facing surface, so both figures in a pair sit on the
**gateway axis** the refusal message quotes:

| Surface | Shows | Axis |
|---|---|---|
| status line segment | `today: cloud $37.35/$40 gw` | gateway — both figures |
| `budget-tally` warning | `$37.35 of $40 cap (gateway ×1.24 applied)` | gateway — both figures |
| `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report` | `TOTAL cloud` **and** `billed (gw)`, each labelled | both, named |
| the ledger on disk | `2026-09-11 30.12 0` | list price — never shown raw |

## Commands

```
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report                      # today, per-session table
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report --week   --json      # 7 days; --month, --since YYYY-MM-DD
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' statusline                  # today: cloud $30.12/$40 · local saved $4.80
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' doctor                      # quarantined records + resolved config
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' calibrate                   # our daily totals vs the gateway's own figure
sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' fee                         # the published gateway fee and its source (1 = list price)
```

Quote the table rather than retyping numbers out of it.

## Reading it honestly

- **A quarantined record is not a missing one.** It counts as $0, is excluded from
  every figure, and is listed by `doctor` with a reason. Never describe a total as
  complete while records are quarantined; say how many sessions are affected.
- **The cap is LEARNED, not remembered.** llmgw's `/key/info` is 403 for a scoped
  virtual key, so the cap cannot be asked for — but the gateway states it whenever it
  refuses: `Budget has been exceeded! Key=… Current cost: 40.11, Max budget: 40.0`.
  That turn is persisted, so `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' cap --learn` reads the cap out of the newest
  refusal and stores it with its provenance. **When the user says the cap changed, run
  `--learn`** — the newest refusal wins. An explicit `COST_TRACKER_CAP_USD` still beats
  it, and with neither, spend prints no denominator. Never substitute a remembered
  number for a read one; `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' cap` shows exactly which refusal a cap came from.
- **Prose that quotes the refusal is not evidence.** The learner keys on
  `isApiErrorMessage` (set only on a real rejected turn) — conversation *about* a
  budget kill must never teach the cap.
- **A premature kill is not a key-wide block.** Several sessions on one key can keep
  spending after one is killed early; that refusal renders as
  `early refusal — key still in use by <n> session(s)`, never walled / `CAP REACHED`.
  With ≥ 2 sessions on one key near the cap the statusline adds "Several sessions are
  using this key close to its limit…" — move one to another key.
- **`local saved: not measured` is not `$0.00`** — zero saved claims work happened;
  not-measured says nothing priced it.
- **A period longer than today comes from the history log**, grouped by
  `(session_id, utc_date)` with the last row winning. Rows are cumulative
  snapshots: summing them multiplies a session by how many times it rendered.
  Since 0.23.0 the day is the sum of the group's counter-stream growth (rows may
  carry `p=<pid>`).
- **Local sessions show $0 cloud by design** (a local render zeroes the cost field;
  a 3-field zero is honestly `zero`, not asserted local). Either way it is $0.
- **A figure marked `*` is a FLOOR, not an estimate** — reset seen, no pre-reset
  history rows: say "at least $X". Since 0.23.0, streams recover it and no `*` shows.
- **`≈ inferred` = untagged rows attributed to the key their own counter stream
  later showed** — never shown as observed (`by_key_inferred` in `keys --json`).
- **Reconstructed past days are `≈ inferred` too.** `keys --reconstruct --since D` is a
  DRY RUN: show the before → after table and violations, `--write` only on the user's OK.
  A cap inherits only within one login route — never quote one key's cap for another
  gateway's key.

## ⚠️ On a reselling gateway, an ACCURATE total still under-predicts the cap

(Calibration history: [docs/history-and-incidents.md](../../docs/history-and-incidents.md). Rule that stays: **`today` is a FLOOR against the cap** — say so when the number decides headroom.)

- **First, since 0.15.0: run `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' prices`.** A gateway that publishes its own
  price table (LiteLLM `/model/info`) is priced from THAT table, learned automatically in the
  background. Its rows are the bill, so no fee or gap needs learning, and a stored gap shows as
  SUPERSEDED. The fee/gap steps below apply only to a gateway that publishes no table. Never
  assume "list price + a reseller's published fee": that assumption once hid a flat ×1.10
  regional-endpoint price behind a ×1.05 fee and a ×1.047 "unknown gap".
- Run `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' connection` to see which fee and gap apply on this machine. If a factor
  is recorded, `statusline` and `budget-tally` already report against the **effective** cap
  and you can quote the percentage as-is.
- If `calibrate` shows a steady ratio with no gap recorded, run
  `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' calibrate --learn-gap` (alias `--learn-markup`); it refuses unless ≥5
  calibrated days agree — a refusal is a result, not a failure.
- **On a normal Anthropic account none of this applies**, the factor is `1.0`, and no gap
  can ever be learned (it takes a gateway refusal message, which never occurs). Do not go
  hunting for a missing 20% there.
- **Still never close a gap by scaling or clamping OUR figure** — the markup is a
  separate provenance-carrying axis, not a fudge factor. Ruled out, don't re-investigate:
  day-boundary misattribution, missing sessions, long-context premium, tokenizer
  inflation, a second key consumer.

## When a figure looks wrong

1. `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' calibrate` — is this day's total externally wrong, and by how much?
2. `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' doctor` — quarantine first, grouped by session.
3. `sh '$CLAUDE_PLUGIN_ROOT/scripts/ct-door' '$CLAUDE_PLUGIN_ROOT/scripts/cost-tracker.py' report --json` — the exact per-session split.
4. `~/.claude/cost-ledger-history.log` — one row per statusline render, so an
   anomaly stays diagnosable after the per-session file has been overwritten.

Never "fix" a figure by clamping it. A cumulative below its carried-in baseline is a
resumed counter; clamping the negative delta to 0 reported $16.07 of real spend as
$0.00 (2026-08-26). Anchor at the reset; since 0.23.0 history streams recover pre-reset
spend — only a ledger-only reset is a floor.

## Wiring on a machine

One status line per machine; this plugin never claims it. `install/wire-statusline.sh` (dry-run by default) wires `~/.claude/scripts/` copies at the plugin, with backup and rollback.

## Branding (💸)

The daily-cap warning leads with 💸 (this plugin's credit moment); routine, free-lane and
statusline lines stay unbranded. When working under this skill or replying to /cost-today,
lead with 💸 cost-tracker:.
