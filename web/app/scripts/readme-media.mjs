// The README's pictures, from the site's demo town (the planner's own art, no save, no game art):
//   node web/app/scripts/readme-media.mjs [BASE] [--out DIR] [--seconds 10]
// Try the demo -> the walk-through's search -> screenshots of the result, Buy next, Characters and the Apply sheet.
// (result.png is no longer in the README.) The hero GIF comes from readme-wedge.mjs and scripts/readme-gif.sh.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const arg = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const out = resolve(arg('--out', 'readme-media'));
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  if (!existsSync(cache)) return undefined;
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const VIEW = { width: 1440, height: 1200 };
const ctx = await browser.newContext({ viewport: VIEW, deviceScaleFactor: 1 });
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
await page.waitForSelector('.tally.is-done', { timeout: 300000 }); // the replay has played to its end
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

console.log(JSON.stringify({ errors }, null, 1));
await browser.close();
process.exit(errors.length ? 1 : 0);
