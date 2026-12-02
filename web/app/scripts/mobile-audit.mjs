// Every sheet at phone and desktop widths: sideways scrolling and tap targets, with screenshots.
//   (cd web/app/dist && python3 -m http.server 8791 --bind 127.0.0.1) &
//   node web/app/scripts/mobile-audit.mjs [http://127.0.0.1:8791] [--widths 360,390,430,1440] [--seconds 5] [--out docs/site-fixes]
// Loads the frozen test save (src/engine/fixtures/town.yankai) through the file input, visits Start, Town, Optimise
// (live, then the proposal's four tabs), Harvest, Apply, Upgrades and Characters. On each it records: the page wider
// than the window (sideways scroll), elements reaching past the right edge, and visible controls smaller than
// 44 x 44 px (WCAG 2.5.5; inline links in running text are exempt). Prints JSON; exit 1 on any problem or page error.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8791';
const widths = flag('--widths', '360,390,430,1440').split(',').map(Number);
const secs = Number(flag('--seconds', '5'));
const out = resolve(root, flag('--out', 'docs/site-fixes'));
const save = join(root, 'web/app/src/engine/fixtures/town.yankai');
const shots = !args.includes('--no-shots');
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

/** In the page: sideways overflow and small tap targets. */
function measure() {
  const W = document.documentElement.clientWidth;
  const sideways = document.documentElement.scrollWidth - W;
  const name = (el) => {
    const id = el.id ? `#${el.id}` : '';
    const cls = typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    const txt = (el.getAttribute('aria-label') || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 40);
    return `${el.tagName.toLowerCase()}${id}${cls}${txt ? ` "${txt}"` : ''}`;
  };
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return false;
    const cs = getComputedStyle(el);
    if (cs.visibility === 'hidden' || cs.display === 'none') return false;
    // inside a scroller that clips it (table wrappers, the sheet tabs) the page does not scroll sideways
    return true;
  };
  const wide = [];
  for (const el of document.querySelectorAll('body *')) {
    const r = el.getBoundingClientRect();
    if (r.right > W + 1 && r.width > 0) {
      // skip children of an element that scrolls or clips on its own
      let p = el.parentElement, clipped = false;
      while (p && p !== document.body) {
        const ox = getComputedStyle(p).overflowX;
        if (ox !== 'visible') { clipped = true; break; }
        p = p.parentElement;
      }
      if (!clipped) wide.push(`${name(el)} right ${Math.round(r.right)}`);
    }
  }
  const small = [];
  const sel = 'a[href], button, input:not([type=hidden]), select, summary, [role=radio], [role=tab], [tabindex]:not([tabindex="-1"])';
  for (const el of document.querySelectorAll(sel)) {
    if (!visible(el) || el.closest('.visually-hidden, [aria-hidden=true]')) continue;
    if (el.matches('.skip')) continue;
    // a transparent keyboard stand-in (the before/after wipe's range): the visible grip is what a finger takes
    if (getComputedStyle(el).opacity === '0') continue;
    // tap targets are a touch-screen rule: the desktop layout is checked for sideways scroll only
    if (innerWidth >= 600) continue;
    // inline links inside a sentence are exempt (WCAG 2.5.5 "inline")
    if (el.tagName === 'A' && el.closest('p, li, dd, td, figcaption') && !el.matches('.btn, .sheet')) continue;
    // the SVG map's buildings are drawn objects, picked from the map or the keyboard; not controls
    if (el.closest('svg')) continue;
    let r = el.getBoundingClientRect();
    // a checkbox or radio inside its label: the label is the target
    if ((el.type === 'checkbox' || el.type === 'radio') && el.closest('label')) r = el.closest('label').getBoundingClientRect();
    // a range slider: its height is the track; the browser's hit area is the element box
    if (r.width < 43.5 || r.height < 43.5) small.push(`${name(el)} ${Math.round(r.width)}x${Math.round(r.height)}`);
  }
  return { sideways, wide: wide.slice(0, 12), small: [...new Set(small)].slice(0, 40), smallCount: small.length };
}

const browser = await chromium.launch({ executablePath: chromePath() });
const report = [];
let bad = 0;
for (const w of widths) {
  const phone = w < 600;
  const ctx = await browser.newContext({ viewport: { width: w, height: phone ? 800 : 900 }, deviceScaleFactor: 1, hasTouch: phone, isMobile: phone });
  await ctx.addInitScript(() => { localStorage.setItem('view', 'map'); localStorage.removeItem('helperToken'); });
  const page = await ctx.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(e.message));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text().slice(0, 300)); });
  const check = async (screen) => {
    await page.waitForTimeout(500);
    const m = await page.evaluate(measure);
    const r = { width: w, screen, ...m };
    report.push(r);
    if (m.sideways > 0 || m.wide.length || m.smallCount) bad++;
    if (shots) await page.screenshot({ path: join(out, `${screen}-${w}.png`), fullPage: true });
  };
  const nav = (r) => page.evaluate((x) => { location.hash = `#/${x}`; }, r);
  await page.goto(`${base}/#/start`);
  await page.waitForSelector('.modes');
  await check('start');
  await page.setInputFiles('input[type=file]', save);
  await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
  await check('town');
  await nav('optimise');
  await page.waitForSelector('.opt-form');
  await check('optimise');
  await page.$eval('.opt-form input[type=range]', (el, s) => { el.value = String(s); el.dispatchEvent(new Event('input', { bubbles: true })); }, secs);
  await page.click('.opt-form button[type=submit]');
  await page.waitForSelector('.live-grid', { timeout: 30000 });
  await page.waitForTimeout(secs * 500);
  await check('optimise-live');
  await page.waitForSelector('.proposal-view', { timeout: (secs + 60) * 1000 });
  await page.waitForTimeout(1500);
  for (const [t, n] of [['Before / after', 'proposal-compare'], ['Step by step', 'proposal-steps'], ['How to aim', 'proposal-aim'], ['Harvest replay', 'proposal-replay']]) {
    await page.click(`.tabs button:has-text("${t}")`);
    await page.waitForTimeout(1200);
    await check(n);
  }
  await page.click('text=Use this layout');
  await page.waitForURL(/#\/town/);
  for (const r of ['harvest', 'apply', 'upgrades', 'characters']) {
    await nav(r);
    await page.waitForTimeout(r === 'harvest' ? 2500 : 800);
    await check(r);
  }
  report.push({ width: w, errors });
  if (errors.length) bad++;
  await ctx.close();
}
await browser.close();
console.log(JSON.stringify(report, null, 1));
process.exit(bad ? 1 : 0);
