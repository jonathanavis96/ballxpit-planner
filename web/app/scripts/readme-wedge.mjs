// The README's hero GIF, a normal launch then the wedge launch, drawn by the site's own harvest replay:
//   python3 tools/readme_well_town.py well-town.yankai
//   node web/app/scripts/readme-wedge.mjs well-town.yankai [BASE] [--out DIR] [--speed 4] [--fps 8] [--hold 1.5]
//   scripts/readme-gif.sh DIR/wedge [docs/assets/replay.gif]
// The town is the demo town with a Wishing Well (tools/readme_well_town.py; the demo town has none). Load it, Optimise
// with Helper aims and the default 30 s search (it locks the Well's wedge: notes/wedge-lock.md), then step the
// replay's own clock and take each frame: first the left side (the save's own launch) through the whole harvest, then
// the right side (the search's wedge launch), each labelled on the page and its last frame held. Stepping the paused
// replay gives the same frame every time and none of a screen recording's noise, which made the GIF twice the size.
// DIR/wedge/frames/NNNN.png are the frames at FPS; clip.json says what each side ended with.
import { chromium } from 'playwright-core';
import { existsSync, mkdirSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';

const args = process.argv.slice(2);
const arg = (k, d) => (args.includes(k) ? args[args.indexOf(k) + 1] : d);
const saveArg = args.find((a) => a.endsWith('.yankai'));
const save = saveArg ? resolve(saveArg) : '';
if (!save || !existsSync(save)) { console.error('usage: node readme-wedge.mjs WELL-TOWN.yankai [BASE] [--out DIR] [--speed 4] [--fps 8] [--hold 1.5]'); process.exit(2); }
const base = args.find((a) => a.startsWith('http')) ?? 'https://ballxpit.alldonesites.com';
const out = join(resolve(arg('--out', 'readme-media')), 'wedge');
const speed = Number(arg('--speed', '4')); // harvest seconds per GIF second
const fps = Number(arg('--fps', '8'));
const hold = Number(arg('--hold', '1.5')); // GIF seconds on each side's last frame
const LABELS = ['1 · Normal launch', '2 · Wedge launch'];
const SUBS = ['your layout, its own launch', 'the searched layout: the Well\'s wedge'];
rmSync(join(out, 'frames'), { recursive: true, force: true });
mkdirSync(join(out, 'frames'), { recursive: true });

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  if (!existsSync(cache)) return undefined;
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}

const browser = await chromium.launch({ executablePath: chromePath() });
const VIEW = { width: 1440, height: 1200 };
const page = await (await browser.newContext({ viewport: VIEW, deviceScaleFactor: 1 })).newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(`pageerror: ${e.message}`));

await page.goto(`${base}/#/start`);
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/, { timeout: 120000 });
await page.waitForFunction(() => /\d/.test(document.querySelector('.sb-value')?.textContent ?? ''), null, { timeout: 60000 });
await page.goto(`${base}/#/optimise`);
await page.getByText('Helper aims', { exact: true }).click();
if (!(await page.locator('[role=radio][aria-checked=true]', { hasText: 'Helper aims' }).count())) errors.push('Helper aims is not on');
await page.getByRole('button', { name: /^Search for/ }).click();
await page.waitForSelector('.proposal-view', { timeout: 400000 });
await page.waitForSelector('.tally.is-done', { timeout: 300000 }); // the first replay has played: pause where it ended

// each side's title becomes its label; the figures keep their height so nothing moves while the clock steps
await page.evaluate(([labels, subs]) => {
  for (const e of document.querySelectorAll('body *')) if (['sticky', 'fixed'].includes(getComputedStyle(e).position)) e.style.position = 'static';
  document.querySelectorAll('.proposal-view .replay-side').forEach((fig, i) => {
    const b = document.createElement('b');
    b.textContent = labels[i];
    Object.assign(b.style, { fontSize: '30px', color: i ? '#e8b13a' : '#f3e9d6', display: 'block', lineHeight: '1.1' });
    const s = document.createElement('span');
    s.textContent = subs[i];
    Object.assign(s.style, { fontSize: '17px', opacity: '0.8' });
    fig.querySelector('.replay-title').replaceChildren(b, s);
  });
  document.querySelector('.proposal-view .replay-grid').scrollIntoView({ block: 'start' });
}, [LABELS, SUBS]);
const scrub = page.locator('.proposal-view .scrub input[type=range]').first();
const dur = Number(await scrub.getAttribute('max'));
const setT = (t) => scrub.evaluate((el, v) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, String(v));
  el.dispatchEvent(new Event('input', { bubbles: true }));
}, t);
await setT(0);
await page.waitForTimeout(500);
const sides = page.locator('.proposal-view .replay-side');
if (await sides.count() !== 2) errors.push(`expected two replay sides, found ${await sides.count()}`);
const box = async (i) => {
  const r = await sides.nth(i).boundingBox();
  return { x: Math.round(r.x), y: Math.round(r.y), width: Math.round(r.width) & ~1, height: Math.round(r.height) & ~1 };
};
const clips = [await box(0), await box(1)];
for (const c of clips) if (c.y < 0 || c.y + c.height > VIEW.height) errors.push(`a side does not fit the page: ${JSON.stringify(c)}`);
clips[1].height = clips[0].height = Math.min(clips[0].height, clips[1].height);

// the average worker speed a side shows now (tiles/s)
const sideSpeed = (i) => sides.nth(i).evaluate((f) => {
  const d = [...f.querySelectorAll('dl > div')].find((x) => x.querySelector('dt')?.textContent.trim() === 'Speed');
  return Number.parseFloat(d?.querySelector('dd b')?.textContent ?? 'NaN');
});
let speedAt5 = NaN;
// the frames: each side through the whole harvest at `speed` harvest seconds a GIF second, then its last frame held
let n = 0;
const steps = Math.ceil(dur * fps / speed);
for (const i of [0, 1]) {
  for (let k = 0; k <= steps; k++) {
    await setT(Math.min(dur, k * speed / fps));
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    await page.screenshot({ path: join(out, 'frames', `${String(n++).padStart(4, '0')}.png`), clip: clips[i] });
    if (i === 1 && Number.isNaN(speedAt5) && k * speed / fps >= 5) speedAt5 = await sideSpeed(1);
  }
  for (let k = 1; k < hold * fps; k++) await page.screenshot({ path: join(out, 'frames', `${String(n++).padStart(4, '0')}.png`), clip: clips[i] });
}
// what each side ended with, for the alt text
const ends = await sides.evaluateAll((fs) => fs.map((f) => {
  const kv = {};
  f.querySelectorAll('dl > div').forEach((d) => { kv[d.querySelector('dt')?.textContent.trim()] = d.querySelector('dd')?.textContent.trim(); });
  return kv;
}));
const value = (await page.locator('.proposal-view .tally').first().innerText().catch(() => '')).split('\n')[0];
// part 2 must be a wedge launch: the crew near top speed (100 = 88.9 tiles/s) 5 s in, and far more hits than part 1
const hits = ends.map((e) => Number((e['Worker hits'] ?? '').replace(/,/g, '')));
if (!(speedAt5 >= 80)) errors.push(`the right side is at ${speedAt5} tiles/s 5 s in: not a wedge launch (did the search lock the wedge?)`);
if (!(hits[1] > 3 * hits[0])) errors.push(`worker hits ${hits.join(' vs ')}: the right side is not a wedge launch`);
writeFileSync(join(out, 'clip.json'), JSON.stringify({ frames: n, fps, speed, hold, dur, clips, ends, speedAt5, value }, null, 1));
await page.screenshot({ path: join(out, 'end.png') });
console.log(JSON.stringify({ frames: n, dur, clips, ends, speedAt5, value, errors }, null, 1));
await browser.close();
process.exit(errors.length ? 1 : 0);
