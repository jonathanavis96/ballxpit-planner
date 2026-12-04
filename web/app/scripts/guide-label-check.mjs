// The aim guide's labels on the map ("cursor here", the stand, the angle) read as words: no letter-spacing or capitals
// from the HTML chip of the same class (.guide-tag). Runs the demo to its result, opens How to aim (and Before / after
// with the aim by hand), and checks each SVG label's computed style; --shot DIR keeps a screenshot of each.
//   node web/app/scripts/guide-label-check.mjs [BASE] [--shot DIR]
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const shotDir = args.includes('--shot') ? args[args.indexOf('--shot') + 1] : null;
if (shotDir) mkdirSync(shotDir, { recursive: true });
function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
const browser = await chromium.launch({ executablePath: chromePath() });
const page = await (await browser.newContext({ viewport: { width: 1440, height: 900 } })).newPage();
await page.goto(`${base}/#/start`);
await page.waitForSelector('.demo-cta button');
await page.click('.demo-cta button');
await page.waitForURL(/#\/town/, { timeout: 120000 });
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
await page.click('.demo-actions button');
await page.waitForSelector('.proposal-view', { timeout: 300000 });

const check = async (name) => {
  await page.waitForSelector('svg g.guide-tag text', { timeout: 30000 });
  const labels = await page.evaluate(() => [...document.querySelectorAll('svg g.guide-tag text')].map((t) => {
    const cs = getComputedStyle(t);
    return { text: t.textContent, letterSpacing: cs.letterSpacing, transform: cs.textTransform, width: +t.getBBox().width.toFixed(2) };
  }));
  if (shotDir) await page.screenshot({ path: join(shotDir, `guide-${name}.png`) });
  const bad = labels.filter((l) => !['normal', '0px'].includes(l.letterSpacing) || l.transform !== 'none');
  console.log(name, JSON.stringify(labels));
  return bad;
};
await page.click('[role=tab]:has-text("How to aim")');
let bad = await check('how-to-aim');
await page.click('[role=tab]:has-text("Before / after")');
await page.click('.aim-switch button:has-text("By hand")').catch(() => undefined);
if (await page.locator('svg g.guide-tag text').count()) bad = bad.concat(await check('before-after-hand'));
await browser.close();
if (bad.length) { console.log('FAIL: spread or capitalised labels', JSON.stringify(bad)); process.exit(1); }
console.log('OK: every guide label reads as written');
