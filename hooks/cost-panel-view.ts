// Pure view model for the cost panel pane — no engine imports, so node --test
// can exercise every data state directly. The register.tsx mod wraps this with
// ink components. The data is `cost-tracker statusline --fast --json`: the same
// per-key producer the status line reads (the shared-scope snapshot the panel used
// before 0.29 was retired 2026-11-24 with the per-key budget model).

/** Interpreter for bin/cost-tracker, a POSIX sh door shim since 0.30.0 — shared so the mod and
 *  the spawn-seam test cannot drift (0.30.0 shipped the mod still on python3: SyntaxError). */
export const CLI_RUNNER = "sh";

/** argv after the cost-tracker entry point; the mod and the spawn-seam test both use it. */
export const STATUSLINE_ARGV = ["statusline", "--fast", "--json"] as const;

import type { KeyCap, KeyRefusal, Range, RangeDay, RangeReply, Reply, SessionInfo, Statusline } from "../types";
// the snapshot types live in the $.state contract (types/index.d.ts, which must be self-contained);
// re-exported so the register module and the tests keep importing them from here
export type { KeyCap, KeyRefusal, Range, RangeDay, RangeReply, Reply, SessionInfo, Statusline };

/** The pane's header — the same name the interactive menu opens with (bin/cost_tracker_menu.py TITLE;
 *  a node test holds the two equal). */
/** The product name alone: the pane's tab title (the mark is the header's). */
export const PRODUCT_NAME = "Cost Tracker";
export const PRODUCT_TITLE = `💸 ${PRODUCT_NAME}`;

/** The day windows the pane offers besides today; the CLI accepts exactly these (`range --days`). */
export const RANGE_WINDOWS = [7, 30] as const;
export type RangeWindow = (typeof RANGE_WINDOWS)[number];

/** argv after the cost-tracker entry point: the cache read, which never computes. */
export const rangeArgv = (n: RangeWindow): readonly string[] => ["range", "--days", String(n), "--fast", "--json"];

/** A rebuild pending longer than this is reported as stuck — the CLI's RANGE_LOCK_S, after which a
 *  Refresh really starts a new one. */
export const RANGE_STUCK_S = 600;
export const rangeStuck = (sinceS: number, nowS: number): boolean => nowS - sinceS > RANGE_STUCK_S;

/** range stdout -> RangeReply. Anything that is not contract 1 is an error, never zeros. */
export function parseRange(stdout: string): RangeReply {
  try {
    const d = JSON.parse(stdout) as Partial<Range> & { pending?: boolean; since?: number };
    if (d?.contract === 1 && d.pending === true && typeof d.since === "number") {
      return { data: null, pending: true, since: d.since };
    }
    if (d?.contract === 1 && Array.isArray(d.days)) return { data: d as Range, pending: false };
  } catch {
    // fall through to the shared error
  }
  return { data: null, pending: false, error: "range output unreadable — run: cost-tracker range --days 7 --json" };
}

export interface RangeRow {
  label: string;
  usd: number;
  frac: number | null;
  source: RangeDay["source"];
  /** what free sessions saved that day (list $), null when nothing worth a figure */
  saved: number | null;
}

/** UTC MM-DD, sliced from the ISO day: never through Date, which would read it in local time. */
const mmdd = (day: string): string => day.slice("YYYY-".length, "YYYY-MM-DD".length);

/** The range view's rows and summary; frac is each day against the summed caps, null without them. */
export function rangeModel(r: Range): { rows: RangeRow[]; total: number; avg: number; peak: string } {
  const cap = r.cap_usd;
  return {
    rows: r.days.map(d => ({
      label: mmdd(d.day), usd: d.usd, frac: cap ? d.usd / cap : null, source: d.source,
      saved: (d.phantom_usd ?? 0) > HALF_CENT ? d.phantom_usd ?? null : null,
    })),
    total: r.total_usd,
    avg: r.avg_usd,
    peak: r.peak_day ? mmdd(r.peak_day) : "",
  };
}

/** argv after the cost-tracker entry point; the mod appends `--session <id>`. */
export const SESSION_INFO_ARGV = ["session-info", "--json"] as const;

export interface PanelRow {
  text: string;
  dim?: boolean;
  bold?: boolean;
}

const CENTS = 2;
/** below half a cent a slice rounds to $0.00 — not worth a row (same as the CLI) */
export const HALF_CENT = 0.005;

export const usd = (v: number): string => `$${v.toFixed(CENTS)}`;

/** CLI stdout -> Reply. Anything that is not the statusline JSON is an error, never zeros. */
export function parseStatusline(stdout: string): Reply {
  try {
    const d = JSON.parse(stdout) as Statusline;
    if (typeof d?.today_utc === "string" && typeof d.billed_usd === "number") return { data: d };
  } catch {
    // fall through to the shared error
  }
  return { data: null, error: "statusline output unreadable — run: cost-tracker statusline --json" };
}

/** session-info stdout -> SessionInfo, or null for anything else (e.g. its "no transcript" error). */
export function parseSessionInfo(stdout: string): SessionInfo | null {
  try {
    const d = JSON.parse(stdout) as SessionInfo;
    if (typeof d?.source === "string") return d;
  } catch {
    // not the payload
  }
  return null;
}

const join = (parts: (string | null | false)[]): string => parts.filter(Boolean).join(" · ");
const pct = (v: number): string => `${Math.round(v)}%`;

/** Two status-line rows from session-info; a null field is left out, never shown as 0. */
export function sessionRows(i: SessionInfo): PanelRow[] {
  const ctx = i.ctx_tokens === null ? null : `ctx ${i.ctx_tokens}${i.ctx_pct === null ? "" : ` ${pct(i.ctx_pct)}`}`;
  const line1 = join([
    [i.model, i.effort].filter(Boolean).join(" ") || null, ctx,
    i.rate_5h_pct !== null && `5h ${pct(i.rate_5h_pct)}`, i.rate_7d_pct !== null && `7d ${pct(i.rate_7d_pct)}`,
    i.session_usd !== null && `session ${usd(i.session_usd)}`,
  ]);
  const dir = i.dir && (i.dir.split("/").pop() || i.dir);
  const lines = i.lines_added === null && i.lines_removed === null ? null : `+${i.lines_added ?? 0}/-${i.lines_removed ?? 0}`;
  const line2 = join([dir, i.branch, i.worktree !== dir && i.worktree, lines]);
  return [line1, line2].filter(Boolean).map((text): PanelRow => ({ text }));
}

const WINDOW_NAMES: Record<string, string> = { five_hour: "5h", seven_day: "7d", spend_limit: "spend" };
const CLOCK_DIGITS = 2;
const MS_PER_S = 1000;
/** Same rule as the status line (jq `. - now > 64800`) and budget-tally's _reset_label. */
const WEEKDAY_AFTER_S = 64_800; // 18 h
const WEEKDAY_AFTER_MS = WEEKDAY_AFTER_S * MS_PER_S;
const two = (n: number) => String(n).padStart(CLOCK_DIGITS, "0");

/** A reset time as the person reads it: HH:MM, with the weekday once it is more than 18 h away. */
export function resetLabel(epochS: number, now = new Date()): string {
  const d = new Date(epochS * MS_PER_S);
  const hm = `${two(d.getHours())}:${two(d.getMinutes())}`;
  if (epochS * MS_PER_S - now.getTime() <= WEEKDAY_AFTER_MS) return hm;
  return `${d.toLocaleDateString("en-US", { weekday: "short" })} ${hm}`;
}

/** Where a key stands against its own cap: drives the meter's colour and the verdict word. */
export type CapState = "ok" | "near" | "reached" | "early";
/** From this share of the cap on, the meter warns (it never decides CAP REACHED). */
export const NEAR_CAP = 0.7;

/** One key's line, gateway $. `state` is set for the key in use alone: CAP REACHED is only said
 *  of the key known to be in use (user 2026-11-29), so the other keys carry figures only. */
export interface KeyLine {
  id: string;
  name: string;
  spend: number;
  cap: number | null;
  approx: boolean;
  state: CapState | null;
  /** the floor's estimate / inferred parts (0 when the gateway's own figure is shown) */
  est: number;
  inferred: number;
}

/** Today's spend over every key, and the gateway's own sum when it holds every key's spend. */
export interface GatewayTotal {
  spend: number;
  /** the known keys' caps summed — only when more than one key is known (else it repeats a key's) */
  cap: number | null;
  approx: boolean;
  /** " as of HH:MM" for a kept (not live) answer, else "" */
  asOf: string;
}

/** Everything the panel and the band show, decided once; panelRows and the mod's drawing both
 *  read it, so the text rows and the GUI can never tell two stories. Pure; exported for tests. */
export interface CostModel {
  /** error: no data; windows: no per-key data (subscription, plain key); keys: per-key spend */
  kind: "error" | "windows" | "keys";
  error?: string;
  /** (C) the rolling windows + the status line's own $ segment, already one line */
  windows?: string;
  /** null = this session's key is unknown */
  current: KeyLine | null;
  /** every other key with spend, biggest first */
  others: KeyLine[];
  /** gateway $ */
  unattributed: number;
  billed: number;
  /** false for (A): one key whose figure IS the all-keys total */
  showTotal: boolean;
  gateway: GatewayTotal | null;
}

export function costModel(reply: Reply): CostModel {
  const none = { current: null, others: [], unattributed: 0, billed: 0, showTotal: true, gateway: null };
  const s = reply.data;
  if (!s) return { ...none, kind: "error", error: reply.error ?? "no cost data available" };
  const estimated = s.by_key_estimated ?? {};
  const gateway = s.by_key_gateway ?? {};
  const keys = new Set([...Object.keys(s.by_key), ...Object.keys(s.by_key_inferred), ...Object.keys(estimated),
    ...Object.keys(gateway)]);
  // = cost-tracker's key_row_total: ledger slice + transcript estimate, one figure per key everywhere
  const floorSpend = (h: string) => ((s.by_key[h] ?? 0) + (estimated[h] ?? 0)) * s.markup;
  const name = (h: string) => s.key_short_labels?.[h] || s.key_labels[h] || h;
  // the gateway's figures are shown only when they hold every key's spend — cost-tracker decides
  // (gateway_complete); an older CLI without the field gets the same rule computed here
  const gwComplete = s.gateway_complete
    ?? (Object.keys(gateway).length > 0 && [...keys].every(h => h in gateway
      || floorSpend(h) + (s.by_key_inferred[h] ?? 0) * s.markup <= HALF_CENT));
  // 2026-12-12: the floor booked $50.76 to no key while the gateway had every key's own figure
  const spend = (h: string) => (gwComplete ? gateway[h] ?? 0 : floorSpend(h));
  // caps are per key, so the all-keys total is never divided by one of them; the SUM of the known
  // keys' caps is the day's whole budget (user 2026-12-13), shown once more than one key is known
  const caps = Object.values(s.key_caps ?? {});
  // a kept (not live) gateway answer says how old it is: it is a floor of the day so far
  const keptAt = s.gateway_as_of?.[s.today_utc];
  const total: GatewayTotal | null = gwComplete ? {
    spend: Object.values(gateway).reduce((a, v) => a + v, 0),
    cap: caps.length > 1 ? caps.reduce((a, c) => a + c.cap_usd, 0) : null,
    approx: caps.some(c => c.approx),
    asOf: keptAt === undefined ? "" : ` as of ${resetLabel(keptAt)}`,
  } : null;
  const base = { ...none, billed: s.billed_usd, gateway: total, unattributed: s.unattributed_usd * s.markup };
  // (C) no per-key data at all (claude.ai subscription, plain API key): rolling windows + the
  // status line's own $ segment — no key, no daily all-keys framing
  if (!keys.size && !s.current_key) {
    const windows = Object.entries(s.rate_limits ?? {}).filter(([w]) => w in WINDOW_NAMES).map(([w, v]) =>
      `${WINDOW_NAMES[w]}${v.used_percentage === undefined ? "" : ` ${pct(v.used_percentage)}`} (resets ${resetLabel(v.resets_at)})`);
    return { ...base, kind: "windows", windows: join([...windows, s.statusline_segment || `today ${usd(s.billed_usd)}`]) };
  }
  const line = (h: string, shown: number): KeyLine => ({
    id: h, name: name(h), spend: shown, cap: s.key_caps[h]?.cap_usd ?? null, approx: s.key_caps[h]?.approx ?? false,
    state: null, est: 0, inferred: 0,
  });
  const cur = s.current_key || null;
  let current: KeyLine | null = null;
  let showTotal = true;
  if (cur) {
    const shown = spend(cur);
    const cap = s.key_caps[cur];
    const ref = s.key_refusals[cur];
    const premature = ref?.premature === true;
    const gw = gateway[cur];
    // the gateway's own figure decides; the floor (inferred excluded) still can when the gateway lags (= the CLI)
    const floor = s.by_key_verdict?.[cur] === undefined ? floorSpend(cur) : s.by_key_verdict[cur] * s.markup;
    const judged = gw === undefined ? floor : Math.max(floor, gw);
    const reached = !premature && (ref !== undefined || (cap !== undefined && !cap.approx && judged >= cap.cap_usd));
    const near = cap !== undefined && judged >= NEAR_CAP * cap.cap_usd;
    current = {
      ...line(cur, shown),
      state: ([["reached", reached], ["early", premature], ["near", near]] as const)
        .find(([, on]) => on)?.[0] ?? "ok",
      // the est./inferred notes describe the floor; a gateway figure has no such parts
      est: gwComplete ? 0 : (estimated[cur] ?? 0) * s.markup,
      inferred: gwComplete ? 0 : (s.by_key_inferred[cur] ?? 0) * s.markup,
    };
    // (A) one key and nothing else: the all-keys total would only repeat the key's figure
    showTotal = !(keys.size === 1 && Math.abs(s.billed_usd - shown) < HALF_CENT);
  }
  const others = [...keys].filter(h => h !== cur && spend(h) > HALF_CENT)
    .sort((a, b) => spend(b) - spend(a) || a.localeCompare(b)).map(h => line(h, spend(h)));
  return { ...base, kind: "keys", current, others, showTotal };
}

/** The verdict word after the key in use; "near" and "ok" have none (the meter's colour says it). */
export const VERDICT_TEXT: Partial<Record<CapState, string>> = { reached: " CAP REACHED", early: " early refusal" };

/** "/$40", "/≈$40", or "" with no cap — the status line's spelling. */
export const capText = (cap: number | null, approx: boolean): string =>
  cap === null ? "" : `/${approx ? "≈" : ""}$${cap.toFixed(0)}`;

/** The all-keys total as one line: today's spend, then the gateway's own sum against the summed caps. */
export function totalText(m: CostModel): string {
  const g = m.gateway;
  return `today ${usd(m.billed)} all keys${g ? ` · gateway ${usd(g.spend)}${capText(g.cap, g.approx)}${g.asOf}` : ""}`;
}

// --- a free-lane session (free API proxy or local model): it pays nothing, so the panel says what it
// SAVED, as the status line does, and the paid keys below are other sessions' spend (0.37.0).
const FREE_LABELS: Record<string, string> = { free_api: "free api session", local: "local session" };

/** True for the two free lanes; a 0.36.0 payload (no kind), cloud and unknown are paid views. */
export const isFreeSession = (i: SessionInfo | null | undefined): boolean =>
  Object.keys(FREE_LABELS).includes(i?.session_kind ?? "");

/** What the free row says: the lane, this session's saving, today's saving over every free session
 *  at the phantom basis (the status line's rule: a CLI that exports the factor gets the basis
 *  fields, an older one the stored fields). `list` is the stored (uncached Opus) sum, kept visible. */
export function freeModel(reply: Reply): { label: string; saved: number | null; today: number; list: number | null; basis: string } {
  const d = reply.data;
  const scaled = (d?.phantom_factor ?? 0) > 0;
  const stored = (d?.local_saved_usd ?? 0) + (d?.local_phantom_usd ?? 0);
  return {
    label: FREE_LABELS[reply.session?.session_kind ?? ""] ?? "",
    saved: reply.session?.session_saved_usd ?? null,
    today: scaled ? (d?.local_saved_basis_usd ?? 0) + (d?.local_phantom_basis_usd ?? 0) : stored,
    list: scaled ? stored : null,
    basis: scaled ? d?.phantom_basis ?? "" : "",
  };
}

/** The pane's one dim line under the saved row: the price basis and the uncached list figure it
 *  replaced. Null when they agree (opus + uncached), or when the CLI does not say. */
export function freeCaption(reply: Reply): string | null {
  const f = freeModel(reply);
  if (f.list === null || f.basis === "" || Math.abs(f.list - f.today) < HALF_CENT) return null;
  return `${f.basis} · uncached Opus list ${usd(f.list)} today`;
}

/** "free api session saved $X · today: $Y saved with free agents"; X is left out when unknown. */
function freeHeadRow(reply: Reply): PanelRow {
  const f = freeModel(reply);
  const saved = f.saved === null ? "" : ` saved ${usd(f.saved)}`;
  return { text: `${f.label}${saved} · today: ${usd(f.today)} saved with free agents` };
}

/** The keys a free session's panel lists: none is "in use" and none carries a verdict word (the
 *  session pays nothing, so a cap says nothing about it); biggest first. Shared by the text rows
 *  and the GUI so they cannot tell two stories. */
export const paidKeys = (m: CostModel): KeyLine[] =>
  [m.current, ...m.others].filter((k): k is KeyLine => k !== null).map(k => ({ ...k, state: null }))
    .sort((a, b) => b.spend - a.spend || a.name.localeCompare(b.name));

function freePanelRows(reply: Reply, m: CostModel): PanelRow[] {
  // the session's cost-state is its phantom here, so "session $X" would read as money spent
  const own = reply.session ? sessionRows({ ...reply.session, session_usd: null }) : [];
  const head = freeHeadRow(reply);
  if (m.kind === "windows") return [...own, head, { text: m.windows ?? "" }];
  const keys = paidKeys(m).map(k => `${k.name} ${usd(k.spend)}`);
  if (m.unattributed > HALF_CENT) keys.push(`unattributed ${usd(m.unattributed)}`);
  return [...own, head, { text: "PAID KEYS TODAY", dim: true }, { text: `  ${[...keys, totalText(m)].join(" · ")}`, dim: true }];
}

/** data -> display rows (layout B, user 2026-12-11): the session's two status-line rows, the key
 *  THIS session pays with exactly as the status line shows it plus today's all-keys total, and one
 *  line for every other key. The text form of costModel; pure; exported for tests. */
export function panelRows(reply: Reply): PanelRow[] {
  const m = costModel(reply);
  if (m.kind === "error") return [{ text: m.error ?? "no cost data available", bold: true }];
  if (isFreeSession(reply.session)) return freePanelRows(reply, m);
  const session = reply.session ? sessionRows(reply.session) : [];
  if (m.kind === "windows") return [...session, { text: m.windows ?? "" }];
  const total = totalText(m);
  let head: PanelRow = { text: `key unknown · ${total}` };
  const c = m.current;
  if (c) {
    const verdict = (c.state && VERDICT_TEXT[c.state]) ?? "";
    const own = [
      `▸ ${c.name} ${usd(c.spend)}${capText(c.cap, c.approx)}`,
      c.est > HALF_CENT ? ` (≈${usd(c.est)} est.)` : "",
      c.inferred > 0 ? ` (≈${usd(c.inferred)} inferred)` : "",
      verdict,
    ].join("");
    head = { text: m.showTotal ? `${own} · ${total}` : own, bold: c.state === "reached" };
  }
  const others = m.others.map(k => `${k.name} ${usd(k.spend)}`);
  if (m.unattributed > HALF_CENT) others.push(`unattributed ${usd(m.unattributed)}`);
  return [
    ...session,
    head,
    ...(others.length ? [{ text: `  ${c ? "others" : "keys"}: ${others.join(" · ")}`, dim: true }] : []),
  ];
}

/** The band's one line above the prompt: the panel's head row (current key, $/cap, today's all
 *  keys), i.e. panelRows without the session block. Pure; exported for tests. */
export function headRow(reply: Reply): PanelRow {
  // a free session's head is the saved row (the same one the pane leads with), not a paid key's meter
  if (isFreeSession(reply.session) && reply.data) return freeHeadRow(reply);
  // panelRows always yields a row once the session block is dropped; the ?? satisfies the index type
  return panelRows({ ...reply, session: null })[0] ?? { text: "no cost data available" };
}

/** One-line glance for surfaces that seat the pane as a widget (clicks may not reach it). */
export function glanceRow(reply: Reply): string {
  const s = reply.data;
  if (!s) return "💸 cost panel: no data yet";
  return `💸 ${usd(s.billed_usd)} today`;
}
