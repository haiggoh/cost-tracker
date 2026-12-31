import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, writeFile, readFile, mkdir, copyFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawn, spawnSync } from 'node:child_process';
import { request } from 'node:http';
import { createContext, runInContext } from 'node:vm';
const httpStatus = (url, headers) => new Promise((yes, no) => {
  const r = request(url, {headers}, reply => { reply.resume(); yes(reply.statusCode); });
  r.on('error', no); r.end();
});
import { startPanel, resolveCli } from '../bin/cost-panel.mjs';

const data = { today_utc: '2026-12-30', billed_usd: 9.5, markup: 1.1,
  by_key: { test: 7 }, by_key_inferred: {}, by_key_estimated: {},
  by_key_gateway: { test: 9 }, gateway_complete: true, key_caps: { test: {cap_usd: 40, approx: false} },
  key_labels: {test: '<img src=x onerror=alert(1)>'}, key_refusals: {},
  unattributed_usd: 0, estimated_uncovered_usd: 0, current_key: 'test' };

async function fixture(t, body = data, code = 0) {
  const dir = await mkdtemp(join(tmpdir(), 'cost panel test '));
  const cli = join(dir, 'cost-tracker');
  const args = join(dir, 'args');
  const output = typeof body === 'string' ? body : JSON.stringify(body);
  await writeFile(cli, 'printf "%s\n" "$@" > "' + args + '"\nprintf "%s" \'' + output.replaceAll("'", "'\\''") + "'\nexit " + code + '\n');
  const result = await startPanel({cli});
  t.after(() => new Promise(resolve => result.server.close(resolve)));
  return {...result, args, dir};
}

test('today executes the existing CLI and keeps gateway totals, caps and unknown session key', async t => {
  const {url, args} = await fixture(t);
  const reply = await fetch(url + 'snapshot?window=today');
  assert.equal(reply.status, 200);
  const x = await reply.json();
  assert.equal(x.error, undefined);
  assert.match(x.rows.map(r => r.text).join(' '), /gateway \$9.00/);
  assert.match(x.rows.map(r => r.text).join(' '), /\$9.00\/\$40/);
  assert.match(x.rows.map(r => r.text).join(' '), /key unknown/);
  assert.equal(await readFile(args, 'utf8'), 'statusline\n--fast\n--json\n');
});

test('range invokes the same fast CLI argv and formats source-labelled rows', async t => {
  const {url, args} = await fixture(t, {contract:1, n:7, generated_at:1,
    days:[{day:'2026-12-30', usd:8, source:'estimate'}], cap_usd:null,
    total_usd:8, avg_usd:8, peak_day:'2026-12-30'});
  const x = await (await fetch(url + 'snapshot?window=7')).json();
  assert.match(x.rows.map(r=>r.text).join(' '), /12-30.*\$8.00.*est/);
  assert.equal(await readFile(args, 'utf8'), 'range\n--days\n7\n--fast\n--json\n');
});

for (const window of ['today', '7', '30']) for (const [body, code] of [['not-json', 0], [data, 1]]) {
  test('unreadable or failing CLI shows an error without a zero row: ' + window + code, async t => {
    const {url} = await fixture(t, body, code);
    const x = await (await fetch(url + 'snapshot?window=' + window)).json();
    assert.ok(x.error);
    assert.equal(x.rows, undefined);
  });
}

test('invalid token, window, host and cross-site origin are rejected before invoking CLI', async t => {
  const {url, args} = await fixture(t);
  for (const [target, headers, status] of [
    [url.replace(/\/[^/]+\/$/, '/wrong/') + 'snapshot?window=today', {}, 404],
    [url + 'snapshot?window=bad', {}, 400],
    [url + 'snapshot?window=today', {origin:'https://example.com'}, 403],
    [url + 'snapshot?window=today', {host:'example.com'}, 403],
    [url + 'snapshot?window=today', {'sec-fetch-site':'cross-site'}, 403],
  ]) assert.equal(await httpStatus(target, headers), status, JSON.stringify(headers));
  await assert.rejects(readFile(args), {code:'ENOENT'});
  assert.equal((await fetch(url)).status, 200); // positive control: valid page works
});

test('source and portable layouts resolve, missing helper fails promptly', async () => {
  const root = await mkdtemp(join(tmpdir(), 'cost panel layout '));
  await mkdir(join(root, 'scripts'));
  await writeFile(join(root, 'scripts', 'cost-tracker'), '');
  assert.doesNotThrow(() => resolveCli(root));
  assert.equal(resolveCli(root), join(root, 'scripts', 'cost-tracker'));
  await mkdir(join(root, 'bin'));
  await writeFile(join(root, 'bin', 'cost-tracker'), '');
  assert.equal(resolveCli(root), join(root, 'bin', 'cost-tracker'));
  assert.throws(() => resolveCli(join(root,'missing')), /cost-tracker.*missing/);
});

test('server expires when requests stop', async () => {
  const {server} = await startPanel({idleMs:40});
  await new Promise(resolve => server.once('close', resolve));
  assert.equal(server.listening, false);
});

test('help and unknown flags do not launch the server', () => {
  const command = ['--experimental-strip-types', 'bin/cost-panel.mjs'];
  const help = spawnSync(process.execPath, [...command, '--help'], {encoding:'utf8'});
  assert.equal(help.status, 0);
  assert.match(help.stdout, /on-demand.*panel/);
  assert.doesNotMatch(help.stdout, /http:\/\//);
  const bad = spawnSync(process.execPath, [...command, '--bogus'], {encoding:'utf8'});
  assert.equal(bad.status, 2);
  assert.match(bad.stderr, /unknown argument/);
});

for (const since of [Date.now()/1000, 1]) test('pending range is visible and old pending build is flagged: ' + since, async t => {
  const {url}=await fixture(t,{contract:1,pending:true,since});
  const x=await (await fetch(url+'snapshot?window=7')).json();
  assert.match(x.rows[0].text, since === 1 ? /did not finish/ : /Building/);
});

test('range identifies its actual cached date window', async t => {
  const {url}=await fixture(t,{contract:1,n:7,generated_at:1,days:[{day:'2026-12-17',usd:8,source:'estimate'}],total_usd:8,avg_usd:8,peak_day:'2026-12-17',cap_usd:null});
  const x=await (await fetch(url+'snapshot?window=7')).json();
  assert.match(x.note,/2026-12-17/);
  assert.match(x.note,/1970-01-01/);
});

test('simultaneous same-window reads share one subprocess', async t => {
  const f=await fixture(t);
  const count=join(f.dir,'count');
  const cli=join(f.dir,'cost-tracker');
  const original=await readFile(cli,'utf8');
  await writeFile(cli, 'printf run >> "'+count+'"\nsleep 0.1\n'+original);
  const replies=await Promise.all([fetch(f.url+'snapshot?window=today'),fetch(f.url+'snapshot?window=today')]);
  assert.deepEqual(await replies[0].json(),await replies[1].json());
  assert.equal(await readFile(count,'utf8'),'run');
});

test('relocated portable entry point executes its sibling CLI in a path with spaces', async t => {
  const base=await mkdtemp(join(tmpdir(),'cost panel portable '));
  for(const dir of ['scripts','hooks'])await mkdir(join(base,dir));
  for(const [from,to] of [['bin/cost-panel.mjs','scripts/cost-panel.mjs'],['hooks/cost-panel-view.ts','hooks/cost-panel-view.ts'],['hooks/cost-panel.html','hooks/cost-panel.html']])
    await copyFile(new URL('../'+from,import.meta.url),join(base,to));
  await writeFile(join(base,'scripts','cost-tracker'),'printf \'%s\' \''+JSON.stringify(data)+"'\n");
  const child=spawn(process.execPath,['--experimental-strip-types',join(base,'scripts','cost-panel.mjs')]);
  t.after(()=>child.kill('SIGTERM'));
  const url=await new Promise((yes,no)=>{let output='';child.stdout.on('data',chunk=>{output+=chunk; if(output.includes('\n'))yes(JSON.parse(output).url)});child.on('error',no);child.on('exit',code=>no(new Error('early exit '+code)));});
  const x=await(await fetch(url+'snapshot?window=today')).json();
  assert.equal(x.heading,'2026-12-30 UTC');
  assert.match(x.rows.map(r=>r.text).join(' '),/gateway \$9.00/);
});

test('incomplete gateway uses the existing floor with markup and transcript estimate', async t => {
  const {url}=await fixture(t,{...data,billed_usd:9.9,gateway_complete:false,by_key_estimated:{test:2},by_key_gateway:{test:123}});
  const x=await(await fetch(url+'snapshot?window=today')).json();
  assert.deepEqual(x.rows,[{text:'key unknown · today $9.90 all keys',bold:true},{text:'<img src=x onerror=alert(1)> $9.90/$40'}]);
  assert.match(x.note,/floor/);
});

test('importing from stdin does not launch or fail entry-point detection', () => {
  const r=spawnSync(process.execPath,['--experimental-strip-types','--input-type=module','-'],{encoding:'utf8',input:"import './bin/cost-panel.mjs'; console.log('import-only');"});
  assert.equal(r.status,0,r.stderr);
  assert.equal(r.stdout.trim(),'import-only');
});

for (const protocol of ['file:', 'http:']) test('HTML refresh distinguishes design preview from live data: ' + protocol, async () => {
  const html=await readFile(new URL('../hooks/cost-panel.html',import.meta.url),'utf8');
  const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements=new Map();
  const element=id=>{if(!elements.has(id))elements.set(id,{textContent:'',setAttribute(){},replaceChildren(){},append(){}});return elements.get(id)};
  let calls=0;
  const context=createContext({location:{protocol},document:{hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(){},createElement:()=>({style:{}})},setInterval(){},fetch:async()=>{calls++;return{ok:true,json:async()=>({heading:'fixture UTC',rows:[{text:'fixture data'}]})}}});
  runInContext(script,context);
  await new Promise(resolve=>setImmediate(resolve));
  if(protocol==='file:') {
    assert.equal(calls,0,'design preview must not fetch a nonexistent local file endpoint');
    assert.match(element('heading').textContent,/live cost panel/i);
    assert.match(element('error').textContent,/localhost|127\.0\.0\.1/);
    element('heading').textContent='';
    element('error').textContent='';
    assert.equal(typeof element('refresh').onclick,'function');
    await element('refresh').onclick();
    assert.equal(calls,0,'manual Refresh must use the same preview guard');
    assert.match(element('heading').textContent,/live cost panel/i);
    assert.match(element('error').textContent,/localhost|127\.0\.0\.1/);
  } else {
    assert.equal(calls,1);assert.equal(element('heading').textContent,'fixture UTC');
    element('heading').textContent='';
    await element('refresh').onclick();
    assert.equal(calls,2);assert.equal(element('heading').textContent,'fixture UTC');
  }
});

test('overlapping different windows keep each response in its requested period', async t => {
  const f=await fixture(t);
  const range=n=>JSON.stringify({contract:1,n,generated_at:1,days:[{day:'2026-12-30',usd:n,source:'estimate'}],total_usd:n,avg_usd:n,peak_day:'2026-12-30',cap_usd:null});
  await writeFile(join(f.dir,'cost-tracker'), 'sleep 0.1\ncase "$1:$3" in\nstatusline:--json) printf \'%s\' \''+JSON.stringify(data)+"';;\nrange:7) printf '%s' '"+range(7)+"';;\nrange:30) printf '%s' '"+range(30)+"';;\nesac\n");
  const replies=await Promise.all(['today','7','30'].map(async w=>(await fetch(f.url+'snapshot?window='+w)).json()));
  assert.deepEqual(replies.map(r=>r.heading),['2026-12-30 UTC','Last 7 days (UTC)','Last 30 days (UTC)']);
});

test('hidden panel does not fetch or change periods; showing it loads data', async () => {
  const html=await readFile(new URL('../hooks/cost-panel.html',import.meta.url),'utf8');
  const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
  const elements=new Map(),listeners={},timers=[],urls=[];
  const element=id=>{if(!elements.has(id))elements.set(id,{textContent:'',setAttribute(){},replaceChildren(){},append(){}});return elements.get(id)};
  const button={dataset:{window:'7'},pressed:'false',setAttribute(k,v){this.pressed=v}};
  const document={hidden:true,getElementById:element,querySelectorAll:()=>[button],addEventListener:(name,fn)=>listeners[name]=fn,createElement:()=>({style:{}})};
  const context=createContext({location:{protocol:'http:'},document,setInterval:fn=>timers.push(fn),fetch:async url=>{urls.push(url);return{ok:true,json:async()=>({heading:'fixture UTC',rows:[{text:'fixture data'}]})}}});
  runInContext(script,context);
  await element('refresh').onclick(); timers[0]();
  assert.deepEqual(urls,[]);
  button.onclick();
  assert.equal(button.pressed,'false','hidden button must not relabel stale rows');
  document.hidden=false; listeners.visibilitychange();
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(urls,['snapshot?window=today']);
  assert.equal(element('heading').textContent,'fixture UTC');
  document.hidden=true; timers[0](); await element('refresh').onclick();
  assert.equal(urls.length,1,'hidden refresh must not keep the server alive');
});
