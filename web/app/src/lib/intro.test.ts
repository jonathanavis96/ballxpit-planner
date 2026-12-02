// The opening animation's data and clock: the bundled town replays with real bounces (toReplay matches bounces to
// path points by exact time, so rounded times would show 0 bounces), carries nothing about the player, and the move
// scene goes from the saved layout to the planned one.
import { describe, expect, it, vi } from 'vitest';
vi.mock('../engine', () => ({ engine: {} }));

import raw from '../data/intro.json';
import { movePoses, timeline, type IntroData } from './intro';
import { replayFrame, toReplay } from './replay';

const d = raw as unknown as IntroData;
const rep = (s: 'before' | 'after') => toReplay(d[s].harvest, null);

describe('intro data', () => {
  it('replays both harvests with bounces, and the new layout earns more build points', () => {
    const end = (s: 'before' | 'after') => replayFrame(rep(s), rep(s).duration, d[s].buildings);
    const b = end('before'), a = end('after');
    expect(b.bounces).toBeGreaterThan(20);
    expect(a.bounces).toBeGreaterThan(20);
    expect(a.got.bp ?? 0).toBeGreaterThan(b.got.bp ?? 0);
  });

  it('holds positions and paths only: no player names, file paths or save text', () => {
    const s = JSON.stringify(raw);
    expect(s).not.toMatch(/Users|AppData|\.yankai|\\\\/i);
    for (const b of [...d.before.buildings, ...d.after.buildings]) expect(b.card).toEqual([]);
    expect(Object.keys(raw)).not.toContain('town');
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

  it('plays before, then the moves, then after, then holds', () => {
    const T = timeline(rep('before'), rep('after'));
    expect(0).toBeLessThan(T.a);
    expect(T.a).toBeLessThan(T.b);
    expect(T.b).toBeLessThan(T.c);
    expect(T.c).toBeLessThan(T.d);
    expect(T.total).toBe(T.d);
  });
});
