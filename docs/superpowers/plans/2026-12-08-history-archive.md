# History-log archive (instead of delete) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The history-log trim moves dropped rows into capped, gzipped monthly archives instead of deleting them; `keys --reconstruct` reads the archives it needs and says when a requested day predates all history.

**Architecture:** The capture wrapper's trim (`bin/cost-ledger-capture.sh`) writes the dropped head to `<history stem>-YYYY-MM.log.gz` (UTC month of the trim) BEFORE it shrinks the live log, then keeps only the newest 12 archives. `read_history()` gains an opt-in to read archives first (oldest file first); only `reconstruct_days()` opts in, so the statusline still reads just the ~2 MB live log.

**Tech Stack:** POSIX sh (wrapper, bash 3.2 compatible), Python ≥3.9 stdlib `gzip`, pytest, bash test suites.

**Spec:** user decisions 2026-12-08 (this session): "archive instead of delete is preferable"; "the archive needs a cap too so it doesn't turn into gigabytes after years". Waypoint `cost-tracker-history-log-trim`.

## Global Constraints

- Live-log trim numbers unchanged: trim at > 25000 lines to the newest 20000 (`tail -n 20000 "$HIST"` stays literal — `test_the_trim_size_matches_the_capture_wrapper` regex-pins it).
- Archive cap: keep the newest **12** monthly archive files (measured 2026-12-08: ~40 KB/day gzipped, 13:1 → ≈14 MB at the cap).
- The live log is shrunk ONLY after the archive append succeeded (never lose rows on a failed write).
- The statusline path (`collect`, `_merged_records`, budget-tally) never opens an archive.
- No new env vars, no new dependencies. Archives live next to the history log, never in the ledger dir.

## Review Focus

1. Archive write fails (path unwritable / is a directory) → live log must stay untrimmed (Task 1 test).
2. Concurrent renders trimming at once may append the same head twice → duplicate rows are harmless (equal cum ⇒ delta 0); no test, noted.
3. A session spanning an archive/live boundary must not double-book: rows are read in order archive→live as one stream (Task 2 test: total over the boundary = cum − baseline).
4. `--since` earlier than every kept row → explicit "history starts <day>" note, not a silent short result (Task 2 test).
5. A month boundary: rows of month M can sit in archive M or M+1, never earlier — the reader includes archives whose month ≥ month(since) (Task 2 test with a since in the previous month).

---

### Task 1: wrapper archives the trimmed head and caps the archive count  `cloud:context — session holds the root-cause context, change <30 lines; expires if the diff grows past ~60 lines`

**Files:**
- Modify: `bin/cost-ledger-capture.sh` (the `# Keep it bounded` trim block, ~line 317)
- Test: `tests/test_history_archive.sh` (new; picked up by `rtc-ship.json` `test_cmd`'s `tests/test_*.sh` glob)

**Interfaces:**
- Produces: archive files `$HOME/.claude/cost-ledger-history-YYYY-MM.log.gz` (gzip members appended; `gzip -dc` reads all), glob `cost-ledger-history-*.log.gz`.

- [ ] **Step 1: Write the failing tests** (harness copied from `tests/test_budget_ledger.sh`: temp HOME, `render`, `is`/`ok`/`bad`, `passed N, failed M`):
  - `T1` seed 25001 numbered rows → one render → live log has 20000 lines; `gzip -dc` archive + live == the 25001 seed rows + the new row, in order (no loss, no duplicate).
  - `T2` pre-create 13 archives for 13 earlier months → after the trim exactly 12 `cost-ledger-history-*.log.gz` remain and the oldest two are gone (current month's new one + the 11 newest old).
  - `T3` make the archive path a directory → render still prints `RENDERED_OK`, live log still has 25002 lines (untrimmed).
- [ ] **Step 2:** `bash tests/test_history_archive.sh` → FAIL on T1/T2 (no archive), T3 FAILS too (today's trim deletes regardless).
- [ ] **Step 3: Implement** in the trim block: `N=$((HL-20000))`; `head -n "$N" "$HIST" > "$HIST.head"` `&& gzip -c "$HIST.head" >> "$ARC"` `&& tail -n 20000 "$HIST" > "$HIST.tmp" && mv "$HIST.tmp" "$HIST"`; `rm -f "$HIST.head"`; then prune: list `cost-ledger-history-*.log.gz` (names sort by month), remove all but the last 12. `ARC="${HIST%.log}-$(date -u +%Y-%m).log.gz"`. Update the block comment ("~weeks" → measured ~4 days; archive + cap).
- [ ] **Step 4:** `bash tests/test_history_archive.sh` → `failed 0`; `bash tests/test_budget_ledger.sh` → `failed 0`.
- [ ] **Step 5: Commit** `feat(ct): history trim archives the dropped head (gzip, monthly, newest 12 kept)`.

### Task 2: reconstruct reads the archives it needs; warns before history starts  `cloud:context — same; expires as above`

**Files:**
- Modify: `bin/cost-tracker` — `read_history()` (~line 1006), `reconstruct_days()` (~line 3380), `cmd_reconstruct()` (~line 3420)
- Test: `tests/test_history_archive.py` (new)

**Interfaces:**
- Consumes: Task 1's archive naming.
- Produces: `read_history(apply_corrections=True, deltas_out=None, archive_since=None)` — `archive_since: str | None` (`YYYY-MM-DD`); when set, first reads every `<HISTORY_PATH stem>-YYYY-MM.log.gz` with `YYYY-MM >= archive_since[:7]`, sorted by name, then the live log, as ONE line stream. `None` = live log only (every existing caller unchanged).

- [ ] **Step 1: Write the failing tests** (`load_ct` from `conftest`, D = `2026-09-03`):
  - `test_reconstruct_reads_archived_days`: archive `-2026-09.log.gz` holds s1 rows on 09-02 (k=aaaa, cum 5→12 p=1); live holds s1 on 09-03 (cum 15 p=1, baseline 12) → `reconstruct_days("2026-09-02","2026-09-03")` has a `2026-09-02` key with `before == {"aaaa": 12.0}` and 09-03 `before == {"aaaa": 3.0}` (boundary not double-booked).
  - `test_previous_month_since_includes_next_month_archive`: same rows in `-2026-09.log.gz`, `since="2026-08-31"` → 09-02 still present.
  - `test_statusline_path_never_reads_archives`: an archive row for today's session at cum 999 → `ct.collect("today")["by_key"]` equals the live-only figure.
  - `test_since_before_history_prints_note`: `main(["keys","--reconstruct","--since","2026-08-01"])` stdout contains `history starts 2026-09-02`.
- [ ] **Step 2:** `pytest -q tests/test_history_archive.py` → 4 FAIL (unexpected kwarg / no 09-02 key / no note); the statusline test may already pass (guard).
- [ ] **Step 3: Implement** the `archive_since` stream (`gzip.open(p, "rt", errors="ignore")`, `itertools.chain`); `reconstruct_days` passes `archive_since=since`; `cmd_reconstruct` prints `note: history starts <earliest day>; earlier days cannot be reconstructed` when `since` < the earliest delta day (or there are none).
- [ ] **Step 4:** `pytest -n auto -q` → all pass; `python3 scripts/build-portable.py` then `tests/test_portable.py` green.
- [ ] **Step 5: Commit** `feat(ct): keys --reconstruct reads history archives; notes when --since predates history`.

### Task 3: milestone QC, ship, dogfood  `free:dispatch (QC review) + cloud:release (ship needs the user's release-mode answer)`

- [ ] **Step 1: QC (out-of-family free dispatch, Playbook-milestone-qc-offload-test-proof):** `free-agent-tool.py` with the branch diff + this plan in `files`, asking for (a) data-loss paths in the trim, (b) a mutation per new test that should turn it RED. Apply each proposed mutation; every one must turn a test RED (receipt: test name + RED line). Fix real findings.
- [ ] **Step 2: Version + CHANGELOG** via `rtc-ship.sh --bump-versions <wt> 0.28.0 "<title>"`; fill the body; rebuild portable; commit.
- [ ] **Step 3: Ship** — ask the release mode (ship skill), run `rtc-ship.sh` + watcher.
- [ ] **Step 4: Dogfood on the INSTALLED copy against real data, in a scratch HOME:** copy the live history into `$TMP/.claude/`, pad past 25000 lines, drive one render through the installed wrapper → archive exists, `gzip -dc archive + live` == padded input + 1 row; then `keys --reconstruct` (installed) against it prints no error. Live `~/.claude` untouched until the next real trim.

Plan-level offload note: only Task 3 Step 1 runs on a free lane; Tasks 1–2 stay `cloud:context` because each is a <30-line change whose briefing would exceed the work.
