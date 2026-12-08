// The README's pictures, from the site's demo town (the planner's own art, no save, no game art):
//   node web/app/scripts/readme-media.mjs [BASE] [--out DIR] [--seconds 10]
// Try the demo -> the walk-through's search -> the result: the harvest replay with its rolling counter recorded as
// video (DIR/replay/replay.webm, the replay's place in it in DIR/replay/clip.json), then screenshots of the result, Buy next,
// Characters and the Apply sheet. scripts/readme-gif.sh turns the video into docs/assets/replay.gif.
// (result.png is no longer in the README; the viewport is 1200 px high so the whole replay fits the video.)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const arg = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const out = resolve(arg('--out', 'readme-media'));
mkdirSync(join(out, 'replay'), { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  if (!existsSync(cache)) return undefined;
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const VIEW = { width: 1440, height: 1200 };
const ctx = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 1, recordVideo: { dir: join(out, 'video'), size: VIEW } });
const page = await ctx.newPage();
const tPage = Date.now(); // the video starts with the page
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
const shot = (name, opts = {}) => page.screenshot({ path: join(out, `${name}.png`), ...opts });
const nav = (name) => page.locator('header, nav').getByText(name, { exact: true }).first().click();

await page.goto(`${base}/#/start`);
await page.waitForSelector('.demo-cta button');
await page.click('.demo-cta button');
await page.waitForURL(/#\/town/, { timeout: 120000 });
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
await page.click('.demo-actions button'); // the walk-through starts the search
await page.waitForSelector('.proposal-view', { timeout: 300000 });
await page.waitForSelector('.tally', { timeout: 300000 });

// the replay: recorded as video (the page's own frame rate), cut and cropped by scripts/readme-gif.sh
// the top bar and the guide stay put while the page scrolls: let them scroll away so they do not cover the stage
const unstuck = await page.evaluate(() => {
  const els = [...document.querySelectorAll('body *')].filter((e) => ['sticky', 'fixed'].includes(getComputedStyle(e).position));
  for (const e of els) e.dataset.wasPos = e.style.position, e.style.position = 'static';
  return els.length;
});
await page.evaluate(() => document.querySelector('.proposal-view .replay')?.scrollIntoView({ block: 'start' }));
// the counter grows a line when the replay ends: let the first replay finish and hold that height, so nothing jumps
await page.waitForSelector('.tally.is-done', { timeout: 180000 });
await page.evaluate(() => {
  const t = document.querySelector('.proposal-view .tally');
  t.style.minHeight = `${t.getBoundingClientRect().height}px`;
});
await page.waitForTimeout(800);
// the counter and both maps with their counters; not the transport bar under them
const crop = await page.evaluate(() => {
  const r = document.querySelector('.proposal-view .replay').getBoundingClientRect();
  const top = document.querySelector('.proposal-view .tally').getBoundingClientRect().top;
  const bottom = document.querySelector('.proposal-view .replay-stage').getBoundingClientRect().bottom;
  return { x: Math.round(r.left), y: Math.round(top), w: Math.round(r.width), h: Math.round(bottom - top) };
});
await page.getByRole('button', { name: 'Replay from the start' }).first().click();
const start = (Date.now() - tPage) / 1000;
await page.waitForFunction(() => !document.querySelector('.tally.is-done'), null, { timeout: 5000 })
  .catch(() => errors.push('the replay did not restart: the clip would be a still frame'));
await page.waitForSelector('.tally.is-done', { timeout: 180000 });
const doneAt = (Date.now() - tPage) / 1000;
await page.waitForTimeout(2500);
const clip = { start, doneAt, end: (Date.now() - tPage) / 1000, crop, viewport: VIEW };
writeFileSync(join(out, 'replay', 'clip.json'), JSON.stringify(clip));
await page.waitForTimeout(500);
await page.evaluate(() => {
  for (const e of document.querySelectorAll('[data-was-pos]')) e.style.position = e.dataset.wasPos, delete e.dataset.wasPos;
  window.scrollTo(0, 0);
});
await shot('result');

await nav('Buy next');
await page.waitForTimeout(4000);
await shot('buy-next');
await nav('Characters');
await page.waitForTimeout(2500);
await shot('characters');
await nav('Apply');
await page.waitForTimeout(1500);
const use = page.getByRole('button', { name: /use the layout the search found/i });
if (await use.isVisible().catch(() => false)) { await use.click(); await page.waitForTimeout(2500); }
await shot('apply');

const video = page.video();
await ctx.close();
await video.saveAs(join(out, 'replay', 'replay.webm'));
await video.delete(); // Playwright's own copy of the whole session
console.log(JSON.stringify({ unstuck, clip, errors }, null, 1));
await browser.close();
process.exit(errors.length ? 1 : 0);
