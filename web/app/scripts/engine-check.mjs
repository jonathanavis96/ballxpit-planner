// End-to-end check of the built app on web/engine (no adapter, no network), against a plain static server:
//   python3 -m http.server 8791 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/engine-check.mjs http://127.0.0.1:8791 [--download out.yankai] [--shots]
// Loads data/raw/save/meta1.yankai through the file input, reads the score the page shows and the engine's
// Evaluation.sim (both aim modes), the aim and harvest views, runs Optimise (10 s, searches in Web Workers), and
// downloads the new save. Prints JSON; fails on a page error or on any request that is not a file of the site.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8791';
const dl = args.includes('--download') ? args[args.indexOf('--download') + 1] : null;
const shots = args.includes('--shots');
const save = join(root, 'data/raw/save/meta1.yankai');
const out = join(root, 'docs/web');
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, acceptDownloads: true });
await ctx.addInitScript(() => { localStorage.setItem('theme', 'light'); });
const page = await ctx.newPage();
const errors = [];
const foreign = [];
page.on('pageerror', (e) => errors.push(e.message));
page.on('request', (r) => {
  const u = r.url();
  if (!u.startsWith(base) && !u.startsWith('blob:') && !u.startsWith('data:')) foreign.push(u);
  if (u.startsWith(base + '/api')) foreign.push(u);
});
const res = {};
const t0 = Date.now();
await page.goto(`${base}/#/start`);
await page.waitForSelector('.drop');
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/);
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
res.loadAndScoreMs = Date.now() - t0;
res.shownScore = (await page.textContent('.sb-value'))?.trim();
res.engineName = await page.evaluate(() => globalThis.ballxpitEngine?.name);
// the engine as the page uses it: score the save's own layout (the map's buildings) in both aim modes
res.sim = await page.evaluate(async () => {
  const e = globalThis.ballxpitEngine;
  const t = performance.now();
  const ev = await e.evaluate({}, [], {});
  const evScripted = await e.evaluate({}, [], { aim: 'scripted' });
  const aim = await e.aimView({}, [], {});
  const hv = await e.harvestView({}, [], {});
  return {
    ms: performance.now() - t, total: ev.score.total, scores: ev.sim.scores, scriptedTotal: evScripted.score.total,
    launchExact: ev.sim.launchExact, harvestStage1: { collected: ev.sim.harvest.stage1.collected, gold: ev.sim.harvest.stage1.gold, buildings: ev.sim.harvest.stage1.buildings.length },
    aimText: aim.aim.text, offset: aim.aim.offset_value, paths: hv.paths.map((p) => ({ char: p.char, points: p.points.length, bounces: p.bounces })),
    checkHuman: { gold: hv.check.human.gold, collected: hv.check.human.collected },
  };
});
if (shots) await page.screenshot({ path: join(out, 'engine-town-light-1440.png'), fullPage: true });
// Optimise: 10 s, the searches in Web Workers
await page.evaluate(() => { location.hash = '#/optimise'; });
await page.waitForSelector('.opt-form');
await page.evaluate(() => {
  const r = document.querySelector('.opt-form input[type=range]');
  r.value = '10';
  r.dispatchEvent(new Event('input', { bubbles: true }));
});
const workersBefore = page.workers().length;
const t1 = Date.now();
await page.click('.opt-form button[type=submit]');
await page.waitForTimeout(4000);
res.workersDuringSearch = page.workers().length - workersBefore;
if (shots) await page.screenshot({ path: join(out, 'engine-optimise-running-light-1440.png'), fullPage: true });
await page.waitForSelector('.proposal', { timeout: 120000 });
res.optimiseMs = Date.now() - t1;
res.proposal = await page.evaluate(() => (document.querySelector('.proposal')?.textContent ?? '').replace(/\s+/g, ' ').slice(0, 300));
if (shots) await page.screenshot({ path: join(out, 'engine-optimise-result-light-1440.png'), fullPage: true });
// Use the proposal, then Apply: download the new save
await page.click('text=Use this layout');
await page.waitForURL(/#\/town/);
await page.waitForTimeout(500);
res.acceptedScore = (await page.textContent('.sb-value'))?.trim();
await page.evaluate(() => { location.hash = '#/apply'; });
await page.waitForSelector('.apply-plan table, .apply-plan p');
await page.waitForTimeout(800);
if (shots) await page.screenshot({ path: join(out, 'engine-apply-light-1440.png'), fullPage: true });
if (dl) {
  const [d] = await Promise.all([page.waitForEvent('download'), page.click('text=Download new save')]);
  await d.saveAs(dl);
  res.downloaded = dl;
}
res.pageErrors = errors;
res.foreignRequests = foreign;
console.log(JSON.stringify(res, null, 1));
await browser.close();
process.exit(errors.length || foreign.length ? 1 : 0);
