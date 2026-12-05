// The intro's moving parts on a canvas over the map (components/Intro.tsx): worker trails, workers and the +n pops,
// drawn as MapView draws them in SVG (the same sizes, colours and order: trails, then workers, then pops), so the
// map's SVG never has to be painted again while the workers move.
import type { Layers } from './scene';

/** MapView's frame for a view box: map units -> the SVG's own units (MapView: X, Y with M = 0.35 compact, 1.05 not;
 *  `m` and `ballR` left out: the compact map's). */
export interface MapFrame { x0: number; y1: number; vw: number; vh: number; m?: number; ballR?: number }
export const COMPACT_M = 0.35;
export const svgX = (f: MapFrame, x: number) => x - f.x0 + (f.m ?? COMPACT_M);
export const svgY = (f: MapFrame, y: number) => f.y1 - y + 0.3;

/** Where the SVG's view box lands in its element (preserveAspectRatio xMidYMid meet), in CSS pixels. */
export function fitOf(f: MapFrame, w: number, h: number) {
  const s = Math.min(w / f.vw, h / f.vh);
  return { s, ox: (w - f.vw * s) / 2, oy: (h - f.vh * s) / 2 };
}

const BALL_R = 0.2; // MapView's compact ball radius
/** Draws the layers' trails, balls and pops; the canvas is cleared first. scale: canvas pixels per SVG unit, (ox, oy)
 *  where the view box starts on the canvas, family: the pops' font family (MapView's .pop: --f-label, bold). */
export function drawMoving(g: CanvasRenderingContext2D, f: MapFrame, L: Layers, scale: number, ox: number, oy: number, family: string) {
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.clearRect(0, 0, g.canvas.width, g.canvas.height);
  g.setTransform(scale, 0, 0, scale, ox, oy);
  // .trails polyline: no fill, width 0.06, round joins and caps, opacity 0.55
  g.lineJoin = 'round';
  g.lineCap = 'round';
  g.lineWidth = 0.06;
  g.globalAlpha = 0.55;
  for (const t of L.trails ?? []) {
    if (t.pts.length < 2) continue;
    g.strokeStyle = t.c;
    g.beginPath();
    g.moveTo(svgX(f, t.pts[0][0]), svgY(f, t.pts[0][1]));
    for (let i = 1; i < t.pts.length; i++) g.lineTo(svgX(f, t.pts[i][0]), svgY(f, t.pts[i][1]));
    g.stroke();
  }
  // .ball: the worker's colour, a dark 0.05 outline
  g.globalAlpha = 1;
  g.lineWidth = 0.05;
  g.strokeStyle = 'rgba(10, 6, 3, 0.85)';
  for (const b of L.balls ?? []) {
    g.globalAlpha = b.a ?? 1;
    g.fillStyle = b.c;
    g.beginPath();
    g.arc(svgX(f, b.x), svgY(f, b.y), b.r ?? f.ballR ?? BALL_R, 0, Math.PI * 2);
    g.fill();
    g.stroke();
  }
  g.globalAlpha = 1;
  // .pop: bold label type, centred, a dark outline under the fill (paint-order: stroke), rising and fading
  // (lettered at 100x and scaled down: a 0.46 px font is below what some browsers will draw)
  if (L.pops?.length) {
    g.font = `700 46px ${family}`;
    g.textAlign = 'center';
    g.lineJoin = 'miter'; // SVG's defaults for the text's outline (the trails above set round)
    g.miterLimit = 4;
    g.lineWidth = 8;
    g.strokeStyle = 'rgba(10, 6, 3, 0.85)';
    for (const q of L.pops) {
      g.globalAlpha = Math.max(0, 1 - q.age);
      const x = svgX(f, q.x), y = svgY(f, q.y) - q.age * 0.9;
      g.setTransform(scale / 100, 0, 0, scale / 100, ox + x * scale, oy + y * scale);
      g.strokeText(q.text, 0, 0);
      g.fillStyle = q.c ?? '#f1e6cc';
      g.fillText(q.text, 0, 0);
    }
    g.globalAlpha = 1;
  }
}
