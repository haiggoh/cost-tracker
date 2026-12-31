# Changelog

## [0.41.1] — 2026-12-31 — Cost panel in Codex built-in browser

### Added

- A `cost-panel` skill opens Cost Tracker in Codex desktop’s built-in browser panel. Today, 7-day and 30-day views reuse the existing CLI and pure view functions, with no new MCP server, ledger or pricing rules.
- The on-demand helper binds loopback with a token-scoped URL, rejects cross-site requests, refreshes while visible and stops after 120 seconds idle. Cached billing and range timestamps remain visible; Codex session-key attribution is explicitly unknown.

### Fixed

- Opening the HTML design file directly now gives live-panel launch guidance instead of trying to fetch a nonexistent file endpoint. The skill verifies the selected browser tab’s localhost URL and actual rendered data.
- Overlapping requests for different periods return the requested window; hidden-tab controls cannot relabel stale rows.
- The release gate runs the browser adapter regression suite alongside the shared view tests. Source and generated portable bundles include the same helper, HTML and skill.

### Compatibility

- Claude’s existing `/cost-panel` mod, hook registration and shared view contract are unchanged. The Codex browser adapter is an additional renderer over the same backend.

## [0.41.0] — 2026-12-28 — A local proxy to a paid gateway is read from its descriptor

### Fixed — a session through a local proxy to a paid gateway is no longer read as a free lane

A session whose `ANTHROPIC_BASE_URL` is a loopback **proxy** that forwards paid traffic (a broker)
looked like a local or free-API lane everywhere:

- the ledger booked its turns at **$0** (`cost-ledger-capture.sh` zeroed every loopback URL);
- `budget-tally` said "free lane — this session costs $0";
- the panel said **key unknown**, because a loopback host is never a known gateway.

Such a proxy can now publish `${XDG_STATE_HOME:-~/.local/state}/llm-proxies/<port>.json`
(schema 1: port, pid, start time, upstream base URL, credential kind, free model names; never a
key value). The new `bin/local_proxy.py` reads it only while the process that wrote it is still
running with the same start time (a dead, reused or zombie pid does not count), and only for an
http(s) upstream that is not itself loopback.

Every loopback decision now goes through it: the ledger capture (real cost; no Python start on a
plain free lane), key identity (the credential profile's key, never the proxy's own token; the
profile name is checked before it reaches a path), the connection resolver (kind, host, fee and
cap follow the upstream gateway), `budget-tally`'s free-session check, and the panel's session
kind. **Without a descriptor nothing changes.** A set-but-invalid `COST_TRACKER_PROXY_DIR` is
named on stderr and reads the same way at every site. `local_proxy.py <base_url>` prints the live
descriptor for a URL (`--help` for details). The portable package ships the reader, and a new
test catches any sibling a script loads by file name that the package lacks.

## [0.40.1] — 2026-12-24 — phantom counter-restart no longer books phantom as cloud spend

### Fixed — a local counter restart no longer books phantom as cloud spend

- When a session goes **cloud → local → cloud** and the local counter **restarts**
  (phantom < frozen_cloud AND cost < frozen_cloud), the old baseline formula
  (`phantom - frozen_cloud + old_base`) goes negative, clamps to 0, and books the
  entire phantom — free compute valued at cloud prices — as real gateway spend.
- The local→cloud guard now detects the counter restart (phantom < frozen_cloud AND
  cost < frozen_cloud) and sets baseline = **phantom** (the local-only cumulative),
  giving `day_usd = cost - phantom` = new cloud spend only — both the prior cloud
  stretch and the phantom are correctly excluded.
- Field 6 = **frozen_cloud** (the cloud cumulative frozen at cloud→local) is now
  written on local render ledger lines — the "6th anchored field" for single-read
  recovery of the frozen cloud cumulative on cloud resume. `cost-tracker.py` accepts
  6-field records (was 5).
- Two new tests (A12b counter-restarted) verified **RED** without the fix and **GREEN**
  with it (mutation-checked: reverting the counter-restarted condition makes both
  tests fail). Fixture matrix updated: too-many-fields now tests 7 fields (6 are
  legal with option B).

## [0.40.0] — 2026-12-22 — SessionStart tally: a persistent scan cache reads only what changed (median 33.8 s -> 1.96 s under load)

### Changed — the SessionStart tally reads only what changed since the last run

- Perf (SessionStart and Stop hooks): a cProfile under load 20+ showed the hook's time went to
  SYSCALLS, not parsing — 3,114 directory listings 62 s (~20 ms each), 1,257 file opens 32 s,
  every `json.loads` together ~4 s, while one `stat` of all 1,493 transcript directories took
  0.01 s. The hook now keeps a persistent scan cache (`<config dir>/budget-tally-scan-cache.json`):
  - each directory's listing, re-listed only when its mtime changes (an entry added, removed or
    renamed). Both walks share it — the rewind-dedupe probe no longer walks the tree a second
    time — and the Cowork tree, still glob-listed outside the hook, goes through it too;
  - per transcript, everything the tally derives (usage rows, auto-mode classifier counts, the
    surface, the first prompt, the continued-in marker) up to a byte offset, keyed by inode, size
    and mtime. An unchanged file is never opened; a grown one is read from its offset in ONE pass
    instead of four; if the 64 bytes before the offset changed (rewritten, not appended) or the
    file shrank, it is re-read whole. The rewind probe's `grep -l` is not spawned on hook runs.
  - Classifier counts are stored per model and price-filtered at read time, so a later price
    sync is never baked into cached data. Any edit to the script (an upgrade) drops the cache.
- `key_identity`: the live-process registry (`~/.claude/sessions/*.json`) was read three times
  per tally (8.5 s under load); each file is now re-read only when its size or mtime changes.
- `read_reconstructed_today` skips files last written before UTC midnight (the ledger reader's
  floor), and the cache is written with the C JSON encoder.
- Measured on this machine, interleaved, N=6 per arm, load 19–39: 0.39.8 median 33.8 s
  (15.3–78.2); 0.40.0 warm median 1.96 s (1.13–10.2); the first (cold) run 20.5 s. Same line.
- `BUDGET_TALLY_SCAN_CACHE=<path>|off` moves or disables it (a path in a missing directory is
  an error). Only the hook entry points use it: library callers and the test suite take the
  plain reads, which `tests/test_budget_tally_scan_cache.py` holds the cached figures equal to
  (cold, appends, a completed partial line, an in-place rewrite, a truncation, the CLI run);
  four mutants (no rewrite check, listing ignores mtime, offset mis-advanced, registry ignores
  stat) each turn it red.
## [0.39.8] — 2026-12-22 — the statusline brand comes from the credential agent, not from this repo

### Changed — the cloud banner's brand word is read, not hardcoded

- The statusline's cloud banner no longer hardcodes the JoyIA mark. It reads the brand word
  from the credential agent's own installed statusline — `COST_TRACKER_BRAND_FROM`, default
  `~/.claude/joyia-statusline.sh`, the artifact `joyia agent --setup` writes — and renders
  nothing when that file is absent or its `BRAND=` line is unparseable. On an install whose
  agent carries a different name, that name flows through instead: the brand is the setup's,
  never this repo's.
- The banner's look on a joyia install is unchanged (the stylized mark still comes from
  joyia's own file), and a missing agent degrades to the plain model line rather than a
  broken render.

### Removed — the last informational gateway-brand mentions in the public repo

- The `budget-tally` docstring, a `cost-ledger-capture.sh` comment, and the README's
  `--map-host` example no longer name the private gateway host. The two functional host
  matchers (`"llmgw" in url` and the statusline's `*llmgw*)` case) stay: removing them would
  break the gateway classification they exist for. Key-label mentions in older CHANGELOG
  entries remain in the tagged releases; scrubbing those is a history rewrite, which is a
  separate decision (`cost-tracker-public-repo`).

## [0.39.7] — 2026-12-22 — transcript listing: one scandir pass by default (glob is opt-in via --glob-paths); 1.9x fewer directory reads

- Perf (SessionStart hook): `transcript_paths()` listed `~/.claude/projects` with `glob(**/*.jsonl,
  recursive=True)`, which scans directories more than once. A cProfile of the hook's slow mode (about 19 s,
  seen in 2 of 8 runs, when the filesystem's directory metadata is cold) put 10.5 s of it in that listing.
  The default is now ONE `os.scandir` pass per directory (`_walk_jsonl`). On the real tree it returns the
  identical set of 1,227 files (no path in either direction) with 1,602 scandir calls instead of 3,071
  (1.9x fewer). Semantics are pinned to `glob.glob` as the oracle: dot-directories and dot-files are
  skipped, symlinked directories are followed, a symlink cycle is not.
- The recursive glob stays as an opt-in alternative: `budget-tally.py --glob-paths`,
  `transcript_paths(mode="glob")`, or `BUDGET_TALLY_TRANSCRIPT_WALK=glob`. An invalid env value raises,
  naming the variable; the two modes have separate per-process memos.
- Measured, and NOT measured: in a warm interleaved A/B (8 runs each) the two modes are the same speed
  (median 4.4 s vs 4.5 s), so no warm-cache gain is claimed. The cold-cache saving is inferred, not
  observed: roughly half of the 10.5 s, which would leave the slow mode near 14 s, still over the hook's
  10 s cap. This release halves the directory reads; it does not by itself make the hook fit the cap.
- Cowork trees are still listed with glob in both modes (their two-`**` pattern is not worth re-implementing
  and that root is absent on most machines).
- Tests (9, `tests/test_budget_tally_transcript_walk.py`): exact set equality with glob on a tree with
  dot-dirs, dot-files, a symlinked directory and `audit.jsonl`; the default never globs the projects tree
  and the opt-in does; the walk scans each directory at most once while glob scans more; separate memos;
  env selection and loud failure; a symlink cycle terminates and lists the file once; a missing tree is
  empty; and the `--glob-paths` flag, run through the real CLI path, actually switches the listing. Eight
  guard mutants were each planted alone and went RED.

## [0.39.6] — 2026-12-22 — the continued-in grep probe no longer loses a transcript path holding U+2028/NEL; its chunking, rc and timeout contract is pinned

- Fixed (found by an out-of-family retro-QC of 0.39.4): the grep probe that finds `continued-in`
  transcripts parsed grep's stdout with `str.splitlines()`, which also splits on U+2028, U+2029, U+0085
  and VT/FF/RS. A transcript path holding one of those characters came back in pieces, the pair was
  silently lost, and the rewind dedupe then double-counted that session, where the old python walk
  found it. The output is now split on `\n` bytes only and decoded with `os.fsdecode`. Found by a
  failing test first (`[]` instead of the pair), the same bug class as the resume-interrupted 0.10.8
  `_last_uuid` fix.
- Tests (7 new): zero candidates never spawn grep; the exact argv (`grep -l -- continuedInSessionId`),
  `timeout=60` and captured output; the 401st candidate lands in the second 400-path chunk; a later
  chunk failing after an earlier one matched falls back to the FULL python walk, never to a partial
  answer; a grep timeout falls back to the python walk; a path with U+2028 survives; and a
  characterization pinning that a ledger file restored with a pre-midnight mtime is never read (the
  0.39.1/0.39.4 floor, by design). Nine guard mutants were each planted alone and went RED.
- Accepted, now documented in the code: grep matches bytes, so a UTF-16 transcript would be missed
  where the old `errors="ignore"` text read matched; Claude Code transcripts are UTF-8.
- One retro-QC hypothesis was a false alarm and is NOT a defect: "an empty candidate list makes grep
  read stdin" cannot happen, because the chunk loop is empty for zero paths.

## [0.39.5] — 2026-12-21 — malformed refusal times no longer crash premature detection

### Fixed — malformed refusal times no longer crash premature detection

- A refusal or ledger delta carrying a **non-string timestamp** (e.g. a `date` object from
  hand-edited config) crashed premature detection with a `TypeError`: `_norm_ts` passes
  non-str values through unchanged, and `is_premature` then subscripted (`ref_n[:10]`) and
  `_compute_premature_and_serving` compared (`d_n <= ref_n`) the result. Found by pyright
  triage of the recorded advisory findings, not by a user report.
- A non-string time now behaves like an unparseable string: **not premature** (the wall is
  assumed real, never hidden) and **not serving**. `test_refusals_on_survives_a_non_string_observed_at`
  watched red at each of the three guarded sites under isolated mutations.

### Changed — the parse paths pyright flagged are typed honestly

- Explicit `None` guards before `float()` where the `except (TypeError, ValueError)` already
  handled it (the malformed-cost sites in both refusal paths); the `_phantom_setting` ternary
  pyright could not narrow; tuple-guarded unreachable-`None` fallbacks in the phantom factor
  math (`parse(None)` always returns the default); the `spec_from_loader` `| None` guarded at
  all four one-line loader sites. Behavior-identical on every input (out-of-family review:
  Gemini 3.8 Flash — one test hole and one tuple-guard nit adopted before commit).
- pyright CLI on `bin/cost-tracker.py`: 72 → 59 errors; the named sites are clean. The
  remaining ~59 (budget-tally + render regions) stay tracked on the advisory waypoint.

Gates: 895 passed on Python 3.14 and 3.15 (`-rfEs`, no unexpected skips; load 15-24);
ruff 82 → 81, no new rules; portable/ regenerated.
## [0.39.4] — 2026-12-21 — the session-start hook prices only today's ledger records and greps the rewind scan

### Fixed — the SessionStart hook's ledger read opened every ledger file ever written

- `read_ledger_today` consumed only today's records but called the sibling's
  `_merged_records(fast=False)`, re-opening all 1524 ledger files plus the 2.4 MB
  history log on every session start. Profiled: `compute()` alone ran 22 s cold /
  11 s warm at load ~12 — over the hook's 10 s cap before any load multiplier, and
  the driver of the overnight >150 s wall at load ~25. It now calls `fast=True`
  (the 0.39.1 today-scoped guard built for exactly this shape — the statusline's
  identical bug measured 110.9 s of 121.9 s on 2026-12-16), and the ledger-file
  fallback gets the same mtime floor: a file last written before UTC midnight
  cannot hold a today row and is never opened.
- `_find_continued_in_pairs` python-read every candidate transcript to EOF hunting
  `continuedInSessionId` (5.7 s cold / 3.4 s warm — today's transcripts are the big
  ones). The probe is now one `grep -l` at C speed; only matching files are parsed,
  and the python walk remains as the fallback for a grep error (rc 2) or an
  unspawnable grep.
- Outputs are unchanged end-to-end (A/B vs 0.39.3 on live data: identical), the full
  suite passes (894), and both guards are mutation-checked RED.

## [0.39.3] — 2026-12-21 — the budget-tally reader prices the flat cache-write total even when the breakdown is all zero

### Fixed — a cache-write record shape that priced its writes at zero

- `cache_creation_input_tokens` is the 5m+1h SUM; the `cache_creation` breakdown merely
  splits it (measured on 296,917 real records: wherever a breakdown exists it sums to the
  flat total exactly, and `ephemeral_1h_input_tokens` never once exceeded zero here).
- The reader priced cache writes from the breakdown whenever that object was present, and
  fell back to the flat total only when it was ABSENT. An older/SDK shape — a breakdown
  that is all zero while the flat total is large (219 real records on this machine) —
  therefore priced its cache writes at ZERO. Dollar impact today is $0 (every triggering
  record is an unpriced `gpt-astra` row); the defect was latent, and this closes it before
  a priced model writes that shape.
- The reader now takes `w5 = max(flat_total − w1, breakdown_5m)` — the same expression
  `bin/cost-tracker.py` uses — so tokens are conserved on every shape and the
  absent-breakdown fallback is subsumed (w1 is 0 there). Reviewed out-of-family
  (Gemini 3.8 Flash): no defects; every pre-existing shape reproduces the old behavior.

## [0.39.2] — 2026-12-21 — startup latency: budget-tally prices today's records in one pass (230 tally passes -> 1)

- Perf (SessionStart hook): `_estimate_split` priced today's records once per desktop-app-start
  slice (230 `tally()` passes on one real day, each walking every cached row), part of why the
  hook was killed at its 10 s timeout and the spend line never reached the session. New
  `tally_sliced()` buckets all contiguous slices in ONE pass with `bisect_right` (a record exactly
  on a boundary belongs to the later slice; a zero-width slice stays empty), keeping `tally()`'s
  order and filters: the message id is claimed once, globally, before bucketing; local ids, other
  days and `skip_sids` are excluded the same way; `SEEN_MODELS` and unknown-model rules match.
  `_estimate_split` falls back to the per-window `tally()` unless its slices are contiguous
  (first start `-inf`, each end equal to the next start, ascending, last end `inf`).
- Equivalence: live A/B against the installed 0.39.1 gives the identical result sha with `tally()`
  calls 230 -> 0 (wall 0.87 s -> 0.46 s on a quiet machine). Output is unchanged.
- Tests: `tests/test_budget_tally_sliced.py` (6 tests): equality with the per-window path on a
  fixture with three boundaries, a duplicate message id across slices, an on-boundary record, a
  zero-width slice, a local id, a timestamp-less record and an other-day record; the contiguity
  fallback; `skip_sids`; the pass count. Each guard was mutation-checked RED one at a time, after an
  out-of-family review by a free model.

## [0.39.1] — 2026-12-18 — the fast-read today-only guard now lives inside _merged_records

### Fixed — the fast-read today-only guard now lives inside `_merged_records`

- `fast=True` used to mean "the caller only consumes today" — a precondition `collect()`
  enforced at its own call site. A direct `_merged_records(fast=True)` caller reading other
  days would bypass it and silently lose those rows: the mtime floor leaves pre-midnight
  ledger files unread while the result still claims every day.
- The guard moved inside the function: `fast=True` is today-scoped BY CONSTRUCTION (only
  the rows a floored ledger read can vouch for come back), and `fast=False` skips nothing.
  No current route changes — `collect()`'s guard stays, and the statusline estimate
  refresh is today-only.
- `test_fast_merged_records_scopes_result_to_today` pins the contract (red before the fix
  and under four mutations, green after); the quarantine payload stays diagnostic and
  unscoped on both paths by design, and is now pinned that way too.
- portable/ regenerated; 883 tests pass on Python 3.14 and 3.15.
## [0.39.0] — 2026-12-18 — the free-session savings use a measured caching share

### Changed — the caching share is 0.134, measured from real sessions

- **0.38.0 undercounted the savings by about 29%.** It priced free-session work at Sonnet 5.5
  with a caching share of 0.095. That is the share an IDEAL caching run would reach. Real paid
  sessions also pay for cache writes and cache misses. Over 141 paid Claude Opus 5.5 sessions from
  December 2026 that really cached, the actual cost was 0.134 of the uncached list price, weighted
  by cost (median 0.125, p10 0.094, p90 0.195); 126 of the 141 sat above 0.095.
- **The default factor is now 0.5 × 0.134 = 0.067** (was 0.0475). Every saved figure (status line,
  panel, `range`, `session-info`, `report`) is about 41% higher. The ledger is not rewritten, and
  `opus` + `off` still shows the recorded uncached figure.

### Added — measure the share on your own machine

- **`cost-tracker calibrate --phantom-cache [--json] [--phantom-days N]`** prices this machine's
  paid Claude sessions from the last N days (default 30) with and without their cache. It shows
  the measured share, the share in use and where that comes from (env, config, measured,
  built-in). A session counts when it has at least 20 messages and read at least half its input
  from cache; a free lane that reports a Claude model id reads almost nothing from cache and is
  left out.
- **`--learn-phantom-cache`** stores the result as `phantom.cache_measured` in the config, and it
  then replaces the built-in 0.134. It needs at least 20 sessions that count and records nothing
  below that (exit 0, with the reason). An explicit `phantom.cache` or
  `COST_TRACKER_PHANTOM_CACHE` still wins. A stored value that is unusable reads as absent: it
  never blocks a command, because the tool wrote it, not the user.

## [0.38.2] — 2026-12-17 — a mistyped phantom setting stops the command instead of doubling the figures

### Fixed — a mistyped phantom setting no longer changes the figures silently

- **A typo in the basis doubled every saved figure without a word.** In 0.38.0,
  `COST_TRACKER_PHANTOM_BASIS=sonet` (or `-1`, `0`, `inf`) fell back to the recorded Opus basis:
  factor 0.095 instead of the 0.0475 default, exit 0, nothing on stderr. Now a set but invalid
  basis or cache share (env var or config `phantom.basis` / `phantom.cache`) stops every command
  with exit 2 and a line naming the env var or the config key. This follows the rule the key
  corrections file already uses.
- **The status line keeps drawing**, because it must never break. It uses the DEFAULT basis
  (Sonnet 5.5, caching assumed), never Opus, and prints the same line on stderr.
- **`range` no longer hides the warning.** It used to compute the share in the detached rebuild
  child, whose stderr goes nowhere. `range` now refuses before it would start a rebuild.
- **`report --phantom-basis` is checked too.** The flag was applied after the check, so a typo
  there slipped past it. Its help now names the real default (`sonnet`).
- Values still accepted: `sonnet`, `opus`, a finite number above 0; `assumed`, `on`, `default`,
  `off` (or `none`, `uncached`, `no`) or a number in (0, 1]. Case and spaces do not matter. An empty
  value reads as unset.

## [0.38.1] — 2026-12-16 — the panel names its failures; the fast read stops re-reading the ledger

### Fixed — the message, the cause, and the guard

- **The panel says why a run failed, and names the command.** A failed or timed-out run
  used to render only "cost-tracker statusline failed — run it in a shell to see why".
  The panel now shows `exit N: <last stderr line>` (a traceback's last line is the
  exception) or the engine's own timeout text, then the exact command:
  `— run: cost-tracker statusline --fast --json`. A layout that is simply absent
  (sh: 127) no longer shadows the real reason. (1c783fb)
- **The 2026-12-16 outage root cause is fixed.** `statusline --fast --json` re-opened
  every per-session ledger file on every refresh — ~1,450 files × 50–70 ms per open,
  ~110 s against the engine's 30 s timeout, so the panel showed "statusline failed"
  under load (7-day views kept working: they read one cache). The fast read now opens
  only files written since UTC midnight — a per-session file is overwritten every
  render, so an older file cannot hold a today row. Live measured on the same
  ~1,450-file ledger: 0.61 s. Slow readers (range, doctor, calibrate) are unchanged.
  (494645d, 961a3c0)
- **The budget-ledger recurrence guard (B5) can fail again.** Since cf649f2 it passed
  vacuously twice over — `TMP` was set but never exported (the guard's Python hit a
  KeyError and the assertion read empty output as "none"), and the sandbox transcripts
  that commit's message describes were never written. A planted unpriceable model id
  now turns the guard red. (6e09572)
## [0.38.0] — 2026-12-15 — what free work saved is priced at Sonnet 5.5 with caching assumed

### Changed — the phantom's price is Sonnet 5.5 with caching assumed, not uncached Opus 5.5 list

The ledger's phantom (field 4) is what a free lane's tokens would cost at **uncached Opus 5.5
list price** — but the free lane reports no cache reads, so every turn's whole context counts as
fresh input. Audit evidence (2026-12-15, over 90 December free sessions): the recorded figure
matches a re-price from raw token counts (median 1.03×; 834 records for 382 message ids, so no
message is counted twice), and only 1 of the 90 reports any cache read. A real caching run pays
full price only for what each turn ADDS to the context and reads the rest back at 0.05×; the
measured cached/uncached ratio has median **0.095** (middle half 0.08–0.12).

What is **shown** everywhere (status line, panel, `range`, `session-info`, `report`) is now
stored × **phantom basis** = Sonnet 5.5 (×0.5, exact — its prices are half of Opus 5.5's) × caching
share **0.095**, i.e. ×0.0475 by default:

- `statusline --fast --json` exports `phantom_factor`, `phantom_basis` and the basis fields
  `local_saved_basis_usd` / `local_phantom_basis_usd` beside the stored ones; the renderer scales
  the session figure by the factor and today = the two basis fields summed. A CLI too old to
  export the factor gets the stored fields ×1, so a half-updated install keeps working.
- `session-info` reports `session_saved_usd` scaled once (the transcript's own `session_usd` is
  never rescaled; a $0 cost stays a measured 0.0, a missing cost stays null); `range` days carry
  the scaled `phantom_usd`.
- The panel's free pane leads with the basis figure and adds a dim caption with the uncached Opus
  list figure; `report` still prints the recorded figure ("recorded on the Opus 5.5 basis: $X").
- Nothing in the ledger is rewritten. `COST_TRACKER_PHANTOM_BASIS=opus COST_TRACKER_PHANTOM_CACHE=off`
  (or config `phantom.basis` / `phantom.cache`) reproduces the 0.37.0 numbers exactly. An invalid
  cache value (outside `off` and (0, 1]) warns once on stderr naming it and uses the default; an
  env value beats the config.

### Fixed

- The status line's fast path now honors a SET `COST_TRACKER_SAVINGS_CMD`: previously the
  override was silently ignored on `--fast --json` and today's figure dropped the dispatch savings
  (rendered $9.50 where $11.40 was due in the test ledger).

### Not verified

- The 0.095 caching share is a measured median over those 90 sessions (IQR 0.08–0.12) applied as a
  flat factor — a single session can sit about a third off it. There is no per-session transcript
  repricing.
- A free session inside the 3P desktop app (whether the app passes `ANTHROPIC_BASE_URL` to the
  mod) is still untested; without it the panel shows the paid view.

## [0.37.0] — 2026-12-15 — the panel says what a free session saved

### Added — the cost panel knows a free-lane session

A session on a free lane (a free API through the free-agents proxy, or a local model) pays nothing,
so the panel now says what it *saved*, the way the CLI status line does, and is ready for free
sessions running inside the 3P desktop app.

- **`session-info --base-url URL`** adds `session_kind` (`local` / `free_api` / `cloud` / `unknown`)
  and `session_saved_usd`. The kind comes from the status line's own rule: loopback host and a port
  in `[LA_REMOTE_PROXY_PORT_MIN, LA_REMOTE_PROXY_PORT_MAX]` (default 4141–4190) is a free API,
  loopback http on 8000–8010 is local, `anthropic.com` / `llmgw` is cloud, anything else is unknown;
  a set but non-numeric bound falls back to its default. A parity test runs the real status line
  against the same URLs, at the band's edges and under overrides.
- **A free session's saving is its transcript cost.** Measured 2026-12-15 on three finished
  free-lane sessions: the transcript's `cost-state` equals the ledger's phantom (field 4) to the
  digit (2.5829, 90.2066; a still-running third differed by the new transcript's growth). A paid or
  unreadable session saves nothing: `null`, never 0.
- **The pane and the band lead with the saved row**:
  `free api session saved $X · today: $Y saved with free agents` (Y = dispatch savings + every free
  session's phantom). The session's model rows stay but lose their `session $…` figure, which for
  a free session is the phantom and would read as money spent. The paid keys follow under
  **PAID KEYS TODAY**, unmarked: no key is in use and none carries a CAP REACHED verdict. The band
  shows the saved row instead of a key meter.
- **`range` rows carry `phantom_usd`**, what free sessions saved that day at list price, additive
  (`RANGE_CONTRACT` stays 1; a cache written by 0.36.0 still draws). The 7 / 30 day rows show a
  green `saved $Z` on days above half a cent.
- A paid, cloud or unreadable session draws exactly the 0.36.0 panel; a test pins that, and the
  mod passes `--base-url` only when the surface hands `ANTHROPIC_BASE_URL` over.

### Fixed

- `isFreeSession` tested the lane with `in`, so a `session_kind` of `"toString"` counted as free.
- A `$0.00` range day made its meter `0/0`; the meter is now the day's fraction of the summed caps
  (0.36.0 review, shipped with it).

### Reviewed

Two out-of-family reviews (Gemini 3.8 Flash, brief from the QC playbook): every proposed mutant was
applied and goes red (band bounds → 0/65535, local from 7999, local over https, an unknown URL
leaking a saving, unrounded phantom, the cache writer dropping `phantom_usd`, the verdict state kept,
the rule and total dropped, `> 0` for half a cent). Rebutted: a `None` phantom crash (the producer
always writes a float) and a trailing-space URL (it fails `isdigit`, so it is `unknown`, the paid view).

**Not verified:** a free session inside the 3P desktop app. Whether that app hands
`ANTHROPIC_BASE_URL` to a mod is unknown; if it does not, the panel draws the paid view.

## [0.36.0] — 2026-12-15 — the panel shows 7 and 30 days, under its full name

### Added — Today / 7 days / 30 days in the cost panel

- **The pane header reads "💸 Cost Tracker"**, the product's full name, and its tab says "Cost
  Tracker". The interactive menu opens with the same title. Both come from one constant, and a
  test holds the two equal.
- **Three buttons under the header: Today, 7 days, 30 days.** Today shows the key sections as
  before. 7 days and 30 days show one row per UTC day: a meter against the summed caps of the
  known keys, the day's figure beside it, and "est." on a day that comes from the estimate. Under
  the rows: `average $X/day · peak MM-DD`. Day labels come from the UTC date, never local time.
- **While the cache builds, the pane shows a loading line.** If a rebuild is still pending after
  600 s, the pane shows an error line with a Refresh button, which starts a new rebuild.
- **New command `cost-tracker range --days {7,30} [--json] [--fast] [--refresh]`.** For each day
  it takes the gateway's own kept per-key record where one exists (a floor: spend after the day's
  last fetch is missing), else the ledger plus the estimate times the fee. `--fast` answers from
  `range-cache-v1.json` and never computes. When a window's slot is missing or older than its TTL
  (15 min for 7 days, 60 min for 30), it starts one detached rebuild for that window. Until a slot
  exists it prints `{"contract": 1, "n": N, "pending": true, "since": …}`.
- **One rebuild per window.** A lock blocks a second rebuild for 600 s, not for the slot's TTL, so a
  killed rebuild cannot keep the panel pending for an hour.

### Changed — `report --days N` is faster

- budget-tally walks the transcript tree once per run, not once per day. It also reads each
  transcript once for the classifier count, and keeps the counts per day. Measured live:
  `report --days 7` went from 24.6 s to 9.5 s, and `--days 30` from 209.5 s to 29.2 s. A
  same-moment A/B against 0.35.6 gave identical figures.

## [0.35.6] — 2026-12-15 — a desktop session bills the app's key, refreshed whenever any session starts

### Fixed — desktop spend lands on the key that paid it

- **The desktop app holds one key for all its sessions.** It fetches the key again whenever it
  starts any session's process. A running session does not re-read the key when the keyswitch
  changes it (0.33.1 still holds), but it uses the key a newly opened session fetched. The
  evidence is the gateway's own refusals, which name the key they refused. On 12-13 and 12-14
  there are 29 such refusals in desktop transcripts. All 29 match "the key active at the latest
  desktop process start of any session". The session's own latest start matched only 27. Both
  misses came right after the user opened another session to recover from a refusal.
- **The estimate** now splits every desktop transcript at the same moments: each desktop process
  start, of any session. Before the first known start the key stays unknown, as in 0.33.4.
  Measured on 2026-12-14 against the gateway's per-key figures, the total per-key error fell from
  $39.89 to $15.32. Joyia-Code-M4m went from +$16.40 to −$0.46, and Joyia-Code from −$16.47 to
  −$5.33.
- **`key_identity.live_key_for_session`**, which free-agents' new-key notice reads, now answers
  from the latest of the session's own start and every desktop start since.
- **`process-starts.log` now records each start's entrypoint** (`<epoch> <session> <entrypoint>`).
  Lines written before 0.35.6 have none. They still parse but are not counted as desktop starts.
  An older reader during the rollout at most adds a duplicate two-field line.

## [0.35.5] — 2026-12-14 — budget-tally free-lane line: the gateway's all-keys figure vs the COMBINED cap when the cache is fresh

### Fixed
- **The free-lane SessionStart line no longer frames the gateway's all-keys spend against ONE key's $40 cap** (the line a live free session saw: `$194.90 of $40 cap (~$0.00 left)` on a 5-key gateway). With a fresh `gateway-spend.json` cache, `_format_free_lane` now shows the GATEWAY's own all-keys figure for today against the combined per-key caps: `≈ $202.40 on the gateway's own books of $200 combined (5 keys × per-key cap)`. Cache read only — no network (a free lane has no gateway URL in its env, so the helper sums the whole cache). Without a fresh entry the previous local wording is unchanged.

### Tests
- RED-first test (fresh cache: `$81.03`, "combined", and no `of $40 cap`) plus a no-cache fallback control; mutation (helper disabled) RED, restore green. free-lane file 9 passed, per-key 24 passed, together 33 on the py3.14 gate AND `uv --python 3.15`; ledger shell suite 119/0.

## [0.35.4] — 2026-12-14 — budget-tally: the per-key cap verdict uses the gateway's own figure when its cache is fresh

### Fixed
- **The headline numerator is no longer the local undercount.** On a gateway connection with a fresh `gateway-spend.json` entry for the current key, `compute()` takes the GATEWAY's own `$` for that key (via `key_spend()` — a pure cache read, no network at read time) as the per-key verdict figure, and the headline says so: `key abcd: $40.44 on the gateway's own books of $40 cap (~$0.00 left)` — gateway dollars against the gateway's cap directly, no fee/gap steps (the figure is already on the gateway axis). The local ledger/recon stays as the named basis rows. This closes the 2026-12-14 undercount (local $194.87 vs gateway-authoritative $202.40 across 5 keys) for the per-key verdict. Without a fresh gateway entry, behavior is unchanged (0.35.3 semantics).

### Tests
- New RED-first test: fresh gateway cache for the current key -> LAST_CAP_TOTAL is the gateway figure ($40.44), pct = figure/cap directly, headline carries the figure and no fee step. Fallback control: no cache -> local slice (existing tests). Mutation (preference disabled) RED, restore green. per-key file 24 passed on the py3.14 gate AND `uv --python 3.15`; ledger shell suite 119/0.

## [0.35.3] — 2026-12-14 — budget-tally: no cap verdict when no spend is attributed to any key on a per-key cap

### Fixed
- **The 2026-12-14 false alarm is gone.** On a per-key-cap gateway, when today's rows carry no key hint at all, the all-sessions aggregate was still judged against THIS key's $40 cap — observed live as `$194.87 of $40 cap, ~$0.00 left` (~487%) on a 5-key gateway. Now `compute()` tracks whether any spend was attributed to a key (`key_slice_found`); with a per-key cap and no attributed rows there is **no denominator and no verdict** — the aggregate is still shown (never a silent $0), the line says `per-key cap but no spend attributed to any key today, no cap verdict`. The pre-existing `key unknown` path is unchanged. Root cause and the separate numerator issue (local ledger $194.87 vs gateway-authoritative $202.40 — gateway_spend.py knows the gateway sees spend the local ledger misses) are waypointed.

### Tests
- New RED-first test pins the exact observed shape (hint known, zero attributed rows -> pct None, no `of $40 cap` in the line); the old aggregate-fallback test was re-pinned to the new no-verdict semantics; mutation (guard neutered) turns 3 tests RED, restore green. File: tests/test_budget_tally_per_key.py 23 passed on the 3.14 gate interpreter AND via `uv run --python 3.15`.

## [0.35.2] — 2026-12-14 — a terminal resume of a desktop session no longer counts yesterday twice

### Fixed — the desktop estimate's "28–66% high" was one session counted twice

- **Measured 2026-12-13.** Desktop session 4e07a35f was resumed once in a terminal at 01:42Z. That
  single statusline render wrote the session's restored cumulative, $58.97, with baseline 0. Its
  transcript holds $43.62 of 12-12 spend, which 12-12's estimate already counted, plus $16.14 of
  12-13. The history reader booked the whole $58.97 to 12-13, so 12-12 was counted twice. The
  session then counted as covered for 12-13, so its later desktop records were left out of the
  estimate. At 02:17Z that read $212.76 against the gateway's $163.89 (+29.8%, the waypoint's
  "+28%"); with this fix the same moment replays to $172.89.
- **Fix.** A session's first-ever history row above zero with no carry-in is checked against its
  transcript. If the transcript has a billed reply dated before that day, the row is not that
  day's spend. The day leaves the ledger, so the transcript estimate prices all of it, and
  `doctor` lists it as `restored-counter-carry-in`. A first render after a billed turn, or a row
  that survived the history rotation, has nothing billed before its day and is kept (9 of the 10
  such sessions in the live history).
- Live 12-13 after the fix: ours $197.49 vs gateway $202.24 (was $223.70). Joyia-Code-M4m's ledger
  slice falls from $96.19 to $37.22 list ($40.94 billed vs the gateway's $40.78).
- Ruled out with evidence: no free-lane or local record is priced (every priced id on 12-12..14
  is a gateway id), and no message id appears in two transcripts. Two new tests each went red
  under their own mutation of the transcript check.

## [0.35.1] — 2026-12-14 — the band's divider sits beneath it, between it and ponytail's band

### Fixed

- **The blank row and the dim rule now sit beneath the cost band, not above it.** 0.35.0 assumed
  the cost band was drawn below ponytail's band. It is drawn above it, so the divider separated
  the band from the transcript and left it touching ponytail's row. The band now draws its row,
  then a blank row, then the rule, so ponytail's band starts under the rule. With no other band
  beneath, the rule sits just above the prompt: a row cannot see what follows it, and a list hook
  can only hide, reorder or wrap whole rows. The band test now pins this order, and it fails when
  the 0.35.0 order is put back.

## [0.35.0] — 2026-12-14 — the cost band and panel get a real GUI: meters, buttons, type hierarchy

### Changed

- **The band above the prompt is laid out, not a line of text.** The key in use sits on a native
  meter: the key's name and figure, with a bar that fills against its cap. The bar is green below
  70 % of the cap, amber from 70 % and red once the cap is reached. The words "CAP REACHED" still
  show, so colour is never the only sign. Today's all-keys total follows, then **Refresh** and
  **Panel** buttons on the right; Panel opens or closes the cost panel.
- **The band is set apart from other mods in the same slot.** A dim rule and a blank row sit above
  it, so it no longer reads as a second line of ponytail's band. It also stops dropping a mod
  drawn beneath it: it stacks that mod's row under its own, as ponytail does.
- **The cost panel is a GUI too.** It has a title-size "💸 Cost" header, the time of the last
  update and a Refresh button. Then come the session lines, a "THIS KEY" section with its meter,
  an "OTHER KEYS TODAY" section (figures only, never a cap verdict), a rule and the totals. Money
  uses tabular digits so the columns line up. The desktop app draws the text sizes; the terminal
  shows one size, with bold and dim for hierarchy.

### Added

- **The gateway total stands against the summed caps.** With more than one key known, the total
  reads "gateway $Y/$Z", where Z is the known keys' caps added together: the whole budget
  for the day. With one key, the sum would only repeat that key's cap, so it is left out.

### Fixed

- `/cost-panel` returns its message the way the engine's command API expects (`{ text }`).

### Internal

- One model (`costModel`) decides every figure; the text rows (`panelRows`) and the GUI both draw
  from it, so they cannot drift apart. New node and plugin tests cover the cap states, the summed
  cap, the separator, the buttons and the panel's header. Each was seen to fail when its rule was
  broken.

## [0.34.3] — 2026-12-14 — /cost-panel prints its reply; tsc clean

### Fixed — `/cost-panel` showed no reply; the two type errors against the engine's types are gone
- The command hook returned a bare string, which the engine does not display, so "cost panel
  opened" / "cost panel closed" never appeared. It now returns `{ text }` (red-first test
  `/cost-panel answers with { text } on open and on close`).
- The pane's list rows use a string key. `tsc` against the engine's own types: 2 errors -> 0.

## [0.34.2] — 2026-12-14 — the cost panel's state types contract; plugin validate passes

### Fixed — `claude plugin validate` no longer fails on the cost panel mod
- The mod keeps three `$.state` values (the snapshot, the refreshing flag, the last refresh time)
  that no types contract declared, so `claude plugin validate` failed with three "is not declared"
  errors (the engine still loaded the module). `types/index.d.ts` now declares them in
  `interface PluginState`, named by `plugin.json` `"types"`.
- The validator requires the contract to be self-contained (it refuses an import), so the snapshot
  types (`Statusline`, `SessionInfo`, `Reply`, `KeyCap`, `KeyRefusal`) moved into it unchanged; the
  view imports and re-exports them, so callers are unchanged.
- `claude plugin validate .` is now part of the ship gate, so the gap cannot return unnoticed.
  Three mutations (contract missing, a key dropped, an import added) all fail it. The portable
  build copies the contract and `portable/` validates too. Against the engine's own types the
  module goes from 19 type errors to 2; the two left are unrelated and tracked separately.

## [0.34.1] — 2026-12-14 — a past-day report no longer blanks the estimate rows

### Fixed — `keys`, the status line and the panel flickered to "pending"
- The estimate cache is one shared entry that fast readers only ever ask for today. Every
  non-fast estimate (a multi-day `report`, `calibrate`, `--breakdown`) overwrote it with its own
  days, so the next fast read refused it and showed zero until a refresh rebuilt it seconds
  later. The cache is now written only for a today-only request (red-first test:
  `test_a_multi_day_or_past_day_report_does_not_evict_todays_cache`).

## [0.34.0] — 2026-12-14 — cost panel opens on desktop + one-line band

### Fixed — the cost panel now opens by itself in the desktop app
- The 0.26 launch default (`e.surface === 'desktop'` at `session.start`) never fired: a desktop
  session starts with no surface attached, so `e.surface` is `null` there and the app joins later.
  The panel now also opens on `session.attach` for a desktop surface, leaving an already-open pane
  alone (the pattern the waypoints pane uses since 0.21). The terminal keeps it on demand
  (`/cost-panel`).

### Added — a one-line band above the prompt
- An `AbovePrompt` row on every surface showing the panel's head row: the key this session pays
  with, its spend against its cap, and today's all-keys figure (`headRow()` in the view). It yields
  to a survey, and it shares the pane's snapshot and its single-flight 30 s refresh, so it adds no
  second producer and no poller. The snapshot now loads at `session.start` on every surface.
- Stacking the cost and waypoints panes vertically is not possible on this platform: the engine
  shows one docked pane at a time with the rest as tabs. Minimized panes (desktop widgets) do
  stack, and the band keeps the cost head row in view while another pane is shown.
- Tests: an attach after a null-surface start opens the pane, an attach leaves an open pane alone,
  the band shows the head row on terminal and desktop, the band yields to a survey, plus a
  `headRow` view test; 5 mutations, all RED. Full gate green (689 pytest + shell, node, mod suites).

## [0.33.7] — 2026-12-14 — budget-tally parses each transcript once per run

### Changed — SessionStart hook: no re-parse per key-period slice

- `_estimate_split()` calls `tally()` once per key-period / desktop process-start slice, and
  every call re-opened and re-parsed the same transcripts (106 calls and ~384k `json.loads`
  in one run), the largest remaining cost of the 10 s SessionStart hook after 0.33.6.
  `tally()` now reads each transcript once per process into compact rows (timestamp, model,
  message id, token counts) and applies its filters to those rows in the original order; the
  cache is keyed by path, mtime and size, so a changed file is re-read. On a frozen snapshot of
  142 real transcripts the per-key split is identical to 0.33.6 and `_estimate_split` runs in
  2.98 s instead of 6.66 s; a repeat `tally()` on the same files drops from 2.91 s to 0.02 s.

## [0.33.6] — 2026-12-13 — budget-tally's continued-in scan reads only today's sessions

### Fixed — the SessionStart hook no longer walks every transcript on the machine

- Profiled 2026-12-13: `_find_continued_in_pairs()` walked all of `~/.claude/projects` (~10k dirs,
  ~3 GB / 3,150 transcripts, read to EOF) on every hook run — ~22 s of the hook's 25 s warm runtime —
  though its only caller `_dedupe_rewind_pairs()` keeps just the pairs whose BOTH ends are in today's
  ledger. The hook was killed at its 10 s timeout in 38% of CLI and 60% of desktop sessions, so its
  cap warning never printed. The scan now takes the candidate session ids and opens only those
  transcripts (a handful per day); the file holding a continued-in record always belongs to one end
  of the pair and both ends are in the caller's set, so no used pair is lost (independently reviewed
  by a validator dispatch, verdict SHIP).
- New `tests/test_budget_tally_continued_scan.py`: red on the old code (201 fixture transcripts
  opened), green after the fix, and red again when the candidate argument is dropped
  (mutation-checked). Full suite: 689 passed. `portable/` rebuilt (`build-portable.py --check` clean).

## [0.33.5] — 2026-12-13 — live_key_for_session: the key a long-lived desktop process actually bills

### Fixed
- **`key_identity.py` gained `live_key_for_session(env, session_id)`** — the key a long-lived Desktop 3P process actually bills. A Code-tab process keeps the credential it was spawned with (measured 2026-12-13), so the applied config's key only describes processes started after it was applied; right after an on-the-fly keyswitch the probe named the new key while the running app still spent the old one, which free-agents' superseded-notice read as a false "new key" recovery (cancelling takeover holds, standing down the live successor). The keyswitch basis now answers from the switch timeline covering the session's process start (a covering period with an unknown label is unreadable, never an older key); the static-key basis refuses entries applied after the process start — the apply moment is `max(_meta.json, entry)` mtime, so a switch to a previously-created profile is caught too; CLI helper launches and token-env probes are unchanged; an unknown start keeps the legacy probe. `probe_claude_cli`'s desktop branch passes the switch timeline through. 10 new tests, three mutations proven red; 684 tests green on py3.14 and py3.15; two independent QC dispatches reviewed the diffs; `portable/` rebuilt.

## [0.33.4] — 2026-12-13 — records from an unlogged earlier process stay unattributed

### Fixed — a resumed session's pre-logging records are no longer priced on the wrong key

- Measured 2026-12-13: Joyia-Code3 carried a $22 desktop estimate while the gateway had Code3
  at $0.00 and Joyia-Code2 at its cap. 0.33.1 books each record to the key active when its
  session's process started, but the live registry forgets a process on exit, so a resumed
  session's records from its earlier, unlogged process had no known start — and were still
  priced on the key active at each record's own time, which booked the phantom onto Code3.
- `budget-tally._estimate_split` now leaves those records unattributed (shown, never judged):
  before the first logged start the spawning process is unknown. The estimate cache is a new
  generation (`estimate-cache-v4.json`, schema 4), so the previous rule's answer is never
  served after an upgrade. Live 2026-12-13: the phantom $22 is gone from `keys`; both new tests
  were red first against the old code (mutation-checked).

### Corrections

- The 0.32.2 entry's "the desktop helper's 60 s credential TTL rules out a stale key" is false:
  a Desktop Code-tab process keeps the key it was spawned with (fixed in 0.33.1), and the TTL
  never reaches a running process. The tagged 0.32.2 text is left as published; this entry
  corrects it.

## [0.33.3] — 2026-12-13 — door-kit shim no longer loops on itself

### Fixed
- **`bin/door-kit` can no longer exec itself.** The shim ended in a bare `exec door-kit "$@"`. When it, or another plugin's identical shim, came first on PATH, it re-exec'd itself forever, and a ship's `door-kit check` gate hung with no output (2026-12-13: 17 min). It is now a verbatim copy of run-to-completion's `install/door-kit-shim.sh` (1.16.1). That shim skips its own directory and every shim on PATH, execs the real tool, and exits 127 with one line when only shims are found.

## [0.33.2] — 2026-12-13 — a $0 gateway figure is an answer, not a missing one

### Fixed — a key the gateway reports at $0 no longer blanks the gateway view

- `collect()` kept only gateway figures above zero, so a key the gateway reported at exactly
  $0.00 looked like a key with no answer. On 2026-12-13 Code3 sat at $0 while its desktop
  estimate read $20.66, so `gateway_complete` was false and the panel fell back to the floor
  for every key. A $0 answer is now kept (live, kept-record and past-day figures alike): it
  counts for completeness and the cap verdict. A key that spent nothing anywhere still gets no
  row of its own. Live: `gateway_complete` true, Code3 $0.00, totals within 1.6% of ours.

## [0.33.1] — 2026-12-13 — a desktop session bills the key its process started with

### Fixed — desktop spend is booked to the key that really paid it

Measured 2026-12-13, 37 minutes into the day: the gateway put $34.52 on Joyia-Code2 and $0.00
on Code3, while cost-tracker booked the desktop estimate to Code3 (the key the switch helper had
moved to). Yesterday's all-keys total matched the gateway (ours $193.73, gateway $200.60); only
the split between keys was wrong.

- **Cause.** A Claude Desktop Code-tab session runs as a long-lived `claude` process that keeps
  the key it was started with. A key switch changes the key for NEW processes only, so the
  0.31.0 rule (the key active at each record's own time) moved running sessions' spend onto a
  key they never used.
- **Fix.** Each desktop record is now booked to the key that was active when its session's
  process started (latest start before the record). Process starts come from Claude Code's own
  live registry (`~/.claude/sessions/<pid>.json`, read only); because it forgets a process when
  it exits, cost-tracker copies the starts it sees into `<config dir>/process-starts.log`
  (session ids and times only, never a key). A session with no recorded start keeps the
  previous rule. A desktop with a fixed key is unaffected.
- `COST_TRACKER_SESSIONS_DIR` points at another registry (tests); set but not a directory, it
  stops with an error naming it.
- Live check against the gateway the same night: Joyia-Code2 ours $34.74 vs gateway $37.42
  (was $3.97), Code3 $0.00 vs $0 (was $20.16), Joyia-Code $2.04 vs $3.41 (was $12.65).

## [0.33.0] — 2026-12-13 — fresh gateway figures on any key: joyia-keyswitch's reads, and the desktop app's own helper

### Added — the desktop app's Code tab can ask the gateway itself

- A Claude Desktop 3P session carries no token in its env (the app injects auth), so it never
  refreshed the gateway's per-key figures. `bin/gateway_spend.py` now asks the desktop app's own
  credential helper (the command and arguments the applied configLibrary entry names, e.g.
  `joyia-keyswitch-helper desktop`) for the token. That happens only when all of these hold:
  the session is a desktop one, the env holds no token, the entry is the one `_meta.json` applies
  (never a guessed one), its gateway host is exactly the host being asked, and the helper is an
  absolute executable that exits 0 with one word. The token goes to curl on stdin, as before,
  and is never stored. Tested end to end with real curl against a local server; each guard is
  mutation-checked.

### Added — joyia-keyswitch's own reads fill the gap

- The gateway lets only some keys read `/user/info` (one of five here), so on most keys our own
  ask gets the route-policy refusal. joyia-keyswitch (>= 0.5.0) reads the route every 120 s,
  walking its keys until one is allowed, and now keeps each good read's per-key figures in its
  config dir (`gateway-spend.json`: masked key names and numbers under `/user/info`'s own field
  names, no tokens). When our own ask fails, `refresh()` adopts that read if it is fresher and is
  for the same gateway host. Its figures keep their own read time, so a stale file still ages
  out of the live view, and they are filed in the per-day history like our own.
- The suite no longer inherits a Claude Desktop session's identity (`CLAUDE_CODE_ENTRYPOINT`,
  `KEYSWITCH_CONFIG_DIR`), so no test can reach the real desktop config or credential helper.

## [0.32.4] — 2026-12-13 — fix(budget-tally): the per-key warning names its key and lists the estimated key

### Fixed — the per-key warning says it is per-key, and lists the key that is paying

0.32.3 made the figure THIS key's slice, but the line still read "today's spend (all sessions
with an entry today)", and "keys today:" listed only ledger rows. A Desktop session whose spend
was all transcript estimate (live 2026-12-13) showed `keys today: sk-...YxHg $0.00` and never
the key paying. Now, whenever the per-key slice is used: the scope reads `key sk-...<hint>`; each
row is that key's ledger + Desktop estimate (the same sum its cap figure uses); and other keys at
$0 are dropped (the current key is always shown). With no key attribution at all, the aggregate
keeps its "all sessions" label. Tests: 2 new (one a planted positive), 4 mutations red;
663/663 on py3.14 and 3.15.

## [0.32.3] — 2026-12-13 — fix(sessionstart): resolve the paying key through key_identity on Desktop 3P

### Fixed — the SessionStart cap warning measures THIS session's key on Desktop 3P

On Claude Desktop 3P the token env is empty (the app injects auth through the keyswitch
credential helper), so `budget-tally.py`'s `_current_key_hint()` — which only hashed
`ANTHROPIC_AUTH_TOKEN`/`ANTHROPIC_API_KEY` — returned None, `CAP_IS_PER_KEY` fell back to the
all-keys aggregate, and the warning alarmed e.g. 439% against one key's $40 cap while the
statusline already showed the right key. `_current_key_hint()` now resolves through
`key_identity.probe_claude_cli()` — the same probe the statusline runs — via one shared
loader, so hook and statusline cannot disagree.

A per-key cap whose key cannot be resolved now yields NO cap verdict: the line reads
"key unknown, no cap verdict" (no denominator, no ⚠️ band) instead of judging the all-keys
aggregate against one key's cap — the statusline's rule from 2026-11-29. Tests cover a
Desktop 3P fixture (configLibrary + state-desktop + joyia.db, no env token), the unchanged
env-token path, and the unknown-key case; both new tests are mutation-proven. Full suite
green on py3.14 and py3.15 (661 passed on each).

## [0.32.2] — 2026-12-12 — the desktop transcript estimate never decides a cap verdict where the gateway answers

### Fixed — a desktop key no longer reads `CAP REACHED` early

Measured 2026-12-12: the desktop transcript estimate for Joyia-Code3 read $49.34 while the
gateway's own figure for that key was $29.66 (nothing else used the key in that window), and
later the same key's estimate ($54.34) sat above the $40 cap the gateway enforces. Token
dedupe and pricing are not the cause: the same tally agrees with the authoritative ledger to
within 3% on every CLI session of the day, every desktop record carries a message id, and the
desktop helper's 60 s credential TTL rules out a stale key.

- **The estimate is a guess, so it no longer decides a verdict where the gateway answers.**
  `key_verdict_total` now leaves the transcript estimate out for a key the gateway reports a
  figure for (that figure already holds the desktop and Codex spend). It stays in the key's
  shown figure and in the verdict where no gateway figure exists (another gateway, a key that
  may not read `/user/info`). The status line, `report`/`keys` and the panel read the one helper.
- **The early-kill warning follows the gateway too.** It compares the higher of the floor and
  the gateway's own figure to the cap, so a desktop-heavy key near its limit still warns.

### Known

- Why the desktop estimate runs high is still unexplained: there is no per-request oracle (the
  OTel sink was last written 2026-11-30) and the gateway reader only has per-key totals.

## [0.32.1] — 2026-12-12 — today keeps the gateway's per-key figures through the day

### Fixed — a desktop session keeps today's gateway figures after the live answer goes stale

- **The panel lost the gateway's per-key figures after 10 minutes.** A Claude Desktop Code-tab
  session has no token in its environment, so it cannot refresh the live gateway cache; once that
  was older than 10 minutes, `by_key_gateway` was empty and the panel fell back to the per-key
  floor and the "no key known" estimate for the rest of the day. `collect()` now reads today's
  last kept record (`gateway-days.json`) when the live answer is empty, clears the stale-error
  notice, and reports the time in `gateway_as_of`. The panel prints it on the total
  (`gateway $65.10 as of 22:29`); the CLI's footer reads "gateway figures kept from its last
  answer (a floor), as of: …". A live answer still wins, and a day with nothing kept shows no
  gateway column and the named reason, as before.

## [0.32.0] — 2026-12-12 — the gateway's own per-key figure is shown, and kept per day

### Fixed — the gateway's own per-key figure is shown, and it outlives its window

- **"no key known" booked a key's whole day.** On 2026-12-12, $50.76 of Claude Desktop spend
  had no key, because the key-switch log only began at 03:02Z. The gateway had every key's own
  figure all along: Code3 $40.05, Code4 $40.04, with totals within 0.9% of ours.
  `gateway_complete` (one rule, read by both the panel and the CLI) is true when the gateway
  reported a figure for every key that spent anything here. The panel then shows the gateway's
  figure per key, and the CLI drops the "no key known" line, because that spend is inside the
  gateway figures. Without a complete gateway answer, both show the floor as before.
- **Past days keep the gateway's per-key figures.** `bin/gateway_spend.py` files each key's
  newest figure under the UTC day its window covers (`gateway-days.json`), so the next day's
  first fetch no longer erases it. A past day is a floor (spend after its last fetch is not in
  it), and its time is printed. A period with a day that has no record shows no gateway column
  and names the day, so a partial sum never reads as the whole period.

## [0.31.2] — 2026-12-12 — the desktop app's Code tab knows its key

### Fixed — the desktop app's Code tab knows its key

- `bin/key_identity.py`: a Claude Desktop 3P Code-tab session (`CLAUDE_CODE_ENTRYPOINT=claude-desktop-3p`)
  carries no token env, because the app injects auth itself. The panel therefore read
  "key unknown", and the session's status-line rows went into the ledger with no key.
  `probe_claude_cli` now asks the desktop app's applied config (a static key, or the
  key-switch helper's `state-desktop` label) when that config targets the same gateway.
  A token env still wins. Red before, green after; both guards are mutation-checked.

## [0.31.1] — 2026-12-12 — review nits: uv finds any Python >=3.9 and its found path is ok-checked, door test names a sandbox refusal, keyswitch-dir behaviour pinned

### Fixed — remaining nits from the 0.30.1–0.30.6 review

- `bin/ct-door`: the private-uv route now asks `uv python find '>=3.9'`, so a machine whose
  uv holds only a 3.10+ Python is found (the bare `3.9` spec matched 3.9.x only). The door
  test's fake uv answers only that spec (red before, green after).
- `tests/test_doors.sh`: a `floor-sandbox.sh` refusal (e.g. the account is in the admin group
  while Privileges is on) is now reported as `no verdict — sandbox said: <reason>` instead of
  an empty `FAIL`.
- `tests/test_key_identity.py`: pins that a bad `KEYSWITCH_CONFIG_DIR` fails loudly on stderr
  with nothing on stdout, so the capture hook (`2>/dev/null`) reads an empty hint (red when the
  raise is removed).
- `bin/ct-door`: a uv-found Python is now `_door_python_ok`-checked at both `python find`
  sites, so a stale or broken private install falls through to the door's one needs-Python
  reason instead of handing the hook to a broken interpreter (D3: red before, green after,
  red again with the guard removed).

### Decided, not changed

- `_why` keeps the broad `route` keyword: `test_route_refusals_in_other_words…` pins
  "Forbidden: route requires admin permission" as route policy.
- Saved rate-limit windows keep showing until their own `resets_at`; an age cap would hide a
  7d window after a quiet day (product call, unverified harm). `window_check` dedupe on
  `int(resets_at)` is unverified against real jitter.
- `uv python install … || true` still hides an offline install failure behind the generic
  find advice; testing it needs a pty harness, left as is.
## [0.31.0] — 2026-12-12 — key attribution — each desktop record books to the key active at its time; inferred spend is shown, never judged

### Fixed — the hook line and the status line now agree, and judge a key on what it really billed

Measured 2026-12-11: the hook line said `≈$13.21 of $40` while the status line said
`key4 $29.17/$40` for the same key, and once they agreed both read about $60/$40 while the
gateway said about $30. There were three causes, fixed together in this release:

- **A resumed desktop session is counted from its live transcript.** A desktop session that
  ended (its SessionEnd hook wrote a reconstructed line with no key) and was then resumed kept
  running; budget-tally preferred the stale line, so the hook line booked $0 to the desktop key.
  A reconstructed line now gives way to a live transcript for the same session, and still counts
  when the transcript is gone.
- **Each desktop record is booked to the key that was active at its time.** With the
  key-switch helper, a mid-day switch used to put the whole day's desktop estimate on the newest
  key. joyia-keyswitch 0.4.2 logs every switch time (`history-<app>.log`, label names only);
  `key_identity.keyswitch_periods` reads it and the estimate is priced once per period. Spend
  before the first known switch stays unattributed, never guessed. A desktop with a static key
  is one all-day period, so nothing changes there. Two edge cases a free out-of-family review
  found are closed: a state file older than the log's newest line no longer yields a backwards
  period (which dropped a slice), and one API response whose records straddle a switch is priced
  once, not once per period.
- **Inferred spend is shown, never judged.** The inferred part of a key's figure (an untagged
  session prefix credited to the key that came after it) still shows as `(≈$X inferred)` on the
  status line, the panel, `report`/`keys` and now also the hook's per-key row. It no longer
  decides `CAP REACHED`, the early-kill warning or the hook's `% of cap`. One helper,
  `key_verdict_total`, decides all of them; the panel reads it from `statusline --json`
  (`by_key_verdict`). Codex spend, which is never part of the key's figure, is never subtracted.

- **The estimate cache is a new generation** (`estimate-cache-v3.json`, schema 3). The per-key
  split in the v2 file followed the old "the desktop pays on its current key" rule; serving it
  after the upgrade showed a false `CAP REACHED` for one render (live A/B 2026-12-12: Joyia-Code
  $61.42 against the gateway's $2.68). The new version never reads v2 and never rewrites it, so
  an older copy installed beside it keeps working.

### Known

- Today's desktop transcript estimate for one key read about 1.66× the gateway's own spend
  figure (≈$49 vs ≈$30, all of it after the day's only key switch, so it is not one of the causes
  above). The verdict still takes the higher of the floor and the gateway figure, so a desktop
  key may show `CAP REACHED` early. Being investigated separately.

## [0.30.8] — 2026-12-12 — the locked cap.json merge no longer falls back to an unlocked overwrite

### Fixed

- `_locked_write_config`: the merge line `merged["premature_margins"] = sorted(have)` sat
  outside the `if` that binds `have`. A call without `premature_margins` raised `NameError`,
  which the surrounding `except Exception` turned into an unlocked, unmerged
  `write_config(cfg)` — overwriting what another writer had just stored, which is exactly
  what the lock is there to prevent. The only caller always passes the list, so no release
  hit it; it was found by Pyright during the 0.30.1–0.30.6 review pass. A new test writes
  without margins and asserts the other writer's fields survive (red before the fix).
- The other six Pyright findings in `bin/cost-tracker.py` were triaged as type-only (each is
  guarded at runtime: a caught `TypeError`, a filter that guarantees a string, an empty-list
  early return, a loader that always yields a spec); no change.

## [0.30.7] — 2026-12-12 — review findings: ct-door without HOME, panel reset label, rate-limits temp file

### Fixed — from a per-release review of 0.30.1–0.30.6 (2026-12-12)

- `bin/ct-door`: with no Python on the machine and `HOME` unset (a stripped hook
  environment), the private-uv lookup expanded `$HOME` under `set -u` and the hook died with
  "HOME: unbound variable" (exit 1) instead of printing its one reason and exiting 0. The
  lookup now runs only when `DOOR_HOME` or `HOME` is set.
- Cost panel: a reset time showed its weekday whenever it fell on another calendar day, while
  the status line and the SessionStart/Stop lines show it only more than 18 h ahead, so a 5h
  window resetting at 03:00 read "Sat 03:00" in the panel and "03:00" on the status line. The
  panel now uses the same 18 h rule.
- `rate-limits.json` was written through one shared `.tmp` name, so two sessions rendering at
  the same moment could interleave; the temp name is now per process (pre-existing).
- The released 0.30.6 notes ended with the bump tool's "(release notes go here)" placeholder;
  removed.

### Tests

- `tests/test_doors.sh`: two direct cases that run without floor-sandbox (which refuses admin
  accounts): the no-HOME hook (red before the fix), and a fake private uv rediscovered in hook
  mode, which pins the 0.30.6 repair (red with the rediscovery block disabled).
- `tests/test_rate_windows.py`: the SessionStart and Stop entry points themselves are driven
  for the no-cap (rolling window) setup; both go red with that routing removed.
- `tests/cost-panel-view-nodetest.ts`: the reset label's 18 h weekday rule.

## [0.30.6] — 2026-12-12 — fix(ct-door): private-uv route repaired — door-uv.sh sourced, tty-safe uv capture, uv-python rediscovery; door test asserts reason text

### Fixed — the private-uv bootstrap in `bin/ct-door` was dead on arrival (M3 finding F01)

- `door-uv.sh` was never sourced, so `door_need_uv` was undefined ("door_need_uv: not
  found"); and the uv call captured `$(… 2>&1)`, which makes fd 2 a pipe, so
  `door_need_uv`'s `door_is_tty` check could never pass inside the substitution. The
  interactive root-free route therefore never worked. `ct-door` now sources
  `lib/door/door-uv.sh`, captures stdout only (fd 2 stays the terminal; failure reasons
  go straight to the user's stderr), and exits 1 right after a specific
  uv-python-find failure instead of stacking a second generic reason.
- A previously uv-fetched Python is rediscovered via `uv python find 3.9` (local lookup,
  never a download), so hooks find it too instead of re-printing the reason forever.
- `tests/test_doors.sh` (M3 F04): a REASON verdict must now carry its reason text on the
  verdict line (bare "REASON <rc>" fails), and two more doors are probed
  (`cost-tracker-resolve.sh`, `statusline-render.sh`). Base floor: cli REASON, changelog
  REASON, session-hook/ledger/resolve/statusline WORKS — under `sh` and `/bin/bash` 3.2.
- Gate: `--test-only` EXIT:0 — door-kit check pass, python floor (3.9) pass, shell floor
  (bash 3.2) pass; portable rebuilt in the same commit (bin/ change).

## [0.30.5] — 2026-12-12 — cost panel: one native command, the prose namespaced duplicate removed

### Changed
- `commands/cost-panel.md` is removed. In the desktop app the bare `/cost-panel` is a
  native engine command the pane mod registers at `session.start` (no inference), while
  the namespaced `/cost-tracker:cost-panel` resolved to that command file — prose sent to
  the model, so it failed with the budget exhausted even though the pane itself needs no
  inference. The two were independent (the file was never part of the portable build,
  README documented only `/cost-panel`), so the prose duplicate is gone and
  `/cost-panel` is the single entry point. A nodetest pins both halves: the file stays
  absent and the register keeps the `command.register`/`command.run` wiring.

## [0.30.4] — 2026-12-11 — key-switch terminal sessions are attributed to their key

### Fixed
- Terminal sessions started through the key-switch helper showed up as "unattributed"
  ($13.54 of one day's spend). The helper's launcher strips `ANTHROPIC_AUTH_TOKEN` /
  `ANTHROPIC_API_KEY` and serves the key through `apiKeyHelper`, so the status-line key
  probe found no token and wrote no `k=` tag. In a key-switch session
  (`JOYIA_KEYSWITCH_SESSION=1`) the probe now reads the helper's `state-cli` label and
  resolves it to its key, the same way the desktop probe reads `state-desktop`. A token in
  the environment still wins. An unknown or ambiguous label is still left unattributed.
  Only renders from now on are tagged; earlier rows stay unattributed.
- A corrupted (non-UTF-8) `state-cli` no longer crashes the probe with an uncaught
  `UnicodeDecodeError`: unreadable state fails soft to unattributed, and only an invalid
  explicit `KEYSWITCH_CONFIG_DIR` still fails loudly (independent dispatch review,
  2026-12-11).

### Tests
- The rolling-window nodetests anchored `resets_at` at `now + 3600`, which crosses
  midnight in the day's last hour and flips the reset label to day-prefixed (red ship
  gate 2026-12-11 23:35 CET). Anchored at local noon instead; the asserted labels are
  unchanged.

## [0.30.3] — 2026-12-11 — Cost panel in four rows, status-line style

- **Cost panel: 15 rows down to at most 4, status-line style** (user's layout choice). The rows
  are: this session (model, effort, ctx, session $); dir · branch · +/−; `▸` the key this
  session pays with, exactly as the status line shows it (gateway $ against its own cap, the
  estimate and inferred parts inline, CAP REACHED), then today's all-keys total; and one
  `others:` line with every other key and the unattributed remainder. Removed the prose rows:
  the floor explainer, the "gateway figure unavailable" reason, "of which no key known" (still
  inside the total), "not on this surface", the separate date header and the per-key
  "of which" sub-rows. The pane asks for 4 rows, so nothing scrolls. `cost-tracker keys` keeps
  the full breakdown.
- `statusline --json` now carries `current_key` and `key_short_labels`, from the same helpers
  the status line uses, so the panel and the status line name the key the same way.
- **Works without keys or daily caps.** A claude.ai subscription (5h/7d windows) or a Claude apps
  gateway with a spend limit gets `5h 42% (resets 17:00) · 7d 12% (resets Mon 09:00)` and the
  status line's own dollar segment, never "key unknown" or an all-keys daily total. Each status-line
  render saves the payload's `rate_limits` (`rate-limits.json`; `resets_at` is epoch seconds), and
  `statusline --json` returns the windows that have not reset yet, plus `statusline_segment`. With
  a single key, the all-keys total is left out when it would only repeat that key's figure.
- **The hooks and the status line understand rolling windows too.** The SessionStart line for a
  subscription reads `budget-tally: 5h 91% (resets 17:00) · 7d 40% (resets Mon 09:00) — today's
  spend ≈ $X API-equivalent, not billed`. The Stop hook now warns when a window crosses 75/90/100%
  (`⚠️ WARNING — 5h window 91% used · resets 17:00`). Before, a subscription had no dollar cap, so
  this warning could never fire. Each warning fires once per window and band, not once per UTC
  day, because a 5-hour window renews several times a day. On the status line, a window at or
  above 75% now shows when it resets (`5h 91% (resets 17:00)`). Setups with a daily cap (one or
  many gateway keys) are unchanged.
- **Fix:** the status line printed `unattributed` at list price while every other figure on it,
  and `keys`, use gateway $. The same remainder read $13.85 there and $15.23 in the panel.

## [0.30.2] — 2026-12-11 — cost panel runs the sh door shim again

### Fixed
- The cost panel read "cost-tracker statusline failed" on every surface since 0.30.0: the
  mod still ran `python3 bin/cost-tracker`, which became a POSIX sh shim in the floor pass
  (`SyntaxError: unmatched ')'`). The mod now runs it with `sh`, from a `CLI_RUNNER`
  constant the mod and the real-spawn seam test share, so the interpreter can no longer
  drift between them; the mod test asserts every run uses it.

## [0.30.1] — 2026-12-11 — Gateway refusals named for what they are; QC deferred minors closed

- **Fix:** when the gateway will not give a per-key figure, the panel and `keys` now say why
  more precisely. A refusal that names the route or `/user/info` is the route policy, even
  in other wording. Any other refusal, such as an auth error, reads "the gateway refused
  /user/info"; its own text is never shown, because an auth error can quote a key. A
  response in an unknown format lists only its top-level field names. Before this, all of
  these read "not a /user/info answer".
- **Tests:** these close the deferred minors from the 0.29 QC milestones. The retired
  shared-scope model is pinned by scanning `bin/` and `hooks/`, and `report --scope` stays
  rejected. `report --combined` is tested through the real `collect()`. `session-info` is
  tested to use the newest cost-state and effort record.

## [0.30.0] — 2026-12-10 — floor pass: every entry point is a door through the rtc door kit

### Changed
- `bin/cost-tracker` is now a POSIX sh door wrapper; the Python CLI moved to
  `bin/cost-tracker.py`. `bin/ct-door` wraps every Python entry point: at the base floor
  (no Command Line Tools) a hook prints one reason on stdout and exits 0, an interactive
  CLI prints one reason and exits 1; on a TTY the CLI offers the private uv-fetched Python
  once per session. The SessionEnd hook now runs through `bin/ct-door --hook`.
- `lib/door/` vendored (`door-kit vendor`); `door-kit check` gates drift. The portable build
  carries the door files and rewrites the hook path `bin/` → `scripts/`.
- `tests/test_doors.sh` probes every door at the base floor (`floor-sandbox.sh macos
  --probe`) and asserts WORKS/REASON — never CRASH, never SILENT.
- README gained `## Requirements and floor` with the door table and the root-free routes.

## [0.29.1] — 2026-12-10 — A test's temp ledger can no longer rewrite the live estimate

- **Fix:** after installing 0.29.0, `cost-tracker keys` showed "of which no key known $161.27
  (estimated)", which counted every key's spend a second time. Cause: `tests/test_statusline_free_api_band.sh`
  ran the real renderer with a temp, EMPTY ledger but the real config dir. Its detached
  `--refresh-estimate` saw no covered sessions, estimated every transcript of the day, and wrote
  the result into the live `estimate-cache-v2.json`. This also explains the unreproduced $73.30
  read earlier that day. The cache key now records the ledger and history it was computed from,
  so a cache built from another ledger is never served (the reader shows `pending` and
  refreshes). The test now uses its own config dir and does not fork.

## [0.29.0] — 2026-12-10 — Every surface counted on its own key; cost panel works again

- **Cost panel works again.** It read the old statusline shape and left `read()`/`update()`
  unawaited, so it showed "no snapshot available" and never refreshed. It now reads the per-key
  statusline data, awaits every atom, and never divides the all-keys total by one key's cap.
- **Desktop Code-tab and Cowork spend counts on the desktop's own key.** Cowork host transcripts
  (`Claude-3p/local-agent-mode-sessions`) are read; message ids are deduped across files (VM
  re-adoption copies counted once); the desktop key is found through the helper-script
  credential kind (the keyswitch state label), never a dormant static key. These rows are
  labelled **estimated**, and the panel shows each estimated slice and any "no key known" share
  inside the total, not stacked on top of it.
- **Known limitation:** if the desktop key is switched mid-day, that day's whole desktop estimate
  lands on the key that is current at read time.
- **Authoritative per-key spend from the gateway** where the key may read it: `bin/gateway_spend.py`
  reads LiteLLM's `/user/info` (cache-only readers, detached refresh). The cap verdict is
  max(ledger floor, gateway). A key limited to `llm_api_routes` is refused there (403
  `{"detail": …}`); the panel and `keys` then say "gateway figure unavailable: … — floor only"
  instead of dropping the column silently.
- **Codex:** spend on a REGISTERED key now counts as estimated on that key; an unregistered hint
  stays inferred. The 2026-12-07 overshoot was not Codex: a replay shows Codex $0 that day, and
  the cause was the untagged-prefix backfill moving spend between keys.
- **Bare family alias** (`claude-sonnet`) prices as the newest known version.
- **New `session-info` command + panel session block**: model, context, effort, session $,
  lines and git branch, read from the transcript, matching what the status line prints. A field
  the surface cannot supply is omitted and named ("not on this surface: …"), never shown as 0.
- **Removed** the retired shared-scope snapshot (`budget-scopes`); per-key budgets replaced it.
  `report --combined` (Codex) is unchanged.
- The estimate cache moved to `estimate-cache-v2.json`, so an older installed copy cannot feed
  this one a cache without per-key fields.

## [0.28.1] — 2026-12-09 — Archive retry never duplicates rows; undecodable history rows quarantined

- **Fix:** if the trim appended the dropped head to the archive but the following `mv` of the
  live log failed, the next trim archived that head AGAIN (measured in a test: 5,002 duplicated
  rows after one failed `mv`). The trim now keeps a high-water mark (`cost-ledger-history.log.archived`,
  the last row ever archived) and archives only rows after it, so a retry is idempotent.
- **Fix:** history rows were decoded with `errors="ignore"`, which deleted a corrupt byte INSIDE a
  field — `1\xff2` read as `12`, a plausible wrong figure (and a damaged session id became a
  phantom session). The live log and the archives now decode with `errors="replace"`; any row
  containing U+FFFD is quarantined (`bad-bytes`), and `keys --reconstruct` warns how many it skipped.
- Both from the 0.28.0 out-of-family QC review (findings #2 and #5).

## [0.28.0] — 2026-12-08 — History trim archives instead of deleting; reconstruct reads archives; append/trim race locked

- **Feature:** the history-log trim no longer deletes its dropped head. It appends the head
  to a gzipped UTC-monthly archive (`cost-ledger-history-YYYY-MM.log.gz` next to the log,
  capped at the newest 12 files ≈ 14 MB at ~40 KB/day) BEFORE shrinking the live log — and
  the live log shrinks only if that append succeeded, so a failed archive write never loses
  rows. Rows older than ~4 days are recoverable again instead of gone.
- **Feature:** `keys --reconstruct --since` reads the archives it needs (oldest file first,
  then the live log as ONE stream, so a session spanning the archive/live boundary is not
  double-booked) and prints `note: history starts <day>` when `--since` predates all kept
  history. The statusline path never opens an archive; renders stay sub-second.
- **Fix:** a row appended between the trim's line count and its head/tail fell in the gap and
  was lost — a window the pre-archive trim never had (milestone-QC finding). The history
  append and the trim now share a lockdir mutex (`mkdir` is atomic; flock is not installed on
  macOS; a lockdir older than 2 min is stale and removed). T4: 6 concurrent renders conserve
  every seed row, 13/13 checks over 8 consecutive runs.
- **Fix:** an unreadable/torn archive is skipped with a stderr warning instead of silently —
  its rows were trimmed out of the live log and would otherwise vanish from reconstruction.
- Tests: `tests/test_history_archive.sh` 13/13, `tests/test_history_archive.py` 5/5; 10
  proposed mutations each applied and proven RED before restore.

## [0.27.3] — 2026-12-08 — Carry-in stream continued after a history trim; subagent refusals found

- **Fix:** the history log trims itself to its newest 20000 lines (~4 days at today's
  render rate), so a long-running session's first SURVIVING row can sit mid-lifetime. Its
  carry-in seed (the baseline) was skipped by pid-tagged rows, which restarted the stream at
  0 and booked the session's whole lifetime to the log's first day — 2026-12-05 showed
  Org-Code4 $238.41 and Org-Code $110.54 (both over the $40 cap) before the fix,
  $35.27 / $36.45 after. Legacy untagged rows already did this right.
- **Fix:** gateway refusals inside subagent transcripts
  (`<proj>/<sid>/subagents/[workflows/<wf>/]agent-*.jsonl`) were never read; each is a
  refusal of the PARENT session and now anchors it in `keys --reconstruct` (4 were missed).
- Docs: removed a duplicate `## [0.20.13]` heading that held only the bump placeholder.

## [0.27.2] — 2026-12-08 — Render-gap refusal anchors a key-switch gap to the old key

- **Fix:** `keys --reconstruct` booked spend from a render gap that spans a key switch to the
  NEW key. A history delta covers `(prev_ts, ts]`; a same-session gateway refusal strictly
  inside that window proves the old key was still billing, so the delta is now anchored to
  the refusal's key (basis `refusal-gap`), exempt from the closed-key cap because the spend
  preceded the kill. With no refusal in the gap nothing changes (spec §5.3 resume cases).
  Measured on 2026-12-08: Org-Code3 $20.13 → $39.40 list (×1.10 = $43.34 vs the gateway's
  $43.36), Org-Code $50.71 → $31.43, and the false over-cap violation is gone.
- History deltas (`deltas_out`) now carry `prev_ts`, the stream's previous row.

## [0.27.1] — 2026-12-08 — Fix-forward from the 0.27.0 review angles: sourced-resolver arg leak, Python 3.9 floor, margin axis, ts normalisation

- **Critical:** sourcing `bin/ct-python.sh` ran its argument parser with the CALLER's
  positional params, so `cost-ledger-capture.sh`'s `set -- <ledger fields>` made every
  cloud statusline render after a session's first `exit 2` with a blank statusline and
  no ledger/history write. The resolver now skips all arg handling when sourced
  (`CT_PYTHON_SOURCED=1`); pinned by a new `test_budget_ledger.sh` case (second cloud
  render with the sibling shipped) and a shell-suite case.
- The resolver floor is Python **3.9** (not 3.11): the vendored-tomli layer makes the
  code 3.9-safe (the 3.9 suite is green), so a 3.9-only PATH renders the cost line
  instead of a notice; the notice now reads `needs Python 3.9+`.
- Free/local sessions surface the resolver notice on the spend line instead of silently
  dropping the savings segment; the stderr capture uses `mktemp` (no guessable `/tmp`
  PID path) with a notice fallback when `mktemp` fails.
- `_record_premature_margins` records the margin on the gateway axis
  (`cap − by_key × markup`) — the axis the early-kill warning compares on — under an
  exclusive lock with read-merge-write, so concurrent renders/`cap --learn` no longer
  lose each other's `cap.json` writes.
- `is_premature` and `key_reconstruct` compare timestamps as parsed datetimes
  (`_norm_ts`/`_dt`): fractional transcript timestamps vs second-precision ledger `Z`
  no longer misorder a real wall as premature (or vice versa).
- The early-kill recency window is a real 600-second datetime window (a session pair
  straddling UTC midnight still counts).
- Keys with only inferred (Codex) spend render as `$0.00` rows with "of which inferred"
  — visible in `keys`/report, never cap-compared.
- `toml_compat.load_file` degrades non-UTF-8 Codex configs to None exactly like 0.26.2,
  and the `TomlUnavailable` reason prints once to stderr (surfaced by the statusline's
  skip-reason capture).
- `--help`/env docs: `statusline-render.sh --help` lists `COST_TRACKER_PYTHON` and
  `COST_TRACKER_STATUSLINE_KEYS`; `cost-ledger-capture.sh` gains `--help` and parses
  args before the stdin read (unknown flag → exit 2 + usage).

## [0.27.0] — 2026-12-08 — Premature refusals told apart from the real wall; the statusline survives Python 3.9

### Premature refusals (early budget kills under one shared key)
- A refusal followed later the same UTC day by further spend on the same key hint is
  **premature**: key rows and the statusline render `early refusal — key still in use by
  <n> session(s)`, never walled / `CAP REACHED` (`is_premature`, `refusals_on` gains
  `premature`/`serving`). The "LOWER bound" comment is corrected: under concurrency a
  refusal's `Current cost` can OVERSTATE spend.
- `gateway_totals(..., deltas=...)` excludes premature refusals, so `calibrate` /
  `--learn-gap` never take a premature-only day as a $40 reference; `cap --learn` is
  unaffected (the cap figure is correct). `key_reconstruct` rule 1 closes a key only when
  no later same-hint delta exists that day (otherwise the refusal is an anchor only).
- Early-kill warning: ≥ 2 sessions on one hint in the last 10 min and the key's day total
  within the margin of the cap appends "Several sessions are using this key close to its
  limit…" to the statusline. Margin = largest observed `cap − key day total` once ≥ 3 are
  recorded in `keys.json` `premature_margins`, else `COST_TRACKER_EARLY_KILL_MARGIN_USD`
  (default 3.0; invalid aborts loudly).
- Inferred/outside (e.g. Codex combined) spend no longer inflates the gateway-axis figure
  the cap is compared against — the 2026-12-07 report of `$46.18/$40 CAP REACHED` on a key
  the gateway capped at $40.9990 is fixed at the source.
- Five resume-attribution regressions from spec §5.3 are pinned
  (tests/test_premature_refusals.py; mutation-verified: reverting the restored-stream
  start turns one RED).

### Statusline survives Python 3.9 (user-reported: the cost line silently vanished)
- One resolver (`bin/ct-python.sh`, sourced by `statusline-render.sh` and
  `cost-ledger-capture.sh`): `$COST_TRACKER_PYTHON` if set (not executable or < 3.11 →
  visible notice naming the variable), else the first of Homebrew `python3`,
  `python3.15`…`python3.11`, `python3` on PATH reporting >= 3.11; none → the TODAY segment
  reads `cost-tracker: needs Python 3.11+ (found <version>)` instead of nothing.
- cost-tracker's own stderr skip reason is surfaced as the segment instead of `2>/dev/null`.
- Root cause: the only 3.11-only API was the top-level `import tomllib` in the two Codex
  readers. `bin/toml_compat.py` now resolves tomllib → vendored pinned tomli
  (`bin/_vendor/tomli/`, 2.5.0, MIT LICENSE + PIN sha256-verified against PyPI) → one
  `TomlUnavailable` (readers return None, reason recorded once per process). The readers
  import it lazily, the portable build ships `scripts/_vendor/`, and the suite runs under
  Python 3.9 with the Codex probe working.

## [0.26.2] — 2026-11-30

### Fixed — hermetic test scrub covers credential-like env vars
- `tests/helpers/hermetic_env.inc` now also unsets `COST_TRACKER_CODEX_TOKEN` and
  `OPENAI_API_KEY`, which `bin/shared_costs.py:396` reads via the provider's settings
  `env_key` — they fell outside the `ANTHROPIC_|CLAUDE_|LA_` pattern that derives the list,
  so an ambient value leaked into child processes. `test_budget_ledger.sh` pins the scrub
  with a child-process check (mutation-verified).

## [0.26.1] — 2026-11-30 — Shellcheck-clean shell code; the statusline renderer drops six dead jq spawns

- **The statusline renderer runs under any POSIX `sh`.** `_url_in_free_api_band` used `local`,
  which ksh93's `sh` does not have; its body is now a subshell, so its variables stay scoped
  without `local`. Same result as before on all eight probe URLs under sh, dash, bash and zsh,
  and it now also works under ksh.
- **Six never-read identity fields are no longer extracted.** On every free-lane render the
  renderer spawned `jq` for the session emoji, provider, backend, role, thinking mode and
  evidence, and nothing read any of them; those spawns and their fallback assignments are gone.
- **A test's failure message reported the wrong exit code.** `test_budget_ledger.sh`'s
  unrecognised-flag check printed the `[` test's status (always `exit 1`) instead of the
  script's; it now captures the code first.
- `shellcheck -S warning` reports 0 findings across every shell file in the repo (was 24):
  deliberate word splits and literal `~` strings carry a directive saying why, one `ls | grep`
  count became a `find`, and two never-read test variables are gone.

## [0.26.0] — 2026-11-29 — Per-key truth: a restored counter is not new spend, per-key figures are labelled floors

- **A resumed session's restored counter is no longer booked as new spend.** `claude --resume`
  can restore the session's cost counter to a value from an EARLIER day (session `f3f3e6f2`,
  2026-11-29: back to $38.06, a mid-stream value of 11-28, while today's stream on the old key
  stood at $77.06). The counter-stream reader read that as a fresh counter starting at 0 and
  booked all of it to the NEW key, so the statusline said `key4 $50.11/$40 CAP REACHED` with
  about $8 really spent on it. A process whose FIRST history row sits between 0 and the
  carried-in baseline is now read as restored and its stream starts there (21 of 21 measured
  in-session restarts render 0 first or restore an earlier value). On this machine's history
  only 2026-11-29 changes, by exactly $38.06 on that one key.
- **Unknown live key: `key unknown`, no cap verdict.** When the statusline cannot resolve the
  key this session pays with, it lists every key's figure under `key unknown` with no
  denominator and no `CAP REACHED`; a cap verdict is only ever said of the key in use.
  `COST_TRACKER_STATUSLINE_KEYS=all` still shows every key against its own cap.
- **Per-key figures are labelled as a floor, with the gateway's own figure beside them.**
  `report` and `keys` print each key's spend from THIS machine's ledger, which cannot see other
  clients on the same key (Codex, another machine; M4m 2026-11-25: $2.72 here, refused at
  $40.02). Where a key was refused today, its `Current cost` is printed beside it and is the
  cap verdict. Both surfaces now share one renderer and are on the gateway axis
  (list × markup), like the statusline; `keys --json` adds `markup` and `refusals_today`.
- **The "keys appear to share one budget" inference is gone.** It read exactly that missing
  data as a pooled cap, contradicting the per-key caps verified 2026-11-24, and dropped every
  denominator. `shared_budget` is removed from `report --json` / `keys --json`
  (`key_refusals` replaces it).
- **A resume no longer writes a quarantined ledger line.** The capture wrapper split the
  previous ledger line positionally, so its trailing `k=<hint>` posed as the local phantom
  (field 4) and fired the local→cloud zero-carry on every cloud→cloud resume, writing
  `<day> <cum> <base> k=old <phbase> k=new` — two `k=` tokens, quarantined (105 times
  2026-11-25..29). The token is stripped before the split. With that line now valid, a
  NON-local zero ledger line no longer overrides history's figure for the day either.
- `k=bbbb` (Org-Code2) rows were reported as unattributed in 0.22.0; re-checked on the
  2026-11-25 data, they resolve to Org-Code2 ($32.01) since an earlier release.
## [0.25.2] — 2026-11-29 — The budget warning measures a per-key cap against the session's own key; shell suites are hermetic to the lane

- **Budget tally, per key.** The SessionStart/Stop warning summed every key's spend today and
  compared that total with the current key's cap, so a session on a fresh key could read
  "101% used" (2026-11-28) or "239%" (2026-11-29) while its own key was nearly untouched. When the
  gateway cap is per key, the percentage and the headroom are now measured against the session
  key's own slice (`k=` last-4 in the ledger), and the line lists every key's row; unattributed
  spend is shown but never charged to the current key. Without per-key rows, or for a
  shared-scope snapshot, the aggregate keeps its old meaning.
- **Tests no longer depend on the session's lane.** `test_ledger_pid_tag.sh` case D4 failed inside
  a free session (localhost `ANTHROPIC_BASE_URL`) and passed from the gateway shell. Every shell
  suite now sources `tests/helpers/hermetic_env.inc`, which scrubs the lane and session variables
  the code under test reads; a test that needs a lane sets it explicitly.

## [0.25.1] — 2026-11-28 — The status line recognises free sessions on the widened free-agents proxy band

- free-agents 0.67.0 widens its LiteLLM proxy band from 4141–4151 to 4141–4190. The statusline's
  legacy endpoint fallback no longer matches the literal `414[1-9]|415[01]`: it reads the port
  from a localhost / 127.0.0.1 `ANTHROPIC_BASE_URL` and classifies `free_api` when
  `${LA_REMOTE_PROXY_PORT_MIN:-4141} ≤ port ≤ ${LA_REMOTE_PROXY_PORT_MAX:-4190}` (the free-agents
  launcher exports both). The LOCAL arm (8000–8010) still wins first; gateway URLs never count.
  No dependency on free-agents being installed — without the variables the fallback range applies.
- Ships BEFORE free-agents 0.67.0 on purpose: the fallback also covers today's band, so a session
  on 4152+ is never shown as ❓ unknown.
- Tests: `tests/test_statusline_free_api_band.sh` (11 checks, red before; mutation hi 4190→4151
  turns 3 cases red); `test_statusline_render.sh` 113 passed.

## [0.25.0] — 2026-11-27 — The status line shows the current key, shortened; reconstructed days survive untagged ledger lines

- **The status line shows only the key this session pays with** by default. `COST_TRACKER_STATUSLINE_KEYS=all` lists every key used today; `cost-tracker keys` and `/cost-today` show them on demand. An unknown current key (local lane, unprobeable app) falls back to all, and an invalid setting renders a visible warning instead of a silent default.
- **Similar key labels are shortened on the status line.** A prefix shared by every label becomes `key` (`Org-Code4` / `Org-Code-M4m` / `Org-Code` → `key4` / `key-M4m` / `key`); bare hints and labels with nothing in common are unchanged.
- **A key at $0.00 is left out of the status line** unless it is the current key.
- **Fixed: an untagged live ledger line no longer drops history's per-key split.** A ledger line written before per-key tagging won the merge and discarded the split — overlay corrections included — so the day read as all-unattributed (measured 2026-11-27: 8 sessions, $111.25 on 2026-11-24). Spend the ledger line shows beyond history's split stays unattributed.
## [0.24.0] — 2026-11-27 — Per-key attribution you can trust after a key switch, route-scoped caps, and hindsight reconstruction

- **A resumed session is split across the keys that actually paid.** The fast path (`keys`, statusline renders) now reads the history log too. Before, it read only the overwritten per-session ledger line, so a session resumed under a new key booked its whole day to that last key (measured 2026-11-26: one key at $51.46 on the fast path vs $24.02 from history).
- **"shared budget suspected" no longer fires on an old refusal.** The pooled-budget check compares only refusals from the same UTC day; a 2026-09-02 refusal had been compared with today's spend and dropped every per-key denominator.
- **A cap is inherited only within one login route.** A key with no refusal of its own shows, marked `≈`, the newest refusal's cap among keys on the same gateway host (now recorded per key in `keys.json` by the capture probe); a key on another route, or with no known route, shows no denominator. No cap value is built in anywhere (guard test).
- **`cap --learn` keeps the rest of cap.json.** It used to overwrite the file wholesale, dropping the hand-set fee, the measured gap and `connection.host_map`; learning now merges per key (newest refusal wins, a refusal whose transcript was pruned is kept). A contract-1 `cap.json` re-learns once on the next non-statusline run.
- **New: `cost-tracker keys --reconstruct --since YYYY-MM-DD [--until …] [--write]`.** Re-attributes past days per key from the gateway's own refusals: a refusal at/over the cap closes that key for the UTC day (overshoot allowance = 5% of its own cap), anchors the session window that led to it, and overrides a contradicted tag; an untagged or contradicted stretch takes the single open key a concurrent session was billing, else stays unattributed; a key over its cap is reported as a violation, never clamped. Dry run by default (before → after table); `--write` stores `key-corrections.json` (backed up first, other days kept), which every report applies on top of the raw history as `≈ inferred`. The history log is never edited. Override path: `COST_TRACKER_KEY_CORRECTIONS` (set but missing → exit 2).
- **Cloud-provider flags follow Claude Code's own reading.** `CLAUDE_CODE_USE_VERTEX`/`_BEDROCK`/`_FOUNDRY` count only as `1`/`true`/`yes`/`on`; a leftover `"0"` from an abandoned trial was read as ON and priced a gateway session at list with no knowable limit. With a flag ON, a KNOWN gateway host at `ANTHROPIC_BASE_URL` (registry, host_map, cached price table) still resolves as the gateway; an unknown host stays cloud-provider.
- Tests: `test_budget_ledger.sh` and `test_statusline_render.sh` scrub the caller's cloud-provider flags (16 checks failed whenever one was set).
## [0.23.1] — 2026-11-26 — Fix-forward: restore-to-point no longer books phantom spend; inferred split survives the ledger merge

- A history row whose cumulative exactly equals an existing counter stream's last value (same day, or with a shown carry-in) is a restore-to-point with delta 0, decided BEFORE the 15-minute alive window. Before, a recently-updated lower stream could be continued instead, booking a phantom delta equal to the gap between the streams (measured on a live 2026-11-25 session: two restore rows over-booked the day; synthetic example: rows at 10, 5, then 10 again reported 20 instead of 15).
- `_merged_records` now carries the history group's `key_split_inferred` onto the ledger-won record, so `by_key_inferred` (`keys --json`, statusline `≈ inferred`, report `of which inferred`) is populated for sessions that also have a live ledger file.

## [0.23.0] — 2026-11-25 — Counter-stream recovery: a mid-day counter reset no longer floors the day when history has the rows

- History rows may carry a trailing `p=<pid>` token (field 8, order-free after field 6) naming the owning claude process, found by walking up to 4 parent hops from the capture wrapper. The ledger file is unchanged; old readers ignore trailing tokens. A non-numeric `p=` quarantines as `bad-pid`, an unknown trailing token as `bad-token` — never silently dropped.
- `read_history()` reads each (session, day) group as monotone counter streams: pid-tagged rows continue their process's stream exactly; untagged legacy rows pick the best stream by a 15-minute liveness window, an exact-restore rule (a previously seen cumulative starts a new stream with delta 0) and a fresh-counter rule. The day's spend is the sum of every stream's growth on that day, so a resumed or relaunched counter's pre-reset spend is recovered instead of discarded (synthetic example: rows at 10 then a fresh counter at 2 now report 12, not `2*`). A first row with a carried-in baseline seeds a dead stream, so the carry-in is never double-booked.
- `*` now means "reset seen and NO history rows to recover it" — ledger-only sessions keep the old floor semantics. Recovered resets show in `doctor` as `RESET (recovered from history)`; report/doctor no longer print FLOORS for them.
- Untagged same-stream, same-day spend that precedes the stream's first tagged row is attributed to that key and labelled inferred: `(≈$X inferred)` on the statusline, `of which inferred $X` in the report, `by_key_inferred` in `keys --json`. Inferred spend is never shown as observed and never crosses streams or days.
- `budget-tally`'s SessionStart warning now reads cost-tracker's merged history+ledger figure (the sibling CLI is found by walking `__file__` through symlinks); on load failure it falls back to the ledger-file read and the warning says `(ledger-file floor)`.

## [0.22.0] — 2026-11-25 — Per-key budgets: each key against its own cap, never mixed

- Ledger rows carry the paying key's last-4 hint as a trailing `k=` token (append-only; old readers ignore it), probed read-only from each app's own config and paired with the gateway's base URL — an allowlist, never key shape, so a key under api.openai.com is never tagged as a gateway key. A session that rotates keys mid-day splits the day across both keys.
- `cap.json` is contract 2: one learned cap per key hint, newest refusal per key wins (`Team=` never a per-key denominator); `cost-tracker cap --record "<pasted refusal>"` records a refusal you saw; a key with spend but no refusal shows the newest sibling cap marked `≈`; a pooled-budget regression (refusal cost far above a key's own ledger spend, or identical quoted costs) is flagged and per-key headroom stops being shown as real.
- The statusline, report and the new `cost-tracker keys --json` show every key used today against its own cap (`today: Code4 $19.40/$40 · M4m $40.02/$40 CAP REACHED`), with an explicit `unattributed` line for legacy rows and unprobeable apps — never folded into any key's figure.
- The legacy team-shared scope is retired by a visible, idempotent migration (rewritten `budget-scopes.json` + `migrations.log`).
- A full key printed in a refusal's parentheses is collapsed to the last-4 hint and redacted before it can be stored or printed. Key identity is the last-4 hint everywhere; no full key value is read beyond that slice, logged, or committed.

## [0.21.5] — 2026-11-23 — Restored-cloud resume no longer re-books yesterday; INCOMPLETE scoped to the period

- Fix the local→cloud re-anchor in `cost-ledger-capture.sh`: when a session resumes on the gateway and Claude Code restores the frozen cloud cumulative (the local stretch's phantom is smaller than that cumulative, so it cannot contain it), the baseline already in force is kept. Before, `phantom − frozen + base` dropped it to the phantom and booked the whole pre-switch lifetime to the new day (measured 2026-11-23: $33 of 11-22 spend shown as today, `today: $43.83/$40`). Logged as `local->cloud-restored`.
- An empty `$(date)` no longer writes malformed rows: the history/transition timestamp and the UTC day are taken once and retried once; still empty → that render's log line (or ledger write) is skipped instead of shifting every column (58 quarantined rows, 2026-11-19..22).
- Quarantined records are scoped to the reported period: a malformed row whose UTC day is recoverable and outside the period no longer marks it INCOMPLETE. `doctor` still lists every quarantined record.
- The statusline segment drops the `(INCOMPLETE)` label (user decision); coverage stays stated in `report`, the cost panel and the SessionStart line.

## [0.21.4] — 2026-11-22 — Cost panel pane mod (no MCP server), seat-aware desktop launch

- Add a dedicated cost panel as a pane mod (`/cost-panel`, hooks/cost-panel-register.tsx): renders the same cached shared-scope snapshot as the statusline, CLI and budget-tally warnings, with cap-reached/INCOMPLETE/stale states, per-host subtotals and diagnostics. No MCP server is created for the plugin; the pane reads the snapshot via the read-only shared_snapshot.py inspector and refreshes through the bounded single-flight producer, only while mounted. View-model tests run via node --test in the ship gate.
- Seat-aware launch: the pane opens on by default in the desktop apps (session.start surface=desktop; widget seats get a one-line glance) and stays optional in the terminal TUI (opens only via /cost-panel).

- Cost panel pane mod (no MCP server), seat-aware desktop launch

## [0.21.3] — 2026-11-21 — Shared-key budget snapshot and legacy-coverage hotfix

- Hotfix the shared combined estimate: legacy-only Codex days and trailing legacy intervals of a session are no longer suppressed by a later native day; native records stay authoritative for covered intervals and any suppressed overlap is flagged INCOMPLETE instead of vanishing. Cumulative legacy deltas are anchored on native responses so mixed transcripts are not double-counted.
- Add one cached shared budget snapshot (`cost-tracker/shared-snapshot/1`) per configured scope and UTC day: `report --combined` produces it, and the ordinary `statusline --fast`, `statusline --combined --fast` and the budget-tally warnings consume the same generation, labelled `shared` / `(INCOMPLETE)` / `(stale)` / `CAP REACHED`. The fast path never imports or scans; a detached single-flight `--refresh-shared` worker keeps the cache fresh. Scope config: `budget-scopes.json`; explicit unknown `--scope` fails loudly.
- Add `bin/shared_snapshot.py` (read-only cache inspector, `--help`), tests for the snapshot contract, render/warning assertions, and rebuild the portable package including the new module.
## [0.21.2] — 2026-11-19

- Price Codex GPT usage from the gateway model/info rows verbatim, including context and service tiers. Do not apply the Claude-derived regional markup to canonical GPT prices.
- Preserve the canonical price-table URL and basis across cache refreshes and failed probes, and expose them in combined reports. Keep Claude gateway inference separate; invalid inferred markup cannot discard valid GPT prices.
- Add direct-price, custom-price and source-preservation regressions; rebuild the portable package.

## [0.21.1] — 2026-11-18

- Apply the learned regional gateway markup to GPT base token rates once, matching the Claude pricing axis. Reject invalid cached markup with an incomplete pricing diagnostic.
- Display both hosts' gateway factors. When Claude connection credentials are absent and Codex resolves to one priced gateway, expose the inferred Claude factor and keep coverage incomplete; retain explicit Claude credentials and already adjusted totals.
- Rebuild the portable package and add regressions for markup parity, invalid factors and explicit Claude connections.

## [0.21.0] — 2026-11-18

- Add opt-in shared Claude Code/Codex daily accounting to report and statusline, with separate host columns and a numeric combined estimate.
- Import native responses transactionally into the existing ledger directory; deduplicate imports/resumes and retain explicitly incomplete legacy CLI estimates.
- Preserve GPT endpoint prices, context and service tiers in the existing price cache. Expose coverage, UTC refresh time, inferred endpoint scope and unverified key membership. No live wiring or provider changes.
- Include the shared module in the portable package; retain existing Claude-only API contracts.

## [0.20.14] — 2026-11-16

### Docs — restored the 0.20.13 version heading; backfilled its release notes

- The 0.20.13 CHANGELOG section shipped without its `## [0.20.13] — 2026-11-16`
  heading (a "duplicate header" cleanup deleted the version heading itself — the
  version-consistency gate matches exactly that top heading) and the published GitHub
  release body was the bump tool's "(release notes go here)" placeholder. Heading
  restored in place; the release body corrected via `gh release edit`. No code
  changes; portable/ rebuilt at 0.20.14 for consistency.

## [0.20.13] — 2026-11-16

### Changed — SKILL.md back under the 1500-word budget (was 1956)

- The 2026-08-10 membership incident, the resolved gateway undercount history, and
  three long prose bullets moved to `docs/history-and-incidents.md` (linked in place);
  imperative rules and tables stay. Every removed paragraph is in the docs file and in
  the commit diff. Suite 303/303 + portable freshness + version consistency.

## [0.20.12] — 2026-11-15

### Added — Phase 5 Wave C: committed portable package (COORDINATION C1/C2)

- New `scripts/build-portable.py` (from the reviewed pilot pattern) generates the committed
  `portable/` package: same-name manifest, skill + slash command, the SessionEnd hook, and
  the CLI + its SourceFileLoader sibling modules (cost_connection, budget-tally,
  proxy_prices, menu) moved bin/ -> scripts/ byte-identical — the CLI resolves them from its
  own dir, which is scripts/ in the portable layout. PATH-command references in the docs
  (cost-tracker/budget-tally) are rewritten to the scripts/ invocation, inside fenced sh
  blocks and backticked mentions; prose name mentions are left alone. Host-only files
  (statusline wrapper, capture shim, shim resolver, changelog tooling, install/) stay out.
  Emits PORTABLE-BUILD.json (haiggoh-portable-build/1) + deterministic dist zip.
- tests/test_portable.py pins freshness, same-name manifest, no bin/, the byte-identical
  move + doc rewrite, closure, C2 schema, zip, and a functional check that the portable CLI
  lists its subcommands from the portable root.

## [0.20.11] — 2026-11-14

### Changed — statusline line 1 shows the model's human name in free sessions (user)

- Line 1 showed the resolver's raw `actual_model_id` (`mistral-large-4-1t-a52b`). It now shows
  `actual_model_display`, which free-agents 0.58.2+ sets from the model registries ("Mistral
  Large 4 (Le Chonk)", "Labs-Diffusion 3B 4-bit"). Against an older free-agents the display is
  still `<alias> → <id>`; then — and when it is empty or `unknown` — line 1 keeps the id, so
  updating only one of the two plugins never makes the statusline worse.
  `tests/test_statusline_render.sh` pins both (stub resolver; the two new-name checks failed
  before the change).

## [0.20.10] — 2026-11-13

### Fixed (desktop-migration FLEET Phase 1 P0: menu/argv/skill contradictions)

- **The menu's report action works again.** It composed `["report", "today"]` — a positional
  period the report parser has never accepted — so EVERY menu report died with
  `unrecognized arguments: today` (argparse exit 2), while the suite stayed green: the unit
  test pinned the broken argv and the end-to-end pty test asserted only the echoed command
  string, never the outcome. The action now maps the period word to the flag the parser
  takes (`report --today/--week/--month`), an unknown word aborts the action with the
  accepted words instead of building an unparseable argv, and the echo teaches a command
  that actually pastes. The end-to-end test now asserts the OUTCOME (the table prints, no
  "command exited" line).
- **The skill no longer teaches commands that do not exist.** SKILL.md's quick block listed
  `cost-tracker today` (invalid choice — probed), and three more spots used the pre-0.12
  vocabulary (`markup`, `--learn-markup`) as if current. Now: `report --today`, `fee`,
  `calibrate --learn-gap` (the pre-0.12 alias noted once). New `tests/test_skill_consistency.py`
  guards it mechanically: every backticked `cost-tracker <sub>` in SKILL.md and
  commands/cost-today.md must be a real subcommand (extracted from the CLI's own --help),
  and no taught surface may use the positional period form.
- Installer/shim surfaces checked and clean: shim-template.sh forwards all arguments (its
  documented contract), wire-statusline.sh untouched; the CLI's own provenance strings and
  README already used the current vocabulary.
- **Cross-family review round (Gemini 3.8 Flash) fixes:** the consistency guard now scans
  FENCED CODE BLOCKS, not just inline backticks — the first cut required a leading backtick,
  which excluded the very fence where the original `cost-tracker today` bug lived (proven
  both ways: a planted fenced invalid command passed the old guard and fails the new one);
  the troubleshooting step points at `connection` (limit, fee, gap) rather than `fee`
  (published fee only — on a gap-only machine `fee` prints 1.0 and misreads as "no factor");
  the gap vocabulary replaces the last "markup" wording on the normal-account line; the
  period prompt accepts the flag form it echoes (`--week` == `week`); the --help choices
  regex tolerates digits, hyphens and wrapping.

## [0.20.9] — 2026-11-05

- The negative half of the rc-surfacing pin: a dispatch returning 0 prints no "command exited" line (the over-eager `if True:` mutation now fails). No production change — tests only.

## [0.20.8] — 2026-11-04

### Added — 💸 interactive menu (menu-restyle batch, user spec 2026-11-03)

- `cost-tracker menu` (and a bare `cost-tracker` on an interactive terminal) opens a
  csl-branded selector — 💸 Cost Tracker header — for the six routine subcommands
  (report, cap, connection, fee, calibrate, doctor). Every command is echoed as a
  pasteable `$ cost-tracker …` line before it runs; the menu never touches the ledger
  except through those ordinary commands.
- The menu only opens when both stdin and stdout are a terminal — piped, scripted and
  hook invocations behave exactly as before (pinned byte-parity) — and
  `COST_TRACKER_NO_MENU=1` (or `true`/`yes`, case-insensitive) forces the plain CLI
  everywhere. `^D` (and `^C` at the menu's own prompts) backs out of an action, never
  half-runs one — a ^C during a dispatched command ends the process, as it would without
  the menu.

## [0.20.7] — 2026-10-31

### Changed
- The plugin description (plugin.json, and the marketplace listing it feeds) is rewritten to describe
  the plugin's full current capabilities.

## [0.20.6] — 2026-10-30 — tone amendment: the ⚠️ warning stands alone

### Changed
- The daily-cap WARNING line drops the 💸 mark: at the moment the budget actually runs out,
  the whimsical flying-dollar emoji reads as mocking the user (user amendment 2026-10-30).
  The plain `⚠️ WARNING — N% of daily cap used:` is the whole message there. 💸 stays on the
  plugin's other credit moments (reconcile diagnostics, /cost-today attribution, manifest,
  README) — the statusline remains out of scope, unchanged.
- test_branding_marks.py: the warn pin is now `⚠️ WARNING …` exact AND pins 💸's absence on
  that line; the docstring records the tone rule.

## [0.20.5] — 2026-10-29 — review follow-up: one string, stronger pins

### Changed
- The /cost-today attribution and the SKILL.md branding line now prescribe the same exact
  string (`💸 cost-tracker:`), removing the cost-today-vs-cost-tracker disagreement the
  independent final review (DeepSeek V4.1 Flash dispatch) flagged.
- Tests tightened: the warn-line pin runs through the computed figure, the routine pin through
  its exact stable prefix, and a new source-level pin asserts the statusline wrapper carries
  no mark at all (user decision 2026-10-28). All three mutation-checked.

## [0.20.4] — 2026-10-28 — 💸 the mark leads the credit moments

### Changed
- Branding: the daily-cap WARNING line now leads with 💸 — its credit moment, the instant the
  budget genuinely needs attention (user decision 2026-10-28). The routine tally line, the
  free-lane line and the statusline stay unbranded; the SessionEnd reconstruct diagnostic also
  carries the mark, and /cost-today replies lead with 💸 cost-today:.

## [0.20.3] — 2026-10-27 — the statusline drops two identity fields it never used

### Removed

- `bin/statusline-render.sh` set `THEME_IDENTIFIER` and `SPINNER_PROFILE` in both identity
  branches (legacy endpoint detection and the free-agents resolver) and never read them —
  leftovers of the first session-theme attempt (free-agents 0.17.x), whose theme now ships as a
  custom theme file. The resolver branch saves two `jq` spawns per render. No output change:
  `tests/test_statusline_render.sh` output is identical before and after (103 passed).

## [0.20.2] — 2026-10-26 — the installer no longer leaves `python3 <shim>` hooks behind

### Fixed

- 0.20.0 replaced the `~/.claude/scripts/budget-tally.py` symlink with a `#!/bin/sh`
  shim, but users' own `Stop` / `SessionStart` hooks run it as
  `python3 ~/.claude/scripts/budget-tally.py`. Python then parses shell code and fails
  (`SyntaxError`, line 68) on **every** hook run: a non-blocking "Stop hook error"
  after each turn, and a budget tally that silently never ran. The installer verified
  only the statusLine, so nothing caught it.
- `install/wire-statusline.sh` now finds those hooks in `settings.json` (all events;
  the `~`, `$HOME`, `${HOME}` and absolute spellings), drops the `python3 ` prefix and
  keeps every flag and sibling key. A python3 hook on another script, or a command
  that only mentions budget-tally, is left alone. A user already on the shims with
  broken hooks is no longer told "Nothing to do".
- `settings.local.json` hooks are reported, never edited (the same policy as its
  statusLine override).
- The post-wire check now covers the hooks too: none may still be python3-prefixed,
  and each budget-tally hook's executable must resolve through the shim's `--which`
  to a real plugin file — otherwise the whole run rolls back.
- **A `$HOME` with a space could not be wired at all.** The statusLine command was
  written unquoted (`sh /Users/a b/…`), so it exited 127 and the installer rolled back
  every time. It is now quoted when — and only when — the path needs it, so an ordinary
  install's command stays byte-identical and is not rewritten. The hook repair also
  accepts a quoted shim path (`python3 "$HOME/…/budget-tally.py"`), the only way such a
  user could have written a working hook, and the hook check no longer splits commands
  on spaces (which had cut a spaced path in half and skipped it).

### Tests

- The wiring fixture's `settings.json` now carries the broken hooks as they shipped
  (both spellings, plus two decoys that must not be touched), and pins that the fixture
  really reproduces the break (`python3 <shim>` fails).
- The hook half of the verification has its own rollback case (a plugin copy with no
  `budget-tally.py`); mutation-checked — disabling the check fails all four assertions.
- A spaced-`$HOME` case: both quoted hook spellings repaired, the hook resolves, the
  statusLine renders and captures, and an ordinary HOME keeps the unquoted command.
- The fake plugin cache copies `bin/` FILES only, so a dev checkout's `__pycache__/`
  no longer prints `cp: … is a directory` on every run. 85 → 114 assertions.

## [0.20.1] — 2026-10-26 — the installer now covers ALL FOUR entry points

### Fixed

- `install/wire-statusline.sh` wired only three of the four `~/.claude/scripts` entry
  points. The fourth — `cost-tracker`, the CLI itself — was a **hand-made symlink**, so
  it kept pointing at a version directory in the checkout and would have kept doing so
  through a plugin update, which is the exact staleness this release exists to remove.
  The Phase 0 inventory named it ("T2 must add the fourth") and the live inventory
  confirmed it: four cost-tracker entry points, three covered.
- The tests now enumerate all four, so a fifth cannot be missed the same way.

### Note

Nothing else changed from 0.20.0. The live cut-over (T9) rewires all four at once.

## [0.20.0] — 2026-10-26 — entry points resolve per call, so an update needs no re-wiring

### Added — the version is resolved, not frozen at install time

Every entry point this plugin owns now resolves **where the installed copy is** at each
invocation, in one documented order: the `COST_TRACKER_PLUGIN` override (which fails
loudly when set but wrong), then the `installPath` that `installed_plugins.json` records
for `cost-tracker@haiggoh`, then the highest-versioned cache directory, then exit 1.
Nothing found is now an explicit failure with one stderr line instead of a silent
fallback to whatever directory the script happened to live in.

- **`bin/cost-tracker-resolve.sh`** implements that order and answers `--which`.
- **`install/shim-template.sh`** (new) is the one shim body, parameterised by plugin
  name, override var and relative target. `install/wire-statusline.sh` now writes
  shims instead of symlinks for the three `~/.claude/scripts` entry points, and points
  `settings.json` `statusLine.command` at the **versionless** `scripts/` path. A plugin
  update therefore takes effect with no re-wiring, and a branch switch in a workspace
  checkout changes nothing live.
- A shim answers `--which` with the target it would exec, so "which copy am I running"
  is answerable from the entry point itself.
- A plain file this plugin did not write at an entry point is **refused** (exit 1)
  unless `--force`; a symlink or an existing shim is replaced, with a timestamped
  backup and its mode preserved.
- Arguments are forwarded, not parsed — intercepting `--help` would break any target
  that takes its own. The one exception is the first-argument `--which`.
- **`bin/statusline-render.sh`** resolves the free-agents helpers in the same order and
  no longer probes `~/ClaudeWorkspace/*`: a developer checkout can no longer change
  what the live statusline runs, and the PATH fallback (which found the files under the
  Bash tool and not in a live statusline — the environment difference that *was* the
  bug) is gone.
- The resolution cache is keyed on the registry's **content checksum**, not its mtime:
  a registry rewritten twice inside the same second has an identical mtime on macOS, so
  a mtime-keyed cache serves the stale answer (measured).

### Fixed

- `install/wire-statusline.sh` defaulted `PLUGIN` only in its `else` branch, so the new
  resolver's exit-1 contract left the variable unset and `set -u` killed the installer
  with "PLUGIN ist nicht gesetzt" before it could wire anything. It now defaults to its
  own checkout first.

Tests: `tests/test_resolve.sh` (23 cases), `tests/test_wire_statusline.sh` 44 → 79
including the `test_update_without_rewire` discriminant, `tests/test_statusline_render.sh`
→ 103 including `prefers_installed_over_workspace`, `tests/test_install.sh` 23. Full
suite green: pytest 253, budget-ledger 85, version-consistency ✓. Every new safety
property is mutation-checked (an inert registry step, a cache that ignores the registry,
and a forced tier that bypasses its guard each turn the new assertions red).

## [0.19.0] — 2026-10-25 — a session that never rendered gets a permanent cost record

### Added — a session that never rendered gets a PERMANENT cost record

The cost ledger is written by the statusLine render, so a headless session (`claude -p`,
the SDK, a background task, an agent run) recorded **nothing** — no spend line, and no
phantom-savings line either, since that axis reads the ledger. The user's requirement
(2026-10-24): "these recordings should not depend on a statusline render; the statusline
and permanent record should both be informed by the same source."

`hooks/session-end-reconcile.py` (declared in `hooks/hooks.json`, so it ships with the
plugin and needs no `settings.json` hand-edit) writes

    ~/.claude/cost-ledger-reconstructed/<session_id>   ->   "<utc-date> <cost>"

for a session with no ledger line, reconstructed from the transcript the payload carries.
**Its own directory is the load-bearing decision**: every reader of `~/.claude/cost-ledger`
treats what it finds there as the authoritative `.cost.total_cost_usd`, so a reconstructed
figure must never be able to sit beside them and be mistaken for one. The two-field shape
is deliberately different from the ledger's 3/5, so a format-expecting parser cannot
silently reinterpret it.

`budget-tally` now reads that axis and **prefers it over re-deriving from the transcript**
— a permanent record survives the transcript's deletion or rotation, and always labelling
it as ours. A session holding both an authoritative line and a reconstructed one is
counted once (the authoritative one), and the wording never names a session the ledger
already covers. The reported line gains a named slice:
`$1.53 permanent-recorded from 1 session(s) that never rendered`.

Measured first, as the plan required: reconstruction now agrees with the ledger to
**0.99–1.00x across eight days** (worst −1.4%), so the old ~4x cache-token over-count
that made this design unacceptable is stale — it was fixed 2026-07-21 by reading the
authoritative ledger instead of reconstructing. The gap it leaves is real but small: on
2026-10-24, **6 sessions with no ledger entry and $2.45 of reconstructed spend**, now
individually identified. The hook fails OPEN on every path — malformed stdin, a missing
transcript, an unwritable directory — because it must never be the reason a session
cannot exit.

16 new tests over scratch paths, both directions, and mutation-checked: disabling the
"rendered sessions are never touched" guard turns exactly the right test red, and so does
disabling the no-double-count filter.

All notable changes to cost-tracker are documented here.

## [0.18.4] — 2026-10-25 — the statusline shows when the last turn ended

### Added — the turn-end timestamp segment

Claude Code's end-of-turn "Crunched for 13m 33s" and the collapsed thinking block carry a
DURATION but never the wall-clock time the turn finished (user ask, 2026-10-25). That line is
harness-internal, so the renderer now derives the finish time itself: the timestamp of the
session transcript's last assistant record (from the payload's documented `transcript_path`),
converted to local time, rendered as a dim `ended HH:MM:SS` on line 1.

Mid-turn it shows the latest streamed block — the honest live equivalent. The segment is
dropped when the payload has no `transcript_path`, the file is missing, or its tail holds no
assistant record; every failure loses only the segment, and the renderer still exits 0.

## [0.18.3] — 2026-10-24 — a rolling window bounds the savings read too

### Fixed — a rolling window bounds the savings read too

`report --days 30` scoped the *records* scan to 30 days but still read the savings ledger for
**today only**, so the block showed a 30-day phantom beside a 1-day dispatch figure and totalled
two different windows as one number. Found by running it, not by reading it: the dispatch row read
`0.00 (0 dispatches)` on a day with three dispatches on record.

The window now bounds every read it drives. With free-agents 0.43.2's history fix, the same
command now shows the dispatches — the two fixes only work together.

### Verification

+1 test in `tests/test_rolling_window.py` (10 in that file): a stub records the argv the savings
subprocess is given, so the test can assert the window reached it with a `--since` bound equal to
the oldest day — and that a plain period still uses its own flag. Mutation-checked by disabling the
window branch.
## [0.18.2] — 2026-10-24 — per-session dispatch savings, and the invisible history

### Corrects 0.17.0/0.17.1 — per-session DISPATCH savings was available too

Those notes said "the savings events record `"session": "None"`, so the split is not
recoverable". **That was true only of events recorded before free-agents 0.33.0**, which added
`--session`. Measured 2026-10-24: every event since then carries a session id, and three distinct
sessions are on record. The claim is corrected here rather than left to mislead.

Events predating `--session` group under `unknown` — stated, not folded into a wrong bucket.

### Added — per-session dispatch savings in the breakdown

`report --breakdown` now shows which session's dispatches saved how much (free-agents
`report --json` `by_session`, 0.43.2), beside the per-free-lane-session phantom rows. Two kinds
of saving, two kinds of row, as before.

The split is scaled by the configured basis like everything else — a Sonnet view halves both
axes or it is not one axis.

### Fixed alongside — the savings ledger's history was invisible

free-agents `3da0899` moved the ledger from `~/.claude/local-agents/` to `~/.claude/free-agents/`
and took the history with it: new events went to the new file while the old one still held
everything before, so every report read an empty file and **understated savings forever**
(35 events stranded; `report --since 2026-01-01` returning 0). Fixed in free-agents 0.43.2, which
reads both locations and merges them, appending to the live one only.

### Also noted while fixing it

Nothing ever regenerates `rollup.json` — there is no caller for `savings-ledger.py rollup` — so
`read_savings_fast()`, the documented "no subprocess" path, has **never once run in production**
and always returns `None`. The subprocess path is the live one. Left as-is (harmless, and its
staleness check is correct), but the "fast path" comment overstates what ships.

### Verification

+2 wiring tests in `tests/test_visual_report.py` (15 in that file): they drive the real
subprocess path through a fixture stub rather than handing the renderer a pre-scaled dict, and
assert the split is basis-scaled and reconciles. **The mutation that dropped the basis factor
survived the renderer-only tests and is caught only here** — the same renderer-vs-wiring gap that
hid the earlier phantom bug, closed a second time.
## [0.18.1] — 2026-10-24 — changelog-prepend: the anchor is the script's job

### Added — `changelog-prepend.py`, a barrier for a repeated slip

Adding a release entry needs the PREVIOUS version as the edit anchor, and writing the new one
there is a slip made **four times in one session** (2026-10-24) — each time the edit tool refused
to match, so the outcome was protected but the turn was wasted. `bin/changelog-prepend.py`
removes the step instead of reminding about it: it reads the file, finds the top numbered
`## [x.y.z]` heading **itself**, and inserts above it. The caller never names the previous version.

    changelog-prepend.py 0.19.0 "A release" --body notes.md

It also refuses a duplicate version rather than silently doubling an entry, keeps an
`## [Unreleased]` block above the new dated release, normalises a `v`-prefixed tag, preserves the
file's mode (in-place write, not tmp-plus-mv), and offers `--check` as a release gate. `--help`
writes nothing and arguments are parsed before any file is opened.

This entry was added by the tool it announces.

### Verification

`tests/test_changelog_prepend.py` (14): the anchor is found by search not position; a duplicate
version is refused and leaves the file byte-identical; a non-version and a missing file are
refused; `--help` and `--dry-run` write nothing; `--check` gates; an `Unreleased` block stays
above; a 600 file stays 600. Mutation-checked by weakening the insert to a blind top-of-file
insert, which the ordering test catches.
## [0.18.0] — 2026-10-24

### Added — the 30-day rolling window

`report --days N` reports the last N UTC days ending today, and `--breakdown` appends a **trend**:
one row per day with its cloud spend, its percentage of the cap, and what the free lanes saved
that day.

    2026-10-21    40.13  saved     $13.15
    2026-10-22    40.18  saved    $325.06
    2026-10-23    40.16  saved    $790.85

**The bars are scaled to the CAP, not to the busiest day.** A rolling window answers "how close
did each day run to the ceiling", and scaling to the maximum would make a uniformly bad month
look comfortable — the wrong lesson from the exact view meant to catch it. With no cap known the
scale falls back to the highest day and *says so*.

`period_days()` remains a calendar-range function with no knowledge of what data exists, so
`--days 40000` really would enumerate 40,000 dates. The CLI caps the window at `MAX_WINDOW_DAYS`
(400, one row per day) rather than the range function pretending to clamp, and `--days` is
mutually exclusive with `--today/--week/--month/--since` — **enforced**, not just documented.

The per-day series is computed only when `--breakdown` asks for it: `collect()` is the statusline
hot path and the series is a second pass over the merged records.

### Two things running it found that reading it would not have

- With no cap known, every row read `40.23 — of cap`: the qualifier dangled where the percentage
  should be, so an absent denominator looked like a missing figure. The phrase is now omitted
  entirely when there is no cap.
- The first version of the scale test used days at $20 and $40 against a $40 cap — where the cap
  and the busiest day **coincide**, so cap-scaling and max-day-scaling rendered identically and a
  mutation flipping the scale **survived** it. The fixture now uses $10/$15, where the two differ
  (25%/37.5% vs 67%/100%), and the mutation kills it. A planted positive has to be able to fail.

### Verification

`tests/test_rolling_window.py` (9): the window ends today and holds exactly N days; the label
states its membership; the trend renders one row per day and names its scale; the bars scale to
the cap; no dangling `of cap`; a single-day breakdown appends no trend; the CLI refuses `--days`
against a period flag, a non-positive count, and a count over the cap, while accepting the valid
combination. Mutation-checked by flipping the scale to max-day scaling.

Full suite: 217 passed (`pytest -n auto`) and all four shell suites pass.

## [0.17.1] — 2026-10-24

### Corrects 0.17.0 — per-session savings was always available

0.17.0's notes said "per-session savings is not currently recoverable". **That was wrong, and the
user corrected it with evidence**: their statusline reads `free api session saved $45.61`, and
three concurrent sessions each showed a different figure, so the sessions are plainly
distinguishable. They are — the data was sitting in plain sight the whole time.

A free-lane session's phantom lives in **its own** cost-ledger line (field 4), the very field
`statusline-render.sh` reads to print the per-session figure. `collect()` was already summing those
per-session phantoms into `local_phantom_total` in a single pass; it simply threw the split away
instead of exposing it. The 0.17.0 claim came from conflating two different stores:

- the **dispatch** savings ledger (`savings.jsonl`) really does record `"session": None`, which is
  a genuine gap — but only for dispatches, not for whole free-lane sessions;
- the **phantom** per session, which is per-session by construction.

`report --breakdown` now prints one row per free-lane session, biggest first, each with its own
figure, and the split reconciles to the total. A cloud session's spend never enters it.

**A lesson recorded rather than smoothed over:** the first version of this test passed a
hand-built dict straight to the renderer, so it could not tell whether `collect()` populated the
split at all — and a mutation deleting that populate line **survived** it. Only a test that writes
real ledger files catches the wiring. The gap is now covered, and the mutation was verified to
kill it.

## [0.17.0] — 2026-10-23

### Added — `report --breakdown`, and a configurable phantom basis

`report` gains a visual section (`--breakdown`): spend by category and savings on the free
lanes, as labelled percentage bars. Every bar carries its label and its figure, so identity is
never colour-alone, and `report --json` prints the same figures as data.

    saved on free lanes — Opus 5.5 (as recorded)
    ████████████████████████████████  free-lane sessions (phantom)  708.36  100.0%
    ································  dispatches from paid sessions    0.00    0.0%
                                      TOTAL saved                    708.36  100.0%

**Two kinds of saving, deliberately separate.** A whole session run on a free lane and a
dispatch issued from a paid one come from different ledgers and answer different questions, so
they get their own rows instead of one blended figure. Savings are never added to spend — $135
spent and $600 saved is not $735.

**The phantom basis is now a choice** (`--phantom-basis opus|sonnet`, or
`COST_TRACKER_PHANTOM_BASIS`). The basis is a **display-time factor, never a re-pricing**: the
ledger stores a dollar figure, not tokens, so re-basing stored data by re-pricing it is not
possible. The stored (Opus) figure is always quoted beside the re-based one.

The Sonnet factor is exactly **0.5**, not an estimate: on the official table Opus 5.5 is $4/$20
and Sonnet 5.5 is $2/$10, and *both* define their cache multipliers against their own input rate
(`cache_read` 0.05×, `cache_write_5m` 1.25×, `cache_write_1h` 2.0×), so every token type on
Sonnet 5.5 is exactly half of Opus 5.5 — independent of the token mix. `opus` (the default) is
the stored figure's own basis and changes nothing, so the number people have been reading is
byte-identical by default.

### Not in this release (waypoint `cost-tracker-interactive-menu`, remaining)

- **Per-session savings** — which session saved how much. ~~The savings events record
  `"session": "None"`, so the split is not recoverable.~~ **Corrected in 0.17.1: per-session
  PHANTOM savings were always available (each session's own ledger line, field 4) and are now
  printed. The remaining gap is per-session DISPATCH savings only, which does need the writer
  (`free-agents/bin/savings-ledger.py`) to record a session id.**
- **A 30-day rolling window** — `daily_totals(days)` already provides the series; the window is
  a follow-on rendering on top of this breakdown.
- **Separating our local lane from each other API provider** in the report — needs per-provider
  attribution, which the ledger does not carry yet.

### Verification

`tests/test_visual_report.py` (7): the breakdown's rows reconcile to its total, the two kinds of
saving stay separate rows, savings never merge into spend, the Sonnet basis halves the phantom
and spares the spend axis, the default basis changes nothing, a non-positive or unrecognised
basis never fails silently into a lying value, and a bar is clamped so a large value cannot
overflow the track. Mutation-checked: breaking the basis factor and blending the two savings rows
killed exactly the two tests covering them.

Full suite: 205 passed (`pytest -n auto`) and all four shell suites pass.

## [0.16.1] — 2026-10-23

### Fixed — the install suite was lane-dependent

`tests/test_install.sh` failed with `a render through the new statusLine writes the ledger`
(`expected: 1.5`, actual: `0`) — but only on some machines. The product was right and the test
was not: `cost-ledger-capture.sh` correctly derives its lane from the environment it inherits
(it runs inside Claude Code's own process, so the endpoint is authoritative), and the test
inherited whatever the runner had. On a gateway box the ledger line is `<date> <cum>
<baseline>` and field 2 is the cost; on a free lane the writer zeroes `cum` and puts the
avoided cost in field 4. So the suite passed on gateway machines and failed on free-lane ones.

- The lane is now **pinned** for that assertion (`ANTHROPIC_BASE_URL` plus `-u` for the
  cloud-provider flags), so the result no longer depends on who runs it.
- The other lane is asserted rather than assumed: a free render zeroes `cum` and books the
  phantom in field 4. The writer's real contract is now visible in the suite for both lanes.
- Mutation-checked: removing the pin reproduces the original failure exactly
  (`expected: 1.5`, actual `0`), and restoring it returns 23/23 on both a free and a gateway
  endpoint.

Note for whoever touches this next: `env` stops parsing options at the first `VAR=`, so every
`-u` must precede the assignments — the array in its natural reading order made the render
silently never run. The suite now runs 23/23 in both lanes.

## [0.16.0] — 2026-10-23

### Fixed — a free lane priced the gateway's day at list

On 2026-10-23 one day produced three figures for the same spend: the gateway's own refusal
(`Current cost: 40.02651716249998, Max budget: 40.0`), the statusline in a gateway session
(`session $35.43 · today: $40.11/$40`), and budget-tally from a free-API session
(`≈ $36.47` — identical at 16:41 and again at 18:03, so not a stale snapshot).

The ledger's base was right ($35.43 + $0.90 = $36.33; the day's free-lane sessions are
structurally $0 and carry only a phantom axis). `36.4656 × 1.10 = 40.1122` — the statusline's
figure to the cent. The whole gap was the **×1.10 gateway markup**, and the reason it went
missing is structural: `resolve_connection()` had branches for `gateway`, `subscription`,
`apps-gateway` and `api-key`, and **none for `local`**. A free session's `ANTHROPIC_BASE_URL`
is `localhost`, so no branch matched and `out` kept its default `fee = 1.0` — the *current
session's* endpoint was deciding the price of *other sessions'* gateway spend. The same
fall-through also blocked the learned `cap.json` and the cached `proxy-prices.json` (which held
a perfectly good `markup 1.1` for the company gateway's host).

- `bin/cost_connection.py`: a `local` branch. The fee comes from the freshest cached gateway
  price table **whatever host it was learned from** — the per-session ledger records no host
  attribution, and every non-zero dollar in it is gateway spend, so that table is the right
  price for it. The learned key cap is resolved too, as context. This session's own turns stay
  fee-free; only the aggregate it reports is repriced.
- `bin/proxy_prices.py`: `cached_any_host()`, the host-agnostic read `cached(env)` cannot do
  (it derives the host from `ANTHROPIC_BASE_URL`, so a free lane has no cache row). Same
  contract: file read only, never the network, and an OLD entry still counts.
- `COST_TRACKER_FEE` / `COST_TRACKER_MARKUP` are now honoured off the gateway. They are
  documented in `--help` as overrides but were read only inside the `gateway` branch — measured:
  `COST_TRACKER_MARKUP=1.10` printed an unchanged `$36.47`. Documented behaviour that silently
  does nothing is worse than a missing flag.
- `--help` advertised `COST_TRACKER_PROJECTS_DIR`, which the code never read (it reads
  `BUDGET_TALLY_PROJECTS_DIR`), so the documented way to redirect the transcript tree silently
  pointed at the real `~/.claude/projects` instead.

### Changed — a free lane's SessionStart line says whose money it is

This session's turns cost $0, so a bare dollar figure read as "I am spending money" when every
cent of it belonged to other sessions. The line now leads with ownership, keeps the figure
(priced on the axis the gateway bills), and names the cap as context:

    budget-tally: free lane — this session costs $0; today's gateway spend (other sessions)
    ≈ $40.11 of $40 cap (~$0.00 left) — $36.33 authoritative + $0.13 reconstructed;
    side: remember (logged) $0.08 at fee ×1.10

The phantom "saved with free agents" axis is deliberately **not** folded in: it is a different
axis, owned by `statusline-render.sh`, and summing it into a spend line would add two numbers
that must never be added.

### Fixed — a free session no longer invents its own spend

`current_session_total` was computed **outside** the local-lane skip that protects the
aggregate (`compute()`), so a free session with usage today and no ledger entry reconstructed at
cloud rates and printed `this session ≈ $X` for a session that costs $0. The authoritative ledger
path stays unconditional — a session that moved from the gateway onto a free lane carries real
gateway spend, and blanking it would lose that. Only the reconstruction path is guarded.

The per-message id heuristic (`msg_<24-hex>`, verified against a real free-lane transcript) still
runs, but it cannot catch a free lane whose proxy mints gateway-shaped ids (`msg_bdrk_…`), nor a
session that never rendered a statusline; `is_free_session()` needs neither.

## [0.15.0] — 2026-10-14

### Added — a gateway's own price table, and an official price registry

On 2026-10-14 the gateway's budget turned out to be priced from its OWN table: LiteLLM's
`GET <base>/model/info`. Every Claude row in it was official × 1.10 on every token type, which
is Anthropic's documented 10% premium for regional cloud endpoints. cost-tracker had split that
one factor into a reseller's 5% "fee" (a wrong host mapping) and a ×1.047 "gap" of unknown
cause. 1.05 × 1.047 = 1.099, so the totals were right while the model behind them was wrong.

- `config/anthropic-prices.json`: Anthropic's official prices (all 5 token types, Haiku 5.5's
  >100k tier), citing platform.claude.com/docs/en/about-claude/pricing, verified 2026-10-14.
  `budget-tally.py` now reads it; the inline table is only a fallback.
- `bin/proxy_prices.py`: on a non-Anthropic, non-local endpoint, probes `<base>/model/info`
  (detached, at most daily, credential sent via stdin). It caches the table per host in
  `<config>/proxy-prices.json`, derives the markup (median gateway/official ratio) and flags
  rows >2% off it as custom. A failed probe keeps the last table. Detection is by behaviour;
  no hostname is shipped.
- Resolution on such a gateway: listed model → its own row; unlisted model → official × derived
  markup. The connection fee becomes the derived markup and a stored gap is reported as
  SUPERSEDED, not applied. With no table, 0.14 behaviour is unchanged.
- `cost-tracker prices [--refresh] [--json]`: which table applies, the markup, custom rows,
  and every model's billed rate. `connection` and `fee` show the table and the superseded gap.
- The SessionStart hook and `statusline` trigger the background refresh.

### Fixed

- Sonnet 5.5 cache reads are 0.05× input ($0.10/MTok), not 0.1×. The test pinned the wrong value.
- Sonnet 5 fallback rates: the $2/$10 introductory price became the standard price
  (official footnote); the inline table still reverted to $3/$15 after 2026-08-31.

Verified on the live gateway: `calibrate` reads a median 100.0% of the gateway's own
`Current cost` over 11 refusal days (was ~95.5% at list × 1.05), with no gap applied.

## [0.14.0] — 2026-10-13

### Fixed — "saved with free agents" is now the day's accrual, not a lifetime dump

The booked axis fixed its multi-day bug on 2026-07-29 (baseline carried per UTC day); the
phantom axis, added 2026-08-29, kept the same defect on its own axis: a free session spanning
several UTC days dumped its whole lifetime phantom anchor into "today saved". Measured
2026-10-13: session c441f503 contributed ~$73.77 of pre-midnight phantom to a ~$427 statusline
while accruing ~$5/min.

- `cost-ledger-capture.sh`: local records gain a FIFTH field — the phantom carried into the
  UTC day, maintained exactly like field 3. Legacy 4-field lines keep the old behaviour and
  self-heal at the next midnight, mirroring the 2-field legacy rule.
- `cost-tracker`: the aggregation sums the day's phantom accrual (field 4 − field 5, clamped
  at 0); `report` labels the row "(today accrual)".
- `cost-ledger-capture.sh` now logs every lane change (cloud→local freeze, local→cloud
  re-anchor, local→cloud-zero carry) to `~/.claude/cost-ledger-transitions.log` — one line
  per transition, never per render — because a wrong re-anchor was previously invisible
  after the fact (the 2026-08-08 history-log rationale applies verbatim).
- `tests/test_statusline_render.sh` pins a stub identity resolver: on any machine with
  free-agents installed, the payload-pinning tests silently resolved the tester's own LIVE
  session (six model assertions rendered "nvidia-glm53-thinking" instead of the payload's
  model), because `_fa_find` falls through to the developer checkout when the override
  holds no binary.

Known limitation (unchanged, now visible in the transition log): the phantom anchor still
re-anchors on lane transitions, so phantom accrued before a transition drops off the field-4
axis (0b3b133b, 2026-10-13: ~$291 reads as $0), and a cloud→local freeze writes the lifetime
RAW cost into field 4, so real cloud spend already counted in `cloud_usd` also sits inside
the phantom sum. Recovering either needs the history log; a redesign is tracked separately.

## [0.13.0] — 2026-10-13

### Changed — the statusline shows one figure; the budget-tally warning carries the breakdown

On 2026-10-12 the gateway refused at `Current cost: 40.0819`. At that moment the statusline read
`today: $38.26/$40 gw (~$40.07 +gap)`: the list x fee figure was off by $1.82, and the projection
with the calibrated gap (x1.0472) was within one cent. So the segment now shows only the
projection, `today: $40.07/$40`. With no gap calibrated it shows list x fee. The `gw` suffix and
the `(~$X +gap)` aside are gone.

The `budget-tally.py` line (SessionStart, and the Stop-hook warning) leads with that same figure
and then lists the steps that apply: the calculated list-price spend with its basis and side
spenders, then `× <provider> fee` with the billed figure, then `× measured gap` with the number
of calibration days. On a direct connection with no fee and no gap, nothing is added.
`cost-tracker report` is unchanged.

## [0.12.1] — 2026-10-12

### Fixed — a trimmed history log's first day was calibrated as if it were complete

`cost-ledger-capture.sh` trims the history log to its newest 20000 lines once it passes 25000,
so the oldest day in a trimmed log begins at an arbitrary row. `calibrate` treated that day as
fully covered. On the machine this was found on, the log began at 2026-10-01 14:25Z, so 10-01
read $9.13 against the gateway's $40.06. That ×4.18 ratio pushed the per-day CV from 0.034 to
0.675, and `--learn-gap` refused to record a gap that was in fact steady (×1.047 over 10 days).
A log at or above the trim size now starts its coverage the day after its first row. A test
pins the trim size to the wrapper's `tail -n` value so the two cannot drift.

## [0.12.0] — 2026-10-12

### Added — connection-aware limits: the right ceiling for subscription, API-key, cloud and gateway users

cost-tracker used to measure everyone against `$40/day`, one gateway key's cap, hard-coded as
`budget-tally.py`'s default. A new shared resolver, `bin/cost_connection.py`, now works out how
the paid session connects. It follows Claude Code's documented credential order and reads only
the environment and the statusline payload, with no subprocess and no network. Each connection
then gets its own kind of limit:

- **Subscription** (Pro / Max / Team / Enterprise): detected from `rate_limits` in the statusline
  payload. The limit is the 5-hour and weekly windows, in percent, which the renderer already
  shows. The dollar segment now reads `≈$x api-equiv`, with no denominator.
- **Console API key**: no daily cap. The tier cap is MONTHLY ($500 / $1,000 / $200,000).
- **Bedrock / Agent Platform / Foundry**: no cap is knowable locally; the cloud console owns it.
- **Claude apps gateway**: `rate_limits.spend_limit` (`limit_usd`, `period`).
- **Reselling gateway**: a non-Anthropic `ANTHROPIC_BASE_URL`. The daily key cap is still learned
  from its refusal message, and it applies only here.

`cost-tracker connection` prints the decision. `statusline --payload -` lets the renderer pass
Claude Code's stdin JSON through, since `rate_limits` lives nowhere else.

### Changed — the fee and the measured gap are two separate axes

- **Fee**: a gateway's published, deterministic charge, from the new shipped registry
  `config/providers.json` (llmgateway.io: ×1.05, citing its pricing page). It is applied only
  when the session's endpoint host matches a registered host, either exactly or as a subdomain.
  Lookalike hosts get no fee. A private hostname can be linked to a provider locally with
  `connection --map-host`, so it never enters the repo. New `cost-tracker fee [--set|--clear]`.
- **Gap**: what the gateway charges beyond list × fee. `calibrate` now applies the fee first, so
  its verdicts and "ours" column are list × fee, and records the gap with `--learn-gap`
  (`--learn-markup` still works). The gap is never folded into the fee. Warnings project with it
  (`incl. measured gap ×1.047 (cause unknown)`); `COST_TRACKER_APPLY_GAP=0` turns that off.
  Billed figures stay list × fee.
- **Migration on read**: a legacy `markup` that was set by hand becomes the `fee`; one learned
  by calibrate becomes the `gap`. `COST_TRACKER_MARKUP` remains an alias of `COST_TRACKER_FEE`.

### Fixed

- A direct Anthropic session (subscription or key) no longer inherits a gateway's learned cap,
  or a gateway fee set in this machine's config.
- `test_estimate_loads_without_load_module` now also passes on Python 3.15, where
  `load_module` is absent rather than deprecated. The suite now runs green on both 3.14 and 3.15.

## [0.11.2] — 2026-10-11

### Fixed — a free session resumed on the gateway could book its whole free lifetime as spend

`cost-ledger-capture.sh` already re-anchors the baseline when a session moves from a local or
free-API lane (Nemotron etc.) to the gateway, using the phantom cumulative it keeps in field 4.
But `claude --resume` on the gateway can render the statusline once with `total_cost_usd` 0,
before the resumed cumulative is restored. That cloud zero wrote a 3-field record and dropped the
phantom, so the next render, carrying the full free lifetime (hundreds of dollars on long
Nemotron sessions: 13043911 reached $1172 of phantom), would have been booked as gateway spend.
A cloud zero after a local stretch now carries the phantom and the frozen cloud cumulative
forward until real cloud cost arrives. Transcript reconstruction was already per-message safe
(local message ids are never priced), so only the ledger path was exposed.

### Fixed — Stop-hook reviews the endpoint rejected were priced as billed

`security-guidance (stop-hook reviews, est.)` counted every `Stop hook: reviewing` line. Inside a
free session the local proxy 400s every model the plugin tries in ~0.1s, so nothing is billed: on
2026-10-06, 33 of 37 logged reviews were such rejections ($10.23 overcounted at $0.31 each), and
all 10 on 2026-10-07, the day the $0.31 default was fitted on. A review now counts only if its
block holds no `API error:` line. The default rate is relabelled UNCALIBRATED in the code, since
its fit was to zero real reviews.

## [0.11.1] — 2026-10-10

### Fixed — side-spend estimate was dead on Python 3.15

`cost-tracker` loaded `budget-tally.py` with `SourceFileLoader.load_module()`, which Python 3.15
removed. The estimate's catch-all turned the `AttributeError` into
`estimate_source: "unavailable (AttributeError)"`, so on the live CLI every 0.11.0 side-spend
figure (security-guidance reviews, remember, classifier, uncovered SDK sessions) read **$0** and
`calibrate` kept reporting ~80% of the gateway's figure. The test suite stayed green because its
interpreter (3.14) only warned. It now loads with `exec_module()`, and a regression test removes
`load_module` so it fails on any interpreter if the estimate stops running.

With the estimate alive, the refusal days read: 10-06 $49.07 vs gateway $40.25 (the flat
`COST_TRACKER_SG_STOP_USD` rate overcounts that day), 10-07 $39.99 vs $40.02, 10-08 $37.38 vs
$40.78, 10-09 $36.41 vs $40.07. The stop-hook rate is therefore NOT yet validated.

## [0.11.0] — 2026-10-08

### Added — spend by processes outside any session, named by source

On 2026-10-07 the ledger held $32.30 for the day's sessions, the OTel request sink agreed to the
cent, and the gateway still refused at $40.02. The gap was other processes on the same key, which
no session-based figure can see. The tally now names each one:

- **`security-guidance (sdk reviews)`**: the official security-guidance plugin's commit/push
  reviews run as Agent-SDK sessions. They were already counted, but only inside the anonymous
  "reconstructed" bucket. They are now recognised by their opening prompt (not by the SDK
  entrypoint alone, which would label every headless run).
- **`security-guidance (stop-hook reviews, est.)`**: its Stop-hook review calls the API directly,
  with no transcript and no OTel. It is counted from `~/.claude/security/log.txt` and priced at
  `COST_TRACKER_SG_STOP_USD` per review (default $0.31, calibrated against the 2026-10-07
  refusal). This figure is an estimate and is labelled as one.
- **`remember (logged)`**: the remember plugin prices every `claude -p` call it makes in its own
  log (`~/.remember/logs`, plus `~/ClaudeWorkspace/*/.remember/logs`; override with
  `COST_TRACKER_REMEMBER_DIRS`). Those amounts are now summed per UTC day. Its log uses local
  time, so a UTC day can span two of its files.

The budget-tally line gains `; side: <label> $x, …`. `cost-tracker --json` gains
`estimated_outside_usd` and `estimated_by_source` (additive keys only), and `billed_usd` now
includes the outside spend that has no transcript. `uncovered_usd` keeps its exact meaning.

### Fixed

- The test suites now point both plugin-log paths into the temp dir. Without that, the real logs
  on this machine leaked into the statusline-segment assertions.

## [0.10.1] — 2026-10-05

### Fixed — two ways real gateway spend read as $0

On 2026-10-04 the statusline read `$35.12/$40 gw` while the gateway refused at $40.04. Two of
the causes were ours:

- **A session that moved from the gateway to a local lane lost its gateway spend.** Every local
  render wrote cost `0`, and the reader keeps the last row of the day, so session 9bc4ee06
  (`$4.64` on Opus 5.5, then local) reported `$0.00`. `cost-ledger-capture.sh` now holds the
  cloud cumulative steady while local, and on the way back to cloud re-anchors on
  `phantom − frozen cloud + baseline`, so both cloud stretches of a cloud → local → cloud day
  count. `cost-tracker` repairs records written before this fix from the history log's last
  cloud row, so past days are corrected on the next report.
- **`claude-sonnet-5-5` had no price**, so a Sonnet 5.5 session reconstructed at $0. It is in
  the table now ($2 / $10 per MTok, cache read $0.20).

### Added — unknown Claude models are priced without a hand edit

- `budget-tally.py --sync-prices [MODEL ...]` looks up a `claude-*` id the built-in table
  doesn't know in LiteLLM's public price table (only `anthropic` rows, so no reseller prices)
  and saves it to `~/.claude/cost-tracker/prices.json`. It fetches only for an id that is
  neither built in nor already saved, so normal days use no network. The existing SessionStart
  hook starts it in the background when it meets such an id. `COST_TRACKER_NO_PRICE_SYNC=1`
  turns that off; `COST_TRACKER_PRICES_URL` changes the source.
- Until a lookup lands, or if the table doesn't list the model, an unknown id is priced as the
  **newest known version of its family** (opus / sonnet / haiku / fable) instead of $0, and
  saved as `"source": "assumed"`. Assumptions are re-checked upstream at most once a day.

### Not fixed

- About 13–55% of what the gateway charges on a capped day is in no transcript at all, even
  with the auto-mode classifier out of the picture (bypass-permissions days). Under
  investigation; `calibrate` still shows it.

## [0.10.0] — 2026-10-03

### Added
- A `shortcuts` file at the plugin root declares `cost-tracker`, so `get-haiggoh` (0.8.0 or
  later) can put it on your own shell `PATH` through a version-independent shim. `install.sh`
  is unchanged and still works; it treats a get-haiggoh shim at that path as a foreign file, so
  pick one mechanism per machine.

## [0.9.1] — 2026-09-30

### Fixed — no cap warning in free sessions

- `budget-tally.py` no longer prints the `⚠️ WARNING — N% of daily cap used` line in a FREE
  session — local inference or a remote free-API proxy, both detected by a localhost
  `ANTHROPIC_BASE_URL` (the same endpoint gate `cost-ledger-capture.sh` uses). Such a
  session's own turns are $0, so the alarm read as "this session is burning budget". The
  SessionStart line still prints the tally, as a plain `budget-tally:` line; the `--check`
  Stop hook stays silent and records no band, so a cloud session later that day still warns.
- Tests: cloud control still warns; localhost:8001 and 127.0.0.1:4141 × start/--check do not.

## [0.9.0] — 2026-09-27

### Added — count gateway spend the ledger cannot see

The 2026-09-26 gap (ledger $20.36, gateway refused at $40.15) had two causes, neither of
them the rewind dedupe or an Opus-5 price pass-through (both ruled out by re-pricing):

- **SDK / headless sessions** (`claude -p`, plugin test harnesses, dogfood runs) never
  render a statusline, so they have no ledger entry. They are now reconstructed from their
  transcripts and reported as `estimated_uncovered_usd`.
- **The auto-mode classifier.** Without server-side review (a gateway that drops
  `safeguards` / `safeguard_results`), Claude Code sends its own `claude-sonnet-5` request
  per non-read-only tool call. It is in neither the transcript nor `total_cost_usd`. It is
  now estimated at a flat `$0.0265` per call (least-squares fit over 9 capped days; override
  `COST_TRACKER_CLASSIFIER_USD_PER_CALL`, `0` disables) as `estimated_classifier_usd`.
- `billed_usd` now includes both estimates; `cloud_usd` keeps its exact meaning. `report`
  prints them as separate `est` rows. `calibrate` compares the gateway against ledger +
  estimates (new per-day `ledger_usd` / `estimated_usd`).
- `calibrate` flags a **stale classifier estimate**: two of the last five calibrated days
  where the estimate alone pushed us more than $3 over the gateway — the expected signature
  once classifier checks become free server-side.
- The statusline never scans transcripts: it serves a cached estimate and refreshes it in a
  detached `cost-tracker statusline --refresh-estimate` (`COST_TRACKER_NO_SPAWN=1` disables).

### Fixed

- Token reconstruction priced each API response once per content block (2.2× on a real
  session); it now prices each `message.id` once.
- Local-lane messages (`chatcmpl-…`, 24-hex `msg_…`) are never priced, even under a spoofed
  cloud model id; sessions whose history marks them local are skipped outright.
- A subagent transcript is attributed to its parent session, so it is not reconstructed on
  top of a covered parent's ledger figure.

### Note — relearn the markup

The learned `×1.2428` markup was fitted on ledger-only totals and therefore already absorbs
most of the classifier spend. After upgrading, rerun `cost-tracker calibrate --learn-markup`
(or `cost-tracker markup --clear`), or the gateway figure double-counts the classifier.

## [0.8.2] — 2026-09-26

### Fixed

- budget-tally: dedupe rewound sessions (a `continued-in` child whose first cumulative
  equals the parent's final one) so the parent is not counted twice.

## [0.8.1] — 2026-09-24

### Added — portable install path resolution

- `bin/cost-tracker-resolve.sh` — a standalone helper that resolves where this
  plugin is installed. Resolution order: `$COST_TRACKER_PLUGIN` override →
  highest-versioned plugin cache entry (no hardcoded version) → the directory
  containing the script (source checkout). Never hardcodes `~/ClaudeWorkspace`.
- `install.sh` and `install/wire-statusline.sh` now use the resolver, so they
  work from any checkout location and fall back to the plugin cache on a fresh
  install.
- `bin/statusline-render.sh` uses `$COST_FREE_AGENTS_BIN` (new) instead of
  `$FREE_AGENTS_BIN` for the explicit free-agents override, keeping the
  variable namespace aligned with the cost-tracker family.
- `bin/cost-tracker` searches `$COST_LOCAL_AGENTS_BIN` (new) before the
  developer-checkout conventions when locating the savings-ledger.
- `docs/RECOVERY.md` no longer references `~/ClaudeWorkspace/cost-tracker` —
  the recipe runs `install.sh` from wherever it is.

## [0.8.0] — 2026-09-24

### Added — `install.sh`, one command to install or repair

- `install.sh` at the repo root runs `install/wire-statusline.sh`, then links
  `~/.local/bin/cost-tracker` to this checkout (a link owned by another tool is backed up and
  replaced). Running it with no arguments does the work; `--dry-run` previews; `--help`; an
  unknown flag exits 2.
- It's also the recovery command after the gateway CLI's setup command rewrites the status line.
  `docs/RECOVERY.md` records the recipe and why the 2026-09-23 manual repair went wrong: the
  wrong target, sandbox write refusals mistaken for a locked file, and `/statusline`
  rebuilding the line from the shell prompt.
- `tests/test_install.sh` (21 assertions) replays the state left by the gateway CLI's setup command and
  asserts that one bare run restores capture. Mutation-tested: skipping the link fails 2,
  skipping the wiring fails 4, a dereferencing backup fails 1.

## [0.7.9] — 2026-09-24

### Fixed — `claude-opus-5-5` and `claude-fable-5-1` are priced

- `claude-opus-5-5` ($4 / $20 per MTok, cache read $0.20) was missing from the rate table, so
  every session on the current default model was left out of the token-count fallback as
  "unpriced". Its cache-read multiplier is 0.05, not the 0.1 every earlier model uses.
- `claude-fable-5-1` ($10 / $50, cache read $0.25 = 0.025) added alongside.
- Dated snapshot ids (`claude-haiku-4-5-20251001`, used by subagents) now price as their alias
  instead of being reported unpriced.
- The ledger remains authoritative. These rates only feed the fallback for sessions with no
  ledger entry, which over-counts about 2.4x (this session: $10.75 estimated vs $4.48 reported).
- `test_budget_ledger.sh`: 37 to 44 assertions, and the live-transcript recurrence guard is green again.

## [0.7.8] — 2026-09-24

### Fixed — `wire-statusline.sh` now checks and repairs the `settings.json` statusLine target

- **The bug it misses no longer:** on 2026-09-23 a gateway-CLI overwrite and its revert left
  `statusLine.command` calling `statusline-render.sh` directly. The line still rendered, so
  nothing looked broken, but capture had stopped and every today/saved figure read `$0`. The
  script said "already wired" because it only checked the `~/.claude/scripts` symlinks.
- It now reads `statusLine.command` first and names what is wrong (`BYPASSED` when it calls the
  renderer, `FOREIGN` for another tool's script, `MISSING`), then points it **directly** at
  `<plugin>/bin/cost-ledger-capture.sh`. The `~/.claude/scripts` hop is gone from the live path.
  The symlinks stay wired for the budget-tally hooks.
- A `statusLine` in `settings.local.json` (which outranks `settings.json`) is warned about, never edited.
- Verification runs the command `settings.json` now holds, and requires a rendered line **and**
  a ledger entry. A chain that renders but captures nothing now fails and rolls back, and so
  does the `settings.json` edit.
- `settings.json` is backed up and rewritten in place, so a `600` file stays `600`.
- `cost-ledger-capture.sh` hands off to the renderer next to it (after resolving symlinks)
  instead of a hard-coded `~/.claude/scripts` path.

### Changed — CLI of `wire-statusline.sh`

- Running it with **no arguments now does the work** (backups first). Use `--dry-run` to preview.
  `--apply` is still accepted and means the same as no arguments.
- `--help` prints usage, options and environment. An unknown flag exits 2 and does nothing.
- Tests: `test_wire_statusline.sh` goes from 20 to 44 assertions. Each new check was
  mutation-tested: ignoring settings fails 11, verifying on output alone fails 3, a
  mode-widening rewrite fails 1, a capture that ignores its sibling renderer fails 1.

## [0.7.7] — 2026-09-23

### Fixed — effort level now displays for all values (including medium)

- Statusline now shows effort level (low/medium/high/xhigh/max) next to model name for all values
- Previously "medium" was suppressed as default; now all effort levels render
- Free API sessions read effort from per-session file written by launcher, fixing display that always showed "medium"

## [0.7.6] — 2026-09-21

### Added — free_api session token rate telemetry

- Statusline now collects and displays token rate for `free_api` sessions via
  `la-telemetry-remote-tokrate.sh` (from free-agents 0.18.2+)
- Free API sessions show token rate but NOT RAM (remote providers have no local Metal RAM)
- Telemetry collection gated on `SESSION_KIND=free_api` alongside existing `local` gate

## [0.7.5] — 2026-09-21

### Fixed — local-only telemetry incorrectly shown for free_api sessions

- The 0.7.4 fix correctly discovered the free-agents helpers but the telemetry
  collection was still gated only on `SESSION_KIND=local`
- Free API sessions (remote providers on ports 4141-4151) were showing local
  MLX telemetry (RAM ~0.5, tok/s ~0.5) because the local scripts returned stale data
- Fixed by: (1) gating collection on endpoint for `la-telemetry-token-rate.sh`,
  (2) gating display on `SESSION_KIND=local` in statusline-render.sh

## [0.7.4] — 2026-09-21

### Fixed — the real model name, RAM and tok/s never appeared in the LIVE status line

All three free-agents helpers were located with `command -v`. They live only in the
free-agents **plugin cache** bin, which is on the PATH of Claude Code's Bash tool but **not**
on the plain PATH the CLI spawns a status line with. So every hand-run test printed the real
model name, RAM and token rate, while the live status line silently omitted all three and
showed the spoofed `Opus 5` — the difference between the two environments *was* the bug.

This is why the 0.7.3/free-agents 0.17.10 notes described the token rate as "works in manual
tests but not live status line — parsing needs fix": the parser was never wrong, **it never
ran**.

- new `_fa_find` resolves each helper by ABSOLUTE path: `$FREE_AGENTS_BIN` override, then a
  developer checkout, then the highest-versioned installed plugin cache, then PATH as a last
  courtesy. Version selection is numeric-aware so `0.17.10` beats `0.17.9` — a lexical sort
  picks `.9` and would silently pin an older copy
- rewired all three call sites (`la-session-identity.sh`, `la-statusline-segment.sh`,
  `la-telemetry-token-rate.sh`)

Measured on a local session with a minimal environment — before: `Opus 5 · ctx 12345 12%`;
after: `qwen-3.6-operator high · ctx 12345 12% · 4.5/103.9G 4% · ~17.1 tok/s`.

### Testing

- 3 new assertions run the renderer under `env -i` with a system-only PATH, the only
  condition that reproduces the defect; a test inheriting the developer's PATH cannot see it
- includes a sanity assertion that the plugin bin really is absent from PATH, so the test
  passes because of absolute-path discovery rather than a leaked environment
- mutation-verified: disabling absolute-path discovery fails both assertions (88 → 86)

## [0.7.3] — 2026-09-21

### Fixed

- **Status line showed blank model name on local sessions.** The jq `pct` function used `.|round` which crashes when `used_percentage` arrives as a string (e.g. `"12"` instead of `12`), making the entire field extraction return empty and leaving MODEL at its default `"Claude"`. Also: the `unknown_fallback` model fallback was only in the legacy branch, not the resolver branch, so a resolver returning `unknown_model_id` but valid `session_kind` never restored the payload model name.
- **Free-API and local sessions showed cloud budget format (`today: $X/$40 gw`) instead of savings format.** The `la-session-identity.sh` resolver (from free-agents plugin) returned **empty output** when `MODEL_ALIAS` was not registered in `config.example.sh` (which only contains local models). The resolver's `set -uo pipefail` caused a silent exit on the unset array lookup. `statusline-render.sh` only fell back to legacy endpoint detection when the resolver returned `"unknown"` session_kind, **NOT when it returned empty** — so free_api and local sessions fell through to the cloud branch.

### Technical detail

- `pct` now uses `(.|tostring|tonumber|round|tostring)` to handle both string and numeric percentage inputs.
- Added `unknown_fallback` check in the resolver branch to fall back to payload MODEL when the resolver cannot resolve the model name.
- Added `else` clause to trigger legacy endpoint detection when resolver returns empty output (not just `"unknown"`). This pairs with free-agents 0.17.10 which hardens the resolver to emit valid JSON even on lookup failure.

## [0.7.1] — 2026-09-20

### Fixed

- **Line 1 showed the literal word "Claude" instead of the model, with no effort level.** The payload parse read only `.model.display_name`, with no fallback to `.model.id` — so whenever the harness sent the id without a display name, every cloud session lost its model name *and* its effort. Now falls back to `.model.id`, with `display_name` still taking precedence when both are present.
- **Free-API sessions rendered as gateway sessions on any port but 4141.** Detection matched a single port while `remote-session.sh` scans `LA_REMOTE_PROXY_PORT_MIN..MAX` (default **4141-4151**) and takes the first FREE one — so a session launched while an earlier proxy was still alive showed `today: $X/$40 gw`, putting a cap and a gateway figure on a session that bills nothing. That is precisely the misleading budget reasoning this lane exists to remove. Now matches the whole range; the prose references were corrected with it.

### Testing

- 13 new assertions in `tests/test_statusline_render.sh` (72 → 85), covering non-first ports across the range, a port just outside it, and the model-name fallback in both directions. The range cases probe **4142/4145/4151** on purpose: the previous suite only ever rendered 4141 — the range's first element — so it could not catch this class at all.
- Inserted **before** the summary line, not appended after it: this suite ends in a `printf`/exit, so appended cases would never run while the total still looked green.
- Mutation-tested, both caught: reverting to 4141-only fails 6 assertions; removing the `.model.id` fallback fails 2. `bin/statusline-render.sh` restored to its exact pre-mutation shasum.

## [0.7.0] — 2026-09-23

### Added — free-agents telemetry integration (RAM, token rate)

The statusline renderer now consumes free-agents telemetry scripts for local and free_api sessions:
- `la-statusline-segment.sh` — RAM pressure (wired memory vs Metal ceiling) with ok/warn/crit levels
- `la-telemetry-token-rate.sh` — live token generation rate with freshness indicator (ok/stale/unknown)

Telemetry appears on line 1 of the status line, color-coded by level:
- RAM: green (ok) / yellow (warn ≥70%) / red (crit ≥90%)
- Token rate: cyan (ok) / yellow (stale) / dim (unknown)

Both scripts follow the local-agents contract: print JSON or nothing, never block, exit 0.
The renderer gracefully handles missing scripts or missing data — telemetry is optional.

### Changed

- Resolver fallback: when `la-session-identity.sh` returns `unknown_fallback=true`, the renderer
  falls back to legacy `ANTHROPIC_BASE_URL` detection instead of displaying "unknown".
- Cloud sessions remain unchanged (no telemetry, gateway mark preserved).

## [0.6.0] — 2026-09-18

### Added — the free lanes get their own axis on the status line

A session running on free inference — local MLX, or a free-tier API through the LiteLLM proxy —
bills nothing, so showing it a cloud figure measured against the $40 cap misreports the axis it
is on. Such a session now suppresses the cloud figure and the cap entirely and reports what the
work WOULD have cost instead:

- `local session saved $X · today: $Y saved with free agents` (local MLX)
- `free api session saved $X · today: $Y saved with free agents` (free-tier API)

`X` is this session's own phantom cumulative (field 4 of its ledger line); `Y` combines every
free session's phantom with dispatch savings, exposed as the new `local_phantom_usd` key on
`report --json` and as a `local phantom` row in the table. The gateway mark is dropped on these
lanes too: it marks a paid-gateway session.

The lane is decided by `ANTHROPIC_BASE_URL` (ports 8000–8010 local, 4141 free API) and
deliberately NOT by `CLAUDE_IS_LOCAL`, which leaks into a later cloud session in the same shell
and would mislabel it as free.

### Fixed

- **A free-lane model id was reported as an unpriced CLOUD model.** `is_non_billable()` keyed on
  a `/` in the id, which catches a local model served under its on-disk path but not a bare slug
  like `gemini-3.8-flash`. The reconstruction fallback then treated it as a pricing gap — the same
  failure the path rule exists to prevent. Free-lane vendor prefixes are now recognised; Claude
  ids stay billable and a genuinely unknown model is still reported.
- **The status line priced the WRONG session's phantom.** The session id was read from
  `CLAUDE_CODE_SESSION_ID` before the statusLine payload, and that variable is exported into every
  child of a session — so a renderer drawing session B under session A read A's id and, with no
  entry for it in the store being rendered, showed `$0.00`. The payload is now authoritative.
- Removed a dead midnight-crossing branch that ran an `awk` pass over a multi-megabyte transcript
  on **every** status-line render and discarded the result unconditionally. The limitation it
  meant to address is now documented honestly where the baseline is computed: the bias is toward
  overcounting, so the cap is never under-reported.

### Internal

- The local and free-API spend-line branches were near-identical 40-line copies; they now share
  one branch differing only by label, so the two cannot drift apart.
- 18 regression tests cover the free lanes, which shipped with none: both labels, cap and
  gateway-axis suppression, the phantom arithmetic with a planted-positive control, payload
  precedence over the environment, `CLAUDE_IS_LOCAL` leak resistance, an unrelated localhost
  port, and survival with the CLI disabled.

## [0.5.2] — 2026-09-11

### Changed
- **Both dollar figures now share one line, session first and today second, with the emphasis
  carried by WEIGHT rather than position.** Today is the figure measured against the cap, so it
  renders BOLD while the session lifetime is DIMMED beside it. Leading with today was tried first
  and was not the lever: two figures in the same colour read as equal however they are ordered, so
  dimming the secondary one is what actually separates them. Decoupling emphasis from order leaves
  the order free to follow reading habit — the session you are in, then the day it sits inside — at
  no cost in prominence. A session figure standing alone is not dimmed: it is not secondary to
  anything.
- **The `cloud` specifier is now conditional.** It is a contrast word — it exists to distinguish
  cloud spend from the local-inference savings figure — so with no savings figure beside it there is
  nothing to contrast with and it was just consuming columns. It returns automatically the moment a
  savings figure is present, where it is load-bearing again.
- A **zero** savings figure is omitted from the status line: "nothing was offloaded" and "no ledger
  at all" now read identically there, because a zero costs the same columns as a real number while
  saying nothing. `cost-tracker report` still prints the zero row with its dispatch count — a table
  has room to say `0 dispatches` and that is meaningful in a surface whose job is to enumerate.

### Notes
- 6 new assertions (54 statusline, 37 budget-ledger, 99 pytest). The weight assertions read the raw
  escape codes, since a colour-stripped line cannot show the distinction being tested; both weight
  mutations are caught.
- Statusline test assertions no longer pin a line NUMBER. They locate a line by its own content, so
  a future layout change fails only the tests whose subject actually moved.

## [0.5.1] — 2026-09-11

### Changed
- **Every user-facing figure now sits on the GATEWAY axis, matching the cap the gateway's own
  refusal message quotes.** Previously the surfaces kept the numerator at list price and deflated
  the denominator instead (`today: cloud $30.12/$32 eff (×1.24 gw)`). That was arithmetically
  identical, but the user reads `$40` in the refusal and `$32` here and concludes the tool is
  wrong. The status-line segment now reads `today: cloud $37.35/$40 gw`, and the `budget-tally`
  warning reads `$37.35 of $40 cap (gateway ×1.24 applied)`. The percentage and the headroom are
  unchanged — the ratio is the same whichever axis both sides are expressed in.
- The **recording is untouched and stays canonical**: ledger rows remain list price, the markup is
  stored separately in config and applied at the surface, never baked into what is written. This is
  what keeps `TOTAL cloud` the figure Claude Code itself asserts. `cost-tracker report` now leads
  with `billed (gw)` and the gateway cap, keeps `TOTAL cloud` visible and labelled as list price,
  and prints `eff. cap` as that same cap expressed back in list-price dollars.
- **The statusline is three lines instead of two.** The budget segment has its own line: together
  with the model, effort, context and session cost it reached 108 columns and wrapped, which costs
  more vertical space than a deliberate line break and wraps at an arbitrary point. Measured after:
  59 / 38 / 44 columns. It is not folded into the dir/branch line, which is variable-length per
  project and would reintroduce the overflow.
- The model's context-window suffix is abbreviated for width: `Opus 5 (1M context)` renders as
  `Opus 5 (1M)`. Nothing else on the line is measured in M, so the word was pure padding. A
  display name without the suffix passes through untouched.

### Added
- The skill now carries an unmistakable, general instruction never to quote a raw spend number
  from a ledger file, a transcript's `total_cost_usd`, or a `cloud_usd` JSON field — those are
  list price and therefore SMALLER than what the user is charged, so repeating one under-reports.
  Written for a reader with no other context: it names the commands to run instead, gives a
  want/run/do-NOT table, and says why the trap is invisible (both numbers look equally plausible
  and nothing is malformed).

### Notes
- 8 new assertions across the shell suites (40 statusline, 32 budget-ledger) plus the updated
  markup expectations; 99 pytest assertions unchanged and passing. A test asserting the ledger row
  on disk is still list price was added deliberately, so the canonical-recording guarantee is
  covered by a test rather than only by a comment.

## [0.5.0] — 2026-09-10

### Added — the gateway markup: why a reselling gateway makes an accurate total misleading

`calibrate` had been reporting a steady ~20% undercount for weeks, and the assumption was a
bug in our own arithmetic. It is not. Measured, then closed:

- Claude Code's `total_cost_usd` is **correct** — reconstructing a session from its own usage
  records reproduces it (one session at 0.9996, median 1.0207 across 14 single-day sessions).
  We read that figure and never recompute it, so nothing on our side was losing spend.
- The entire gap is **gateway-side**: this gateway bills a median **×1.23** of Anthropic list
  price, steady over 19 calibrated days (×1.205–×1.289, CV 0.053). A multiplicative model fit
  ~4× tighter than an additive one (CV 0.018 vs 0.075), ruling out a fixed per-day fee — the
  flat-looking ~$8 shortfall was the cap truncating every day near $40.
- Ruled out: day-boundary misattribution, missing sessions, a long-context premium (1M
  context carries none), tokenizer inflation, and a second consumer of the key.

The consequence is operational, not cosmetic: with a $40 cap the refusal lands at about **$32**
of list-price spend, so "$32.43 of $40" advertised 19% of headroom that did not exist.

So the markup is a **second labelled axis, never a correction**. `cloud_usd` keeps its exact
prior meaning; what moves is the **denominator** — the cap re-expressed in units we can
measure (`effective_cap_usd`), plus additive `markup`, `billed_usd` and `billed_pct_of_cap`
keys. `budget-tally`'s warning percentage now uses the effective cap, which is the surface
that actually misled a live session.

- `cost-tracker calibrate --learn-markup` records the factor so it never has to be re-derived.
  It **refuses** unless the evidence supports one rate: ≥5 calibrated days and per-day ratios
  with CV ≤ 0.25. Learning nothing is a result, not a failure.
- `cost-tracker markup [--set F] [--clear] [--json]` shows the factor and its provenance — and
  when there is none, explains why that is the correct state and carries the measured finding
  so the next reader inherits it instead of re-investigating.

**Normal Claude Code is unaffected, structurally rather than by a flag.** The default is
exactly `1.0`, and a markup can only be learned from a gateway refusal message, which a
first-party account never emits. All 93 pre-existing tests pass untouched, and the statusline
and table strings are asserted byte-identical at the default.

### Fixed — test isolation, one axis further

`tests/conftest.py` now also clears `COST_TRACKER_MARKUP`; an inherited value would have
rescaled every denominator in the suite. Same class of leak as the learned cap in 0.4.1.

## [0.4.1] — 2026-09-10

### Fixed — test isolation: the learned cap leaked in from the real machine

`tests/conftest.py` redirected the ledger, history, today and savings paths at a
throwaway dir but not `COST_TRACKER_CONFIG_DIR`, so every test read the REAL
`~/.claude/cost-tracker/cap.json`. `test_statusline_labels_its_axis_and_respects_an_unset_cap`
asserts that no denominator is invented when there is no cap — and inherited this
machine's learned $40, failing on a pristine checkout (`today: cloud $12.40/$40` vs the
expected `today: cloud $12.40`) while passing anywhere the cap had never been learned.
Clearing the two cap OVERRIDE env vars was not sufficient, because the cap also resolves
from the config file. `COST_TRACKER_PROJECTS_DIR` is now redirected for the same reason,
so no test can scan the real transcripts.

### Added — the midnight-crossing day/lifetime distinction, locked in as behaviour

A waypoint reported a day-boundary bug: `report` printed `$0.1164` for 2026-09-08 while
the session's ledger record held `$20.596`, and the conclusion recorded was that a
session spanning midnight UTC "has its spend attributed to the wrong day, so BOTH days
are wrong". Investigated against the real ledger and history: **that is not what
happens.** The `$0.1164` is the spend accrued after the baseline carried into day N+1,
the remaining `$20.48` is day N's and is counted there, and the two figures answer
different questions on separately labelled axes. A conservation audit over all 238
ledger sessions found **no unexplained cases** — the apparent $501 of "lost" spend
decomposes into 14 sessions predating the history log (added 2026-08-18, so their
earlier days were never recorded), one correct local→cloud phantom baseline, and one
session dated the cutover day itself.

Two regression tests now pin the correct behaviour rather than a fix for a non-bug:

- a small day figure beside a large lifetime is correct, asserted via **conservation**
  (the per-day deltas must sum to the lifetime) — the assertion that would actually fail
  for a lossy implementation, where checking the day figure alone would not;
- the transient mid-crossing baseline **self-heals** at the next render, which is why the
  reported symptom could not be reproduced afterwards.

Mutation-tested 3/3: returning the lifetime instead of the delta, clamping a small delta
to zero, and dropping the non-today day from the period filter are each caught.

## [0.4.0] — 2026-09-04

### Added — calibration against the gateway's own figure

The daily total has now been wrong in **both** directions: it over-counted (token
reconstruction priced cache tokens ~4x high), then under-counted ($31.76 displayed while
the gateway was already refusing at $40.07), and moving it into a plugin fixed neither.
Every one of those versions agreed with itself. Internal consistency is therefore not
evidence, and the only way to know is to compare against a number we did not compute.

A budget refusal states one: `Current cost` is the cumulative **for the key** in the
current budget window, which is exactly the `today` axis — like-for-like. It is already
in the transcripts, and there were 119 of them across 37 UTC days on the machine this
was built on.

- `cost-tracker calibrate` — one row per UTC day that has a refusal to check against:
  our total, the gateway's, the delta with its sign, and a verdict. `--json` for machines,
  `--tolerance` and `--since-days` to bound it. **Exits 1 on a measured undercount**, so
  it can gate a release rather than being a report nobody reads.
- `find_refusals()` — all refusals, not just the newest. `learn_cap()` now sits on top of
  it, so the cap learner and the calibrator cannot disagree about what counts as a
  refusal — including the poisoned-source filter (`isApiErrorMessage`), which keeps a
  session *discussing* a kill from being read as one.
- `history_coverage()` and a third verdict, **`no-data`**. Refusals reach back to
  2026-07-26; the history log starts 2026-08-18. Those 19 earlier days have a reference
  and no basis on our side, and printing them as maximal undercounts inflated the
  headline from $290 to **$701** while pointing at an attribution bug that cannot exist
  where there is nothing to attribute. Absence of a source is not evidence of a defect.
  Keyed on the log's coverage window, not on "we found no records" — *inside* the window
  an empty day is the real structural blindness and is still reported.
- `collect(days=[...])` and `daily_totals()` are built from the same `_merged_records()`
  assembly the reports use. A harness that computed the total a second way would only
  prove two implementations agree.
- **`ours_pct_of_gateway` per day and a median across calibrated days.** A refusal blocks
  the key for the rest of the budget window, and the window is the UTC day — so the stated
  cumulative is approximately the day's FINAL total, not merely a floor. The shortfall is
  the whole error, and the ratio is the number that distinguishes a systematic missing
  component from a few absent sessions. Median on this machine: **80.8%**. A per-day
  dollar delta invites "a session was missed"; the same ratio on sixteen days with very
  different session mixes is a different claim, and it is the one the data supports.
  Median rather than mean, and no-data days excluded — including them would drag it toward
  0% and make a one-fifth shortfall look catastrophic.

### Measured — the undercount is real, and it is not missing sessions

**16 of 17 calibrated days undercount, by $6.84–$9.16 — a near-constant 17–23% of each
day** (ours/gateway 0.775–0.829), independent of session count. The leading suspicion had
been sessions that never render a statusline and so write no ledger record. Those exist
and are now measured: 1–3 billable turns each, worth 1–3% of the day. **Real, but ~10x
too small to explain the gap.** The remaining candidates are per-iteration accounting
(sub-agent and server-side compaction turns that may never reach `.cost.total_cost_usd`)
and gateway-side metering of traffic no session attributes to itself.

Deliberately NOT closed by scaling or clamping to match: every previous version of this
bug was self-consistent, and a fudge factor would restore that comfort while destroying
the only external check.

### Two traps this had to handle to avoid inventing findings
- **Repeats.** Once blocked, every further request re-reports the same cached cumulative
  — 14 of them on 2026-08-24. They are one measurement, not fourteen.
- **The post-midnight repeat.** The window resets at 00:00 UTC but propagation lags
  minutes, so a refusal just after midnight restates *yesterday's* cumulative. Counted as
  the new day it invents a ~$40 reference for a day with almost no spend — a phantom
  undercount on every such day. Confirmed on 2026-07-31T00:05 and 2026-08-21T00:00. The
  rule keys on the value repeating **and** the clock, because a genuine post-reset kill
  the same night states a different figure and is real data (2026-08-21T00:06 does).

### Tests
21 new pytest cases (161 total, all green), and the calibration subsystem is
mutation-tested **10/10**: summing refusals instead of taking the day's max, min for max,
dropping either half of the stale-repeat rule, dropping the `Key=`-scope filter (the
`Team=` cap is 1400 — 35x), treating an overshoot as an undercount, ignoring the coverage
window, charging a session's lifetime to one day, counting local spend as cloud, and
exiting 0 on a measured undercount.

## [0.3.0] — 2026-09-03

### Added — the cap is learned from the gateway's own refusal
The daily cap could not be *asked* for: llmgw's `/key/info` returns 403 for a virtual
key scoped to `llm_api_routes`. But the gateway states it plainly every time it refuses,
and that turn is persisted in the transcript:

```
API Error: Request rejected (429) · Budget has been exceeded!
Key=<key-label> (sk-...<last4>) Current cost: 40.11333501999997, Max budget: 40.0
```

- `cost-tracker cap` — the resolved cap plus the refusal it was read from: the value,
  the cost at which the gateway refused, the scope, when it was observed, and which
  transcript it came from. A cap with no provenance is a number someone has to
  re-derive later.
- `cost-tracker cap --learn` — re-read it now. **This is what "the daily budget cap
  changed" should run**; the newest refusal wins. `--set USD` records one by hand with
  honest provenance.
- Learned once, lazily, on the first report — and the *not found* result is cached too,
  so a machine that has never hit the cap does not re-read every transcript on every
  invocation. The statusline path (`--fast`) may READ a learned cap but never goes
  looking for one. Cached at `~/.claude/cost-tracker/cap.json`, outside the plugin, so
  updates never touch it.
- Resolution order: `COST_TRACKER_CAP_USD` / `BUDGET_TALLY_CAP_USD` → learned cap →
  none. An explicit override always wins; with nothing at all, spend still prints
  without a denominator rather than an invented one.
- Only the per-**key** scope is usable. The same message shape carries the shared
  **team** cap (historically 1300 → 1400); using that as a personal daily denominator
  would divide by a number 35x too large, so scope is recorded and filtered on, never
  assumed. A team observation is kept and shown as informational only.
- If measured spend passes the cap with no refusal, `cap` says the cap is probably
  stale and points at `--learn` instead of printing 150% and looking broken.

### Fixed before it shipped
- **Prose that quotes the refusal is not a source.** The first probe of this learner
  read the message out of the very session that was investigating it — a sentence, not
  a gateway response — and would have learned a cap from it. The learner now requires
  `isApiErrorMessage`, the marker Claude Code sets on a rejected turn, which no amount
  of quoting reproduces. Any conversation *about* a budget kill is a poisoned source.

### Fixed
- `tests/test_statusline_render.sh` was not sandboxing the config or transcripts dir, so
  the "no cap means no denominator" assertion started reading this machine's real
  learned cap and failed. Every store the renderer can reach is now redirected into the
  temp dir — a missing one fails OPEN onto live state, which is the worse failure.

### Added
- `tests/test_cap_learning.py` — 12 tests: real refusal vs quoted prose, newest wins
  within and across files, team cap never promoted, env override precedence, learn-once
  caching, the fast path never scanning, `--set` provenance, a stale-cap warning, and a
  malformed config being ignored rather than fatal. Mutation-tested 6/6.

## [0.2.0] — 2026-09-03

### Changed — a resumed session's spend is recovered instead of dropped
The `baseline-exceeds-cumulative` quarantine introduced in 0.1.0 was diagnosing the
wrong thing. 131 records across two sessions were being reported as structurally
invalid; investigating them from the history log showed the actual mechanism, and it
is a real accounting bug rather than corruption:

**Claude Code restarts `total_cost_usd` at 0 when a session is RESUMED.** The ledger's
baseline still holds the cumulative carried into the day, so the incoming cumulative
can be *below* it. Subtracting gives a negative delta, and `max(0, …)` — what
`budget-tally.py` does — reports the day as free. Measured: session e4d10d09 reached
**$16.07** on 2026-08-26 against a stale baseline of $17.35 and was reported as
**$0.00**. Session 960b07ca on 2026-08-24 reset at 00:33, climbed back past its stale
baseline, and lost exactly that $3.61.

- Such a day is now **anchored at the reset**: the day's spend is the cumulative
  itself. The figure is marked `*` in the table and described as a **floor**, because
  spend earlier that same day, before the reset, is not in the ledger at all.
- A reset that later climbs back above the stale baseline is invisible in the final
  record, so it is detected from the **row sequence** in the history log — and the live
  ledger record no longer erases a flag history established.
- A local render legitimately reports 0 on every row and is explicitly not read as a
  cumulative going down; nor is a session that switches cloud → local mid-day.
- `<date> 0 <baseline>` with no field 4 is now reported as axis **`zero`** rather than
  asserted to be `local`. Before 2026-08-29 those two are genuinely
  indistinguishable — a local render and a resumed counter that has not billed yet
  look identical — and both are $0, so the honest label is the ambiguous one.
- `doctor` gained a COUNTER RESETS section naming each affected session-day, and an
  AMBIGUOUS ZEROS section. There are now **no quarantined records** on the author's
  machine; quarantine is back to meaning "structurally invalid" only.

### Added
- 7 tests for the above and 34 fixtures (was 33), including the two real records from
  the affected sessions. 55 pytest tests total, mutation-tested 6/6 on the new logic:
  clamping a reset to zero, not detecting it, removing the sequence detector, letting
  the ledger erase the flag, asserting an ambiguous zero is local, and reading a local
  render as a reset are all caught.

## [0.1.5] — 2026-09-03

### Fixed
- **The `today:` segment never appeared in the WIRED setup**, which is the only setup
  that matters. The renderer found its sibling CLI with `dirname "$0"`, but once wired
  it is reached as `~/.claude/scripts/statusline-render.sh` — a symlink — so that
  resolved to a directory with no `cost-tracker` in it and the segment silently
  vanished. `$0` is now walked through symlinks (bounded at 10 hops, no `readlink -f`,
  which is not portable to every `/bin/sh`).
- Every renderer assertion in 0.1.4 ran the script directly in the repo, where the
  sibling happens to be present, so none of them could see it — it was caught by an
  end-to-end run against the live chain. There is now a test that invokes the renderer
  THROUGH a symlink.

## [0.1.4] — 2026-09-03

### Added
- **The `today:` segment now actually renders in the status line.** Until now the CLI
  could produce the frozen segment but nothing displayed it, so the status line still
  showed only a session-lifetime figure. `statusline-render.sh` appends it when a
  sibling `bin/cost-tracker` is present; opt out with `COST_TRACKER_STATUSLINE=0`.
- **The lifetime figure is labelled `session $3.14` only when the today segment is
  present.** Two dollar figures on one line must each name their axis or this
  reproduces the very mislabel the plugin exists to prevent; alone, the label would be
  noise, so it is not added.
- `cost-tracker statusline --fast` — skips the history log (the ledger dir alone can
  answer "today") and reads savings straight from the derived rollup instead of
  spawning the savings ledger. 51ms rather than 192ms; a full render goes from ~49ms
  to ~116ms. Staleness is checked, not assumed: if the savings log has grown past the
  event count the rollup was built from, the answer is *unmeasured* rather than a stale
  number presented as current.
- 8 more renderer tests for the segment, and the pre-existing renderer assertions now
  pin `COST_TRACKER_STATUSLINE=0` — with it on, "a missing cost is not rendered as
  $0.00" would fail against a correct renderer on any day with $0.00 of spend.

## [0.1.3] — 2026-09-03

### Fixed
- **Restored `docs/ROADMAP.md`, which 0.1.2 shipped empty.** The bump script read and
  wrote the file in one expression — `open(p,"w").write(open(p).read())` — and `"w"`
  truncates before the read runs, so the content was gone before it was ever read.
  `tests/test_version_consistency.sh` caught it immediately, which is the argument
  for that test: the damage was to a file nothing else reads at runtime, so nothing
  else would have noticed.

## [0.1.2] — 2026-09-03

### Added
- `tests/test_statusline_render.sh` — 24 tests covering the renderer contract this
  plugin inherited, including the one the contract explicitly asked to keep a
  regression for: the field-shift bug. Fields are extracted in a single jq pass and
  read with one `read`; when the delimiter was a TAB, an absent `.effort.level`
  silently pushed the DIRECTORY into the effort slot, because tab is an IFS
  whitespace character and `read` collapses runs of it. `\037` (ASCII US) is not
  whitespace, so empty fields survive. Reverting the delimiter to a tab fails four
  of these assertions.
- Also asserted: absent fields are dropped rather than printed as `null` or `$0.00`,
  variable-length names stay off line 1 so a long project name cannot wrap it, and
  the renderer exits 0 on every malformed payload — a renderer bug must never blank
  the status line.

## [0.1.1] — 2026-09-03

### Fixed
- **`install/wire-statusline.sh` no longer leaves a fictional session behind.** Its
  verification render goes through the real capture path, so it wrote a ledger entry
  and a history row under a synthetic id — which then appeared as a `wire-check`
  session in every future report. Both are now removed.
- **The history cleanup was gated on `grep -v`'s exit code**, which is 1 when it
  prints nothing — exactly the fresh-install case where the sentinel is the only row
  in a brand-new history file. A machine with thousands of existing rows would never
  have exposed it.

### Added
- `tests/test_wire_statusline.sh` — 20 tests against a temp HOME covering dry-run
  inertness, symlinking, backup mode preservation (600 stays 600), sentinel cleanup,
  idempotence, and rollback driven by an actually-broken chain rather than an
  assumed one. Both fixes above were found by writing it.

## [0.1.0] — 2026-09-03

First release. Absorbs the hand-maintained cost-accounting chain that had been
living in `~/.claude/scripts/` into a versioned plugin, and adds the reporting
layer it never had.

### Added
- `bin/cost-tracker` — the reporting CLI.
  - `report [--today|--week|--month|--since YYYY-MM-DD] [--json] [--full-ids]`:
    a per-session breakdown table with a **Period $** and a **session lifetime $**
    column. The table is the audit of the label — a reader can add the column up
    themselves instead of trusting a prose scope.
  - `statusline`: the one-line segment, `today: cloud $30.12/$40 · local saved $4.80`.
  - `doctor`: quarantined records, grouped by (reason, session), plus resolved config.
- Period reporting over the append-only history log, grouped by
  `(session_id, utc_date)` with the last row per group winning. Weekly and monthly
  totals were previously impossible: the per-session ledger file is overwritten on
  every render.
- Quarantine with visible diagnostics for structurally invalid records
  (`too-few-fields`, `too-many-fields`, `bad-date`, `non-numeric`, `negative-cost`,
  `baseline-exceeds-cumulative`, `empty`). A quarantined record counts as $0, is
  never treated as a session, and is never silently dropped.
- A 33-case fixture matrix covering every record shape the capture wrapper has
  written — 2-field legacy, 3-field with baseline, 4-field with a local phantom,
  history rows, and the malformed shapes. 48 pytest tests; the suite is
  mutation-tested (7/7 planted defects caught).
- `install/wire-statusline.sh` — dry-run by default; symlinks this machine's
  `~/.claude/scripts/` copies at the plugin, with a timestamped backup and an
  automatic rollback if the chain stops rendering.

### Fixed
- **`baseline-exceeds-cumulative` no longer misfires on local records.** A local
  render zeroes the cost field while the baseline keeps the cumulative carried
  into the day, so `<date> 0 <baseline>` is the local signature — and the only
  shape a pre-2026-08-29 local record has, since field 4 did not exist yet. An
  earlier version of the parser quarantined 139 real records on the author's
  machine and reported working capture as broken.
- **`budget-tally.py`: a local model served under its on-disk path is now
  classified non-billable.** It was being reported as an unpriced *cloud* model,
  which is how a genuine pricing gap gets lost in permanent noise. Found by the
  suite's own recurrence guard, which is exactly its job.

### Carried over unchanged
- `bin/cost-ledger-capture.sh` (endpoint-change guard, 4-field ledger record) and
  `bin/statusline-render.sh` (single jq pass, `\037`-delimited, always exits 0)
  are the live scripts verbatim. The ledger format is unchanged, so nothing that
  reads it needs updating.
