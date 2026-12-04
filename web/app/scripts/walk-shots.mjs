// A first-timer's walk through every page and main button, with and without the simulated helper, one screenshot per
// step, and every console error printed.
//   node scripts/walk-shots.mjs BASE_URL OUT_DIR [--widths 390,1440] [--only manual|auto] [--search-s 10]
// manual: no helper. auto: ?helper=demo (the simulated helper: nothing is written and no game is touched).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const [base, out, ...rest] = process.argv.slice(2);
const opt = (k, d) => (rest.includes(k) ? rest[rest.indexOf(k) + 1] : d);
const widths = opt('--widths', '390,1440').split(',').map(Number);
const save = opt('--save', resolve(here, '../src/data/demo-town.yankai'));
const only = opt('--only', null);
const searchS = opt('--search-s', '10');
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .flatMap((d) => [join(cache, d, 'chrome-linux64/chrome'), join(cache, d, 'chrome-linux/chrome')]).find(existsSync);
const browser = await chromium.launch({ executablePath: exe });
let errors = 0;
for (const mode of ['manual', 'auto']) {
  if (only && only !== mode) continue;
  for (const width of widths) {
    const ctx = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 }, reducedMotion: 'reduce' });
    const page = await ctx.newPage();
    const tag = `${mode}-${width}`;
    let n = 0;
    page.on('pageerror', (e) => { errors++; console.error(`[${tag}] page error:`, e.message); });
    page.on('console', (m) => { if (m.type() === 'error') { errors++; console.error(`[${tag}] console:`, m.text()); } });
    const shot = async (name, full = false) => {
      await page.waitForTimeout(400);
      await page.screenshot({ path: join(out, `${tag}-${String(n++).padStart(2, '0')}-${name}.png`), fullPage: full });
    };
    const step = async (name, f) => { try { await f(); } catch (e) { console.error(`[${tag}] ${name}: ${e.message.split('\n')[0]}`); } };
    const hash = async (r, wait = 3000) => { await page.evaluate((x) => { location.hash = `#/${x}`; }, r); await page.waitForTimeout(wait); };
    const clickText = async (re, name) => {
      const b = page.getByRole('button', { name: re }).first();
      await b.click({ timeout: 5000 });
      await shot(name);
      await page.keyboard.press('Escape');
      await page.waitForTimeout(300);
    };

    await step('start', async () => {
      await page.goto(`${base}/${mode === 'auto' ? '?helper=demo' : ''}#/start`);
      await page.waitForTimeout(2500);
      await shot('start');
      await shot('start-full', true);
    });
    await step('harvest-now', () => clickText(/^Harvest now/i, 'harvest-now-popup'));
    await step('new-layout', () => clickText(/New layout/i, 'new-layout-popup'));
    await step('auto-harvest', async () => {
      const s = page.getByRole('switch').first();
      await s.click({ timeout: 4000 });
      await shot('auto-harvest-popup');
      await page.keyboard.press('Escape');
    });
    await step('crt', async () => { await page.getByRole('button', { name: /CRT/i }).first().click({ timeout: 4000 }); await shot('crt-on'); await page.getByRole('button', { name: /CRT/i }).first().click(); });
    await step('load', async () => {
      await page.setInputFiles('input[type=file]', save);
      await page.waitForFunction(() => location.hash === '#/town', null, { timeout: 40000 });
      await page.waitForTimeout(5000);
      if (mode === 'auto') await page.evaluate(() => { localStorage.setItem('playMode', 'auto'); localStorage.setItem('aimMode', 'scripted'); });
      await shot('town');
      await shot('town-full', true);
    });
    await step('town-3d', async () => { await page.getByRole('tab', { name: /3D/ }).first().click({ timeout: 4000 }); await page.waitForTimeout(2500); await shot('town-3d'); await page.getByRole('tab', { name: /Map/ }).first().click(); });
    await step('optimise', async () => {
      await hash('optimise');
      await page.waitForSelector('.search-go');
      await shot('optimise', true);
      await page.$eval('.opt-form input[type=range]', (el, v) => { el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); }, searchS);
      await page.click('.search-go');
      await page.waitForTimeout(4000);
      await shot('searching');
      await page.waitForSelector('.proposal-title h1', { timeout: 180000 });
      await page.waitForTimeout(5000);
      await page.evaluate(() => scrollTo(0, 0));
      await shot('result');
      await shot('result-full', true);
    });
    for (const [id, re] of [['replay', /replay/i], ['before-after', /Before/], ['steps', /Step by step/], ['aim', /How to aim/]]) {
      await step(id, async () => { await page.getByRole('tab', { name: re }).first().click({ timeout: 6000 }); await page.waitForTimeout(id === 'replay' ? 4000 : 1500); await shot(`result-${id}`); });
    }
    await step('accept', async () => {
      const b = page.locator('.proposal-head .btn-primary, .result-actions .btn-primary').first();
      await shot('before-primary');
      await b.click({ timeout: 6000 });
      await page.waitForTimeout(5000);
      await shot('after-primary');
      await shot('after-primary-full', true);
    });
    for (const r of ['apply', 'upgrades', 'characters', 'harvest', 'town']) {
      await step(r, async () => { await hash(r, r === 'upgrades' ? 20000 : 4000); await shot(`sheet-${r}`); await shot(`sheet-${r}-full`, true); });
    }
    await ctx.close();
    console.log('done', tag);
  }
}
await browser.close();
console.log(`console/page errors: ${errors}`);
