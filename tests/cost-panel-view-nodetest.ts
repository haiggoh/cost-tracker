// node --test tests/cost-panel-view-nodetest.ts — view-model tests over per-key statusline data,
// plus a spawn-seam test that runs the REAL CLI with the argv the mod builds.
/* eslint-disable ts-patterns/no-magic-numbers, ts-patterns/require-regex-example --
   test fixtures: the amounts ARE the fixture; assertion regexes need no prose examples */
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import {
  CLI_RUNNER, costModel, freeCaption, freeModel, glanceRow, headRow, isFreeSession, NEAR_CAP, panelRows, parseRange, parseSessionInfo,
  paidKeys, parseStatusline,
  PRODUCT_TITLE, RANGE_STUCK_S, RANGE_WINDOWS, rangeArgv, rangeModel, rangeStuck, resetLabel, SESSION_INFO_ARGV,
  STATUSLINE_ARGV, type Range, type SessionInfo, type Statusline,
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

const session: SessionInfo = {
  model: "claude-opus-5-5", effort: "high", ctx_tokens: 385846, ctx_pct: null,
  rate_5h_pct: null, rate_7d_pct: null, ended_at: "10:24:36", session_usd: 1.5,
  dir: "/w/ct-panel-perkey", branch: "fix/a", worktree: "ct-panel-perkey",
  lines_added: 12, lines_removed: 3, source: "transcript",
};

// --- layout B (user 2026-12-11): at most 4 rows — session, repo, the current key as the status
// line shows it, and one line for every other key. No prose rows.
const cur: Statusline = {
  ...base, current_key: "YxHg",
  key_labels: { YxHg: "Org-Code-M4m", "6fWQ": "Org-Code3" },
  key_short_labels: { YxHg: "key-M4m", "6fWQ": "key3" },
};
const rowsOf = (s: Statusline, sess?: SessionInfo) => panelRows({ data: s, session: sess }).map(r => r.text);

test("layout B: at most 4 rows, and none of the old prose rows", () => {
  const noisy = { ...cur, gateway_error: "unreachable", estimated_no_key_usd: 0.5, by_key_estimated: { YxHg: 1 } };
  const rows = rowsOf(noisy, session);
  assert.ok(rows.length <= 4, rows.join("\n"));
  assert.doesNotMatch(rows.join("\n"),
    /floor|no ledger line|not on this surface|unavailable|of which|\(UTC\)|desktop transcripts|ended/);
});

test("the current key line reads like the status line, then the all-keys total", () => {
  const t = rowsOf({ ...cur, by_key_estimated: { YxHg: 1.2 } });
  // (10 + 1.2) x 1.1 = 12.32; inferred 2 x 1.1; the all-keys total is never divided by a cap
  assert.equal(t[0], "▸ key-M4m $12.32/$40 (≈$1.32 est.) (≈$2.20 inferred) · today $12.50 all keys");
  assert.doesNotMatch(t.join("\n"), /\$12\.50 \//);
});

test("the others line: every other key and unattributed, biggest first, no cap verdicts", () => {
  const t = rowsOf({ ...cur, by_key: { YxHg: 10, "6fWQ": 15, d35k: 3 }, unattributed_usd: 3,
    key_caps: { "6fWQ": { cap_usd: 16, approx: false } } });
  // 6fWQ is at $16.50 of $16, but CAP REACHED is only said of the key in use (user 2026-11-29)
  assert.equal(t[1], "  others: key3 $16.50 · d35k $3.30 · unattributed $3.30");
});

test("CAP REACHED on the current key comes from max(floor, gateway)", () => {
  const t = rowsOf({ ...cur, by_key: { YxHg: 20 }, by_key_inferred: {}, by_key_gateway: { YxHg: 40.5 },
    gateway_complete: false }); // floor $22.00 shown; the gateway's $40.50 still decides the verdict
  assert.match(t[0], /^▸ key-M4m \$22\.00\/\$40 CAP REACHED · today/);
  assert.equal(panelRows({ data: { ...cur, by_key: { YxHg: 20 }, by_key_gateway: { YxHg: 40.5 } } })[0].bold, true);
});

test("inferred spend is shown but never the reason for CAP REACHED (the CLI's by_key_verdict)", () => {
  // $45.10 shown, $8.80 of it inferred: judged on the verdict figure $36.30 < $40
  const over = { ...cur, by_key: { YxHg: 41 }, by_key_inferred: { YxHg: 8 }, by_key_verdict: { YxHg: 33 } };
  assert.match(rowsOf(over)[0], /^▸ key-M4m \$45\.10\/\$40 \(≈\$8\.80 inferred\) · today/);
  // real spend over the cap still says so; an older CLI without the field judges the shown figure
  assert.match(rowsOf({ ...over, by_key_verdict: { YxHg: 37 } })[0], /CAP REACHED/);
  assert.match(rowsOf({ ...over, by_key_verdict: undefined })[0], /CAP REACHED/);
});

test("every spending key has a gateway figure -> the total carries the gateway sum", () => {
  const all = rowsOf({ ...cur, by_key_gateway: { YxHg: 40.5, "6fWQ": 1.7 } });
  // two known keys: the gateway sum stands against their caps summed ($40 + ≈$40, user 2026-12-13)
  assert.match(all[0], / · today \$12\.50 all keys · gateway \$42\.20\/≈\$80$/);
  assert.doesNotMatch(rowsOf({ ...cur, by_key_gateway: { YxHg: 40.5 } })[0], /gateway \$/);
});

test("gateway_complete: every key shows the gateway's own figure, even one the floor never saw", () => {
  // 2026-12-12: the floor booked Code3's whole day to no key while the gateway had $40.05 for it
  const gw = { ...cur, gateway_complete: true, by_key_gateway: { YxHg: 25.05, "6fWQ": 40.05 } };
  const t = rowsOf(gw);
  assert.equal(t[0], "▸ key-M4m $25.05/$40 · today $12.50 all keys · gateway $65.10/≈$80");
  assert.equal(t[1], "  others: key3 $40.05");
  // not complete: the floor as before, the gateway still judges the current key's cap
  const floor = rowsOf({ ...gw, gateway_complete: false });
  assert.match(floor[0], /^▸ key-M4m \$11\.00\/\$40 \(≈\$2\.20 inferred\)/);
  assert.equal(floor[1], "  others: key3 $1.65");
});

test("a kept (not live) gateway answer carries its time on the total", () => {
  const at = new Date(2026, 11, 12, 22, 29).getTime() / 1000;          // local 22:29
  const kept = { ...cur, gateway_complete: true, by_key_gateway: { YxHg: 25.05, "6fWQ": 40.05 },
    gateway_as_of: { [cur.today_utc]: at } };
  assert.match(rowsOf(kept)[0], / · gateway \$65\.10\/≈\$80 as of 22:29$/);
  assert.doesNotMatch(rowsOf({ ...kept, gateway_as_of: null })[0], /as of/);    // live answer
});

test("the current key shows even at $0.00; a sub-half-cent other key is left out", () => {
  const t = rowsOf({ ...cur, current_key: "zzzz", by_key: { YxHg: 10, "6fWQ": 0.001 } });
  assert.match(t[0], /^▸ zzzz \$0\.00 · today/);
  assert.equal(t[1], "  others: key-M4m $11.00");
});

test("unknown current key: 'key unknown', every key on one line, no verdict", () => {
  const t = rowsOf({ ...cur, current_key: null, by_key: { YxHg: 40, "6fWQ": 1.5 } }); // $44 > cap, but unknown
  assert.equal(t[0], "key unknown · today $12.50 all keys");
  assert.equal(t[1], "  keys: key-M4m $44.00 · key3 $1.65");
  assert.doesNotMatch(t.join("\n"), /CAP REACHED/);
});

test("a pre-0.30 JSON (no current_key, no short labels) still renders", () => {
  const t = rowsOf(base);
  assert.equal(t[0], "key unknown · today $12.50 all keys");
  assert.match(t[1], /YxHg \$11\.00/);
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

test("band head row = the panel's head row (current key, $/cap, all keys), never the session rows", () => {
  const data = { ...base, current_key: "YxHg" };
  const panel = panelRows({ data, session }).map(r => r.text);
  const head = headRow({ data, session });
  assert.ok(head.text.startsWith("▸ YxHg "), head.text);
  assert.ok(head.text.includes("/$40") && head.text.includes("all keys"), head.text);
  assert.ok(panel.includes(head.text)); // the same row the pane shows
  assert.ok(!head.text.includes("claude-opus-5-5")); // the session block stays in the pane
  assert.equal(headRow({ data: null, error: "boom" }).text, "boom");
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
  // layout B reads these two from the CLI (one source for the label, as the status line)
  assert.ok(parsed.data && "current_key" in parsed.data && "key_short_labels" in parsed.data, ran.stdout.slice(0, 300));
});

test("no session info: no session block; parseSessionInfo rejects non-payloads", () => {
  assert.doesNotMatch(texts(base), /claude-opus/);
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

test("session lines: model, effort, ctx, session $ — then dir · branch · +/-; nulls left out", () => {
  const t = rowsOf(cur, session);
  assert.equal(t[0], "claude-opus-5-5 high · ctx 385846 · session $1.50");
  assert.equal(t[1], "ct-panel-perkey · fix/a · +12/-3"); // a worktree named like the dir is not repeated
  const bare = rowsOf(cur, { ...session, session_usd: null, lines_added: null, lines_removed: null, effort: null });
  assert.equal(bare[0], "claude-opus-5-5 · ctx 385846");
  assert.equal(bare[1], "ct-panel-perkey · fix/a");
  assert.doesNotMatch(bare.join("\n"), /null|undefined|NaN|\$0\.00 ·|\+0\/-0/);
});

test("session lines: known ctx % and rate windows render like the status line", () => {
  const t = rowsOf(cur, { ...session, ctx_pct: 38.6, rate_5h_pct: 12, rate_7d_pct: 40, worktree: "wt-x" });
  assert.equal(t[0], "claude-opus-5-5 high · ctx 385846 39% · 5h 12% · 7d 40% · session $1.50");
  assert.equal(t[1], "ct-panel-perkey · fix/a · wt-x · +12/-3");
});

test("the pane toggles via the mod's native command, not a prose command file (2026-12-11)", () => {
  // /cost-tracker:cost-panel resolved to commands/cost-panel.md — prose sent to the
  // model, so it failed at the budget wall while the bare /cost-panel (the engine
  // command the mod registers at session.start) toggles the pane with no inference.
  // The prose duplicate stays removed; this pins both halves of that.
  const root = join(dirname(fileURLToPath(import.meta.url)), "..");
  assert.ok(!existsSync(join(root, "commands", "cost-panel.md")),
    "commands/cost-panel.md must stay removed: it made /cost-tracker:cost-panel prose");
  const reg = readFileSync(join(root, "hooks", "cost-panel-register.tsx"), "utf8");
  assert.match(reg, /command\.register\(\{\s*name: 'cost-panel'/);
  assert.match(reg, /command\.run', \{ command: 'cost-panel' \}/);
});


// --- compatibility (user 2026-12-11): (A) one key, (B) other gateways, (C) no keys + rolling windows
test("(A) one key: no 'others' line, and no all-keys total that only repeats the key", () => {
  const t = rowsOf({ ...base, current_key: "YxHg", billed_usd: 11, by_key: { YxHg: 10 }, by_key_inferred: {},
    key_caps: { YxHg: { cap_usd: 40, approx: false } } });
  assert.deepEqual(t, ["▸ YxHg $11.00/$40"]);
});

test("(B) another gateway: a bare key hint and no cap still make a key line", () => {
  const t = rowsOf({ ...base, current_key: "abcd", key_short_labels: { abcd: "sk-...abcd" }, billed_usd: 2.2,
    by_key: { abcd: 2 }, by_key_inferred: {}, key_caps: {} });
  assert.deepEqual(t, ["▸ sk-...abcd $2.20"]);
});

test("(C) no keys + rolling windows: windows with reset times, the status line's $, never 'key unknown'", () => {
  // noon TODAY (local) as the same-day anchor: `now + 3600` crossed midnight in the
  // last hour of the day and flipped the label to day-prefixed (red gate 2026-12-11 23:35)
  const noon = new Date(); noon.setHours(12, 0, 0, 0); const today = noon.getTime() / 1000;
  const t = rowsOf({ ...base, by_key: {}, by_key_inferred: {}, key_caps: {}, unattributed_usd: 3,
    statusline_segment: "today: ≈$3.30 api-equiv",
    rate_limits: { five_hour: { used_percentage: 42.4, resets_at: today },
                   seven_day: { used_percentage: 12, resets_at: today + 5 * 86400 } } });
  assert.equal(t.length, 1, t.join("\n"));
  assert.match(t[0], /^5h 42% \(resets \d\d:\d\d\) · 7d 12% \(resets [A-Z][a-z]{2} \d\d:\d\d\) · today: ≈\$3\.30 api-equiv$/);
  assert.doesNotMatch(t[0], /key unknown|all keys|unattributed/);
});

test("(C) apps-gateway spend limit and the no-window fallback", () => {
  const noon = new Date(); noon.setHours(12, 0, 0, 0); const today = noon.getTime() / 1000;
  const sl = rowsOf({ ...base, by_key: {}, by_key_inferred: {}, statusline_segment: "today: $5.00",
    rate_limits: { spend_limit: { used_percentage: 62, resets_at: today } } });
  assert.match(sl[0], /^spend 62% \(resets \d\d:\d\d\) · today: \$5\.00$/);
  assert.deepEqual(rowsOf({ ...base, by_key: {}, by_key_inferred: {}, statusline_segment: "today: $5.00" }),
    ["today: $5.00"]);
});

test("resetLabel matches the status line: weekday only when the reset is > 18 h away", () => {
  // 2026-12-12 review of 0.30.3: the panel added a weekday for any other calendar day, the status
  // line (jq) and hooks only past 18 h — a 5h window resetting at 03:00 read "Sat 03:00" vs "03:00".
  const now = new Date(2026, 11, 11, 20, 0, 0);          // Fri 20:00 local
  const at = (h: number) => (now.getTime() + h * 3600 * 1000) / 1000;
  assert.equal(resetLabel(at(7), now), "03:00");         // 7 h away, past midnight: no weekday
  assert.equal(resetLabel(at(2), now), "22:00");
  assert.equal(resetLabel(at(30), now), "Sun 02:00");    // 30 h away: weekday
});

// --- costModel (0.35.0): the one decision both the text rows and the GUI draw from
test("costModel: the key in use is ok, near (from NEAR_CAP of its cap) or reached", () => {
  const state = (gw: number) => costModel({ data: { ...cur, by_key_gateway: { YxHg: gw } } }).current?.state;
  assert.equal(state(11), "ok");                       // $11 of $40
  assert.equal(state(NEAR_CAP * 40), "near");          // exactly 70 %
  assert.equal(state(30), "near");
  assert.equal(state(40.5), "reached");
  const early = { ...cur, key_refusals: { YxHg: { cost_usd: 12, at: "10:00", premature: true, serving: 2 } } };
  assert.equal(costModel({ data: early }).current?.state, "early");
});

test("costModel: other keys carry figures only, never a cap verdict (user 2026-11-29)", () => {
  const m = costModel({ data: { ...cur, gateway_complete: true, by_key_gateway: { YxHg: 5, "6fWQ": 41 } } });
  assert.equal(m.others.length, 1);
  assert.equal(m.others[0].name, "key3");
  assert.equal(m.others[0].state, null);
  assert.equal(m.others[0].cap, 40);                   // its cap is known, for the meter's scale
});

test("costModel: the summed cap needs more than one known key", () => {
  const two = costModel({ data: { ...cur, gateway_complete: true, by_key_gateway: { YxHg: 5, "6fWQ": 1 } } });
  assert.deepEqual([two.gateway?.spend, two.gateway?.cap, two.gateway?.approx], [6, 80, true]);
  const one = costModel({ data: { ...cur, key_caps: { YxHg: { cap_usd: 40, approx: false } },
    gateway_complete: true, by_key_gateway: { YxHg: 5, "6fWQ": 1 } } });
  assert.equal(one.gateway?.cap, null);
  assert.doesNotMatch(panelRows({ data: { ...cur, key_caps: { YxHg: { cap_usd: 40, approx: false } },
    gateway_complete: true, by_key_gateway: { YxHg: 5, "6fWQ": 1 } } })[0].text, /gateway \$6\.00\//);
  assert.equal(costModel({ data: cur }).gateway, null); // not complete: no gateway total at all
});

test("costModel: error and windows kinds carry their own text, no key lines", () => {
  assert.deepEqual([costModel({ data: null, error: "boom" }).kind, costModel({ data: null, error: "boom" }).error],
    ["error", "boom"]);
  const w = costModel({ data: { ...base, by_key: {}, by_key_inferred: {}, key_caps: {}, statusline_segment: "$1.00" } });
  assert.equal(w.kind, "windows");
  assert.equal(w.current, null);
});

// --- the 7 / 30 day view (0.36.0) -------------------------------------------------------------
const repo = join(dirname(fileURLToPath(import.meta.url)), "..");
const yearEnd: Range = {
  contract: 1, n: 7, generated_at: 1767225600, cap_usd: 80,
  days: [
    { day: "2026-12-30", usd: 20, source: "estimate" },
    { day: "2026-12-31", usd: 60, source: "gateway" },
  ],
  total_usd: 80, avg_usd: 40, peak_day: "2026-12-31",
};

test("title parity: the panel header and the menu title are one name", () => {
  const m = /^TITLE = "(.+)"$/m.exec(readFileSync(join(repo, "bin", "cost_tracker_menu.py"), "utf8"));
  assert.ok(m, "bin/cost_tracker_menu.py has no module-level TITLE");
  assert.equal(PRODUCT_TITLE, m[1]);
  assert.equal(PRODUCT_TITLE, "💸 Cost Tracker");
});

test("rangeModel: labels are UTC MM-DD, frac against the summed cap, null without a cap", () => {
  const tz = process.env.TZ;
  process.env.TZ = "America/Los_Angeles"; // UTC midnight is the previous evening here
  try {
    const m = rangeModel(yearEnd);
    assert.deepEqual(m.rows.map(r => r.label), ["12-30", "12-31"]);
    assert.deepEqual(m.rows.map(r => r.frac), [0.25, 0.75]);
    assert.deepEqual(m.rows.map(r => r.source), ["estimate", "gateway"]);
    assert.deepEqual([m.total, m.avg, m.peak], [80, 40, "12-31"]);
    assert.deepEqual(rangeModel({ ...yearEnd, cap_usd: null }).rows.map(r => r.frac), [null, null]);
  } finally {
    if (tz === undefined) delete process.env.TZ; else process.env.TZ = tz;
  }
});

test("parseRange: a value, a pending shape, anything else an error (never zeros)", () => {
  assert.deepEqual(parseRange(JSON.stringify(yearEnd)), { data: yearEnd, pending: false });
  assert.deepEqual(parseRange(JSON.stringify({ contract: 1, n: 30, pending: true, since: 1765800000 })),
    { data: null, pending: true, since: 1765800000 });
  for (const bad of ["", "nope", JSON.stringify({ contract: 2, days: [] }), JSON.stringify({ contract: 1 })]) {
    const r = parseRange(bad);
    assert.equal(r.data, null);
    assert.equal(r.pending, false);
    assert.match(r.error ?? "", /range/);
  }
});

test("rangeStuck: a pending reply is stuck only past RANGE_STUCK_S", () => {
  assert.equal(RANGE_STUCK_S, 600); // the CLI's RANGE_LOCK_S: past it, a Refresh truly respawns
  assert.equal(rangeStuck(1000, 1000 + RANGE_STUCK_S), false);
  assert.equal(rangeStuck(1000, 1000 + RANGE_STUCK_S + 1), true);
});

test("spawn seam: the real range CLI, given the mod's exact argv, yields a parseable reply", () => {
  assert.deepEqual([...RANGE_WINDOWS], [7, 30]);
  for (const n of RANGE_WINDOWS) {
    assert.deepEqual([...rangeArgv(n)], ["range", "--days", String(n), "--fast", "--json"]);
    const home = mkdtempSync(join(tmpdir(), "ct-range-"));
    const ran = spawnSync(CLI_RUNNER, [join(repo, "bin", "cost-tracker"), ...rangeArgv(n)], {
      input: "",
      encoding: "utf8",
      env: { PATH: process.env.PATH ?? "", HOME: home, COST_TRACKER_TODAY: "2026-12-15", COST_TRACKER_NO_SPAWN: "1" },
    });
    assert.equal(ran.status, 0, ran.stderr);
    const r = parseRange(ran.stdout);
    assert.equal(r.error, undefined, ran.stdout.slice(0, 200));
    assert.equal(r.pending, true); // a cold cache: --fast never computes
  }
});


// --- 0.37.0: a free-lane session (free API proxy or local model) says what it SAVED, like the
// status line; a paid or unreadable one is the 0.36.0 panel, byte for byte.
const freeSess = (kind: SessionInfo["session_kind"], saved: number | null): SessionInfo =>
  ({ ...session, session_kind: kind, session_saved_usd: saved });
const freeData: Statusline = { ...cur, local_saved_usd: 5, local_phantom_usd: 4.6 };
const freeRows = (sess: SessionInfo) => panelRows({ data: freeData, session: sess }).map(r => r.text);

test("isFreeSession: only the two free lanes", () => {
  assert.equal(isFreeSession(freeSess("free_api", 1)), true);
  assert.equal(isFreeSession(freeSess("local", 1)), true);
  for (const k of ["cloud", "unknown", undefined] as const) assert.equal(isFreeSession(freeSess(k, 1)), false, String(k));
  assert.equal(isFreeSession(null), false);
  assert.equal(isFreeSession(undefined), false);
  assert.equal(isFreeSession(session), false); // a 0.36.0 payload has no kind
  // an inherited property is not a lane: `"toString" in {...}` is true and would draw a free pane
  for (const k of ["toString", "constructor", "__proto__", "valueOf"]) {
    assert.equal(isFreeSession({ ...session, session_kind: k as never }), false, k);
  }
});

test("paidKeys: a capped key in a free session carries no verdict state, and the cap precondition holds", () => {
  const capped: Statusline = { ...freeData, by_key: { YxHg: 50 }, by_key_inferred: {} };
  const m = costModel({ data: capped });
  assert.equal(m.current?.state, "reached");        // the fixture really is capped: else this proves nothing
  assert.deepEqual(paidKeys(m).map(k => [k.name, k.state]), [["key-M4m", null]]);
});

test("free session: a measured $0 saved stays a figure; only null is left out", () => {
  assert.equal(freeRows(freeSess("free_api", 0))[2], "free api session saved $0.00 · today: $9.60 saved with free agents");
});

test("free session: model rows, then the status line's saved row, the paid keys unmarked; never `session $`", () => {
  const rows = freeRows(freeSess("free_api", 4.2));
  assert.deepEqual(rows, [
    "claude-opus-5-5 high · ctx 385846",      // the session's own rows stay, minus its cost: that
    "ct-panel-perkey · fix/a · +12/-3",       // figure is the phantom, and "session $1.50" reads as spent
    "free api session saved $4.20 · today: $9.60 saved with free agents",
    "PAID KEYS TODAY",
    "  key-M4m $11.00 · key3 $1.65 · today $12.50 all keys",
  ]);
  assert.doesNotMatch(rows.join("\n"), /session \$/);
  assert.equal(freeRows(freeSess("local", 4.2))[2], "local session saved $4.20 · today: $9.60 saved with free agents");
});

test("free session: a null saved figure is left out, never $0.00", () => {
  assert.equal(freeRows(freeSess("free_api", null))[2], "free api session · today: $9.60 saved with free agents");
});

test("free session: no ▸ and no CAP REACHED even when the paid key is at its cap", () => {
  const capped: Statusline = { ...freeData, by_key: { YxHg: 50 }, by_key_inferred: {} };
  const t = panelRows({ data: capped, session: freeSess("free_api", 4.2) }).map(r => r.text).join("\n");
  assert.doesNotMatch(t, /▸|CAP REACHED|early refusal/);
  assert.match(t, /key-M4m \$55\.00/); // the figure stays, only the verdict is gone
});

test("free session: the band's head row is the pane's first row", () => {
  const reply = { data: freeData, session: freeSess("free_api", 4.2) };
  assert.equal(headRow(reply).text, "free api session saved $4.20 · today: $9.60 saved with free agents");
});

test("freeModel: label, saved and today (a CLI without the factor: the stored figures, no basis)", () => {
  assert.deepEqual(freeModel({ data: freeData, session: freeSess("free_api", 4.2) }),
    { label: "free api session", saved: 4.2, today: 9.6, list: null, basis: "" });
  assert.deepEqual(freeModel({ data: base, session: freeSess("local", null) }),
    { label: "local session", saved: null, today: 0, list: null, basis: "" });
});

// --- 0.38.0: today is shown at the phantom basis (Sonnet 5.5, caching assumed); the uncached list
// figure stays visible as a caption. Stored 5 + 4.6 = 9.60 at x0.0475 = 0.456.
const basisData: Statusline = { ...freeData, phantom_factor: 0.0475, phantom_basis: "Sonnet 5.5, caching assumed",
  local_saved_basis_usd: 0.2375, local_phantom_basis_usd: 0.2185 };

test("a CLI that exports the factor: today is the basis figures, the stored sum is the list figure", () => {
  const reply = { data: basisData, session: freeSess("free_api", 0.2) };
  const { today, ...rest } = freeModel(reply);
  assert.ok(Math.abs(today - 0.456) < 1e-9, String(today));      // 0.2375 + 0.2185, not exactly 0.456
  assert.deepEqual(rest, { label: "free api session", saved: 0.2, list: 9.6, basis: "Sonnet 5.5, caching assumed" });
  assert.equal(headRow(reply).text, "free api session saved $0.20 · today: $0.46 saved with free agents");
  assert.equal(panelRows(reply).map(r => r.text)[2], "free api session saved $0.20 · today: $0.46 saved with free agents");
});

test("freeCaption: the basis and the uncached list figure; nothing when they agree or nothing is known", () => {
  const reply = { data: basisData, session: freeSess("free_api", 0.2) };
  assert.equal(freeCaption(reply), "Sonnet 5.5, caching assumed · uncached Opus list $9.60 today");
  // opus + uncached: the shown figure IS the list figure, a caption would repeat it
  const stored: Statusline = { ...basisData, phantom_factor: 1, phantom_basis: "Opus 5.5 (as recorded)",
    local_saved_basis_usd: 5, local_phantom_basis_usd: 4.6 };
  assert.equal(freeCaption({ data: stored, session: freeSess("free_api", 4.2) }), null);
  assert.equal(freeCaption({ data: freeData, session: freeSess("free_api", 4.2) }), null);   // an older CLI
  assert.equal(freeCaption({ data: null, session: freeSess("free_api", 4.2) }), null);
});

test("a paid or unreadable session draws exactly the 0.36.0 rows", () => {
  const paid = rowsOf(cur, session);
  for (const k of ["cloud", "unknown", undefined] as const) {
    assert.deepEqual(freeRows({ ...session, session_kind: k, session_saved_usd: null }),
      panelRows({ data: freeData, session }).map(r => r.text), String(k));
  }
  assert.deepEqual(panelRows({ data: cur, session: freeSess("cloud", null) }).map(r => r.text), paid);
});

test("rangeModel: saved is the day's phantom above half a cent, else null", () => {
  const r: Range = { contract: 1, n: 3, generated_at: 1, cap_usd: 80, total_usd: 3, avg_usd: 1, peak_day: null,
    days: [{ day: "2026-12-12", usd: 1, source: "estimate", phantom_usd: 0.004 },
      { day: "2026-12-13", usd: 1, source: "estimate", phantom_usd: 3.2 },
      { day: "2026-12-14", usd: 1, source: "gateway", phantom_usd: 0 },
      { day: "2026-12-15", usd: 1, source: "estimate" },
      { day: "2026-12-16", usd: 1, source: "estimate", phantom_usd: 0.005 },   // half a cent does not EXCEED it
      { day: "2026-12-17", usd: 1, source: "estimate", phantom_usd: 0.006 }] };
  assert.deepEqual(rangeModel(r).rows.map(x => x.saved), [null, 3.2, null, null, null, 0.006]);
});
