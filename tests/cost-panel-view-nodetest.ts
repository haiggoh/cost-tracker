// node --test tests/cost-panel-view-nodetest.ts — view-model tests over per-key statusline data,
// plus a spawn-seam test that runs the REAL CLI with the argv the mod builds.
/* eslint-disable ts-patterns/no-magic-numbers, ts-patterns/require-regex-example --
   test fixtures: the amounts ARE the fixture; assertion regexes need no prose examples */
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { glanceRow, panelRows, parseStatusline, STATUSLINE_ARGV, type Statusline } from "../hooks/cost-panel-view.ts";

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

test("uncovered estimate and unattributed spend are shown, not hidden", () => {
  const t = texts({ ...base, estimated_uncovered_usd: 0.55, unattributed_usd: 3 });
  assert.match(t, /unattributed\s+\$3\.30/);
  assert.match(t, /estimated, no ledger line: \$0\.55/);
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
  const ran = spawnSync("python3", [join(root, "bin", "cost-tracker"), ...STATUSLINE_ARGV], {
    input: "",
    encoding: "utf8",
    env: { PATH: process.env.PATH ?? "", HOME: home, COST_TRACKER_TODAY: "2026-12-10" },
  });
  assert.equal(ran.status, 0, ran.stderr);
  const parsed = parseStatusline(ran.stdout);
  assert.equal(parsed.error, undefined, ran.stdout.slice(0, 200));
  assert.equal(parsed.data?.today_utc, "2026-12-10");
});
