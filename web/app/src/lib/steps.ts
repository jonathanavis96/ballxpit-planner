// The step player's model: layout.sequence's moves (the order the game can follow, with parking moves) grouped
// into plain-word steps, and the picture at any point of the timeline (T = number of moves done, fractional
// while a move is under way).
import type { BuildingView, MapInfo, Rot } from '../engine';
import type { MoveStep } from '../engine/types';
import { centre, viewAt, type Arrow, type Ghost, type Layers, type Pose } from './scene';

export interface StepGroup {
  /** indexes into the move list, in order */
  units: number[];
  kind: 'move' | 'turn' | 'swap' | 'lift' | 'drop';
  text: string;
  /** buildings it touches */
  ids: number[];
}

const turnWords = (n: number) => (n === 1 ? 'a quarter turn' : n === 2 ? 'a half turn' : 'three quarter turns');

function distance(dx: number, dy: number): string {
  const parts: string[] = [];
  if (dx) parts.push(`${Math.abs(dx)} ${dx > 0 ? 'right' : 'left'}`);
  if (dy) parts.push(`${Math.abs(dy)} ${dy > 0 ? 'up' : 'down'}`);
  return parts.join(' and ');
}

/** Group the moves into steps a person reads: swaps, turns, moves, lifts out of the way and drops back. */
export function groupSteps(map: MapInfo, steps: MoveStep[]): StepGroup[] {
  const byId = new Map(map.buildings.map((b) => [b.id, b]));
  const nameCount = new Map<string, number>();
  map.buildings.forEach((b) => nameCount.set(b.name, (nameCount.get(b.name) ?? 0) + 1));
  const cellsOf = (id: number, p: [number, number, number]) => {
    const b = byId.get(id);
    return b ? viewAt(map, b, p[0], p[1], (p[2] % 4) as Rot).cells : [];
  };
  const overlap = (a: [number, number][], b: [number, number][]) => {
    const s = new Set(a.map(([x, y]) => `${x},${y}`));
    return b.some(([x, y]) => s.has(`${x},${y}`));
  };
  const the = (id: number, at?: [number, number, number]) => {
    const b = byId.get(id);
    if (!b) return `building ${id}`;
    return (nameCount.get(b.name) ?? 1) > 1 && at ? `the ${b.name} at ${at[0]},${at[1]}` : `the ${b.name}`;
  };
  const out: StepGroup[] = [];
  const used = new Set<number>();
  for (let i = 0; i < steps.length; i++) {
    if (used.has(i)) continue;
    const s = steps[i];
    if (s.parking) {
      const j = i + 1, k = i + 2;
      const B = steps[j], A2 = steps[k];
      if (B && A2 && !B.parking && A2.id === s.id && B.id !== s.id
        && overlap(cellsOf(B.id, B.to), cellsOf(s.id, s.from)) && overlap(cellsOf(s.id, A2.to), cellsOf(B.id, B.from))) {
        used.add(i); used.add(j); used.add(k);
        out.push({ units: [i, j, k], kind: 'swap', ids: [s.id, B.id], text: `Swap ${the(s.id, s.from)} and ${the(B.id, B.from)}` });
        continue;
      }
      used.add(i);
      out.push({ units: [i], kind: 'lift', ids: [s.id], text: `Lift ${the(s.id, s.from)} out of the way for now` });
      continue;
    }
    used.add(i);
    const parked = steps.slice(0, i).some((q) => q.id === s.id && q.parking);
    const dx = s.to[0] - s.from[0], dy = s.to[1] - s.from[1];
    const turns = ((s.to[2] - s.from[2]) % 4 + 4) % 4;
    const name = the(s.id, parked ? undefined : s.from);
    if (parked) {
      out.push({ units: [i], kind: 'drop', ids: [s.id], text: `Put ${name} down in its new place${turns ? `, ${turnWords(turns)}` : ''}` });
    } else if (!dx && !dy) {
      out.push({ units: [i], kind: 'turn', ids: [s.id], text: `Turn ${name} ${turnWords(turns)}` });
    } else {
      out.push({ units: [i], kind: 'move', ids: [s.id], text: `Move ${name}: ${distance(dx, dy)}${turns ? `, with ${turnWords(turns)}` : ''}` });
    }
  }
  return out;
}

const ease = (f: number) => (f < 0.5 ? 4 * f * f * f : 1 - Math.pow(-2 * f + 2, 3) / 2);

/** Positions of every building after the first n moves. */
export function positionsAfter(base: BuildingView[], steps: MoveStep[], n: number): Map<number, [number, number, Rot]> {
  const pos = new Map(base.map((b) => [b.id, [b.x, b.y, b.rot] as [number, number, Rot]]));
  for (let i = 0; i < Math.min(n, steps.length); i++) {
    const s = steps[i];
    pos.set(s.id, [s.to[0], s.to[1], (s.to[2] % 4) as Rot]);
  }
  return pos;
}

/** The picture at time T: buildings at their committed places, the moving one with a pose, the current move's
 *  arrow, future destinations as faint ghosts, parking spots marked. */
export function frameAt(map: MapInfo, base: BuildingView[], steps: MoveStep[], T: number): { buildings: BuildingView[]; layers: Layers; current: number } {
  const n = Math.max(0, Math.min(steps.length, Math.floor(T + 1e-9)));
  const f = Math.max(0, Math.min(1, T - n));
  const pos = positionsAfter(base, steps, n);
  const buildings = base.map((b) => {
    const p = pos.get(b.id)!;
    return p[0] === b.x && p[1] === b.y && p[2] === b.rot ? b : viewAt(map, b, p[0], p[1], p[2]);
  });
  const layers: Layers = { poses: new Map<number, Pose>(), ghosts: [] as Ghost[], focus: [] };
  const cur = steps[n];
  if (cur) {
    const b = buildings.find((x) => x.id === cur.id);
    if (b) {
      const toV = viewAt(map, b, cur.to[0], cur.to[1], (cur.to[2] % 4) as Rot);
      const c0 = centre(b.cells), c1 = centre(toV.cells);
      const turns = ((cur.to[2] - cur.from[2]) % 4 + 4) % 4;
      const dir = turns === 3 ? -1 : turns;
      const e = ease(Math.min(1, f / 0.78));
      if (f > 0) layers.poses!.set(b.id, { dx: (c1[0] - c0[0]) * e, dy: (c1[1] - c0[1]) * e, angle: dir * 90 * e, lift: Math.sin(Math.PI * Math.min(1, f / 0.78)) });
      const arrow: Arrow = { from: c0, to: c1, lift: cur.parking };
      layers.arrow = c0[0] === c1[0] && c0[1] === c1[1] ? null : arrow;
      layers.focus = [b.id];
      layers.ghosts!.push({ id: b.id, cells: toV.cells, kind: cur.parking ? 'parking' : 'future' });
    }
  }
  // where each building still to move ends up
  const last = new Map<number, MoveStep>();
  steps.slice(n + 1).forEach((s) => last.set(s.id, s));
  for (const [id, s] of last) {
    if (cur && id === cur.id && !cur.parking) continue;
    const b = base.find((x) => x.id === id);
    if (b) layers.ghosts!.push({ id, cells: viewAt(map, b, s.to[0], s.to[1], (s.to[2] % 4) as Rot).cells, kind: 'future' });
  }
  return { buildings, layers, current: n };
}

/** Which group a move index belongs to. */
export function groupOf(groups: StepGroup[], unit: number): number {
  return groups.findIndex((g) => g.units.includes(unit));
}

// ---------------------------------------------------------------- why each step, and where the save is

/** Each group's reason in a few words: what it makes room for, whose spot it takes, or that its spot is free. */
export function stepReasons(map: MapInfo, steps: MoveStep[], groups: StepGroup[]): string[] {
  const byId = new Map(map.buildings.map((b) => [b.id, b]));
  const cells = (id: number, p: [number, number, number]) => {
    const b = byId.get(id);
    return new Set((b ? viewAt(map, b, p[0], p[1], (p[2] % 4) as Rot).cells : []).map(([x, y]) => `${x},${y}`));
  };
  const hits = (a: Set<string>, b: Set<string>) => { for (const k of a) if (b.has(k)) return true; return false; };
  const name = (id: number) => byId.get(id)?.name ?? 'another building';
  /** the first later move (of another building) that lands where move i stood */
  const roomFor = (i: number, until = steps.length) => {
    const from = cells(steps[i].id, steps[i].from);
    for (let j = i + 1; j < until; j++) if (steps[j].id !== steps[i].id && hits(cells(steps[j].id, steps[j].to), from)) return steps[j].id;
    return null;
  };
  /** the last earlier move (of another building) that left where move i lands */
  const takes = (i: number) => {
    const to = cells(steps[i].id, steps[i].to);
    for (let j = i - 1; j >= 0; j--) if (steps[j].id !== steps[i].id && hits(cells(steps[j].id, steps[j].from), to)) return steps[j].id;
    return null;
  };
  return groups.map((g) => {
    const i = g.units[0];
    if (g.kind === 'swap') return 'They trade places: one waits on a free spot';
    if (g.kind === 'lift') { const r = roomFor(i); return r != null ? `Makes room for the ${name(r)}` : 'Clears the way for now'; }
    if (g.kind === 'drop') return 'Back from its temporary spot';
    const t = takes(i), r = roomFor(i);
    if (t != null && r != null) return `Takes the ${name(t)}'s old spot, makes room for the ${name(r)}`;
    if (t != null) return `The ${name(t)} has made room for it`;
    if (r != null) return `Makes room for the ${name(r)}`;
    return g.kind === 'turn' ? 'Faces its best way' : 'Its new spot is free';
  });
}

/** Where the save stands against the order: `done` moves are in (the most that match), or null when the save matches
 *  no point of it (`off`: the buildings that differ from the end). `at`: each moving building's spot in the save. */
export interface SaveStep { done: number | null; off: number[] }

/** The furthest point of the order the save's positions match (cells compared, so a turn the game shows the same is
 *  the same). `at` holds the save's spot of every building of the order that is not where the order ends. */
export function saveStep(map: MapInfo, base: BuildingView[], steps: MoveStep[], at: Map<number, [number, number, number]>): SaveStep {
  const byId = new Map(base.map((b) => [b.id, b]));
  const ids = [...new Set(steps.map((s) => s.id))];
  const key = (id: number, p: [number, number, number]) => {
    const b = byId.get(id);
    return b ? viewAt(map, b, p[0], p[1], (((p[2] % 4) + 4) % 4) as Rot).cells.map(([x, y]) => `${x},${y}`).sort().join(' ') : '';
  };
  const end = positionsAfter(base, steps, steps.length);
  const saved = new Map(ids.map((id) => [id, key(id, at.get(id) ?? end.get(id)!)]));
  for (let n = steps.length; n >= 0; n--) {
    const pos = positionsAfter(base, steps, n);
    if (ids.every((id) => key(id, pos.get(id)!) === saved.get(id))) return { done: n, off: [] };
  }
  return { done: null, off: ids.filter((id) => saved.get(id) !== key(id, end.get(id)!)) };
}

/** The group a number of moves done ends: the groups wholly done. */
export function groupsDone(groups: StepGroup[], moves: number): number {
  return groups.filter((g) => g.units[g.units.length - 1] < moves).length;
}
