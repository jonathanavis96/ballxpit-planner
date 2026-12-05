// Screenshots of Buy next's "upgrade all" rows (5 Dec: "x42 Level 1 Granite Slab to Lvl2"): load a save, wait until the
// ranking is done, then shoot the list with the upgrade-all rows marked, and each such row alone, with its text printed.
//   node scripts/upgrade-all-shot.mjs [baseURL] --save PATH [--out DIR] [--match REGEX] [--name NAME]
// --match: the rows to shoot alone (default the upgrade-all rows); --name: the files' prefix.
// The base URL serves web/app/dist from any static server (pick a free port: another worker's dist may hold :8793).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8797';
const save = resolve(args[args.indexOf('--save') + 1]);
const out = resolve(args.includes('--out') ? args[args.indexOf('--out') + 1] : '.');
const match = new RegExp(args.includes('--match') ? args[args.indexOf('--match') + 1] : 'upgrade (all )?\\d+ from level');
const name = args.includes('--name') ? args[args.indexOf('--name') + 1] : 'upgrade-all';
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 1100 }, reducedMotion: 'reduce' });
const page = await ctx.newPage();
page.on('pageerror', (e) => console.error('page error:', e.message));
await page.goto(`${base}/#/start`);
await page.setInputFiles('input[type=file]', save);
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
await page.evaluate(() => { location.hash = '#/upgrades'; });
const t0 = Date.now();
// the run is done when its progress bar is gone and the ranked list is there
await page.waitForSelector('.buy-rank', { timeout: 900000 });
await page.waitForFunction(() => !document.querySelector('.buy-working'), null, { timeout: 900000, polling: 1000 });
console.log(`ranked in ${((Date.now() - t0) / 1000).toFixed(0)} s`);
await page.waitForTimeout(400);
const rows = await page.$$eval('.buy-row', (els) => els.map((e, i) => ({ i, text: (e.querySelector('.buy-main')?.textContent ?? '').replace(/\s+/g, ' ').trim(),
  act: (e.querySelector('.buy-act')?.textContent ?? '').trim() })));
for (const r of rows) console.log(`${r.i + 1}. ${r.text} | ${r.act}`);
await page.locator('section.buy').screenshot({ path: join(out, `buy-next-${name}.png`) });
let k = 0;
for (const r of rows.filter((x) => match.test(x.text))) {
  await page.locator('.buy-row').nth(r.i).screenshot({ path: join(out, `${name}-row-${++k}.png`) });
}
console.log(`shot buy-next-${name}.png and ${k} rows into ${out}`);
// a "Buy N" row: one step up and one down, its numbers after each
const more = page.locator('.buy-n-b[aria-label="More"]:not([disabled])').first();
if (await more.count()) {
  const row = more.locator('xpath=ancestor::li[1]');
  const txt = async () => (await row.locator('.buy-main').textContent() ?? '').replace(/\s+/g, ' ').trim() + ' | ' + (await row.locator('.buy-act').textContent() ?? '').trim();
  console.log(`Buy N before: ${await txt()}`);
  await more.click();
  await page.waitForTimeout(200);
  console.log(`Buy N after +: ${await txt()}`);
  await row.screenshot({ path: join(out, `${name}-stepped.png`) });
}
await browser.close();
