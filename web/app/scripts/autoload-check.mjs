// The save follows the game (lib/saveWatch.ts), end to end: a helper serves save A, the page loads it from the game,
// then the "game" writes save B and the page must show B's character levels and XP by itself, no button pressed.
//   node scripts/autoload-check.mjs BASE_URL SAVE_PATH BEFORE.yankai AFTER.yankai [--port 8799] [--token fake-token]
//     [--out DIR] [--width 1440]
// SAVE_PATH is the meta1.yankai the helper reads (python3 -m helper fake prints its folder). Prints the seconds from the
// write to the new levels on screen and writes screenshots of Characters, Town and Buy next before and after, and of
// the top bar's Reload save button.
import { chromium } from 'playwright-core';
import { copyFileSync, existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const args = process.argv.slice(2);
const opt = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const [base, savePath, before, after] = args.filter((a, i) => !a.startsWith('--') && !(i > 0 && args[i - 1].startsWith('--')));
const port = Number(opt('--port', '8799')), token = opt('--token', 'fake-token'), out = opt('--out', '.'), width = Number(opt('--width', '1440'));
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse().map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);

copyFileSync(before, savePath);
const browser = await chromium.launch({ executablePath: exe, args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessRespectPreflightResults'] });
const ctx = await browser.newContext({ viewport: { width, height: 900 } });
await ctx.addInitScript(([t, p]) => { localStorage.setItem('helperToken', t); localStorage.setItem('helperPort', String(p)); localStorage.setItem('introSeen', '1'); }, [token, port]);
const page = await ctx.newPage();
page.on('pageerror', (e) => console.error('page error:', e.message));
await page.goto(`${base}/#/start`);
await page.waitForSelector('text=Load the save from the game', { timeout: 60_000 });
await page.click('text=Load the save from the game');
try {
  await page.waitForFunction(() => location.hash === '#/town' && !!document.querySelector('.save-chip'), null, { timeout: 120_000 });
} catch (e) { await page.screenshot({ path: join(out, `failed-load-${width}.png`) }); throw e; }
const levels = () => page.$$eval('h3', (hs) => hs.map((h) => h.textContent?.trim()).filter((t) => /Level/.test(t ?? '')).join(' | '));
const xp = () => page.$$eval('.xp-num', (xs) => xs.map((x) => x.textContent).join(' | '));
const shots = async (tag) => {
  for (const r of ['town', 'upgrades', 'characters']) {
    await page.evaluate((x) => { location.hash = `#/${x}`; }, r);
    await page.waitForTimeout(r === 'upgrades' ? 6000 : 1500);
    await page.screenshot({ path: join(out, `${tag}-${r}-${width}.png`) });
  }
};
await shots('before');
const lv0 = await levels(), xp0 = await xp();
console.log('before:', lv0.slice(0, 300));
await page.locator('.reload-save').screenshot({ path: join(out, `reload-button-${width}.png`) });
await page.screenshot({ path: join(out, `topbar-${width}.png`), clip: { x: 0, y: 0, width, height: 120 } });

const chip = () => page.textContent('.save-chip');
const who = (name) => page.$$eval('h3', (hs, n) => hs.map((h) => h.textContent?.trim() ?? '').find((t) => t.startsWith(n)) ?? '', name);
const xpOf = (name) => page.$$eval('h3', (hs, n) => { const h = hs.find((x) => x.textContent?.trim().startsWith(n)); return h?.closest('li, article, div')?.parentElement?.textContent?.match(/[\d,]+ \/ [\d,]+ XP/)?.[0] ?? ''; }, name);
const c0 = await chip();
const probe = process.env.PROBE ?? 'The Radical';
console.log('before:', c0, '|', await who(probe), await xpOf(probe));
const t0 = Date.now();
copyFileSync(after, savePath); // the game wrote the save: a pit run ended
await page.waitForFunction((c) => document.querySelector('.save-chip')?.textContent !== c, c0, { timeout: 60_000, polling: 100 });
const secs = (Date.now() - t0) / 1000;
console.log(`updated by itself ${secs.toFixed(1)} s after the write`);
await page.waitForTimeout(800);
await page.screenshot({ path: join(out, `after-note-characters-${width}.png`) });
console.log('after:', await chip(), '|', await who(probe), await xpOf(probe));
await shots('after');
await browser.close();
