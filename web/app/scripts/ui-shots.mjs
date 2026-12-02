// Screenshots and a short screen recording of the redesigned app into docs/web-ui/.
//   node scripts/ui-shots.mjs [baseURL] [--only desktop|phone|video] [--seconds 20] [--quick]
// The base URL serves the built app (web/app/dist) from any static server: the engine runs in the page's Web
// Workers, with no adapter. For example: (cd web/app/dist && python3 -m http.server 8792 --bind 127.0.0.1)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync, renameSync, rmSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8792';
const only = args.includes('--only') ? args[args.indexOf('--only') + 1] : null;
const secs = args.includes('--seconds') ? Number(args[args.indexOf('--seconds') + 1]) : 20;
const quick = args.includes('--quick');
const out = join(root, 'docs/web-ui');
const save = join(root, 'data/raw/save/meta1.yankai');
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) {
    for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) {
      const p = join(cache, d, sub);
      if (existsSync(p)) return p;
    }
  }
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath(), args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });

async function setup(ctx, tag) {
  await ctx.addInitScript(() => { localStorage.setItem('view', 'map'); localStorage.removeItem('helperToken'); });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => console.error(`[${tag}] page error:`, e.message));
  page.on('console', (m) => { if (m.type() === 'error') console.error(`[${tag}] console:`, m.text().slice(0, 4000)); });
  return page;
}
const nav = (page, r) => page.evaluate((x) => { location.hash = `#/${x}`; }, r);
const settle = (page, ms = 300) => page.waitForTimeout(ms);
async function shot(page, name, tag, full = false) {
  if (full) await page.evaluate(() => window.scrollTo(0, 0));
  await settle(page, 250);
  await page.screenshot({ path: join(out, `${name}-${tag}.png`), fullPage: full });
  console.log('shot', `${name}-${tag}.png`);
}
async function load(page) {
  await page.goto(`${base}/#/start`);
  await page.setInputFiles('input[type=file]', save);
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
}
async function view(page, v) {
  await page.click(`.view-toggle button:has-text("${v === '3d' ? '3D' : 'Map'}")`);
  if (v === '3d') { await page.waitForSelector('.town3d-host canvas', { timeout: 30000 }); await settle(page, 2500); }
}
async function search(page, tag, shoot = true) {
  await nav(page, 'optimise');
  await page.waitForSelector('.opt-form');
  await page.$eval('.opt-form input[type=range]', (el, s) => { el.value = String(s); el.dispatchEvent(new Event('input', { bubbles: true })); }, secs);
  await page.click('.opt-form button[type=submit]');
  if (shoot) {
    await page.waitForSelector('.live-grid', { timeout: 30000 });
    await settle(page, Math.max(3000, secs * 600));
    await page.evaluate(() => { document.querySelector('.live')?.scrollIntoView({ block: 'center' }); });
    await shot(page, 'search-live', tag);
  }
  await page.waitForSelector('.proposal-view', { timeout: (secs + 120) * 1000 });
  await page.waitForSelector('.stat-strip');
}
async function tab(page, name) { await page.click(`.tabs button:has-text("${name}")`); await settle(page, 400); }

async function run(tag, viewport, opts = {}) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: opts.dsf ?? 1, ...(opts.video ? { recordVideo: { dir: join(out, '.video'), size: viewport } } : {}) });
  const page = await setup(ctx, tag);
  await page.goto(`${base}/#/start`);
  await page.waitForSelector('.modes');
  await settle(page, 1200);
  if (!opts.video) await shot(page, 'start', tag, true);
  await load(page);
  await settle(page, 600);
  await page.waitForSelector('svg .guide', { timeout: 60000 }).catch(() => console.error(`[${tag}] no aim guide on the town map`));
  await settle(page, 300);
  await shot(page, 'town-map', tag);
  if (opts.video) {
    await page.click('.bld >> nth=12').catch(() => undefined);
    await settle(page, 1200);
  }
  await view(page, '3d');
  await shot(page, 'town-3d', tag);
  if (opts.video) {
    const c = await page.$('.town3d-host canvas');
    const b = await c.boundingBox();
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    await page.mouse.down();
    for (let i = 0; i < 30; i++) { await page.mouse.move(b.x + b.width / 2 + i * 8, b.y + b.height / 2 - i * 2); await settle(page, 30); }
    await page.mouse.up();
    await settle(page, 800);
  }
  await view(page, 'map');
  if (quick) { await ctx.close(); return; }

  await search(page, tag);
  await settle(page, 2500);
  await shot(page, 'proposal-compare', tag, opts.full);
  // drag the wipe
  const handle = await page.$('.compare-grip');
  if (handle) {
    const hb = await handle.boundingBox();
    await page.mouse.move(hb.x + hb.width / 2, hb.y + hb.height / 2);
    await page.mouse.down();
    for (let i = 0; i <= 20; i++) { await page.mouse.move(hb.x + hb.width / 2 - i * (viewport.width > 600 ? 18 : 6), hb.y + hb.height / 2); await settle(page, opts.video ? 40 : 5); }
    for (let i = 0; i <= 30; i++) { await page.mouse.move(hb.x + hb.width / 2 - 20 * (viewport.width > 600 ? 18 : 6) + i * (viewport.width > 600 ? 20 : 7), hb.y + hb.height / 2); await settle(page, opts.video ? 40 : 5); }
    await page.mouse.up();
  }
  await shot(page, 'proposal-slider', tag);
  if (!opts.video && viewport.width > 600) {
    await view(page, '3d');
    await shot(page, 'proposal-slider-3d', tag);
    await view(page, 'map');
  }

  await tab(page, 'Step by step');
  await page.waitForSelector('.player, .stage-body .error', { timeout: 60000 });
  if (await page.$('.stage-body .error')) console.error(`[${tag}] no move order for this proposal; step shots skipped`);
  else {
  await settle(page, 600);
  await page.click('button[aria-label="Play the next step"]');
  await settle(page, 260);
  await page.click('button[aria-label="Play the next step"]').catch(() => undefined);
  await settle(page, 1500);
  await page.click('button[aria-label="Play the next step"]');
  await settle(page, 480);
  await shot(page, 'steps-mid-move', tag, opts.full);
  if (opts.video) {
    await page.click('button[aria-label="Play every step"]').catch(() => undefined);
    await settle(page, 7000);
  }
  if (!opts.video && viewport.width > 600) {
    await view(page, '3d');
    await page.click('button[aria-label="Play the next step"]');
    await settle(page, 2200);
    await page.click('button[aria-label="Play the next step"]');
    await settle(page, 480);
    await shot(page, 'steps-3d', tag);
    await view(page, 'map');
  }
  }

  await tab(page, 'How to aim');
  await page.waitForSelector('.stage-body svg .guide', { timeout: 120000 }).catch(() => console.error(`[${tag}] no aim guide on the proposal`));
  await settle(page, 500);
  await shot(page, 'proposal-aim', tag, opts.full);
  if (!opts.video && viewport.width > 600) {
    await view(page, '3d');
    await settle(page, 1500);
    await shot(page, 'proposal-aim-3d', tag);
    await view(page, 'map');
  }

  await tab(page, 'Harvest replay');
  await page.waitForSelector('.replay', { timeout: 120000 });
  await settle(page, opts.video ? 9000 : 4200);
  await shot(page, 'harvest-replay', tag, opts.full);
  if (!opts.video && viewport.width > 600) {
    await view(page, '3d');
    await page.click('button[aria-label="Replay from the start"]');
    await settle(page, 4000);
    await shot(page, 'harvest-replay-3d', tag);
    await view(page, 'map');
  }
  if (!opts.video) {
    await page.evaluate(() => { document.querySelector('.side')?.scrollIntoView(); });
    await shot(page, 'proposal-side', tag, true);
  }

  await nav(page, 'harvest');
  await page.waitForSelector('.replay', { timeout: 120000 });
  await settle(page, opts.video ? 3000 : 5000);
  if (!opts.video) await shot(page, 'harvest-sheet', tag, true);
  await nav(page, 'upgrades');
  await settle(page, opts.video ? 2500 : 800);
  if (!opts.video) await shot(page, 'upgrades', tag, true);
  if (!opts.video) {
    await nav(page, 'apply');
    await settle(page, 1500);
    await shot(page, 'apply', tag, true);
    await nav(page, 'characters');
    await settle(page, 800);
    await shot(page, 'characters', tag, true);
  }
  await ctx.close();
  if (opts.video) {
    const dir = join(out, '.video');
    const f = readdirSync(dir).find((x) => x.endsWith('.webm'));
    if (f) { renameSync(join(dir, f), join(out, `walkthrough-${tag}.webm`)); console.log('video', `walkthrough-${tag}.webm`); }
    rmSync(dir, { recursive: true, force: true });
  }
}

if (!only || only === 'desktop') await run('desktop', { width: 1440, height: 900 });
if (!only || only === 'phone') await run('phone', { width: 390, height: 844 }, { dsf: 2, full: true });
if (!only || only === 'video') await run('desktop', { width: 1280, height: 800 }, { video: true });
await browser.close();
