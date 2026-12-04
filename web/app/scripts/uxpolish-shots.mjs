// Start page, Apply sheet (demo, Fully automated, simulated helper) and a running harvest's hands-off card, at a width.
//   node scripts/uxpolish-shots.mjs [BASE] [--width 1440] [--out DIR]
// Exits 1 on a page or console error or sideways scroll.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const arg = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const width = Number(arg('--width', '1440'));
const out = resolve(arg('--out', 'uxpolish-shots'));
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .flatMap((d) => [join(cache, d, 'chrome-linux64/chrome'), join(cache, d, 'chrome-linux/chrome')]).find(existsSync);
const browser = await chromium.launch({ executablePath: exe });
const mobile = width < 600;
const ctx = await browser.newContext({ viewport: { width, height: mobile ? 844 : 900 }, deviceScaleFactor: mobile ? 2 : 1, hasTouch: mobile });
const page = await ctx.newPage();
const errors = [];
const res = { base, width };
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
page.on('console', (m) => { if (m.type() === 'error') errors.push(`console: ${m.text()}`); });
const shot = async (name, full = false) => {
  const w = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (w > 0) (res.sidewaysScroll ??= []).push(`${name}: ${w}px`);
  await page.screenshot({ path: join(out, `ux-${width}-${name}.png`), fullPage: full });
};

await page.goto(`${base}/#/start`);
await page.waitForSelector('.hero-cta');
await page.waitForTimeout(1200);
res.heroButtons = await page.$$eval('.hero-cta > *', (els) => els.map((e) => `${e.className.split(' ').find((c) => c.startsWith('hero-') || c.startsWith('demo')) ?? e.tagName}:${Math.round(e.getBoundingClientRect().left)},${Math.round(e.getBoundingClientRect().top)}`));
await shot('1-start');

// the demo in Fully automated: the simulated helper
await page.goto(`${base}/?helper=demo#/start`);
await page.waitForSelector('.demo-cta button');
await page.click('.demo-cta button');
await page.waitForURL(/#\/town/, { timeout: 120000 });
await page.waitForTimeout(1500);
const auto = page.getByRole('button', { name: /^Fully automated$/ }).first();
if (await auto.isVisible().catch(() => false)) await auto.click();
await page.waitForTimeout(800);
await page.evaluate(() => { location.hash = '#/optimise'; });
await page.waitForSelector('.search-go', { timeout: 60000 });
await page.click('.search-go');
await page.waitForSelector('.proposal-view', { timeout: 300000 });
await page.waitForTimeout(1500);
// the result's Step by step: does it play by itself?
await page.getByRole('tab', { name: /Step by step/ }).first().click();
await page.waitForTimeout(400);
const c0 = await page.textContent('.guide-count').catch(() => null);
await page.waitForTimeout(4000);
const c1 = await page.textContent('.guide-count').catch(() => null);
res.stepsAutoplay = { atOpen: c0?.trim(), after4s: c1?.trim() };
await shot('2-steps');
// accept and go to Apply
const use = page.locator('.proposal-head .btn-primary, .proposal-actions .btn-primary').first();
await use.click({ timeout: 8000 }).catch(() => undefined);
await page.waitForTimeout(1200);
await page.evaluate(() => { location.hash = '#/apply'; });
await page.waitForSelector('.apply', { timeout: 30000 });
await page.waitForTimeout(3000);
await shot('3-apply');
await shot('3-apply-full', true);
// the hand steps: the first three listed, and the guide plays by itself once in view
await page.locator('.apply-hand .guide').scrollIntoViewIfNeeded().catch(() => undefined);
await page.waitForTimeout(500);
const a0 = await page.textContent('.apply-hand .guide-count').catch(() => null);
await page.waitForTimeout(4000);
const a1 = await page.textContent('.apply-hand .guide-count').catch(() => null);
res.applySteps = { listed: await page.$$eval('.apply-hand .step-list > li', (ls) => ls.map((l) => l.textContent?.trim().slice(0, 40))), atView: a0?.trim(), after4s: a1?.trim() };
await shot('3-apply-hand');
await page.evaluate(() => scrollTo(0, 0));
// a harvest, simulated: the hands-off card part way (a result's "Send to game and harvest" may have opened the question)
const yes = page.locator('.harvest-now .confirm .btn-primary');
if (!(await yes.isVisible().catch(() => false))) await page.locator('.harvest-now .hn-act .btn-primary').click().catch(() => undefined);
if (await yes.isVisible().catch(() => false)) {
  await yes.click();
  await page.waitForSelector('.hands-off', { timeout: 20000 }).catch(() => undefined);
  await page.waitForTimeout(2500);
  res.handsOff = (await page.textContent('.hands-off').catch(() => ''))?.replace(/\s+/g, ' ').slice(0, 300);
  await page.locator('.hands-off').first().scrollIntoViewIfNeeded().catch(() => undefined);
  await shot('4-handsoff');
}
res.errors = errors;
console.log(JSON.stringify(res, null, 1));
await browser.close();
process.exit(errors.length || res.sidewaysScroll ? 1 : 0);
