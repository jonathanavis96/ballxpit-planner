// The whole site at one width, through the demo (no save file): every sheet, Town in Map and 3D, each proposal tab.
//   python3 -m http.server 8793 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/site-ui-pass.mjs [http://127.0.0.1:8793] [--width 1440] [--tag after] [--out docs/site-ui-pass]
//   [--seconds 6] [--full]
// Writes <screen>-<tag>-<width>.png (the first screen, what a visitor sees before scrolling; --full: the whole page)
// and prints JSON: sideways scroll per screen, page and console errors.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const arg = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const width = Number(arg('--width', '1440'));
const tag = arg('--tag', 'after');
const secs = Number(arg('--seconds', '6'));
const full = args.includes('--full');
const out = resolve(root, arg('--out', 'docs/site-ui-pass'));
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath(), args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
const phone = width < 600;
const ctx = await browser.newContext({ viewport: { width, height: phone ? 844 : 900 }, deviceScaleFactor: phone ? 2 : 1, hasTouch: phone, isMobile: phone });
await ctx.addInitScript(() => { if (!sessionStorage.getItem('pass')) { localStorage.clear(); localStorage.setItem('view', 'map'); sessionStorage.setItem('pass', '1'); } });
const page = await ctx.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text().slice(0, 300)}`); });
const res = { base, width, tag, sideways: {} };
const shot = async (name, opts = {}) => {
  if (!opts.keepScroll) await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(opts.wait ?? 500);
  const w = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (w > 0) res.sideways[name] = w;
  await page.screenshot({ path: join(out, `${name}-${tag}-${width}.png`), fullPage: full || !!opts.full });
};
const nav = (r) => page.evaluate((x) => { location.hash = `#/${x}`; }, r);
const view = async (v) => {
  const b = await page.$(`.view-toggle button:has-text("${v === '3d' ? '3D' : 'Map'}")`);
  if (!b) return false;
  await b.click();
  if (v === '3d') { await page.waitForSelector('.town3d-host canvas', { timeout: 30000 }); await page.waitForTimeout(2500); }
  return true;
};
const next = async () => { await page.click('.demo-actions .btn-primary'); };

await page.goto(`${base}/#/start`);
await page.waitForSelector('.demo-cta button');
await shot('01-start');
await shot('01-start-full', { full: true });
await page.click('.demo-cta button');
await page.waitForURL(/#\/town/);
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
await shot('02-town-map');
if (await view('3d')) { await shot('03-town-3d'); await view('map'); }
await next();
await page.waitForURL(/#\/optimise/);
await page.waitForSelector('.live-time', { timeout: 30000 });
await page.waitForTimeout(secs * 1000);
await shot('04-optimise-live');
await page.waitForSelector('.proposal-view', { timeout: 300000 });
await shot('05-proposal');
await next();
await page.waitForTimeout(800);
await shot('06-compare');
await next();
await page.waitForTimeout(1500);
await shot('07-steps');
await next();
await page.waitForFunction(() => !/Simulating both harvests/.test(document.querySelector('.stage')?.textContent ?? ''), null, { timeout: 120000 });
await page.waitForTimeout(2500);
await shot('08-replay');
await next();
await page.waitForURL(/#\/apply/);
await page.waitForTimeout(1500);
await shot('09-apply');
await nav('harvest');
await page.waitForTimeout(3000);
await shot('10-harvest');
await nav('upgrades');
await page.waitForTimeout(3000);
await shot('11-buy-next');
await nav('characters');
await page.waitForTimeout(1500);
await shot('12-characters');
res.errors = errors;
console.log(JSON.stringify(res, null, 1));
await browser.close();
