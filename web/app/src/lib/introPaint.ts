// The start page's opening animation drawn on canvas (components/Intro.tsx): the town from above as the site's map
// draws it compact (MapView: the same ground, colours, textures, outlines, drop shadows and pixel icons), without an
// SVG. A phone could not keep up with the SVG: every frame a tile faded, the browser painted the whole map again, 96
// buildings each through a drop-shadow filter (4 Dec, the live page: 22 to 28 frames a second, about 6 CPU cores).
//
// Here each building is drawn once into a small bitmap (a sprite) at the screen's own scale: its shadow, its body full
// and, for a wheat field, forest or boulder, its body empty (made ahead in idle moments: prewarm). The map under the
// workers (BASE) is drawn from the ground bitmap and those sprites, and afterwards only where something on it changed
// (repaint: a tile's stock, a site's build bar, a building lifted or landed, in its own box); the workers, trails and pops
// (and the buildings in the air) go on a second canvas over it, cleared each frame. Every call is a bitmap copy: no
// paths, patterns or blurs while the animation plays.
import type { BuildingView, MapInfo } from '../engine';
import { bdef } from './appdata';
import { glyphPaths, iconOf } from './icons';
import { COMPACT_M, svgX, svgY, type MapFrame } from './introDraw';
import { bbox, centre, fillPath, labelBox, outline, type Pose } from './scene';

/** The colours the map uses (tokens.css), read from the page so a theme change follows; FALLBACK when there is none. */
export interface Palette {
  rock: string; rockLine: string; dirt: string; dirt2: string; gold: string; gold2: string; bone3: string;
  wheat: string; forest: string; stone: string; gem: string; work: string; house: string; aura: string; other: string;
}
export const FALLBACK: Palette = {
  rock: '#19130e', rockLine: '#261d15', dirt: '#3d2c1d', dirt2: '#4a3624', gold: '#f2b84b', gold2: '#ffd36b', bone3: '#a3927a',
  wheat: '#cfa53d', forest: '#4f8d46', stone: '#8d887f', gem: '#4fb4c2', work: '#bb7639', house: '#7e62b0', aura: '#3f9096', other: '#6f5442',
};
const VARS: Record<keyof Palette, string> = {
  rock: '--rock', rockLine: '--rock-line', dirt: '--dirt', dirt2: '--dirt-2', gold: '--gold', gold2: '--gold-2', bone3: '--bone-3',
  wheat: '--r-wheat', forest: '--r-forest', stone: '--r-stone', gem: '--r-gem', work: '--r-work', house: '--r-house', aura: '--r-aura', other: '--r-other',
};
export function paletteOf(el: Element | null): Palette {
  if (!el || typeof getComputedStyle !== 'function') return FALLBACK;
  const cs = getComputedStyle(el);
  const out = { ...FALLBACK };
  for (const k of Object.keys(VARS) as (keyof Palette)[]) { const v = cs.getPropertyValue(VARS[k]).trim(); if (v) out[k] = v; }
  return out;
}

/** A building's body colour (lib/scene roleColour, as colours). */
export function fillOf(b: BuildingView, p: Palette): string {
  if (b.role === 'resource') {
    const r = bdef(b.type)?.resource;
    return r === 'kWheat' ? p.wheat : r === 'kWood' ? p.forest : (r as string) === 'kGem' ? p.gem : p.stone;
  }
  return ({ workstation: p.work, house: p.house, aura: p.aura } as Record<string, string>)[b.role] ?? p.other;
}

/** How a resource tile's stock shows (MapView: the body's and texture's opacity, the icon and outline once empty). */
export const cellAlpha = (v: number) => 0.35 + 0.65 * Math.max(0, Math.min(1, v));
export const texAlpha = (v: number) => 0.3 + 0.7 * Math.max(0, Math.min(1, v));
/** Stock and build shares are drawn in steps of 1/STEPS: BASE is drawn again only when one crosses a step. */
export const STEPS = 32;
export const quant = (v: number) => (v <= 0 ? 0 : Math.max(1, Math.round(Math.min(1, v) * STEPS))); // a crumb is not empty

/** The building's icon in its label box (MapView, compact): size and top-left corner, in the map's SVG units. */
export function iconBox(f: MapFrame, b: BuildingView): { x: number; y: number; size: number } {
  const lb = labelBox(b.cells);
  const size = Math.min(0.82, lb.h * 0.62, lb.w * 0.62) * 1.1;
  const top = svgY(f, lb.cy) - (lb.h >= 1.6 || lb.w >= 2 ? size * 0.75 : size / 2);
  return { x: svgX(f, lb.cx) - size / 2, y: top, size };
}

/** Space around a building's box in its sprite (SVG units): room for its outline and shadow (dy 0.12, blur 0.16). */
const PAD = 0.32;
/** A box on the canvas, in canvas pixels. */
export interface Rect { x: number; y: number; w: number; h: number }
const meets = (a: Rect, b: Rect) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
/** A building as BASE shows it: where it stands, a tile's stock and a site's build share (0..1) when it has one. */
export interface Stand { b: BuildingView; stock?: number; built?: number }
/** What a stand looks like on BASE, as a key: drawn again only when this changes (stock and bars in 1/STEPS steps). */
export const standKey = (s: Stand) => `${s.b.x},${s.b.y},${s.b.rot}|${s.stock == null ? '' : quant(s.stock)}|${s.built == null ? '' : quant(s.built)}`;

type Canvas = HTMLCanvasElement | OffscreenCanvas;
type Ctx = CanvasRenderingContext2D | OffscreenCanvasRenderingContext2D;
/** A bitmap and where its top-left corner lands on the map, in canvas pixels (whole pixels: never resampled). */
export interface Sprite { c: Canvas; x: number; y: number }

function makeCanvas(w: number, h: number): Canvas | null {
  w = Math.max(1, Math.ceil(w)); h = Math.max(1, Math.ceil(h));
  if (typeof OffscreenCanvas === 'function') return new OffscreenCanvas(w, h);
  if (typeof document !== 'undefined' && typeof document.createElement === 'function') { const c = document.createElement('canvas'); c.width = w; c.height = h; return c; }
  return null;
}
const ctxOf = (c: Canvas | null): Ctx | null => (c ? (c.getContext('2d') as Ctx | null) : null);

const path2d = (() => {
  const cache = new Map<string, Path2D>();
  return (d: string) => { let p = cache.get(d); if (!p) { p = new Path2D(d); cache.set(d, p); } return p; };
})();

/** A building's look: 'full' (as built, a tile at full stock), 'empty' (a tile with nothing left). */
export type Look = 'full' | 'empty';

/** Draws one map's ground and buildings onto canvases at one scale. Made again when the canvas size changes. */
export class IntroPainter {
  readonly map: MapInfo;
  readonly f: MapFrame;
  readonly pal: Palette;
  /** canvas pixels per SVG unit, and where the view box starts on the canvas (it is letterboxed like the SVG was) */
  readonly s: number;
  readonly ox: number;
  readonly oy: number;
  readonly w: number;
  readonly h: number;
  private ground: Canvas | null = null;
  private sprites = new Map<string, Sprite | null>();
  private patterns = new Map<string, CanvasPattern | null>();

  constructor(map: MapInfo, f: MapFrame, pal: Palette, w: number, h: number) {
    this.map = map; this.f = f; this.pal = pal; this.w = w; this.h = h;
    const s = Math.min(w / f.vw, h / f.vh);
    this.s = s; this.ox = Math.round((w - f.vw * s) / 2); this.oy = Math.round((h - f.vh * s) / 2);
  }

  /** a texture as MapView's <pattern> (user space units, optional turn), anchored at SVG point (ax, ay) */
  private pattern(g: Ctx, name: string, ax: number, ay: number): CanvasPattern | null {
    const k = name;
    let p = this.patterns.get(k);
    if (p === undefined) {
      const T: Record<string, { size: [number, number]; rot: number; draw: (q: Ctx) => void }> = {
        rock: { size: [0.5, 0.5], rot: 45, draw: (q) => { q.fillStyle = this.pal.rock; q.fillRect(0, 0, 0.5, 0.5); q.strokeStyle = this.pal.rockLine; q.lineWidth = 0.12; q.beginPath(); q.moveTo(0, 0); q.lineTo(0, 0.5); q.stroke(); } },
        wheat: { size: [0.25, 1], rot: 0, draw: (q) => { q.fillStyle = 'rgba(80,50,0,0.22)'; q.fillRect(0, 0, 0.08, 1); } },
        forest: { size: [0.5, 0.5], rot: 0, draw: (q) => {
          q.fillStyle = 'rgba(10,40,10,0.35)'; q.beginPath(); q.arc(0.13, 0.15, 0.1, 0, Math.PI * 2); q.fill();
          q.fillStyle = 'rgba(200,255,170,0.12)'; q.beginPath(); q.arc(0.38, 0.4, 0.08, 0, Math.PI * 2); q.fill();
        } },
        stone: { size: [0.6, 0.6], rot: 0, draw: (q) => { q.fillStyle = 'rgba(0,0,0,0.25)'; q.fillRect(0.05, 0.08, 0.14, 0.1); q.fillStyle = 'rgba(255,255,255,0.14)'; q.fillRect(0.35, 0.36, 0.12, 0.09); } },
        scaffold: { size: [0.36, 0.36], rot: -45, draw: (q) => { q.strokeStyle = 'rgba(255,220,160,0.45)'; q.lineWidth = 0.07; q.beginPath(); q.moveTo(0, 0); q.lineTo(0, 0.36); q.stroke(); } },
      };
      const t = T[name];
      const pw = Math.max(2, Math.round(t.size[0] * this.s)), ph = Math.max(2, Math.round(t.size[1] * this.s));
      const c = makeCanvas(pw, ph), q = ctxOf(c);
      p = null;
      if (c && q && typeof DOMMatrix === 'function') {
        q.scale(pw / t.size[0], ph / t.size[1]);
        t.draw(q);
        p = g.createPattern(c as CanvasImageSource, 'repeat');
        if (p) {
          (p as CanvasPattern & { _k?: [number, number, number, number] })._k = [t.size[0] / pw, t.size[1] / ph, t.rot, 0];
        }
      }
      this.patterns.set(k, p);
    }
    if (p) {
      const [kx, ky, rot] = (p as CanvasPattern & { _k: [number, number, number, number] })._k;
      // user space: the SVG's own origin, so a texture lines up across buildings as it does in the SVG
      p.setTransform(new DOMMatrix().translate(-ax, -ay).rotate(rot).scale(kx, ky));
    }
    return p;
  }

  /** The ground (rock, the town's land, its tile squares and edge), drawn once. */
  groundBitmap(): Canvas | null {
    if (this.ground) return this.ground;
    const c = makeCanvas(this.w, this.h), g = ctxOf(c);
    if (!c || !g) return null;
    const { f, map, pal } = this;
    g.setTransform(this.s, 0, 0, this.s, this.ox, this.oy);
    const rock = this.pattern(g, 'rock', 0, 0);
    g.fillStyle = rock ?? pal.rock;
    g.fillRect(0, 0, f.vw, f.vh);
    const x1 = f.x0 + f.vw - COMPACT_M - 0.35, y0 = f.y1 - (f.vh - 0.3 - 0.9);
    g.fillStyle = pal.dirt;
    for (const ch of map.chunks) {
      if (!ch.owned) continue;
      const cx0 = Math.max(ch.cx * 8, f.x0), cx1 = Math.min(ch.cx * 8 + 8, x1), cy0 = Math.max(ch.cy * 6, y0), cy1 = Math.min(ch.cy * 6 + 6, f.y1);
      if (cx1 <= cx0 || cy1 <= cy0) continue;
      g.fillRect(svgX(f, cx0), svgY(f, cy1), cx1 - cx0, cy1 - cy0);
    }
    g.globalAlpha = 0.35;
    g.fillStyle = pal.dirt2;
    g.beginPath();
    for (const [x, y] of map.tiles) g.rect(svgX(f, x) + 0.03, svgY(f, y + 1) + 0.03, 0.94, 0.94);
    g.fill();
    g.globalAlpha = 1;
    g.strokeStyle = '#0a0705';
    g.lineWidth = 0.14;
    g.lineCap = 'square';
    g.stroke(path2d(outline(map.tiles, (x) => svgX(f, x), (y) => svgY(f, y))));
    this.ground = c;
    return c;
  }

  /** The canvas pixel where a building's sprite starts (its box less pad), whole pixels, and the SVG point there. */
  private origin(b: BuildingView, pad: number) {
    const [x0, , , y1] = bbox(b.cells);
    const sx = svgX(this.f, x0) - pad, sy = svgY(this.f, y1) - pad;
    const px = Math.floor(this.ox + sx * this.s), py = Math.floor(this.oy + sy * this.s);
    return { px, py, sx: (px - this.ox) / this.s, sy: (py - this.oy) / this.s };
  }

  /** The building's body alone (no shadow), in a look; a tile's stock fades between its two looks. */
  private body(b: BuildingView, look: Look, pad: number): Sprite | null {
    const [x0, y0, x1, y1] = bbox(b.cells);
    const o = this.origin(b, pad);
    const c = makeCanvas((x1 - x0 + 2 * pad) * this.s + 2, (y1 - y0 + 2 * pad) * this.s + 2), g = ctxOf(c);
    if (!c || !g) return null;
    const { f, pal } = this;
    // SVG units, with the sprite's top-left at SVG point (o.sx, o.sy)
    g.setTransform(this.s, 0, 0, this.s, -o.sx * this.s, -o.sy * this.s);
    const X = (x: number) => svgX(f, x), Y = (y: number) => svgY(f, y);
    const cells = path2d(fillPath(b.cells, X, Y));
    const res = b.role === 'resource';
    const v = look === 'empty' ? 0 : 1;
    g.globalAlpha = res ? cellAlpha(v) : 1;
    g.fillStyle = fillOf(b, pal);
    g.fill(cells);
    if (res) {
      const r = bdef(b.type)?.resource;
      const pat = this.pattern(g, r === 'kWheat' ? 'wheat' : r === 'kWood' ? 'forest' : 'stone', o.sx, o.sy);
      if (pat) { g.globalAlpha = texAlpha(v); g.fillStyle = pat; g.fill(cells); }
    }
    g.globalAlpha = 1;
    if (b.state === 'kScaffold' || b.role === 'scaffold') {
      const pat = this.pattern(g, 'scaffold', o.sx, o.sy);
      if (pat) { g.fillStyle = pat; g.fill(cells); }
    }
    // the outline: dark, or dashed and pale once the tile is empty
    g.lineWidth = look === 'empty' ? 0.07 : 0.07;
    g.lineCap = 'square';
    g.strokeStyle = look === 'empty' ? pal.bone3 : '#120c08';
    if (look === 'empty') g.setLineDash([0.12, 0.1]);
    g.stroke(path2d(outline(b.cells, X, Y)));
    g.setLineDash([]);
    // the pixel icon (10 x 10 grid), faint once empty
    const ib = iconBox(f, b);
    const i = iconOf(b.type);
    g.globalAlpha = look === 'empty' ? 0.35 : 1;
    g.save();
    g.translate(ib.x, ib.y);
    g.scale(ib.size / 10, ib.size / 10);
    for (const p of glyphPaths(i.glyph, i.badge)) { g.fillStyle = p.fill; g.fill(path2d(p.d)); }
    g.restore();
    g.globalAlpha = 1;
    return { c, x: o.px, y: o.py };
  }

  /** A body's drop shadow alone (MapView's lift filter), same origin as the body. */
  private shadow(body: Sprite): Sprite | null {
    const c = makeCanvas(body.c.width, body.c.height), g = ctxOf(c);
    if (!c || !g) return null;
    const s = this.s, far = body.c.width + 50;
    // the body is drawn off the canvas and only its shadow lands on it
    g.shadowColor = 'rgba(0,0,0,0.65)';
    g.shadowBlur = 0.16 * s;
    g.shadowOffsetX = far;
    g.shadowOffsetY = 0.12 * s;
    g.drawImage(body.c as CanvasImageSource, -far, 0);
    return { c, x: body.x, y: body.y };
  }

  /** A building's sprite, made once: 'shadow', 'full', and 'empty' for a resource tile. */
  sprite(b: BuildingView, kind: 'shadow' | 'full' | 'empty'): Sprite | null {
    const k = `${b.id}:${b.x},${b.y},${b.rot}:${kind}`;
    if (this.sprites.has(k)) return this.sprites.get(k)!;
    let sp: Sprite | null;
    if (kind === 'shadow') { const full = this.sprite(b, 'full'); sp = full ? this.shadow(full) : null; }
    else sp = this.body(b, kind, PAD);
    this.sprites.set(k, sp);
    return sp;
  }

  /** The sprites these buildings will need, made a few at a time while the page is idle (budget: ms per slice), so
   *  none is made in the middle of a frame. Returns a function that stops it. */
  prewarm(buildings: BuildingView[], budget = 4): () => void {
    const todo: [BuildingView, 'shadow' | 'full' | 'empty'][] = [];
    for (const b of buildings) {
      todo.push([b, 'full'], [b, 'shadow']);
      if (b.role === 'resource') todo.push([b, 'empty']);
    }
    let i = 0, timer: ReturnType<typeof setTimeout> | null = null;
    const ric = (globalThis as { requestIdleCallback?: (f: () => void, o?: { timeout: number }) => number }).requestIdleCallback;
    const step = () => {
      const t0 = performance.now();
      while (i < todo.length && performance.now() - t0 < budget) { const [b, k] = todo[i++]; this.sprite(b, k); }
      if (i < todo.length) next();
    };
    const next = () => { if (ric) ric(step, { timeout: 200 }); else timer = setTimeout(step, 16); };
    next();
    return () => { i = todo.length; if (timer) clearTimeout(timer); };
  }

  /** The box a building's sprites cover on the canvas (its cells, outline and shadow). */
  rectOf(b: BuildingView): Rect {
    const [x0, y0, x1, y1] = bbox(b.cells);
    const o = this.origin(b, PAD);
    return { x: o.px, y: o.py, w: Math.ceil((x1 - x0 + 2 * PAD) * this.s + 2), h: Math.ceil((y1 - y0 + 2 * PAD) * this.s + 2) };
  }

  /** One building on the map as it stands: its shadow, then its body; a tile at stock v (0..1) shows between its two
   *  looks, as MapView fades its body, texture, icon and outline. */
  drawBuilding(g: Ctx, b: BuildingView, stock: number | undefined) {
    const res = b.role === 'resource' && stock != null;
    const v = res ? Math.max(0, Math.min(1, stock!)) : 1;
    const sh = this.sprite(b, 'shadow');
    if (sh) { g.globalAlpha = res ? cellAlpha(v) : 1; g.drawImage(sh.c as CanvasImageSource, sh.x, sh.y); }
    if (res && v < 1) {
      const e = this.sprite(b, 'empty');
      if (e) { g.globalAlpha = 1; g.drawImage(e.c as CanvasImageSource, e.x, e.y); }
    }
    if (!res || v > 0) {
      const full = this.sprite(b, 'full');
      if (full) { g.globalAlpha = v; g.drawImage(full.c as CanvasImageSource, full.x, full.y); }
    }
    g.globalAlpha = 1;
  }

  /** A site's build bar (MapView's .build-bar: a dark track, a gold fill), share u. */
  drawBuildBar(g: Ctx, b: BuildingView, u: number) {
    const [x0, y0, x1] = bbox(b.cells);
    const s = this.s;
    const x = this.ox + (svgX(this.f, x0) + 0.12) * s, y = this.oy + (svgY(this.f, y0) - 0.24) * s;
    const w = (x1 - x0 - 0.24) * s, h = 0.12 * s;
    g.fillStyle = 'rgba(10, 6, 3, 0.75)';
    g.fillRect(x, y, w, h);
    g.fillStyle = this.pal.gold2;
    g.fillRect(x, y, w * Math.max(0, Math.min(1, u)), h);
  }

  /** The launcher under the town (MapView's .launcher, compact): a small gold triangle at x. */
  drawLauncher(g: Ctx, x: number) {
    const s = this.s, f = this.f;
    const y = svgY(f, f.y1 - (f.vh - 0.3 - 0.9)) + 0.15;
    g.setTransform(s, 0, 0, s, this.ox, this.oy);
    g.fillStyle = this.pal.gold;
    g.beginPath();
    g.moveTo(svgX(f, x), y - 0.12);
    g.lineTo(svgX(f, x) + 0.28, y + 0.3);
    g.lineTo(svgX(f, x) - 0.28, y + 0.3);
    g.closePath();
    g.fill();
    g.setTransform(1, 0, 0, 1, 0, 0);
  }

  /** BASE whole: the ground, every standing building in order with its stock, the build bars, the launcher. */
  drawBase(g: Ctx, stands: Stand[], launchX: number | null | undefined) {
    g.setTransform(1, 0, 0, 1, 0, 0);
    g.clearRect(0, 0, g.canvas.width, g.canvas.height);
    const gr = this.groundBitmap();
    if (gr) g.drawImage(gr as CanvasImageSource, 0, 0);
    for (const st of stands) this.drawBuilding(g, st.b, st.stock);
    for (const st of stands) if (st.built != null) this.drawBuildBar(g, st.b, st.built);
    if (launchX != null) this.drawLauncher(g, launchX);
  }

  /** BASE again inside some boxes only: in each, the ground, then every standing building that reaches into it, in
   *  order, its bar and the launcher; nothing outside a box is touched. */
  repaint(g: Ctx, rects: Rect[], stands: Stand[], launchX: number | null | undefined) {
    const gr = this.groundBitmap();
    const boxes = stands.map((st) => this.rectOf(st.b));
    for (const r0 of rects) {
      const r = { x: Math.max(0, r0.x), y: Math.max(0, r0.y), w: Math.min(this.w, r0.x + r0.w) - Math.max(0, r0.x), h: Math.min(this.h, r0.y + r0.h) - Math.max(0, r0.y) };
      if (r.w <= 0 || r.h <= 0) continue;
      g.save();
      g.setTransform(1, 0, 0, 1, 0, 0);
      g.beginPath();
      g.rect(r.x, r.y, r.w, r.h);
      g.clip();
      g.clearRect(r.x, r.y, r.w, r.h);
      if (gr) g.drawImage(gr as CanvasImageSource, r.x, r.y, r.w, r.h, r.x, r.y, r.w, r.h);
      stands.forEach((st, i) => { if (meets(boxes[i], r)) this.drawBuilding(g, st.b, st.stock); });
      stands.forEach((st, i) => { if (st.built != null && meets(boxes[i], r)) this.drawBuildBar(g, st.b, st.built); });
      if (launchX != null) this.drawLauncher(g, launchX);
      g.restore();
    }
  }

  /** A building in the air (the move scene): its shadow, falling further the higher it is (MapView's lift-hi), then its
   *  body, slid, turned and raised by the pose about its centre (MapView's poseTransform). */
  drawPosed(g: Ctx, b: BuildingView, p: Pose) {
    const body = this.sprite(b, 'full'), sh = this.sprite(b, 'shadow');
    if (!body) return;
    const s = this.s;
    const [cx, cy] = centre(b.cells);
    const px = this.ox + svgX(this.f, cx) * s, py = this.oy + svgY(this.f, cy) * s;
    const k = 1 + 0.1 * p.lift;
    const rad = (p.angle * Math.PI) / 180;
    const put = (sp: Sprite, alpha: number, dx: number, dy: number, scale: number) => {
      g.globalAlpha = alpha;
      g.setTransform(1, 0, 0, 1, px + p.dx * s + dx, py - p.dy * s + dy);
      g.rotate(rad);
      g.scale(scale, scale);
      g.drawImage(sp.c as CanvasImageSource, sp.x - px, sp.y - py);
    };
    if (sh) put(sh, 1, 0.1 * s * p.lift, 0.38 * s * p.lift, k * (1 + 0.06 * p.lift));
    put(body, 1, 0, 0, k);
    g.globalAlpha = 1;
    g.setTransform(1, 0, 0, 1, 0, 0);
  }

  /** How many sprites are made (tests, the perf probe). */
  get spriteCount() { return [...this.sprites.values()].filter(Boolean).length; }
}
