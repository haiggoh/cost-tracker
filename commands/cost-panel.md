---
description: Open/close the dedicated cost panel pane — per-key spend against each key's own cap, read from `cost-tracker statusline --fast --json`
---

Run the plugin's `cost-panel` command handler (the pane mod): it opens the **Cost** pane
wherever the surface seats it (beside the transcript in fullscreen, above the prompt
otherwise, a widget in the desktop app).

Lead your reply with `💸 cost-panel:` — the mark says which plugin produced the pane.

The pane reads `cost-tracker statusline --fast --json`, the same per-key producer the status
line reads — no MCP server, no shared-scope snapshot. Rows: today's date (UTC); the all-keys
total in gateway $ (never divided by a single key's cap); then one row per key — label (or
last-4 hint), gateway $ = (ledger slice + desktop-transcript estimate) × markup, its own cap
("≈" when approximate), CAP REACHED, gateway refusal or early-refusal note. Sub-rows:
"of which estimated $X (desktop transcripts, no ledger line)" for Code-tab and Cowork spend,
"of which inferred $X" for spend attributed by an untagged key prefix.

Per-key figures are a floor — other clients on the same key are not seen from this machine.
Then unattributed spend and the total "estimated, no ledger line" figure. Unreadable CLI
output shows an error line, never $0.00.

Refresh is single-flight (one in flight), at most every 30 s, only while the pane is
mounted; a closed pane runs nothing.
