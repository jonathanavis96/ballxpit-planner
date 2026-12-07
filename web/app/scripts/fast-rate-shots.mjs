// The Fast harvest switch in the search panel and the rate a search scores at (trapdrop, 7 Dec), in the demo with its
// simulated helper and a fixed frame time (?helper=demo&fixedframe), at 1440 and 390 wide:
//   node web/app/scripts/fast-rate-shots.mjs [BASE_URL] [--out DIR]   (a dev server, default http://127.0.0.1:8796)
// 1. the search panel, Fast harvest off: "scores every layout at 172 Hz ..."; 2. switched on: "25 Hz ..."; 3. a 5 s search
// at 25 Hz, then the switch off again: the result says it was scored at the other rate. Exit 1 when a step does not show.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8796';
const out = resolve(args.includes('--out') ? args[args.indexOf('--out') + 1] : 'fast-rate-shots');
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
let failed = false;
const check = (ok, what) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`); if (!ok) failed = true; };
for (const [tag, viewport] of [['desktop', { width: 1440, height: 1000 }], ['phone', { width: 390, height: 844 }]]) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: 1 });
  await ctx.addInitScript(() => { localStorage.setItem('playMode', 'auto'); localStorage.removeItem('helperToken'); });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => { failed = true; console.error(`[${tag}] page error:`, e.message); });
  await page.goto(`${base}/?helper=demo&fixedframe#/start`);
  await page.click('button.btn-demo');
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 90000 });
  await page.goto(`${base}/?helper=demo&fixedframe#/optimise`);
  const panel = page.locator('section[aria-labelledby="opt-h"]');
  await panel.waitFor({ timeout: 60000 });
  const line = panel.locator('.search-rate-line');
  await line.waitFor({ timeout: 30000 });
  check(/172 Hz/.test(await line.textContent()), `[${tag}] Fast off: ${await line.textContent()}`);
  await panel.screenshot({ path: join(out, `search-panel-fast-off-${tag}.png`) });
  await panel.locator('button[role=switch][aria-labelledby="fast-h"]').click();
  await page.waitForFunction(() => /25 Hz/.test(document.querySelector('.search-rate-line')?.textContent ?? ''), null, { timeout: 10000 });
  check(true, `[${tag}] Fast on: ${await line.textContent()}`);
  await panel.screenshot({ path: join(out, `search-panel-fast-on-${tag}.png`) });
  if (tag !== 'desktop') { await ctx.close(); continue; }
  // a short search at 25 Hz, then the switch off: the result is marked
  const slider = panel.locator('input[type=range]');
  await slider.focus();
  await page.keyboard.press('Home');
  await panel.locator('button.search-go').click();
  await page.locator('.proposal-view').waitFor({ timeout: 120000 });
  check(!(await page.locator('.rate-stale').count()), `[${tag}] no mark while the rate is the same`);
  // the switch lives in the search panel and on Apply: Apply's switches it back off
  await page.goto(`${base}/?helper=demo&fixedframe#/apply`);
  const sw = page.locator('button[role=switch][aria-labelledby="fast-h"]');
  await sw.waitFor({ timeout: 30000 });
  await sw.click();
  await page.waitForFunction(() => document.querySelector('button[role=switch][aria-labelledby="fast-h"]')?.getAttribute('aria-checked') === 'false');
  await page.goto(`${base}/?helper=demo&fixedframe#/optimise`);
  const mark = page.locator('.rate-stale');
  await mark.waitFor({ timeout: 30000 }).catch(() => undefined);
  const txt = (await mark.count()) ? await mark.textContent() : '';
  check(/scored at 25 Hz \(Fast harvest\)/.test(txt) && /now run at 172 Hz/.test(txt), `[${tag}] marked after the switch: ${txt.trim()}`);
  await page.locator('.proposal-head').screenshot({ path: join(out, `result-scored-other-rate-${tag}.png`) });
  await ctx.close();
}
await browser.close();
console.log(`pictures in ${out}`);
process.exit(failed ? 1 : 0);
