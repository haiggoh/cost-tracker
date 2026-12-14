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

export interface KeyCap { cap_usd: number; approx: boolean }
export interface KeyRefusal { cost_usd: number; at: string; premature?: boolean; serving?: number }

export interface Statusline {
  today_utc: string;
  billed_usd: number;
  cap_usd: number | null;
  markup: number;
  /** per-key ledger spend, list axis (x markup = gateway $) */
  by_key: Record<string, number>;
  /** the inferred (untagged-prefix) part of by_key, same axis */
  by_key_inferred: Record<string, number>;
  /** the CLI's key_verdict_total per key (list axis): what CAP REACHED is judged on, inferred
   *  excluded (absent before 0.30.9 — then the shown figure is judged) */
  by_key_verdict?: Record<string, number>;
  /** desktop-transcript estimate per key, on top of by_key (absent before 0.29) */
  by_key_estimated?: Record<string, number>;
  /** the gateway's OWN spend for today's window, already gateway $ (absent before 0.29) */
  by_key_gateway?: Record<string, number>;
  /** cost-tracker's gateway_complete: the gateway's figures hold every key's spend (absent before 0.32) */
  gateway_complete?: boolean;
  /** {day: epoch s} when the gateway figures are its last KEPT answer, not a live one (absent before 0.32.1) */
  gateway_as_of?: Record<string, number> | null;
  key_caps: Record<string, KeyCap>;
  key_labels: Record<string, string>;
  key_refusals: Record<string, KeyRefusal>;
  unattributed_usd: number;
  estimated_uncovered_usd: number;
  /** the part of estimated_uncovered_usd no key claims, list $ (absent before 0.29) */
  estimated_no_key_usd?: number;
  /** why the gateway gave no figures (e.g. this key may not read /user/info); null after a good answer */
  gateway_error?: string | null;
  /** the key THIS session pays with (the status line's), or null when unknowable (absent before 0.30.2) */
  current_key?: string | null;
  /** the status line's own short labels (key-M4m …), so both surfaces name a key alike */
  key_short_labels?: Record<string, string>;
  /** rolling windows from the last status-line payload, unexpired only (subscription 5h/7d,
   *  apps-gateway spend_limit); resets_at in epoch seconds */
  rate_limits?: Record<string, { used_percentage?: number; resets_at: number }>;
  /** the status line's own segment, shown when there is no per-key data */
  statusline_segment?: string | null;
}

/** argv after the cost-tracker entry point; the mod appends `--session <id>`. */
export const SESSION_INFO_ARGV = ["session-info", "--json"] as const;

/** `cost-tracker session-info --json`: the session's transcript; null = this surface cannot supply it. */
export interface SessionInfo {
  model: string | null;
  effort: string | null;
  ctx_tokens: number | null;
  ctx_pct: number | null;
  rate_5h_pct: number | null;
  rate_7d_pct: number | null;
  ended_at: string | null;
  session_usd: number | null;
  dir: string | null;
  branch: string | null;
  worktree: string | null;
  lines_added: number | null;
  lines_removed: number | null;
  source: string;
}

export interface Reply {
  data: Statusline | null;
  error?: string;
  /** the status-line block above the key rows; absent when session-info had nothing */
  session?: SessionInfo | null;
}

export interface PanelRow {
  text: string;
  dim?: boolean;
  bold?: boolean;
}

const CENTS = 2;
/** below half a cent a slice rounds to $0.00 — not worth a row (same as the CLI) */
const HALF_CENT = 0.005;

const usd = (v: number): string => `$${v.toFixed(CENTS)}`;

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

/** data -> display rows (layout B, user 2026-12-11): the session's two status-line rows, the key
 *  THIS session pays with exactly as the status line shows it plus today's all-keys total, and one
 *  line for every other key. Pure; exported for tests. */
export function panelRows(reply: Reply): PanelRow[] {
  const s = reply.data;
  if (!s) return [{ text: reply.error ?? "no cost data available", bold: true }];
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
  const gwSum = Object.values(gateway).reduce((a, v) => a + v, 0);
  // caps are per key, so the all-keys total is never divided by one of them
  // a kept (not live) gateway answer says how old it is: it is a floor of the day so far
  const keptAt = s.gateway_as_of?.[s.today_utc];
  const asOf = keptAt === undefined ? "" : ` as of ${resetLabel(keptAt)}`;
  const total = `today ${usd(s.billed_usd)} all keys${gwComplete ? ` · gateway ${usd(gwSum)}${asOf}` : ""}`;
  // (C) no per-key data at all (claude.ai subscription, plain API key): rolling windows + the
  // status line's own $ segment — no key, no daily all-keys framing
  if (!keys.size && !s.current_key) {
    const windows = Object.entries(s.rate_limits ?? {}).filter(([w]) => w in WINDOW_NAMES).map(([w, v]) =>
      `${WINDOW_NAMES[w]}${v.used_percentage === undefined ? "" : ` ${pct(v.used_percentage)}`} (resets ${resetLabel(v.resets_at)})`);
    const text = join([...windows, s.statusline_segment || `today ${usd(s.billed_usd)}`]);
    return [...(reply.session ? sessionRows(reply.session) : []), { text }];
  }
  const cur = s.current_key || null;
  let head: PanelRow = { text: `key unknown · ${total}` };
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
    // the est./inferred notes describe the floor; a gateway figure has no such parts
    const est = gwComplete ? 0 : (estimated[cur] ?? 0) * s.markup;
    const inferred = gwComplete ? 0 : (s.by_key_inferred[cur] ?? 0) * s.markup;
    const verdict = [{ on: reached, text: " CAP REACHED" }, { on: premature, text: " early refusal" }]
      .find(v => v.on)?.text ?? "";
    const parts = [
      `▸ ${name(cur)} ${usd(shown)}${cap ? `/${cap.approx ? "≈" : ""}$${cap.cap_usd.toFixed(0)}` : ""}`,
      est > HALF_CENT ? ` (≈${usd(est)} est.)` : "",
      inferred > 0 ? ` (≈${usd(inferred)} inferred)` : "",
      verdict,
    ];
    // (A) one key and nothing else: the all-keys total would only repeat the key's figure
    const repeats = keys.size === 1 && Math.abs(s.billed_usd - shown) < HALF_CENT;
    head = { text: repeats ? parts.join("") : `${parts.join("")} · ${total}`, bold: reached };
  }
  // CAP REACHED is only said of the key known to be in use (user 2026-11-29): figures only here
  const others = [...keys].filter(h => h !== cur && spend(h) > HALF_CENT)
    .sort((a, b) => spend(b) - spend(a) || a.localeCompare(b)).map(h => `${name(h)} ${usd(spend(h))}`);
  if (s.unattributed_usd * s.markup > HALF_CENT) others.push(`unattributed ${usd(s.unattributed_usd * s.markup)}`);
  return [
    ...(reply.session ? sessionRows(reply.session) : []),
    head,
    ...(others.length ? [{ text: `  ${cur ? "others" : "keys"}: ${others.join(" · ")}`, dim: true }] : []),
  ];
}

/** The band's one line above the prompt: the panel's head row (current key, $/cap, today's all
 *  keys), i.e. panelRows without the session block. Pure; exported for tests. */
export function headRow(reply: Reply): PanelRow {
  // panelRows always yields a row once the session block is dropped; the ?? satisfies the index type
  return panelRows({ ...reply, session: null })[0] ?? { text: "no cost data available" };
}

/** One-line glance for surfaces that seat the pane as a widget (clicks may not reach it). */
export function glanceRow(reply: Reply): string {
  const s = reply.data;
  if (!s) return "💸 cost panel: no data yet";
  return `💸 ${usd(s.billed_usd)} today`;
}
