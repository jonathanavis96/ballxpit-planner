// The Find a better layout panel's time slider and building list, at 1440, 1024 and 390 wide:
//   node web/app/scripts/search-panel-shots.mjs [BASE_URL] [--save FILE] [--out DIR]
// Loads the save, opens Optimise, puts the slider on 5 min, 10 min and 30 min (keyboard), opens the building list, and
// saves a picture of each, plus whether the list lies inside the window and over everything (elementFromPoint).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const save = resolve(flag('--save', join(root, 'data/raw/save/meta1.yankai')));
const out = resolve(flag('--out', 'search-panel-shots'));
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
// the slider's stops (lib/searchTime.ts): one arrow press is one stop
const stops = [];
for (let s = 5; s <= 300; s += 5) stops.push(s);
for (let s = 330; s <= 600; s += 30) stops.push(s);
for (let s = 660; s <= 1800; s += 60) stops.push(s);

const browser = await chromium.launch({ executablePath: chromePath() });
const report = [];
for (const [w, h] of [[1440, 900], [1024, 768], [390, 844]]) {
  const page = await browser.newPage({ viewport: { width: w, height: h } });
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  await page.goto(`${base}/#/start`);
  await page.waitForSelector('.drop');
  await page.setInputFiles('input[type=file]', save);
  try { await page.waitForURL(/#\/town/, { timeout: 120_000 }); } catch (e) {
    await page.screenshot({ path: join(out, `stuck-${w}.png`) });
    throw e;
  }
  await page.goto(`${base}/#/optimise`);
  const range = page.locator('.opt-form input[type=range]');
  await range.waitFor();
  await range.scrollIntoViewIfNeeded();
  for (const [label, target] of [['5min', 300], ['10min', 600], ['30min', 1800]]) {
    await range.focus();
    await page.keyboard.press('Home');
    const n = stops.indexOf(target);
    for (let i = 0; i < n; i++) await page.keyboard.press('ArrowRight');
    const big = await page.locator('.time-label b').innerText();
    const btn = await page.locator('.search-go').innerText();
    const file = join(out, `slider-${label}-${w}.png`);
    await page.locator('.opt-form').screenshot({ path: file });
    report.push({ w, label, big, button: btn.trim(), file });
  }
  // the building list: open it and check it is whole, in the window and on top
  const input = page.locator('.bpick input');
  await input.scrollIntoViewIfNeeded();
  await input.click();
  await page.locator('.bpick-list').waitFor();
  const geo = await page.evaluate(() => {
    const l = document.querySelector('.bpick-list'); const r = l.getBoundingClientRect();
    const top = document.elementFromPoint(r.left + r.width / 2, r.top + Math.min(r.height - 4, 30));
    return { top: Math.round(r.top), bottom: Math.round(r.bottom), left: Math.round(r.left), right: Math.round(r.right), vw: innerWidth, vh: innerHeight,
      up: l.classList.contains('is-up'), onTop: !!top && l.contains(top), inBody: l.parentElement === document.body };
  });
  const file = join(out, `list-${w}.png`);
  await page.screenshot({ path: file });
  // near the bottom of the window it opens upward
  await page.evaluate(() => { const i = document.querySelector('.bpick input'); scrollBy(0, i.getBoundingClientRect().bottom - innerHeight + 60); });
  await page.waitForTimeout(150);
  const low = await page.evaluate(() => {
    const l = document.querySelector('.bpick-list'); if (!l) return null; const r = l.getBoundingClientRect();
    return { up: l.classList.contains('is-up'), top: Math.round(r.top), bottom: Math.round(r.bottom), vh: innerHeight };
  });
  const fileLow = join(out, `list-low-${w}.png`);
  await page.screenshot({ path: fileLow });
  report.push({ w, list: geo, file, low, fileLow, errors });
  await page.close();
}
await browser.close();
console.log(JSON.stringify(report, null, 1));
