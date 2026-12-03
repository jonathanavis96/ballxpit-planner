// Screenshots of the 3D view at a width, with the helper serving the game's own art (a LOCAL copy of the install)
// or without it (Try the demo, the page's own art). The helper pictures show the game's art: they go to a folder
// outside the repository and are never committed (the site ships none of it).
//   BALLXPIT_GAME_DIR=~/.cache/ballxpit-game3d/Balls_Data python3 -m helper fake --port 8766
//   python3 web/app/adapter/adapter.py --port 8771
//   node web/app/scripts/game3d-look.mjs [http://127.0.0.1:8771] [--mode helper|demo] [--width 1440]
//     [--helper-port 8766] [--out DIR] [--tag NAME]
// Writes <out>/3d-<tag>-<mode>-<width>.png (the stage) and ...-close.png (zoomed in on the town's middle).
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const base = process.argv.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8771';
const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : d; };
const mode = arg('--mode', 'helper');
const width = Number(arg('--width', '1440'));
const port = arg('--helper-port', '');
const tag = arg('--tag', 'now');
const out = arg('--out', join(homedir(), '.cache/ballxpit-game3d/shots'));
mkdirSync(out, { recursive: true });
const token = process.env.HELPER_TOKEN ?? 'fake-token';
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);

const browser = await chromium.launch({ executablePath: exe, args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const mobile = width < 600;
const ctx = await browser.newContext({ viewport: { width, height: mobile ? 844 : 1000 }, colorScheme: 'dark', deviceScaleFactor: mobile ? 2 : 1, isMobile: mobile, hasTouch: mobile });
const page = await ctx.newPage();
page.on('pageerror', (e) => console.error('page error:', e.message));
page.on('console', (m) => { if (m.type() === 'error') console.error('console:', m.text()); });
await page.goto(`${base}/#/start`);
await page.evaluate(() => { localStorage.removeItem('helperToken'); localStorage.setItem('gameModels', 'on'); localStorage.setItem('view', 'map'); });
if (port) await page.evaluate((p) => localStorage.setItem('helperPort', p), port);
await page.reload();
if (mode === 'helper') {
  await page.click('summary:has-text("Paste a token")');
  await page.fill('input[type=text]', token);
  await page.click('button:has-text("Connect")');
  await page.waitForSelector('text=Load the save from the game');
  await page.click('text=Load the save from the game');
} else {
  await page.click('.demo-cta button');
}
await page.waitForURL(/#\/town/);
await page.click('button[role=radio]:has-text("3D")');
await page.waitForSelector('.town3d-tools', { timeout: 60000 });
if (mode === 'helper') {
  await page.waitForFunction(() => /\d/.test(document.querySelector('.game-look')?.textContent ?? ''), null, { timeout: 20000 }).catch(() => undefined);
  await page.waitForFunction(() => /^Game models$/.test(document.querySelector('.game-look')?.textContent?.trim() ?? ''), null, { timeout: 180000 })
    .catch(() => console.error('not every model loaded'));
  await page.waitForSelector('.town3d[data-env="game"]', { timeout: 60000 }).catch(() => console.error('the game ground did not load'));
}
await page.waitForTimeout(1500);
const stage = page.locator('.stage').first();
await stage.scrollIntoViewIfNeeded();
const name = `3d-${tag}-${mode}-${width}`;
await stage.screenshot({ path: join(out, `${name}.png`) });
console.log('shot', join(out, `${name}.png`), mode === 'helper' ? await page.textContent('.game-look') : '');
const canvas = page.locator('.town3d-host canvas');
const box = await canvas.boundingBox();
await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
for (let i = 0; i < 5; i++) { await page.mouse.wheel(0, -240); await page.waitForTimeout(120); }
await page.waitForTimeout(1200);
await stage.screenshot({ path: join(out, `${name}-close.png`) });
console.log('shot', join(out, `${name}-close.png`));
await browser.close();
