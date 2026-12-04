// Walk Try the demo end to end in a browser and screenshot each step, with no save file:
//   python3 -m http.server 8792 --bind 127.0.0.1 --directory web/app/dist
//   node web/app/scripts/demo-shots.mjs [http://127.0.0.1:8792] [--width 1440] [--out docs/site-demo]
//   [--mode manual|auto]
// Start -> Try the demo -> Town -> Optimise (live search, then the proposal) -> Harvest replay -> Before/after ->
// Step by step -> Apply. Manual: what the save writer would write. Fully automated (the mode card picked before
// Try the demo): Apply with the simulated helper, Send to game, each step it shows.
// Prints JSON timings; exits 1 on a page error, a console error, or a request that is not a file of the site.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const arg = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8792';
const width = Number(arg('--width', '1440'));
const mode = arg('--mode', 'manual');
const out = resolve(root, arg('--out', 'docs/site-demo'));
mkdirSync(out, { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const mobile = width < 600;
const ctx = await browser.newContext({ viewport: { width, height: mobile ? 844 : 900 }, deviceScaleFactor: mobile ? 2 : 1, hasTouch: mobile, acceptDownloads: true });
const page = await ctx.newPage();
const errors = [];
const foreign = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text()}`); });
page.on('request', (r) => {
  const u = r.url();
  if (!u.startsWith(base) && !u.startsWith('blob:') && !u.startsWith('data:')) foreign.push(u);
});
const res = { width, mode };
const shot = async (name) => {
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.waitForTimeout(400);
  await page.screenshot({ path: join(out, `demo-${name}-${mode}-${width}.png`), fullPage: !mobile || name === 'start' });
};
const next = async () => { await page.click('.demo-actions button'); };
const overflow = async (name) => {
  const w = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (w > 0) (res.sidewaysScroll ??= []).push(`${name}: ${w}px`);
};

await page.goto(`${base}/#/start`);
await page.waitForSelector('.demo-cta button');
res.noTypedDemo = !(await page.textContent('.modes'))?.includes('type demo');
if (mode === 'auto') await page.click('.mode:has(#m2-h) .mode-head');
await shot('start');
const t0 = Date.now();
await page.click('.demo-cta button');
await page.waitForURL(/#\/town/);
await page.waitForSelector('.demo-tour');
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
res.townMs = Date.now() - t0;
await overflow('town');
await shot('1-town');

// Optimise: the walk-through starts the search; screenshot the live stats part way, then the proposal
const t1 = Date.now();
await next();
await page.waitForURL(/#\/optimise/);
await page.waitForSelector('.live-time', { timeout: 30000 });
await page.waitForTimeout(5000);
await shot('2-optimise-live');
await page.waitForSelector('.proposal-view', { timeout: 300000 });
res.searchMs = Date.now() - t1;
res.proposal = (await page.textContent('.proposal-title h1'))?.replace(/\s+/g, ' ').trim();
await overflow('proposal');
await shot('2-optimise-done');

await next(); // harvest replay, with its counter
await page.waitForFunction(() => !/Simulating both harvests/.test(document.querySelector('.stage')?.textContent ?? ''), null, { timeout: 120000 });
await page.waitForTimeout(2500);
await overflow('harvest');
await shot('3-harvest');
await next(); // before / after
await page.waitForTimeout(800);
await shot('4-compare');
await next(); // step by step
await page.waitForTimeout(1500);
await overflow('steps');
await shot('5-steps');
await next(); // apply
await page.waitForURL(/#\/apply/);
await page.waitForSelector('.apply-plan table', { timeout: 60000, state: 'attached' });
res.apply = (await page.textContent('.apply-plan p'))?.replace(/\s+/g, ' ').trim().slice(0, 160);
await overflow('apply');
await shot('6-apply');

if (mode === 'auto') {
// Fully automated: the simulated helper sends it, step by step
await page.waitForSelector('.apply-helper', { timeout: 30000 });
await page.click('.apply-helper button:has-text("Send to game")');
await page.click('.apply-helper button:has-text("Yes, send it")');
await page.waitForSelector('.job-steps li.is-ok', { timeout: 20000 });
await page.waitForTimeout(1200);
await shot('6-apply-sending');
await page.waitForFunction(() => /done/.test(document.querySelector('.job h3')?.textContent ?? ''), null, { timeout: 30000 });
res.autoSteps = await page.$$eval('.job-steps li', (ls) => ls.map((l) => l.textContent.replace(/\s+/g, ' ').trim()));
await shot('6-apply-sent');
}

// leaving the demo puts the sample town away
await page.click('.demo-tools button:has-text("Leave the demo")');
await page.waitForURL(/#\/start/);
res.leftDemo = !(await page.$('.demo-tour')) && !!(await page.$('.drop'));

res.errors = errors;
res.foreign = foreign;
console.log(JSON.stringify(res, null, 1));
await browser.close();
process.exit(errors.length || foreign.length || res.sidewaysScroll ? 1 : 0);
