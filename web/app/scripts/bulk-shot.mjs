// Screenshots of Buy next's "Bulk upgrades" group (5 Dec) at 1440 and 420 px wide, on the demo town with the
// demo helper: the group near the top, one short line per bulk row, the ranked list after it without them.
//   python3 -m http.server PORT --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/bulk-shot.mjs http://127.0.0.1:PORT --out DIR
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8794';
const save = join(here, '../src/data/demo-town.yankai');
const out = resolve(args.includes('--out') ? args[args.indexOf('--out') + 1] : '.');
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const d = readdirSync(cache).filter((x) => /^chromium-\d+$/.test(x)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]))[0];
const exe = ['chrome-linux64/chrome', 'chrome-linux/chrome'].map((s) => join(cache, d, s)).find(existsSync);

let bad = 0;
const browser = await chromium.launch({ executablePath: exe, args: ['--disable-gpu'] });
for (const [width, height] of [[1440, 900], [420, 900]]) {
  const page = await browser.newPage({ viewport: { width, height }, reducedMotion: 'reduce' });
  page.on('pageerror', (e) => { bad++; console.error(`${width}: page error ${e.message}`); });
  await page.goto(`${base}/?helper=demo#/start`);
  await page.waitForSelector('input[type=file]', { state: 'attached' });
  await page.setInputFiles('input[type=file]', save);
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 120000 });
  await page.evaluate(() => { location.hash = '#/upgrades'; });
  await page.waitForSelector('.buy-rank', { timeout: 600000 });
  await page.waitForSelector('.buy-working', { state: 'detached', timeout: 900000 });
  await page.waitForTimeout(600);
  const g = await page.evaluate(() => {
    const sec = document.querySelector('.buy-bulk');
    const titles = sec ? [...sec.querySelectorAll('.buy-title')].map((e) => e.textContent) : [];
    const inRank = [...document.querySelectorAll('section.buy > .buy-rank .buy-title, .buy-rank:not(.buy-bulk .buy-rank) .buy-title')]
      .filter((e) => !e.closest('.buy-bulk')).map((e) => e.textContent).filter((t) => /^(Replace all|Upgrade all|All \d|Buy \d+ .*fit)/.test(t ?? ''));
    sec?.scrollIntoView({ block: 'start' });
    scrollBy(0, -90);
    return { titles, inRank, before: sec ? sec.compareDocumentPosition(document.querySelector('.buy-head') ?? sec) : 0 };
  });
  console.log(`${width}px: Bulk upgrades: ${g.titles.join(' | ') || 'none'}; bulk rows left in the ranked list: ${g.inRank.length}`);
  if (!g.titles.length || g.inRank.length) bad++;
  await page.waitForTimeout(300);
  await page.screenshot({ path: join(out, `bulk-upgrades-${width}.png`) });
  await page.close();
}
await browser.close();
process.exit(bad ? 1 : 0);
