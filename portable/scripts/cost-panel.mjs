#!/usr/bin/env node
// On-demand Codex browser adapter; accounting and display rules stay in the existing view.
import { createServer } from 'node:http';
import { randomBytes } from 'node:crypto';
import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import {
  STATUSLINE_ARGV, rangeArgv, parseStatusline, parseRange, costModel,
  panelRows, rangeModel, usd, capText, totalText, rangeStuck,
} from '../hooks/cost-panel-view.ts';

const root = dirname(dirname(fileURLToPath(import.meta.url)));
const run = promisify(execFile);
const HELP = `cost-panel — on-demand cost panel for Codex's built-in browser.
Usage: node --experimental-strip-types bin/cost-panel.mjs [--help]
Prints one JSON line containing the local URL; keep this process running while viewing.
Requires Node >=22.6. Stops after 120 seconds without requests. No installed daemon.
Environment: inherits cost-tracker's accounting variables (see README Environment).
`;

export function resolveCli(base = root) {
  for (const dir of ['bin', 'scripts']) {
    const cli = join(base, dir, 'cost-tracker');
    if (existsSync(cli)) return cli;
  }
  throw new Error('cost-tracker executable missing; refresh the plugin or use its source checkout');
}

async function snapshot(cli, window) {
  const argv = window === 'today' ? STATUSLINE_ARGV : rangeArgv(Number(window));
  try {
    const {stdout} = await run('sh', [cli, ...argv], {timeout: 15_000, maxBuffer: 2 * 1024 * 1024});
    if (window === 'today') {
      const reply = parseStatusline(stdout);
      if (!reply.data) return {error: reply.error};
      // Codex does not provide a Claude statusline payload: never borrow its current key.
      const data = {...reply.data, current_key: null};
      const m = costModel({data});
      const rows = m.kind === 'keys' ? [
        {text: `key unknown · ${totalText(m)}`, bold: true},
        ...m.others.map(k => ({text: `${k.name} ${usd(k.spend)}${capText(k.cap, k.approx)}`})),
        ...(m.unattributed ? [{text: `unattributed ${usd(m.unattributed)}`}] : []),
      ] : panelRows({data});
      return {heading: `${data.today_utc} UTC`, rows,
        note: m.gateway ? `Gateway figure${m.gateway.asOf}; kept figures can lag current spend.`
          : 'Token-derived floor; other clients may be untracked. Key scope unverified.'};
    }
    const reply = parseRange(stdout);
    if (reply.pending) return {heading: `Last ${window} days`, rows: [{text:
      rangeStuck(reply.since, Date.now() / 1000) ? 'Range build did not finish — retry Refresh.' : 'Building the range view…'}]};
    if (!reply.data) return {error: reply.error};
    const m = rangeModel(reply.data);
    return {heading: `Last ${window} days (UTC)`, rows: [
      ...m.rows.map(r => ({text: `${r.label} · ${usd(r.usd)}${r.source === 'estimate' ? ' est.' : ' gateway'}${r.saved === null ? '' : ` · saved ${usd(r.saved)}`}`})),
      {text: `Total ${usd(m.total)} · average ${usd(m.avg)} · peak ${m.peak}`, bold: true},
    ], note: `Cached window ${reply.data.days[0]?.day ?? 'unknown'}–${reply.data.days.at(-1)?.day ?? 'unknown'} UTC; built ${new Date(reply.data.generated_at * 1000).toISOString()}. Refresh reads the existing range cache.`};
  } catch {
    return {error: `Cost data unavailable — run cost-tracker ${argv.join(' ')} to diagnose.`};
  }
}

export async function startPanel({cli = resolveCli(), idleMs = 120_000} = {}) {
  const token = randomBytes(24).toString('hex');
  const prefix = `/${token}/`;
  const html = readFileSync(join(root, 'hooks', 'cost-panel.html'));
  let touched = Date.now(), active = null;
  const server = createServer(async (req, res) => {
    const origin = `http://127.0.0.1:${server.address().port}`;
    const send = (status, body, type = 'text/plain') => {
      res.writeHead(status, {'Content-Type': type, 'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"});
      res.end(body);
    };
    if (req.headers.host !== origin.slice('http://'.length)
        || (req.headers.origin && req.headers.origin !== origin)
        || req.headers['sec-fetch-site'] === 'cross-site') return send(403, 'Forbidden');
    if (req.method !== 'GET') return send(405, 'GET required');
    const url = new URL(req.url, origin);
    if (url.pathname === prefix) { touched = Date.now(); return send(200, html, 'text/html; charset=utf-8'); }
    if (url.pathname !== prefix + 'snapshot') return send(404, 'Not found');
    const window = url.searchParams.get('window');
    if (!['today', '7', '30'].includes(window)) return send(400, 'Unknown window');
    touched = Date.now();
    while (active && active.window !== window) await active.promise;
    if (!active) {
      const task = {window, promise: snapshot(cli, window)};
      active = task;
      task.promise.finally(() => { if (active === task) active = null; });
    }
    const result = await active.promise;
    touched = Date.now();
    send(200, JSON.stringify(result), 'application/json');
  });
  await new Promise((yes, no) => { server.once('error', no); server.listen(0, '127.0.0.1', yes); });
  const timer = setInterval(() => {
    if (!active && Date.now() - touched >= idleMs) server.close();
  }, Math.min(1000, idleMs));
  server.once('close', () => clearInterval(timer));
  return {server, url: `http://127.0.0.1:${server.address().port}${prefix}`};
}

if (process.argv[1] && existsSync(process.argv[1]) && realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2);
  if (args.length === 1 && ['-h', '--help'].includes(args[0])) console.log(HELP);
  else if (args.length) { console.error(`cost-panel: unknown argument\n${HELP}`); process.exitCode = 2; }
  else {
    try {
      const {url, server} = await startPanel();
      console.log(JSON.stringify({url}));
      for (const signal of ['SIGINT', 'SIGTERM']) process.once(signal, () => server.close());
    } catch (error) { console.error(error.message); process.exitCode = 1; }
  }
}
