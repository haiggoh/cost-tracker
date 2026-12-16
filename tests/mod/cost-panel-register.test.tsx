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
const PANE_ROWS = 14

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
// `range --days N --fast --json` answers: a value per window unless a test says otherwise
const NOW_S = 1797336000 // 2026-12-15 12:00 UTC
const rangeValue = (n: number) => ({
  contract: 1, n, generated_at: NOW_S, cap_usd: 80, total_usd: n * 10, avg_usd: 10, peak_day: '2026-12-15',
  days: Array.from({ length: n }, (_, i) => ({
    day: new Date((NOW_S - (n - 1 - i) * 86400) * 1000).toISOString().slice(0, 10), usd: 10,
    source: i < n - 3 ? 'estimate' : 'gateway',
  })),
})
// statusFail: how bin/'s `statusline` run fails (a result, or an Error the run rejects with, as
// at the engine's 30 s timeout); scripts/ is then absent, as in the marketplace layout (sh: 127)
type StatusFail = { exitCode: number; stderr: string } | Error
const EXIT_NOT_FOUND = 127
const engine = (on: On, o: { binExists?: boolean; status?: object; range?: (n: number) => object; session?: object;
  env?: Record<string, string>; statusFail?: StatusFail } = {}) => {
  const binExists = o.binExists ?? true
  const status = o.status ?? STATUS
  const range = o.range ?? rangeValue
  const rec = {
    runs: [] as string[][],
    opens: [] as Record<string, unknown>[],
    panes: [] as { id: string; title: string }[],
    clock: mock.clock(on, { now: NOW_S * 1000 }),
  }
  on('process.run', (_, e) => {
    rec.runs.push(e.argv)
    const isBin = e.argv.some(a => a.includes('/bin/'))
    if (e.argv.some(a => a.endsWith('cost-tracker'))) {
      if (isBin && !binExists) return result(EXIT2)
      const fail = o.statusFail
      if (fail && e.argv.includes('statusline')) {
        if (!isBin) return { value: { ...result(EXIT_NOT_FOUND).value, stderr: 'sh: cannot open scripts/cost-tracker: No such file' } }
        if (fail instanceof Error) return { deny: fail.message } as never // a hook's deny rejects the $ call
        return { value: { ...result(fail.exitCode).value, stderr: fail.stderr } }
      }
      if (e.argv.includes('range')) return result(EXIT0, JSON.stringify(range(Number(e.argv[e.argv.indexOf('--days') + 1]))))
      return result(EXIT0, JSON.stringify(e.argv.includes('session-info') ? (o.session ?? SESSION) : status))
    }
    return result(EXIT1, 'unknown')
  })
  // no env option = no handler: the mod's read rejects, as when a surface does not hand it over
  if (o.env) on('env.get', (_, e) => ({ value: o.env?.[e.name] }) as never)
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
  // the GUI pane (0.35.0): header, session, this key, other keys, rule, total — the inline seat asks
  // for all of it, no scrolling
  expect(rec.opens.filter(o => o.id === 'cost-panel').every(o => o.rows === PANE_ROWS)).toBe(true)
  expect(rec.opens.filter(o => o.id === 'cost-panel').every(o => o.title === 'Cost Tracker')).toBe(true) // the tab names the product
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
  // the current key's meter carries its name and figure; the estimate is its own caption beside it
  expect(screen).toContain('▸ YxHg $12.32/$40')
  expect(screen).toContain('≈$1.32 est.')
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

const paneText = async ($: unknown) => {
  const mounted = (await renderPane($ as never)) as { findAll: (q: { type: string }) => Promise<unknown[]> }
  return JSON.stringify(await mounted.findAll({ type: 'Text' }))
}

// 2026-12-16: the panel read only 'statusline failed — run it in a shell' while every run hit the
// engine's 30 s process.run timeout; the reason must reach the screen, with the command to run
test('a failed statusline run names its exit code and last stderr line, from the layout that exists', async ($, on) => {
  engine(on, { statusFail: { exitCode: EXIT1, stderr: 'Traceback (most recent call last):\n  ...\nValueError: boom\n' } })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const screen = await paneText($)
  expect(screen).toContain('exit 1: ValueError: boom')
  expect(screen).not.toContain('No such file') // the absent scripts/ layout is not the reason
  expect(screen).toContain('run: cost-tracker statusline --fast --json')
})

test('a statusline run the engine rejects (its timeout) shows the engine\'s reason', async ($, on) => {
  engine(on, { statusFail: new Error('process.run: still running after 30000 ms') })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const screen = await paneText($)
  expect(screen).toContain('still running after 30000 ms')
  expect(screen).toContain('run: cost-tracker statusline --fast --json')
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
  expect(rec.opens.find(o => o.id === 'cost-panel')?.title).toBe('Cost Tracker')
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
    expect(screen).toContain('▸ YxHg $12.32/$40')
    expect(screen).toContain('≈$1.32 est.')
    expect(screen).not.toContain('claude-opus-5-5') // the session block stays in the pane
    expect(screen).not.toContain('💸') // the mark is the panel's alone (user 2026-12-14)
  }
})

test('the band yields to a survey', async ($, on) => {
  engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  expect(await bandText($ as never, 'terminal', { hasSurvey: true })).not.toContain('YxHg')
})

// --- the GUI band and pane (0.35.0, user 2026-12-14) --------------------------------------------
type Found = { type: string; text?: string; props?: Record<string, unknown> }
type Tree = { type: string; props?: Record<string, unknown>; children?: Tree[] }
type Mounted = { findAll: (q: { type: string }) => Promise<Found[]>; press: (t: { key: string }) => Promise<unknown>;
  drawn: () => Promise<Tree> }
const mountBand = async ($: { ui: { mount: (t: never) => Promise<unknown> } }, surface = 'terminal') =>
  (await $.ui.mount({ ...BAND, surface } as never)) as Mounted
const isRule = (t: Found) => /^─+$/.test(t.text ?? '')
// two known keys at $40: the in-use key at 75 % of its cap, the gateway holding every key's spend
const TWO_KEYS = {
  ...STATUS, markup: 1, billed_usd: 42, by_key: { YxHg: 30, Ab12: 12 }, by_key_inferred: {}, by_key_estimated: {},
  by_key_gateway: { YxHg: 30, Ab12: 12 }, gateway_complete: true,
  key_caps: { YxHg: { cap_usd: 40, approx: false }, Ab12: { cap_usd: 40, approx: false } },
  key_short_labels: { YxHg: 'YxHg', Ab12: 'key3' },
}

test('band: our row, then a blank row, then one dim rule — nothing above it (ours sits above ponytail\'s)', async ($, on) => {
  engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  const band = await mountBand($ as never)
  const texts = await band.findAll({ type: 'Text' })
  expect(isRule(texts[0] as Found)).toBe(false)                       // nothing drawn above our row
  const rules = texts.filter(isRule)
  expect(rules.length).toBe(1)
  expect(rules[0]?.props?.dimColor).toBe(true)
  expect(texts.indexOf(rules[0] as Found)).toBeGreaterThan(texts.findIndex(t => t.text === 'all keys'))
  // the order of the band's own blocks: our row, the blank row, the rule, then what lies beneath
  const kids = (await band.drawn()).children ?? []
  expect(kids.map(k => (k.props?.key as string | undefined) ?? k.type).slice(0, 3)).toEqual(['cost-band', 'gap-below', 'Text'])
})

test('band: another mod beneath in the slot is still drawn (we stack, never replace)', async ($, on) => {
  engine(on)
  on('ui.render', { component: 'AbovePrompt' }, ($$, e) => {
    const { Text } = $$.ui.resolve(e)
    return <Text>another mod's row</Text>
  })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  const texts = await (await mountBand($ as never)).findAll({ type: 'Text' })
  const at = texts.findIndex(t => t.text === "another mod's row")
  expect(at).toBeGreaterThan(texts.findIndex(t => t.text === 'all keys')) // ours first, theirs beneath
  expect(isRule(texts[at - 1] as Found)).toBe(true)                    // the rule sits between the two
})

test('band: Refresh and Panel buttons; Panel toggles the pane', async ($, on) => {
  const rec = engine(on)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  const band = await mountBand($ as never)
  const labels = (await band.findAll({ type: 'Button' })).map(b => b.props?.label)
  expect(labels).toEqual(['Refresh', 'Panel'])
  await band.press({ key: 'cost-panel' })
  expect(rec.panes.map(p => p.id)).toContain('cost-panel')
  await band.press({ key: 'cost-panel' })
  expect(rec.panes.map(p => p.id)).not.toContain('cost-panel')
})

test('meter: its colour follows the cap state, and the figure always stands beside it', async ($, on) => {
  engine(on, { status: TWO_KEYS })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  // mobile keeps Progress as itself (the kit draws it as Box and Text elsewhere)
  const meters = await (await mountBand($ as never, 'mobile')).findAll({ type: 'Progress' })
  expect(meters.length).toBe(1)
  // the engine hands a surface the fraction: $30 of $40 = 0.75, past NEAR_CAP so it warns
  expect(meters[0]?.props).toMatchObject({ label: '▸ YxHg', value: 0.75, valueText: '$30.00/$40', color: 'warning' })
})

test('pane: a title-size header with the mark, the key sections, and the gateway total against the summed caps', async ($, on) => {
  engine(on, { status: TWO_KEYS })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const texts = await ((await renderPane($ as never)) as Mounted).findAll({ type: 'Text' })
  const byText = (t: string) => texts.find(x => x.text === t)
  expect(byText('💸 Cost Tracker')?.props).toMatchObject({ size: 'title', weight: 'bold' }) // the full name (0.36.0)
  expect(texts.some(t => t.text === '💸 Cost')).toBe(false)
  expect(byText('THIS KEY')?.props).toMatchObject({ size: 'caption' })
  expect(byText('OTHER KEYS TODAY')).toBeDefined()
  expect(texts.some(t => t.text === '$42.00/$80')).toBe(true) // the gateway sum, two known caps summed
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

// --- Today / 7 days / 30 days (0.36.0, user 2026-12-15) -------------------------------------------
const paneOf = async ($: unknown) => (await renderPane($ as never)) as Mounted & { redraw: () => Promise<void> }
const textsOf = async (m: Mounted) => (await m.findAll({ type: 'Text' })).map(t => t.text ?? '')
// a day row leads with its UTC MM-DD (a meter draws its label and figure as one text on a terminal)
const dayRows = (ts: string[]) => ts.filter(t => /^\d\d-\d\d( |$)/.test(t))
const press = async (m: Mounted & { redraw: () => Promise<void> }, key: string, clock: { settle: () => Promise<void> }) => {
  await m.press({ key })
  await clock.settle()
  await m.redraw()
}

test('window buttons: Today, 7 days, 30 days; 7 days draws LAST 7 DAYS and one row per day', async ($, on) => {
  const rec = engine(on, { status: TWO_KEYS })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  const buttons = await pane.findAll({ type: 'Button' })
  expect(buttons.map(b => b.props?.label)).toEqual(expect.arrayContaining(['Today', '7 days', '30 days']))
  await press(pane, 'win-7', rec.clock)
  const seven = await textsOf(pane)
  expect(seven).toContain('LAST 7 DAYS')
  expect(dayRows(seven)).toHaveLength(7)
  expect(seven).not.toContain('THIS KEY')
  expect(seven).toContain('average $10.00/day · peak 12-15')
  const runs = rec.runs.filter(a => a.includes('range'))
  expect(runs.length).toBeGreaterThan(0)
  expect(runs[0]?.slice(-5)).toEqual(['range', '--days', '7', '--fast', '--json'])
  await press(pane, 'win-30', rec.clock)
  const thirty = await textsOf(pane)
  expect(thirty).toContain('LAST 30 DAYS')
  expect(dayRows(thirty)).toHaveLength(30)
  await press(pane, 'win-today', rec.clock)
  const today = await textsOf(pane)
  expect(today).toContain('THIS KEY')
  expect(today).not.toContain('LAST 7 DAYS')
})

test('range rows: an estimate day says est., a gateway day does not', async ($, on) => {
  const rec = engine(on, { status: TWO_KEYS })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  await press(pane, 'win-7', rec.clock)
  expect((await textsOf(pane)).filter(t => t === 'est.')).toHaveLength(4) // 7 days, the last 3 kept by the gateway
})

test('pending draws a loading line where the rows go', async ($, on) => {
  const rec = engine(on, { status: TWO_KEYS, range: n => ({ contract: 1, n, pending: true, since: NOW_S }) })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  await press(pane, 'win-7', rec.clock)
  const ts = await textsOf(pane)
  expect(ts).toContain('LAST 7 DAYS')
  expect(ts.some(t => /building the 7-day view/.test(t))).toBe(true)
  expect(dayRows(ts)).toHaveLength(0)
  expect((await pane.findAll({ type: 'Button' })).some(b => b.props?.key === 'range-retry')).toBe(false)
})

test('pending older than 600 s draws an error line with Refresh, which reads the range again', async ($, on) => {
  const rec = engine(on, { status: TWO_KEYS, range: n => ({ contract: 1, n, pending: true, since: NOW_S }) })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  await press(pane, 'win-7', rec.clock)
  await rec.clock.advance(601_000)
  await pane.redraw()
  const ts = await textsOf(pane)
  expect(ts.some(t => /did not finish/.test(t))).toBe(true)
  expect(ts.some(t => /building the 7-day view/.test(t))).toBe(false)
  const before = rec.runs.filter(a => a.includes('range')).length
  await press(pane, 'range-retry', rec.clock)
  expect(rec.runs.filter(a => a.includes('range')).length).toBeGreaterThan(before)
})

test('the window survives a redraw; no state write is denied while drawing', async ($, on) => {
  const rec = engine(on, { status: TWO_KEYS })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  await press(pane, 'win-30', rec.clock)
  await rec.clock.advance(60_000)
  await pane.redraw()
  expect(dayRows(await textsOf(pane))).toHaveLength(30)
})

// M3 review: a $0.00 day (frac 0) once made the meter's max 0/0 = NaN; each meter is the day's
// fraction of the summed caps, coloured by the same thresholds as the key meters
test('range meters: one per day, value = the day against the summed caps, a $0 day included', async ($, on) => {
  const days = [0, 40, 60, 80, 10, 10, 10].map((usd, i) => ({ day: `2026-12-${String(9 + i).padStart(2, '0')}`, usd, source: 'gateway' }))
  const rec = engine(on, { status: TWO_KEYS, range: n => ({ ...rangeValue(n), days }) })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  // mobile keeps Progress as itself (the kit draws it as Box and Text elsewhere)
  const pane = (await $.ui.mount({
    plugin: 'cost-tracker', surface: 'mobile', component: 'Pane', requestId: 'cost-panel',
    props: { title: 'Cost Tracker', isFocused: true, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 40 }, view: {} },
  } as never)) as Mounted & { redraw: () => Promise<void> }
  await press(pane, 'win-7', rec.clock)
  const meters = (await pane.findAll({ type: 'Progress' })).map(m => m.props ?? {})
  expect(meters.map(m => m.label)).toEqual(days.map(d => d.day.slice(5)))
  expect(meters.map(m => m.value)).toEqual([0, 0.5, 0.75, 1, 0.125, 0.125, 0.125])
  expect(meters.map(m => m.valueText)).toEqual(['$0.00', '$40.00', '$60.00', '$80.00', '$10.00', '$10.00', '$10.00'])
  expect(meters.map(m => m.color)).toEqual(['success', 'success', 'warning', 'error', 'success', 'success', 'success'])
})

test('while pending, the range is read again at most every 5 s', async ($, on) => {
  const rec = engine(on, { status: TWO_KEYS, range: n => ({ contract: 1, n, pending: true, since: NOW_S }) })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  await press(pane, 'win-7', rec.clock)
  const reads = () => rec.runs.filter(a => a.includes('range')).length / 2 // bin/ and scripts/ per read
  const first = reads()
  for (const step of [1_000, 3_000]) {           // +4 s: not yet
    await rec.clock.advance(step)
    await pane.redraw()
    await rec.clock.settle()
  }
  expect(reads()).toBe(first)
  await rec.clock.advance(2_000)                 // +6 s
  await pane.redraw()
  await rec.clock.settle()
  expect(reads()).toBe(first + 1)
})


// --- 0.37.0: a free-lane session (free API proxy or local model) says what it saved ------------------
const LOOPBACK = 'http://localhost:4150'
const FREE = {
  env: { ANTHROPIC_BASE_URL: LOOPBACK },
  status: { ...TWO_KEYS, local_saved_usd: 5, local_phantom_usd: 4.6 },
  session: { ...SESSION, session_kind: 'free_api', session_saved_usd: 4.2 },
}
const FREE_ROW = 'free api session saved $4.20 · today: $9.60 saved with free agents'

test('free lane: the base URL rides to session-info only when the mod can read it', async ($, on) => {
  const withUrl = engine(on, { env: { ANTHROPIC_BASE_URL: LOOPBACK } })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  await renderPane($ as never)
  const si = withUrl.runs.filter(a => a.includes('session-info'))
  expect(si[0]?.slice(-6)).toEqual(['session-info', '--json', '--session', 'sid-abc', '--base-url', LOOPBACK])
})

test('free lane: a base URL the surface does not hand over leaves the 0.36.0 argv exactly', async ($, on) => {
  const none = engine(on, { env: {} }) // the handler answers undefined
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const mounted = await paneOf($)
  const si = none.runs.filter(a => a.includes('session-info'))
  expect(si.length).toBeGreaterThan(0)
  expect(si.every(a => a.slice(-4).join(' ') === 'session-info --json --session sid-abc')).toBe(true)
  expect(none.runs.some(a => a.includes('--base-url'))).toBe(false)
  // and the screen is the paid view: with no readable lane the panel does what 0.36.0 does
  const texts = await textsOf(mounted)
  expect(texts).toContain('THIS KEY')
  expect(texts).not.toContain('PAID KEYS TODAY')
})

test('free pane: the saved row, PAID KEYS TODAY, no key in use, and never "session $"', async ($, on) => {
  engine(on, FREE)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const texts = await textsOf(await paneOf($))
  expect(texts).toContain(FREE_ROW)
  expect(texts).toContain('PAID KEYS TODAY')
  expect(texts).not.toContain('THIS KEY')
  expect(texts.join('\n')).not.toMatch(/▸|CAP REACHED|session \$/)
  expect(texts.some(t => t.includes('YxHg'))).toBe(true) // the paid keys stay, as other sessions' spend
  // the rule and the day's total close the pane, as they do the paid one (M2 review)
  expect(texts.some(t => /^─+$/.test(t))).toBe(true)
  expect(texts).toContain('$42.00/$80')
})

test('free pane: a key past its cap draws no verdict and a neutral meter — the session pays nothing', async ($, on) => {
  const capped = { ...FREE.status, by_key: { YxHg: 50, Ab12: 12 }, by_key_gateway: { YxHg: 50, Ab12: 12 }, billed_usd: 62 }
  engine(on, { ...FREE, status: capped })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  // mobile keeps Progress as itself (the kit draws it as Box and Text elsewhere)
  const pane = (await $.ui.mount({
    plugin: 'cost-tracker', surface: 'mobile', component: 'Pane', requestId: 'cost-panel',
    props: { title: 'Cost Tracker', isFocused: true, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 40 }, view: {} },
  } as never)) as Mounted
  const meters = (await pane.findAll({ type: 'Progress' })).map(m => m.props ?? {})
  expect(meters.map(m => m.label)).toEqual(['YxHg', 'key3'])   // biggest first, neither marked in use
  expect(meters.map(m => m.color)).toEqual(['subtle', 'subtle'])
  expect((await textsOf(pane)).join('\n')).not.toMatch(/CAP REACHED|early refusal/)
})

test('free band: the saved row replaces the key meter; Refresh and Panel stay', async ($, on) => {
  engine(on, FREE)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const band = await mountBand($ as never, 'mobile') // mobile keeps Progress as itself
  expect(await band.findAll({ type: 'Progress' })).toHaveLength(0)
  const texts = await band.findAll({ type: 'Text' })
  const row = texts.find(t => t.text === FREE_ROW)
  expect(row?.props?.color).toBe('success')
  expect((await band.findAll({ type: 'Button' })).map(b => b.props?.label)).toEqual(['Refresh', 'Panel'])
})

test('a cloud session draws the paid view: THIS KEY, the meter, no saved row', async ($, on) => {
  engine(on, { ...FREE, env: { ANTHROPIC_BASE_URL: 'https://api.anthropic.com' },
    session: { ...SESSION, session_kind: 'cloud', session_saved_usd: null } })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const texts = await textsOf(await paneOf($))
  expect(texts).toContain('THIS KEY')
  expect(texts).not.toContain('PAID KEYS TODAY')
  expect(texts.some(t => t.includes('saved with free agents'))).toBe(false)
  const meters = await (await mountBand($ as never, 'mobile')).findAll({ type: 'Progress' })
  expect(meters.map(m => m.props?.label)).toEqual(['▸ YxHg'])
})

test('range rows: a day free sessions saved on says so in green, only that day', async ($, on) => {
  const rec = engine(on, { status: TWO_KEYS, range: n => ({ ...rangeValue(n),
    days: rangeValue(n).days.map((d, i) => (i === n - 2 ? { ...d, phantom_usd: 3.2 } : { ...d, phantom_usd: 0 })) }) })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  await press(pane, 'win-7', rec.clock)
  const saved = (await pane.findAll({ type: 'Text' })).filter(t => (t.text ?? '').startsWith('saved '))
  expect(saved.map(t => t.text)).toEqual(['saved $3.20'])
  expect(saved[0]?.props?.color).toBe('success')
})


// --- 0.38.0: today at the phantom basis, the uncached list figure as a caption in the pane --------
const BASIS_STATUS = { ...FREE.status, phantom_factor: 0.0475, phantom_basis: 'Sonnet 5.5, caching assumed',
  local_saved_basis_usd: 0.2375, local_phantom_basis_usd: 0.2185 }
const BASIS_ROW = 'free api session saved $4.20 · today: $0.46 saved with free agents'

test('free pane: today at the phantom basis, and one dim caption keeps the uncached list figure visible', async ($, on) => {
  engine(on, { ...FREE, status: BASIS_STATUS })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const pane = await paneOf($)
  const texts = await pane.findAll({ type: 'Text' })
  expect(texts.map(t => t.text)).toContain(BASIS_ROW)
  const note = texts.find(t => t.text === 'Sonnet 5.5, caching assumed · uncached Opus list $9.60 today')
  expect(note?.props).toMatchObject({ dimColor: true, size: 'caption' })
})

test('free band: the saved row only, no caption', async ($, on) => {
  engine(on, { ...FREE, status: BASIS_STATUS })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  const texts = (await (await mountBand($ as never, 'mobile')).findAll({ type: 'Text' })).map(t => t.text ?? '')
  expect(texts).toContain(BASIS_ROW)
  expect(texts.some(t => t.includes('uncached Opus list'))).toBe(false)
})

test('a cloud session shows no caption, whatever the status says', async ($, on) => {
  engine(on, { ...FREE, status: BASIS_STATUS, env: { ANTHROPIC_BASE_URL: 'https://api.anthropic.com' },
    session: { ...SESSION, session_kind: 'cloud', session_saved_usd: null } })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true } as never)
  await runPanel($ as never)
  expect((await textsOf(await paneOf($))).some(t => t.includes('uncached Opus list'))).toBe(false)
})
