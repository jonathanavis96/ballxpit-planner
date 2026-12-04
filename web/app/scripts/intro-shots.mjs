// Screenshots of the opening animation and the CRT switch, against a built app on a static server:
//   python3 -m http.server 8793 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/intro-shots.mjs http://127.0.0.1:8793 [OUT_DIR=docs/site-intro]
// Each width (390, 1440): the three intro scenes, the CRT look on, the CRT setting kept after a reload, and the
// reduced-motion start (no playing, the still before/after frame). Fails on any console error or page error.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const out = resolve(root, args.find((a) => !a.startsWith('http')) ?? 'docs/site-intro');
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const errors = [];
const report = {};
for (const width of [390, 1440]) {
  const r = (report[width] = {});
  const ctx = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 }, deviceScaleFactor: width < 600 ? 2 : 1 });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => errors.push(`${width}: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(`${width} console: ${m.text()}`); });
  await page.goto(`${base}/#/start`);
  await page.waitForSelector('.intro .intro-board canvas');
  r.crtDefault = await page.evaluate(() => document.documentElement.classList.contains('crt'));
  const fig = page.locator('.intro');
  const step = async () => (await page.textContent('.intro-step'))?.trim();
  // the three scenes, caught as the loop plays
  for (const [name, want] of [['before', 'Before'], ['moving', 'Moving'], ['after', 'After']]) {
    await page.waitForFunction((w) => document.querySelector('.intro-step')?.textContent?.trim() === w, want, { timeout: 30000 });
    await page.waitForTimeout(name === 'moving' ? 1800 : 2600);
    r[name] = { step: await step(), caption: (await page.textContent('.intro-cap b'))?.trim(), counts: (await page.textContent('.intro-foot'))?.trim() };
    await fig.screenshot({ path: join(out, `intro-${name}-${width}.png`) });
  }
  await page.waitForFunction(() => document.querySelector('.intro-cap b')?.textContent?.startsWith('Before and after'), null, { timeout: 30000 });
  r.compare = (await page.textContent('.intro-foot'))?.trim();
  await fig.screenshot({ path: join(out, `intro-compare-${width}.png`) });
  await page.screenshot({ path: join(out, `start-${width}.png`) });
  r.scrollWidth = await page.evaluate(() => document.documentElement.scrollWidth);
  // what sticks out past the viewport, if anything (the intro and the CRT switch must not)
  r.wide = await page.evaluate(() => [...document.querySelectorAll('body *')].filter((e) => e.getBoundingClientRect().right > innerWidth + 1)
    .map((e) => `${e.tagName.toLowerCase()}.${[...e.classList].join('.')}`).slice(0, 6));
  // pause
  await page.click('.intro-btn');
  const t1 = await page.textContent('.intro-foot');
  await page.waitForTimeout(700);
  r.pauseHolds = t1 === (await page.textContent('.intro-foot'));
  // the CRT switch: on, kept after a reload
  await page.click('.crt-toggle');
  r.crtOn = await page.evaluate(() => [document.documentElement.classList.contains('crt'), localStorage.getItem('crt')]);
  await page.screenshot({ path: join(out, `crt-on-${width}.png`) });
  await page.reload();
  await page.waitForSelector('.intro .intro-board canvas');
  r.crtAfterReload = await page.evaluate(() => document.documentElement.classList.contains('crt'));
  r.crtPressed = await page.getAttribute('.crt-toggle', 'aria-pressed');
  r.toggleBox = await page.locator('.crt-toggle').boundingBox();
  await page.click('.crt-toggle');
  r.crtOffAgain = await page.evaluate(() => [document.documentElement.classList.contains('crt'), localStorage.getItem('crt')]);
  await ctx.close();

  // reduced motion: nothing plays, the still before/after frame, and no flicker on the CRT look
  const rctx = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 }, reducedMotion: 'reduce' });
  await rctx.addInitScript(() => localStorage.setItem('crt', 'on'));
  const rp = await rctx.newPage();
  rp.on('pageerror', (e) => errors.push(`${width} reduced: ${e.message}`));
  rp.on('console', (m) => { if (m.type() === 'error') errors.push(`${width} reduced console: ${m.text()}`); });
  await rp.goto(`${base}/#/start`);
  await rp.waitForSelector('.intro .intro-board canvas');
  const a = await rp.textContent('.intro-foot');
  await rp.waitForTimeout(1200);
  r.reduced = {
    still: a === (await rp.textContent('.intro-foot')),
    step: (await rp.textContent('.intro-step'))?.trim(),
    button: await rp.getAttribute('.intro-btn', 'aria-label'),
    flicker: await rp.evaluate(() => getComputedStyle(document.body, '::before').animationName),
  };
  await rp.screenshot({ path: join(out, `reduced-motion-crt-${width}.png`) });
  await rctx.close();
}
await browser.close();
console.log(JSON.stringify({ report, errors }, null, 1));
if (errors.length) process.exit(1);
