// The demo's step buttons keep the page where it is. In a browser:
//   python3 -m http.server 8792 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/demo-scroll-check.mjs [http://127.0.0.1:8792]
// Try the demo, then before every Next and Back the page is scrolled down as far as that button
// stays in view below the masthead; after the click the page must stay exactly where it was (or as far down as a
// shorter sheet goes, or went at its shortest while it loaded: a page that once fits the window puts the browser at
// the top, so on such a step an app's own scroll to the top cannot be told from that reset). Only on a phone may the
// search step bring its live stats into view, when they are wholly off screen. Then, with the page at the top, Next and Back: the page must stay at the top.
// Before the fix the search step moved the page down to its live stats on a desktop too (74 -> 123 at 1440x900), and
// opening Step by step moved the page down to its list (the list's scrollIntoView moved the page as well as the list).
// Last, on Step by step, the player's "next step" button 14 times: the list follows the current move, the page stays.
// VIEWPORTS=1440x650,... overrides the window sizes.
// Prints JSON; exits 1 when a step moves the page, on a page error, or a console error.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

const base = process.argv.slice(2).find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8792';
function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const res = { runs: [] };
for (const [width, height] of (process.env.VIEWPORTS ?? '2560x1300,1440x900,1080x960,390x844,360x740').split(',').map((v) => v.split('x').map(Number))) {
  const page = await browser.newPage({ viewport: { width, height } });
  const phone = width <= 560;
  const errors = [];
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text()}`); });
  await page.goto(`${base}/#/start`);
  await page.click('.demo-cta button');
  await page.waitForSelector('.demo-tour');
  const steps = [];
  /** Click the button where it is on screen, with the mouse, as a person would. page.click would first scroll a
   *  button that is off screen or under the sticky masthead into view, which is itself a page move. Throws if the
   *  button is not the thing under its own middle. */
  const press = async (selector) => {
    const at = await page.evaluate((sel) => {
      const el = document.querySelector(sel);
      const r = el.getBoundingClientRect();
      const x = r.left + r.width / 2, y = r.top + r.height / 2;
      const hit = document.elementFromPoint(x, y);
      return { x, y, ok: !!hit && (hit === el || el.contains(hit)), what: hit?.className ?? '' };
    }, selector);
    if (!at.ok) throw new Error(`${selector} is covered (by ${at.what}) or off screen at ${at.x},${at.y}`);
    await page.mouse.click(at.x, at.y);
  };
  /** Scroll down as far as the button allows, click it, and see where the page ends up. `own`: on a phone this step
   *  may bring its part into view (the search's live stats), but not to the top. */
  const step = async (label, selector, { own = false } = {}) => {
    // the button just below the sticky masthead: as far down as the page goes with it still in view and clickable
    const before = await page.evaluate((sel) => {
      const top = document.querySelector('.masthead').getBoundingClientRect().bottom;
      const b = document.querySelector(sel).getBoundingClientRect();
      scrollTo(0, Math.max(0, scrollY + b.top - top - 8));
      return scrollY;
    }, selector);
    await page.waitForTimeout(250);
    const at = await page.evaluate(() => scrollY);
    // the shortest the page gets while the next sheet loads: a page no taller than the window puts any browser at the top
    // and whether the page ever went higher than it had to: above where it was, or above the shortest the page had been so
    // far (a scroll to the top by the app, not the browser's reset on a page that once fitted the window)
    await page.evaluate((at) => {
      const w = window; w.__least = Infinity; w.__drop = false;
      const gen = w.__gen = (w.__gen ?? 0) + 1; // a step's sampler stops when the next step starts its own
      const t0 = performance.now();
      const f = () => {
        if (w.__gen !== gen) return;
        const range = document.documentElement.scrollHeight - innerHeight;
        w.__least = Math.min(w.__least, range);
        if (scrollY < Math.min(at, Math.max(0, w.__least)) - 1) w.__drop = true;
        if (performance.now() - t0 < 4000) requestAnimationFrame(f);
      };
      requestAnimationFrame(f);
    }, at);
    await press(selector);
    await page.waitForTimeout(own ? 1500 : 3500);
    const [after, most, least, drop, hidden] = await page.evaluate(() => {
      // a heading under the sticky masthead: on screen by the window's edges, but covered
      const top = document.querySelector('.masthead').getBoundingClientRect().bottom;
      const h = document.getElementById('prog-h')?.getBoundingClientRect();
      return [scrollY, document.documentElement.scrollHeight - innerHeight, window.__least, window.__drop, !!h && h.bottom > 0 && h.top < top - 1];
    });
    // where it was, or as far down as a shorter sheet now goes (or went, at its shortest while loading); never the top
    // (a numbered step sits right under the masthead on a desktop: clicked with the page at the top, it must stay there)
    const ok = (own && phone) ? (after > 0 || at === 0) && !hidden
      : Math.abs(after - Math.min(at, most)) <= 1 || (!drop && Math.abs(after - Math.min(at, Math.max(0, least))) <= 1);
    steps.push({ label, at, after, most, least, drop, hidden, ok, hash: await page.evaluate(() => location.hash), asked: before });
  };
  // the walk-through moves with Back / Next only (one nav bar: the masthead's sheets; no numbered steps of its own)
  const next = '.demo-actions .btn:last-child';
  const back = '.demo-actions .btn:first-child:not(:last-child)';
  await step('Next: Optimise (search)', next, { own: true });
  await page.waitForSelector('.proposal-view', { timeout: 300000 });
  await step('Next: Before / after', next);
  await step('Next: Step by step', next);
  await step('Next: Harvest replay', next);
  await step('Next: Apply', next);
  for (let k = 0; k < 3; k++) await step('Back', back);
  // with the page at the top, as a player clicks them: Back to the first step, then Next and Back
  const top = async (label, selector) => {
    await page.evaluate(() => scrollTo(0, 0));
    await page.waitForTimeout(250);
    await press(selector);
    await page.waitForTimeout(3500);
    const after = await page.evaluate(() => scrollY);
    steps.push({ label: `${label}, page at the top`, at: 0, after, most: null, ok: after === 0, hash: await page.evaluate(() => location.hash) });
  };
  // Back to step 1 (the first step has no Back)
  while (await page.locator(back).count()) await top('Back', back);
  await top('Next', next);
  await top('Next', next);
  await top('Back', back);
  // Step by step, as in a player's recording (a 1080-wide window): the player's "next step" button, again and again.
  // The current move must come into view inside the list, which scrolls by itself, and the page must not move.
  // to Step by step: back to step 1, then Next until its list shows (lib/demo.ts DEMO_STEPS: the fifth step)
  while (await page.locator(back).count()) { await press(back); await page.waitForTimeout(800); }
  for (let k = 0; k < 5 && !(await page.locator('.step-list li.is-active').count()); k++) { await press(next); await page.waitForTimeout(1500); }
  await page.waitForSelector('.step-list li.is-active', { timeout: 15000 });
  // the player's buttons in view, as the player has them before pressing one (else the click itself would scroll)
  await page.evaluate(() => {
    const b = document.querySelector('.guide .guide-next').getBoundingClientRect();
    scrollTo(0, Math.max(0, scrollY + b.top - innerHeight / 2));
  });
  await page.waitForTimeout(500);
  const play = { before: await page.evaluate(() => scrollY), pages: [], listTop: 0, activeShown: false };
  for (let k = 0; k < 14; k++) {
    await press('.guide .guide-next');
    await page.waitForTimeout(700);
    play.pages.push(await page.evaluate(() => scrollY));
  }
  Object.assign(play, await page.evaluate(() => {
    const list = document.querySelector('.step-list'), li = list.querySelector('li.is-active');
    const l = list.getBoundingClientRect(), r = li.getBoundingClientRect();
    return { listTop: list.scrollTop, activeShown: r.top >= l.top - 1 && r.bottom <= l.bottom + 1 };
  }));
  play.ok = play.pages.every((y) => y === play.before) && play.activeShown && play.listTop > 0;
  steps.push({ label: 'Step by step: next step x14', at: play.before, after: play.pages.at(-1), most: null, ok: play.ok, play });
  res.runs.push({ width, height, steps, errors });
  await page.close();
}
await browser.close();
res.pass = res.runs.every((r) => r.steps.every((s) => s.ok) && !r.errors.length);
console.log(JSON.stringify(res, null, 1));
process.exit(res.pass ? 0 : 1);
