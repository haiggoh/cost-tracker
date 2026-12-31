# 💸 cost-tracker

Reports Claude Code spend on **three explicitly labelled axes** — session lifetime,
today across all sessions, and free local inference — from the authoritative
statusline cost ledger.

```
$ cost-tracker report
cost-tracker — period: today (UTC 2026-09-03)
membership: all sessions with a ledger or history entry on this UTC day

session       axis           today $  session lifetime $
--------------------------------------------------------
4fd535b8-89d  cloud            12.98               17.79
9ab6ba79-5ea  local             0.00                0.00
af719d53-2fe  cloud             1.85                1.85
--------------------------------------------------------
TOTAL cloud                    14.83                   —
cap                            40.00          (37% used)
local saved   local             0.00      (0 dispatches)
```

## Shared Claude Code and Codex daily estimate

Run `cost-tracker report --today --combined` from either host. It refreshes local
Codex usage without inference and prints separate **Claude Code USD**, **Codex USD**
and **Combined USD** columns. `--json` adds a `shared` object with numeric totals,
UTC dates, refresh time, price-cache timestamps, scope and coverage diagnostics.
`cost-tracker statusline --combined` returns the same combined estimate compactly.
The existing report, statusline and JSON fields keep their Claude-only contract.

Codex response records and incremental import cursors live in
`~/.claude/cost-ledger/codex/usage.sqlite3`, beneath the existing shared ledger.
Claude's cumulative ledger and history remain authoritative for Claude. The database
stores token categories, session/provider/model attribution and response IDs; it
stores no credentials or prompts. SQLite transactions serialize concurrent queries.
Native response IDs deduplicate imported/resumed records. Older CLI cumulative
records are estimated separately and are replaced by native records when available;
imported history placeholders with zero billable categories do not become new spend.

Codex is priced from the existing `proxy-prices.json` cache, using the endpoint's
published ordinary-input, cache-read, cache-creation and output rates, including
context and service tiers. Canonical GPT rows apply verbatim: the Claude-derived
markup is never multiplied into a listed GPT price. The combined report exposes
the price-table source and URL, while Claude's own factor remains separate. If Codex has one priced gateway and the
report lacks Claude connection credentials, it infers Claude's common gateway,
labels that inference and marks coverage incomplete. An explicit Claude connection
or credential prevents that inference. Reasoning tokens are already in output and
are not added again. To refresh prices, run `cost-tracker report --combined --refresh-prices`.
The credential comes from the Codex provider's `env_key` (normally
`OPENAI_API_KEY`) or an explicit `COST_TRACKER_CODEX_TOKEN`. No inference is sent.

### Cost panel in Codex desktop (built-in browser, no MCP server)

Select the **cost-panel** skill (mention `$cost-panel` where the skill picker supports
that syntax), or ask Codex to **open the cost panel**. It starts an on-demand local
helper and opens the URL in the app's right-hand browser panel through `open_in_codex`.
Claude's `/cost-panel` command belongs to the Claude mod engine; it does not register
an equivalent Codex slash command.

**Today**, **7 days**, **30 days** and **Refresh** reuse the existing CLI and pure view.
The page refreshes every 30 seconds while visible; the helper exits after 120 seconds
without requests. Reopen the skill if the view expires. No new MCP server, persistent
daemon, ledger or pricing calculation is installed. Node >=22.6 with
`--experimental-strip-types` is required. From a source checkout, run
`node --experimental-strip-types bin/cost-panel.mjs` and use the printed JSON URL.
The portable helper lives at `scripts/cost-panel.mjs`. Open its returned localhost URL;
opening `hooks/cost-panel.html` directly shows only a design preview and cannot fetch data.

Codex's session model/context/free-session rows are not yet supplied by this adapter;
its session key is explicitly unknown. Gateway figures keep their timestamp, and cached
range windows keep their actual dates. The panel does not certify current budget headroom.

### Dedicated Claude cost panel (pane mod, no MCP server)

`/cost-panel` toggles a **Cost Tracker** pane wherever the surface seats it — Claude Code
terminal and the Claude desktop app's Code tab. Codex uses the browser workflow above.
The Claude pane reads `cost-tracker statusline --fast --json`, the same per-key
producer the status line reads — no MCP server, no shared-scope snapshot. Rows: today's
date (UTC), the all-keys total in gateway $ (never divided by one key's cap), then one
row per key with its gateway $ ((ledger slice + desktop-transcript estimate) × markup),
its own cap ("≈" when approximate), CAP REACHED, and any gateway or early-refusal note;
sub-rows show "of which estimated …" (Code tab and Cowork, from desktop transcripts) and
"of which inferred …". Per-key figures are a floor — other clients on the same key are
not seen from this machine — followed by unattributed spend and the total "estimated, no
ledger line" figure. Unreadable CLI output shows an error line, never $0.00. Refresh is
single-flight, at most every 30 s, only while the pane is mounted; a closed pane runs
nothing.

Three buttons under the header switch the view: **Today** (the rows above), **7 days** and
**30 days** (0.36.0). A day view reads `cost-tracker range --days N --fast --json`, a cache
read: one row per UTC day, a meter against the known keys' caps summed, "est." on a day that
comes from the estimate, then the average per day and the peak day. While the cache builds the
pane shows a loading line; a rebuild still pending after 600 s shows an error line with Refresh.

In a **free-lane session** (a free API through the free-agents proxy, or a local model; 0.37.0) the
panel says what the session *saved*, as the status line does: the session's model rows without
their `session $` figure (for a free session that figure is the phantom, not money spent), then
`free api session saved $X · today: $Y saved with free agents`, then the paid keys unmarked under
**PAID KEYS TODAY** (no key is in use, so no cap verdict). The band shows the same saved row in
place of the key meter, and the 7 / 30 day rows add a green `saved $Z` on days free sessions saved
more than half a cent. The mod names the lane by passing the session's `ANTHROPIC_BASE_URL` to
`cost-tracker session-info --base-url` (loopback + the proxy band = free API, ports 8000–8010 =
local). A surface that does not hand the variable to the mod, or a URL no rule claims, draws the
paid panel exactly as before. Verified against transcripts and the status line's own rule; **not
yet run inside the 3P desktop app**, where it is unknown whether the app passes the variable.

The mod is seat-aware (the engine's `session.start` event carries `surface`): in the
**Claude desktop Code tab**
the pane opens **on by default** at launch — a widget seat renders a one-line glance
instead of the full pane. In the **terminal TUI** the pane stays **optional** and opens
only via `/cost-panel`.

These are **token-derived estimates**, not gateway-confirmed billing or reserved
spend. Historical endpoint attribution uses current Codex provider configuration;
Claude's old ledger carries no endpoint/key attribution. Per-key membership is
therefore explicitly unverified. Missing prices, malformed records, legacy-only
usage or quarantined Claude records make the result **INCOMPLETE** and exit **2**;
the known numeric total remains visible. A total is not permission to spend the
apparent headroom. Price refresh failure preserves the previous cache.

Optional overrides: `COST_TRACKER_CODEX_HOME` selects an existing native transcript
root; `COST_TRACKER_LEDGER_DIR` and `COST_TRACKER_CONFIG_DIR` select the shared
ledger and existing config/cache locations. Both hosts must use the same locations.
Invalid explicit Codex roots fail visibly. No hook, setting, or provider is rewired.

## Why the labels are the feature

A spend line once read "prior sessions ≈ $4.16" while the real figure was $18.16.
Nothing was mis-added: the label had inferred its own membership from session age,
and a session running since the previous day already had a ledger entry. So every
figure here names what it sums, the total fills only the period column (summing
overlapping lifetime cumulatives across sessions is a meaningless number), and the
per-session table is printed so a reader can audit the label instead of trusting it.

## Per-key budgets

When a gateway caps PER KEY (not per account), cost-tracker attributes every spend
record to the last-4 hint of the key that paid at record time and shows each key
against its own cap — numbers from different keys are never mixed.

- **Identity = last-4 hint only** (`sk-...xxxx`, the gateway's own refusal format).
  The capture wrapper appends it to ledger rows as a trailing `k=<hint>` token
  (append-only: old readers ignore it). A full key value is never read beyond the
  last-4 slice, printed, logged or stored.
- **Pairing is by URL, never by key shape**: a key counts toward a gateway budget
  only when the probed app config pairs it with that gateway's base URL (known via
  the provider registry, `host_map`, or the cached price tables). A key under
  `api.openai.com` is never tagged as a gateway key.
- **Probed per app at capture/refresh time**: Claude Code CLI (statusline process
  env), Codex (`~/.codex/config.toml` provider `base_url`/`env_key`, else
  `auth.json`), Claude Desktop 3P (`configLibrary/*.json`
  `inferenceGatewayBaseUrl`/`inferenceGatewayApiKey`). Unprobeable apps are
  `unattributed` — never guessed.
- **Caps come only from refusal text** (`Budget has been exceeded! Key=… Current
  cost: X, Max budget: Y`, matched as text, not status code), newest per key wins;
  `cost-tracker cap --record "<pasted refusal>"` records one you saw. A key with
  spend but no refusal of its own shows, marked `≈`, the newest refusal's cap among
  keys on the **same login route** (the gateway host its probe paired it with,
  recorded per key in `keys.json`); a key on another route, or with no known route,
  inherits nothing. No cap value is built in. No refusal anywhere → spend with no
  denominator, never an invented one.
- **Per-key figures are a floor** (0.26.0): `report` and `keys` print each key's
  spend from THIS machine's ledger on the gateway axis (list × markup), which cannot
  see other clients on the same key (Codex, another machine). When a key was refused
  today, the gateway's own `Current cost` is printed beside it and is the cap verdict.
  A gap between the two is missing data, never a sign of a shared budget (the old
  "keys appear to share one budget" flag is gone).
- **The status line shows the current key by default** (`COST_TRACKER_STATUSLINE_KEYS=all` for every key used today; when the current key cannot be resolved it says `key unknown` and lists every key's figure with no cap and no `CAP REACHED`). A prefix shared by all key labels is shortened to `key` there (`Org-Code4` / `Org-Code-M4m` → `key4` / `key-M4m`); a key at $0.00 is left out unless it is the current one.
- **Labels are display sugar**, resolved in order: the gateway CLI's native key store
  (`<gateway-cli> keys list` / read-only `ai_keys` last-4), the refusal's `Key=` label, an
  optional `key-labels.json` in the config dir; no label → the bare hint.
- The legacy `team-shared` scope is retired by a visible migration (the
  `budget-scopes.json` rewrite is on disk, logged in `migrations.log`).

- **Hindsight re-attribution (0.24.0)**: `cost-tracker keys --reconstruct --since
  YYYY-MM-DD [--until YYYY-MM-DD]` re-attributes past days from the gateway's own
  refusals (a refusal at/over the cap closes that key for the UTC day, allowing a 5%
  in-flight overshoot of its own cap; a refusal anchors the session window that led to
  it; a resume with no evidence takes the single open key a concurrent session was
  billing, else stays unattributed; over-cap is reported as a violation, never
  clamped). It is a DRY RUN printing before → after; `--write` stores the result in
  `key-corrections.json` (backed up first), which every report applies on top of the
  raw history as `≈ inferred`. The history log itself is never edited.

Known limitations: two keys with the same last-4 merge (documented); days before
per-key tagging carry no `k=` tags, so their split is only what `--reconstruct` can
infer from refusals.

## Commands

| Command | Does |
|---|---|
| `cost-tracker report [--today\|--week\|--month\|--since D] [--json] [--full-ids]` | per-session breakdown for a period |
| `cost-tracker report --breakdown` | the same period as labelled percentage bars: spend by category, and savings on the free lanes (one row per free-lane session) |
| `cost-tracker report --days N [--breakdown]` | the last N UTC days ending today, with a per-day trend (bars scaled to the cap, not the busiest day) |
| `cost-tracker range --days {7,30} [--json] [--fast] [--refresh]` | spend per UTC day over the last 7 or 30 days: the gateway's kept per-key record where one exists (a floor), else ledger + estimate × fee. `--fast` answers from `range-cache-v1.json` and starts one background rebuild when the slot is missing or stale (TTL 15 / 60 min); `--refresh` rebuilds the slot |
| `cost-tracker menu` | the interactive selector for the routine subcommands (report, cap, connection, fee, calibrate, doctor) |

### Interactive menu

A bare `cost-tracker` on an interactive terminal opens the menu — a numbered selector for
the six routine subcommands. It ECHOES every command it runs as a pasteable
`$ cost-tracker …` line, so using the menu teaches the real CLI; it never touches the
ledger except through those ordinary commands. It only opens when both stdin and stdout
are a terminal — piped, scripted and hook invocations behave exactly as before — and
`COST_TRACKER_NO_MENU=1` (or `true`/`yes`) forces the plain CLI everywhere.

## Writing a release entry

`bin/changelog-prepend.py` adds a release section to `CHANGELOG.md`. It finds the current top
heading **itself**, so the previous version never has to be named by hand:

    sh bin/ct-door bin/changelog-prepend.py 0.19.0 "A release" --body notes.md

It refuses a duplicate version, keeps an `## [Unreleased]` block above the new dated release,
normalises a `v`-prefixed tag, preserves the file's mode, and `--check` gates a release.
`--help` writes nothing.
| `cost-tracker report --phantom-basis opus\|sonnet` | which price the savings axis is quoted at (default `sonnet`, 0.38.0; `opus` is the recorded figure). Also `COST_TRACKER_PHANTOM_BASIS` / config `phantom.basis`. The assumed-caching step is separate: `COST_TRACKER_PHANTOM_CACHE=off\|<0..1>` / config `phantom.cache` (default 0.095) — see *The phantom's price* below |
| `cost-tracker statusline` | `today: cloud $30.12/$40 · local saved $4.80` |
| `cost-tracker doctor` | quarantined records grouped by (reason, session) + resolved config |
| `cost-tracker connection [--map-host HOST PROVIDER] [--json]` | how this session connects, and which limit, fee and gap apply |
| `cost-tracker cap [--learn] [--set USD] [--record TEXT]` | per-key daily caps and the refusals they were read from; `--record` parses a pasted `Key=…` refusal (newest per key wins) |
| `cost-tracker keys [--json] [--reconstruct --since D [--until D] [--write]]` | per-key registry, today's spend per key, caps, labels, and the pooled-budget flag — hints only; `--reconstruct` re-attributes past days from refusals (dry run unless `--write`) |
| `cost-tracker fee [--set F] [--clear] [--json]` | the gateway's published fee, its source, and why a direct account has none |
| `cost-tracker calibrate [--json] [--tolerance USD] [--since-days N] [--learn-gap]` | our daily total (list × fee) vs the gateway's own figure; **exits 1 on a measured undercount** |
| `cost-tracker calibrate --phantom-cache [--json] [--phantom-days N] [--learn-phantom-cache]` | the caching share measured from this machine's paid sessions vs the one in use; `--learn-phantom-cache` stores it (0.39.0) |
| `cost-tracker markup [--set F] [--clear] [--json]` | pre-0.12 name: fee and measured gap together |
| `cost-tracker prices [--refresh] [--json]` | which price table applies (official Anthropic, or the gateway's own), the derived markup, custom rows, and every model's billed rate |

Periods longer than today read the append-only history log, grouped by
`(session_id, utc_date)` with the last row per group winning — the per-session
ledger file is overwritten on every render, so it can only ever answer "today".

## Calibration — the only external check

This number has been wrong in both directions, and every wrong version agreed with
itself. So `calibrate` compares it against a figure this tool did not compute: when the
gateway refuses a request it states `Current cost`, the cumulative **for the key** in the
current budget window — which is exactly the `today` axis. Those turns are already in the
transcripts.

Because a refusal blocks the key for the rest of the window, that figure is very nearly
the day's *final* total: on a day the cap was hit, the ledger should read close to the cap.
The gap is therefore the error itself, not a bound on it.

Three verdicts, and the third one matters:

- `ok` — our total is at or above the gateway's.
- `undercount` — our total is below it, i.e. the display promised headroom into a hard stop.
- `no-data` — the day has a reference but no basis on our side (it predates the history
  log). Reported as its own verdict rather than as a maximal undercount, which would have
  inflated the headline from $290 to $701 and aimed the investigation at an attribution
  bug that cannot exist where there is nothing to attribute.

Two traps it has to handle to avoid inventing findings: repeated refusals within a day are
one measurement, not fourteen; and a refusal just after 00:00 UTC restates *yesterday's*
cumulative, because the window resets before the reset propagates.

## What it reads (and never writes)

```
~/.claude/cost-ledger/<session_id>    "<utc_date> <cum> [<baseline>] [<local_phantom> [<phantom_baseline>]]"
~/.claude/cost-ledger-history.log     "<iso_ts> <sid> <utc_date> <cum> <baseline> [<raw>]"
~/.claude/cost-ledger-transitions.log "<iso_ts> <sid> <lane-change> <k=v ...>"   (0.14.0)
```

On local records the phantom attributable to the day is `local_phantom − phantom_baseline`
(the anchor minus what it carried into the day), so a multi-day free session no longer
re-donates its earlier days to "today saved". The transitions log appends one line per
lane change — cloud→local, local→cloud, local→cloud-zero — never per render.

Capture belongs to `bin/cost-ledger-capture.sh`, the statusline wrapper. The flow is
one-way: status line → ledger → reports.

### The phantom's price (0.38.0)

The ledger's phantom (field 4, `local_phantom_usd`) is the client's own figure for a free
session: **what the same tokens would cost at uncached Opus 5.5 list price**. The free lane
reports no cache reads, so every turn's whole context counts as fresh input (measured
2026-12-15 over 90 December free sessions: the recorded figure is 1.03× a re-price from the
raw token counts, and 1 of the 90 reports any cache read; no message is counted twice). Real
agentic runs re-send a growing context and read it back from the cache at a twentieth of the
input price, so that figure overstates what the work would have cost by about ten times.

What is *shown* (status line, panel, `range`, `session-info`, `report`) is the stored figure
× the **phantom basis**: Sonnet 5.5 (×0.5, exact: its prices are half of Opus 5.5's) × an
caching share of **0.134** (0.39.0). That share is measured, not simulated: over 141 paid Claude
Opus 5.5 sessions from December 2026 that really cached, the actual cost was 0.134 of the
same tokens at uncached list price, weighted by cost (median 0.125, p10 0.094, p90 0.195). 0.38.0
used 0.095, the share an ideally caching run would reach; real sessions pay for cache writes and
cache misses, and 126 of the 141 sat above it, so 0.095 undercounted by about 29%. It is a flat
factor, so a single session can sit about a third off it. Nothing in the ledger is rewritten; `report` still prints the recorded figure ("recorded on the Opus 5.5
basis: $X"), and the pane adds a dim line with the uncached list figure.

To see the recorded figure everywhere: `COST_TRACKER_PHANTOM_BASIS=opus
COST_TRACKER_PHANTOM_CACHE=off` (or `phantom.basis` / `phantom.cache` in the config). A set but
invalid value (a basis other than `sonnet`, `opus` or a number above 0; a cache share outside
`assumed`, `off` or (0, 1]) stops every command with exit 2 and a line naming the env var or
config key (0.38.2). Only the status line keeps drawing, at the default basis, with the same line
on stderr.

**Measure it on your own machine (0.39.0).** `cost-tracker calibrate --phantom-cache [--json]
[--phantom-days N]` prices this machine's own paid Claude sessions from the last N days (default
30) with and without their cache, and shows the measured share next to the one in use and where
that comes from (env, config, measured, built-in). A session counts when it has at least 20
messages and read at least half its input from cache; `--learn-phantom-cache` stores the result
as `phantom.cache_measured` in the config, and it then replaces the built-in 0.134. It needs at
least 20 such sessions and records nothing below that. An explicit `phantom.cache` or
`COST_TRACKER_PHANTOM_CACHE` still wins over the measured share.

## Honesty rules it enforces

- **Quarantine, don't clamp.** A structurally invalid record counts as $0, is never
  treated as a session, and is listed with a reason. Clamping a bad number to zero
  hides a capture bug behind a plausible figure — measurably: a cumulative below its
  carried-in baseline is a RESUMED session whose counter restarted at 0, and clamping
  that negative delta reported $16.07 of real spend as $0.00. Such a day is anchored
  at the reset instead and its figure is marked `*` and named a floor, because spend
  earlier the same day is not in the ledger.
- **The cap is learned from the gateway's own refusal.** `/key/info` returns 403 for a
  virtual key scoped to `llm_api_routes`, so the cap cannot be asked for — but it is
  stated outright whenever the gateway refuses (`… Current cost: 40.11, Max budget:
  40.0`), and that turn is persisted in the transcript. cost-tracker reads the newest
  refusal once, caches it in `~/.claude/cost-tracker/cap.json` with its provenance, and
  re-reads it on `cap --learn`. Only the per-**key** scope is used: the same message
  shape also carries the shared **team** cap, 35x larger. Prose quoting the message is
  rejected — the learner keys on `isApiErrorMessage`, not on the text. With no learned
  and no configured cap, spend prints without a denominator; nothing is invented.
- **Not measured ≠ zero.** An absent or unrecognised savings ledger reports as
  unmeasured, never as `$0.00`.
- **Local traffic never enters cloud spend.** The gate is the endpoint, not an env
  flag — that flag leaks into a later cloud session and once booked real gateway
  spend as $0.

## Requirements and floor

Base floor = an untouched Mac: `/bin/sh`, `/bin/bash` 3.2, **no** Command Line Tools
(`/usr/bin/python3` is then only Apple's installer shim), no Homebrew. Every entry point is a
*door* routed through `bin/ct-door` (vendored `lib/door/`, drift-gated by `door-kit check`):

| door | base-floor verdict | root-free route |
|---|---|---|
| `cost-tracker` CLI (`bin/cost-tracker` sh wrapper → `bin/cost-tracker.py`) | REASON | CLT (`xcode-select --install`), or on a TTY one confirmed private uv-fetched Python (~20 MB) |
| SessionEnd hook (`hooks/session-end-reconcile.py` via `ct-door --hook`) | WORKS (one reason on stdout, exit 0) | same |
| statusLine wrapper `bin/cost-ledger-capture.sh` (own `ct-python.sh` resolver) | WORKS | CLT or uv-fetched Python |
| `bin/ct-door bin/changelog-prepend.py` (release helper) | REASON | same |
| cost panel module `hooks/cost-panel-register.tsx` | engine-loaded only; needs node, which engines that seat panes bundle | — |

Full compatibility at the floor: **partial** — every door works or prints one reason naming the
root-free route; a non-interactive door (hook/statusline) never downloads anything.
`tests/test_doors.sh` asserts WORKS/REASON for every door at the base floor
(`floor-sandbox.sh macos --probe`). Floors declared in `rtc-ship.json`: `python_floor` 3.9,
`shell_floor` 3.2 (door tests as the floor test command).

## Install

`get-haiggoh apply` (0.8.0 or later) also puts `cost-tracker` on your own shell `PATH`, through the
`shortcuts` file at this plugin's root.

`install.sh` is the alternative: it links `~/.local/bin/cost-tracker` to a checkout, and treats a
get-haiggoh shim at that path as a foreign file (it backs it up, then replaces it). Pick one
mechanism per machine.

```sh
/plugin install cost-tracker            # from the marketplace
bash install.sh --dry-run   # show what is wrong and what would change
bash install.sh             # wire the statusLine + put cost-tracker on PATH (backups first)
bash install.sh --help
```

`install.sh` is also the **repair** command: after `<gateway-cli> agent --setup` or anything else
rewrites your status line, re-run it. See [docs/RECOVERY.md](docs/RECOVERY.md).
The statusLine step on its own is `install/wire-statusline.sh` (same flags).

A session may have only one status line, so this plugin never claims it: it ships
the wrapper pattern and the machine wires it in. Wiring points `settings.json`
`statusLine.command` at `~/.claude/scripts/cost-ledger-capture.sh` — a **versionless
path** — and turns the `~/.claude/scripts` helpers into **shims**: small generated
files that resolve which plugin copy to run on every invocation. So a plugin update
takes effect with no re-wiring, and a branch switch in a workspace checkout changes
nothing live. Re-run it whenever another tool rewrites the status line: it detects a
bypassed or foreign target.

**Developer mode** is the override, and it is visible and reversible: set
`COST_TRACKER_PLUGIN` to a checkout and every shim (and the statusline) runs that
copy instead. It must contain `.claude-plugin/plugin.json`; a typo fails loudly
rather than silently resolving somewhere else. `CLAUDE_PLUGINS_DIR` moves the whole
lookup tree (registry, cache) and exists mainly for tests.

Ask any shim where it resolved: `~/.claude/scripts/budget-tally.py --which`.

Set `COST_TRACKER_CAP_USD=40` (or `BUDGET_TALLY_CAP_USD`) for a cap.

## Tests

```sh
pytest tests/                            # 91 tests, incl. a 33-case fixture matrix
bash tests/test_budget_ledger.sh         # 23 tests for the capture chain
bash tests/test_statusline_render.sh     # 34 tests for the renderer contract
bash tests/test_wire_statusline.sh       # 44 tests for wiring, backup, rollback
bash tests/test_install.sh               # 21 tests incl. the gateway-CLI-overwrite replay
bash tests/test_version_consistency.sh   # manifest / changelog / roadmap agree
# pytest covers three suites: 55 reporting + 12 cap-learning + 24 calibration
```

The pytest suite is mutation-tested. Reporting: seven planted defects (lifetime-as-daily,
clamped baseline, local counted as cloud, summed history rows, invented cap, zeroed
savings, ignored period window). Calibration: ten more (summing refusals instead of taking
the day's max, min for max, dropping either half of the post-midnight staleness rule,
dropping the `Key=`-scope filter so the 1400 team cap leaks in, treating an overshoot as an
undercount, ignoring the coverage window, charging a session's lifetime to one day,
counting local spend as cloud, and exiting 0 on a measured undercount). Markup: seven more
(a non-identity default, dropping the CV scatter gate, dropping the minimum-days gate,
scaling our total instead of the denominator, a corrupt factor falling back to something
other than identity, and — in `budget-tally` — reading the raw cap instead of the effective
one or ignoring a recorded markup). All caught.

## How it decides your limits (0.12.0)

The limit that applies depends on how the paid session reaches Claude, so cost-tracker works
that out first (`cost-tracker connection`). It follows Claude Code's documented credential
order ([authentication](https://code.claude.com/docs/en/authentication)), reads only the
environment and the statusline payload, and never starts a process or touches the network.

| Connection | Detected by | Limit | Fee |
|---|---|---|---|
| Claude subscription (Pro / Max / Team / Enterprise) | `rate_limits.five_hour` / `seven_day` in the statusline payload | rolling 5-hour + weekly windows, in **percent**; the dollar figure is an API-equivalent estimate that "isn't relevant for billing" ([costs](https://code.claude.com/docs/en/costs)) | none |
| Claude Console API key | `ANTHROPIC_API_KEY` / `ANTHROPIC_AUTH_TOKEN`, no custom endpoint | a **monthly** tier spend cap (Start $500, Build $1,000, Scale $200,000), no daily one ([rate limits](https://platform.claude.com/docs/en/api/rate-limits)) | none |
| Bedrock / Agent Platform / Foundry | `CLAUDE_CODE_USE_BEDROCK` / `_VERTEX` / `_FOUNDRY` | in your cloud console; none knowable here | none |
| Claude apps gateway | `rate_limits.spend_limit` in the payload | its `limit_usd` per `period` | none |
| Reselling LLM gateway | `ANTHROPIC_BASE_URL` on a non-Anthropic host | its own cap, learned from its refusal message (daily per key for llmgateway.io) | its **own price table** when it publishes one (LiteLLM `/model/info`), else its published fee, if the provider is known |
| Local / free lane | a localhost `ANTHROPIC_BASE_URL` | none (free) | none |

Before 0.12.0 every user was measured against a hard-coded `$40/day`. That is one gateway
key's cap, and nobody else has it.

## Prices: official by default, the gateway's own table when it has one

- **Official prices** ship in [`config/anthropic-prices.json`](config/anthropic-prices.json),
  copied from Anthropic's [pricing page](https://platform.claude.com/docs/en/about-claude/pricing)
  with the date they were verified. Direct Anthropic users (subscription, Console key) are
  priced from it as-is. When Anthropic changes a price or ships a model, this one file changes.
- **A gateway's own table.** On a non-Anthropic, non-local `ANTHROPIC_BASE_URL`, cost-tracker
  asks the endpoint once a day, in the background, for `GET <base>/model/info` (LiteLLM's
  price route, sent with the session's own credential via stdin, never on a command line). If
  it answers with a price table, that table is the bill:
  1. a model the table lists is priced **exactly as listed**;
  2. a model it does not list (say, a release the gateway has not added yet) is priced at
     official × the table's **derived markup**: the median gateway/official ratio across
     every model both list;
  3. a gateway that cannot be reached keeps its last table.

  Rows more than 2% off that median are reported as **custom** (`cost-tracker prices`), so an
  exception is visible, not averaged away. Detection is by behaviour, not by hostname, so no
  private hostname is ever shipped. `COST_TRACKER_PROXY_PRICES_URL` points it at another
  route, or `off` stops the probe.

  Why: one LiteLLM gateway billed exactly official × 1.10 on every token type. That is
  Anthropic's documented 10% premium for regional cloud endpoints. Until 0.15.0 that factor
  was read as a reseller's 5% fee times an unexplained ×1.047 "gap".

## Fee vs gap: two numbers, kept apart

With a gateway price table, the fee is the table's markup and the gap is **superseded**: it
is shown, not applied. Without one, the rules below still hold.

A reselling gateway can bill more than list price for the same tokens. cost-tracker keeps
the two reasons for that apart:

- **Fee**: the gateway's published, deterministic charge, cited in
  [`config/providers.json`](config/providers.json) (llmgateway.io: list rates + 5%, from
  its [pricing page](https://llmgateway.io/pricing)). It applies **only** to sessions routed
  through that provider. Billed figures are `list × fee`. A private gateway hostname is
  mapped to a provider **locally**, so it is never shipped:
  `cost-tracker connection --map-host gateway.example.corp llmgateway.io`. `fee --set` records
  one by hand.
- **Gap**: whatever the gateway charges beyond `list × fee`. `calibrate` measures it from the
  gateway's own `Current cost` at refusals, and `--learn-gap` records it once at least 5
  days are on record with per-day ratios steady enough (CV ≤ 0.25). Its cause is unknown by
  definition, so it is **never folded into the fee**. Warnings *project* with it so they fire
  before the refusal does, always labelled `incl. measured gap ×1.047 (cause unknown)`.
  Set `COST_TRACKER_APPLY_GAP=0` to switch the projection off.

Why keep them apart: a single fitted "markup" of ×1.23 once looked like a steady gateway rate
for weeks. It was really unseen spend from other processes on the same key. A fitted constant
agrees with itself; only a separate, labelled unknown keeps the question open.

Claude Code's own `total_cost_usd` is **correct** at list price. Reconstructing a session
from its usage records reproduces it (median 1.0207 across 14 sessions). cost-tracker reads
that figure and never recomputes or rewrites it.

## Premature refusals (early budget kills, 0.27.0)

When several sessions share one key, the gateway can kill ONE of them early while the
others keep spending; the refusal's quoted `Current cost` can overstate real spend under
concurrency. cost-tracker classifies a refusal as **premature** when later the same UTC
day any session shows further spend on the same key hint. A premature refusal renders as
`early refusal — key still in use by <n> session(s)` — never as walled / `CAP REACHED` —
and is excluded from `gateway_totals` / `calibrate` (a day with only premature refusals has
no $40 reference), and `keys --reconstruct` no longer closes the key on it. When ≥ 2
sessions bill the same key within the margin of the cap, the statusline warns that one
may be stopped early and moving one to another key would avoid that. Inferred/outside
spend never inflates the gateway-axis figure the cap is compared against.

## Environment

| Variable | Default |
|---|---|
| `COST_TRACKER_LEDGER_DIR` | `~/.claude/cost-ledger` |
| `COST_TRACKER_HISTORY` | `~/.claude/cost-ledger-history.log` |
| `COST_TRACKER_CAP_USD` | unset (falls back to `BUDGET_TALLY_CAP_USD`, then a gateway's learned cap) |
| `COST_TRACKER_CONFIG_DIR` | `~/.claude/cost-tracker` — learned cap, fee, gap and host map |
| `COST_TRACKER_FEE` | unset — a gateway fee override (`COST_TRACKER_MARKUP` is the pre-0.12 alias); `1` disables it |
| `COST_TRACKER_APPLY_GAP` | `1` — set `0` so warnings stop projecting the measured gap |
| `COST_TRACKER_PROVIDERS` | the shipped `config/providers.json` — provider fee registry |
| `COST_TRACKER_OFFICIAL_PRICES` | the shipped `config/anthropic-prices.json` — official Anthropic prices |
| `COST_TRACKER_PROXY_PRICES_URL` | `<ANTHROPIC_BASE_URL>/model/info` — a gateway's price table; `off` disables the probe |
| `COST_TRACKER_PROJECTS_DIR` | `~/.claude/projects` — transcripts the learner reads |
| `COST_TRACKER_TODAY` | today, UTC — override for tests |
| `COST_TRACKER_SAVINGS_CMD` | auto-discovered `local-agents` savings ledger |
| `COST_TRACKER_STATUSLINE` | `1` — set `0` to keep the `today:` segment out of the status line |
| `COST_TRACKER_STATUSLINE_KEYS` | `current` — per-key segment shows only the key this session pays with; `all` lists every key used today (`cost-tracker keys` shows them on demand). Any other value renders a visible warning |
| `COST_TRACKER_CODEX_HOME` | `~/.codex` — Codex home probed for the per-app key |
| `COST_TRACKER_JOYIA_HOME` | `~/.<gateway>` — gateway key store read (last-4 only) for labels |
| `COST_TRACKER_KEY_CORRECTIONS` | `<config dir>/key-corrections.json` — the hindsight per-key overlay; set but missing → every command except `statusline` exits 2 |
| `COST_TRACKER_DESKTOP_CONFIG_LIBRARY` | `~/Library/Application Support/Claude-3p/configLibrary` — Desktop 3P probe |
| `COST_TRACKER_PYTHON` | unset — explicit Python for cost-tracker code (must be executable and >= 3.9, else the statusline segment aborts with a visible notice naming the variable); otherwise the first of Homebrew `python3`, `python3.15`…`python3.9`, `python3` on PATH that reports >= 3.9 |
| `COST_TRACKER_EARLY_KILL_MARGIN_USD` | `3.0` — margin for the "several sessions near the cap" early-kill warning, until ≥ 3 real margins are recorded in `premature_margins`; invalid → abort loudly |

Third-party code: `bin/_vendor/tomli/` is tomli 2.5.0 (MIT — see its `LICENSE` and `PIN`,
sha256-verified against PyPI before unpacking), used only when the running Python < 3.11
lacks stdlib `tomllib`.

MIT.
