// The Optimise search in a real browser: does it end on its time, does Stop work and keep the best layout found, and
// does the page stay responsive? (4 Dec: the page froze after a search on a big town, so it looked like it ran past
// its time, Stop did nothing, and the result was lost.)
//   node web/app/scripts/search-stop-check.mjs [http://127.0.0.1:8791] [--save FILE] [--seconds 20] [--aim human|scripted]
//     [--view map|3d] [--cores 6] [--stop-at 8] [--helper demo] [--max-wait 120] [--shots DIR]
// --cores: what navigator.hardwareConcurrency reports (the page runs one search per core, less one).
// --stop-at S: press Stop S seconds into the search. --helper demo: the page's simulated helper, Fully automated.
// Prints JSON: the wall time from the click to the proposal, the longest time the page did not answer (a 50 ms timer's
// largest gap, per phase), the long tasks, and what the sheet shows at the end.
import { chromium } from 'playwright-core';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8791';
const save = resolve(flag('--save', join(root, 'data/fixtures/save-3dec-30rows/meta1.yankai')));
const seconds = Number(flag('--seconds', '20'));
const stopAt = Number(flag('--stop-at', '0'));
const cores = Number(flag('--cores', '0'));
const maxWait = Number(flag('--max-wait', '120'));
const shots = flag('--shots', '');
if (shots) mkdirSync(shots, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
const browser = await chromium.launch({ executablePath: chromePath(), args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const page = await browser.newPage({ viewport: { width: 1500, height: 950 } });
const errors = [];
page.on('pageerror', (e) => errors.push(String(e)));
await page.addInitScript(({ view, aim, cores }) => {
  localStorage.setItem('view', view);
  localStorage.setItem('aimMode', aim);
  if (cores) Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => cores });
  // the page's heartbeat: the largest gap between two 50 ms ticks is the longest the page did not answer
  globalThis.__beats = [];
  let last = performance.now();
  globalThis.__long = [];
  new PerformanceObserver((l) => { for (const e of l.getEntries()) globalThis.__long.push([Math.round(e.startTime), Math.round(e.duration)]); }).observe({ type: 'longtask', buffered: true });
  setInterval(() => { const t = performance.now(); if (t - last > 250) globalThis.__beats.push([Math.round(last), Math.round(t - last)]); last = t; }, 50);
}, { view: flag('--view', 'map'), aim: flag('--aim', 'human'), cores });
/** CPU seconds the browser's processes have used (this script's children): how many cores the search really keeps busy. */
function cpuSeconds() {
  const rows = execFileSync('ps', ['-eo', 'pid=,ppid=,cputimes='], { encoding: 'utf8' }).trim().split('\n').map((l) => l.trim().split(/\s+/).map(Number));
  const kids = new Set([process.pid]);
  for (let grew = true; grew;) { grew = false; for (const [pid, ppid] of rows) if (kids.has(ppid) && !kids.has(pid)) { kids.add(pid); grew = true; } }
  return rows.filter(([pid]) => kids.has(pid) && pid !== process.pid).reduce((n, r) => n + r[2], 0);
}
const within = (p, ms) => Promise.race([p, new Promise((r) => setTimeout(() => r('NO ANSWER'), ms))]);

await page.goto(`${base}/${flag('--helper', '') === 'demo' ? '?helper=demo' : ''}#/start`);
await page.waitForSelector('.drop');
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/, { timeout: 90000 });
await page.evaluate(() => { location.hash = '#/optimise'; });
await page.waitForSelector('.opt-form');
// loading a save sets the aim for the play mode: choose it here, on the sheet's own switch
await page.click(`.opt-form .aim-switch button:nth-child(${flag('--aim', 'human') === 'scripted' ? 2 : 1})`);
await page.evaluate((s) => {
  const r = document.querySelector('.opt-form input[type=range]');
  r.value = String(s);
  r.dispatchEvent(new Event('input', { bubbles: true }));
}, seconds);
const start = await page.evaluate(() => performance.now());
await page.click('.search-go');
const t0 = Date.now();
const since = () => (Date.now() - t0) / 1000;
const aimShown = await page.evaluate(() => document.querySelector('.live-aim')?.innerText.replace(/\s+/g, ' ') ?? '');
const out = { aim_shown: aimShown, base, save: save.replace(root + '/', ''), seconds, cores, view: flag('--view', 'map'), aim: flag('--aim', 'human'), stopAt };
if (stopAt) {
  await new Promise((r) => setTimeout(r, stopAt * 1000));
  out.live_before_stop = await within(page.evaluate(() => document.querySelector('.live')?.innerText.replace(/\s+/g, ' ').slice(0, 220)), 10000);
  const ts = Date.now();
  await page.click('.stop-search', { timeout: 10000 }).catch((e) => { out.stop_error = e.message.split('\n')[0]; });
  out.stop_click_s = (Date.now() - ts) / 1000;
  if (shots) await within(page.screenshot({ path: join(shots, 'after-stop-click.png') }), 10000);
}
else {
  // how many cores the search keeps busy, over its middle part
  await new Promise((r) => setTimeout(r, seconds * 300));
  const c0 = cpuSeconds(), w0 = Date.now();
  await new Promise((r) => setTimeout(r, seconds * 400));
  out.cores_busy = +((cpuSeconds() - c0) / ((Date.now() - w0) / 1000)).toFixed(1);
  out.cores_shown = await within(page.evaluate(() => document.querySelector('.live-grid')?.innerText.replace(/\s+/g, ' ').slice(0, 160)), 5000);
}
// when the page says what it is doing after the time is up
const texts = [];
let frozenFrom = null, frozen = 0;
for (;;) {
  const s = await within(page.evaluate(() => ({ prop: !!document.querySelector('.proposal-head'), running: !!document.querySelector('.stop-search'),
    line: document.querySelector('.live-time-text')?.textContent ?? '' })), 2000);
  if (s === 'NO ANSWER') { if (frozenFrom === null) frozenFrom = since(); frozen = since() - frozenFrom; }
  else {
    if (frozenFrom !== null) { out.longest_no_answer_s = Math.max(out.longest_no_answer_s ?? 0, since() - frozenFrom); frozenFrom = null; }
    const l = s.line.replace(/[\d.]+/g, '#');
    if (l && texts.at(-1)?.[2] !== l) texts.push([+since().toFixed(1), s.line, l]);
    if (s.prop) { out.proposal_s = since(); break; }
    if (!s.running && since() > 2) { out.no_proposal_at_s = since(); break; }
  }
  if (since() > seconds + maxWait) { out.gave_up_at_s = since(); out.frozen_at_end_s = frozenFrom === null ? 0 : frozen; break; }
  await new Promise((r) => setTimeout(r, 250));
}
out.status_lines = texts.map(([t, l]) => `${t} s: ${l}`);
await new Promise((r) => setTimeout(r, 3000));
out.head = await within(page.evaluate(() => document.querySelector('.proposal-head')?.innerText.replace(/\s+/g, ' ').slice(0, 700) ?? document.querySelector('.side')?.innerText.replace(/\s+/g, ' ').slice(0, 400)), 5000);
out.gaps_over_250ms = await within(page.evaluate((st) => globalThis.__beats.filter(([t]) => t >= st - 100).map(([t, d]) => `${((t - st) / 1000).toFixed(1)} s: ${d} ms`), start), 5000);
// the page's own long tasks: a gap without one is the machine (other programs), not the page
out.long_tasks_over_250ms = await within(page.evaluate((st) => globalThis.__long.filter(([t, d]) => t >= st - 100 && d > 250).map(([t, d]) => `${((t - st) / 1000).toFixed(1)} s: ${d} ms`), start), 5000);
if (shots) await within(page.screenshot({ path: join(shots, 'end.png') }), 10000);
// the page can be reloaded
const tr = Date.now();
const rl = await within(page.reload({ timeout: 10000 }).then(() => 'ok', (e) => e.message.split('\n')[0]), 12000);
out.reload = `${rl} in ${((Date.now() - tr) / 1000).toFixed(1)} s`;
out.errors = errors;
console.log(JSON.stringify(out, null, 1));
await within(browser.close(), 5000);
process.exit(0);
