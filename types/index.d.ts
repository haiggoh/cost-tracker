// The cost panel's $.state contract: the values hooks/cost-panel-register.tsx keeps for
// the session (claude plugin validate holds every $.state key the module names to it).
// Self-contained by rule: the value types are written here, and hooks/cost-panel-view.ts imports them.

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
  /** today's savings from free-agent dispatches, list $; null when there is no savings ledger */
  local_saved_usd?: number | null;
  /** today's phantom of every free session (what it would have cost at Opus prices), list $ */
  local_phantom_usd?: number | null;
  /** the two above at the phantom basis (stored x phantom_factor); absent before 0.38 */
  local_saved_basis_usd?: number | null;
  local_phantom_basis_usd?: number | null;
  /** the price they are shown at: basis x assumed caching (0.5 x 0.134 by default since 0.39; 0.095 in 0.38); absent before 0.38 */
  phantom_factor?: number;
  /** that price in words, e.g. "Sonnet 5.5, caching assumed" */
  phantom_basis?: string;
}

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
  /** the lane this session runs on, from the base URL the mod passed (absent before 0.37) */
  session_kind?: "local" | "free_api" | "cloud" | "unknown";
  /** what a free session saved (its cost-state is its phantom); null for a paid or unreadable one */
  session_saved_usd?: number | null;
}

/** One UTC day of `cost-tracker range`: the gateway's kept record where there is one, else ledger + estimate. */
export interface RangeDay {
  day: string;
  usd: number;
  source: "gateway" | "estimate";
  /** what free sessions saved that day, list $ (absent before 0.37); never part of `usd` */
  phantom_usd?: number;
}

/** `cost-tracker range --days N --json`, contract 1. */
export interface Range {
  contract: 1;
  n: number;
  /** epoch s */
  generated_at: number;
  days: RangeDay[];
  /** the known keys' caps summed; null with fewer than two keys */
  cap_usd: number | null;
  total_usd: number;
  avg_usd: number;
  peak_day: string | null;
}

/** What the pane keeps per window: a value, a rebuild under way since `since` (epoch s), or an error. */
export interface RangeReply {
  data: Range | null;
  pending: boolean;
  since?: number;
  error?: string;
}

export interface Reply {
  data: Statusline | null;
  error?: string;
  /** the status-line block above the key rows; absent when session-info had nothing */
  session?: SessionInfo | null;
}

declare module 'claude-code' {
  interface PluginState {
    'cost-tracker': {
      /** the last statusline + session-info read the pane and the band draw from; null before the first */
      'cost-panel-snapshot': Reply | null
      /** true while a refresh runs: one in flight at most */
      'cost-panel-refreshing': boolean
      /** epoch ms of the last refresh start, 0 before the first */
      'cost-panel-last-refresh': number
      /** which view the pane draws: today's keys, or the last 7 / 30 days (0.36.0) */
      'cost-panel-window': 'today' | '7' | '30'
      /** the last `range --days N --fast --json` read per window; null before the first */
      'cost-panel-range-7': RangeReply | null
      'cost-panel-range-30': RangeReply | null
      /** $.clock ms of the last range read start, 0 before the first; true while one runs */
      'cost-panel-range-at': number
      'cost-panel-range-busy': boolean
    }
  }
}
