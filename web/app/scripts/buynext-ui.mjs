// Buy next's sheet in a real browser, sampled twice a second: when rows appear, the time left it says, Stop, and that
// going to another sheet and back simulates nothing again.
//   node web/app/scripts/buynext-ui.mjs URL SAVE OUT_PREFIX [cores=8] [full|auto|stop] [cap_s=240]
// (URL: a served dist; OUT_PREFIX: where the screenshots go; auto: opens the sheet 6 s after the save loaded.)
import { chromium } from 'playwright-core';
import { readdirSync, existsSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';
const [base, save, out, cores, mode, cap] = [process.argv[2], process.argv[3], process.argv[4], Number(process.argv[5] ?? 8), process.argv[6] ?? 'full', Number(process.argv[7] ?? 240)];
const cache = join(homedir(), '.cache/ms-playwright');
const d = readdirSync(cache).filter((x) => /^chromium-\d+$/.test(x)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]))[0];
const exe = ['chrome-linux64/chrome', 'chrome-linux/chrome'].map((s) => join(cache, d, s)).find(existsSync);
const b = await chromium.launch({ executablePath: exe, args: ['--disable-gpu'] });
const page = await b.newPage({ viewport: { width: 1440, height: 1000 } });
const log = []; let T = Date.now();
page.on('console', (m) => { if (m.text().startsWith('[buy next]')) log.push([((Date.now() - T) / 1000).toFixed(1), m.text().slice(11)]); });
page.on('pageerror', (e) => log.push(['ERR', String(e)]));
await page.addInitScript((n) => Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => n }), cores);
await page.goto(`${base}/#/start`);
await page.waitForSelector('.drop', { state: 'attached' });
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/);
T = Date.now();
if (mode !== 'auto') await page.evaluate(() => { location.hash = '#/upgrades'; });
else await page.waitForTimeout(6000), await page.evaluate(() => { location.hash = '#/upgrades'; });
await page.waitForSelector('#buy-h');
const snap = () => page.evaluate(() => ({ phase: document.querySelector('.buy-phase')?.textContent ?? '', time: document.querySelector('.live-time-text')?.textContent ?? '',
  rows: document.querySelectorAll('.buy-row').length, first: document.querySelector('.buy-row .buy-label')?.textContent ?? '', working: !!document.querySelector('.buy-working'),
  note: [...document.querySelectorAll('.buy-note')].map((x) => x.textContent).join(' | '), err: document.querySelector('.error')?.textContent ?? '' }));
const marks = {}; let last = '', shot = 0, seen = false;
for (;;) {
  const s = await snap();
  const t = (Date.now() - T) / 1000;
  if (s.working) seen = true;
  if (s.rows && marks.firstRow === undefined) marks.firstRow = t;
  const line = `${s.phase} | ${s.time.replace(/^\d+ s/, '')} | rows ${s.rows} | ${s.first}`;
  if (line !== last) { console.log(`${t.toFixed(1)} ${s.phase} | ${s.time} | rows ${s.rows} | ${s.first}`); last = line; }
  if (shot === 0 && s.rows > 0 && s.working) { shot = 1; await page.screenshot({ path: `${out}-running.png` }); }
  if (mode === 'stop' && s.working && t > 2.5) {
    const t0 = Date.now();
    await page.click('.buy-working .btn');
    await page.waitForSelector('.buy-working', { state: 'detached', timeout: 30000 });
    marks.stopTook = (Date.now() - t0) / 1000; console.log('STOP', JSON.stringify(await snap())); break;
  }
  if (!s.working && (seen || s.rows)) { marks.end = t; console.log('END', s.note, s.err); break; }
  if (t > cap) { console.log('CAP'); break; }
  await page.waitForTimeout(500);
}
if (mode === 'full' || mode === 'auto') {
  // away and back: the result must be there at once, nothing simulated again
  const n0 = log.length;
  await page.evaluate(() => { location.hash = '#/town'; }); await page.waitForTimeout(700);
  await page.evaluate(() => { location.hash = '#/upgrades'; }); await page.waitForSelector('.buy-row', { timeout: 5000 }).catch(() => undefined);
  const s = await snap(); marks.back = { rows: s.rows, working: s.working, newLog: log.length - n0 };
}
const rows = await page.evaluate(() => [...document.querySelectorAll('.buy-rank')].slice(0, 1).flatMap((o) => [...o.querySelectorAll('.buy-row .buy-main')].map((x) => [...x.children].map((c) => c.textContent).join(' ¦ '))));
for (const r of rows) console.log('  ', r);
await page.waitForTimeout(500);
await page.screenshot({ path: `${out}-end.png`, fullPage: true });
await page.click('.buy-row .buy-main').catch(() => undefined); await page.waitForTimeout(400);
await page.screenshot({ path: `${out}-open.png` });
await page.setViewportSize({ width: 390, height: 844 }); await page.waitForTimeout(400); await page.screenshot({ path: `${out}-390.png` });
console.log(JSON.stringify(marks)); for (const l of log) if (!/its town/.test(l[1])) console.log(l.join(' '));
await b.close();
