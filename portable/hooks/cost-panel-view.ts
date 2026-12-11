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
  /** desktop-transcript estimate per key, on top of by_key (absent before 0.29) */
  by_key_estimated?: Record<string, number>;
  /** the gateway's OWN spend for today's window, already gateway $ (absent before 0.29) */
  by_key_gateway?: Record<string, number>;
  key_caps: Record<string, KeyCap>;
  key_labels: Record<string, string>;
  key_refusals: Record<string, KeyRefusal>;
  unattributed_usd: number;
  estimated_uncovered_usd: number;
  /** the part of estimated_uncovered_usd no key claims, list $ (absent before 0.29) */
  estimated_no_key_usd?: number;
  /** why the gateway gave no figures (e.g. this key may not read /user/info); null after a good answer */
  gateway_error?: string | null;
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

const LABEL_WIDTH = 18;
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

/** The status line's three lines from session-info; a null field is left out, never shown as 0. */
export function sessionRows(i: SessionInfo): PanelRow[] {
  const ctx = i.ctx_tokens === null ? null : `ctx ${i.ctx_tokens}${i.ctx_pct === null ? "" : ` ${pct(i.ctx_pct)}`}`;
  const line1 = join([
    [i.model, i.effort].filter(Boolean).join(" ") || null, ctx,
    i.rate_5h_pct !== null && `5h ${pct(i.rate_5h_pct)}`, i.rate_7d_pct !== null && `7d ${pct(i.rate_7d_pct)}`,
  ]);
  const line2 = join([i.session_usd !== null && `session ${usd(i.session_usd)}`, i.ended_at && `ended ${i.ended_at}`]);
  const lines = i.lines_added === null && i.lines_removed === null ? null : `+${i.lines_added ?? 0}/-${i.lines_removed ?? 0}`;
  const line3 = join([i.dir && (i.dir.split("/").pop() || i.dir), i.branch, i.worktree, lines]);
  const missing = ([["ctx %", i.ctx_pct], ["5h %", i.rate_5h_pct], ["7d %", i.rate_7d_pct]] as const)
    .filter(([, v]) => v === null).map(([name]) => name);
  return [
    ...[line1, line2, line3].filter(Boolean).map((text): PanelRow => ({ text })),
    ...(missing.length ? [{ text: `not on this surface: ${missing.join(", ")}`, dim: true }] : []),
  ];
}

/** data -> display rows. Pure; exported for tests. Mirrors cost-tracker's per-key report block. */
export function panelRows(reply: Reply): PanelRow[] {
  const s = reply.data;
  if (!s) return [{ text: reply.error ?? "no cost data available", bold: true }];
  const estimated = s.by_key_estimated ?? {};
  const gateway = s.by_key_gateway ?? {};
  const keys = new Set([...Object.keys(s.by_key), ...Object.keys(s.by_key_inferred), ...Object.keys(estimated),
    ...Object.keys(gateway)]);
  // = cost-tracker's key_row_total: ledger slice + transcript estimate, so panel, report and
  // status line show one figure per key
  const spend = (h: string) => ((s.by_key[h] ?? 0) + (estimated[h] ?? 0)) * s.markup;
  // the gateway sum is the dashboard's figure — only honest when no spending key lacks one
  const gwComplete = Object.keys(gateway).length > 0 && [...keys].every(h => spend(h) <= HALF_CENT || h in gateway);
  const gwSum = Object.values(gateway).reduce((a, v) => a + v, 0);
  // a pre-0.29 JSON has no split: the remainder is the uncovered estimate minus the keyed part
  const noKey = (s.estimated_no_key_usd
    ?? Math.max(0, s.estimated_uncovered_usd - Object.values(estimated).reduce((a, v) => a + v, 0))) * s.markup;
  const rows: PanelRow[] = [
    ...(reply.session ? sessionRows(reply.session) : []),
    { text: `today ${s.today_utc} (UTC)`, bold: true },
    // caps are per key, so the all-keys total is never divided by one of them
    { text: `${usd(s.billed_usd)} total, all keys${gwComplete ? ` · gateway ${usd(gwSum)}` : ""}`, bold: true },
    // dogfood 2026-12-10: this sits UNDER the total — it is part of it, not spend on top
    ...(noKey > HALF_CENT ? [{ text: `  of which no key known ${usd(noKey)} (estimated)`, dim: true }] : []),
  ];
  if (keys.size) {
    rows.push({ text: "per key, gateway $ from this machine — a floor: other clients on the same key are not seen", dim: true });
    if (!Object.keys(gateway).length && s.gateway_error) {
      rows.push({ text: `gateway figure unavailable: ${s.gateway_error} — floor only`, dim: true });
    }
    const sorted = [...keys].sort((a, b) => spend(b) - spend(a) || a.localeCompare(b));
    rows.push(...sorted.flatMap((h): PanelRow[] => {
      const shown = spend(h);
      const cap = s.key_caps[h];
      const ref = s.key_refusals[h];
      const premature = ref?.premature === true;
      const gw = gateway[h];
      // the gateway's own figure decides; the floor still can when the gateway lags (= the CLI)
      const judged = gw === undefined ? shown : Math.max(shown, gw);
      const reached = !premature && (ref !== undefined || (cap !== undefined && !cap.approx && judged >= cap.cap_usd));
      let text = `  ${(s.key_labels[h] || h).padEnd(LABEL_WIDTH)} ${usd(shown)}`;
      if (cap) text += `/${cap.approx ? "≈" : ""}$${cap.cap_usd.toFixed(0)}`;
      if (gw !== undefined) text += `  gateway ${usd(gw)}`;
      if (reached) text += " CAP REACHED";
      if (ref) {
        text += premature
          ? `   early refusal — key still in use by ${ref.serving ?? 0} session(s)`
          : `   gateway: refused at ${usd(ref.cost_usd)} (${ref.at})`;
      }
      const est = (estimated[h] ?? 0) * s.markup;
      const inferred = (s.by_key_inferred[h] ?? 0) * s.markup;
      return [
        { text, bold: reached },
        ...(est > HALF_CENT ? [{ text: `    of which estimated ${usd(est)} (desktop transcripts, no ledger line)`, dim: true }] : []),
        ...(inferred > 0 ? [{ text: `    of which inferred ${usd(inferred)}`, dim: true }] : []),
      ];
    }));
  }
  if (s.unattributed_usd) {
    rows.push({ text: `  ${"unattributed".padEnd(LABEL_WIDTH)} ${usd(s.unattributed_usd * s.markup)}` });
  }
  return rows;
}

/** One-line glance for surfaces that seat the pane as a widget (clicks may not reach it). */
export function glanceRow(reply: Reply): string {
  const s = reply.data;
  if (!s) return "💸 cost panel: no data yet";
  return `💸 ${usd(s.billed_usd)} today`;
}
