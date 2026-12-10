// Pure view model for the cost panel pane — no engine imports, so node --test
// can exercise every data state directly. The register.tsx mod wraps this with
// ink components. The data is `cost-tracker statusline --fast --json`: the same
// per-key producer the status line reads (the shared-scope snapshot the panel used
// before 0.29 was retired 2026-11-24 with the per-key budget model).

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
  /** the Codex-inferred part of by_key, same axis */
  by_key_inferred: Record<string, number>;
  key_caps: Record<string, KeyCap>;
  key_labels: Record<string, string>;
  key_refusals: Record<string, KeyRefusal>;
  unattributed_usd: number;
  estimated_uncovered_usd: number;
}

export interface Reply {
  data: Statusline | null;
  error?: string;
}

export interface PanelRow {
  text: string;
  dim?: boolean;
  bold?: boolean;
}

const LABEL_WIDTH = 18;
const CENTS = 2;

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

/** data -> display rows. Pure; exported for tests. Mirrors cost-tracker's per-key report block. */
export function panelRows(reply: Reply): PanelRow[] {
  const s = reply.data;
  if (!s) return [{ text: reply.error ?? "no cost data available", bold: true }];
  const rows: PanelRow[] = [
    { text: `today ${s.today_utc} (UTC)`, bold: true },
    // caps are per key, so the all-keys total is never divided by one of them
    { text: `${usd(s.billed_usd)} total, all keys`, bold: true },
  ];
  const keys = new Set([...Object.keys(s.by_key), ...Object.keys(s.by_key_inferred)]);
  if (keys.size) {
    rows.push({ text: "per key, gateway $ from this machine — a floor: other clients on the same key are not seen", dim: true });
    const spend = (h: string) => (s.by_key[h] ?? 0) * s.markup;
    const sorted = [...keys].sort((a, b) => spend(b) - spend(a) || a.localeCompare(b));
    rows.push(...sorted.flatMap((h): PanelRow[] => {
      const shown = spend(h);
      const cap = s.key_caps[h];
      const ref = s.key_refusals[h];
      const premature = ref?.premature === true;
      const reached = !premature && (ref !== undefined || (cap !== undefined && !cap.approx && shown >= cap.cap_usd));
      let text = `  ${(s.key_labels[h] || h).padEnd(LABEL_WIDTH)} ${usd(shown)}`;
      if (cap) text += `/${cap.approx ? "≈" : ""}$${cap.cap_usd.toFixed(0)}`;
      if (reached) text += " CAP REACHED";
      if (ref) {
        text += premature
          ? `   early refusal — key still in use by ${ref.serving ?? 0} session(s)`
          : `   gateway: refused at ${usd(ref.cost_usd)} (${ref.at})`;
      }
      const inferred = (s.by_key_inferred[h] ?? 0) * s.markup;
      return [
        { text, bold: reached },
        ...(inferred > 0 ? [{ text: `    of which inferred ${usd(inferred)} (Codex)`, dim: true }] : []),
      ];
    }));
  }
  if (s.unattributed_usd) {
    rows.push({ text: `  ${"unattributed".padEnd(LABEL_WIDTH)} ${usd(s.unattributed_usd * s.markup)}` });
  }
  if (s.estimated_uncovered_usd) {
    rows.push({ text: `estimated, no ledger line: ${usd(s.estimated_uncovered_usd)}`, dim: true });
  }
  rows.push({ text: "Cowork: not counted — it leaves no usage on this machine", dim: true });
  return rows;
}

/** One-line glance for surfaces that seat the pane as a widget (clicks may not reach it). */
export function glanceRow(reply: Reply): string {
  const s = reply.data;
  if (!s) return "💸 cost panel: no data yet";
  return `💸 ${usd(s.billed_usd)} today`;
}
