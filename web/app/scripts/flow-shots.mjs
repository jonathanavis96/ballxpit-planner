// The two first-time paths, one screenshot per step, at 390, 1440 and 1920 px wide.
//   node scripts/flow-shots.mjs BASE_URL OUT_DIR [--widths 390,1440,1920] [--save FILE] [--only manual|auto]
// manual: open a save, search, read the proposal, follow the aim, apply. auto: the same with the simulated helper
// (?helper=demo: nothing is written and no game is touched).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const [base, out, ...rest] = process.argv.slice(2);
const opt = (k, d) => (rest.includes(k) ? rest[rest.indexOf(k) + 1] : d);
const widths = opt('--widths', '390,1440,1920').split(',').map(Number);
const save = opt('--save', resolve(here, '../src/data/demo-town.yankai'));
const only = opt('--only', null);
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .flatMap((d) => [join(cache, d, 'chrome-linux64/chrome'), join(cache, d, 'chrome-linux/chrome')]).find(existsSync);
const browser = await chromium.launch({ executablePath: exe });
for (const mode of ['manual', 'auto']) {
  if (only && only !== mode) continue;
  for (const width of widths) {
    const ctx = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 900 }, reducedMotion: 'reduce' });
    const page = await ctx.newPage();
    const tag = `${mode}-${width}`;
    let n = 0;
    page.on('pageerror', (e) => console.error(`[${tag}] page error:`, e.message));
    page.on('console', (m) => { if (m.type() === 'error') console.error(`[${tag}] console:`, m.text()); });
    const shot = async (name) => { await page.waitForTimeout(500); await page.screenshot({ path: join(out, `${tag}-${n++}-${name}.png`) }); await page.screenshot({ path: join(out, `${tag}-${n - 1}-${name}-full.png`), fullPage: true }); };
    const step = async (name, f) => { try { await f(); } catch (e) { console.error(`[${tag}] ${name}: ${e.message.split('\n')[0]}`); } };
    await step('start', async () => {
      await page.goto(`${base}/${mode === 'auto' ? '?helper=demo' : ''}#/start`);
      await page.waitForTimeout(2500);
      await shot('start');
      await page.setInputFiles('input[type=file]', save);
      await page.waitForFunction(() => location.hash === '#/town', null, { timeout: 40000 });
      await page.waitForTimeout(5000);
      if (mode === 'auto') await page.evaluate(() => { localStorage.setItem('playMode', 'auto'); localStorage.setItem('aimMode', 'scripted'); });
      await shot('town');
    });
    await step('optimise', async () => {
      await page.evaluate(() => { location.hash = '#/optimise'; });
      await page.waitForSelector('.search-go');
      await page.$eval('.opt-form input[type=range]', (el) => { el.value = '10'; el.dispatchEvent(new Event('input', { bubbles: true })); });
      await shot('search');
      await page.click('.search-go');
      await page.waitForSelector('.proposal-title h1', { timeout: 180000 });
      await page.waitForTimeout(6000);
      await page.evaluate(() => scrollTo(0, 0));
      await shot('result');
    });
    for (const [id, re] of [['steps', /Step by step/], ['aim', /How to aim/], ['replay', /replay/i]]) {
      await step(id, async () => { await page.getByRole('tab', { name: re }).first().click({ timeout: 8000 }); await page.waitForTimeout(id === 'replay' ? 5000 : 1500); await shot(id); });
    }
    await step('accept', async () => {
      const b = page.locator('.proposal-head .btn-primary').first();
      await b.click({ timeout: 8000 });
      await page.waitForTimeout(4000);
      await shot('after-primary');
    });
    for (const r of ['town', 'harvest', 'apply']) await step(r, async () => { await page.evaluate((x) => { location.hash = `#/${x}`; }, r); await page.waitForTimeout(6000); await shot(`sheet-${r}`); });
    await ctx.close();
    console.log('done', tag);
  }
}
await browser.close();
