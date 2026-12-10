---
description: Open/close the dedicated cost panel pane — per-key spend against each key's own cap, read from `cost-tracker statusline --fast --json`
---

Run the plugin's `cost-panel` command handler (the pane mod): it opens the **Cost** pane
wherever the surface seats it (beside the transcript in fullscreen, above the prompt
otherwise, a widget in the desktop app).

Lead your reply with `💸 cost-panel:` — the mark says which plugin produced the pane.

The pane reads `cost-tracker statusline --fast --json`, the same per-key producer the status
line reads — no MCP server, no shared-scope snapshot. On top, the status line's own fields for
THIS session from `cost-tracker session-info --session <id>` (model, effort, ctx, session $,
ended time, dir · branch · worktree · +added/−removed); fields the surface cannot supply are
named on a "not on this surface" row, never shown as 0. Then today's date (UTC); the all-keys
total in gateway $ (never divided by a single key's cap), with the gateway's own sum beside it
when every spending key has a gateway figure; under it "of which no key known $X (estimated)"
— spend inside the total that no key claims; then one row per key — label (or
last-4 hint), gateway $ = (ledger slice + desktop-transcript estimate) × markup, its own cap
("≈" when approximate), CAP REACHED, gateway refusal or early-refusal note. Sub-rows:
"of which estimated $X (desktop transcripts, no ledger line)" for Code-tab and Cowork spend,
"of which inferred $X" for spend attributed by an untagged key prefix.

Per-key figures are a floor — other clients on the same key are not seen from this machine.
When the gateway gives no figures, a row says why (e.g. this key may not read `/user/info`).
Then unattributed spend. Unreadable CLI output shows an error line, never $0.00.

Refresh is single-flight (one in flight), at most every 30 s, only while the pane is
mounted; a closed pane runs nothing.
