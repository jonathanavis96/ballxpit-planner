// The top bar on the bare start page (no save loaded), at 390, 768, 1440 and 1920 px: the game controls are there, a press
// without a helper opens the prompt, its download link answers, nothing scrolls sideways, no console errors; then, with
// a helper (faked in the browser: every call to 127.0.0.1:8766 is answered here, so no game is touched), Harvest now
// opens the save it finds and asks. Screenshots into --out.
//   node scripts/start-bar-check.mjs [baseURL] [--out DIR]   (default http://127.0.0.1:4199, web/app/dist served)
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readFileSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:4199';
const out = resolve(args.includes('--out') ? args[args.indexOf('--out') + 1] : '.');
mkdirSync(out, { recursive: true });
const save = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '../src/data/demo-town.yankai'));

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) {
    const p = join(cache, d, sub);
    if (existsSync(p)) return p;
  }
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
let bad = 0;
const check = (ok, what) => { if (!ok) bad++; console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`); };
for (const [w, hgt] of [[390, 844], [768, 1024], [1440, 900], [1920, 1080]]) {
  for (const withHelper of [false, true]) {
    const tag = `${w}${withHelper ? '-helper' : ''}`;
    const ctx = await browser.newContext({ viewport: { width: w, height: hgt } });
    const page = await ctx.newPage();
    const errors = [];
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('pageerror', (e) => errors.push(e.message));
    if (withHelper) {
      await ctx.addInitScript(() => { localStorage.setItem('helperToken', 'tok'); localStorage.setItem('playMode', 'auto'); });
      const cors = { 'access-control-allow-origin': '*', 'access-control-allow-headers': '*', 'access-control-allow-methods': '*', 'access-control-allow-private-network': 'true' };
      await ctx.route(/127\.0\.0\.1:8766/, (r) => {
        const path = new URL(r.request().url()).pathname;
        if (r.request().method() === 'OPTIONS') return r.fulfill({ status: 204, headers: cors });
        if (path === '/api/status') return r.fulfill({ headers: cors, json: { version: 't', mode: 'local', game_running: false, save_path: 'C:\\meta1.yankai', save_mtime: 1, save_sha1: 's', cloud_synced: null, backups: 0, job: null, controls: { new_layout: true, auto_harvest: true } } });
        if (path === '/api/save') return r.fulfill({ headers: cors, contentType: 'application/octet-stream', body: save });
        if (path === '/api/autoharvest') return r.fulfill({ headers: cors, json: { on: false, supported: true, reason: 'off', away_secs: 600 } });
        return r.fulfill({ status: 404, headers: cors, json: { error: 'no' } });
      });
    }
    await page.goto(`${base}/#/start`, { waitUntil: 'networkidle' });
    const bar = await page.evaluate(() => {
      const box = (s) => { const r = document.querySelector(s)?.getBoundingClientRect(); return r ? [r.left, r.top, r.right, r.bottom].map(Math.round) : null; };
      return { btns: [...document.querySelectorAll('.masthead .game-controls button')].map((b) => b.innerText.trim()), bar: box('.masthead'), wide: document.documentElement.scrollWidth - innerWidth, footer: box('.colophon') };
    });
    check(bar.btns.length === 3, `${tag}: three controls in the bar: ${bar.btns.join(' | ')}; bar ${bar.bar}; footer ${bar.footer}`);
    check(bar.wide <= 0, `${tag}: no sideways scroll`);
    await page.screenshot({ path: join(out, `start-bar-${tag}.png`) });
    const cta = await page.locator('.hero-cta').evaluate((el) => [...el.querySelectorAll('.btn')].map((b) => { const r = b.getBoundingClientRect(); return { t: b.innerText.trim(), gold: b.classList.contains('btn-primary'), x: Math.round(r.left), y: Math.round(r.top), bottom: r.bottom }; }));
    const first = withHelper ? 'Load the save from the game' : 'Install helper';
    check(cta[0].t === first && cta[0].gold && cta[1].t === 'Load save' && !cta[1].gold && cta[1].y >= cta[0].y && cta[0].bottom < hgt, `${tag}: ${cta.map((c) => `${c.t}${c.gold ? '*' : ''} ${c.x},${c.y}`).join(' | ')}`);
    if (!withHelper) {
      const [dl] = await Promise.all([page.waitForEvent('download', { timeout: 10000 }).catch(() => null), page.locator('a.hero-install').click()]);
      check(dl?.suggestedFilename() === 'ballxpit-helper.exe' && await page.locator('.hero-howto').isVisible(), `${tag}: Install helper downloads ${dl?.suggestedFilename()} and shows the steps`);
      await page.screenshot({ path: join(out, `start-bar-${tag}-install.png`) });
      for (const b of await page.locator('.masthead .game-controls button').all()) {
        await b.click();
        const link = page.locator('.gc-panel a[download]');
        await link.waitFor({ timeout: 5000 });
        const href = await link.getAttribute('href');
        check(href === '/download/ballxpit-helper.exe', `${tag}: prompt "${await page.locator('.gc-panel h3').innerText()}" links ${href}`);
      }
      await page.screenshot({ path: join(out, `start-bar-${tag}-prompt.png`) });
      const r = await ctx.request.head(`${base}/download/ballxpit-helper.exe`).catch((e) => ({ status: () => e.message, headers: () => ({}) }));
      console.log(`     ${tag}: download answers ${r.status()} ${r.headers()['content-type'] ?? ''} ${r.headers()['content-length'] ?? ''}`);
      if (!base.includes('127.0.0.1')) check(r.status() === 200, `${tag}: the helper download answers 200`);
      await page.locator('.gc-howto a').click();
      await page.waitForTimeout(1200);
      check(await page.locator('.gc-panel').count() === 0 && await page.evaluate(() => { const r = document.getElementById('m2-h').getBoundingClientRect(); return r.top > 0 && r.bottom < innerHeight; }), `${tag}: "connect it on the start page" shows the connect card`);
    } else {
      await page.locator('.gc-harvest').click();
      await page.waitForFunction(() => { const b = document.querySelector('.gc-panel .confirm .btn-primary'); return b && !b.disabled; }, null, { timeout: 60000 }).catch(() => undefined);
      const yes = page.locator('.gc-panel .confirm .btn-primary');
      check(await yes.count() === 1 && await yes.isEnabled(), `${tag}: Harvest now opens the helper's save and asks (${page.url().split('#')[1]})`);
      await page.screenshot({ path: join(out, `start-bar-${tag}-ask.png`) });
    }
    check(errors.length === 0, `${tag}: console errors ${errors.length} ${errors.slice(0, 3).join(' / ')}`);
    await ctx.close();
  }
}
await browser.close();
if (bad) { console.error(`${bad} problem(s)`); process.exit(1); }
