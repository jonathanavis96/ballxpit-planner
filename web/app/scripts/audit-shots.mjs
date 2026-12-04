// The request audit on a running site: Town fits 1440x900 with none of the removed bits, the result's tabs and default,
// the before/after handle, Buy next's ranking and labels, the simulated helper's automated run in words, and Buy next
// again after the layout went in.
//   node scripts/audit-shots.mjs BASE_URL OUT_DIR [--search-s 10]
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const [base, out, ...rest] = process.argv.slice(2);
const opt = (k, d) => (rest.includes(k) ? rest[rest.indexOf(k) + 1] : d);
const searchS = opt('--search-s', '10');
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .flatMap((d) => [join(cache, d, 'chrome-linux64/chrome'), join(cache, d, 'chrome-linux/chrome')]).find(existsSync);
const browser = await chromium.launch({ executablePath: exe });
const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 } });
await ctx.addInitScript(() => { localStorage.setItem('playMode', 'auto'); localStorage.setItem('aimMode', 'scripted'); });
const page = await ctx.newPage();
const notes = [];
const note = (k, v) => { notes.push(`${k}: ${typeof v === 'string' ? v : JSON.stringify(v)}`); console.log(k, v); };
let errors = 0, n = 0;
page.on('pageerror', (e) => { errors++; console.error('page error:', e.message); });
page.on('console', (m) => { if (m.type() === 'error') { errors++; console.error('console:', m.text()); } });
const shot = async (name, full = false) => { await page.waitForTimeout(300); await page.screenshot({ path: join(out, `${String(n++).padStart(2, '0')}-${name}.png`), fullPage: full }); };
const step = async (name, f) => { try { await f(); } catch (e) { note(`${name} FAILED`, e.message.split('\n')[0]); } };
const text = () => page.evaluate(() => document.body.innerText);
const has = async (re) => re.test(await text());

await step('town', async () => {
  await page.goto(`${base}/?helper=demo#/start`);
  await page.waitForTimeout(2000);
  await page.setInputFiles('input[type=file]', resolve(here, '../src/data/demo-town.yankai'));
  await page.waitForFunction(() => location.hash === '#/town', null, { timeout: 40000 });
  await page.waitForTimeout(6000);
  await shot('town');
  note('7 town page scrolls (scrollHeight - innerHeight px)', await page.evaluate(() => document.scrollingElement.scrollHeight - innerHeight));
  note('7 "layout rules not met" shown', await has(/layout rules not met/i));
  note('7 "select a building" shown', await has(/select a building/i));
  note('7 "Simulating at N fps" line', (await text()).match(/Simulating at[^\n]*/)?.[0] ?? 'absent');
  await page.locator('summary', { hasText: 'What the score counts' }).click();
  await page.waitForTimeout(500);
  note('7 harvests-per-hour input present', await page.evaluate(() => [...document.querySelectorAll('input')].some((i) => /harvest/i.test(i.closest('label')?.innerText ?? ''))));
  await shot('town-score-counts', true);
});

await step('search', async () => {
  await page.evaluate(() => { location.hash = '#/optimise'; });
  await page.waitForSelector('.search-go');
  await page.$eval('.opt-form input[type=range]', (el, v) => { el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); }, searchS);
  await page.click('.search-go');
  await page.waitForTimeout(4000);
  await shot('searching');
  await page.waitForSelector('.proposal-title h1', { timeout: 240000 });
  await page.waitForTimeout(1500);
  await shot('result-0s');
  const tabs = await page.$$eval('[role=tab]', (ts) => ts.map((t) => `${t.textContent.trim()}${t.getAttribute('aria-selected') === 'true' ? ' (selected)' : ''}`));
  note('2 result tabs, in order', tabs);
  note('result headline', await page.$eval('.proposal-title h1', (h) => h.textContent));
  note('result strip', await page.$eval('.stat-strip', (e) => e.innerText.replace(/\s+/g, ' ').slice(0, 200)));
  const counters = () => page.evaluate(() => [...document.querySelectorAll('.replay-stats, .replay dl, dl')].map((d) => d.innerText.replace(/\s+/g, ' ')).join(' | ').slice(0, 300));
  const c1 = await counters();
  await page.waitForTimeout(3000);
  const c2 = await counters();
  await shot('result-3s');
  note('2 replay counters move while it plays', c1 !== c2);
});

await step('before-after', async () => {
  await page.getByRole('tab', { name: /Before/ }).first().click();
  await page.waitForTimeout(1500);
  await shot('before-after');
  note('1 before/after handle box (px)', await page.evaluate(() => {
    const h = document.querySelector('.compare-handle');
    if (!h) return 'no .compare-handle';
    const r = h.getBoundingClientRect(), cs = getComputedStyle(h);
    return { w: Math.round(r.width), h: Math.round(r.height), animation: cs.animationName, line: getComputedStyle(h, '::before').width };
  }));
});

const buyNext = async (tag) => {
  await page.evaluate(() => { location.hash = '#/upgrades'; });
  await page.waitForTimeout(25000);
  await shot(`buynext-${tag}`);
  await shot(`buynext-${tag}-full`, true);
  const t = await text();
  note(`3 buy next (${tag}) rank switch`, (t.match(/Rank by[^\n]*\n?[^\n]*/)?.[0] ?? 'absent').replace(/\n/g, ' / '));
  note(`3 buy next (${tag}) "Helper aims" label`, /Helper aims/.test(t));
  note(`3 buy next (${tag}) "Re-layout first"`, (t.match(/Re-layout first[^\n]*/)?.[0]) ?? 'absent');
  note(`4 buy next (${tag}) Farm rows`, t.split('\n').filter((l) => /Farm/.test(l)).slice(0, 6));
  note(`3 buy next (${tag}) Granite Slab rows`, t.split('\n').filter((l) => /Granite/.test(l)).slice(0, 6));
  note(`5 gold per run control`, await page.evaluate(() => {
    const r = [...document.querySelectorAll('input')].find((i) => /gold/i.test(i.closest('label, div, section')?.innerText ?? '') && (i.type === 'range' || i.type === 'number'));
    return r ? { type: r.type, min: r.min, max: r.max, value: r.value } : 'none found';
  }));
};
await step('buynext-before', () => buyNext('before-apply'));

await step('automated-run', async () => {
  await page.evaluate(() => { location.hash = '#/optimise'; });
  await page.waitForTimeout(2500);
  // the demo opens in Manual: accept the layout, switch to Fully automated on Apply, then press its Harvest now
  const send = page.getByRole('button', { name: /Send to game and harvest/ }).first();
  if (await send.count()) await send.click({ timeout: 8000 });
  else {
    await page.getByRole('button', { name: /Put it in my save file/ }).first().click({ timeout: 8000 });
    await page.waitForTimeout(2500);
    await page.getByRole('button', { name: /Switch to Fully automated/ }).first().click({ timeout: 8000 });
    await page.waitForTimeout(1500);
    await shot('apply-auto');
    await page.locator('main').getByRole('button', { name: /^Send to game and harvest$|^Harvest now$/ }).first().click({ timeout: 8000 });
  }
  await page.waitForTimeout(3000);
  await shot('apply-question');
  note('apply figures (after the switch to Fully automated)', (await text()).match(/\d+ of \d+ buildings move[^\n]*/)?.[0] ?? 'absent');
  const yes = page.locator('main').getByRole('button', { name: /^Yes, send and harvest|^Yes, harvest/ }).first();
  note('6 question button', await yes.textContent());
  await yes.click({ timeout: 8000 });
  const seen = new Set();
  for (let i = 0; i < 30; i++) {
    await page.waitForTimeout(2000);
    const t = await text();
    const run = await page.evaluate(() => [...document.querySelectorAll('.job, .hj, .harvest-job, [class*=job], [class*=run]')].map((e) => e.innerText).join('\n'));
    for (const l of (run || t).split('\n')) if (l.trim() && l.length < 160) seen.add(l.trim());
    if (i % 3 === 0) await shot(`run-${i}`);
    if (/\bDone\b|Harvest finished|came in/i.test(t) && i > 3) break;
  }
  await shot('run-end');
  note('6 run lines seen', [...seen]);
});

await step('buynext-after', () => buyNext('after-apply'));

writeFileSync(join(out, 'notes.txt'), notes.join('\n') + `\nconsole/page errors: ${errors}\n`);
await browser.close();
console.log(`console/page errors: ${errors}`);
