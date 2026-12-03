// How long the 3D view takes to open, in a real browser against the built site:
//   helper: with a helper serving the game's models (fake helper + a LOCAL copy of the install, as game3d-shot.mjs)
//   demo:   no helper (Try the demo), the page's own art
//   node web/app/scripts/game3d-timing.mjs [http://127.0.0.1:8771] [--mode helper|demo] [--width 1440] [--runs 3]
//     [--helper-port 8766]
// Each run is a fresh browser context (nothing cached by the page). Reported per run, from the click on "3D":
//   readyMs   the 3D tools row is shown (three.js chunk loaded, the scene made)
//   modelsMs  every building is drawn with the game's model (helper mode)
//   envMs     the game's ground and pit are drawn (helper mode, when the helper serves them)
//   kb        bytes the page fetched for it (scripts and helper answers) after the click
// The helper keeps what it converted in its cache folder: the first run after a cache wipe is the cold one.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const base = process.argv.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8771';
const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : d; };
const mode = arg('--mode', 'helper');
const width = Number(arg('--width', '1440'));
const runs = Number(arg('--runs', '3'));
const token = process.env.HELPER_TOKEN ?? 'fake-token';
const port = arg('--helper-port', '');
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);
const browser = await chromium.launch({ executablePath: exe, args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });

const out = [];
for (let r = 0; r < runs; r++) {
  const ctx = await browser.newContext({ viewport: { width, height: width < 600 ? 844 : 1000 }, colorScheme: 'dark' });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => console.error('page error:', e.message));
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
  await page.waitForSelector('button[role=radio]:has-text("3D")');
  await page.waitForTimeout(500);
  let bytes = 0;
  const onResp = async (resp) => {
    try { const b = await resp.body(); bytes += b.length; } catch { /* redirects, aborted */ }
  };
  page.on('response', onResp);
  const t0 = Date.now();
  await page.click('button[role=radio]:has-text("3D")');
  await page.waitForSelector('.town3d-tools', { timeout: 60000 });
  const res = { run: r + 1, readyMs: Date.now() - t0 };
  if (mode === 'helper') {
    const env = page.waitForSelector('.town3d[data-env="game"]', { timeout: 120000 }).then(() => { res.envMs = Date.now() - t0; }).catch(() => undefined);
    await page.waitForFunction(() => /\d/.test(document.querySelector('.game-look')?.textContent ?? ''), null, { timeout: 15000 }).catch(() => undefined);
    await page.waitForFunction(() => /^Game models$/.test(document.querySelector('.game-look')?.textContent?.trim() ?? ''), null, { timeout: 120000 })
      .then(() => { res.modelsMs = Date.now() - t0; }).catch(() => { res.modelsMs = null; });
    if (await page.$('.town3d[data-env]')) await env;
  }
  await page.waitForTimeout(300);
  res.kb = Math.round(bytes / 1024);
  page.off('response', onResp);
  out.push(res);
  console.log(JSON.stringify({ mode, width, ...res }));
  await ctx.close();
}
const med = (k) => { const v = out.map((o) => o[k]).filter((x) => typeof x === 'number').sort((a, b) => a - b); return v.length ? v[Math.floor(v.length / 2)] : null; };
console.log(JSON.stringify({ mode, width, runs, median: { readyMs: med('readyMs'), modelsMs: med('modelsMs'), envMs: med('envMs'), kb: med('kb') } }));
await browser.close();
