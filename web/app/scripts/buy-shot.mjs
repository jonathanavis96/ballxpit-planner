// Screenshots of the Buy next tab into docs/web-ui/ (desktop and phone): load the save, open the tab, wait for the
// ranking (the engine scores every candidate in its own worker), open the top row's before / after.
//   node scripts/buy-shot.mjs [baseURL] [--save PATH]
// The base URL serves web/app/dist from any static server, e.g. (cd web/app/dist && python3 -m http.server 8792).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8792';
const save = args.includes('--save') ? resolve(args[args.indexOf('--save') + 1]) : join(root, 'data/raw/save/meta1.yankai');
const out = join(root, 'docs/web-ui');
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
for (const [tag, vp] of [['desktop', { width: 1440, height: 1000 }], ['phone', { width: 390, height: 844 }]]) {
  const ctx = await browser.newContext({ viewport: vp, deviceScaleFactor: tag === 'phone' ? 2 : 1, reducedMotion: 'reduce' });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => console.error(`[${tag}] page error:`, e.message));
  page.on('console', (m) => { if (m.type() === 'error') console.error(`[${tag}] console:`, m.text().slice(0, 2000)); });
  await page.goto(`${base}/#/start`);
  await page.setInputFiles('input[type=file]', save);
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
  await page.evaluate(() => { location.hash = '#/upgrades'; });
  await page.waitForSelector('.buy-working', { timeout: 20000 });
  await page.screenshot({ path: join(out, `buy-next-working-${tag}.png`) });
  const t0 = Date.now();
  await page.waitForSelector('.buy-rank', { timeout: 600000 });
  console.log(`[${tag}] ranked in ${((Date.now() - t0) / 1000).toFixed(0)} s`);
  await page.waitForTimeout(400);
  await page.locator('section.buy').screenshot({ path: join(out, `buy-next-${tag}.png`) });
  const first = page.locator('.buy-row').first();
  await first.screenshot({ path: join(out, `buy-next-detail-${tag}.png`) });
  console.log('shot', `buy-next-${tag}.png`, `buy-next-detail-${tag}.png`);
  await ctx.close();
}
await browser.close();
