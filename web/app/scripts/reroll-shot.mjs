// The Characters page's re-roll advice on a save: loads SAVE on BASE (helper aim), waits for the Guild Hall advice, and
// shoots the card of the character named NAME at 1240 px and at 420 px wide, printing the card's text.
//   node scripts/reroll-shot.mjs BASE_URL SAVE OUT_DIR [NAME]
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const [base, save, out, name = 'The Juggler'] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .flatMap((d) => [join(cache, d, 'chrome-linux64/chrome'), join(cache, d, 'chrome-linux/chrome')]).find(existsSync);
const browser = await chromium.launch({ executablePath: exe });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { localStorage.setItem('aimMode', 'scripted'); });
const page = await ctx.newPage();
page.on('pageerror', (e) => console.error('page error:', e.message));
await page.goto(`${base}/#/start`);
await page.waitForTimeout(2000);
await page.setInputFiles('input[type=file]', resolve(save));
await page.waitForFunction(() => location.hash === '#/town', null, { timeout: 60000 });
await page.evaluate(() => { location.hash = '#/characters'; });
// the advice comes after the play order; both take a while on a big town
await page.waitForFunction(() => /Guild Hall re-rolls|no re-roll gains|every character's harvest upgrades|Re-roll advice failed/.test(document.body.innerText), null, { timeout: 300000 });
await page.waitForTimeout(500);
console.log((await page.locator('.characters .reroll-note').allInnerTexts()).filter(Boolean).join('\n'));
console.log((await page.locator('.char-reroll, .char-reroll-alt').allInnerTexts()).join('\n'));
for (const w of [1240 + 200, 420]) {
  await page.setViewportSize({ width: w, height: 900 });
  await page.waitForTimeout(400);
  const card = page.locator('li.char-row', { hasText: name }).first();
  await card.scrollIntoViewIfNeeded();
  await card.screenshot({ path: join(out, `card-${w}.png`) });
  const over = await card.evaluate((li) => [...li.querySelectorAll('*')].some((e) => e.getBoundingClientRect().right > li.getBoundingClientRect().right + 0.5));
  console.log(`width ${w}: overflow ${over}`);
  if (w > 1000) console.log((await card.innerText()).trim());
  // and the first card with re-roll advice, when there is one
  const adv = page.locator('li.char-row:has(.char-reroll, .char-reroll-alt)');
  for (let i = 0; i < Math.min(2, await adv.count()); i++) {
    const c = adv.nth(i);
    await c.scrollIntoViewIfNeeded();
    await c.screenshot({ path: join(out, `advice${i}-${w}.png`) });
    const o = await c.evaluate((li) => [...li.querySelectorAll('*')].some((e) => e.getBoundingClientRect().right > li.getBoundingClientRect().right + 0.5));
    console.log(`advice ${i} width ${w}: overflow ${o}`);
    if (w > 1000) console.log((await c.innerText()).trim());
    if (w > 1000) console.log('hover:', await c.locator('[title].char-reroll').first().getAttribute('title').catch(() => null));
  }
}
await browser.close();
