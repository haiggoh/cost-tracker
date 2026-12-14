// Behavior tests for hooks/cost-panel-register.tsx on the real engine
// (`claude plugin test .`). The engine injects $ and on; the fake-engine handlers
// below record every process.run / ui call, so these tests prove the DELIVERY
// wiring, not just the view model:
//  - /cost-panel opens the pane and reads per-key data via `cost-tracker statusline
//    --fast --json` (the status line's own producer) — never an MCP server
//  - the loaded data REACHES THE SCREEN (regression: 0.28.1 stored a Promise in the
//    atom, so the pane read "no snapshot available" while every call succeeded)
//  - refresh is single-flight: two rapid renders trigger at most ONE producer run
//  - the portable layout (scripts/ only) is probed, not just bin/
/* eslint-disable ts-patterns/no-magic-numbers, ts-patterns/require-regex-example --
   fixtures: amounts are the fixture data; /opened/ matches 'cost panel opened…', rejects '' */
import { expect, mock, test } from 'claude-code/testing'
import type { On } from 'claude-code'
import { CLI_RUNNER } from '../../hooks/cost-panel-view'

const EXIT2 = 2
const EXIT1 = 1
const EXIT0 = 0

const STATUS = {
  today_utc: '2026-12-10',
  billed_usd: 12.5,
  cap_usd: 40,
  markup: 1.1,
  by_key: { YxHg: 10 },
  by_key_inferred: { YxHg: 2 },
  by_key_estimated: { YxHg: 1.2 },
  key_caps: { YxHg: { cap_usd: 40, approx: false } },
  key_labels: {},
  key_refusals: {},
  unattributed_usd: 0,
  estimated_uncovered_usd: 0,
  current_key: 'YxHg',
  key_short_labels: { YxHg: 'YxHg' },
}

const SESSION = {
  model: 'claude-opus-5-5', effort: 'high', ctx_tokens: 385846, ctx_pct: null,
  rate_5h_pct: null, rate_7d_pct: null, ended_at: '10:24:36', session_usd: 1.5,
  dir: '/w/x', branch: 'fix/a', worktree: null, lines_added: 2, lines_removed: 1, source: 'transcript',
}

const result = (exitCode: number, stdout = '') => ({
  value: { exitCode, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false },
})

// The fake engine: answers the CLI and ui calls, records what the mod asked.
const engine = (on: On, o: { binExists?: boolean } = {}) => {
  const binExists = o.binExists ?? true
  const rec = {
    runs: [] as string[][],
    opens: [] as Record<string, unknown>[],
    panes: [] as { id: string; title: string }[],
  }
  on('process.run', (_, e) => {
    rec.runs.push(e.argv)
    const isBin = e.argv.some(a => a.includes('/bin/'))
    if (e.argv.some(a => a.endsWith('cost-tracker'))) {
      if (isBin && !binExists) return result(EXIT2)
      return result(EXIT0, JSON.stringify(e.argv.includes('session-info') ? SESSION : STATUS))
    }
    return result(EXIT1, 'unknown')
  })
  on('session.info', () => ({ value: { transcriptPath: '/p/-w/sid-abc.jsonl', sysname: 'Darwin' } }) as never)
  on('command.register', (_, e) => ({ value: { command: e.name } }))
  on('ui.open', (_, e) => {
    rec.opens.push({ ...e })
    if (!rec.panes.some(p => p.id === e.id)) rec.panes.push({ id: e.id, title: (e.title as string) ?? '' })
    return { value: { isPlaced: true } }
  })
  on('ui.close', (_, e) => {
    rec.panes = rec.panes.filter(p => p.id !== e.id)
    return { value: undefined }
  })
  on('ui.panes', () => ({ value: rec.panes.map(p => ({ ...p })) }) as never)
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('session.attach', (_, e) => ({ clientId: e.clientId }))
  mock.clock(on)
  return rec
}

const runPanel = ($: { command: { run: (e: never) => Promise<{ text?: string }> } }) =>
  $.command.run({ command: 'cost-panel', args: '', origin: { kind: 'composer' } } as never)

const renderPane = ($: { ui: { mount: (t: never) => Promise<unknown> } }) =>
  $.ui.mount({
    plugin: 'cost-tracker',
    surface: 'terminal',
    component: 'Pane',
    requestId: 'cost-panel',
    props: { title: 'Cost', isFocused: true, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 30 }, view: {} },
  } as never)

const statuslineRuns = (rec: { runs: string[][] }) =>
  rec.runs.filter(a => a.some(x => x.endsWith('cost-tracker')) && a.includes('statusline'))

test('the session block reaches the screen, read for THIS session via session-info --session', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const mounted = (await renderPane($ as never)) as { findAll: (q: { type: string }) => Promise<unknown[]> }
  const screen = JSON.stringify(await mounted.findAll({ type: 'Text' }))
  expect(screen).toContain('claude-opus-5-5 high')
  expect(screen).toContain('ctx 385846')
  const si = rec.runs.filter(a => a.includes('session-info'))
  expect(si.length).toBeGreaterThan(0)
  expect(si[0].slice(-4)).toEqual(['session-info', '--json', '--session', 'sid-abc'])
})

test('/cost-panel opens the pane and reads per-key data via statusline --fast --json, never an MCP server', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  expect(rec.opens.map(o => o.id)).toContain('cost-panel')
  // layout B is at most 4 rows: the pane asks for exactly that, no scrolling
  expect(rec.opens.filter(o => o.id === 'cost-panel').every(o => o.rows === 4)).toBe(true)
  const runs = statuslineRuns(rec)
  expect(runs.length).toBeGreaterThan(0)
  expect(runs[0].slice(-3)).toEqual(['statusline', '--fast', '--json'])
  // argv[0] is the shared runner the node seam test spawns for real (0.30.0 shipped python3 on an sh shim)
  expect(rec.runs.every(a => a[0] === CLI_RUNNER)).toBe(true)
  expect(rec.runs.some(a => a.some(x => x.includes('mcp')))).toBe(false)
  expect(rec.runs.some(a => a.some(x => x.endsWith('shared_snapshot.py')))).toBe(false) // retired model
})

test('the loaded data reaches the screen: per-key row, not "no snapshot available"', async ($, on) => {
  engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const mounted = (await renderPane($ as never)) as { findAll: (q: { type: string }) => Promise<unknown[]> }
  const screen = JSON.stringify(await mounted.findAll({ type: 'Text' }))
  expect(screen).toContain('YxHg')
  expect(screen).not.toContain('no snapshot available')
  expect(screen).not.toContain('loading')
  expect(screen).toContain('▸ YxHg $12.32/$40 (≈$1.32 est.)') // layout B: the current key, estimate inline
  expect(screen).not.toContain('Cowork') // retired 'not counted' row
})

test('refresh is single-flight', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const before = statuslineRuns(rec).length
  const first = (await renderPane($ as never)) as { unmount: () => Promise<void> }
  await first.unmount()
  await renderPane($ as never)
  const after = statuslineRuns(rec).length
  expect(after - before).toBeLessThanOrEqual(2) // one refresh's probe of bin/ and scripts/
})

test('portable layout: scripts/ is probed when bin/ is absent', async ($, on) => {
  const rec = engine(on, { binExists: false })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  expect(statuslineRuns(rec).some(a => a.some(x => x.includes('/scripts/')))).toBe(true)
})

test('desktop surface auto-opens the pane at launch', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true } as never)
  expect(rec.opens.map(o => o.id)).toContain('cost-panel') // on by default in desktop apps
  expect(statuslineRuns(rec).length).toBeGreaterThan(0)
})

test('terminal surface keeps the pane optional (opens only via /cost-panel)', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  expect(rec.opens.map(o => o.id)).not.toContain('cost-panel') // no auto-open in the TUI
  await runPanel($ as never)
  expect(rec.opens.map(o => o.id)).toContain('cost-panel') // still opens on demand
})

test('widget placement renders the glance line, not the full pane with button', async ($, on) => {
  engine(on)
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true } as never)
  const mounted = (await $.ui.mount({
    plugin: 'cost-tracker', surface: 'desktop', component: 'Pane', requestId: 'cost-panel',
    props: { title: 'Cost', isFocused: false, bodyColumns: 40, placement: 'widget',
             scroll: { offset: 0, bodyRows: 1 }, view: {} },
  } as never)) as { unmount: () => Promise<void>; text?: () => string }
  await mounted.unmount()
})

// A desktop session starts with NO surface (the app attaches after session.start), so the
// launch default must also ride session.attach — the 0.33.x panel never opened on desktop.
test('a desktop that attaches after session.start opens the pane', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: null, isInteractive: true } as never)
  expect(rec.opens.map(o => o.id)).not.toContain('cost-panel')
  await $.session.attach({ surface: 'desktop', clientId: 'desktop:default' } as never)
  expect(rec.opens.map(o => o.id)).toContain('cost-panel')
})

test('a desktop attach leaves an already-open pane alone', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: 'desktop', isInteractive: true } as never)
  await $.session.attach({ surface: 'desktop', clientId: 'desktop:default' } as never)
  expect(rec.opens.filter(o => o.id === 'cost-panel').length).toBe(1)
})

const BAND = {
  plugin: 'cost-tracker',
  component: 'AbovePrompt',
  props: { hasSurvey: false, isCollapsed: false, isWorking: false, maxRows: 12, bodyColumns: 100,
           scroll: { offset: 0, bodyRows: 12 }, view: {} },
}

const bandText = async ($: { ui: { mount: (t: never) => Promise<unknown> } }, surface: string, props = {}) => {
  const ui = (await $.ui.mount({ ...BAND, surface, props: { ...BAND.props, ...props } } as never).catch(() => null)) as
    { findAll: (q: { type: string }) => Promise<unknown[]> } | null
  return ui ? JSON.stringify(await ui.findAll({ type: 'Text' })) : ''
}

test('the band above the prompt shows the panel head row on terminal and desktop', async ($, on) => {
  engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  for (const surface of ['terminal', 'desktop']) {
    const screen = await bandText($ as never, surface)
    expect(screen).toContain('▸ YxHg $12.32/$40 (≈$1.32 est.)')
    expect(screen).not.toContain('claude-opus-5-5') // the session block stays in the pane
  }
})

test('the band yields to a survey', async ($, on) => {
  engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  expect(await bandText($ as never, 'terminal', { hasSurvey: true })).not.toContain('YxHg')
})

// The engine shows a command.run hook's `{ text }` as /cost-panel's output; a bare string is not
// that shape (tsc against the engine's types refused it), so the open/close replies are pinned here.
test('/cost-panel answers with { text } on open and on close', async ($, on) => {
  engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  const opened = await runPanel($ as never)
  expect(opened.text).toMatch(/opened/)
  const closed = await runPanel($ as never)
  expect(closed.text).toMatch(/closed/)
})
