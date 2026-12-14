// cost-panel mod — a pane that replaces the status line's spend rows in the terminal
// TUI: today's spend against each key's own cap, from `cost-tracker statusline --fast
// --json` (the status line's own producer). No MCP server, no inference. Works wherever
// the engine seats plugin panes: Claude Code terminal, the Claude desktop app's Code tab,
// and ChatGPT desktop's Codex mode where mods run.
import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'
import {
  CLI_RUNNER, glanceRow, headRow, panelRows, parseSessionInfo, parseStatusline, SESSION_INFO_ARGV, STATUSLINE_ARGV,
  type Reply, type SessionInfo,
} from './cost-panel-view'

const PANE = 'cost-panel'
const REFRESH_MS = 30_000 // only while the pane is mounted; one in-flight max
const PANE_ROWS = 4 // layout B: session, repo, current key, others — no scrolling
const LAYOUT_DIRS = ['bin', 'scripts'] as const // marketplace vs portable layout

const snap = atom({ plugin: 'cost-tracker', key: 'cost-panel-snapshot' } as const, null as Reply | null)
const refreshing = atom({ plugin: 'cost-tracker', key: 'cost-panel-refreshing' } as const, false)
const lastRefresh = atom({ plugin: 'cost-tracker', key: 'cost-panel-last-refresh' } as const, 0)

// The CLI lives in bin/ (marketplace layout) or scripts/ (portable layout): first one that exits 0.
const runCli = async ($: EngineInterface, argv: readonly string[]): Promise<string | null> => {
  const runs = await Promise.all(LAYOUT_DIRS.map(dir =>
    $.process.run([CLI_RUNNER, `${$.plugin.root}/${dir}/cost-tracker`, ...argv]).catch(() => null)))
  return runs.find(r => r !== null && r.exitCode === 0)?.stdout ?? null
}

// The session block reads THIS session's transcript: Desktop sends no status-line payload.
const loadSession = async ($: EngineInterface): Promise<SessionInfo | null> => {
  const path = await $.session.info().then(i => i.transcriptPath, () => '')
  const base = path.split('/').pop() ?? ''
  const id = base.endsWith('.jsonl') ? base.slice(0, -'.jsonl'.length) : ''
  if (!id) return null
  const out = await runCli($, [...SESSION_INFO_ARGV, '--session', id])
  return out === null ? null : parseSessionInfo(out)
}

const load = async ($: EngineInterface): Promise<Reply> => {
  const [out, session] = await Promise.all([runCli($, STATUSLINE_ARGV), loadSession($)])
  const reply = out === null ? { data: null, error: 'cost-tracker statusline failed — run it in a shell to see why' } : parseStatusline(out)
  return { ...reply, session }
}

// read() and update() are ASYNC: an unawaited read() is a Promise, which is truthy and has no
// fields — the 0.28.1 pane read "no snapshot available" and its refresh guard never let a
// refresh run, while every call succeeded.
const reload = async ($: EngineInterface) => {
  const next = await load($)
  await update($, snap, () => next)
}

const refresh = async ($: EngineInterface) => {
  if (await read($, refreshing)) return // one in-flight refresh max
  await update($, refreshing, () => true)
  try {
    await update($, lastRefresh, () => Date.now())
    await reload($)
  } finally {
    await update($, refreshing, () => false)
  }
}

export const register: Register = (on) => {
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'cost-panel',
      description: 'Open/close the cost panel (per-key spend against each key\'s cap, as the statusline)',
    })
    // Seat-aware launch (user 2026-11-22): the engine's session.start event carries the
    // surface. Desktop apps (Claude desktop Code tab, ChatGPT desktop Codex mode where
    // mods run) get the pane ON by default; the terminal TUI keeps it optional —
    // /cost-panel opens it on demand there. The band above the prompt draws on every surface,
    // so the snapshot loads at start everywhere.
    await reload($)
    if (e.surface === 'desktop') await $.ui.open({ id: PANE, title: 'Cost', rows: PANE_ROWS })
    return next(e)
  })

  // A desktop session starts with no surface (the app attaches after session.start, so
  // e.surface is null there): the launch default rides the attach. An open pane is left alone.
  on('session.attach', { surface: 'desktop' }, async ($, e, next) => {
    if (!(await $.ui.panes()).some(p => p.id === PANE)) {
      await $.ui.open({ id: PANE, title: 'Cost', rows: PANE_ROWS })
    }
    return next(e)
  })

  // One line above the prompt: the panel's head row (current key, $/cap, today's all keys).
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) return next(e)
    const reply = (await read($, snap)) ?? { data: null, error: 'cost: loading…' }
    if (!(await read($, refreshing)) && Date.now() - (await read($, lastRefresh)) > REFRESH_MS) {
      void refresh($)
    }
    const { Text } = $.ui.resolve(e)
    const row = headRow(reply)
    return <Text bold={row.bold} dimColor={!row.bold} wrap="truncate">{row.text}</Text>
  })

  on('command.run', { command: 'cost-panel' }, async ($, e) => {
    await reload($)
    const panes = await $.ui.panes()
    if (panes.some(p => p.id === PANE)) {
      await $.ui.close({ id: PANE })
      return { text: 'cost panel closed' }
    }
    const r = await $.ui.open({ id: PANE, title: 'Cost', rows: PANE_ROWS })
    // the engine shows `{ text }` as the command's output; a bare string showed nothing
    return {
      text: 'reason' in r && r.reason
        ? `No surface draws the panel here yet (${r.reason})`
        : 'cost panel opened beside the conversation',
    }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const { Box, Button, Text } = await $.ui.resolve(e)
    const reply = (await read($, snap)) ?? { data: null, error: 'loading…' }
    // Refresh at most every REFRESH_MS and only while mounted; never a standing poller.
    if (!(await read($, refreshing)) && Date.now() - (await read($, lastRefresh)) > REFRESH_MS) {
      void refresh($)
    }
    // A desktop widget is a glance: clicks may not reach it, so no refresh button.
    if (e.props.placement === 'widget') {
      return <Text dimColor>{glanceRow(reply)}</Text>
    }
    const rows = panelRows(reply)
    return (
      <Box flexDirection="column">
        {rows.map((r, i) => (
          <Text key={String(i)} bold={r.bold} dimColor={r.dim}>
            {r.text}
          </Text>
        ))}
        <Button
          onPress={() => {
            void refresh($)
          }}
        >
          refresh (no inference)
        </Button>
      </Box>
    )
  })
}
