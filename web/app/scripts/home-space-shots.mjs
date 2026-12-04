// The start page's hero at phone and desktop widths: a screenshot of the first screen and the gaps that matter (the
// empty middle column between the hero text and the intro panel, the band under each above "Two ways to use it").
//   node tools/lighthouse/serve.mjs web/app/dist 4199 &
//   node web/app/scripts/home-space-shots.mjs [http://127.0.0.1:4199] [--out DIR] [--tag before] [--fit SECONDS]
// Prints JSON (px): panel and map sizes, the middle gap, the gap from the text and from the panel to the next heading,
// the layout shift while the page loads (CLS), and with --fit the most the intro's side column (caption and counts)
// needed over the whole animation against the room it has (overflow > 0 is a fault: text cut or the panel grown).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:4199';
const out = resolve(flag('--out', '.'));
const tag = flag('--tag', 'shot');
const fitSecs = Number(flag('--fit', '0'));
const sizes = flag('--sizes', '390x844,1280x800,1440x900,1920x1080,2560x1440').split(',').map((s) => s.split('x').map(Number));
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const res = [];
try {
  for (const [w, h] of sizes) {
    const page = await browser.newPage({ viewport: { width: w, height: h }, deviceScaleFactor: 1, reducedMotion: 'reduce' });
    await page.addInitScript(() => {
      window.__cls = 0;
      new PerformanceObserver((l) => { for (const e of l.getEntries()) if (!e.hadRecentInput) window.__cls += e.value; }).observe({ type: 'layout-shift', buffered: true });
    });
    await page.goto(`${base}/#/start`, { waitUntil: 'networkidle' });
    await page.waitForSelector('.intro:not(.is-loading) .intro-board canvas');
    await page.waitForTimeout(300);
    const m = await page.evaluate(() => {
      const r = (s) => { const e = document.querySelector(s); if (!e) return null; const b = e.getBoundingClientRect(); return { x: Math.round(b.left), y: Math.round(b.top), w: Math.round(b.width), h: Math.round(b.height), r: Math.round(b.right), b: Math.round(b.bottom) }; };
      const copy = r('.hero-copy'), intro = r('.hero .intro'), svg = r('.hero .intro .intro-board'), modes = r('.modes-h'), notes = r('.hero-notes'), lede = r('.lede'), hero = r('.hero');
      // the widest line of text in the hero copy: the copy column's used width
      let textR = 0;
      for (const el of document.querySelectorAll('.hero-copy h1, .hero-copy .lede, .hero-copy .hero-cta, .hero-copy .hero-notes li')) {
        const rg = document.createRange(); rg.selectNodeContents(el);
        for (const q of rg.getClientRects()) textR = Math.max(textR, q.right);
      }
      const side = intro.y >= copy.b - 1 ? null : intro; // phone: stacked
      return {
        hero, copy, intro, svg,
        middleGap: side ? Math.round(intro.x - textR) : null,
        textToModes: Math.round(modes.y - notes.b),
        panelToModes: Math.round(modes.y - intro.b),
        sideways: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        cls: Number(window.__cls.toFixed(4)),
      };
    });
    await page.screenshot({ path: join(out, `${tag}-${w}.png`) });
    await page.screenshot({ path: join(out, `${tag}-${w}-full.png`), fullPage: true });
    let fit = null;
    if (fitSecs && m.intro.x > m.copy.x) {
      // the animation itself (not the reduced-motion still): every scene's caption and counts, sampled
      const p2 = await browser.newPage({ viewport: { width: w, height: h }, deviceScaleFactor: 1 });
      await p2.goto(`${base}/#/start`, { waitUntil: 'networkidle' });
      await p2.waitForSelector('.intro:not(.is-loading) .intro-board canvas');
      fit = await p2.evaluate(async (secs) => {
        let worst = -1e9, at = '', hMin = 1e9, hMax = 0;
        const t0 = performance.now();
        while (performance.now() - t0 < secs * 1000) {
          const fig = document.querySelector('.hero .intro'), cap = fig.querySelector('.intro-cap'), foot = fig.querySelector('.intro-foot');
          const inner = fig.clientHeight, need = cap.offsetHeight + foot.scrollHeight;
          const fh = fig.getBoundingClientRect().height; hMin = Math.min(hMin, fh); hMax = Math.max(hMax, fh);
          if (need - inner > worst) { worst = need - inner; at = fig.querySelector('.intro-step')?.textContent ?? ''; }
          await new Promise((r) => setTimeout(r, 200));
        }
        return { overflow: Math.round(worst), scene: at, panelH: [Math.round(hMin), Math.round(hMax)] };
      }, fitSecs);
      await p2.close();
    }
    res.push({ size: `${w}x${h}`, ...m, fit });
    await page.close();
  }
} finally { await browser.close(); }
console.log(JSON.stringify(res, null, 1));
