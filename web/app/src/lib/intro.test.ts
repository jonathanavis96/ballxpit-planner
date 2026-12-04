// The opening animation's data and clock: the bundled town replays with real bounces (toReplay matches bounces to
// path points by exact time, so rounded times would show 0 bounces), carries nothing about the player, and the move
// scene goes from a learning player's layout (scripts/novice-town.ts) to the one the real search planned.
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
vi.mock('../engine', () => ({ engine: {} }));

import { townFromSave } from '../engine/core';
import type { Town } from '../engine/engine-types';
import { newEngine } from '../engine/test-engine';
import raw from '../data/intro.json';
import { afterLine, beforeLine, cleared, clearedLine, coverage, MARGIN, movePoses, moveShare, moveSteps, poseOf, RESOURCES, sceneAt, timeline, totals, type IntroData, type IntroLaunch } from './intro';
import { replayFrame, toReplay } from './replay';
import { cellAlpha, FALLBACK, fillOf, iconBox, IntroPainter, quant, standKey, STEPS } from './introPaint';
import { viewBox } from './scene';

const d = raw as unknown as IntroData;
const eng = await newEngine();
const rep = (s: 'before' | 'after') => toReplay(d[s].harvest, null);
const end = (s: 'before' | 'after') => replayFrame(rep(s), rep(s).duration, d[s].buildings);

/** The scene's launch in world units: as written, or (older data) from the lift's x and the first worker's first leg. */
function launchOf(s: 'before' | 'after'): IntroLaunch {
  const l = d[s].launch;
  if (l) return l;
  const h = d[s].harvest, [p0, p1] = h.paths[0].points, n = Math.hypot(p1[0] - p0[0], p1[1] - p0[1]);
  return { x: (h.launchFrom[0] - 0.5) * 1.125, aim: [(p1[0] - p0[0]) / n, (p1[1] - p0[1]) / n] };
}

/** layout.pocket_check on a scene's layout and launch: 12 harvests over the human aim spread, the tiles' mean stock. */
function pocket(s: 'before' | 'after') {
  const town = JSON.parse(readFileSync(new URL(`../../../../${d.source ?? 'data/fixtures/save-2dec-morning.json'}`, import.meta.url), 'utf8')) as Town;
  const opts = { aim: 'human', goal: 'build', harvestsPerHour: d.plan?.harvestsPerHour ?? 0.5 };
  const at = new Map(d[s].buildings.map((b) => [b.id, b]));
  const L = townFromSave(town).map((b) => { const v = at.get(b.id)!; return { ...b, x: v.x, y: v.y, rot: v.rot }; });
  return eng.pocketCheck(town, L, opts, launchOf(s), 12, 'human', false) as { text: string; trapped: number };
}

// a learning player's town as BEFORE (scripts/novice-town.ts): its stricter checks apply once intro.json is built from one
const novice = !!d.plan?.novice;

describe('intro data', () => {
  it('replays both harvests with bounces', () => {
    expect(end('before').bounces).toBeGreaterThan(20);
    expect(end('after').bounces).toBeGreaterThan(20);
  });

  it('the AFTER layout traps no worker: 0 of 12 harvests in the pocket check (a plan the search accepts)', () => {
    const pc = pocket('after');
    expect(pc.text).toMatch(/^0 of 12 /);
    expect(pc.trapped).toBe(0);
    expect(d.plan?.acceptable).toBe(true);
    expect(d.plan?.pocket.after).toBe(0);
  }, 30_000);

  it.runIf(novice)("the BEFORE layout is bad, not broken: a learning player's town that traps no worker either", () => {
    const pc = pocket('before');
    expect(pc.text).toMatch(/^0 of 12 /);
    expect(d.plan?.pocket.before).toBe(0);
  }, 30_000);

  it('neither shown harvest keeps a worker in one 2 x 2 tile spot for more than 4 s', () => {
    for (const s of ['before', 'after'] as const) {
      const spans = eng.pocketSpans(d[s].harvest.paths.map((p) => p.points), null, 2);
      expect(Math.max(...spans.map((v) => v[0]))).toBeLessThanOrEqual(4);
    }
  });

  it('the AFTER workers spread over the town: their paths cross at least as many tiles as BEFORE', () => {
    const c = (s: 'before' | 'after') => coverage(d[s].harvest, d.map.tiles);
    expect(c('before')).toBeGreaterThan(20);
    expect(c('after')).toBeGreaterThanOrEqual(c('before'));
  });

  it.runIf(!novice)('AFTER beats BEFORE on building hits and bounces, and loses no resource (the saved town as BEFORE)', () => {
    const b = totals(end('before')), a = totals(end('after'));
    expect(a.bp).toBeGreaterThan(b.bp);
    expect(a.bounces).toBeGreaterThan(b.bounces);
    for (const r of RESOURCES) expect(a[r], r).toBeGreaterThanOrEqual(b[r]);
  });

  it.runIf(novice)('AFTER beats BEFORE by a clear margin on building hits, stone and gold, and the captions state the real numbers', () => {
    const b = totals(end('before')), a = totals(end('after'));
    expect(a.bounces).toBeGreaterThan(b.bounces);
    // the town has Gold Mines and boulders the learning player's workers do reach: neither side is 0
    for (const k of ['bp', 'kStone', 'kGold'] as const) {
      expect(b[k], k).toBeGreaterThan(0);
      // a clear win: at least MARGIN (20 %) more, as build-intro.ts requires of a plan
      expect(a[k], k).toBeGreaterThanOrEqual((1 + MARGIN) * b[k]);
    }
    expect(beforeLine(b)).toContain(`${b.bp} building hits, ${b.kStone} stone, ${b.kGold} gold`);
  });

  it('the AFTER caption states the real numbers', () => {
    const b = totals(end('before')), a = totals(end('after'));
    const line = afterLine(b, a);
    expect(line).toContain(`${a.bp} building hits instead of ${b.bp}`);
    const words = { kWheat: 'wheat', kWood: 'wood', kStone: 'stone', kGold: 'gold' } as const;
    for (const r of RESOURCES) {
      expect(line.includes(`${a[r]} ${words[r]} instead of ${b[r]}`), r).toBe(a[r] > b[r]);
      if (a[r] <= b[r]) expect(line).not.toContain(words[r]);
    }
  });

  it('holds positions and paths only: no player names, file paths or save text', () => {
    const s = JSON.stringify(raw);
    // names of people and PCs: the public export's scan (publish/export.sh) checks this file for those
    expect(s).not.toMatch(/Users|AppData|\.yankai|\\\\/i);
    for (const b of [...d.before.buildings, ...d.after.buildings]) expect(b.card).toEqual([]);
    expect(Object.keys(raw)).not.toContain('town');
    // the inputs are named repo-relative (or by file name alone when they lie outside the checkout), never by a local path
    const named = raw as { source?: string; plan?: { file?: string } };
    for (const p of [named.source, named.plan?.file]) if (p) expect(p).not.toMatch(/^\/|^[A-Za-z]:|\.\.\//);
  });

  it('moves the same buildings, from the saved layout to the planned one', () => {
    const ids = (bs: { id: number }[]) => bs.map((b) => b.id).sort((x, y) => x - y);
    const start = movePoses(d.before.buildings, d.after.buildings, 0);
    expect(start.poses.size).toBe(0);
    expect(start.buildings).toEqual(d.before.buildings);
    const mid = movePoses(d.before.buildings, d.after.buildings, 0.5);
    expect(mid.poses.size).toBeGreaterThan(0);
    expect([...mid.poses.values()].every((p) => p.lift > 0)).toBe(true);
    expect(ids(mid.buildings)).toEqual(ids(d.before.buildings));
    const end = movePoses(d.before.buildings, d.after.buildings, 1);
    expect(end.buildings).toEqual(d.after.buildings);
    expect(d.moved).toBeGreaterThan(0);
  });

  it('AFTER empties every field, forest and boulder in the picture and finishes every build site; BEFORE does not', () => {
    const start = (s: 'before' | 'after') => replayFrame(rep(s), 0, d[s].buildings);
    const b = cleared(start('before'), end('before')), a = cleared(start('after'), end('after'));
    // every resource tile that starts with stock counts (the view box is the owned tiles plus a margin: all in frame)
    const stocked = (s: 'before' | 'after') => Object.values(d[s].harvest.traced.stock ?? {}).filter((x) => x.held > 0).length;
    expect(a.tiles).toBe(stocked('after'));
    expect(b.tiles).toBe(stocked('before'));
    expect(a.tiles).toBeGreaterThan(30);
    expect(a.empty).toBe(a.tiles);
    expect(a.sites).toBeGreaterThan(0);
    expect(a.done).toBe(a.sites);
    expect(b.empty).toBeLessThan(b.tiles);
    expect(clearedLine(b, a)).toBe(`Before: ${b.empty} of ${b.tiles} fields, forests and boulders emptied, ${b.done} of ${b.sites} building sites finished. `
      + 'After: every field, forest and boulder emptied and every building site finished.');
    expect(clearedLine(b, { ...a, empty: a.tiles - 2 })).toContain(`After: ${a.tiles - 2} of ${a.tiles} fields, forests and boulders emptied, ${a.done} of ${a.sites} building sites finished.`);
  });

  it('the frame-by-frame move (the poses Intro.tsx writes into the map) matches movePoses', () => {
    const steps = moveSteps(d.before.buildings, d.after.buildings);
    expect(steps.length).toBe(d.moved);
    for (const u of [0, 0.1, 0.33, 0.5, 0.77, 0.99]) {
      const m = movePoses(d.before.buildings, d.after.buildings, u);
      for (const st of steps) {
        const e = moveShare(st, steps.length, u);
        const want = m.poses.get(st.id);
        if (e >= 1) {
          // landed: movePoses draws it on its new cells; the intro's pose until then is the full slide, set down
          expect(m.buildings.find((b) => b.id === st.id)).toEqual(st.to);
          expect(poseOf(st, e).lift).toBe(0);
        } else if (e > 0) {
          const p = poseOf(st, e);
          expect(p.dx).toBeCloseTo(want!.dx, 9);
          expect(p.dy).toBeCloseTo(want!.dy, 9);
          expect(p.angle).toBeCloseTo(want!.angle, 9);
          expect(p.lift).toBeCloseTo(want!.lift, 9);
        } else {
          expect(want).toBeUndefined();
        }
      }
    }
  });

  it('plays before, then the moves, then after, then holds', () => {
    const T = timeline(rep('before'), rep('after'));
    expect(0).toBeLessThan(T.a);
    expect(T.a).toBeLessThan(T.b);
    expect(T.b).toBeLessThan(T.c);
    expect(T.c).toBeLessThan(T.d);
    expect(T.total).toBe(T.d);
    expect([0, T.a - 0.01, T.a, T.b - 0.01, T.b, T.c - 0.01, T.c, T.d - 0.01].map((t) => sceneAt(T, t))).toEqual([0, 0, 1, 1, 2, 2, 3, 3]);
  });
});

describe('intro on canvas (lib/introPaint)', () => {
  const frame = (() => { const v = viewBox(d.map); return { x0: v.x0, y1: v.y1, vw: v.x1 - v.x0 + 0.7, vh: v.y1 - v.y0 + 1.2 }; })();

  it('draws a building on the map again only when its tile or site crosses a step: a few per frame, not the town', () => {
    for (const s of ['before', 'after'] as const) {
      const r = rep(s);
      const frames = Math.ceil((r.duration / 2.4) * 60); // the replay at the intro's speed, 60 frames a second
      let last = new Map<number, string>(), redrawn = 0, worst = 0;
      for (let i = 0; i <= frames; i++) {
        const f = replayFrame(r, Math.min(r.duration, (i / 60) * 2.4), d[s].buildings);
        const now = new Map(d[s].buildings.map((b) => [b.id, standKey({ b, stock: f.layers.stock?.get(b.id), built: f.layers.built?.get(b.id) })]));
        if (i > 0) {
          const n = [...now].filter(([id, k]) => last.get(id) !== k).length;
          redrawn += n;
          worst = Math.max(worst, n);
        }
        last = now;
      }
      // the SVG painted all 96 buildings on every frame a tile changed; here only the changed ones, a box each
      expect(redrawn / frames).toBeLessThan(2);
      expect(worst).toBeLessThan(12);
      expect(redrawn).toBeGreaterThan(5); // and they do change while the tiles empty
    }
  });

  it('a step is 1/STEPS; the last bit of stock still shows as not empty until it is gone', () => {
    expect(quant(0)).toBe(0);
    expect(quant(1)).toBe(STEPS);
    expect(quant(0.5)).toBe(STEPS / 2);
    const b = d.after.buildings[0];
    expect(standKey({ b, stock: 0.5 })).not.toBe(standKey({ b, stock: 0.4 }));
    expect(standKey({ b, stock: 0.5 })).toBe(standKey({ b, stock: 0.5 + 0.2 / STEPS }));
    expect(standKey({ b, stock: 1 / (STEPS * 4) })).not.toBe(standKey({ b, stock: 0 })); // a crumb left is not empty yet
    expect(cellAlpha(1)).toBe(1);
    expect(cellAlpha(0)).toBeCloseTo(0.35, 9);
  });

  it('every building gets its map colour and an icon inside its own cells', () => {
    for (const b of d.after.buildings) {
      expect(fillOf(b, FALLBACK)).toMatch(/^#[0-9a-f]{6}$/);
      const ib = iconBox(frame, b);
      expect(ib.size).toBeGreaterThan(0.2);
      expect(ib.size).toBeLessThanOrEqual(0.82 * 1.1 + 1e-9);
    }
    const fields = d.after.buildings.filter((b) => b.role === 'resource');
    expect(new Set(fields.map((b) => fillOf(b, FALLBACK))).size).toBeGreaterThan(1); // wheat, forest and stone differ
  });

  it('letterboxes the town in any canvas like the SVG did, and draws nothing (no error) where there is no canvas', () => {
    const P = new IntroPainter(d.map, frame, FALLBACK, 780, 1200);
    expect(P.s).toBeCloseTo(780 / frame.vw, 9);
    expect(P.ox).toBe(0);
    expect(P.oy).toBeGreaterThan(0);
    const W = new IntroPainter(d.map, frame, FALLBACK, 2000, 600);
    expect(W.s).toBeCloseTo(600 / frame.vh, 9);
    expect(W.ox).toBeGreaterThan(0);
    expect(P.groundBitmap()).toBeNull(); // Node: no canvas
    expect(P.sprite(d.after.buildings[0], 'full')).toBeNull();
    expect(P.spriteCount).toBe(0);
  });
});
