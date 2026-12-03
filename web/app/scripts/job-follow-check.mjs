// A real helper job goes on while the player is on another sheet. In a browser:
//   python3 -m http.server 8792 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/job-follow-check.mjs [http://127.0.0.1:8792]
// A helper token is saved and a fake helper answers on 127.0.0.1:8766 (routed in the page). Load the save from the
// game -> Apply -> Restore -> Put it back -> leave for the Town sheet at once -> the job ends there -> back to Apply.
// The save the restore put back must be read once the job ends (GET /api/save, on Town), and Apply must show the
// Restore as done, with the note that the save was read, without asking for the job again.
// Prints JSON; exits 1 when either fails, on a page error, or a console error.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const base = process.argv.slice(2).find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8792';
const save = readFileSync(fileURLToPath(new URL('../src/data/demo-town.yankai', import.meta.url)));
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
page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text()}`); });

const hits = [];
const t0 = Date.now();
let sheet = 'start';
/** When the restore was started; the fake job runs for 3 s from then. */
let started = null;
const JOB_MS = 3000;
await page.route('http://127.0.0.1:8766/**', async (route) => {
  const u = new URL(route.request().url());
  hits.push({ path: `${route.request().method()} ${u.pathname}`, sheet, ms: Date.now() - t0 });
  const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Headers': '*', 'Access-Control-Allow-Methods': '*' };
  if (route.request().method() === 'OPTIONS') return route.fulfill({ status: 204, headers: cors });
  const json = (o) => route.fulfill({ status: 200, headers: { ...cors, 'Content-Type': 'application/json' }, body: JSON.stringify(o) });
  if (u.pathname === '/api/status') return json({ version: 'player', mode: 'local', game_running: false, save_path: 'C:\\the player\\meta1.yankai', save_mtime: 1, save_sha1: 'abc', cloud_synced: true, backups: 1, job: null });
  if (u.pathname === '/api/backups') return json([{ id: 'b1', time: '2026-12-01T10:00:00', files: ['meta1.yankai'], note: 'before layout write', verified: true }]);
  if (u.pathname === '/api/check') return json({ ok: true, moved: [], n_buildings: 1, save_sha1: 'abc' });
  if (u.pathname === '/api/save') return route.fulfill({ status: 200, headers: { ...cors, 'Content-Type': 'application/octet-stream' }, body: save });
  if (u.pathname === '/api/restore') { started = Date.now(); return json({ job: 'r1' }); }
  if (u.pathname === '/api/job/r1') {
    const over = started != null && Date.now() - started > JOB_MS;
    const steps = [{ name: 'close the game', ok: true, detail: 'closed' }, { name: 'put backup b1 back', ok: over ? true : null }];
    return json({ id: 'r1', kind: 'restore', status: over ? 'done' : 'running', steps, log: [], screenshot: false, result: over ? { restored: 'b1' } : undefined });
  }
  return route.fulfill({ status: 404, headers: cors, body: '{}' });
});

const res = {};
const nav = (label) => page.click(`nav.sheets a:has-text("${label}")`);
await page.goto(`${base}/#/start`);
await page.waitForFunction(() => /Connected/.test(document.querySelector('.helper-on')?.textContent ?? ''), null, { timeout: 15000 });
await page.click('.helper-on button:has-text("Load the save from the game")');
await page.waitForURL(/#\/town/, { timeout: 30000 });
sheet = 'apply';
await nav('Apply');
await page.waitForSelector('.apply-helper td button:has-text("Restore")', { timeout: 30000 });
await page.click('.apply-helper td button:has-text("Restore")');
await page.click('.apply-helper button:has-text("Put it back")');
await page.waitForSelector('.job h3', { timeout: 10000 });
res.whileRunning = (await page.textContent('.job h3'))?.trim();
// leave at once: the job ends while the player is on Town
sheet = 'town';
await nav('Town');
await page.waitForURL(/#\/town/);
await page.waitForTimeout(JOB_MS + 2500);
res.onTown = hits.filter((h) => h.sheet === 'town').map((h) => h.path);
res.saveReadOnTown = res.onTown.includes('GET /api/save');
sheet = 'back';
await nav('Apply');
await page.waitForSelector('.apply-helper', { timeout: 15000 });
await page.waitForTimeout(1500);
res.onReturn = {
  job: (await page.$('.job h3')) ? (await page.textContent('.job h3')).trim() : null,
  note: (await page.$('.job .ok')) ? (await page.textContent('.job .ok')).trim() : null,
};
res.backAsked = hits.filter((h) => h.sheet === 'back').map((h) => h.path);
res.pass = res.saveReadOnTown && res.onReturn.job === 'Restore: done' && /Loaded the save/.test(res.onReturn.note ?? '')
  && !res.backAsked.some((p) => p === 'GET /api/job/r1' || p === 'GET /api/save');
res.log = hits;
res.errors = errors;
console.log(JSON.stringify(res, null, 1));
await browser.close();
process.exit(res.pass && !errors.length ? 0 : 1);
