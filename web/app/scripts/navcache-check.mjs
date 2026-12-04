// Going back from Apply to Optimise keeps the search's result (4 Dec): search, use the result (Apply), click the Optimise
// step, and the result is there at once, with nothing simulated again; then a reload of the same save shows it again.
//   node web/app/scripts/navcache-check.mjs [BASE_URL] [--save FILE] [--shots DIR]
// Prints how long the result took to show on return and how many engine calls the return made. Exits 1 when the
// result does not come back, takes over 1.5 s, or the return re-simulates a harvest or works out the move order again.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const save = resolve(flag('--save', join(root, 'data/raw/save/meta1.yankai')));
const shots = flag('--shots', null);
if (shots) mkdirSync(shots, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
const browser = await chromium.launch({ executablePath: chromePath() });
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
page.setDefaultTimeout(180_000);
const shot = async (n) => { if (shots) await page.screenshot({ path: join(shots, `${n}.png`) }); };
// a save read from the start page opens the Town; read on another sheet's address (a reload), it stays there
const load = async (toTown = true) => {
  await page.waitForSelector('.drop');
  await page.setInputFiles('input[type=file]', save);
  if (toTown) await page.waitForURL(/#\/town/, { timeout: 120_000 });
};
await page.goto(`${base}/#/start`);
await page.evaluate(() => localStorage.removeItem('foundLayout'));
await load();
await page.evaluate(() => { location.hash = '#/optimise'; });
await page.waitForSelector('.search-go');
// the shortest search: the slider's first stop (5 s)
await page.$eval('.opt-form input[type=range]', (el) => { el.value = '0'; el.dispatchEvent(new Event('input', { bubbles: true })); });
await page.click('.search-go');
await page.waitForSelector('.proposal-title h1');
// the replay and move order of the result, before leaving
await page.waitForSelector('.result-actions');
await page.waitForFunction(() => !document.querySelector('.proposal-view')?.textContent?.includes('Simulating both harvests'), null, { timeout: 120_000 });
await page.waitForFunction(() => !document.querySelector('.proposal-view')?.textContent?.includes('Working out the order'), null, { timeout: 120_000 });
const title = await page.textContent('.proposal-title h1');
await shot('1-result');
// count what the engine is asked from here on
await page.evaluate(() => {
  const e = globalThis.ballxpitEngine;
  globalThis.__calls = {};
  for (const k of ['harvestView', 'aimView', 'moveOrder', 'evaluate', 'search']) {
    const f = e[k].bind(e);
    e[k] = (...a) => { globalThis.__calls[k] = (globalThis.__calls[k] ?? 0) + 1; return f(...a); };
  }
});
// use it: to Apply (no helper: "Put it in my save file")
await page.click('.result-actions .row .btn:first-child');
await page.waitForURL(/#\/apply/);
await page.waitForTimeout(800);
await shot('2-apply');
// back with the Optimise step: only what the return itself asks for is counted (Apply works out its own steps and aim)
await page.evaluate(() => { globalThis.__calls = {}; });
const t0 = Date.now();
await page.evaluate(() => { location.hash = '#/optimise'; });
await page.waitForSelector('.proposal-title h1', { timeout: 10_000 }).catch(() => null);
const back = await page.$('.proposal-title h1');
const backMs = Date.now() - t0;
await page.waitForTimeout(1500);
const sim = await page.evaluate(() => document.querySelector('.proposal-view')?.textContent?.includes('Simulating both harvests') ?? false);
const calls = await page.evaluate(() => globalThis.__calls);
const inUse = !!(await page.$('.in-use'));
const titleBack = back ? await page.textContent('.proposal-title h1') : null;
await shot('3-back');
// Search again shows the form, with the way back
await page.click('.search-again');
await page.waitForSelector('.search-go');
const backBtn = !!(await page.$('.back-to-result'));
await shot('4-search-again');
await page.click('.back-to-result');
await page.waitForSelector('.proposal-title h1');
// a reload on the same save: the kept result comes back by itself
await page.reload();
const t1 = Date.now();
await load(false);
if (!page.url().includes('#/optimise')) await page.evaluate(() => { location.hash = '#/optimise'; });
const reloaded = await page.waitForSelector('.proposal-title h1', { timeout: 60_000 }).then(() => true).catch(() => false);
const reloadMs = Date.now() - t1;
await shot('5-reload');
await browser.close();
const ok = !!back && backMs < 1500 && !sim && !calls.harvestView && !calls.aimView && !calls.moveOrder && !calls.search && backBtn && reloaded;
console.log(JSON.stringify({ base, ok, title, titleBack, backMs, stillSimulating: sim, engineCallsOnReturn: calls, inUse, searchAgainHasWayBack: backBtn, reloaded, reloadMs }, null, 1));
process.exit(ok ? 0 : 1);
