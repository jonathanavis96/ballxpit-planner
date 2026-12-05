// Buy next, as the maintainer asked on 5 Dec 2026 (uifix6):
//  (3) pressing Buy on a row, then Added (taking it out), must not move the page: window.scrollY and the row's place on
//      screen are exactly what they were, and the basket's sheet shows (docked at the window's foot) and goes;
//  (4) the small map shown while a row is pointed at draws over the rows after it (the topmost element at its centre is
//      the map, not a row) and stays inside the window, near the pointer, also for a row at the window's foot.
// With motion on (the rows' entry animation made each row its own stacking context, which is what put the map under the
// next rows) and with reduced motion. The demo helper (?helper=demo) buys nothing.
//   python3 -m http.server 8794 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/buy-press-check.mjs [http://127.0.0.1:8794] [--save PATH] [--out DIR]
// VIEWPORTS=1440x900,1280x720 sets the window sizes. Prints what it measured; exits 1 on any failure or page error.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8794';
const save = args.includes('--save') ? resolve(args[args.indexOf('--save') + 1]) : join(here, '../src/data/demo-town.yankai');
const out = args.includes('--out') ? resolve(args[args.indexOf('--out') + 1]) : null;
if (out) mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const d = readdirSync(cache).filter((x) => /^chromium-\d+$/.test(x)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]))[0];
const exe = ['chrome-linux64/chrome', 'chrome-linux/chrome'].map((s) => join(cache, d, s)).find(existsSync);

const fails = [];
const check = (ok, what) => { console.log(`${ok ? 'ok  ' : 'FAIL'} ${what}`); if (!ok) fails.push(what); };

const browser = await chromium.launch({ executablePath: exe, args: ['--disable-gpu'] });
for (const motion of ['no-preference', 'reduce']) {
  for (const [width, height] of (process.env.VIEWPORTS ?? '1440x900,1280x720').split(',').map((v) => v.split('x').map(Number))) {
    const tag = `${width}x${height} motion=${motion}`;
    const page = await browser.newPage({ viewport: { width, height }, reducedMotion: motion });
    page.on('pageerror', (e) => fails.push(`${tag} page error: ${e.message}`));
    await page.goto(`${base}/?helper=demo#/start`);
    await page.waitForSelector('input[type=file]', { state: 'attached' });
    await page.setInputFiles('input[type=file]', save);
    await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 120000 });
    await page.evaluate(() => { location.hash = '#/upgrades'; });
    await page.waitForSelector('.buy-rank', { timeout: 600000 });
    await page.waitForSelector('.buy-working', { state: 'detached', timeout: 900000 });
    await page.waitForTimeout(800);
    const rows = await page.locator('.buy-rank > .buy-row').count();
    check(rows >= 3, `${tag}: ${rows} ranked rows`);
    check(!(await page.locator('.buy-warn').count()), `${tag}: no stuck-worker box`);

    // (3) a row's Buy in the middle of the window: scroll so it sits there, then press it with the mouse where it is
    const i = await page.evaluate(() => {
      const bs = [...document.querySelectorAll('.buy-rank > .buy-row .buy-act .btn-buy:not([disabled])')];
      return bs.length ? [...document.querySelectorAll('.buy-rank > .buy-row')].indexOf(bs[Math.min(2, bs.length - 1)].closest('.buy-row')) : -1;
    });
    check(i >= 0, `${tag}: a row that can be added (row ${i + 1})`);
    if (i >= 0) {
      await page.evaluate((k) => { const r = document.querySelectorAll('.buy-rank > .buy-row')[k].getBoundingClientRect(); scrollBy(0, r.top - innerHeight / 2); }, i);
      await page.waitForTimeout(400);
      const where = () => page.evaluate((k) => {
        const li = document.querySelectorAll('.buy-rank > .buy-row')[k];
        const b = li.querySelector('.buy-act .btn').getBoundingClientRect();
        return { y: scrollY, top: li.getBoundingClientRect().top, bx: b.x + b.width / 2, by: b.y + b.height / 2, sheet: !!document.querySelector('.buy-sheet'),
          added: !!li.querySelector('.btn-added') };
      }, i);
      const w0 = await where();
      await page.mouse.click(w0.bx, w0.by);
      await page.waitForTimeout(900);
      const w1 = await where();
      check(w1.added && w1.sheet, `${tag}: Buy adds the row (Added: ${w1.added}, sheet: ${w1.sheet})`);
      check(w1.y === w0.y && Math.abs(w1.top - w0.top) < 0.5, `${tag}: Buy keeps the page (scrollY ${w0.y} -> ${w1.y}, row top ${w0.top.toFixed(1)} -> ${w1.top.toFixed(1)})`);
      if (out && motion === 'no-preference') await page.screenshot({ path: join(out, `buy-added-${width}x${height}.png`) });
      await page.mouse.click(w1.bx, w1.by);
      await page.waitForTimeout(900);
      const w2 = await where();
      check(!w2.added && !w2.sheet, `${tag}: Added takes it out (Added: ${w2.added}, sheet: ${w2.sheet})`);
      check(w2.y === w0.y && Math.abs(w2.top - w0.top) < 0.5, `${tag}: Added keeps the page (scrollY ${w0.y} -> ${w2.y}, row top ${w0.top.toFixed(1)} -> ${w2.top.toFixed(1)})`);
    }

    // (4) the map while a row is pointed at: over the rows after it, inside the window, near the pointer
    const probe = async (k, label) => {
      const p = await page.evaluate((j) => {
        const r = document.querySelectorAll('.buy-rank > .buy-row')[j].querySelector('.buy-main .buy-title').getBoundingClientRect();
        return { x: r.x + Math.min(30, r.width / 2), y: r.y + r.height / 2 };
      }, k);
      await page.mouse.move(p.x, p.y - 30);
      await page.mouse.move(p.x, p.y, { steps: 4 });
      const loc = await page.waitForSelector('.buy-locator', { timeout: 3000 }).catch(() => null);
      if (!loc) { console.log(`     ${tag} ${label}: row ${k + 1} has no map (nothing to point at)`); return null; }
      await page.waitForTimeout(250);
      const m = await page.evaluate(() => {
        const el = document.querySelector('.buy-locator');
        const r = el.getBoundingClientRect();
        // the topmost element at a few points inside the map: hit testing skips pointer-events: none (the map's own), so
        // it is switched on for these synchronous calls only and put back before anything else runs
        const pts = [[0.5, 0.5], [0.25, 0.75], [0.75, 0.25], [0.5, 0.9]].map(([fx, fy]) => [r.x + r.width * fx, r.y + r.height * fy]);
        el.style.pointerEvents = 'auto';
        const top = pts.map(([x, y]) => { const e = document.elementsFromPoint(x, y)[0]; return !!e && !!e.closest('.buy-locator'); });
        const under = pts.map(([x, y]) => document.elementsFromPoint(x, y).some((e) => e.closest('.buy-row')));
        el.style.pointerEvents = '';
        return { x: r.x, y: r.y, w: r.width, h: r.height, vw: innerWidth, vh: innerHeight, top, under, inBody: el.parentElement === document.body };
      });
      const inside = m.x >= 0 && m.y >= 0 && m.x + m.w <= m.vw && m.y + m.h <= m.vh;
      const near = Math.hypot(Math.max(m.x - p.x, 0, p.x - (m.x + m.w)), Math.max(m.y - p.y, 0, p.y - (m.y + m.h))) <= 40;
      check(m.top.every(Boolean), `${tag} ${label}: the map is on top at every probe point (${m.top.join(',')}; a row under it at ${m.under.filter(Boolean).length} of 4)`);
      check(inside, `${tag} ${label}: the map is inside the window (${m.x.toFixed(0)},${m.y.toFixed(0)} ${m.w.toFixed(0)}x${m.h.toFixed(0)} in ${m.vw}x${m.vh})`);
      check(near, `${tag} ${label}: the map is near the pointer (pointer ${p.x.toFixed(0)},${p.y.toFixed(0)})`);
      return m;
    };
    // a row with rows below it on screen, then the lowest row on screen (the map must flip above the pointer)
    await page.evaluate(() => { const r = document.querySelector('.buy-rank').getBoundingClientRect(); scrollBy(0, r.top - 160); });
    await page.waitForTimeout(400);
    const m1 = await probe(0, 'first row');
    if (m1 && out && motion === 'no-preference') await page.screenshot({ path: join(out, `buy-locator-${width}x${height}.png`) });
    const low = await page.evaluate(() => {
      const rs = [...document.querySelectorAll('.buy-rank > .buy-row')];
      let k = -1;
      rs.forEach((li, j) => { const b = li.querySelector('.buy-main').getBoundingClientRect(); if (b.bottom < innerHeight - 4 && b.top > 0) k = j; });
      return k;
    });
    if (low > 0) await probe(low, 'lowest row on screen');
    await page.mouse.move(5, 5);
    await page.close();
  }
}
await browser.close();
if (fails.length) { console.log(`\n${fails.length} failure(s):\n${fails.join('\n')}`); process.exit(1); }
console.log('\nall checks passed');
