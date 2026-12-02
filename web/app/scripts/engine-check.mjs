// End-to-end check of the built app on web/engine (no adapter, no network), against a plain static server:
//   python3 -m http.server 8791 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/engine-check.mjs http://127.0.0.1:8791 [--download out.yankai] [--shots] [--engine rust|ts]
//                                         [--save FILE.yankai] [--iters N]
// Loads a save (default data/raw/save/meta1.yankai) through the file input, reads the score the page shows and the
// engine's Evaluation.sim (both aim modes), the aim and harvest views, runs Optimise (10 s, searches in Web Workers; on
// the search engine --engine names, src/engine/flags.ts, else the page's default), and downloads the new save; then one
// 5 s search on each search engine (engine-rs in WebAssembly, web/engine) through the page's engine, and one search of
// --iters trial moves (default 300, seed 1) on each, which must give the same layout, launch and score.
// Prints JSON; fails on a page error, on any request that is not a file of the site, on a search that did not run on
// the engine asked for, or when the two fixed-length searches differ.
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
const opt = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const save = resolve(opt('--save', join(root, 'data/raw/save/meta1.yankai')));
const flag = opt('--engine', null);
const ITERS = +opt('--iters', '300');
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
await ctx.addInitScript((eng) => {
  localStorage.setItem('theme', 'light');
  if (eng) localStorage.setItem('ballxpit.searchEngine', eng);
}, flag);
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
// record which engine ran the page's own searches (state.ts calls this same object's search)
await page.evaluate(() => {
  const e = globalThis.ballxpitEngine, orig = e.search.bind(e);
  e.search = async (...a) => { const r = await orig(...a); globalThis.__lastSearches = r.searches; return r; };
});
const workersBefore = page.workers().length;
const t1 = Date.now();
await page.click('.opt-form button[type=submit]');
await page.waitForTimeout(4000);
res.workersDuringSearch = page.workers().length - workersBefore;
if (shots) await page.screenshot({ path: join(out, 'engine-optimise-running-light-1440.png'), fullPage: true });
await page.waitForSelector('.proposal-view', { timeout: 120000 });
res.optimiseMs = Date.now() - t1;
res.optimiseSearches = await page.evaluate(() => globalThis.__lastSearches);
res.proposal = await page.evaluate(() => (document.querySelector('.proposal-head')?.textContent ?? '').replace(/\s+/g, ' ').slice(0, 300));
if (shots) await page.screenshot({ path: join(out, 'engine-optimise-result-light-1440.png'), fullPage: true });
// Use the proposal, then Apply: download the new save
await page.click('text=Use this layout');
await page.waitForURL(/#\/town/);
// the town rescores the accepted layout in a worker: wait for the shown score to move off the save's (up to 60 s)
await page.waitForFunction((was) => { const t = document.querySelector('.sb-value')?.textContent?.trim() ?? ''; return /\d/.test(t) && t !== was; },
  res.shownScore, { timeout: 60000 }).catch(() => undefined);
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
// the search engine (src/engine/flags.ts): one 5 s search, one worker, on each engine; which one ran and its result
res.searchEngines = await page.evaluate(async () => {
  const e = globalThis.ballxpitEngine;
  const out = {};
  for (const eng of ['rust', 'ts']) {
    localStorage.setItem('ballxpit.searchEngine', eng);
    const r = await e.search({}, [], { seconds: 5, seed: 1, jobs: 1 }, () => undefined, new AbortController().signal);
    out[eng] = { searches: r.searches, iters: r.iters, movesPerSec: r.movesPerSec, total: r.evaluation.score.total };
  }
  return out;
});
// the same search of a fixed number of trial moves on each engine: same seed, so the same result bit for bit
res.fixed = await page.evaluate(async (iters) => {
  const e = globalThis.ballxpitEngine;
  const out = {};
  for (const eng of ['rust', 'ts']) {
    localStorage.setItem('ballxpit.searchEngine', eng);
    const t = performance.now();
    const r = await e.search({}, [], { seconds: 3600, iters, seed: 1, jobs: 1 }, () => undefined, new AbortController().signal);
    out[eng] = { ms: Math.round(performance.now() - t), searches: r.searches, iters: r.iters, total: r.evaluation.score.total,
      layout: r.layout, planned: r.planned, launch: r.launch, launchExact: r.launchExact };
  }
  return out;
}, ITERS);
await page.evaluate((eng) => {
  if (eng) localStorage.setItem('ballxpit.searchEngine', eng);
  else localStorage.removeItem('ballxpit.searchEngine');
}, flag);
const problems = [];
const ranOn = (x) => x?.searches?.[0]?.engine;
if (flag && !(res.optimiseSearches ?? []).every((x) => x.engine === flag)) problems.push(`Optimise asked for ${flag} ran on ${JSON.stringify(res.optimiseSearches)}`);
for (const eng of ['rust', 'ts']) {
  if (ranOn(res.searchEngines[eng]) !== eng) problems.push(`5 s search asked for ${eng} ran on ${ranOn(res.searchEngines[eng])}: ${res.searchEngines[eng]?.searches?.[0]?.note ?? ''}`);
  if (ranOn(res.fixed[eng]) !== eng) problems.push(`fixed search asked for ${eng} ran on ${ranOn(res.fixed[eng])}`);
}
const { rust: fr, ts: ft } = res.fixed;
for (const k of ['iters', 'total', 'layout', 'planned', 'launch', 'launchExact']) {
  if (JSON.stringify(fr[k]) !== JSON.stringify(ft[k])) problems.push(`fixed ${ITERS}-move search, seed 1: ${k} differs (rust ${JSON.stringify(fr[k]).slice(0, 120)}, ts ${JSON.stringify(ft[k]).slice(0, 120)})`);
}
if (JSON.stringify(fr.searches.map((x) => x.best)) !== JSON.stringify(ft.searches.map((x) => x.best))) problems.push('fixed search: best score differs');
res.fixedEqual = !problems.some((p) => p.startsWith('fixed'));
res.fixedSummary = { iters: ITERS, rust: { ms: fr.ms, best: fr.searches[0].best, total: fr.total }, ts: { ms: ft.ms, best: ft.searches[0].best, total: ft.total } };
delete fr.layout; delete ft.layout;
res.problems = problems;
res.pageErrors = errors;
res.foreignRequests = foreign;
console.log(JSON.stringify(res, null, 1));
await browser.close();
process.exit(errors.length || foreign.length || problems.length ? 1 : 0);
