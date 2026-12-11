// node --test tests/cost-panel-view-nodetest.ts — view-model tests over per-key statusline data,
// plus a spawn-seam test that runs the REAL CLI with the argv the mod builds.
/* eslint-disable ts-patterns/no-magic-numbers, ts-patterns/require-regex-example --
   test fixtures: the amounts ARE the fixture; assertion regexes need no prose examples */
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  CLI_RUNNER, glanceRow, panelRows, parseSessionInfo, parseStatusline, SESSION_INFO_ARGV, STATUSLINE_ARGV,
  type SessionInfo, type Statusline,
} from "../hooks/cost-panel-view.ts";

const base: Statusline = {
  today_utc: "2026-12-10",
  billed_usd: 12.5,
  cap_usd: 40,
  markup: 1.1,
  by_key: { YxHg: 10, "6fWQ": 1.5 },
  by_key_inferred: { YxHg: 2 },
  key_caps: { YxHg: { cap_usd: 40, approx: false }, "6fWQ": { cap_usd: 40, approx: true } },
  key_labels: {},
  key_refusals: {},
  unattributed_usd: 0,
  estimated_uncovered_usd: 0,
};

const texts = (s: Statusline | null, error?: string) => panelRows({ data: s, error }).map(r => r.text).join("\n");

test("per-key rows: gateway $ = ledger x markup, own cap, approx cap marked, inferred subset", () => {
  const t = texts(base);
  assert.match(t, /today 2026-12-10 \(UTC\)/);
  assert.match(t, /\$12\.50 total, all keys/); // billed_usd is already gateway $, not re-marked-up
  assert.doesNotMatch(t, /\$12\.50 \//); // the all-keys total is never divided by one key's cap
  assert.match(t, /YxHg\s+\$11\.00\/\$40/); // 10 x 1.1
  assert.match(t, /6fWQ\s+\$1\.65\/≈\$40/);
  assert.match(t, /of which inferred \$2\.20/); // Codex, 2 x 1.1
  assert.match(t, /floor/); // other clients on the same key are not seen
});

test("a key at or over its exact cap is CAP REACHED; a refused key shows the gateway figure", () => {
  const s: Statusline = { ...base, by_key: { YxHg: 40 },
    key_refusals: { YxHg: { cost_usd: 40.11, at: "2026-12-10T09:00:00Z" } } };
  const t = texts(s);
  assert.match(t, /CAP REACHED/);
  assert.match(t, /refused at \$40\.11/);
});

test("no Cowork-not-counted row: Cowork transcripts are read since 0.29", () => {
  assert.doesNotMatch(texts(base), /Cowork/);
});

test("estimated slice renders on the key row and counts in its total", () => {
  const t = texts({ ...base, by_key_estimated: { "6fWQ": 1.2, d35k: 0.5 } });
  assert.match(t, /6fWQ\s+\$2\.97\/≈\$40/); // (1.5 ledger + 1.2 estimate) x 1.1
  assert.match(t, /of which estimated \$1\.32/);
  assert.match(t, /d35k\s+\$0\.55/); // an estimate-only key still gets its row
});

test("M4: the estimate alone can tip a key over its exact cap; a sub-half-cent slice gets no row", () => {
  const t = texts({ ...base, by_key: { "6fWQ": 10, YxHg: 1 }, by_key_estimated: { "6fWQ": 5, YxHg: 0.004 },
    key_caps: { "6fWQ": { cap_usd: 16, approx: false } } }); // ledger $11 < $16 <= (10+5) x 1.1
  assert.match(t, /6fWQ\s+\$16\.50\/\$16 CAP REACHED/);
  assert.doesNotMatch(t, /of which estimated \$0\.00/);
});

test("M4: the /cost-panel command text describes the per-key source, not the retired shared scope", () => {
  const root = join(dirname(fileURLToPath(import.meta.url)), "..");
  const md = readFileSync(join(root, "commands", "cost-panel.md"), "utf8");
  assert.match(md, /statusline --fast --json/);
  assert.match(md, /of which estimated/);
  assert.doesNotMatch(md, /shared[-_ ]snapshot|refresh-shared|budget-scopes|shared-scope snapshot for today/);
});

test("the gateway's own figure shows beside the floor and decides the cap verdict", () => {
  const t = texts({ ...base, by_key: { YxHg: 20 }, by_key_gateway: { YxHg: 40.5, k4vA: 25.66 },
    key_caps: { YxHg: { cap_usd: 40, approx: false } } }); // floor $22.00 < $40 <= gateway
  assert.match(t, /YxHg\s+\$22\.00\/\$40  gateway \$40\.50 CAP REACHED/);
  assert.match(t, /k4vA\s+\$0\.00  gateway \$25\.66/); // spent elsewhere: still a row
});

test("a JSON without by_key_estimated (pre-0.29 CLI) still renders", () => {
  const { by_key_estimated: _, ...old } = { ...base, by_key_estimated: {} };
  assert.match(texts(old as Statusline), /YxHg\s+\$11\.00/);
});

test("dogfood 12-10: the estimate no key claims is worded as PART of the total, never an extra row", () => {
  const rows = panelRows({ data: { ...base, estimated_uncovered_usd: 0.9, estimated_no_key_usd: 0.5, unattributed_usd: 3 } })
    .map(r => r.text);
  const iTotal = rows.findIndex(t => t.includes("total, all keys"));
  assert.match(rows[iTotal + 1] ?? "", /^ {2}of which no key known \$0\.55 \(estimated\)$/);
  const t = rows.join("\n");
  assert.match(t, /unattributed\s+\$3\.30/);
  assert.doesNotMatch(t, /no ledger line:/); // the old trailing row read as spend on top
  assert.doesNotMatch(texts({ ...base, estimated_no_key_usd: 0 }), /no key known/);
});

test("a JSON without estimated_no_key_usd: the remainder is uncovered minus the keyed estimate", () => {
  const t = texts({ ...base, estimated_uncovered_usd: 1.5, by_key_estimated: { "6fWQ": 1 } });
  assert.match(t, /of which no key known \$0\.55 \(estimated\)/);
});

test("dogfood 12-10: every spending key has a gateway figure -> the total shows the gateway sum", () => {
  const all = texts({ ...base, by_key_gateway: { YxHg: 40.5, "6fWQ": 1.7, k4vA: 25.66 } });
  assert.match(all, /\$12\.50 total, all keys · gateway \$67\.86/);
  const some = texts({ ...base, by_key_gateway: { YxHg: 40.5 } }); // dddd spends with no gateway row
  assert.doesNotMatch(some, /total, all keys · gateway/);
});

test("missing data renders the error, never a $0.00", () => {
  const t = texts(null, "statusline unavailable");
  assert.match(t, /statusline unavailable/);
  assert.doesNotMatch(t, /\$0\.00/);
});

test("parseStatusline: JSON in, null + reason out for text (the old 'no shared scope' reply)", () => {
  assert.equal(parseStatusline(JSON.stringify(base)).data?.billed_usd, 12.5);
  const bad = parseStatusline("shared_snapshot: no shared scope configured\n");
  assert.equal(bad.data, null);
  assert.match(bad.error ?? "", /unreadable/);
});

test("widget glance line: amount/cap, no button", () => {
  assert.equal(glanceRow({ data: base }), "💸 $12.50 today");
  assert.equal(glanceRow({ data: null, error: "x" }), "💸 cost panel: no data yet");
});

test("spawn seam: the real CLI, given the mod's exact argv and no stdin, yields parseable per-key data", () => {
  const root = join(dirname(fileURLToPath(import.meta.url)), "..");
  const home = mkdtempSync(join(tmpdir(), "ct-panel-"));
  const ran = spawnSync(CLI_RUNNER, [join(root, "bin", "cost-tracker"), ...STATUSLINE_ARGV], {
    input: "",
    encoding: "utf8",
    env: { PATH: process.env.PATH ?? "", HOME: home, COST_TRACKER_TODAY: "2026-12-10" },
  });
  assert.equal(ran.status, 0, ran.stderr);
  const parsed = parseStatusline(ran.stdout);
  assert.equal(parsed.error, undefined, ran.stdout.slice(0, 200));
  assert.equal(parsed.data?.today_utc, "2026-12-10");
});

// --- session block (Task 9): status-line parity from the session's own transcript ---------
const session: SessionInfo = {
  model: "claude-opus-5-5", effort: "high", ctx_tokens: 385846, ctx_pct: null,
  rate_5h_pct: null, rate_7d_pct: null, ended_at: "10:24:36", session_usd: 1.5,
  dir: "/w/ct-panel-perkey", branch: "fix/a", worktree: "ct-panel-perkey",
  lines_added: 12, lines_removed: 3, source: "transcript",
};

test("session block renders above key rows and omits null fields", () => {
  const rows = panelRows({ data: base, session }).map(r => r.text);
  const iModel = rows.findIndex(t => t.startsWith("claude-opus-5-5 high"));
  const iKey = rows.findIndex(t => t.includes("YxHg"));
  assert.ok(iModel >= 0 && iModel < iKey, rows.join("\n"));
  const t = rows.join("\n");
  assert.match(t, /claude-opus-5-5 high · ctx 385846/);
  assert.match(t, /session \$1\.50 · ended 10:24:36/);
  assert.match(t, /ct-panel-perkey · fix\/a · ct-panel-perkey · \+12\/-3/);
  assert.doesNotMatch(t, /null|undefined|NaN|5h \d|7d \d|ctx \d+ \d+%/);
  // the fields this surface cannot supply are NAMED, never shown as 0 (acceptance 6)
  assert.match(t, /not on this surface: ctx %, 5h %, 7d %/);
});

// M5 QC (GLM 5.3 Flash): a null session $ or line count must be omitted, never "$0.00" / "+0/-0" (D10)
test("session block omits a null session $ and null line counts", () => {
  const t = panelRows({ data: base, session: { ...session, session_usd: null, lines_added: null, lines_removed: null } })
    .map(r => r.text).join("\n");
  assert.match(t, /ended 10:24:36/);
  assert.doesNotMatch(t, /session \$|\+0\/-0/);
});

test("session block: known ctx % and rate windows render like the status line", () => {
  const t = panelRows({ data: base, session: { ...session, ctx_pct: 38.6, rate_5h_pct: 12, rate_7d_pct: 40 } })
    .map(r => r.text).join("\n");
  assert.match(t, /ctx 385846 39% · 5h 12% · 7d 40%/);
  assert.doesNotMatch(t, /not on this surface/);
});

test("no session info: no session block; parseSessionInfo rejects non-payloads", () => {
  assert.doesNotMatch(texts(base), /claude-opus|not on this surface/);
  assert.equal(parseSessionInfo(JSON.stringify(session))?.model, "claude-opus-5-5");
  assert.equal(parseSessionInfo("cost-tracker: session-info found no transcript"), null);
  assert.equal(parseSessionInfo(JSON.stringify({ model: "x" })), null); // no source field
});

test("spawn seam: the real session-info CLI, given the mod's argv + --session, yields a parseable block", () => {
  const root = join(dirname(fileURLToPath(import.meta.url)), "..");
  const home = mkdtempSync(join(tmpdir(), "ct-session-"));
  const proj = join(home, ".claude", "projects", "-w");
  mkdirSync(proj, { recursive: true });
  const recs = [
    { type: "assistant", timestamp: "2026-12-10T09:00:00Z", cwd: home,
      message: { model: "claude-opus-5-5", usage: { input_tokens: 10, cache_read_input_tokens: 90, cache_creation_input_tokens: 0 } } },
    { type: "cost-state", totalCostUSD: 0.25, totalLinesAdded: 4, totalLinesRemoved: 1 },
  ];
  writeFileSync(join(proj, "sid-seam.jsonl"), `${recs.map((r) => JSON.stringify(r)).join("\n")}\n`);
  const ran = spawnSync(CLI_RUNNER, [join(root, "bin", "cost-tracker"), ...SESSION_INFO_ARGV, "--session", "sid-seam"], {
    input: "",
    encoding: "utf8",
    env: { PATH: process.env.PATH ?? "", HOME: home, COST_TRACKER_COWORK_DIR: home },
  });
  assert.equal(ran.status, 0, ran.stderr);
  const info = parseSessionInfo(ran.stdout);
  assert.equal(info?.model, "claude-opus-5-5");
  assert.equal(info?.ctx_tokens, 100);
  assert.equal(info?.session_usd, 0.25);
});

test("dogfood 12-10: a missing gateway column says why, never silently", () => {
  const t = texts({ ...base, gateway_error: "this key may not read /user/info (gateway route policy)" });
  assert.match(t, /gateway figure unavailable: this key may not read \/user\/info \(gateway route policy\) — floor only/);
  // figures present: no excuse row, even if an older probe failed
  assert.doesNotMatch(texts({ ...base, by_key_gateway: { YxHg: 1 }, gateway_error: "unreachable" }), /unavailable/);
});
