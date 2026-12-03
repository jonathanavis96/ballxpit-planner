// The 3D view as a helper user meets it: token saved, save loaded from the helper, 3D opened; a picture and the state of
// the game art after 0, 3, 10 and 30 s, with the main thread's long tasks (ms). Pictures go outside the repository.
//   node web/app/scripts/game3d-probe.mjs URL [HELPER_PORT] [TAG] [WIDTH] [--stale-off]   (MAP_WAIT=ms on the map first)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
const args = process.argv.slice(2).filter((a) => !a.startsWith('--'));
const base = args[0], port = args[1] ?? '8766', tag = args[2] ?? 'x', width = Number(args[3] ?? 1440);
const out = join(homedir(), '.cache/ballxpit-game3d/real3d'); mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse().map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);
const browser = await chromium.launch({ executablePath: exe, args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--disable-features=LocalNetworkAccessChecks'] });
const ctx = await browser.newContext({ viewport: { width, height: 1000 }, colorScheme: 'dark' });
const page = await ctx.newPage();
const stale = process.argv.includes('--stale-off');
page.on('pageerror', (e) => console.error('page error:', e.message));
page.on('console', (m) => { if (['error', 'warning'].includes(m.type())) console.error('console:', m.text().slice(0, 300)); });
const t0 = Date.now(), T = () => ((Date.now() - t0) / 1000).toFixed(1);
page.on('response', (r) => { if (/127\.0\.0\.1:.*(assets$|scene)/.test(r.url())) console.log(T(), r.request().method(), r.url(), r.status()); });
await page.goto(`${base}/#/start`);
await page.evaluate((p) => { localStorage.setItem('helperToken', 'fake-token'); localStorage.setItem('helperPort', p); localStorage.setItem('playMode', 'auto'); }, port);
if (stale) await page.evaluate(() => localStorage.setItem('gameModels', 'off'));
await page.reload();
await page.waitForTimeout(3000);
await page.screenshot({ path: join(out, `${tag}-start.png`) });
await page.click('text=/Load the save from the game/i', { timeout: 20000 });
await page.waitForURL(/#\/town/, { timeout: 30000 });
console.log(T(), 'town');
await page.waitForTimeout(Number(process.env.MAP_WAIT ?? 1500));
await page.screenshot({ path: join(out, `${tag}-town-map.png`) });
await page.evaluate(() => { window.__long = []; new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__long.push(Math.round(e.duration)); }).observe({ type: 'longtask' }); });
await page.click('button[role=radio]:has-text("3D")');
const c0 = Date.now();
await page.waitForSelector('.town3d-host canvas', { timeout: 60000 });
for (const s of [0, 3, 10, 30]) {
  await page.waitForTimeout(Math.max(0, s * 1000 - (Date.now() - c0)));
  console.log(T(), `3d+${((Date.now() - c0) / 1000).toFixed(1)}s`, await page.evaluate(() => ({ tools: document.querySelector('.town3d-tools')?.textContent, veil: document.querySelector('.town3d-veil')?.textContent, art: document.querySelector('.town3d')?.dataset.art, env: document.querySelector('.town3d')?.dataset.env, long: window.__long.splice(0).join() })));
  await page.locator('.stage').first().screenshot({ path: join(out, `${tag}-3d-${s}s.png`), timeout: 60000 });
}
await browser.close();
