// The site's share pictures (Open Graph, X, chat apps), one per shape the platforms ask for, all in web/app/public:
//   og.png         1200 x 630   the one og:image (Facebook, LinkedIn, Teams, Discord, Slack: 1.91:1), centred for a square crop
//   og-x.png       1200 x 600   twitter:image (X's summary_large_image card: 2:1)
//   og-square.png  1200 x 1200  served, untagged: a square for any card that asks by URL
//   og-512.png     512 x 512    served, untagged: the mark large over the name, for thumbnails
//   npx tsx scripts/og-image.ts [--html DIR]      (from web/app; needs npm ci and a Playwright Chromium)
// Our own art only: the mark from scripts/brand-art.py (public/icon-512.png) and a town drawn from the site's own pixel
// glyphs (src/lib/icons.ts), with a ball's bounce path through it. Nothing from the game. Each file stays under 300 KB
// (WhatsApp drops a larger picture in practice): a PNG over that is written with fewer colours.
import { chromium } from 'playwright-core';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { glyph, glyphPaths } from '../src/lib/icons.ts';

const app = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const font = (pkg: string, file: string) => {
  const p = join(app, '../node_modules/@fontsource', pkg, 'files', file);
  return `data:font/woff2;base64,${readFileSync(p).toString('base64')}`;
};
const mark = `data:image/png;base64,${readFileSync(join(app, 'public/icon-512.png')).toString('base64')}`;

// --- the town: a top-down plot of 11 x 8 tiles, each tile a 10 x 10 glyph
const T = 10;
const COLS = 11, ROWS = 8;
const ROLE: Record<string, string> = {
  wheat: '#cfa53d', tree: '#4f8d46', boulder: '#8d887f', house: '#7e62b0', work: '#bb7639', aura: '#3f9096', other: '#6f5442',
};
// [col, row, w, h, glyph, role]
const BUILD: [number, number, number, number, string, string][] = [
  [0, 0, 1, 1, 'tree', 'tree'], [1, 0, 1, 1, 'tree', 'tree'], [0, 1, 1, 1, 'tree', 'tree'],
  [3, 0, 2, 2, 'mansion', 'house'], [6, 0, 1, 1, 'wheat', 'wheat'], [7, 0, 1, 1, 'wheat', 'wheat'], [8, 0, 1, 1, 'wheat', 'wheat'],
  [6, 1, 1, 1, 'wheat', 'wheat'], [7, 1, 1, 1, 'farm', 'work'], [8, 1, 1, 1, 'wheat', 'wheat'], [10, 0, 1, 1, 'boulder', 'boulder'],
  [9, 2, 2, 2, 'watchtower', 'aura'], [1, 3, 2, 1, 'lumberyard', 'work'], [0, 4, 1, 1, 'tree', 'tree'],
  [5, 3, 1, 1, 'cottage', 'house'], [3, 5, 1, 1, 'house', 'house'], [6, 5, 2, 2, 'market', 'other'],
  [9, 5, 1, 1, 'boulder', 'boulder'], [10, 5, 1, 1, 'boulder', 'boulder'], [10, 6, 1, 1, 'stone', 'boulder'],
  [0, 6, 1, 1, 'villa', 'house'], [1, 6, 1, 1, 'tent', 'house'], [3, 7, 1, 1, 'well', 'other'], [9, 7, 1, 1, 'tree', 'tree'],
];
// the launch: from the launcher at the bottom edge, off four buildings, to the ball
const PATH: [number, number][] = [[5.4, 7.7], [4.0, 5.5], [4.4, 2.0], [9.0, 2.9], [7.6, 4.0]];

function town(): string {
  const W = COLS * T, H = ROWS * T;
  const s: string[] = [];
  for (let r = 0; r < ROWS; r++) for (let c = 0; c < COLS; c++) {
    s.push(`<rect x="${c * T}" y="${r * T}" width="${T}" height="${T}" fill="${(r + c) % 2 ? '#3d2c1d' : '#432f1f'}"/>`);
  }
  for (const [c, r, w, h, g, role] of BUILD) {
    const x = c * T, y = r * T;
    s.push(`<rect x="${x + 0.5}" y="${y + 0.5}" width="${w * T - 1}" height="${h * T - 1}" rx="0.6" fill="${ROLE[role]}" opacity="${role === 'wheat' || role === 'tree' || role === 'boulder' ? 0.38 : 0.85}"/>`);
    s.push(`<rect x="${x + 0.5}" y="${y + h * T - 1.1}" width="${w * T - 1}" height="0.6" fill="#000" opacity="0.28"/>`);
    const k = Math.min(w, h);
    const ox = x + (w * T - k * T) / 2, oy = y + (h * T - k * T) / 2;
    s.push(`<g transform="translate(${ox + k * 0.6} ${oy + k * 0.6}) scale(${k * 0.88})">${glyphPaths(glyph(g)).map((p) => `<path d="${p.d}" fill="${p.fill}"/>`).join('')}</g>`);
  }
  // the launcher at the bottom middle
  s.push(`<g transform="translate(${5 * T} ${ROWS * T - 4}) scale(1)">${glyphPaths(glyph('launcher')).map((p) => `<path d="${p.d}" fill="${p.fill}" transform="translate(0 -6)"/>`).join('')}</g>`);
  // the path: dots every 1.4 tiles' tenth, a spark at each bounce
  const pts = PATH.map(([c, r]) => [c * T, r * T]);
  let dots = '';
  for (let i = 0; i < pts.length - 1; i++) {
    const [x0, y0] = pts[i], [x1, y1] = pts[i + 1];
    const n = Math.max(1, Math.round(Math.hypot(x1 - x0, y1 - y0) / 2.6));
    for (let j = 1; j < n; j++) {
      const x = x0 + ((x1 - x0) * j) / n, y = y0 + ((y1 - y0) * j) / n;
      dots += `<rect x="${(x - 0.55).toFixed(2)}" y="${(y - 0.55).toFixed(2)}" width="1.1" height="1.1" fill="#f1e6cc" opacity="${(0.45 + (0.55 * (i * n + j)) / ((pts.length - 1) * n)).toFixed(2)}"/>`;
    }
    if (i > 0) {
      dots += `<path d="M${x0 - 1.8} ${y0}h3.6M${x0} ${y0 - 1.8}v3.6" stroke="#ffd36b" stroke-width="0.7"/>`;
    }
  }
  s.push(dots);
  // the ball: a gold pixel disc (8 x 8, shaded from the top left) with a warm glow under it
  const [bx, by] = pts[pts.length - 1];
  const D = 8, u = 0.95;
  let ball = `<circle cx="${bx}" cy="${by}" r="9" fill="url(#glow)"/>`;
  for (let y = 0; y < D; y++) for (let x = 0; x < D; x++) {
    const dx = x + 0.5 - D / 2, dy = y + 0.5 - D / 2;
    if (dx * dx + dy * dy > (D / 2) * (D / 2)) continue;
    const lit = (-dx - dy) / (D / 2) / 1.41, edge = Math.hypot(dx, dy) > D / 2 - 1.1;
    const c = edge && lit < -0.1 ? '#66420e' : lit > 0.25 ? '#ffd36b' : lit > -0.35 ? '#e9b84b' : '#b07a22';
    ball += `<rect x="${(bx - (D / 2) * u + x * u).toFixed(2)}" y="${(by - (D / 2) * u + y * u).toFixed(2)}" width="${u + 0.02}" height="${u + 0.02}" fill="${c}"/>`;
  }
  ball += `<rect x="${(bx - 2 * u).toFixed(2)}" y="${(by - 2.6 * u).toFixed(2)}" width="${2 * u}" height="${u}" fill="#fff6dc"/><rect x="${(bx - 2.6 * u).toFixed(2)}" y="${(by - 1.6 * u).toFixed(2)}" width="${u}" height="${u}" fill="#fff6dc"/>`;
  s.push(ball);
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="-3 -3 ${W + 6} ${H + 6}" shape-rendering="crispEdges">
    <rect x="-3" y="-3" width="${W + 6}" height="${H + 6}" rx="2" fill="#19130e"/>
    <path d="M-3 -3h${W + 6}v${H + 6}h-${W + 6}z" fill="url(#hatch)"/>
    <defs><radialGradient id="glow"><stop offset="0" stop-color="#ffd36b" stop-opacity="0.55"/><stop offset="1" stop-color="#ffd36b" stop-opacity="0"/></radialGradient><pattern id="hatch" width="2" height="2" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="1" height="2" fill="#241b13"/></pattern></defs>
    ${s.join('')}</svg>`;
}

type Shape = { file: string; w: number; h: number; css: string };
const SHAPES: Shape[] = [
  {
    // centred: the mark and the name stay inside the middle 630 x 630, so a chat app's square crop still reads
    file: 'og.png', w: 1200, h: 630,
    css: `.copy { left: 0; right: 0; width: auto; top: 44px; bottom: auto; align-items: center; justify-content: flex-start; text-align: center; }
      .mark { width: 120px; height: 120px; margin-bottom: 28px; }
      p.line { max-width: 560px; margin-top: 20px; }
      p.foot { position: fixed; left: 0; right: 0; bottom: 22px; margin: 0; }
      .stage { left: 250px; right: auto; top: 388px; width: 700px; height: 300px; perspective: 1100px; }
      .board { transform: rotateX(54deg) rotateZ(-7deg); transform-origin: 50% 0; }
      .rim { height: 150px; background: linear-gradient(transparent, rgba(14,10,7,0.96) 75%); }`,
  },
  {
    file: 'og-x.png', w: 1200, h: 600,
    css: '.stage { top: 26px; } .mark { width: 120px; height: 120px; margin-bottom: 32px; }',
  },
  {
    file: 'og-square.png', w: 1200, h: 1200,
    css: `.copy { left: 96px; right: 96px; width: auto; top: 104px; bottom: auto; justify-content: flex-start; }
      .mark { width: 176px; height: 176px; margin-bottom: 44px; }
      h1 { font-size: 92px; }
      p.line { font-size: 44px; max-width: 1010px; margin-top: 28px; }
      p.foot { font-size: 30px; margin-top: 34px; }
      .stage { left: 210px; right: auto; top: 640px; width: 1080px; height: 640px; }
      .rim { height: 220px; }`,
  },
  {
    file: 'og-512.png', w: 512, h: 512,
    css: `.copy { left: 0; right: 0; width: auto; top: 46px; bottom: auto; align-items: center; justify-content: flex-start; text-align: center; }
      .mark { width: 256px; height: 256px; margin-bottom: 30px; }
      h1 { font-size: 46px; }
      p.line, p.foot { display: none; }
      .stage { left: 60px; right: auto; top: 392px; width: 520px; height: 300px; opacity: 0.55; }
      .rim { height: 140px; background: linear-gradient(transparent, rgba(14,10,7,0.85)); }`,
  },
];

const page = (sh: Shape) => `<!doctype html><html><head><meta charset="utf-8"><style>
@font-face { font-family: 'Pixelify Sans'; font-weight: 700; src: url(${font('pixelify-sans', 'pixelify-sans-latin-700-normal.woff2')}) format('woff2'); }
@font-face { font-family: 'Barlow'; font-weight: 500; src: url(${font('barlow', 'barlow-latin-500-normal.woff2')}) format('woff2'); }
@font-face { font-family: 'Barlow Semi Condensed'; font-weight: 600; src: url(${font('barlow-semi-condensed', 'barlow-semi-condensed-latin-600-normal.woff2')}) format('woff2'); }
* { margin: 0; box-sizing: border-box; }
html, body { width: ${sh.w}px; height: ${sh.h}px; overflow: hidden; }
body {
  position: relative; color: #f1e6cc; font-family: 'Barlow', sans-serif;
  background:
    radial-gradient(${Math.round(sh.w * 0.75)}px ${Math.round((sh.h * 2) / 3)}px at 30% -8%, rgba(233, 184, 75, 0.20), transparent 70%),
    linear-gradient(#201811, #0e0a07 92%);
}
.copy { position: absolute; left: 76px; top: 0; bottom: 0; width: 520px; display: flex; flex-direction: column; justify-content: center; gap: 0; }
.mark { width: 128px; height: 128px; image-rendering: pixelated; margin-bottom: 36px; filter: drop-shadow(0 10px 18px rgba(0,0,0,0.55)); }
h1 { font: 700 64px/1 'Pixelify Sans', sans-serif; letter-spacing: 0.01em; color: #f1e6cc; white-space: nowrap; }
h1 .x { color: #e9b84b; }
p.line { margin-top: 22px; font: 500 33px/1.22 'Barlow', sans-serif; color: #f1e6cc; max-width: 500px; }
p.foot { margin-top: 30px; font: 600 21px/1.3 'Barlow Semi Condensed', sans-serif; color: #a3927a; }
.stage { position: absolute; right: -96px; top: 40px; width: 660px; height: 600px; perspective: 1500px; }
.board {
  position: absolute; inset: 0; transform: rotateX(28deg) rotateZ(-9deg) translate(10px, -6px);
  transform-origin: 50% 60%; filter: drop-shadow(0 34px 34px rgba(0,0,0,0.6));
}
.board svg { width: 100%; height: auto; display: block; }
.rim { position: absolute; left: 0; right: 0; bottom: 0; height: 120px; background: linear-gradient(transparent, rgba(14,10,7,0.7)); }
${sh.css}
</style></head><body>
<div class="stage"><div class="board">${town()}</div></div>
<div class="rim"></div>
<div class="copy">
  <img class="mark" src="${mark}" alt="">
  <h1>BALL <span class="x">x</span> PIT Planner</h1>
  <p class="line">Find the best layout for your town, simulated exactly.</p>
  <p class="foot">Unofficial fan tool. Your save stays on your computer.</p>
</div>
</body></html>`;

const LIMIT = 300 * 1024;
const at = process.argv.indexOf('--html');
const htmlDir = at > 0 ? process.argv[at + 1] : '';
if (at > 0 && !htmlDir) throw new Error('og-image: --html needs a directory');
if (htmlDir) mkdirSync(htmlDir, { recursive: true });
const cache = join(homedir(), '.cache/ms-playwright');
const exe = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort().reverse().map((d) => join(cache, d, 'chrome-linux64/chrome')).find(existsSync);
const browser = await chromium.launch({ executablePath: exe });
try {
  for (const sh of SHAPES) {
    const html = page(sh);
    if (htmlDir) writeFileSync(join(htmlDir, sh.file.replace(/\.png$/, '.html')), html);
    const out = join(app, 'public', sh.file);
    const pg = await browser.newPage({ viewport: { width: sh.w, height: sh.h }, deviceScaleFactor: 1 });
    await pg.setContent(html, { waitUntil: 'load' });
    await pg.evaluate(() => document.fonts.ready);
    await pg.screenshot({ path: out, type: 'png' });
    await pg.close();
    let note = '';
    if (statSync(out).size > LIMIT) {
      // too big for WhatsApp: the same picture in 256 colours (scripts/png-quantize.py, needs Pillow), then checked again
      execFileSync('python3', [join(app, 'scripts/png-quantize.py'), out], { stdio: 'inherit' });
      note = ', 256 colours';
    }
    const kb = statSync(out).size / 1024;
    if (kb * 1024 > LIMIT) throw new Error(`og-image: ${out} is ${Math.round(kb)} KB, over the 300 KB limit`);
    console.log(`og-image: ${out} (${sh.w} x ${sh.h}, ${Math.round(kb)} KB${note})`);
  }
} finally {
  await browser.close();
}
