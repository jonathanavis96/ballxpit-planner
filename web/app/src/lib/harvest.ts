// Harvest helpers: a worker order (the E screen before a harvest) and a "construction harvest" layout that puts
// scaffolds next to the launch lane for one harvest.
import type { BuildingView, Cell, Evaluation, Layout, MapInfo, Res, Rot, Town } from '../engine/types';
import { AD, bdef } from './appdata';
import { selectableChar } from './staff';

const UPGRADE_RES: Record<string, Res | 'any'> = {
  kFasterStone: 'kStone', kStoneTime: 'kStone', kPierceStone: 'kStone', kStoneMineSpeed: 'kStone',
  kFasterWood: 'kWood', kWoodTime: 'kWood', kPierceWood: 'kWood', kLumberyardSpeed: 'kWood',
  kFasterWheat: 'kWheat', kWheatTime: 'kWheat', kWheatRange: 'kWheat', kFarmSpeed: 'kWheat',
};

export interface OrderRow { type: string; name: string; upgrades: string[]; key: number; reason: string; now: number }

/** Resource types in the order a launch meets them: distance from the launch point to the nearest tile. */
export function encounterOrder(ev: Evaluation | null, map: MapInfo): Res[] {
  const start = ev?.relations.rays[0]?.from ?? [map.launch.x, 0];
  const best = new Map<Res, number>();
  for (const b of ev?.buildings ?? map.buildings) {
    const res = bdef(b.type)?.resource;
    if (!res || b.planned) continue;
    for (const [x, y] of b.cells) {
      const d = Math.hypot(x + 0.5 - start[0], y + 0.5 - start[1]);
      if (d < (best.get(res) ?? Infinity)) best.set(res, d);
    }
  }
  return [...best.entries()].sort((a, b) => a[1] - b[1]).map(([r]) => r);
}

export function workerOrder(town: Town, ev: Evaluation | null, map: MapInfo): { rows: OrderRow[]; met: Res[] } {
  const met = encounterOrder(ev, map);
  // Scarcer resources first (stone > wood > wheat by top market price), a little earlier when the launch meets them first.
  const weight = (r: Res) => AD.marketValue[r] * (met.indexOf(r) === 0 ? 1.5 : 1);
  const current = town.char_worker_order;
  const rows = town.chars.filter((c) => c.unlocked && AD.characters[c.type]?.inGame && selectableChar(town, c.type)).map((c): OrderRow => {
    const ups = Object.keys(c.harvest_upgrades);
    const names = ups.map((u) => AD.harvestUpgrades[u]?.name ?? u);
    let key = 0;
    let why = 'No harvest upgrade yet, so position barely matters.';
    for (const u of ups) {
      const r = UPGRADE_RES[u];
      if (r && r !== 'any' && weight(r) * c.harvest_upgrades[u] > key) {
        key = weight(r) * c.harvest_upgrades[u];
        why = `${AD.harvestUpgrades[u]?.name}: ${r.slice(1).toLowerCase()} is ${r === 'kStone' ? 'the scarcest resource' : r === 'kWood' ? 'scarcer than wheat' : 'plentiful'}${met[0] === r ? ', and the launch meets it first' : ''}.`;
      }
    }
    if (!key && ups.includes('kHarvestSpeed')) { key = 0.5; why = 'Sprinter: speed helps from any position.'; }
    if (!key && ups.includes('kExtraHarvestLength')) { key = 0.1; why = 'Time Keeper adds seconds from any position, so it can go last.'; }
    return { type: c.type, name: c.name, upgrades: names, key, reason: why, now: current.indexOf(c.type) };
  });
  rows.sort((a, b) => b.key - a.key || a.now - b.now);
  return { rows, met };
}

// ---- construction harvest ----

export interface ConstructionMove { id: number; name: string; from: { x: number; y: number; rot: Rot }; to: { x: number; y: number; rot: Rot } }

/** Place every scaffold (and building being upgraded) on free land as close to the launch lane as possible,
 *  without standing on the lane itself. Greedy, biggest build-point need first. */
export function constructionLayout(map: MapInfo, ev: Evaluation, layout: Layout, scaffoldIds: number[]): { layout: Layout; moves: ConstructionMove[] } {
  const owned = new Set(map.tiles.map(([x, y]) => `${x},${y}`));
  const occ = new Map<string, number>();
  // planned buildings count as occupied too: their cells are kept free for building them later
  for (const b of ev.buildings) for (const [x, y] of b.cells) occ.set(`${x},${y}`, b.id);
  const lane: Cell[] = ev.relations.rays.find((r) => !r.alt)?.path ?? [];
  const laneSet = new Set(lane.map(([x, y]) => `${x},${y}`));
  const start = ev.relations.rays[0]?.from ?? [map.launch.x, 0];
  const busy = ev.buildings.filter((b) => !b.planned && (b.state === 'kScaffold' || b.state === 'kUpgrading' || scaffoldIds.includes(b.id)));
  const need = (b: BuildingView) => bdef(b.type)?.scaffoldPts ?? 0;
  busy.sort((a, b) => need(b) - need(a));
  const out: Layout = { ...layout };
  const moves: ConstructionMove[] = [];
  const dist = (cells: Cell[]) => {
    let d = Infinity;
    for (const [x, y] of cells) {
      for (const [lx, ly] of lane) d = Math.min(d, Math.abs(x - lx) + Math.abs(y - ly));
      d = Math.min(d, Math.hypot(x + 0.5 - start[0], y + 0.5 - start[1]) + 2);
    }
    return d;
  };
  for (const b of busy) {
    const def = map.defs[b.type];
    if (!def) continue;
    const mine = new Set(b.cells.map(([x, y]) => `${x},${y}`));
    const here = dist(b.cells);
    let bestPos: { x: number; y: number; rot: Rot; d: number } | null = null;
    for (const t of map.tiles) {
      for (let rot = 0 as Rot; rot < 4; rot = (rot + 1) as Rot) {
        const fp = def.fp[rot];
        const cells: Cell[] = fp.cells.map(([cx, cy]) => [t[0] + cx, t[1] + cy]);
        const ok = cells.every(([x, y]) => {
          const k = `${x},${y}`;
          return owned.has(k) && !laneSet.has(k) && (!occ.has(k) || mine.has(k));
        });
        if (!ok) continue;
        const d = dist(cells) + (rot === b.rot ? 0 : 0.01);
        if (!bestPos || d < bestPos.d) bestPos = { x: t[0], y: t[1], rot, d };
      }
    }
    if (!bestPos || bestPos.d >= here - 0.5) continue;
    for (const k of mine) occ.delete(k);
    for (const [cx, cy] of def.fp[bestPos.rot].cells) occ.set(`${bestPos.x + cx},${bestPos.y + cy}`, b.id);
    out[b.id] = { x: bestPos.x, y: bestPos.y, rot: bestPos.rot };
    moves.push({ id: b.id, name: b.name, from: { x: b.x, y: b.y, rot: b.rot }, to: out[b.id] });
  }
  return { layout: out, moves };
}

/** What "Put them back" needs after a construction harvest: where each moved building came from, and its type and
 *  the spot the construction layout put it, so it is offered only on that town's next save (no save field names
 *  the town, and building ids repeat from town to town). */
export interface WayBack {
  ids: number[];
  layout: Layout;
  at: Record<number, { type: string; x: number; y: number; rot: Rot }>;
}

export function wayBackRecord(moves: ConstructionMove[], buildings: { id: number; type: string }[]): WayBack {
  const type = new Map(buildings.map((b) => [b.id, b.type]));
  return {
    ids: moves.map((m) => m.id),
    layout: Object.fromEntries(moves.map((m) => [m.id, m.from])),
    at: Object.fromEntries(moves.map((m) => [m.id, { type: type.get(m.id) ?? '', ...m.to }])),
  };
}

/** The positions to put back, or null when the loaded town is not the one the record was made on (a building is
 *  missing, is another type or does not stand where the construction layout put it). */
export function wayBackFor(rec: WayBack | null, buildings: { id: number; type: string; x: number; y: number; rot: Rot }[]): Layout | null {
  if (!rec?.ids?.length || !rec.at || !rec.layout) return null;
  const byId = new Map(buildings.map((b) => [b.id, b]));
  const ok = rec.ids.every((id) => {
    const b = byId.get(id), a = rec.at[id];
    return !!b && !!a && !!rec.layout[id] && b.type === a.type && b.x === a.x && b.y === a.y && b.rot === a.rot;
  });
  return ok ? rec.layout : null;
}
