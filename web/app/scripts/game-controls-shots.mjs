// Screenshots of the top bar's game controls (components/GameControls.tsx) in the demo, at 390 and 1440 px, into
// docs/web-ui/game-controls-*-{phone,desktop}.png: the bar and the helper prompt without a helper (Manual), and with the
// demo's simulated helper (Fully automated) the bar, the Harvest now question, the live steps and the result.
//   node scripts/game-controls-shots.mjs [baseURL]   (a dev server or web/app/dist served, default http://127.0.0.1:8795)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const out = join(resolve(here, '../../..'), 'docs/web-ui');
const base = process.argv.slice(2).find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8795';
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
  for (const mode of ['manual', 'auto']) {
    const ctx = await browser.newContext({ viewport, deviceScaleFactor: 1 });
    await ctx.addInitScript((m) => { localStorage.setItem('playMode', m); localStorage.removeItem('helperToken'); }, mode);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => { failed = true; console.error(`[${tag} ${mode}] page error:`, e.message); });
    await page.goto(`${base}/#/start`);
    await page.click('button.btn-demo');
    await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 90000 });
    await page.locator('.game-controls').waitFor();
    // the bar, and the bar with its panel open: from the top of the page to below the panel
    const snap = async (name) => {
      await page.evaluate(() => window.scrollTo(0, 0));
      await page.waitForTimeout(250);
      const box = await page.evaluate(() => {
        const r = (s) => document.querySelector(s)?.getBoundingClientRect();
        const m = r('.masthead'), p = r('.gc-panel');
        return Math.ceil(Math.max(m?.bottom ?? 0, p?.bottom ?? 0) + 8);
      });
      await page.screenshot({ path: join(out, `game-controls-${name}-${tag}.png`), clip: { x: 0, y: 0, width: viewport.width, height: Math.min(box, viewport.height) } });
      console.log('shot', `game-controls-${name}-${tag}.png`);
    };
    if (mode === 'manual') {
      await snap('bar-no-helper');
      await page.click('.game-controls .gc-primary');
      await page.locator('.gc-panel .gc-info').waitFor();
      await snap('prompt-no-helper');
    } else {
      await page.waitForFunction(() => document.querySelector('.gc-autobtn')?.getAttribute('aria-pressed') === 'true', null, { timeout: 30000 });
      await snap('bar-helper');
      await page.click('.game-controls .gc-primary');
      await page.waitForFunction(() => !document.querySelector('.gc-panel .confirm .btn-primary')?.hasAttribute('disabled'), null, { timeout: 60000 });
      await snap('confirm');
      await page.click('.gc-panel .confirm .btn-primary');
      await page.waitForFunction(() => document.querySelectorAll('.gc-panel .job-steps li.is-ok').length >= 5, null, { timeout: 30000 });
      await snap('running');
      await page.waitForFunction(() => /done/.test(document.querySelector('.gc-panel .hn-job h3')?.textContent ?? ''), null, { timeout: 60000 });
      await snap('done');
    }
    await ctx.close();
  }
}
await browser.close();
if (failed) process.exit(1);
