// The step guide on the fixture town: a short search, Step by step, Next x2, then Apply's "move them by hand".
//   node scripts/guide-check.mjs [baseURL] [outDir]
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const base = process.argv[2] ?? 'http://127.0.0.1:5191';
const out = process.argv[3] ?? '.';
const save = resolve(here, '../src/engine/fixtures/town.yankai');
const cache = join(homedir(), '.cache/ms-playwright');
const dir = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse().map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);
const browser = await chromium.launch({ executablePath: dir });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
page.on('pageerror', (e) => console.error('page error:', e.message));
page.on('console', (m) => { if (m.type() === 'error') console.error('console:', m.text().slice(0, 500)); });
await page.addInitScript(() => { localStorage.setItem('view', 'map'); });
await page.goto(`${base}/#/start`);
await page.setInputFiles('input[type=file]', save);
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 90000 }).catch(async (e) => { await page.screenshot({ path: join(out, 'load-fail.png') }); throw e; });
await page.evaluate(() => { location.hash = '#/optimise'; });
await page.waitForSelector('.opt-form');
await page.$eval('.opt-form input[type=range]', (el) => { el.value = '8'; el.dispatchEvent(new Event('input', { bubbles: true })); });
await page.click('.opt-form button[type=submit]');
await page.waitForSelector('.proposal-view', { timeout: 180000 });
await page.click('.tabs button:has-text("Step by step")');
await page.waitForSelector('.guide, .stage-body .error, .stage-body .muted', { timeout: 60000 });
await page.waitForTimeout(2500);
const t0 = await page.evaluate(() => [document.querySelector('.guide-count')?.textContent, document.querySelector('.guide-what')?.textContent, document.querySelector('.guide-why')?.textContent]);
console.log('step view:', JSON.stringify(t0));
await page.screenshot({ path: join(out, 'guide-1.png') });
await page.click('.guide-next'); await page.waitForTimeout(400);
console.log('Next in view at 900 high:', await page.evaluate(() => { const r = document.querySelector('.guide-next').getBoundingClientRect(); return r.bottom <= innerHeight && r.top >= 0; }));
await page.screenshot({ path: join(out, 'guide-2-mid.png') });
await page.waitForTimeout(2200);
await page.click('.guide-next'); await page.waitForTimeout(2500);
console.log('after 2 x Next:', JSON.stringify(await page.evaluate(() => [document.querySelector('.guide-count')?.textContent, document.querySelector('.guide-what')?.textContent, document.querySelector('.guide-why')?.textContent])));
await page.screenshot({ path: join(out, 'guide-3.png') });
// Apply: use the layout, then the hand steps
await page.evaluate(() => window.scrollTo(0, 0));
await page.click('button:has-text("Edit it")');
await page.waitForTimeout(1500);
await page.evaluate(() => { location.hash = '#/apply'; });
await page.waitForSelector('.apply-hand .guide, .apply-hand .muted', { timeout: 60000 }).catch(() => console.error('no hand steps on Apply'));
await page.waitForTimeout(2500);
const h = await page.$('.apply-hand');
if (h) { await h.scrollIntoViewIfNeeded(); await h.screenshot({ path: join(out, 'apply-hand.png') }); }
// Upgrades: Buy next's order
await page.evaluate(() => { location.hash = '#/upgrades'; });
await page.waitForSelector('.buy-order', { timeout: 240000 }).catch(() => console.error('no Buy next order'));
const bo = await page.$('.buy-order');
if (bo) { await bo.scrollIntoViewIfNeeded(); await bo.screenshot({ path: join(out, 'buy-order.png') }); }
await browser.close();
