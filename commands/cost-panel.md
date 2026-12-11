---
description: Open/close the dedicated cost panel pane — per-key spend against each key's own cap, read from `cost-tracker statusline --fast --json`
---

Run the plugin's `cost-panel` command handler (the pane mod): it opens the **Cost** pane
wherever the surface seats it (beside the transcript in fullscreen, above the prompt
otherwise, a widget in the desktop app).

Lead your reply with `💸 cost-panel:` — the mark says which plugin produced the pane.

The pane reads `cost-tracker statusline --fast --json`, the same per-key producer the status
line reads — no MCP server. It is at most four rows, status-line style:

1. this session from `cost-tracker session-info --session <id>`: model, effort, ctx, 5h/7d, session $
2. dir · branch · worktree · +added/−removed
3. `▸` the key THIS session pays with, exactly as the status line shows it — gateway $ = (ledger
   slice + desktop-transcript estimate) × markup against its own cap, `(≈$X est.)`,
   `(≈$X inferred)`, CAP REACHED — then today's all-keys total (never divided by one key's cap;
   the gateway's own sum beside it when every spending key has one)
4. `others:` every other key and the unattributed remainder, biggest first, figures only

A field the surface cannot supply is left out, never shown as 0; an unknown current key reads
`key unknown` and gets no cap verdict. Unreadable CLI output shows an error line, never $0.00.
`cost-tracker keys` keeps the full per-key breakdown.

Refresh is single-flight (one in flight), at most every 30 s, only while the pane is
mounted; a closed pane runs nothing.
