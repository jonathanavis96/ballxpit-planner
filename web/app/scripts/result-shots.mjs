// The result screen after a search, in its order: the harvest replay with its counter (part way, then over), Before /
// after, Step by step. With no save: the demo town; with --save FILE: that meta1.yankai, opened in the page (nothing is
// uploaded: the site works in the browser).
//   node web/app/scripts/result-shots.mjs [BASE] [--width 1440] [--save meta1.yankai] [--out DIR] [--seconds 20]
// Prints JSON (the counter's figures part way and at the end, the headline, console errors); exits 1 on a page or
// console error, sideways scroll, or a counter that does not end on the Town figures.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const arg = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const width = Number(arg('--width', '1440'));
const save = arg('--save', null);
const secs = arg('--seconds', '20');
const out = resolve(arg('--out', 'result-shots'));
const tag = save ? 'save' : 'demo';
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const mobile = width < 600;
const ctx = await browser.newContext({ viewport: { width, height: mobile ? 844 : width < 1100 ? 768 : 900 }, deviceScaleFactor: mobile ? 2 : 1, hasTouch: mobile });
const page = await ctx.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text()}`); });
const res = { base, width, town: tag };
const shot = async (name) => {
  await page.screenshot({ path: join(out, `result-${tag}-${width}-${name}.png`) });
};
const overflow = async (name) => {
  const w = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (w > 0) (res.sidewaysScroll ??= []).push(`${name}: ${w}px`);
};
const tally = () => page.evaluate(() => [...document.querySelectorAll('.tally-num')].map((e) => e.textContent));

await page.goto(`${base}/#/start`);
if (save) {
  await page.setInputFiles('input[type=file]', save);
  await page.waitForURL(/#\/town/, { timeout: 60000 });
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 90000 });
  res.townValue = (await page.textContent('.sb-value'))?.trim();
  await page.goto(`${base}/#/optimise`);
  await page.waitForSelector('.search-go');
  const box = page.locator('input[type=number]').first();
  if (await box.isVisible().catch(() => false)) await box.fill(secs);
  await page.click('.search-go');
} else {
  await page.waitForSelector('.demo-cta button');
  await page.click('.demo-cta button');
  await page.waitForURL(/#\/town/, { timeout: 120000 }).catch(async (e) => { await shot('0-stuck'); throw e; });
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
  res.townValue = (await page.textContent('.sb-value'))?.trim();
  await page.click('.demo-actions button'); // the walk-through starts the search
}
await page.waitForSelector('.proposal-view', { timeout: 300000 });
const tResult = Date.now();
res.headline = (await page.textContent('.proposal-title h1'))?.replace(/\s+/g, ' ').trim();
res.firstTab = await page.evaluate(() => document.querySelector('.proposal-view [role=tab][aria-selected=true]')?.textContent?.trim());
await page.waitForSelector('.tally', { timeout: 300000 }).then(() => { res.counterAfterMs = Date.now() - tResult; }).catch(async (e) => {
  res.stage = (await page.textContent('.proposal-view .stage').catch(() => ''))?.replace(/\s+/g, ' ').slice(0, 300);
  res.errors = errors; console.log(JSON.stringify(res, null, 1));
  await shot('0-no-counter'); throw e;
});
await page.waitForTimeout(1500);
res.partWay = await tally();
await overflow('replay');
await shot('1-replay-rolling');
await page.waitForSelector('.tally.is-done', { timeout: 120000 });
await page.waitForSelector('.replay-next', { timeout: 10000 });
await page.waitForTimeout(600);
res.atEnd = await tally();
res.delta = (await page.textContent('.tally-delta'))?.trim();
res.resources = await page.$$eval('.tally-res li', (ls) => ls.map((l) => l.getAttribute('title')));
await shot('2-replay-over');
await page.click('.replay-next');
await page.waitForTimeout(900);
res.secondTab = await page.evaluate(() => document.querySelector('.proposal-view [role=tab][aria-selected=true]')?.textContent?.trim());
await overflow('compare');
await shot('3-before-after');
await page.click('.stage-foot .replay-next');
await page.waitForTimeout(1500);
res.thirdTab = await page.evaluate(() => document.querySelector('.proposal-view [role=tab][aria-selected=true]')?.textContent?.trim());
await overflow('steps');
await shot('4-steps');

// the counter ends on the engine's figures: the strip's own now -> new pair
const strip = await page.evaluate(() => [...document.querySelectorAll('.stat-main .stat-pair .was, .stat-main .stat-pair b')].map((e) => e.textContent));
res.strip = strip;
res.endsOnEngine = JSON.stringify(strip) === JSON.stringify(res.atEnd);
res.rolled = res.partWay.some((v, i) => v !== res.atEnd[i]);
res.errors = errors;
console.log(JSON.stringify(res, null, 1));
await browser.close();
process.exit(errors.length || res.sidewaysScroll || !res.endsOnEngine ? 1 : 0);
