// Screenshots of buying from Buy next with the demo helper (?helper=demo: nothing is bought): the list with its Buy /
// Upgrade buttons and Buy all, the confirm sheet of Buy all, the job's steps after Yes, and the basket of two rows.
//   node scripts/autobuy-shot.mjs [baseURL] [--save PATH] [--out DIR] [--no-job]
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

/** An element as the page lays it out, from a full-page capture at the top (an element shot scrolls it under the sticky
 *  masthead). */
async function shot(page, sel, path) {
  const b = await page.evaluate((q) => { const r = document.querySelector(q).getBoundingClientRect(); return { x: r.x, y: r.y + scrollY, width: r.width, height: r.height }; }, sel);
  await page.evaluate(() => scrollTo(0, 0));
  await page.screenshot({ path, fullPage: true, clip: b });
}

const browser = await chromium.launch({ executablePath: exe, args: ['--disable-gpu'] });
const page = await browser.newPage({ viewport: { width: 1440, height: 1000 }, reducedMotion: 'reduce' });
page.on('pageerror', (e) => console.error('page error:', e.message));
page.on('console', (m) => { if (m.type() === 'error') console.error('console:', m.text().slice(0, 500)); });
await page.goto(`${base}/?helper=demo#/start`);
await page.waitForSelector('input[type=file]', { state: 'attached' });
await page.setInputFiles('input[type=file]', save);
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 120000 })
  .catch(async (e) => { await page.screenshot({ path: join(out, 'autobuy-fail.png') }); console.log('at', page.url()); throw e; });
await page.evaluate(() => { location.hash = '#/upgrades'; });
const t0 = Date.now();
await page.waitForSelector('.buy-rank', { timeout: 600000 });
await page.waitForSelector('.buy-working', { state: 'detached', timeout: 900000 });
console.log(`ranked in ${((Date.now() - t0) / 1000).toFixed(0)} s`);
await page.waitForTimeout(500);
const buy = page.locator('section.buy');
await buy.screenshot({ path: join(out, 'autobuy-list.png') });
console.log('rows:', await page.evaluate(() => [...document.querySelectorAll('.buy-rank > .buy-row')].slice(0, 12).map((li) =>
  `${li.querySelector('.buy-label')?.textContent} | ${li.querySelector('.buy-cost')?.textContent} | ${li.querySelector('.buy-act .btn')?.textContent}${li.querySelector('.buy-act .btn')?.disabled ? ' (off)' : ''} ${li.querySelector('.buy-act-why')?.textContent ?? ''}`).join('\n')));
const all = page.locator('.buy-all');
console.log('Buy all:', await all.textContent(), (await all.isDisabled()) ? `(off: ${await all.getAttribute('title')})` : '');
if (!(await all.isDisabled())) {
  await all.click();
  await page.waitForSelector('.buy-sheet .btn-primary:not([disabled])', { timeout: 30000 }).catch(() => undefined);
  await shot(page, '.buy-sheet', join(out, 'autobuy-confirm-all.png'));
  if (!args.includes('--no-job')) {
    await page.click('.buy-sheet .btn-primary');
    await page.waitForSelector('.buy-sheet .job', { timeout: 30000 });
    await page.waitForTimeout(2500);
    await page.locator('.buy-sheet').screenshot({ path: join(out, 'autobuy-job.png') });
    await page.click('.buy-sheet-x');
  } else await page.click('.buy-sheet .btn:not(.btn-primary)');
}
// the basket: two rows' Buy, then the one sheet that asks for both (4 Dec), at 1440 and at 390 wide
const addable = () => page.locator('.buy-act .btn-buy:not([disabled])');
for (let k = 0; k < 2 && (await addable().count()); k++) {
  await addable().first().click();
  await page.waitForTimeout(300);
}
console.log('in the basket:', await page.locator('.btn-added').count());
if (await page.locator('.buy-sheet').count()) {
  await page.waitForSelector('.buy-sheet .buy-sheet-stock span, .buy-sheet .hn-why', { timeout: 30000 }).catch(() => undefined);
  console.log('sheet:', (await page.locator('.buy-sheet').innerText()).replace(/\n+/g, ' | '));
  await shot(page, '.buy-sheet', join(out, 'autobuy-basket.png'));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForTimeout(400);
  await shot(page, '.buy-sheet', join(out, 'autobuy-basket-phone.png'));
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.click('.buy-sheet .btn:not(.btn-primary)');
}
console.log('shots in', out);
await browser.close();
