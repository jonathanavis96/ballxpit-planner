// Screenshots of the shell (header), Start and Characters at phone and desktop widths, from a data/fixtures/ save.
//   npx vite --port 5179 &   then   node scripts/shell-shots.mjs [baseURL] [outDir]
// Runs against the dev server (it imports scripts/fixture-engine.ts in the page). Fails on any console error or a page
// wider than the window.
import { chromium } from 'playwright-core';
import { mkdirSync, readFileSync, existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const base = process.argv[2] ?? 'http://127.0.0.1:5179';
const out = resolve(process.argv[3] ?? join(root, 'docs/ui-shell'));
mkdirSync(out, { recursive: true });
const town = JSON.parse(readFileSync(join(root, 'data/fixtures/save-2dec-1531.json'), 'utf8'));
// a pre-installed Chromium where there is one (CHROME=/path overrides), else Playwright's own
const exe = [process.env.CHROME, '/opt/pw-browsers/chromium'].find((p) => p && existsSync(p));
const browser = await chromium.launch(exe ? { executablePath: exe } : {});
let bad = 0;

for (const [tag, viewport] of [['390', { width: 390, height: 844 }], ['1440', { width: 1440, height: 900 }]]) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: 1 });
  await ctx.addInitScript(() => { localStorage.clear(); });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => { bad++; console.error(`[${tag}] page error:`, e.message); });
  page.on('console', (m) => { if (m.type() === 'error') { bad++; console.error(`[${tag}] console:`, m.text().slice(0, 400)); } });
  const shot = async (name, full = true, top = true) => {
    if (top) await page.evaluate(() => window.scrollTo(0, 0));
    await page.waitForTimeout(500);
    const w = await page.evaluate(() => document.documentElement.scrollWidth);
    if (w > viewport.width) { bad++; console.error(`[${tag}] ${name}: page is ${w}px wide, wider than ${viewport.width}`); }
    await page.screenshot({ path: join(out, `${name}-${tag}.png`), fullPage: full });
    console.log('shot', `${name}-${tag}.png`);
  };
  await page.goto(`${base}/#/start`);
  await page.waitForSelector('.modes');
  await page.waitForTimeout(1500);
  await shot('start-first-screen', false);
  await shot('start');
  await page.click('.more-info > summary');
  await page.locator('.more-info').scrollIntoViewIfNeeded();
  await shot('start-more-info', false, false);
  await page.evaluate(async (t) => { const m = await import('/scripts/fixture-engine.ts'); await m.useFixture(t); }, town);
  await page.waitForSelector('.sheets');
  await page.evaluate(() => { location.hash = '#/characters'; });
  await page.waitForSelector('.char-list');
  await shot('characters');
  await shot('characters-first-screen', false);
  await ctx.close();
}
await browser.close();
if (bad) { console.error(`${bad} problem(s)`); process.exit(1); }
