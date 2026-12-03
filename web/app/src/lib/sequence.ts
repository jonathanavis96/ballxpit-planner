// The order of moves the game can follow from the save to a layout: tools/layout.py `sequence` and `replay_check`,
// ported. Each placement lands on owned tiles free at that moment (a building's own old cells count as free: it is
// picked up first); when every remaining move is blocked (a cycle), the blocker is parked in the top rows and moved
// again later. The deterministic order is tried first; when it parks buildings round in a circle (it can, as in
// Python), an order that tries every blocker and spot and keeps the one that frees the most moves; then seeded random orders (layout.py tries 400; here up to
// 3,000 within 2.5 s, since the engine's search does not sequence its result), and the shortest found wins.
// All of it stops at one time limit (4 Dec: on a big town with ~100 moves the lookahead and the 400 random orders, which
// had none, ran for minutes on the page: it froze, so a search looked like it never ended and could not be stopped). The
// page runs it in a worker it can end (lib/moveOrder.ts).
// The random draws use their own generator, so a randomised order can differ from Python's; every result is
// replay-checked before it is returned.
import type { BuildingView, Layout, MapInfo, Rot } from '../engine';

export interface MoveStep { step: number; id: number; name: string; from: [number, number, number]; to: [number, number, number]; turns: number; parking: boolean }

const PARK_ROWS = [11, 10, 9];
const k = (x: number, y: number) => `${x},${y}`;

function rng(seed: number) {
  let a = (seed + 0x9e3779b9) >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

interface B { id: number; type: string; name: string; x: number; y: number; rot: Rot }

/** Thrown when the time limit is reached before an order was found. */
export class OutOfTime extends Error {
  constructor() { super('no order found in the time allowed'); this.name = 'OutOfTime'; }
}

function once(map: MapInfo, base: BuildingView[], final: Layout, rand: (() => number) | null, lookahead = false, end = Infinity): MoveStep[] {
  const inTime = () => { if (performance.now() > end) throw new OutOfTime(); };
  const fp = (t: string, r: number) => map.defs[t]?.fp[r]?.cells ?? [[0, 0]];
  const cellsOf = (b: { type: string; x: number; y: number; rot: number }) => fp(b.type, b.rot).map(([a, c]) => [b.x + a, b.y + c] as [number, number]);
  const relKey = (t: string, r: number) => fp(t, r).map(([a, c]) => k(a, c)).sort().join('|');
  const tiles = new Set(map.tiles.map(([x, y]) => k(x, y)));
  const cur = new Map<number, B>(base.filter((b) => !b.planned).map((b) => [b.id, { id: b.id, type: b.type, name: b.name, x: b.x, y: b.y, rot: b.rot }]));
  const goal = new Map<number, B>();
  for (const [ids, p] of Object.entries(final)) {
    const c = cur.get(Number(ids));
    if (c) goal.set(c.id, { ...c, x: p.x, y: p.y, rot: p.rot });
  }
  const same = (a: B, b: B) => { const s = new Set(cellsOf(a).map(([x, y]) => k(x, y))); const t = cellsOf(b); return t.length === s.size && t.every(([x, y]) => s.has(k(x, y))); };
  const todo = [...goal.keys()].filter((id) => !same(cur.get(id)!, goal.get(id)!));
  const occ = new Map<string, number>();
  for (const b of cur.values()) for (const [x, y] of cellsOf(b)) occ.set(k(x, y), b.id);
  const steps: MoveStep[] = [];
  const place = (id: number, x: number, y: number, rot: Rot, parked = false) => {
    const b = cur.get(id)!;
    steps.push({ step: steps.length + 1, id, name: b.name, from: [b.x, b.y, b.rot], to: [x, y, rot], turns: ((rot - b.rot) % 4 + 4) % 4, parking: parked });
    for (const [cx, cy] of cellsOf(b)) occ.delete(k(cx, cy));
    b.x = x; b.y = y; b.rot = rot;
    for (const [cx, cy] of cellsOf(b)) occ.set(k(cx, cy), id);
  };
  const fits = (id: number, x: number, y: number, rot: number) => fp(cur.get(id)!.type, rot).every(([a, c]) => {
    const key = k(x + a, y + c);
    const o = occ.get(key);
    return tiles.has(key) && (o == null || o === id);
  });
  const minRot = (g: B, from: number): Rot => {
    const want = relKey(g.type, g.rot);
    let best = g.rot, bp = 9;
    for (let r = 0; r < 4; r++) if (map.defs[g.type]?.fp[r] && relKey(g.type, r) === want && ((r - from) % 4 + 4) % 4 < bp) { best = r as Rot; bp = ((r - from) % 4 + 4) % 4; }
    return best as Rot;
  };
  const xs = [...new Set(map.tiles.map((t) => t[0]))].sort((a, b) => a - b);
  const ys = [...new Set(map.tiles.map((t) => t[1]))].sort((a, b) => b - a);
  const candAll: [number, number][] = [];
  { const sn = new Set<string>(); for (const y of [...PARK_ROWS, ...ys]) for (const x of xs) if (!sn.has(k(x, y))) { sn.add(k(x, y)); candAll.push([x, y]); } }
  const visited = new Set<string>();
  let guard = 0;
  while (todo.length && guard++ < 500) {
    inTime();
    let progress = false;
    for (const id of [...todo]) {
      const g = goal.get(id)!;
      const rot = minRot(g, cur.get(id)!.rot);
      if (fits(id, g.x, g.y, rot)) { place(id, g.x, g.y, rot); todo.splice(todo.indexOf(id), 1); progress = true; }
    }
    if (progress) continue;
    const need = new Map<number, number>();
    for (const id of todo) for (const [x, y] of cellsOf(goal.get(id)!)) {
      const o = occ.get(k(x, y));
      if (o != null && o !== id) need.set(o, (need.get(o) ?? 0) + 1);
    }
    if (!need.size) break;
    let blocker: number;
    if (!rand) {
      blocker = [...need.keys()].reduce((a, b) => {
        const ka = [todo.includes(a) ? 1 : 0, need.get(a)!], kb = [todo.includes(b) ? 1 : 0, need.get(b)!];
        return kb[0] > ka[0] || (kb[0] === ka[0] && kb[1] > ka[1]) ? b : a;
      });
    } else {
      const ids = [...need.keys()].sort((a, b) => a - b);
      blocker = ids[Math.floor(rand() * ids.length)];
    }
    const b = cur.get(blocker)!;
    const reserved = new Set(todo.flatMap((id) => cellsOf(goal.get(id)!).map(([x, y]) => k(x, y))));
    const cand: [number, number][] = [];
    const seen = new Set<string>();
    for (const y of [...PARK_ROWS, ...ys]) for (const x of xs) if (!seen.has(k(x, y))) { seen.add(k(x, y)); cand.push([x, y]); }
    const clear = (x: number, y: number, rot: number) => fp(b.type, rot).every(([a, c]) => !reserved.has(k(x + a, y + c)));
    if (lookahead) {
      // try every blocker and parking spot; keep the pair after which the most moves can be made at once, never
      // returning to a state already seen (the plain order can park buildings round in a circle)
      const stateKey = () => [...cur.values()].map((q) => `${q.id}:${q.x},${q.y},${q.rot}`).join(';');
      visited.add(stateKey());
      let bestPick: { id: number; spot: [number, number, Rot]; score: number } | null = null;
      for (const cand of [...need.keys()]) {
        inTime();
        const cb = cur.get(cand)!;
        const save = { x: cb.x, y: cb.y, rot: cb.rot };
        for (const [x, y] of candAll) for (let r = 0; r < 4; r++) {
          if (!map.defs[cb.type]?.fp[r] || !fits(cand, x, y, r)) continue;
          // simulate: park, then count the moves that fit straight away
          for (const [cx, cy] of cellsOf(cb)) occ.delete(k(cx, cy));
          cb.x = x; cb.y = y; cb.rot = r as Rot;
          for (const [cx, cy] of cellsOf(cb)) occ.set(k(cx, cy), cand);
          const key = stateKey();
          let score = -1;
          if (!visited.has(key)) {
            score = 0;
            for (const id of todo) {
              if (id === cand) continue;
              const g = goal.get(id)!;
              if (fits(id, g.x, g.y, minRot(g, cur.get(id)!.rot))) score += 10;
            }
            const resv = cellsOf(cb).filter(([cx, cy]) => reserved.has(k(cx, cy))).length;
            score -= resv;
          }
          for (const [cx, cy] of cellsOf(cb)) occ.delete(k(cx, cy));
          cb.x = save.x; cb.y = save.y; cb.rot = save.rot;
          for (const [cx, cy] of cellsOf(cb)) occ.set(k(cx, cy), cand);
          if (score >= 0 && (!bestPick || score > bestPick.score)) bestPick = { id: cand, spot: [x, y, r as Rot], score };
        }
      }
      if (!bestPick) throw new Error('no free parking spot');
      place(bestPick.id, bestPick.spot[0], bestPick.spot[1], bestPick.spot[2], true);
      visited.add(stateKey());
      if (!todo.includes(bestPick.id)) todo.push(bestPick.id);
      continue;
    }
    let spot: [number, number, Rot] | null = null;
    for (const strict of [true, false]) {
      if (rand) {
        const opts: [number, number, Rot][] = [];
        for (const [x, y] of cand) for (let r = 0; r < 4; r++) if (map.defs[b.type]?.fp[r] && fits(blocker, x, y, r) && (!strict || clear(x, y, r))) opts.push([x, y, r as Rot]);
        if (opts.length) { spot = opts[Math.floor(rand() * opts.length)]; break; }
      } else {
        for (const [x, y] of cand) {
          for (const r of [b.rot, ...[0, 1, 2, 3].filter((q) => q !== b.rot)]) {
            if (map.defs[b.type]?.fp[r] && fits(blocker, x, y, r) && (!strict || clear(x, y, r))) { spot = [x, y, r as Rot]; break; }
          }
          if (spot) break;
        }
        if (spot) break;
      }
    }
    if (!spot) throw new Error('no free parking spot');
    place(blocker, spot[0], spot[1], spot[2], true);
    if (!todo.includes(blocker)) todo.push(blocker);
  }
  if (todo.length) throw new Error('could not order the moves');
  // replay check: every placement on free owned tiles, the end state equal to the layout
  const chk = new Map<number, B>(base.filter((q) => !q.planned).map((q) => [q.id, { id: q.id, type: q.type, name: q.name, x: q.x, y: q.y, rot: q.rot }]));
  for (const st of steps) {
    const q = chk.get(st.id)!;
    if (q.x !== st.from[0] || q.y !== st.from[1] || q.rot !== st.from[2]) throw new Error('replay check failed');
    const others = new Set([...chk.values()].filter((o) => o.id !== q.id).flatMap((o) => cellsOf(o).map(([x, y]) => k(x, y))));
    q.x = st.to[0]; q.y = st.to[1]; q.rot = st.to[2] as Rot;
    if (!cellsOf(q).every(([x, y]) => tiles.has(k(x, y)) && !others.has(k(x, y)))) throw new Error('replay check failed');
  }
  for (const [id, g] of goal) if (!same(chk.get(id)!, g)) throw new Error('replay check failed');
  return steps;
}

/** The moves from the save (`base`) to `final`, in an order the game can follow. Throws when none was found (within
 *  `budgetMs`, the whole call: half of it at most for the lookahead order, the rest for random ones). */
export function sequence(map: MapInfo, base: BuildingView[], final: Layout, tries = 3000, budgetMs = 5000): MoveStep[] {
  const t0 = performance.now();
  const end = t0 + budgetMs;
  try {
    return once(map, base, final, null, false, end);
  } catch { /* the plain order got stuck: try the lookahead order */ }
  let why: Error;
  try {
    return once(map, base, final, null, true, t0 + budgetMs / 2);
  } catch (e) { why = e as Error; }
  let best: MoveStep[] | null = null;
  let found = 0;
  for (let i = 0; i < tries && found < 40 && performance.now() < end; i++) {
    try {
      const s = once(map, base, final, rng(i), false, end);
      found++;
      if (!best || s.length < best.length) best = s;
    } catch { /* try the next order */ }
  }
  if (!best) throw new Error(`${why.message} (also after randomised orders)`);
  return best;
}

/** When no order the game can follow exists (every parking choice cycles): each moved building once, from where it
 *  stands to where it goes, ordered so each lands on as few occupied tiles as possible. Moves in it can overlap; the
 *  page says so. */
export function overlapOrder(map: MapInfo, base: BuildingView[], final: Layout): MoveStep[] {
  const fp = (t: string, r: number) => map.defs[t]?.fp[r]?.cells ?? [[0, 0]];
  const cur = new Map(base.filter((b) => !b.planned).map((b) => [b.id, { id: b.id, type: b.type, name: b.name, x: b.x, y: b.y, rot: b.rot as number }]));
  const cellsOf = (b: { type: string; x: number; y: number; rot: number }) => fp(b.type, b.rot).map(([a, c]) => k(b.x + a, b.y + c));
  const todo = [...cur.values()].filter((b) => { const g = final[b.id]; return g && (g.x !== b.x || g.y !== b.y || g.rot !== b.rot); }).map((b) => b.id);
  const steps: MoveStep[] = [];
  while (todo.length) {
    const occ = new Map<string, number>();
    for (const b of cur.values()) for (const c of cellsOf(b)) occ.set(c, b.id);
    let best = todo[0], bestN = Infinity;
    for (const id of todo) {
      const b = cur.get(id)!, g = final[id];
      const n = cellsOf({ type: b.type, x: g.x, y: g.y, rot: g.rot }).filter((c) => (occ.get(c) ?? id) !== id).length;
      if (n < bestN) { bestN = n; best = id; }
    }
    const b = cur.get(best)!, g = final[best];
    steps.push({ step: steps.length + 1, id: best, name: b.name, from: [b.x, b.y, b.rot], to: [g.x, g.y, g.rot], turns: ((g.rot - b.rot) % 4 + 4) % 4, parking: false });
    b.x = g.x; b.y = g.y; b.rot = g.rot;
    todo.splice(todo.indexOf(best), 1);
  }
  return steps;
}
