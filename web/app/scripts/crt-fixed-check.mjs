// The CRT look must not move anything placed against the viewport. A `filter` (or transform, backdrop-filter,
// perspective, contain, will-change of those) on an ancestor makes that ancestor the containing block of its
// `position: fixed` descendants, so the Town map's hover card (placed at the pointer's clientX/clientY) would slide
// by the page's scroll. Against a built app on a static server:
//   python3 -m http.server 8793 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/crt-fixed-check.mjs http://127.0.0.1:8793 [--save PATH] [--out DIR]
// For each width (390, 1440) and CRT off and on: load the save, open the Town map, scroll the page, hover a building,
// and check the hover card sits next to the pointer (flipped where it would run off) and inside the viewport; then check that no `position: fixed`
// element on the page has an ancestor that captures it. Screenshots with CRT on go to OUT (default docs/site-intro).
// Exits 1 on any failure, console error or page error.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const opt = (k) => (args.includes(k) ? args[args.indexOf(k) + 1] : undefined);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const out = resolve(root, opt('--out') ?? 'docs/site-intro');
// the save lives outside git; a worktree falls back to the main checkout's copy
const save = [opt('--save'), join(root, 'data/raw/save/meta1.yankai'), resolve(root, '../ballxpit/data/raw/save/meta1.yankai')]
  .find((p) => p && existsSync(p));
if (!save) { console.error('no save file: pass --save PATH'); process.exit(2); }
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const failures = [];
const errors = [];
const report = {};
for (const width of [390, 1440]) {
  for (const crt of [false, true]) {
    const tag = `${width}-crt-${crt ? 'on' : 'off'}`;
    const r = (report[tag] = {});
    // a short viewport so the Town sheet always scrolls
    const ctx = await browser.newContext({ viewport: { width, height: width < 600 ? 700 : 640 }, deviceScaleFactor: width < 600 ? 2 : 1 });
    await ctx.addInitScript((on) => { localStorage.setItem('view', 'map'); localStorage.removeItem('helperToken'); localStorage.setItem('crt', on ? 'on' : 'off'); }, crt);
    const page = await ctx.newPage();
    page.on('pageerror', (e) => errors.push(`${tag}: ${e.message}`));
    page.on('console', (m) => { if (m.type() === 'error') errors.push(`${tag} console: ${m.text().slice(0, 400)}`); });
    await page.goto(`${base}/#/start`);
    await page.setInputFiles('input[type=file]', save);
    await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
    await page.evaluate(() => { location.hash = '#/town'; });
    await page.waitForSelector('.map svg g.bld[role=button]', { timeout: 30000 });
    await page.waitForTimeout(700); // the sheet's rise-in animation
    r.crt = await page.evaluate(() => document.documentElement.classList.contains('crt'));
    if (r.crt !== crt) failures.push(`${tag}: CRT class is ${r.crt}`);

    // scroll so the map's top sits near the top of the viewport (the page must actually scroll)
    await page.evaluate(() => {
      const m = document.querySelector('.map svg').getBoundingClientRect();
      window.scrollTo(0, Math.max(120, scrollY + m.top - 80));
    });
    await page.waitForTimeout(200);
    r.scrollY = await page.evaluate(() => Math.round(scrollY));
    if (r.scrollY < 50) failures.push(`${tag}: the page did not scroll (scrollY ${r.scrollY})`);

    // the building nearest the top left of what is on screen, so the card has room to its lower right
    const target = await page.evaluate(() => {
      let best = null;
      for (const g of document.querySelectorAll('.map svg g.bld[role=button]')) {
        const b = g.getBoundingClientRect();
        const x = b.left + b.width / 2, y = b.top + b.height / 2;
        if (b.width < 4 || b.height < 4 || x < 4 || y < 70 || x > innerWidth - 4 || y > innerHeight - 4) continue;
        if (!g.contains(document.elementFromPoint(x, y))) continue; // behind the sticky header
        const d = x + y;
        if (!best || d < best.d) best = { d, x: Math.round(x), y: Math.round(y), label: g.getAttribute('aria-label') };
      }
      return best;
    });
    if (!target) { failures.push(`${tag}: no building on screen to hover`); await ctx.close(); continue; }
    r.target = target;
    await page.mouse.move(target.x - 1, target.y - 1);
    await page.mouse.move(target.x, target.y);
    await page.waitForSelector('.hovercard', { timeout: 5000 }).catch(() => null);
    const card = await page.locator('.hovercard').boundingBox();
    if (!card) { failures.push(`${tag}: no hover card`); await ctx.close(); continue; }
    r.card = { x: Math.round(card.x), y: Math.round(card.y), w: Math.round(card.width), h: Math.round(card.height) };
    const vp = await page.evaluate(() => ({ width: document.documentElement.clientWidth, height: innerHeight }));
    // the card goes 14 px to the lower right of the pointer, or flips to the other side where it would run off the
    // screen, and stays 4 px inside it (MapView hoverCardPos)
    const place = (p, size, room) => { let v = p + 14; if (v + size > room - 4) v = p - 14 - size; return Math.max(4, Math.min(v, room - 4 - size)); };
    const want = { x: place(target.x, card.width, vp.width), y: place(target.y, card.height, vp.height) };
    const dx = card.x - want.x, dy = card.y - want.y;
    r.offset = { dx: Math.round(dx), dy: Math.round(dy) };
    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) failures.push(`${tag}: hover card is ${Math.round(dx)},${Math.round(dy)} px from where the pointer puts it (pointer ${target.x},${target.y})`);
    if (card.x < 0 || card.y < 0 || card.x + card.width > vp.width + 1 || card.y + card.height > vp.height + 1)
      failures.push(`${tag}: hover card ${JSON.stringify(r.card)} is not inside the ${vp.width}x${vp.height} viewport`);

    // every fixed element on the page (and the hover card in particular): no ancestor may capture it
    r.captured = await page.evaluate(() => {
      const caps = (s) => (s.filter && s.filter !== 'none' ? 'filter' : null) || (s.transform && s.transform !== 'none' ? 'transform' : null)
        || (s.backdropFilter && s.backdropFilter !== 'none' ? 'backdrop-filter' : null) || (s.perspective && s.perspective !== 'none' ? 'perspective' : null)
        || (/paint|layout|strict|content/.test(s.contain ?? '') ? 'contain' : null)
        || (/transform|filter|perspective/.test(s.willChange ?? '') ? 'will-change' : null);
      const name = (e) => `${e.tagName.toLowerCase()}${e.className && typeof e.className === 'string' ? '.' + e.className.trim().split(/\s+/).join('.') : ''}`;
      const found = [];
      for (const e of document.querySelectorAll('body *')) {
        if (getComputedStyle(e).position !== 'fixed') continue;
        for (let a = e.parentElement; a && a !== document.documentElement; a = a.parentElement) {
          const why = caps(getComputedStyle(a));
          if (why) { found.push(`${name(e)} inside ${name(a)} (${why})`); break; }
        }
      }
      return found;
    });
    for (const c of r.captured) failures.push(`${tag}: fixed element captured: ${c}`);
    if (crt) await page.screenshot({ path: join(out, `crt-hovercard-${width}.png`) });
    await ctx.close();
  }
}
await browser.close();
console.log(JSON.stringify({ save, report, failures, errors }, null, 1));
console.log(failures.length || errors.length ? `FAIL: ${failures.length} failures, ${errors.length} errors` : 'PASS');
if (failures.length || errors.length) process.exit(1);
