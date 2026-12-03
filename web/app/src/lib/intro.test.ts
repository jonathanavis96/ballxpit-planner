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
import { afterLine, beforeLine, coverage, MARGIN, movePoses, RESOURCES, timeline, totals, type IntroData, type IntroLaunch } from './intro';
import { replayFrame, toReplay } from './replay';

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

  it('plays before, then the moves, then after, then holds', () => {
    const T = timeline(rep('before'), rep('after'));
    expect(0).toBeLessThan(T.a);
    expect(T.a).toBeLessThan(T.b);
    expect(T.b).toBeLessThan(T.c);
    expect(T.c).toBeLessThan(T.d);
    expect(T.total).toBe(T.d);
  });
});
