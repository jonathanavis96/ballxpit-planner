// What the start page's opening animation costs a phone: against a built app on a static server,
//   python3 -m http.server 8793 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/intro-perf.mjs http://127.0.0.1:8793 [--secs 12] [--rates 1,4,6] [--width 390] [--gpu] [--json OUT]
// For each CPU throttle rate (Chrome DevTools' CPU throttling: the page's main thread runs that many times slower), it
// opens #/start at the given width (a 390 px phone at 3x pixels by default), waits for the animation to play, and over
// --secs seconds measures:
//   frames      animation frames the page drew per second, and the frame-to-frame gaps (median, 95th percentile, worst)
//   long tasks  main-thread tasks over 50 ms (count and total)
//   main thread the share of wall time the page's main thread was busy (script, style, layout: Performance.getMetrics)
//   cpu         CPU seconds per wall second of the whole browser (every Chrome process: main thread, raster, GPU,
//               compositor), from /proc: what drains the battery
//   heap        the page's JS heap at the end
// Then the same with the animation scrolled out of view and with the tab hidden (an animation nobody sees should
// cost nothing). Prints a table; --json writes the numbers.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const args = process.argv.slice(2);
const opt = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const secs = Number(opt('--secs', '12'));
const rates = opt('--rates', '1,4,6').split(',').map(Number);
const width = Number(opt('--width', '390'));
const phone = width < 600;

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

// CPU time (s) of all of a process's descendants, from /proc
const TCK = 100;
function treeCpu(root) {
  const kids = new Map();
  for (const p of readdirSync('/proc')) {
    if (!/^\d+$/.test(p)) continue;
    try {
      const s = readFileSync(`/proc/${p}/stat`, 'utf8');
      const f = s.slice(s.lastIndexOf(')') + 2).split(' ');
      const ppid = Number(f[1]);
      (kids.get(ppid) ?? kids.set(ppid, []).get(ppid)).push({ pid: Number(p), cpu: (Number(f[11]) + Number(f[12])) / TCK });
    } catch { /* gone */ }
  }
  let total = 0; // the descendants only: not this script's own Node process
  const stack = [root];
  while (stack.length) for (const k of kids.get(stack.pop()) ?? []) { total += k.cpu; stack.push(k.pid); }
  return total;
}

const pct = (xs, q) => { const s = [...xs].sort((a, b) => a - b); return s.length ? s[Math.min(s.length - 1, Math.floor(q * s.length))] : 0; };

// --gpu: canvas and layers on a (software, SwiftShader) GPU, as a phone composites them; without it headless Chrome
// keeps the canvas in main memory and copies it to the compositor every frame (its 'Commit'), which no phone does
const gpu = args.includes('--gpu') ? ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--enable-gpu-rasterization', '--ignore-gpu-blocklist'] : [];
const browser = await chromium.launch({ executablePath: chromePath(), args: ['--disable-renderer-backgrounding', ...gpu] });
// every Chrome process this script started is a descendant of this Node process
const bpid = process.pid;
const results = [];
for (const rate of rates) {
  const ctx = await browser.newContext({ viewport: { width, height: phone ? 844 : 900 }, deviceScaleFactor: phone ? 3 : 1, isMobile: phone, hasTouch: phone });
  const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page);
  await cdp.send('Performance.enable');
  await page.goto(`${base}/#/start`);
  await page.waitForSelector('.intro:not(.is-loading)');
  await page.waitForTimeout(1500);
  await cdp.send('Emulation.setCPUThrottlingRate', { rate });
  const measure = async (label) => {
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
    const m0 = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((m) => [m.name, m.value]));
    const c0 = bpid ? treeCpu(bpid) : 0, t0 = Date.now();
    await page.waitForTimeout(secs * 1000);
    const wall = (Date.now() - t0) / 1000;
    const c1 = bpid ? treeCpu(bpid) : 0;
    const m1 = Object.fromEntries((await cdp.send('Performance.getMetrics')).metrics.map((m) => [m.name, m.value]));
    const p = await page.evaluate(() => { const w = window; w.__perf.on = false; w.__perfObs?.disconnect(); return w.__perf; });
    const busy = (m1.TaskDuration - m0.TaskDuration) / wall;
    const r = {
      rate, label, width,
      rafPerSec: +(p.gaps.length / wall).toFixed(1),
      gapMs: { p50: +pct(p.gaps, 0.5).toFixed(1), p95: +pct(p.gaps, 0.95).toFixed(1), max: +Math.max(0, ...p.gaps).toFixed(1) },
      longTasks: { n: p.long.length, totalMs: Math.round(p.long.reduce((a, b) => a + b, 0)) },
      mainBusy: +(busy * 100).toFixed(1),
      script: +(((m1.ScriptDuration - m0.ScriptDuration) / wall) * 100).toFixed(1),
      styleLayout: +((((m1.RecalcStyleDuration - m0.RecalcStyleDuration) + (m1.LayoutDuration - m0.LayoutDuration)) / wall) * 100).toFixed(1),
      cpu: +((c1 - c0) / wall).toFixed(2),
      heapMB: +(m1.JSHeapUsedSize / 1048576).toFixed(1),
    };
    results.push(r);
    console.log(`${String(rate).padStart(2)}x ${label.padEnd(10)} rAF ${String(r.rafPerSec).padStart(5)}/s  gaps p50 ${r.gapMs.p50} p95 ${r.gapMs.p95} max ${r.gapMs.max} ms  long ${r.longTasks.n} (${r.longTasks.totalMs} ms)  main ${r.mainBusy}% (script ${r.script}%, style+layout ${r.styleLayout}%)  browser cpu ${r.cpu} cores  heap ${r.heapMB} MB`);
  };
  await measure('playing');
  if (rate === rates[rates.length - 1]) {
    // out of view: scroll the page so the animation is off screen
    await page.evaluate(() => { const f = document.querySelector('.intro'); const y = f.getBoundingClientRect().bottom + window.scrollY + 50; document.body.style.minHeight = `${y + 3000}px`; window.scrollTo(0, y + 200); });
    await page.waitForTimeout(500);
    await measure('offscreen');
    await page.evaluate(() => window.scrollTo(0, 0));
    // hidden tab (headless Chrome keeps every tab visible): the page is told it is hidden, as a phone does when the
    // reader switches apps; requestAnimationFrame keeps running here, so this measures what the page itself skips
    await page.evaluate(() => {
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.waitForTimeout(500);
    await measure('hidden');
  }
  await ctx.close();
}
await browser.close();
if (opt('--json')) writeFileSync(opt('--json'), JSON.stringify(results, null, 1));
