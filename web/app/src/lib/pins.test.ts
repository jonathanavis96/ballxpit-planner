import { describe, expect, it } from 'vitest';
import type { BuildingView } from '../engine';
import { inCells, PIN_R, pinRadius, placePins, renderedPxPerTile } from './pins';

const bld = (id: number, cells: [number, number][], name = `B${id}`): BuildingView =>
  ({ id, name, type: 'kX', x: cells[0][0], y: cells[0][1], rot: 0, lvl: 0, role: 'resource', cells, card: [], planned: false, state: 'kIdle' }) as unknown as BuildingView;

describe('placePins', () => {
  it('puts each pin in the top-left cell of its building and numbers them in order', () => {
    const bs = [bld(1, [[2, 3], [3, 3], [2, 4], [3, 4]]), bld(2, [[8, 0]])];
    const pins = placePins([{ id: 2, x: 0, y: 0, text: '+1 stone a harvest' }, { id: 1, x: 0, y: 0, text: '+2 wood a harvest' }], bs);
    expect(pins.map((p) => p.n)).toEqual([1, 2]);
    expect(pins[0]).toMatchObject({ id: 2, where: 'B2 at 8,0', tone: 'up' });
    // building 1's top row is y 4, its left cell x 2: the pin sits in that cell's top-left corner
    expect(pins[1].x).toBeCloseTo(2 + 0.1 + PIN_R);
    expect(pins[1].y).toBeCloseTo(4 + 0.9 - PIN_R);
  });

  it('never puts two pins on top of each other', () => {
    // three one-cell buildings side by side, and a callout twice on one building
    const bs = [bld(1, [[0, 0]]), bld(2, [[1, 0]]), bld(3, [[2, 0]])];
    const cs = [1, 2, 3, 2].map((id) => ({ id, x: 0, y: 0, text: 't' }));
    for (const r of [PIN_R, pinRadius(15)]) {
      const pins = placePins(cs, bs, r);
      for (let i = 0; i < pins.length; i++) for (let j = i + 1; j < pins.length; j++) {
        expect(Math.hypot(pins[i].x - pins[j].x, pins[i].y - pins[j].y)).toBeGreaterThanOrEqual(2 * r);
      }
    }
  });

  it('ties every pin pushed off its own building back to it with a leader (three one-cell buildings, phone size)', () => {
    // Codex review on PR #15: at pinRadius(15) the old fallback put building 2's pin on building 3 and building 3's
    // beyond all three, with nothing on the map to show which building each pin meant
    const bs = [bld(1, [[0, 0]]), bld(2, [[1, 0]]), bld(3, [[2, 0]])];
    const pins = placePins([1, 2, 3].map((id) => ({ id, x: 0, y: 0, text: 't' })), bs, pinRadius(15));
    const own = (id: number) => bs.find((b) => b.id === id)!.cells;
    // building 1 keeps its pin on itself; building 2, squeezed between two pins, has no room and must point back
    expect(pins[0]).toMatchObject({ id: 1, leader: null });
    expect(pins[1].leader).toEqual({ x: 1.5, y: 0.5 });
    expect(pins.some((q) => q.leader)).toBe(true);
    for (const q of pins) {
      // a pin whose centre is outside its own building always carries a leader
      if (!inCells(own(q.id), q.x, q.y)) expect(q.leader).not.toBeNull();
      if (q.leader) {
        // the leader ends on the pin's own building, at its centre
        expect(inCells(own(q.id), q.leader!.x, q.leader!.y)).toBe(true);
        expect(q.leader).toEqual({ x: own(q.id)[0][0] + 0.5, y: own(q.id)[0][1] + 0.5 });
      }
      // a moved pin covers no pinned building's centre, so every leader's dot stays in sight
      if (q.leader) for (const b of bs) expect(Math.hypot(b.cells[0][0] + 0.5 - q.x, b.cells[0][1] + 0.5 - q.y)).toBeGreaterThan(pinRadius(15));
      // never on some other building without a leader saying whose it is
      for (const b of bs) if (b.id !== q.id && inCells(b.cells, q.x, q.y)) expect(q.leader).not.toBeNull();
    }
  });

  it('keeps a crowded pin inside its own building when the building has room', () => {
    // a 2x1 building next to a pinned one-cell building: its first corner is too close, its right-hand cell is not
    const bs = [bld(1, [[0, 0]]), bld(2, [[1, 0], [2, 0]])];
    const r = pinRadius(15);
    const pins = placePins([1, 2].map((id) => ({ id, x: 0, y: 0, text: 't' })), bs, r);
    expect(inCells(bs[1].cells, pins[1].x, pins[1].y)).toBe(true);
    expect(pins.every((q) => q.leader === null)).toBe(true);
    expect(Math.hypot(pins[0].x - pins[1].x, pins[0].y - pins[1].y)).toBeGreaterThanOrEqual(2 * r);
  });

  it('keeps every pin circle inside the map on a crowded top row and in a corner, leaders intact', () => {
    // Codex review round 2 on PR #15: three one-cell buildings on the grid's top row put the second pin at y = H + 0.953
    // at pinRadius(15), above the map's top edge, so the number was clipped while the key still listed it
    const H = 6, W = 10;
    const bounds = { x0: 0, y0: 0, x1: W, y1: H };
    const layouts: [string, BuildingView[]][] = [
      ['top row', [bld(1, [[3, H - 1]]), bld(2, [[4, H - 1]]), bld(3, [[5, H - 1]])]],
      ['top-left corner', [bld(1, [[0, H - 1]]), bld(2, [[1, H - 1]]), bld(3, [[0, H - 2]]), bld(4, [[1, H - 2]])]],
      ['top-right corner', [bld(1, [[W - 1, H - 1]]), bld(2, [[W - 2, H - 1]]), bld(3, [[W - 1, H - 2]]), bld(4, [[W - 3, H - 1]])]],
    ];
    for (const [name, bs] of layouts) {
      for (const r of [PIN_R, pinRadius(15)]) {
        const pins = placePins(bs.map((b) => ({ id: b.id, x: 0, y: 0, text: 't' })), bs, r, bounds);
        const own = (id: number) => bs.find((b) => b.id === id)!.cells;
        for (const q of pins) {
          const at = `${name}, r ${r.toFixed(3)}, pin ${q.n} at ${q.x.toFixed(3)},${q.y.toFixed(3)}`;
          expect(q.x - r, at).toBeGreaterThanOrEqual(bounds.x0 - 1e-9);
          expect(q.x + r, at).toBeLessThanOrEqual(bounds.x1 + 1e-9);
          expect(q.y - r, at).toBeGreaterThanOrEqual(bounds.y0 - 1e-9);
          expect(q.y + r, at).toBeLessThanOrEqual(bounds.y1 + 1e-9);
          // a pin off its own building still points back to it
          if (!inCells(own(q.id), q.x, q.y)) expect(q.leader, at).toEqual({ x: own(q.id)[0][0] + 0.5, y: own(q.id)[0][1] + 0.5 });
        }
        for (let i = 0; i < pins.length; i++) for (let j = i + 1; j < pins.length; j++) {
          expect(Math.hypot(pins[i].x - pins[j].x, pins[i].y - pins[j].y)).toBeGreaterThanOrEqual(2 * r);
        }
        // at phone size the top row is too tight for every pin to stay home: some pin was displaced and kept its leader
        if (r > PIN_R) expect(pins.some((q) => q.leader), `${name}`).toBe(true);
      }
    }
  });

  it('keeps pins at least 10 px across on a small map', () => {
    expect(pinRadius(null)).toBe(PIN_R);
    expect(pinRadius(60)).toBe(PIN_R);
    expect(pinRadius(15) * 15).toBeCloseTo(10);
  });

  // Codex review on PR #15, round 3: on a short or landscape screen app.css caps the map's height (100vh - 210px) while
  // its width stays 100%, so the SVG draws the map to fit the height; width / viewBox width overstated the scale and
  // shrank the pins below 10 px.
  it('measures the scale the map is drawn at, not the width of its box', () => {
    // a 30 x 20 tile map in a 1200 x 390 box (a 1440 x 600 window): drawn at 390 / 20 = 19.5 px a tile, not 40
    expect(renderedPxPerTile({ width: 1200, height: 390 }, 30, 20)).toBeCloseTo(19.5);
    // a landscape phone (844 x 390): the box is 800 x 180, the map 9 px a tile, and the pin still 10 px across
    const s = renderedPxPerTile({ width: 800, height: 180 }, 30, 20)!;
    expect(s).toBeCloseTo(9);
    expect(pinRadius(s) * s).toBeCloseTo(10);
    // a tall box: the width limits it
    expect(renderedPxPerTile({ width: 300, height: 900 }, 30, 20)).toBeCloseTo(10);
    // not laid out yet
    expect(renderedPxPerTile({ width: 0, height: 0 }, 30, 20)).toBeNull();
  });
});
