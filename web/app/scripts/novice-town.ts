// The intro's BEFORE town: the 3 Dec town's own buildings (data/fixtures/save-3dec-0122.json) laid out the way a player
// still learning the game might, deterministically from a seed. Bad, not broken. scripts/build-intro.sh writes it as a
// save for tools/layout.py (the search starts from it, or with --search-from save from the save's own layout: see that
// script's header); build-intro.ts rebuilds it from the seed and attempt kept in scripts/intro-plan.json (plan.novice).
//   cd web && npx tsx app/scripts/novice-town.ts [--seed 50] [--out NOVICE.json] [SAVE.json]
//
// The habits, each a fixed rule (only "houses wherever they fit" draws from the seed):
//   - every kind in its own tidy block, filled in id order;
//   - a straight road, two tiles wide, from the lift up the middle to the Gold Mines, kept empty (the novice's idea of
//     a way in; it ignores where the workers are actually launched, the save's own last shot, which runs up-left);
//   - the Gold Mines side by side in one row across the road's end;
//   - the boulders in one strip, three wide, from the road's end up to the top edge: most of them behind each other;
//   - the farm area as one block in the bottom-right corner: Dense Wheat 6 x 3 in the corner, the Wheat Fields in a
//     row above it and both Idle Farms stacked at its left end, not wrapped round the farms, so the far end of the
//     block is out of their reach;
//   - the forests as one block in the top-right corner with the Lumberyard at its left end: the far forests are out of
//     its reach;
//   - everything else (houses, idols, the Rocky Hill, the scaffolds) wherever it fits: a seeded shuffle, biggest first,
//     each at the first free spot scanning from the top row down, left to right, rotations in order. No thought for
//     the launch lane, a funnel or the build sites.
// A layout is kept only if it is legal (every cell on owned land, no overlap) and traps no worker (the pocket check:
// 0 of 12 harvests over the human aim spread). Attempts use seeds seed, seed + 1, ...; the first that passes is the town
// (most attempts fail because the town is 89 % built up and the shuffle leaves a building no room).
import { cellsOf, centre, DEFAULT_LAUNCH, distinctRots, gd as GD, newEngine, ownedTiles, sizeOf, tkey } from './engine-node';
import { Rng } from './rng';
import { townFromSave } from '../src/engine/core';
import type { Bld, GameData, Launch, Town } from '../src/engine/engine-types';
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

export const NOVICE_SEED = 50;
export const NOVICE_SAVE = 'data/fixtures/save-3dec-0122.json';

type Slot = [number, number, number]; // x, y, rot

/** The road from the lift: two tiles wide, straight up the middle to the Gold Mines' row. Left empty. */
const ROAD: [number, number][] = [];
for (let y = 0; y <= 9; y++) for (let x = 14; x <= 15; x++) ROAD.push([x, y]);

/** The fixed blocks: building type -> slots, filled in id order. Map units of the 3 Dec town (x 8..23, y 0..17). */
function blocks(): Record<string, Slot[]> {
  const boulders: Slot[] = [];
  for (let y = 9; y <= 17; y++) for (let x = 11; x <= 13; x++) boulders.push([x, y, 0]);
  const dense: Slot[] = [];
  for (let y = 0; y <= 2; y++) for (let x = 18; x <= 23; x++) dense.push([x, y, 0]);
  return {
    kBoulder: boulders,
    kDenseWheat: dense,
    kWheatField: [[18, 3, 0], [20, 3, 0], [22, 3, 0]],
    kIdleFarm: [[16, 0, 0], [16, 2, 0]],
    kIdleLumberyard: [[16, 14, 0]],
    kForest: [[18, 14, 0], [20, 14, 0], [22, 14, 0], [16, 16, 0], [18, 16, 0], [20, 16, 0], [22, 16, 0]],
    kGoldMine: [[14, 10, 0], [16, 10, 0], [18, 10, 0], [20, 10, 0]],
  };
}

export interface Novice {
  town: Town;
  seed: number;
  /** the attempt that passed: the houses' shuffle uses seed + attempt */
  attempt: number;
  pocket: string;
}

/** The novice town from `town` (its buildings, land and launch), or throws when no attempt passes. `attempt` replays
 *  one known attempt (the one scripts/intro-plan.json keeps); otherwise attempts 0, 1, ... up to `tries`. */
export function noviceTown(gd: GameData, town: Town, seed: number,
  o: { harvestsPerHour?: number; attempt?: number; tries?: number } = {}): Novice {
  const harvestsPerHour = o.harvestsPerHour;
  const first = o.attempt ?? 0, last = o.attempt ?? (o.tries ?? 1000) - 1;
  void gd;
  const eng = newEngine();
  eng.setTown(town);
  const tiles = ownedTiles(eng, '');
  const fixed = blocks();
  const launch: Launch = (town as Town & { last_harvest?: Launch }).last_harvest ?? DEFAULT_LAUNCH;
  const opts = { aim: 'human', goal: 'build', harvestsPerHour };
  for (let attempt = first; attempt <= last; attempt++) {
    const rng = new Rng(seed + attempt);
    const base = townFromSave(town);
    const placed: Bld[] = [];
    const occ = new Set<number>();
    for (const [x, y] of ROAD) occ.add(tkey(x, y)); // kept free: the road from the lift
    const fits = (b: Bld) => cellsOf(b).every(([x, y]) => tiles.has(tkey(x, y)) && !occ.has(tkey(x, y)));
    const put = (b: Bld) => { placed.push(b); for (const [x, y] of cellsOf(b)) occ.add(tkey(x, y)); };
    const rest: Bld[] = [];
    const used: Record<string, number> = {};
    for (const b of [...base].sort((p, q) => p.id - q.id)) {
      const slots = fixed[b.type];
      const i = used[b.type] ?? 0;
      if (slots && i < slots.length) {
        used[b.type] = i + 1;
        const [x, y, rot] = slots[i];
        const nb = { ...b, x, y, rot };
        if (!fits(nb)) throw new Error(`novice-town: block slot for ${b.type} #${b.id} is not free`);
        put(nb);
      } else rest.push(b);
    }
    // houses wherever they fit: a seeded shuffle, then biggest first (a novice builds the big ones where there is room)
    for (let i = rest.length - 1; i > 0; i--) { const j = rng.randbelow(i + 1); [rest[i], rest[j]] = [rest[j], rest[i]]; }
    const area = (b: Bld) => cellsOf(b).length;
    rest.sort((p, q) => area(q) - area(p)); // stable: equal sizes keep the shuffled order
    const ys = [...tiles].map((k) => (k % 4096) - 1024), xs = [...tiles].map((k) => Math.floor(k / 4096) - 1024);
    let ok = true;
    for (const b of rest) {
      let spot: Bld | null = null;
      for (let y = Math.max(...ys); y >= Math.min(...ys) && !spot; y--) {
        for (let x = Math.min(...xs); x <= Math.max(...xs) && !spot; x++) {
          for (const rot of distinctRots(b.type)) {
            const nb = { ...b, x, y, rot };
            if (fits(nb)) { spot = nb; break; }
          }
        }
      }
      if (!spot) { ok = false; break; }
      put(spot);
    }
    if (!ok) continue;
    if (eng.validateBlds('', placed).length) continue;
    const pc = eng.pocketCheck('', placed, opts, launch, 12, 'human', false) as { trapped: number; text: string };
    if (pc.trapped) continue;
    const at = new Map(placed.map((b) => [b.id, b]));
    const buildings = town.buildings.map((sb) => {
      const b = at.get(sb.id)!;
      const [w, h] = sizeOf(b);
      return { ...sb, x: b.x, y: b.y, rotation: b.rot, w, h, world: centre(b), cells: cellsOf(b) };
    });
    return { town: { ...town, buildings, last_harvest: launch } as Town, seed, attempt, pocket: pc.text };
  }
  throw new Error(`novice-town: no legal, untrapped layout in attempts ${first}..${last} from seed ${seed}`);
}

// CLI: write the novice town as a save (the input tools/layout.py reads)
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const args = process.argv.slice(2);
  const opt = (n: string) => (args.includes(n) ? args[args.indexOf(n) + 1] : undefined);
  const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
  const save = resolve(args.find((a) => a.endsWith('.json') && a !== opt('--out')) ?? join(root, NOVICE_SAVE));
  const seed = Number(opt('--seed') ?? NOVICE_SEED);
  const hph = opt('--harvests-per-hour');
  const nv = noviceTown(GD, JSON.parse(readFileSync(save, 'utf8')) as Town, seed, { harvestsPerHour: hph ? Number(hph) : undefined });
  const out = opt('--out');
  if (out) writeFileSync(out, JSON.stringify({ ...nv.town, novice: { seed: nv.seed, attempt: nv.attempt } }));
  console.error(`novice town: seed ${nv.seed}, attempt ${nv.attempt}; pocket check: ${nv.pocket}${out ? `; wrote ${out}` : ''}`);
}
