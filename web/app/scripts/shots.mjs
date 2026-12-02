// Screenshots of every sheet at 1440x900 and 800x900, light and dark, into docs/web/.
//   node scripts/shots.mjs [baseURL] [--only light-1440] [--download out.yankai]
// The base URL must serve the built app with the engine adapter (python3 web/app/adapter/adapter.py serves both
// on http://127.0.0.1:8770). The helper screens use the demo helper (token "demo") unless HELPER_TOKEN is set,
// in which case they talk to the helper on 127.0.0.1:8766 (python3 -m helper fake gives token fake-token).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8770';
const only = args.includes('--only') ? args[args.indexOf('--only') + 1] : null;
const dl = args.includes('--download') ? args[args.indexOf('--download') + 1] : null;
const out = join(root, 'docs/web');
const save = join(root, 'data/raw/save/meta1.yankai');
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) {
    const p = join(cache, d, 'chrome-linux64/chrome');
    if (existsSync(p)) return p;
    const q = join(cache, d, 'chrome-linux/chrome');
    if (existsSync(q)) return q;
  }
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const helperToken = process.env.HELPER_TOKEN ?? 'demo';

async function waitScore(page) {
  await page.waitForFunction(() => {
    const v = document.querySelector('.sb-value');
    return v && /\d/.test(v.textContent ?? '');
  }, null, { timeout: 30000 });
}

for (const theme of ['light', 'dark']) {
  for (const width of [1440, 800]) {
    const tag = `${theme}-${width}`;
    if (only && only !== tag) continue;
    const ctx = await browser.newContext({ viewport: { width, height: 900 }, colorScheme: theme, acceptDownloads: true });
    await ctx.addInitScript((t) => { localStorage.setItem('theme', t); }, theme);
    const page = await ctx.newPage();
    const nav = (r) => page.evaluate((x) => { location.hash = `#/${x}`; }, r);
    page.on('pageerror', (e) => console.error(`[${tag}] page error:`, e.message));
    const shot = async (name, full = true) => {
      await page.waitForTimeout(250);
      await page.screenshot({ path: join(out, `${name}-${tag}.png`), fullPage: full });
      console.log('shot', `${name}-${tag}.png`);
    };

    // Start: no save yet, helper forgotten so the start screen shows both ways in
    await page.goto(`${base}/#/start`);
    await page.evaluate(() => localStorage.removeItem('helperToken'));
    await page.reload();
    await page.waitForSelector('.drop');
    await shot('start');

    await page.setInputFiles('input[type=file]', save);
    await page.waitForURL(/#\/town/);
    await waitScore(page);
    if (theme === 'light' && width === 1440) {
      const score = await page.textContent('.sb-value');
      const rows = await page.$$eval('table.metrics:not(.info) tbody tr', (trs) => trs.map((tr) => [...tr.children].map((c) => c.textContent?.trim()).join(' | ')));
      console.log('SCORE', score);
      rows.forEach((r) => console.log('ROW', r));
    }
    // select the Farm for its card, and open the values table of the economy score
    await page.locator('g.bld[aria-label^="Farm"]').first().focus();
    const show = page.locator('text=Show what each unit is worth');
    if (await show.count()) await show.click();
    await shot('town');

    // move a building with the keyboard: the Boneyard Trophy two tiles right if possible, else the first boulder
    const target = page.locator('g.bld[aria-label^="Boulder"]').first();
    await target.focus();
    await page.keyboard.press('ArrowUp');
    await page.keyboard.press('ArrowUp');
    await page.waitForTimeout(400);
    await shot('town-moved');

    // Optimise
    await nav('optimise');
    await page.waitForSelector('.opt-form');
    await page.evaluate(() => {
      const r = document.querySelector('.opt-form input[type=range]');
      r.value = '10';
      r.dispatchEvent(new Event('input', { bubbles: true }));
    });
    await page.click('.opt-form button[type=submit]');
    await page.waitForTimeout(5000);
    await shot('optimise-running');
    await page.waitForSelector('.proposal', { timeout: 90000 });
    await shot('optimise-result');

    // Apply without the helper
    await nav('apply');
    await page.waitForSelector('.apply-plan table, .apply-plan p');
    await page.waitForTimeout(800);
    await shot('apply');
    if (dl && theme === 'light' && width === 1440) {
      const [d] = await Promise.all([page.waitForEvent('download'), page.click('text=Download new save')]);
      await d.saveAs(dl);
      console.log('downloaded', dl);
    }

    await nav('upgrades');
    await page.waitForSelector('.rank, .rec p');
    await shot('upgrades');
    await nav('characters');
    await page.waitForSelector('table.chars');
    await shot('characters');
    await nav('harvest');
    await page.waitForSelector('.order');
    await page.waitForTimeout(800);
    await shot('harvest');

    // Apply with the helper
    await page.evaluate((tok) => localStorage.setItem('helperToken', tok), helperToken);
    await page.goto(`${base}/?helper=${helperToken === 'demo' ? 'demo' : ''}#/start`);
    await page.setInputFiles('input[type=file]', save);
    await page.waitForURL(/#\/town/);
    await waitScore(page);
    await page.locator('g.bld[aria-label^="Boulder"]').first().focus();
    await page.keyboard.press('ArrowUp');
    await page.keyboard.press('ArrowUp');
    await page.waitForTimeout(400);
    await nav('apply');
    await page.waitForSelector('.apply-helper');
    await page.waitForTimeout(800);
    await page.click('text=Send to game');
    await page.click('text=Yes, send it');
    await page.waitForTimeout(helperToken === 'demo' ? 6500 : 15000);
    await shot('apply-helper');
    await ctx.close();
  }
}
await browser.close();
