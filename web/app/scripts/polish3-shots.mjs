// Polish 3 check on a running site: Town fits without scrolling (three sizes), the Optimise building picker (3 icons, the
// list on a click), and Buy next: every order step's picture and in-game steps, the land plot outlined in red.
//   node scripts/polish3-shots.mjs BASE_URL OUT_DIR
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const [base, out] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .flatMap((d) => [join(cache, d, 'chrome-linux64/chrome'), join(cache, d, 'chrome-linux/chrome')]).find(existsSync);
const browser = await chromium.launch({ executablePath: exe });
const notes = [];
const note = (k, v) => { notes.push(`${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`); console.log(k, v); };
let errors = 0;
for (const [w, h] of [[1440, 900], [1920, 1080], [1280, 800]]) {
  const tag = `${w}x${h}`;
  const ctx = await browser.newContext({ viewport: { width: w, height: h } });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => { errors++; console.error('page error:', e.message); });
  page.on('console', (m) => { if (m.type() === 'error') { errors++; console.error('console:', m.text()); } });
  const shot = (name, full = false) => page.screenshot({ path: join(out, `${tag}-${name}.png`), fullPage: full });
  try {
    await page.goto(`${base}/?helper=demo#/start`);
    await page.waitForTimeout(2000);
    await page.setInputFiles('input[type=file]', resolve(here, '../src/data/demo-town.yankai'));
    await page.waitForFunction(() => location.hash === '#/town', null, { timeout: 40000 });
    await page.waitForTimeout(5000);
    await shot('town');
    note(`${tag} town scrolls (px)`, await page.evaluate(() => document.scrollingElement.scrollHeight - innerHeight));
    note(`${tag} town legend bottom vs viewport`, await page.evaluate(() => { const l = document.querySelector('.legend, .stage-foot'); return l ? [Math.round(l.getBoundingClientRect().bottom), innerHeight] : 'no legend'; }));
    await page.evaluate(() => { location.hash = '#/optimise'; });
    await page.waitForTimeout(2500);
    await shot('optimise');
    note(`${tag} optimise scrolls (px)`, await page.evaluate(() => document.scrollingElement.scrollHeight - innerHeight));
    note(`${tag} picker quick buttons`, await page.$$eval('.bpick-quick button', (b) => b.length));
    const inp = page.locator('.bpick input');
    if (await inp.count()) { await inp.click(); await page.waitForTimeout(400); await shot('picker-open'); note(`${tag} picker list items`, await page.$$eval('.bpick-list [role=option]', (o) => o.length)); await page.keyboard.press('Escape'); }
    note(`${tag} picker field text`, await page.evaluate(() => document.querySelector('.bpick')?.closest('.field')?.innerText.replace(/\s+/g, ' ').slice(0, 300) ?? 'none'));
    if (w === 1440) {
      await page.evaluate(() => { location.hash = '#/upgrades'; });
      await page.waitForSelector('.buy-order', { timeout: 120000 });
      await page.waitForTimeout(3000);
      for (let i = 0; i < 8; i++) {
        const o = page.locator('.buy-order');
        await o.scrollIntoViewIfNeeded();
        await o.screenshot({ path: join(out, `${tag}-order-${i + 1}.png`) });
        note(`order step ${i + 1}`, (await o.innerText()).replace(/\s+/g, ' ').slice(0, 400));
        note(`order step ${i + 1} land outline`, await o.locator('.bm-land').count());
        const next = o.locator('.guide-next');
        if (await next.isDisabled()) break;
        await next.click(); await page.waitForTimeout(300);
      }
      const land = page.locator('.buy-rank li', { hasText: /Buy land/ }).first();
      if (await land.count()) {
        await land.locator('button').first().click(); await page.waitForTimeout(800);
        await land.screenshot({ path: join(out, `${tag}-land-row.png`) });
        note('land row outline', await land.locator('.bm-land').count());
      }
      const rep = page.locator('.buy-rank li', { hasText: /Replace/ }).first();
      if (await rep.count()) { await rep.locator('button').first().click(); await page.waitForTimeout(800); await rep.screenshot({ path: join(out, `${tag}-replace-row.png`) }); }
    }
  } catch (e) { note(`${tag} FAILED`, e.message.split('\n')[0]); }
  await ctx.close();
}
writeFileSync(join(out, 'notes.txt'), notes.join('\n') + `\nconsole/page errors: ${errors}\n`);
await browser.close();
