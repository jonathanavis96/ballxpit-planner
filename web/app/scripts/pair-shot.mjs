// End-to-end check of the one-click helper against the fake helper (never a real game):
//   python3 -m helper fake --port 8799 --site http://127.0.0.1:4179/     (prints a one-time pairing link)
//   npx vite preview --port 4179 --strictPort --host 127.0.0.1
//   node scripts/pair-shot.mjs [siteURL] [helperPort]
// For each width: the start screen before connecting, then the helper's link (#pair=<code>&port=N) opens the page
// connected, the code is gone from the address bar, and the same link a second time is refused.
// Screenshots go to docs/site-helper/.
import { chromium } from 'playwright-core';
import { createHmac, randomBytes } from 'node:crypto';
import { existsSync, mkdirSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
const site = (process.argv[2] ?? 'http://127.0.0.1:4179/').replace(/\/?$/, '/');
const port = Number(process.argv[3] ?? 8799);
const token = process.env.HELPER_TOKEN ?? 'fake-token';
const out = join(root, 'docs/site-helper');
mkdirSync(out, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse()
  .map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);

// a fresh one-time code from the running helper, through the handshake a second double-click uses
// (helper/server.py Pairing.hello: each side proves it knows the token without sending it)
const prove = (role, c) => createHmac('sha256', token).update(`${role}|${c}`).digest('hex');
async function newCode() {
  const post = async (path, body) => {
    const r = await fetch(`http://127.0.0.1:${port}${path}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) throw new Error(`${path}: ${r.status}`);
    return r.json();
  };
  const challenge = randomBytes(18).toString('base64url');
  const hello = await post('/api/hello', { challenge });
  if (hello.proof !== prove('helper', challenge)) throw new Error('the helper failed the handshake');
  return (await post('/api/pair/new', { nonce: hello.nonce, proof: prove('client', hello.nonce) })).code;
}
const fail = (msg) => { console.error('FAIL:', msg); process.exitCode = 1; };

const browser = await chromium.launch({ executablePath: exe });
for (const width of [390, 1440]) {
  const ctx = await browser.newContext({ viewport: { width, height: 900 }, colorScheme: 'dark' });
  const page = await ctx.newPage();
  const errors = [];
  const expected = []; // the deliberate second use of a code is answered 401, which the browser logs
  page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page.on('console', (m) => { if (m.type() === 'error') (m.text().includes('401') ? expected : errors).push(m.text()); });

  // 1. not connected yet: the download button, the manual way folded away
  await page.goto(`${site}#/start`);
  await page.evaluate(() => { localStorage.clear(); localStorage.setItem('theme', 'dark'); });
  await page.reload();
  const dl = page.locator('a:has-text("Download the helper")');
  await dl.waitFor();
  const href = await dl.getAttribute('href');
  const dlAttr = await dl.getAttribute('download');
  if (href !== '/download/ballxpit-helper.exe' || dlAttr !== 'ballxpit-helper.exe') fail(`download link ${href} download=${dlAttr}`);
  const head = await fetch(new URL(href, site), { method: 'HEAD' });
  console.log(`${width}px download link: ${href} -> ${head.status} ${head.headers.get('content-length')} bytes`);
  const box = await dl.boundingBox();
  if (box.height < 44) fail(`download button is ${box.height}px tall`);
  await page.locator('article.mode').nth(1).scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(out, `start-helper-download-${width}.png`), fullPage: width > 400 });
  await page.click('summary:has-text("Paste a token")');
  await page.locator('.helper-manual').scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(out, `start-helper-manual-${width}.png`), fullPage: width > 400 });

  // 2. the link the helper opens: connected, code cleared from the address bar
  const code = await newCode();
  const link = `${site}#pair=${code}&port=${port}`;
  await page.goto('about:blank'); // a fresh load, as from the helper, not a hash change in the open page
  await page.goto(link);
  await page.waitForSelector('.helper-on', { timeout: 15000 });
  const url = page.url();
  if (url.includes('pair=') || url.includes(code)) fail(`code still in the address bar: ${url}`);
  const stored = await page.evaluate(() => ({ token: localStorage.getItem('helperToken'), port: localStorage.getItem('helperPort'), mode: localStorage.getItem('playMode') }));
  if (stored.token !== token || stored.port !== String(port) || stored.mode !== 'auto') fail(`stored ${JSON.stringify(stored)}`);
  console.log(`${width}px paired: ${await page.textContent('.helper-on p')} | url ${url}`);
  await page.locator('.helper-on').scrollIntoViewIfNeeded();
  await page.screenshot({ path: join(out, `start-helper-connected-${width}.png`), fullPage: width > 400 });

  // the connection works for real: load the save through it
  await page.click('text=Load the save from the game');
  await page.waitForURL(/#\/town/, { timeout: 30000 });
  console.log(`${width}px loaded the save from the fake helper: ${page.url()}`);

  // 3. the same link again (a copy from history): refused, with a way out
  const page2 = await ctx.newPage();
  page2.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));
  page2.on('console', (m) => { if (m.type() === 'error') (m.text().includes('401') ? expected : errors).push(m.text()); });
  await page2.goto(`${site}#/start`);
  await page2.evaluate(() => localStorage.clear());
  await page2.goto('about:blank');
  await page2.goto(link);
  await page2.waitForSelector('.error[role=alert]', { timeout: 15000 });
  const msg = await page2.textContent('.error[role=alert]');
  if (!/already used or has expired/.test(msg)) fail(`second use: ${msg}`);
  console.log(`${width}px second use refused: ${msg}`);
  await page2.locator('.error[role=alert]').scrollIntoViewIfNeeded();
  await page2.screenshot({ path: join(out, `start-helper-expired-${width}.png`), fullPage: width > 400 });

  const sideways = await page2.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  if (sideways > 0) console.log(`${width}px note: page scrolls sideways by ${sideways}px`);
  console.log(`${width}px console errors: ${errors.length ? errors.join(' | ') : 'none'}; expected 401 logs: ${expected.length}`);
  if (errors.length) fail('console errors');
  await ctx.close();
}
await browser.close();
