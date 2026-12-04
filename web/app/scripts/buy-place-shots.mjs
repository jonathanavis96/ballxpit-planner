// Buy next's places in words and the map that lights them up: load a save, wait for the ranking, screenshot the list,
// then point at the first land row and the first replacement row and screenshot each with its small map.
//   node scripts/buy-place-shots.mjs URL SAVE OUT_DIR
// (URL: the live site or a served dist; nothing is written but the screenshots.)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const [base, save, outArg] = process.argv.slice(2);
const out = resolve(outArg ?? '.');
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const d = readdirSync(cache).filter((x) => /^chromium-\d+$/.test(x)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]))[0];
const exe = ['chrome-linux64/chrome', 'chrome-linux/chrome'].map((s) => join(cache, d, s)).find(existsSync);
const browser = await chromium.launch({ executablePath: exe, args: ['--disable-gpu'] });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' });
page.on('pageerror', (e) => console.error('page error:', e.message));
await page.goto(`${base}/#/start`);
await page.setInputFiles('input[type=file]', resolve(save));
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
await page.evaluate(() => { location.hash = '#/upgrades'; });
const t0 = Date.now();
await page.waitForSelector('.buy-rank', { timeout: 600000 });
await page.waitForFunction(() => !document.querySelector('section.buy[aria-busy="true"]'), null, { timeout: 600000 });
console.log(`ranked in ${((Date.now() - t0) / 1000).toFixed(1)} s`);
await page.waitForTimeout(500);
await page.locator('section.buy').screenshot({ path: join(out, 'buy-list.png') });
const titles = await page.locator('.buy-rank .buy-title').allTextContents();
console.log('row titles:\n  ' + titles.join('\n  '));
const warn = await page.locator('.buy-warn').allTextContents();
console.log('warning:', warn.length ? warn.join(' | ') : '(none)');
const coords = titles.filter((t) => /\(-?\d+, ?-?\d+\)|#\d/.test(t));
console.log('titles with a coordinate or #id:', coords.length ? coords : 'none');
for (const [name, sel] of [['land', '.buy-row.kind-land'], ['replace', '.buy-row.kind-replace'], ['build', '.buy-row.kind-build']]) {
  const row = page.locator(sel).first();
  if (!(await row.count())) { console.log(`no ${name} row`); continue; }
  await row.locator('.buy-main').hover();
  await page.waitForSelector('.buy-locator', { timeout: 5000 });
  const box = await row.boundingBox();
  await page.screenshot({ path: join(out, `buy-hover-${name}.png`), clip: { x: 0, y: Math.max(0, box.y - 20), width: 1100, height: box.height + 300 } });
  console.log(`hover ${name}: ${await row.locator('.buy-title').textContent()}`);
}
await browser.close();
