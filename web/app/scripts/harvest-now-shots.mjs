// Screenshots of Harvest now (Apply, Fully automated) in the demo: idle, running and done, at 390 and 1440 px, into
// docs/web-ui/harvest-now-{idle,running,done}-{phone,desktop}.png. The demo's simulated helper plays the job.
//   node scripts/harvest-now-shots.mjs [baseURL]   (serve web/app/dist, e.g. python3 -m http.server 8793 --bind 127.0.0.1)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const out = join(resolve(here, '../../..'), 'docs/web-ui');
const base = process.argv.slice(2).find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) {
    const p = join(cache, d, sub);
    if (existsSync(p)) return p;
  }
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const sizes = [['phone', { width: 390, height: 844 }], ['desktop', { width: 1440, height: 900 }]];
let failed = false;
for (const [tag, viewport] of sizes) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: 1 });
  await ctx.addInitScript(() => { localStorage.setItem('playMode', 'auto'); localStorage.removeItem('helperToken'); });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => { failed = true; console.error(`[${tag}] page error:`, e.message); });
  const t0 = Date.now();
  await page.goto(`${base}/#/start`);
  await page.click('button.btn-demo');
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
  console.log(`[${tag}] demo town loaded in ${((Date.now() - t0) / 1000).toFixed(1)} s`);
  await page.evaluate(() => { location.hash = '#/apply'; });
  const btn = page.locator('.harvest-now .hn-act button');
  await btn.waitFor();
  await page.waitForFunction(() => !document.querySelector('.harvest-now .hn-act button')?.hasAttribute('disabled'), null, { timeout: 60000 });
  const sec = page.locator('.harvest-now');
  const snap = async (name) => {
    await sec.scrollIntoViewIfNeeded();
    await page.waitForTimeout(200);
    await sec.screenshot({ path: join(out, `harvest-now-${name}-${tag}.png`) });
    console.log('shot', `harvest-now-${name}-${tag}.png`);
  };
  await snap('idle');
  await btn.click();
  await page.click('.harvest-now .confirm button.btn-primary');
  // a few steps in: the live list with step times and the running clock
  await page.waitForFunction(() => document.querySelectorAll('.harvest-now .job-steps li.is-ok').length >= 5, null, { timeout: 30000 });
  await snap('running');
  const t1 = Date.now();
  await page.waitForFunction(() => /done/.test(document.querySelector('.harvest-now .hn-job h3')?.textContent ?? ''), null, { timeout: 60000 });
  console.log(`[${tag}] simulated harvest finished ${((Date.now() - t1) / 1000).toFixed(1)} s after the running shot`);
  await snap('done');
  await ctx.close();
}
await browser.close();
if (failed) process.exit(1);
