// The README's pictures, from the site's demo town (the planner's own art, no save, no game art):
//   node web/app/scripts/readme-media.mjs [BASE] [--out DIR] [--seconds 10]
// Try the demo -> the walk-through's search -> the result: the harvest replay with its rolling counter recorded as
// frames (DIR/replay/NNNN.png, timings in DIR/replay/frames.json), then screenshots of the result, Buy next,
// Characters and the Apply sheet. scripts/readme-gif.sh turns the frames into docs/assets/replay.gif.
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
const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 1 });
const page = await ctx.newPage();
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

// the replay: the stage (counter + both maps), one frame as fast as the page gives them
const stage = page.locator('.proposal-view .stage').first();
// the top bar and the guide stay put while the page scrolls: let them scroll away so they do not cover the stage
const unstuck = await page.evaluate(() => {
  const els = [...document.querySelectorAll('body *')].filter((e) => ['sticky', 'fixed'].includes(getComputedStyle(e).position));
  for (const e of els) e.dataset.wasPos = e.style.position, e.style.position = 'static';
  return els.length;
});
await stage.scrollIntoViewIfNeeded();
const frames = [];
const t0 = Date.now();
for (let i = 0; ; i++) {
  const t = Date.now() - t0;
  await stage.screenshot({ path: join(out, 'replay', `${String(i).padStart(4, '0')}.png`) });
  frames.push(t);
  const done = await page.evaluate(() => !!document.querySelector('.tally.is-done'));
  if (done && frames.doneAt === undefined) frames.doneAt = i;
  if (frames.doneAt !== undefined && i - frames.doneAt > 12) break;
  if (t > 120000) break;
}
writeFileSync(join(out, 'replay', 'frames.json'), JSON.stringify({ ms: frames, doneAt: frames.doneAt }));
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

console.log(JSON.stringify({ unstuck, frames: frames.length, seconds: frames.at(-1) / 1000, doneAt: frames.doneAt, errors }, null, 1));
await browser.close();
process.exit(errors.length ? 1 : 0);
