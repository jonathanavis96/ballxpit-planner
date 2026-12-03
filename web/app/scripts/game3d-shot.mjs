// Screenshots of the 3D view with the game's own building models, served by a helper from a LOCAL copy of the
// player's install. The pictures show the game's art: they go to a folder outside the repository and are never
// committed (the site ships none of it).
//   BALLXPIT_GAME_DIR=~/.cache/ballxpit-game3d/Balls_Data python3 -m helper fake --port 8766
//   python3 web/app/adapter/adapter.py --port 8771
//   node web/app/scripts/game3d-shot.mjs [http://127.0.0.1:8771] [--out DIR]
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const base = process.argv.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8771';
const oi = process.argv.indexOf('--out');
const out = oi > 0 ? process.argv[oi + 1] : join(homedir(), '.cache/ballxpit-game3d/shots');
mkdirSync(out, { recursive: true });
const token = process.env.HELPER_TOKEN ?? 'fake-token';
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);

const browser = await chromium.launch({ executablePath: exe, args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, colorScheme: 'dark' });
const page = await ctx.newPage();
page.on('pageerror', (e) => console.error('page error:', e.message));
page.on('console', (m) => { if (m.type() === 'error') console.error('console:', m.text()); });
await page.goto(`${base}/#/start`);
await page.evaluate(() => { localStorage.removeItem('helperToken'); localStorage.setItem('gameModels', 'on'); });
await page.reload();
await page.click('summary:has-text("Paste a token")');
await page.fill('input[type=text]', token);
await page.click('button:has-text("Connect")');
await page.waitForSelector('text=Load the save from the game');
await page.click('text=Load the save from the game');
await page.waitForURL(/#\/town/);
await page.click('button[role=radio]:has-text("3D")');
await page.waitForSelector('.town3d-tools', { timeout: 60000 });
// all buildings drawn with the game's models (the toggle shows n/m while some are still loading; it first counts
// after a second, so wait for a count before waiting for it to be complete)
await page.waitForFunction(() => /\d/.test(document.querySelector('.game-look')?.textContent ?? ''), null, { timeout: 15000 }).catch(() => undefined);
await page.waitForFunction(() => {
  const b = document.querySelector('.game-look');
  return b && /^Game models$/.test(b.textContent?.trim() ?? '');
}, null, { timeout: 120000 }).catch(() => console.error('not every model loaded:', 'see the toggle'));
await page.waitForTimeout(1500);
const stage = page.locator('.stage').first();
await stage.screenshot({ path: join(out, 'town3d-game-models.png') });
console.log('shot', join(out, 'town3d-game-models.png'), await page.textContent('.game-look'));
// closer: zoom in on the middle of the town
const canvas = page.locator('.town3d-host canvas');
const box = await canvas.boundingBox();
await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
for (let i = 0; i < 6; i++) { await page.mouse.wheel(0, -240); await page.waitForTimeout(120); }
await page.waitForTimeout(1200);
await stage.screenshot({ path: join(out, 'town3d-game-models-close.png') });
console.log('shot', join(out, 'town3d-game-models-close.png'));
// the same town with our own models, for comparison
await page.click('.game-look');
await page.waitForTimeout(1500);
await stage.screenshot({ path: join(out, 'town3d-our-models-close.png') });
console.log('shot', join(out, 'town3d-our-models-close.png'));
await page.click('.game-look');
// the live game panel (the fake helper draws a test picture)
await page.click('.live-btn');
await page.waitForSelector('.live-frame img', { timeout: 20000 });
await page.waitForTimeout(1200);
await stage.screenshot({ path: join(out, 'live-panel-fake.png') });
console.log('shot', join(out, 'live-panel-fake.png'), await page.textContent('.live-status'));
await browser.close();
