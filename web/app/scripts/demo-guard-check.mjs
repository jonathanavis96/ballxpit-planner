// The demo keeps away from the player's own helper, and a second walk-through searches afresh. In a browser:
//   python3 -m http.server 8792 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/demo-guard-check.mjs [http://127.0.0.1:8792]
// 1. A real helper token is saved and a fake helper answers on 127.0.0.1:8766 (routed in the page). Fully automated
//    -> Try the demo -> walk to Apply -> Send to game with the simulated helper -> switch to Manual part way -> let
//    the job end. Nothing may reach the fake helper after Try the demo, and no Send to game or Restore may show.
// 2. Leave -> a whole Manual walk-through to Apply -> leave -> Try the demo again -> Next: the live search must run
//    again (not the last walk-through's result).
// Prints JSON; exits 1 when either fails, on a page error, or a console error.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const base = process.argv.slice(2).find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8792';
function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { if (!localStorage.getItem('helperToken')) localStorage.setItem('helperToken', 'the-players-token'); });
const page = await ctx.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error' && !/127\.0\.0\.1:8766/.test(m.text())) errors.push(`console: ${m.text()}`); });

// the player's own helper, faked: every request it gets is recorded
const hits = [];
let inDemo = false;
const t0 = Date.now();
/** What the page was doing, for the log: each request to the fake helper notes the last of these. */
let phase = 'start';
await page.route('http://127.0.0.1:8766/**', async (route) => {
  const u = new URL(route.request().url());
  hits.push({ path: `${route.request().method()} ${u.pathname}`, inDemo, phase, ms: Date.now() - t0 });
  const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': '*', 'Access-Control-Allow-Methods': '*' };
  if (route.request().method() === 'OPTIONS') return route.fulfill({ status: 204, headers: cors });
  const json = (o) => route.fulfill({ status: 200, headers: { ...cors, 'Content-Type': 'application/json' }, body: JSON.stringify(o) });
  if (u.pathname === '/api/status') return json({ version: 'player', mode: 'local', game_running: false, save_path: 'C:\\the player\\meta1.yankai', save_mtime: 1, save_sha1: 'abc', cloud_synced: true, backups: 1, job: null });
  if (u.pathname === '/api/backups') return json([{ id: 'b1', time: '2026-12-01T10:00:00', files: ['meta1.yankai'], note: 'the player\'s own backup', verified: true }]);
  if (u.pathname === '/api/check') return json({ ok: true, moved: [], n_buildings: 1, save_sha1: 'abc' });
  return route.fulfill({ status: 404, headers: cors, body: '{}' });
});

const res = {};
const next = () => page.click('.demo-actions .btn-primary');
await page.goto(`${base}/#/start`);
await page.waitForSelector('.demo-cta button');
await page.click('.mode:has(#m2-h) .mode-head');
res.beforeDemo = hits.map((h) => h.path);

// 1. the simulated send, switched to Manual part way
inDemo = true;
await page.click('.demo-cta button');
await page.waitForSelector('.demo-tour');
await next(); // Optimise: the walk-through's search
await page.waitForSelector('.proposal-view', { timeout: 300000 });
for (let i = 0; i < 4; i++) { await next(); await page.waitForTimeout(400); } // to Apply
await page.waitForURL(/#\/apply/);
await page.waitForSelector('.apply-helper', { timeout: 30000 });
await page.click('.apply-helper button:has-text("Send to game")');
await page.click('.apply-helper button:has-text("Yes, send it")');
await page.waitForSelector('.job-steps li.is-ok', { timeout: 20000 });
await page.click('.demo-mode button:has-text("Manual")');
await page.waitForTimeout(9000); // the simulated job (6 steps, 0.9 s each) has ended; its follow would have refreshed
res.duringDemo = hits.filter((h) => h.inDemo).map((h) => h.path);
res.liveControls = await page.$$eval('button', (bs) => bs.map((b) => b.textContent.trim()).filter((t) => /^(Send to game|Restore|Put it back)$/.test(t)));
res.helperPanel = !!(await page.$('.apply-helper'));
res.downloadPath = !!(await page.$('.apply-download'));
res.p1 = res.duringDemo.length === 0 && res.liveControls.length === 0 && !res.helperPanel && res.downloadPath;

// 2. leave; a whole Manual walk-through to Apply; leave; start again, Next: the search runs again
inDemo = false;
phase = 'leave';
await page.click('.demo-tools button:has-text("Leave the demo")');
await page.waitForURL(/#\/start/);
// leaving gives the player's own helper back: its status is asked for, once (not part of the demo)
await page.waitForFunction(() => /Connected/.test(document.querySelector('.helper-on')?.textContent ?? ''), null, { timeout: 10000 });
res.afterLeave = hits.filter((h) => h.phase === 'leave').map((h) => h.path);
phase = 'second demo';
inDemo = true;
// a whole walk-through in one mode (Manual, picked above), to Apply, so its proposal is in the editor; then leave
await page.click('.demo-cta button');
await page.waitForSelector('.demo-tour');
await next();
await page.waitForSelector('.proposal-view', { timeout: 300000 });
for (let i = 0; i < 4; i++) { await next(); await page.waitForTimeout(400); }
await page.waitForURL(/#\/apply/);
phase = 'leave';
inDemo = false;
await page.click('.demo-tools button:has-text("Leave the demo")');
await page.waitForURL(/#\/start/);
await page.waitForFunction(() => /Connected/.test(document.querySelector('.helper-on')?.textContent ?? ''), null, { timeout: 10000 });
// and start once more: Next from Town must search again
phase = 'second demo';
inDemo = true;
await page.click('.demo-cta button');
await page.waitForSelector('.demo-tour');
await next();
await page.waitForURL(/#\/optimise/);
await page.waitForTimeout(1500);
res.secondSearch = {
  live: !!(await page.$('.live-time')),
  proposalAtOnce: !!(await page.$('.proposal-view')),
  nextButton: (await page.textContent('.demo-actions .btn-primary'))?.replace(/\s+/g, ' ').trim(),
};
res.p2 = res.secondSearch.live && !res.secondSearch.proposalAtOnce;
res.duringSecondDemo = hits.filter((h) => h.phase === 'second demo').map((h) => h.path);
res.p2 &&= res.duringSecondDemo.length === 0;
res.log = hits;
res.errors = errors;
console.log(JSON.stringify(res, null, 1));
await browser.close();
process.exit(res.p1 && res.p2 && !errors.length ? 0 : 1);
