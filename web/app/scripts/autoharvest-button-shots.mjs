// Screenshots of the top bar's Auto-harvest button (components/GameControls.tsx) in the demo, with its simulated helper:
// off, its hover card, on, and the slide between them (two frames, the transition held at 70 and 140 ms), at 1440,
// 1024 and 390 px. Also checks the button is as tall as Harvest now and that Reload save is gone from the bar.
//   node scripts/autoharvest-button-shots.mjs [baseURL] [outDir]   (default http://127.0.0.1:8795, docs/web-ui)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8795';
const out = args.find((a) => !a.startsWith('http')) ?? join(resolve(here, '../../..'), 'docs/web-ui');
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
let failed = false;
const fail = (m) => { failed = true; console.error('FAIL', m); };
for (const width of [1440, 1024, 390]) {
  const ctx = await browser.newContext({ viewport: { width, height: 900 }, deviceScaleFactor: 2 });
  await ctx.addInitScript(() => { localStorage.setItem('playMode', 'auto'); localStorage.removeItem('helperToken'); localStorage.setItem('introSeen', '1'); });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => fail(`[${width}] page error: ${e.message}`));
  await page.goto(`${base}/#/start`);
  await page.click('button.btn-demo');
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 90000 });
  const btn = page.locator('.gc-autobtn');
  await btn.waitFor();
  await page.evaluate(() => window.scrollTo(0, 0));
  if (await page.locator('.reload-save').count()) fail(`[${width}] Reload save is still in the top bar`);
  if (await page.locator('.gc-switch, .gc-auto-line').count()) fail(`[${width}] the old switch or its line is still there`);
  const hb = await page.locator('.gc-harvest').boundingBox(), ab = await btn.boundingBox();
  if (Math.abs(hb.height - ab.height) > 0.5) fail(`[${width}] Auto-harvest ${ab.height}px tall, Harvest now ${hb.height}px`);
  const bar = async (name) => {
    await page.mouse.move(5, 880);
    await page.waitForTimeout(350);
    const m = await page.locator('.masthead').boundingBox();
    await page.screenshot({ path: join(out, `autoharvest-${name}-${width}.png`), clip: { x: 0, y: 0, width, height: Math.ceil(m.y + m.height + 4) } });
  };
  const toggle = async (want) => {
    await btn.click();
    const yes = page.locator('.gc-panel .confirm .btn-primary');
    await page.waitForFunction((w) => document.querySelector('.gc-panel .confirm .btn-primary')?.textContent?.includes(w ? 'on' : 'off'), want, { timeout: 20000 });
    await yes.click();
    await page.waitForFunction((w) => document.querySelector('.gc-autobtn')?.getAttribute('aria-pressed') === String(w), want, { timeout: 20000 });
  };
  // the demo helper starts with it on: off first
  await page.waitForFunction(() => document.querySelector('.gc-autobtn')?.hasAttribute('aria-pressed'), null, { timeout: 20000 });
  if ((await btn.getAttribute('aria-pressed')) === 'true') await toggle(false);
  await bar('off');
  await btn.hover();
  await page.locator('.gc-auto-tip').waitFor({ state: 'visible' }).catch(() => { if (width !== 390) fail(`[${width}] no hover card`); });
  const tip = await page.locator('.gc-auto-tip').boundingBox().catch(() => null);
  const m = await page.locator('.masthead').boundingBox();
  await page.screenshot({ path: join(out, `autoharvest-hover-${width}.png`), clip: { x: 0, y: 0, width, height: Math.ceil(Math.max(m.y + m.height, tip ? tip.y + tip.height : 0) + 8) } });
  // on, with the slide held at two moments
  await btn.click();
  await page.waitForFunction(() => document.querySelector('.gc-panel .confirm .btn-primary')?.textContent?.includes('on'), null, { timeout: 20000 });
  await page.evaluate(() => {
    // hold every transition the button starts, so the frames do not depend on the screenshot's timing
    const b = document.querySelector('.gc-autobtn');
    const hold = () => { for (const a of b.getAnimations({ subtree: true })) a.pause(); };
    new MutationObserver(() => requestAnimationFrame(hold)).observe(b, { attributes: true, attributeFilter: ['aria-pressed'] });
  });
  await page.click('.gc-panel .confirm .btn-primary');
  await page.waitForFunction(() => document.querySelector('.gc-autobtn')?.getAttribute('aria-pressed') === 'true');
  await page.waitForTimeout(100);
  const n = await page.evaluate(() => document.querySelector('.gc-autobtn').getAnimations({ subtree: true }).length);
  if (!n) fail(`[${width}] no slide transition ran`);
  for (const t of [70, 140]) {
    await page.evaluate((ms) => { for (const a of document.querySelector('.gc-autobtn').getAnimations({ subtree: true })) a.currentTime = ms; }, t);
    await page.mouse.move(5, 880);
    await btn.screenshot({ path: join(out, `autoharvest-slide-${t}ms-${width}.png`) });
  }
  await page.evaluate(() => { for (const a of document.querySelector('.gc-autobtn').getAnimations({ subtree: true })) a.finish(); });
  await bar('on');
  await btn.screenshot({ path: join(out, `autoharvest-button-on-${width}.png`) });
  console.log(`${width}: ok, ${n} transitions`);
  await ctx.close();
}
await browser.close();
if (failed) process.exit(1);
