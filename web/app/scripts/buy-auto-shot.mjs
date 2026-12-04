// Buy by itself with the demo helper (?helper=demo: nothing is bought, no game touched): the switch turned on, a save
// loaded, the ranking left to end; then what it did (the sheet buying the top row, or the line saying why not).
//   node scripts/buy-auto-shot.mjs [baseURL] [--save PATH] [--out DIR]
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const save = args.includes('--save') ? resolve(args[args.indexOf('--save') + 1]) : join(here, '../src/data/demo-town.yankai');
const out = args.includes('--out') ? resolve(args[args.indexOf('--out') + 1]) : join(here, '../../../docs/web-ui');
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const d = readdirSync(cache).filter((x) => /^chromium-\d+$/.test(x)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]))[0];
const exe = ['chrome-linux64/chrome', 'chrome-linux/chrome'].map((s) => join(cache, d, s)).find(existsSync);

const browser = await chromium.launch({ executablePath: exe, args: ['--disable-gpu'] });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' });
page.on('pageerror', (e) => console.error('page error:', e.message));
await page.goto(`${base}/?helper=demo#/start`);
await page.waitForSelector('input[type=file]', { state: 'attached' });
await page.setInputFiles('input[type=file]', save);
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 120000 });
await page.evaluate(() => { location.hash = '#/upgrades'; });
await page.waitForSelector('.buy-auto input', { timeout: 60000 });
console.log('switch on at first:', await page.isChecked('.buy-auto input'));
await page.locator('section.buy .rec-head').screenshot({ path: join(out, 'buy-auto-off.png') });
await page.check('.buy-auto input');
const t0 = Date.now();
await page.waitForSelector('.buy-rank', { timeout: 600000 });
await page.waitForSelector('.buy-working', { state: 'detached', timeout: 900000 });
console.log(`ranked in ${((Date.now() - t0) / 1000).toFixed(0)} s`);
console.log('top row:', await page.evaluate(() => {
  const li = document.querySelector('.buy-rank > .buy-row');
  return li ? `${li.querySelector('.buy-label')?.textContent} | ${li.querySelector('.buy-gain')?.textContent} | ${li.querySelector('.buy-pay')?.textContent}` : 'none';
}));
// what it did: a sheet that buys, or the line saying why it bought nothing
await page.waitForFunction(() => document.querySelector('.buy-sheet') || [...document.querySelectorAll('.buy-note')].some((p) => /Buy by itself/.test(p.textContent ?? '')), null, { timeout: 60000 });
await page.waitForTimeout(4000);
const sheet = await page.locator('.buy-sheet').count();
console.log(sheet ? `sheet: ${(await page.locator('.buy-sheet').innerText()).slice(0, 600)}` : `note: ${await page.locator('.buy-note').allInnerTexts()}`);
await page.locator('section.buy').screenshot({ path: join(out, 'buy-auto-on.png') });
await browser.close();
