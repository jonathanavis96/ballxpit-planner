// The proposal map's numbered pins keep at least 10 px radius on screen however the map is drawn, including short and
// landscape windows where app.css caps the map's height and the SVG fits the height, not the width (Codex, PR #15 r3).
//   (cd web/app/dist && python3 -m http.server 8791 --bind 127.0.0.1) &
//   node web/app/scripts/pin-scale-check.mjs [http://127.0.0.1:8791] [--sizes 1440x600,844x390,390x844,1440x900] [--shots DIR]
// Loads the frozen test save, runs a short optimise, and on the proposal's Before / after tab measures each pin circle's on-screen radius
// (getBoundingClientRect). Prints JSON; exit 1 when a pin is under 9.5 px or no pin is drawn.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8791';
const sizes = flag('--sizes', '1440x600,844x390,390x844,1440x900').split(',').map((s) => s.split('x').map(Number));
const shotDir = flag('--shots', null);
const save = join(root, 'web/app/src/engine/fixtures/town.yankai');

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const report = [];
let bad = 0;
for (const [w, h] of sizes) {
  const phone = w < 900;
  const ctx = await browser.newContext({ viewport: { width: w, height: h }, deviceScaleFactor: 1, hasTouch: phone, isMobile: phone });
  await ctx.addInitScript(() => { localStorage.setItem('view', 'map'); localStorage.removeItem('helperToken'); });
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  await page.goto(`${base}/#/start`);
  await page.waitForSelector('.modes');
  await page.setInputFiles('input[type=file]', save);
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
  await page.evaluate(() => { location.hash = '#/optimise'; });
  await page.waitForSelector('.opt-form');
  await page.$eval('.opt-form input[type=range]', (el) => { el.value = '5'; el.dispatchEvent(new Event('input', { bubbles: true })); });
  await page.click('.opt-form button[type=submit]');
  await page.waitForSelector('.proposal-view', { timeout: 90000 });
  await page.click('.tabs button:has-text("Before / after")');
  // the pins come once both traced harvests (now and the proposal) have run
  await page.waitForSelector('.gain-pin circle', { timeout: 90000 }).catch(() => {});
  await page.waitForTimeout(800);
  const m = await page.evaluate(() => {
    const circles = [...document.querySelectorAll('.gain-pin circle')];
    const svg = circles[0]?.closest('svg');
    const box = svg?.getBoundingClientRect();
    const vb = svg?.viewBox.baseVal;
    return {
      pins: circles.length,
      box: box && [Math.round(box.width), Math.round(box.height)],
      viewBox: vb && [vb.width, vb.height],
      drawnPxPerTile: svg && +svg.getScreenCTM().a.toFixed(2),
      widthOnlyPxPerTile: box && vb && +(box.width / vb.width).toFixed(2),
      radiiPx: circles.map((c) => +(c.getBoundingClientRect().width / 2).toFixed(1)),
    };
  });
  const minR = m.radiiPx.length ? Math.min(...m.radiiPx) : 0;
  const ok = m.pins > 0 && minR >= 9.5;
  if (!ok) { bad++; if (shotDir) await page.screenshot({ path: join(shotDir, `pin-scale-${w}x${h}.png`) }); }
  report.push({ size: `${w}x${h}`, ok, minRadiusPx: minR, ...m, errors });
  await ctx.close();
}
await browser.close();
console.log(JSON.stringify(report, null, 1));
process.exit(bad ? 1 : 0);
