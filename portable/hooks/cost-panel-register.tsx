// cost-panel mod — a pane that replaces the status line's spend rows in the terminal
// TUI: today's spend against each key's own cap, from `cost-tracker statusline --fast
// --json` (the status line's own producer). No MCP server, no inference. Works wherever
// the engine seats plugin panes: Claude Code terminal, the Claude desktop app's Code tab,
// and ChatGPT desktop's Codex mode where mods run.
import { atom, read, update } from 'claude-code'
import type { ElementTable, EngineInterface, Register, RenderChildren } from 'claude-code'
import {
  CLI_RUNNER, capText, costModel, freeCaption, glanceRow, HALF_CENT, headRow, isFreeSession, NEAR_CAP, paidKeys, parseRange, parseSessionInfo,
  parseStatusline,
  PRODUCT_NAME, PRODUCT_TITLE, rangeArgv, rangeModel, rangeStuck, resetLabel, SESSION_INFO_ARGV, sessionRows, STATUSLINE_ARGV,
  usd, VERDICT_TEXT,
  type CapState, type CostModel, type KeyLine, type RangeReply, type RangeRow, type RangeWindow, type Reply,
  type SessionInfo,
} from './cost-panel-view'

const PANE = 'cost-panel'
const REFRESH_MS = 30_000 // only while the pane is mounted; one in-flight max
// header, session (2), this key, other keys, rule, total, with a blank row between groups
const PANE_ROWS = 14
const LAYOUT_DIRS = ['bin', 'scripts'] as const // marketplace vs portable layout
const MS_PER_S = 1000
// a dim rule as wide as any surface draws: wrap="clip" cuts it at the edge (Box adds no top border)
const RULE_CELLS = 400
const RULE = '─'.repeat(RULE_CELLS)
/** The meter's fill per cap state — always beside the figure, never the only sign (color-not-only). */
const METER_COLOR: Record<CapState, string> = { ok: 'success', near: 'warning', reached: 'error', early: 'warning' }
const VERDICT_COLOR: Partial<Record<CapState, string>> = { reached: 'error', early: 'warning' }
const METER_COLS = 12 // the bar's width in cells; the figures sit beside it
const METER_GAPS = 2 // one cell between the label, the bar and the figure

const snap = atom({ plugin: 'cost-tracker', key: 'cost-panel-snapshot' } as const, null as Reply | null)
const refreshing = atom({ plugin: 'cost-tracker', key: 'cost-panel-refreshing' } as const, false)
const lastRefresh = atom({ plugin: 'cost-tracker', key: 'cost-panel-last-refresh' } as const, 0)
type PaneWindow = 'today' | '7' | '30'
const paneWindow = atom({ plugin: 'cost-tracker', key: 'cost-panel-window' } as const, 'today' as PaneWindow)
const range7 = atom({ plugin: 'cost-tracker', key: 'cost-panel-range-7' } as const, null as RangeReply | null)
const range30 = atom({ plugin: 'cost-tracker', key: 'cost-panel-range-30' } as const, null as RangeReply | null)
const rangeAt = atom({ plugin: 'cost-tracker', key: 'cost-panel-range-at' } as const, 0)
const rangeBusy = atom({ plugin: 'cost-tracker', key: 'cost-panel-range-busy' } as const, false)
const WINDOWS: readonly { id: PaneWindow; label: string }[] = [
  { id: 'today', label: 'Today' }, { id: '7', label: '7 days' }, { id: '30', label: '30 days' },
]
const RANGE_POLL_MS = 5_000 // while a rebuild is pending: re-read the cache at most this often

// The CLI lives in bin/ (marketplace layout) or scripts/ (portable layout): first one that exits 0.
// A failure keeps its reason: 2026-12-16 every run hit process.run's 30 s timeout and the panel
// could only say "failed — run it in a shell", which named neither the cause nor the command.
type CliRun = { stdout: string; why?: undefined } | { stdout: null; why: string }
type RunOutcome = { exitCode: number; stdout: string; stderr: string } | { rejected: string }
const EXIT_NOT_FOUND = 127 // sh on a layout that is absent here
const lastLine = (s: string) => s.split('\n').map(l => l.trim()).filter(Boolean).pop() ?? ''
const failureReason = (r: RunOutcome): string => {
  if ('rejected' in r) return r.rejected
  const line = lastLine(r.stderr) // a Python traceback's last line is the exception itself
  return line ? `exit ${r.exitCode}: ${line}` : `exit ${r.exitCode}`
}
const runCli = async ($: EngineInterface, argv: readonly string[]): Promise<CliRun> => {
  const runs: RunOutcome[] = await Promise.all(LAYOUT_DIRS.map(dir =>
    $.process.run([CLI_RUNNER, `${$.plugin.root}/${dir}/cost-tracker`, ...argv])
      .catch((e: unknown): RunOutcome => ({ rejected: e instanceof Error ? e.message : String(e) }))))
  const ok = runs.find(r => !('rejected' in r) && r.exitCode === 0)
  if (ok && !('rejected' in ok)) return { stdout: ok.stdout }
  // the absent layout always fails too; the reason worth showing is the other one's
  const real = runs.find(r => 'rejected' in r || r.exitCode !== EXIT_NOT_FOUND) ?? runs[0]
  return { stdout: null, why: real ? failureReason(real) : 'no layout to run' }
}
const failedText = (argv: readonly string[], why: string) =>
  `cost-tracker ${argv[0]} failed (${why}) — run: cost-tracker ${argv.join(' ')}`

// The session block reads THIS session's transcript: Desktop sends no status-line payload.
const loadSession = async ($: EngineInterface): Promise<SessionInfo | null> => {
  const path = await $.session.info().then(i => i.transcriptPath, () => '')
  const base = path.split('/').pop() ?? ''
  const id = base.endsWith('.jsonl') ? base.slice(0, -'.jsonl'.length) : ''
  if (!id) return null
  // the session's lane comes from its base URL; a surface that does not hand it over leaves the
  // argv as it was, and the panel draws the paid view
  const url = await $.env.get('ANTHROPIC_BASE_URL').catch(() => undefined)
  const { stdout } = await runCli($, [...SESSION_INFO_ARGV, '--session', id, ...(url ? ['--base-url', url] : [])])
  return stdout === null ? null : parseSessionInfo(stdout)
}

const load = async ($: EngineInterface): Promise<Reply> => {
  const [run, session] = await Promise.all([runCli($, STATUSLINE_ARGV), loadSession($)])
  const reply = run.stdout === null ? { data: null, error: failedText(STATUSLINE_ARGV, run.why) } : parseStatusline(run.stdout)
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

// The band's Panel button and /cost-panel do the same: open the pane, or close it when it is open.
const togglePane = async ($: EngineInterface): Promise<string> => {
  if ((await $.ui.panes()).some(p => p.id === PANE)) {
    await $.ui.close({ id: PANE })
    return 'cost panel closed'
  }
  const r = await $.ui.open({ id: PANE, title: PRODUCT_NAME, rows: PANE_ROWS })
  return 'reason' in r && r.reason
    ? `No surface draws the panel here yet (${r.reason})`
    : 'cost panel opened beside the conversation'
}

// at most every REFRESH_MS and only while something draws; never a standing poller
const refreshDue = async ($: EngineInterface): Promise<boolean> =>
  !(await read($, refreshing)) && Date.now() - (await read($, lastRefresh)) > REFRESH_MS

const refreshSoon = async ($: EngineInterface) => {
  if (await refreshDue($)) void refresh($)
}

const readRange = async ($: EngineInterface, n: RangeWindow): Promise<RangeReply | null> =>
  n === 7 ? read($, range7) : read($, range30)

/** One `range --fast` read (a cache read: the CLI never computes on it), one in flight at most. */
const loadRange = async ($: EngineInterface, n: RangeWindow) => {
  if (await read($, rangeBusy)) return
  await update($, rangeBusy, () => true)
  try {
    const at = await $.clock.now()
    await update($, rangeAt, () => at)
    const argv = rangeArgv(n)
    const run = await runCli($, argv)
    const reply: RangeReply = run.stdout === null
      ? { data: null, pending: false, error: failedText(argv, run.why) }
      : parseRange(run.stdout)
    if (n === 7) await update($, range7, () => reply)
    else await update($, range30, () => reply)
  } finally {
    await update($, rangeBusy, () => false)
  }
}

/** Whether the shown window's cache is worth reading again: never read, a rebuild pending (every
 *  RANGE_POLL_MS, until it is stuck: then only Refresh), or a value older than REFRESH_MS (the CLI
 *  rebuilds a stale slot in the background; this read is how its result reaches the screen). */
const rangeDue = async ($: EngineInterface, reply: RangeReply | null, nowMs: number): Promise<boolean> => {
  if (await read($, rangeBusy)) return false
  if (reply === null) return true
  const age = nowMs - (await read($, rangeAt))
  if (!reply.pending) return age > REFRESH_MS
  return reply.since !== undefined && !rangeStuck(reply.since, nowMs / MS_PER_S) && age > RANGE_POLL_MS
}

const selectWindow = async ($: EngineInterface, w: PaneWindow) => {
  await update($, paneWindow, () => w)
  if (w !== 'today') await loadRange($, Number(w) as RangeWindow)
}

/** A day's meter against the summed caps, coloured as the key meters; its figure always beside it. */
const dayState = (frac: number): CapState => (frac >= 1 ? 'reached' : frac >= NEAR_CAP ? 'near' : 'ok')

/** One key: its meter (the native control draws the name and the figures beside the bar), then the
 *  verdict word and the floor's notes. The meter's colour always comes with text (color-not-only). */
const keyCells = (ui: ElementTable, k: KeyLine, inUse: boolean) => {
  const { Box, Progress, Text } = ui
  const figure = `${usd(k.spend)}${capText(k.cap, k.approx)}`
  const name = `${inUse ? '▸ ' : ''}${k.name}`
  const verdict = k.state ? VERDICT_TEXT[k.state]?.trim() : undefined
  return [
    k.cap === null
      ? <Text key={`${k.id}-name`} weight="semibold" color={inUse ? 'suggestion' : undefined}>{name}</Text>
      : (
        <Box key={`${k.id}-meter`} width={METER_COLS + name.length + figure.length + METER_GAPS}>
          <Progress label={name} value={k.spend} max={k.cap} valueText={figure}
            color={k.state ? METER_COLOR[k.state] : 'subtle'} />
        </Box>
      ),
    k.cap === null && <Text key={`${k.id}-usd`} tabular>{figure}</Text>,
    verdict && k.state && <Text key={`${k.id}-verdict`} bold color={VERDICT_COLOR[k.state]}>{verdict}</Text>,
    k.est > HALF_CENT && <Text key={`${k.id}-est`} dimColor size="caption">≈{usd(k.est)} est.</Text>,
    k.inferred > 0 && <Text key={`${k.id}-inf`} dimColor size="caption">≈{usd(k.inferred)} inferred</Text>,
  ]
}

const dayCells = (ui: ElementTable, r: RangeRow) => {
  const { Box, Progress, Text } = ui
  const figure = usd(r.usd)
  return [
    r.frac === null
      ? <Text key={`${r.label}-label`} tabular>{r.label}</Text>
      : (
        <Box key={`${r.label}-meter`} width={METER_COLS + r.label.length + figure.length + METER_GAPS}>
          <Progress label={r.label} value={r.frac} max={1} valueText={figure} color={METER_COLOR[dayState(r.frac)]} />
        </Box>
      ),
    r.frac === null && <Text key={`${r.label}-usd`} tabular>{figure}</Text>,
    r.source === 'estimate' && <Text key={`${r.label}-est`} dimColor size="caption">est.</Text>,
    r.saved !== null && <Text key={`${r.label}-saved`} color="success" size="caption">{`saved ${usd(r.saved)}`}</Text>,
  ]
}

/** Today's spend over all keys, then the gateway's own sum against the known keys' caps summed. */
const totalCells = (ui: ElementTable, m: CostModel) => {
  const { Text } = ui
  const g = m.gateway
  return [
    <Text key="t-label" dimColor>today</Text>,
    <Text key="t-usd" tabular weight="semibold">{usd(m.billed)}</Text>,
    <Text key="t-all" dimColor>all keys</Text>,
    g && <Text key="g-label" dimColor>gateway</Text>,
    g && <Text key="g-usd" tabular weight="semibold">{usd(g.spend)}<Text dimColor>{capText(g.cap, g.approx)}</Text></Text>,
    g && g.asOf !== '' && <Text key="g-asof" dimColor size="caption">{g.asOf.trim()}</Text>,
  ]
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
    if (e.surface === 'desktop') await $.ui.open({ id: PANE, title: PRODUCT_NAME, rows: PANE_ROWS })
    return next(e)
  })

  // A desktop session starts with no surface (the app attaches after session.start, so
  // e.surface is null there): the launch default rides the attach. An open pane is left alone.
  on('session.attach', { surface: 'desktop' }, async ($, e, next) => {
    if (!(await $.ui.panes()).some(p => p.id === PANE)) {
      await $.ui.open({ id: PANE, title: PRODUCT_NAME, rows: PANE_ROWS })
    }
    return next(e)
  })

  // The band above the prompt: the key in use on its meter, today's totals, Refresh and Panel.
  // Other mods draw their own rows in this band, stacked by AbovePromptList in chain order; ours sits
  // ABOVE ponytail's (user 2026-12-14), so a blank row and a dim rule close ours off beneath it.
  // shortcut: drawn even when no row follows (a row cannot see its neighbours, and a list hook may
  // only hide, reorder or wrap whole rows), so with no other band the rule sits on the prompt.
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    if (e.props.hasSurvey) return next(e)
    // next(e) rejects only when nothing answers beneath (the test kit): the band still draws
    const below = await next(e).catch(() => undefined)
    const reply = (await read($, snap)) ?? { data: null, error: 'cost: loading…' }
    await refreshSoon($) // the draw's last await: see the pane's note
    const ui = $.ui.resolve(e)
    const { Box, Button, Text } = ui
    const m = costModel(reply)
    // bodyColumns counts terminal cells; a graphical surface draws Buttons wider than their cells
    const width = e.surface === 'terminal' ? e.props.bodyColumns : undefined
    const rule = (k: string) => <Text key={k} dimColor wrap="clip">{RULE}</Text>
    const gap = (k: string) => <Box key={k} height={1} />
    // a free session pays nothing: its band says what it saved, never a paid key's meter
    const bandCells = () => {
      if (isFreeSession(reply.session) && m.kind !== 'error') {
        return [<Text key="saved" color="success" wrap="truncate">{headRow(reply).text}</Text>]
      }
      if (m.kind !== 'keys') return [<Text key="msg" dimColor wrap="truncate">{m.kind === 'error' ? m.error : m.windows}</Text>]
      return [
        ...(m.current ? keyCells(ui, m.current, true) : [<Text key="unknown" dimColor>key unknown</Text>]),
        ...(m.showTotal || !m.current ? totalCells(ui, m) : []),
      ]
    }
    const cells = bandCells()
    const mine = (
      <Box key="cost-band" flexDirection="row" alignItems="center" gap={2} width={width}>
        {cells}
        <Box flexGrow={1} />
        <Button key="cost-refresh" plain label="Refresh" onPress={() => void refresh($)} />
        <Button key="cost-panel" label="Panel" onPress={() => void togglePane($)} />
      </Box>
    )
    // no width on the Box that holds `below`: the engine refuses its own node under a sized Box
    return (
      <Box flexDirection="column">
        {mine}
        {gap('gap-below')}
        {rule('rule-below')}
        {below}
      </Box>
    )
  })

  on('command.run', { command: 'cost-panel' }, async ($) => {
    await reload($)
    return { text: await togglePane($) }
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, async ($, e) => {
    const ui = $.ui.resolve(e)
    const { Box, Button, Text } = ui
    const reply = (await read($, snap)) ?? { data: null, error: 'loading…' }
    const updated = await read($, lastRefresh)
    const shown = await read($, paneWindow)
    const n = shown === 'today' ? null : (Number(shown) as RangeWindow)
    const rr = n === null ? null : await readRange($, n)
    const nowMs = await $.clock.now()
    // the LAST awaits of the draw: what they start writes state, and a write while ui.render is still
    // dispatching is denied (drawing is pure) — so they only decide, and the work starts unawaited
    const todayDue = await refreshDue($)
    const rangeIsDue = n !== null && (await rangeDue($, rr, nowMs))
    if (todayDue) void refresh($)
    if (n !== null && rangeIsDue) void loadRange($, n)
    // A desktop widget is a glance: clicks may not reach it, so no refresh button.
    if (e.props.placement === 'widget') {
      return <Text dimColor>{glanceRow(reply)}</Text>
    }
    const m = costModel(reply)
    const caption = (k: string, t: string) => <Text key={k} dimColor size="caption" weight="medium">{t}</Text>
    const section = (k: string, title: string, rows: RenderChildren[]) => (
      <Box key={k} flexDirection="column">
        {caption(`${k}-title`, title)}
        {rows}
      </Box>
    )
    const keyRow = (k: KeyLine, inUse: boolean) => (
      <Box key={k.id} flexDirection="row" alignItems="center" gap={2}>{keyCells(ui, k, inUse)}</Box>
    )
    const unattributed = m.unattributed > HALF_CENT && (
      <Box key="unattributed" flexDirection="row" gap={2}>
        <Text dimColor>unattributed</Text>
        <Text tabular>{usd(m.unattributed)}</Text>
      </Box>
    )
    const rangeBody = (w: RangeWindow) => {
      const title = `LAST ${w} DAYS`
      if (rr === null || rr.pending) {
        const stuck = rr?.since !== undefined && rangeStuck(rr.since, nowMs / MS_PER_S)
        return [section('range', title, [stuck
          ? (
            <Box key="range-stuck" flexDirection="row" alignItems="center" gap={2}>
              <Text color="error">the {w}-day view did not finish building</Text>
              <Button key="range-retry" label="Refresh" onPress={() => void loadRange($, w)} />
            </Box>
          )
          : <Text key="range-loading" dimColor>building the {w}-day view…</Text>])]
      }
      if (rr.data === null) return [section('range', title, [<Text key="range-error" color="error">{rr.error}</Text>])]
      const r = rangeModel(rr.data)
      return [
        section('range', title, r.rows.map(row => (
          <Box key={`d-${row.label}`} flexDirection="row" alignItems="center" gap={2}>{dayCells(ui, row)}</Box>
        ))),
        <Text key="range-rule" dimColor wrap="clip">{RULE}</Text>,
        <Text key="range-sum" dimColor>{`average ${usd(r.avg)}/day · peak ${r.peak}`}</Text>,
      ]
    }
    const free = isFreeSession(reply.session)
    const savedRow = <Text key="saved" color="success">{headRow(reply).text}</Text>
    const todayBody = () => {
      if (m.kind !== 'keys') {
        const msg = <Text key="msg" color={m.kind === 'error' ? 'error' : undefined}>{m.kind === 'error' ? m.error : m.windows}</Text>
        return free && m.kind === 'windows' ? [savedRow, msg] : [msg]
      }
      const total = <Box key="total" flexDirection="row" alignItems="center" gap={2}>{totalCells(ui, m)}</Box>
      const rule = <Text key="rule" dimColor wrap="clip">{RULE}</Text>
      // a free session leads with what it saved; the keys below are other sessions' spend, none in use
      const note = free ? freeCaption(reply) : null
      if (free) return [savedRow, note && <Text key="saved-note" dimColor size="caption">{note}</Text>, section('paid-keys', 'PAID KEYS TODAY', [...paidKeys(m).map(k => keyRow(k, false)), unattributed]), rule, total]
      return [
        section('this-key', 'THIS KEY', [m.current ? keyRow(m.current, true) : <Text key="unknown" dimColor>key unknown</Text>]),
        (m.others.length > 0 || unattributed) &&
          section('other-keys', 'OTHER KEYS TODAY', [...m.others.map(k => keyRow(k, false)), unattributed]),
        rule,
        total,
      ]
    }
    const body = n !== null ? rangeBody(n) : todayBody()
    return (
      <Box flexDirection="column" gap={1}>
        <Box key="header" flexDirection="row" alignItems="center" gap={2}>
          <Text size="title" weight="bold">{PRODUCT_TITLE}</Text>
          <Box flexGrow={1} />
          {typeof updated === 'number' && updated > 0 &&
            <Text dimColor size="caption">updated {resetLabel(updated / MS_PER_S)}</Text>}
          <Button key="cost-refresh" plain label="Refresh" onPress={() => void refresh($)} />
        </Box>
        {/* the shown window is the one solid button; `plain={false}` empties the whole draw (measured), so
            plain is passed only as true */}
        <Box key="windows" flexDirection="row" gap={1}>
          {WINDOWS.map(w => (
            <Button key={`win-${w.id}`} plain={w.id !== shown ? true : undefined} label={w.label}
              onPress={() => void selectWindow($, w.id)} />
          ))}
        </Box>
        {reply.session && (
          <Box key="session" flexDirection="column">
            {/* a free session's cost-state is its phantom: "session $X" would read as money spent */}
            {sessionRows(free ? { ...reply.session, session_usd: null } : reply.session)
              .map((r, i) => <Text key={`s${i}`} dimColor size="footnote">{r.text}</Text>)}
          </Box>
        )}
        {body}
      </Box>
    )
  })
}
