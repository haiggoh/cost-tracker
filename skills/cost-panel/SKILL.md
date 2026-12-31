---
name: cost-panel
description: "Open cost-tracker in Codex desktop's built-in browser panel. Use when asked to open or refresh the cost panel. Claude's /cost-panel mod command remains separate."
---

# Open the cost panel

In Claude Code or Claude desktop, keep using the existing registered `/cost-panel` mod command; do not launch this Codex browser adapter. The browser steps below apply only to a local Codex desktop chat.

Use this workflow in a **local Codex desktop chat** with a browser-panel tool. The existing cost-tracker backend owns every figure. No new MCP server or installation is needed.

1. Derive the plugin root by starting at the directory containing this SKILL.md and walking up two directories. Check for `bin/cost-panel.mjs` (source/marketplace) or `scripts/cost-panel.mjs` (portable). Use the first file that exists. If neither exists, check this plugin's current installed root once and report that it needs refreshing; never keep retrying a missing path.
2. Run `node --experimental-strip-types <absolute-helper-path> --help`. It must show usage and exit 0. An unsupported flag means Node >=22.6 is required; do not launch on an incompatible runtime.
3. Start the same command without `--help` in the harness's persistent command session. Capture the first JSON line's `url`. Keep the session alive; do not wait for completion before opening the page. Do not install a daemon or detach an untracked process.
4. Call the host's native `open_in_codex` tool with `target: {type: "browser", url}` and `placement: "right"`. Use the app's existing browser capability. When presenting the panel, enable its supported browser visibility capability before waiting for data. A queued response is not proof of visibility: verify the browser's selected tab URL equals the helper's returned localhost URL, then read its title and rendered rows through the documented browser API, or report visibility unverified.
Never open `hooks/cost-panel.html` as a file preview: it contains the design but no data endpoint. If that preview is visible, open the helper URL in a browser tab.

5. Report the panel open only after reading the rendered result. The page refreshes every 30 seconds while visible. A hidden/closed page stops refreshing; the helper expires after 120 seconds without requests. An expired page needs a fresh launch, not repeated Refresh clicks.

Keep gateway figures, token-derived floors, cached range dates and unknown session-key attribution visible. Do not interpret cached spend as safe headroom. Codex's model/context/free-session rows are not yet provided; never borrow a Claude session identity.

If the browser-panel tool is absent, report the missing host entry point and resolve the `cost-tracker` CLI beside the helper and run `sh <absolute-CLI-path> statusline --fast` for a text-only alternative. Do not invent an alternate slash spelling.

Before delivery, verify: source-relative helper resolved; help exited 0; native browser tool received the returned URL; rendered result or unverified visibility stated; no new MCP/config/daemon installed.
