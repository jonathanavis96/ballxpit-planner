// End-to-end run of the real helper client against a helper (python3 -m helper fake --port 8766, token fake-token):
// connect with the token, load the save from the game PC, move one building, send it, follow the job to the end.
//   HELPER_TOKEN=fake-token node scripts/helper-shot.mjs [baseURL]
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
const base = process.argv.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8770';
const token = process.env.HELPER_TOKEN ?? 'fake-token';
const cache = join(homedir(), '.cache/ms-playwright');
const dir = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse().map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);

const browser = await chromium.launch({ executablePath: dir });
const only = process.argv.includes('--dark-only');
for (const [theme, width, key] of [['light', 1440, 'ArrowUp'], ['dark', 800, 'ArrowDown']]) {
  if (only && theme === 'light') continue;
  const ctx = await browser.newContext({ viewport: { width, height: 900 }, colorScheme: theme });
  await ctx.addInitScript((t) => localStorage.setItem('theme', t), theme);
  const page = await ctx.newPage();
  page.on('pageerror', (e) => console.error('page error:', e.message));
  await page.goto(`${base}/#/start`);
  await page.evaluate(() => localStorage.removeItem('helperToken'));
  await page.reload();
  await page.click('summary:has-text("Paste a token")');
  await page.fill('input[type=text]', token);
  await page.click('button:has-text("Connect")');
  await page.waitForSelector('text=Load the save from the game');
  await page.screenshot({ path: join(root, `docs/web/start-helper-${theme}-${width}.png`), fullPage: true });
  await page.click('text=Load the save from the game');
  await page.waitForURL(/#\/town/);
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''));
  console.log('score after loading from the helper:', await page.textContent('.sb-value'));
  await page.locator('g.bld[aria-label^="Boulder"]').first().focus();
  await page.keyboard.press(key); // the light pass moves it up, the dark pass back down
  await page.waitForTimeout(500);
  await page.evaluate(() => { location.hash = '#/apply'; });
  await page.waitForSelector('text=The helper checked this layout');
  console.log(await page.textContent('.apply-helper p.muted'));
  await page.click('text=Send to game');
  await page.click('text=Yes, send it');
  await page.waitForFunction(() => /: (done|stopped)$/.test(document.querySelector('.job h3')?.textContent ?? ''), null, { timeout: 120000 });
  console.log('job:', await page.textContent('.job h3'));
  await page.waitForTimeout(1500);
  await page.screenshot({ path: join(root, `docs/web/apply-helper-real-${theme}-${width}.png`), fullPage: true });
  console.log('shot', `apply-helper-real-${theme}-${width}.png`);
  await ctx.close();
}
await browser.close();
