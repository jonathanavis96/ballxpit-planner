// What the result's harvest replay (two maps side by side, the rolling counter) costs the browser: a save is opened in
// the page, a short search runs, and while the replay plays it measures, at each CPU throttle rate and replay speed:
//   frames      animation frames the page drew per second, and the frame-to-frame gaps (median, 95th percentile, worst)
//   long tasks  main-thread tasks over 50 ms (count and total)
//   main thread the share of wall time the page's main thread was busy (script, style + layout: Performance.getMetrics)
//   cpu         CPU seconds per wall second of the whole browser (every Chrome process), from /proc
// Then the same with the replay scrolled out of view and with the tab hidden (a replay nobody sees should cost nothing).
//   node web/app/scripts/replay-perf.mjs [BASE] --save meta1.yankai [--width 1440] [--secs 8] [--rates 1,4]
//        [--speeds 1,2] [--search 15] [--json OUT]
import { chromium } from 'playwright-core';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const args = process.argv.slice(2);
const opt = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const save = opt('--save', null);
const secs = Number(opt('--secs', '8'));
const rates = opt('--rates', '1,4').split(',').map(Number);
const speeds = opt('--speeds', '1,2').split(',');
const width = Number(opt('--width', '1440'));
const searchSecs = opt('--search', '15');
if (!save) { console.error('--save meta1.yankai is needed (a town with a long harvest)'); process.exit(2); }

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const TCK = 100;
function treeCpu(root) {
  const kids = new Map();
  for (const p of readdirSync('/proc')) {
    if (!/^\d+$/.test(p)) continue;
    try {
      const s = readFileSync(`/proc/${p}/stat`, 'utf8');
      const f = s.slice(s.lastIndexOf(')') + 2).split(' ');
      (kids.get(Number(f[1])) ?? kids.set(Number(f[1]), []).get(Number(f[1]))).push({ pid: Number(p), cpu: (Number(f[11]) + Number(f[12])) / TCK });
    } catch { /* gone */ }
  }
  let total = 0;
  const stack = [root];
  while (stack.length) for (const k of kids.get(stack.pop()) ?? []) { total += k.cpu; stack.push(k.pid); }
  return total;
}
const pct = (xs, q) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.floor(q * s.length))] : 0; };

const gpu = args.includes('--gpu') ? ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--enable-gpu-rasterization', '--ignore-gpu-blocklist'] : [];
const browser = await chromium.launch({ executablePath: chromePath(), args: ['--disable-renderer-backgrounding', ...gpu] });
const ctx = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 1 });
const page = await ctx.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text()}`); });
const cdp = await ctx.newCDPSession(page);
await cdp.send('Performance.enable');

await page.goto(`${base}/#/start`);
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/, { timeout: 60000 });
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 90000 });
await page.goto(`${base}/#/optimise`);
await page.waitForSelector('.search-go');
const box = page.locator('input[type=number]').first();
if (await box.isVisible().catch(() => false)) await box.fill(searchSecs);
await page.click('.search-go');
await page.waitForSelector('.proposal-view', { timeout: 300000 });
await page.waitForSelector('.replay .transport', { timeout: 300000 });
await page.evaluate(() => document.querySelector('.replay')?.scrollIntoView({ block: 'start' }));
await page.waitForTimeout(1000);

const results = [];
const restart = async (speed) => {
  await page.click(`.transport .seg-s button:has-text("${speed}×")`);
  await page.click('.transport [aria-label="Replay from the start"]');
  await page.waitForTimeout(400);
};
const measure = async (rate, speed, label) => {
  await page.evaluate(() => {
    const w = window;
    w.__perf = { gaps: [], long: [], last: 0, on: true };
    const tick = (t) => { if (!w.__perf.on) return; if (w.__perf.last) w.__perf.gaps.push(t - w.__perf.last); w.__perf.last = t; requestAnimationFrame(tick); };
    requestAnimationFrame(tick);
    try {
      w.__perfObs = new PerformanceObserver((l) => { for (const e of l.getEntries()) w.__perf.long.push(e.duration); });
      w.__perfObs.observe({ type: 'longtask' });
    } catch { /* no longtask */ }
  });
  const t0clock = await page.evaluate(() => document.querySelector('.transport-caption .step-no')?.textContent);
  const m0 = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((m) => [m.name, m.value]));
  const c0 = treeCpu(process.pid), t0 = Date.now();
  await page.waitForTimeout(secs * 1000);
  const wall = (Date.now() - t0) / 1000;
  const c1 = treeCpu(process.pid);
  const m1 = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((m) => [m.name, m.value]));
  const p = await page.evaluate(() => { const w = window; w.__perf.on = false; w.__perfObs?.disconnect(); return w.__perf; });
  const t1clock = await page.evaluate(() => document.querySelector('.transport-caption .step-no')?.textContent);
  const nodes = await page.evaluate(() => document.querySelectorAll('.replay *').length);
  const r = {
    rate, speed, label, width, replayClock: `${t0clock} -> ${t1clock}`, replayNodes: nodes,
    rafPerSec: +(p.gaps.length / wall).toFixed(1),
    gapMs: { p50: +pct(p.gaps, 0.5).toFixed(1), p95: +pct(p.gaps, 0.95).toFixed(1), max: +Math.max(0, ...p.gaps).toFixed(1) },
    longTasks: { n: p.long.length, totalMs: Math.round(p.long.reduce((a, b) => a + b, 0)) },
    mainBusy: +(((m1.TaskDuration - m0.TaskDuration) / wall) * 100).toFixed(1),
    script: +(((m1.ScriptDuration - m0.ScriptDuration) / wall) * 100).toFixed(1),
    styleLayout: +((((m1.RecalcStyleDuration - m0.RecalcStyleDuration) + (m1.LayoutDuration - m0.LayoutDuration)) / wall) * 100).toFixed(1),
    cpu: +((c1 - c0) / wall).toFixed(2),
    heapMB: +(m1.JSHeapUsedSize / 1048576).toFixed(1),
  };
  results.push(r);
  console.log(`${String(rate).padStart(2)}x cpu ${speed}x ${label.padEnd(9)} fps ${String(r.rafPerSec).padStart(5)}  gaps p50 ${r.gapMs.p50} p95 ${r.gapMs.p95} max ${r.gapMs.max} ms  long ${r.longTasks.n} (${r.longTasks.totalMs} ms)  main ${r.mainBusy}% (script ${r.script}%, style+layout ${r.styleLayout}%)  browser ${r.cpu} cores  heap ${r.heapMB} MB  nodes ${nodes}  clock ${r.replayClock}`);
};

for (const rate of rates) {
  await cdp.send('Emulation.setCPUThrottlingRate', { rate });
  for (const speed of speeds) {
    await restart(speed);
    // the busy part of the harvest: a few seconds in, when every worker is out and the trails are long
    await page.waitForTimeout(Math.round(4000 / Number(speed)));
    await measure(rate, speed, 'playing');
  }
}
await cdp.send('Emulation.setCPUThrottlingRate', { rate: 1 });
// --trace: where the main thread's time goes while it plays at 1x (the renderer main thread's events, by self time)
if (args.includes('--trace')) {
  await restart('1');
  await page.waitForTimeout(3000);
  await browser.startTracing(page, { categories: ['devtools.timeline', 'disabled-by-default-devtools.timeline'] });
  await page.waitForTimeout(4000);
  const tr = JSON.parse((await browser.stopTracing()).toString());
  const all = tr.traceEvents ?? tr;
  const ev = all.filter((e) => e.ph === 'X' && e.dur);
  // the page's renderer main thread (the busiest one, if several renderers)
  const mains = all.filter((e) => e.ph === 'M' && e.name === 'thread_name' && e.args?.name === 'CrRendererMain').map((e) => `${e.pid}:${e.tid}`);
  const busy = new Map(mains.map((k) => [k, 0]));
  for (const e of ev) { const k = `${e.pid}:${e.tid}`; if (busy.has(k)) busy.set(k, busy.get(k) + e.dur); }
  const [tkey] = [...busy].sort((a, b) => b[1] - a[1])[0] ?? [''];
  const mine = ev.filter((e) => `${e.pid}:${e.tid}` === tkey).sort((a, b) => a.ts - b.ts || b.dur - a.dur);
  // self time: an event's duration less its direct children's
  const self = new Map(), stack = [];
  for (const e of mine) {
    while (stack.length && stack[stack.length - 1].ts + stack[stack.length - 1].dur <= e.ts) stack.pop();
    const parent = stack[stack.length - 1];
    if (parent) self.set(parent, (self.get(parent) ?? parent.dur) - e.dur);
    self.set(e, self.get(e) ?? e.dur);
    stack.push(e);
  }
  const by = new Map();
  for (const [e, d] of self) by.set(e.name, (by.get(e.name) ?? 0) + Math.max(0, d));
  const top = [...by].sort((a, b) => b[1] - a[1]).slice(0, 12).map(([n, d]) => `${n} ${(d / 4e4).toFixed(1)}%`);
  console.log('trace (main thread self time, share of 4 s):', top.join(', '));
}
// out of view and hidden, at 1x
await restart('1');
await page.evaluate(() => { document.body.style.minHeight = `${document.body.scrollHeight + 4000}px`; window.scrollTo(0, document.body.scrollHeight); });
await page.waitForTimeout(500);
await measure(1, '1', 'offscreen');
await page.evaluate(() => document.querySelector('.replay')?.scrollIntoView({ block: 'start' }));
await restart('1');
await page.evaluate(() => {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
  document.dispatchEvent(new Event('visibilitychange'));
});
await page.waitForTimeout(500);
await measure(1, '1', 'hidden');
if (args.includes('--shot')) {
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'visible' });
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
    document.dispatchEvent(new Event('visibilitychange'));
    document.querySelector('.replay')?.scrollIntoView({ block: 'start' });
  });
  await restart('1');
  await page.waitForTimeout(Number(opt('--shot-at', '12')) * 1000);
  await page.screenshot({ path: opt('--shot') });
}
if (errors.length) console.log('errors:', errors.slice(0, 5));
await browser.close();
if (opt('--json')) writeFileSync(opt('--json'), JSON.stringify({ base, save, results, errors }, null, 1));
