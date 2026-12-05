// Buying what Buy next recommends with the player's own resources, through the helper on the game PC (asked 4 Dec 2026).
// Pure: a row (or the whole order) becomes the helper's purchase items (POST /api/buy/check, /api/buy), in the order the
// game must make them, and whether the town's stock pays for them, with what is missing in plain words.
//
// Row kinds (engine-rs/engine/src/buynext.rs):
//   upgrade "upgrade:<id>"                 one upgrade
//   upgrade "upgrades:<type>:<lvl>"        one of a group (row.ids, cost EACH): the one it was scored on (ids[0])
//   upgrade "upgrade-all:<type>:<lvl>"     every one of a type and level (row.ids, cost the TOTAL, gain all of them):
//                                          as many of the ids, in order, as the stock pays
//   upgrade "upgrade-these:<a>+<b>"        these tiles (one type and level), all of them: cost is the total
//   build   "build:<type>"                 one new building at row.place; row.moves (move items) make room first
//   stack   "stack:<type>"                 "Buy N" of one resource tile kind: row.count new tiles at the first
//                                          row.places (stackAt: the row at the N the player picked)
//   land    "land:<cx>,<cy>"               a bare plot
//   land    "build:<type>:land<cx>,<cy>"   a plot + a building on it: cost = plot + building
//   land    "landfill:<cx>,<cy>"           a plot filled with row.fill (fill[0]'s cost includes the plot)
//   bundle  "bundle:<hid>:<k>"             upgrade harvester hid, then k new row.tile_type tiles at row.places, or
//                                          (k = 0) its tiles in range (row.upgraded) one level each
//   replace "replace-all:<from>:1:<to>:<lvl>" every tile of <from> taken down, row.places new <to> at shown level <lvl>
// Not bought here: "replace" and builds that dismantle (tiles are removed: the game's own Dismantle), "level" (earned in
// runs) and rough rows (still being checked).
import type { BuyNextOut, BuyRow, BuyStep, Res } from '../engine/types';
import type { Move } from '../engine/engine-types';
import { AD, RES, RES_NAME } from './appdata';
import { num } from './format';

export type Rm = Record<string, number>;
/** Replacements (take tiles down, put new ones in) are bought here; false: their buttons say to do them in the game and
 *  Buy all passes over them. Pending the director's final yes (4 Dec). */
export const REPLACE_BUYABLE = true;

export const moveItems = (moves: Move[]): BuyItem[] => moves.map((m) => ({ kind: 'move', id: m.id, to: [...m.to] as [number, number, number] }));

/** `cost` is left out where it cannot be told per item (the helper prices every item by the game's formula anyway). A
 *  take-down's cost is negative: minus what the game refunds. `to_level`: a new resource tile built straight to that
 *  shown level (their upgrades are instant). */
export type BuyItem =
  | { kind: 'upgrade'; id: number; type: string; cost?: Rm }
  | { kind: 'build'; type: string; place: [number, number, number]; to_level?: number; cost?: Rm }
  | { kind: 'land'; chunk: [number, number]; cost?: Rm }
  | { kind: 'dismantle'; id: number; type?: string; cost?: Rm }
  | { kind: 'move'; id: number; to: [number, number, number]; cost?: undefined }
  /** a Market sale (5 Dec, "sell all Stone"): the helper prices it as the game does, in the game's orders */
  | { kind: 'sell'; res: string; qty: number; cost?: Rm };
/** Moves travel as items, in the order the game makes them (only the final town is checked: a replacement's moves may
 *  put a building on a tile the same row takes down). */
export interface BuyRequest { buys: BuyItem[] }

/** Buy next scores every row on its re-laid town (BuyNextOut.relayout, when used): its moves go first, once per batch.
 *  Pending the director's yes (4 Dec). */
export const WITH_RELAYOUT = true;
/** The switches as the functions read them (tests flip them). */
export const buyFlags = { replace: REPLACE_BUYABLE, relayout: WITH_RELAYOUT };

/** What the items' prices are worked out from: the game data's costs and the town's building levels. */
export interface BuyCtx {
  /** a building's stored upgrade level (0: level 1), or undefined when not in the town */
  level(id: number): number | undefined;
  typeOf(id: number): string | undefined;
  /** where a building stands (x, y) */
  at(id: number): [number, number] | undefined;
  buildCost(type: string): Rm | undefined;
  /** the cost of raising `type` from stored level `lvl` one level */
  upgradeCost(type: string, lvl: number): Rm | undefined;
}

/** The game data's costs and the town's levels (a town's buildings, as the save has them). */
export function buyCtx(buildings: { id: number; type: string; upgrade_lvl: number; x: number; y: number }[]): BuyCtx {
  const by = new Map(buildings.map((b) => [b.id, b]));
  return {
    level: (id) => by.get(id)?.upgrade_lvl,
    typeOf: (id) => by.get(id)?.type,
    at: (id) => { const b = by.get(id); return b ? [b.x, b.y] : undefined; },
    buildCost: (t) => AD.buildings[t]?.buildCost as Rm | undefined,
    upgradeCost: (t, l) => AD.buildings[t]?.upgradeCost[l] as Rm | undefined,
  };
}

const EPS = 1e-6;
const keys = (...ms: Rm[]) => [...new Set(ms.flatMap((m) => Object.keys(m)))];
export function addCost(a: Rm, b: Rm): Rm {
  const o: Rm = { ...a };
  for (const [k, v] of Object.entries(b)) o[k] = (o[k] ?? 0) + v;
  return o;
}
/** The helper's checked steps priced per purchase of the request (by each step's `item`; a helper without it: one
 *  step per purchase, in order). A purchase without a step (none) gets undefined. */
export function costsByItem(steps: { cost: Rm; item?: number }[], n: number): (Rm | undefined)[] {
  const out: (Rm | undefined)[] = new Array(n).fill(undefined);
  const byItem = steps.some((s) => typeof s.item === 'number');
  steps.forEach((s, i) => {
    const k = byItem ? (s.item ?? 0) - 1 : i;
    if (k >= 0 && k < n) out[k] = addCost(out[k] ?? {}, s.cost);
  });
  return out;
}
export function subCost(a: Rm, b: Rm): Rm {
  const o: Rm = { ...a };
  for (const [k, v] of Object.entries(b)) o[k] = (o[k] ?? 0) - v;
  return o;
}
const sameCost = (a: Rm, b: Rm) => keys(a, b).every((k) => Math.abs((a[k] ?? 0) - (b[k] ?? 0)) < 1e-3);
const clean = (c: Rm): Rm => Object.fromEntries(Object.entries(c).filter(([, v]) => Math.abs(v) > EPS));
export const sumCost = (items: { cost?: Rm }[]) => items.reduce<Rm>((a, it) => addCost(a, it.cost ?? {}), {});
/** The stock pays for `cost` (whole units, as the game counts them). */
export const pays = (stock: Rm, cost: Rm) => Object.entries(cost).every(([k, v]) => v <= Math.floor((stock[k] ?? 0) + 1e-9) + EPS);

const NAME: Record<string, string> = { ...RES_NAME, kGem: 'crystals' };
/** "needs 120 wood, 30 stone", or null when the stock pays. */
export function missingText(cost: Rm, stock: Rm): string | null {
  const order = [...RES, ...Object.keys(cost).filter((k) => !RES.includes(k as Res))];
  const parts = order.filter((k) => (cost[k] ?? 0) > Math.floor((stock[k] ?? 0) + 1e-9) + EPS)
    .map((k) => `${num(Math.ceil((cost[k] ?? 0) - Math.floor((stock[k] ?? 0) + 1e-9) - EPS))} ${NAME[k] ?? k}`);
  return parts.length ? `needs ${parts.join(', ')}` : null;
}

/** A row as the helper's items, in the order the game makes them. `group`: a group's items, each bought while the
 *  stock pays (the others are all or nothing). */
export type RowItems = { ok: true; items: BuyItem[]; moves: Move[]; group: boolean;
  /** what it all costs (net of refunds); a group: each item has its own */
  cost: Rm } | { ok: false; why: string; replace?: boolean };

const DISMANTLES = 'dismantles tiles: do this one in the game';
const REPLACE_OFF = 'replaces tiles: do this one in the game';
const isReplace = (r: Pick<BuyRow, 'kind'>) => r.kind === 'replace';
/** A tile type's build cost plus its upgrades up to stored level `lvl` (buynext.rs levels_cost). */
function levelsCost(ctx: BuyCtx, t: string, lvl: number): Rm | undefined {
  let c = ctx.buildCost(t);
  if (!c) return undefined;
  for (let l = 0; l < lvl; l++) { const u = ctx.upgradeCost(t, l); if (!u) return undefined; c = addCost(c, u); }
  return c;
}
const NO_PRICE = 'its prices could not be split into single purchases: do this one in the game';

export function rowItems(r: BuyRow, ctx: BuyCtx): RowItems {
  const no = (why: string): RowItems => ({ ok: false, why });
  if (r.rough) return no('still being checked');
  if (r.kind === 'level') return no("a character's level is earned in runs, not bought");
  // a row the engine left out (no blueprint, a worker trapped, ...) is never bought
  if (r.skip) return no(r.skip);
  if (isReplace(r) && !buyFlags.replace) return { ok: false, why: REPLACE_OFF, replace: true };
  if (r.key.endsWith(':dismantle') || r.dismantled) return no(DISMANTLES);
  const cost = r.cost as Rm;
  const moves = r.moves ?? [];
  /** the row's moves go in at `at` (tools/save_buy.py row_items: replace after the take-downs, build before the
   *  building, land after the plot) */
  const done = (items: BuyItem[], group = false, at = 0): RowItems => {
    // every price the row shows is the sum of its items' (a group: each item's): else the split is wrong, buy nothing
    if (!group && !sameCost(sumCost(items), cost)) return no(NO_PRICE);
    return { ok: true, items: [...items.slice(0, at), ...moveItems(moves), ...items.slice(at)], moves, group, cost: { ...cost } };
  };
  if (isReplace(r)) {
    // take the tiles down (the game refunds what they cost), then the new ones on the row's spots at its level
    const gone = r.dismantles?.length ? r.dismantles : r.id != null ? [r.id] : [];
    if (!gone.length) return no(NO_PRICE);
    const toLevel = Math.max(1, Number(r.key.split(':').pop()) || r.level || 1);
    const places = r.type ? (r.places ?? []) : [];
    if (r.type && !places.length) return no('no spot found for the new tiles');
    const bc = r.type ? levelsCost(ctx, r.type, toLevel - 1) : {};
    const refund = (r.refund ?? {}) as Rm;
    const priced = !!bc && (gone.length === 1 || !Object.keys(refund).length)
      && sameCost(subCost(places.reduce<Rm>((a) => addCost(a, bc), {}), refund), cost);
    const items: BuyItem[] = [
      ...gone.map((id): BuyItem => {
        const t = ctx.typeOf(id) ?? (id === r.id ? r.from_type : undefined);
        return { kind: 'dismantle', id, ...(t ? { type: t } : {}), ...(priced ? { cost: clean(subCost({}, refund)) } : {}) };
      }),
      ...moveItems(moves),
      ...places.map((p): BuyItem => ({ kind: 'build', type: r.type!, place: [p[1], p[2], p[3]], to_level: toLevel, ...(priced ? { cost: { ...bc! } } : {}) })),
    ];
    return { ok: true, items, moves, group: false, cost: { ...cost } };
  }
  const up = (id: number, type: string): BuyItem | null => {
    const l = ctx.level(id);
    const c = l === undefined ? undefined : ctx.upgradeCost(type, l);
    return c ? { kind: 'upgrade', id, type, cost: { ...c } } : null;
  };
  if (r.kind === 'upgrade') {
    if (!r.type) return no(NO_PRICE);
    if (r.key.startsWith('upgrades:')) {
      // one upgrade, of the building it was scored on (its "upgrade all" row buys the rest)
      const id = r.ids?.length ? r.ids[0] : r.id;
      if (id == null) return no(NO_PRICE);
      return done([{ kind: 'upgrade', id, type: r.type, cost: { ...cost } }]);
    }
    if (r.key.startsWith('upgrade-all:')) {
      // each at the game's price for its level; together they are the row's price, or the split is wrong
      const ids = r.ids ?? [];
      const items = ids.map((id) => up(id, r.type!));
      if (!ids.length || items.some((x) => !x) || !sameCost(sumCost(items as BuyItem[]), cost)) return no(NO_PRICE);
      return done(items as BuyItem[], true);
    }
    if (r.key.startsWith('upgrade-these:')) {
      const ids = r.upgraded ?? [];
      const items = ids.map((id) => up(id, r.type!));
      if (!ids.length || items.some((x) => !x)) return no(NO_PRICE);
      return done(items as BuyItem[]);
    }
    if (r.id == null) return no(NO_PRICE);
    return done([{ kind: 'upgrade', id: r.id, type: r.type, cost: { ...cost } }]);
  }
  if (r.kind === 'stack') {
    // N new tiles at the first N spots, each at the game's build price; together the row's price
    const n = r.count ?? 0, b = r.type ? ctx.buildCost(r.type) : undefined;
    const spots = (r.places ?? []).slice(0, n);
    if (!r.type || !b || !n || spots.length < n) return no(NO_PRICE);
    return done(spots.map((p): BuyItem => ({ kind: 'build', type: r.type!, place: [p[1], p[2], p[3]], cost: { ...b } })));
  }
  if (r.kind === 'build') {
    if (!r.type || !r.place) return no('no spot found for it');
    return done([{ kind: 'build', type: r.type, place: [...r.place] as [number, number, number], cost: { ...cost } }]);
  }
  if (r.kind === 'land') {
    if (!r.chunk) return no('no plot named');
    const chunk = [...r.chunk] as [number, number];
    const fill = r.fill;
    const land = (plot: Rm): BuyItem => ({ kind: 'land', chunk, cost: clean(plot) });
    if (fill?.length) {
      // fill[0]'s cost is the plot's with it; the plot is that less the building's own price
      const b0 = ctx.buildCost(fill[0].type);
      if (!b0) return no(NO_PRICE);
      const plot = subCost(fill[0].cost as Rm, b0);
      const builds: BuyItem[] = fill.map((f, i) => ({ kind: 'build', type: f.type, place: [...f.at] as [number, number, number], cost: { ...(i === 0 ? b0 : f.cost) as Rm } }));
      if (!(plot.kGold > 0) || keys(plot).some((k) => k !== 'kGold' && Math.abs(plot[k]) > EPS)) return no(NO_PRICE);
      return done([land(plot), ...builds], false, 1);
    }
    if (!r.type) return done([land(cost)], false, 1);
    if (!r.place) return no('no spot found for it');
    const b = ctx.buildCost(r.type);
    if (!b) return no(NO_PRICE);
    const plot = subCost(cost, b);
    if (!(plot.kGold > 0) || keys(plot).some((k) => k !== 'kGold' && Math.abs(plot[k]) > EPS)) return no(NO_PRICE);
    return done([land(plot), { kind: 'build', type: r.type, place: [...r.place] as [number, number, number], cost: { ...b } }], false, 1);
  }
  if (r.kind === 'bundle') {
    if (!r.type || r.id == null || r.level == null) return no(NO_PRICE);
    const hc = ctx.upgradeCost(r.type, r.level - 2);
    if (!hc) return no(NO_PRICE);
    const head: BuyItem = { kind: 'upgrade', id: r.id, type: r.type, cost: { ...hc } };
    if ((r.tiles_added ?? 0) > 0) {
      const tt = r.tile_type, tc = tt ? ctx.buildCost(tt) : undefined;
      if (!tt || !tc || !r.places?.length) return no(NO_PRICE);
      return done([head, ...r.places.map((p): BuyItem => ({ kind: 'build', type: tt, place: [p[1], p[2], p[3]], cost: { ...tc } }))], false, 1);
    }
    // its tiles in range, one level each: their types and levels from the town
    const ids = r.upgraded ?? [];
    const ups = ids.map((id) => { const t = ctx.typeOf(id); return t ? up(id, t) : null; });
    if (!ids.length || ups.some((x) => !x)) return no(NO_PRICE);
    return done([head, ...(ups as BuyItem[])]);
  }
  return no('not something the helper can buy');
}

/** The re-laid town's moves Buy next measured on (out.relayout when used, and the switch on), else none. */
export function relaidMoves(out: Pick<BuyNextOut, 'relayout'> | null | undefined): Move[] {
  return buyFlags.relayout && out?.relayout?.used ? out.relayout.moves ?? [] : [];
}

/** One batch for the helper: the re-laid town's moves first (once), then the items as the rows make them. */
export function requestOf(items: BuyItem[], relaid: Move[] = []): BuyRequest {
  return { buys: [...moveItems(relaid), ...items] };
}

/** One row's button: what it reads, whether it can be pressed, why not, and what a press buys. */
export interface RowBuy {
  label: 'Upgrade' | 'Buy';
  /** null: it can be pressed */
  why: string | null;
  items: BuyItem[];
  moves: Move[];
  /** a group: how many of how many the stock pays for */
  of: { k: number; n: number } | null;
  /** what a press costs, net of refunds */
  cost: Rm;
}

export function rowBuy(r: BuyRow, stock: Rm, ctx: BuyCtx): RowBuy {
  const label = r.kind === 'upgrade' ? 'Upgrade' : 'Buy';
  const ri = rowItems(r, ctx);
  if (!ri.ok) return { label, why: ri.why, items: [], moves: [], of: null, cost: {} };
  if (ri.group) {
    // the purchases are counted and paid for; the row's moves (cost nothing) go first, only with at least one of them
    const moves = ri.items.filter((it) => it.kind === 'move');
    const buys = ri.items.filter((it) => it.kind !== 'move');
    let left = { ...stock };
    const got: BuyItem[] = [];
    for (const it of buys) {
      if (!pays(left, it.cost ?? {})) break;
      left = subCost(left, it.cost ?? {});
      got.push(it);
    }
    if (!got.length) return { label, why: missingText(buys[0]?.cost ?? {}, stock) ?? NO_PRICE, items: [], moves: [], of: { k: 0, n: buys.length }, cost: {} };
    return { label, why: null, items: [...moves, ...got], moves: ri.moves, of: { k: got.length, n: buys.length }, cost: sumCost(got) };
  }
  const miss = missingText(ri.cost, stock);
  return miss ? { label, why: miss, items: [], moves: [], of: null, cost: {} } : { label, why: null, items: ri.items, moves: ri.moves, of: null, cost: ri.cost };
}

/** Buy all: the order's steps (or, without an order, the ranked rows the stock pays for now), taken in order while the
 *  stock pays, stopping at the first it does not or the helper cannot buy (never skipping ahead). */
export interface BuyAll {
  steps: { key: string; label: string; items: BuyItem[]; cost: Rm }[];
  items: BuyItem[];
  moves: Move[];
  cost: Rm;
  /** the step it stopped at, and why (null: every step was taken) */
  stop: { label: string; why: string } | null;
  /** replacements passed over (REPLACE_BUYABLE off): left for the game */
  skipped: number;
}

/** the engine's first id for a building Buy next simulates (buynext.rs NEW_ID) */
const SIM_ID_BASE = 5000;

export function buyAll(out: Pick<BuyNextOut, 'order' | 'rows' | 'stock'>, ranked: BuyRow[], ctx: BuyCtx): BuyAll {
  const byKey = new Map(out.rows.map((r) => [r.key, r]));
  let left: Rm = { ...out.stock };
  const res: BuyAll = { steps: [], items: [], moves: [], cost: {}, stop: null, skipped: 0 };
  const upgraded = new Set<number>();
  const gone = new Set<number>();
  const take = (key: string, label: string, items: BuyItem[], moves: Move[], c: Rm): boolean => {
    if (items.some((it) => it.kind === 'upgrade' && upgraded.has(it.id))) {
      res.stop = { label, why: 'it upgrades a building a second time: buy the first, then run Buy next again' };
      return false;
    }
    // a step that moves, upgrades or takes down a building an earlier step adds names the engine's simulated id (5000
    // up), which the save does not have yet: stop before it (the helper would refuse the whole batch)
    const ids = [...items.flatMap((it) => (it.kind === 'move' || it.kind === 'upgrade' || it.kind === 'dismantle' ? [it.id] : [])),
      ...moves.map((m) => m.id)];
    if (ids.some((id) => id >= SIM_ID_BASE && ctx.typeOf(id) == null)) {
      res.stop = { label, why: 'it changes a building an earlier step adds: buy these, then run Buy next again' };
      return false;
    }
    // an older engine's order names the row's own tiles for every replacement step: never take one down twice
    if (items.some((it) => it.kind === 'dismantle' && gone.has(it.id))) {
      res.stop = { label, why: 'its tiles are already taken down by an earlier step: buy these, then run Buy next again' };
      return false;
    }
    // nor upgrade or move a tile an earlier step took down (the helper would refuse the whole batch)
    if ([...items.filter((it) => it.kind === 'upgrade' || it.kind === 'move').map((it) => it.id), ...moves.map((m) => m.id)].some((id) => gone.has(id))) {
      res.stop = { label, why: 'it changes a tile an earlier step takes down: buy these, then run Buy next again' };
      return false;
    }
    const miss = missingText(c, left);
    if (miss) { res.stop = { label, why: miss }; return false; }
    left = subCost(left, c);
    for (const it of items) if (it.kind === 'upgrade') upgraded.add(it.id); else if (it.kind === 'dismantle') gone.add(it.id);
    res.steps.push({ key, label, items, cost: c });
    res.items.push(...items);
    res.moves.push(...moves);
    res.cost = addCost(res.cost, c);
    return true;
  };
  if (out.order.length) {
    for (const s of out.order) {
      const r = byKey.get(s.key);
      if (!r) { res.stop = { label: s.label, why: 'not in the list any more: run Buy next again' }; break; }
      const ri = rowItems(stepRow(r, s), ctx);
      if (!ri.ok && ri.replace) { res.skipped++; continue; }
      if (!ri.ok) { res.stop = { label: s.label, why: ri.why }; break; }
      // an "upgrade all" step: every one of its buildings not upgraded or taken down by an earlier step
      const items = ri.group ? ri.items.filter((it) => !(it.kind === 'upgrade' && (upgraded.has(it.id) || gone.has(it.id)))) : ri.items;
      if (!items.length) { res.stop = { label: s.label, why: 'nothing of it left to buy' }; break; }
      if (!take(s.key, s.label, items, ri.moves, ri.group ? sumCost(items) : ri.cost)) break;
    }
  } else {
    for (const r of ranked) {
      if (!r.afford_now || r.kind === 'stack') continue; // a "Buy N" row's N is the player's: its own Buy only
      const label = r.label ?? r.name;
      const ri = rowItems(r, ctx);
      if (!ri.ok && ri.replace) { res.skipped++; continue; }
      if (!ri.ok) { res.stop = { label, why: ri.why }; break; }
      if (!take(r.key, label, ri.items, ri.moves, ri.group ? sumCost(ri.items) : ri.cost)) break;
    }
  }
  return res;
}

/** The row as the step has it: the step's own spot, spots, moves, plot and price (the order re-scores each step). */
function stepRow(r: BuyRow, s: BuyStep): BuyRow {
  // a newer engine sends the whole re-scored row: its targets, spots, moves, take-downs and fill are what the order measured
  if (s.row) return { ...r, ...s.row, cost: r.key.startsWith('upgrades:') ? r.cost : s.cost };
  const o: BuyRow = { ...r };
  if (s.place) o.place = s.place;
  if (s.places) o.places = s.places;
  if (s.moves) o.moves = s.moves;
  if (s.chunk) o.chunk = s.chunk;
  // a replacement step takes down its own tiles (re-scored on the town after the earlier steps), not the row's
  if (s.dismantles) o.dismantles = s.dismantles;
  // a land step builds its own re-scored fill, priced after the plots before it
  if (s.fill) o.fill = s.fill;
  if (!r.key.startsWith('upgrades:')) o.cost = s.cost;
  return o;
}

/** "Build these 3" / "Upgrade this" for the confirm sheet's heading. */
export function buyHeading(all: BuyItem[]): string {
  const items = all.filter((i) => i.kind !== 'move');
  const n = items.length;
  const verb = items.every((i) => i.kind === 'upgrade') ? 'Upgrade' : items.every((i) => i.kind === 'build') ? 'Build'
    : items.every((i) => i.kind === 'sell') ? 'Sell' : 'Buy';
  return n === 1 ? `${verb} this` : `${verb} these ${n}`;
}

/** One item in words: "Upgrade Clinic #12", "Build Gold Mine at (4,7)", "Buy land (2,1)". */
export function itemText(it: BuyItem): string {
  const name = (t: string) => AD.buildings[t]?.name ?? t.replace(/^k(?=[A-Z])/, '');
  if (it.kind === 'upgrade') return `Upgrade ${name(it.type)} #${it.id}`;
  if (it.kind === 'build') return `Build ${name(it.type)} at (${it.place[0]},${it.place[1]})${it.to_level && it.to_level > 1 ? ` at level ${it.to_level}` : ''}`;
  if (it.kind === 'move') return `Move #${it.id} to (${it.to[0]},${it.to[1]})`;
  if (it.kind === 'dismantle') return `Take down ${it.type ? name(it.type) : 'tile'} #${it.id}`;
  if (it.kind === 'sell') return `Sell ${num(it.qty)} ${NAME[it.res] ?? it.res} at the Market`;
  return `Buy land (${it.chunk[0]},${it.chunk[1]})`;
}


/** "1,240 gold, 18 wood" (amounts as they are, signs dropped). */
export const costWords = (c: Rm) => {
  const order = [...RES, ...Object.keys(c).filter((k) => !RES.includes(k as Res))];
  return order.filter((k) => Math.abs(c[k] ?? 0) > EPS).map((k) => `${num(Math.abs(c[k]))} ${NAME[k] ?? k}`).join(', ');
};
/** A net price in words: "1,240 gold, 18 wood", "200 gold, less a refund of 30 wood", "a refund of 380 gold". */
export function netText(c: Rm): string {
  const pay = costWords(Object.fromEntries(Object.entries(c).filter(([, v]) => v > EPS)));
  const back = costWords(Object.fromEntries(Object.entries(c).filter(([, v]) => v < -EPS)));
  return pay && back ? `${pay}, less a refund of ${back}` : pay || (back ? `a refund of ${back}` : 'nothing');
}

/** A take-down in plain words: "takes down Boulder #12 at 3,4: refund 380 gold, 12 wood" (the refund when known: the
 *  helper's check, else the item's own negative cost). */
export function dismantleText(it: Extract<BuyItem, { kind: 'dismantle' }>, at: [number, number] | undefined, cost?: Rm): string {
  const name = it.type ? AD.buildings[it.type]?.name ?? it.type.replace(/^k(?=[A-Z])/, '') : 'the tile';
  const refund = costWords(Object.fromEntries(Object.entries(cost ?? it.cost ?? {}).filter(([, v]) => v < -EPS)));
  return `takes down ${name} #${it.id}${at ? ` at ${at[0]},${at[1]}` : ''}${refund ? `: refund ${refund}` : ''}`;
}

/** An upgrade row's title in a line (asked 4 Dec): how many of that building the town has, how many this row raises and
 *  to which level of how many: "Dense Wheat · upgrade 17 from level 2 to level 3 of 5 · 20 owned" (5 Dec: never "×20", read as
 *  a stack size). Levels are the game's own (the save's + 1). */
export function ownedText(r: BuyRow, buildings: { type: string }[]): string | null {
  if (r.kind !== 'upgrade' || !r.type || r.level == null) return null;
  const have = buildings.filter((b) => b.type === r.type).length;
  const n = r.ids?.length ?? 1;
  const max = AD.buildings[r.type]?.maxLevel;
  // "upgrade all" says how many from which level (5 Dec: "x42 Level 1 Granite Slab to Lvl2"); a group's single row: one
  const which = r.key.startsWith('upgrade-all:') ? `upgrade ${n >= have ? 'all ' : ''}${n} from level ${r.level - 1}`
    : have <= 1 ? 'upgrade' : r.key.startsWith('upgrades:') ? 'upgrade one' : n >= have ? 'upgrade all' : `upgrade ${n}`;
  return `${r.name} · ${which} to level ${r.level}${max ? ` of ${max}` : ''} · ${num(have)} owned`;
}

/** "Buy by itself" (4 Dec: Buy next should run by itself once the helper is in, with an option to apply it
 *  automatically): what a finished ranking buys with no press. Only the top row of the ranking shown: it must pay back
 *  (a gain above zero), be checked closely (not rough), have no skip note, and be one its Buy button can press now with
 *  the stock paying for all of it (a group the stock pays only part of waits). Anything else buys nothing and says
 *  why; the next ranking (after a harvest or a save) looks again. */
export type AutoPick = { ok: true; row: BuyRow; buy: RowBuy } | { ok: false; why: string };
export function autoPick(ranked: readonly BuyRow[], stock: Rm, ctx: BuyCtx): AutoPick {
  // never a "Buy N" row: its N is the player's, bought only through its own button (the top of the rest)
  const r = ranked.find((x) => x.kind !== 'stack');
  if (!r) return { ok: false, why: 'nothing to buy' };
  const name = r.label ?? r.name;
  if (r.gain_h == null || !(r.gain_h > 0) || r.payback_h == null) return { ok: false, why: `the top purchase (${name}) does not pay back` };
  if (r.rough) return { ok: false, why: `the top purchase (${name}) is still being checked` };
  if (r.skip) return { ok: false, why: `the top purchase (${name}): ${r.skip}` };
  const buy = rowBuy(r, stock, ctx);
  if (buy.why) return { ok: false, why: `${name}: ${buy.why}` };
  if (buy.of && buy.of.k < buy.of.n) return { ok: false, why: `${name}: your resources pay for ${buy.of.k} of the ${buy.of.n}` };
  return { ok: true, row: r, buy };
}

/** "Sell all stone" (5 Dec): the stock of a resource in one sale at the Market, or why not. `keep`: the units
 *  the Market box keeps for what you buy next and the full plan (MarketAdvice.keep; director, 5 Dec: never sell what the
 *  plan still needs, or gold buys it back dearer): only the stock past it is sold. */
export function sellAll(res: string, stock: Rm, market: boolean, keep = 0): { ok: true; item: BuyItem; qty: number } | { ok: false; why: string } {
  if (!market) return { ok: false, why: 'no Market in your town' };
  const have = Math.floor((stock[res] ?? 0) + 1e-9);
  if (have < 1) return { ok: false, why: `no ${NAME[res] ?? res} to sell` };
  const qty = Math.floor(have - Math.max(0, keep) + 1e-9);
  if (qty < 1) return { ok: false, why: `your full plan needs all your ${NAME[res] ?? res}` };
  return { ok: true, qty, item: { kind: 'sell', res, qty } };
}

/** A "Buy N" row's choices of N (each a town the engine checked), in order. */
export const stackNs = (r: BuyRow): number[] => (r.series ?? []).map((s) => s.n);

/** A "Buy N" row at the N the player picked: that N's cost, gain, payback and affordability, its label and only its
 *  first N spots (what the steps, the map and the Buy read); its own N for none or an N it was not scored at. Any other
 *  row as it is. */
export function stackAt(r: BuyRow, n: number | undefined): BuyRow {
  if (r.kind !== 'stack') return r;
  const s = n != null && n !== r.count ? r.series?.find((x) => x.n === n) : undefined;
  const k = s ? s.n : r.count ?? 0;
  const own: BuyRow = { ...r, places: (r.places ?? []).slice(0, k) };
  if (!s) return own;
  const fit = r.places?.length ?? k;
  // the per-resource changes and the why are the row's own N's: not shown for another N (its gain is in gold only)
  return {
    ...own, count: k, cost: { ...s.cost }, gain_h: s.gain_h, payback_h: s.payback_h, afford_now: s.afford_now,
    afford_harvests: s.afford_harvests, label: `Buy ${k} ${k === 1 ? r.name : plural(r.name)} (up to ${fit} fit)`,
    rates_delta: undefined, why: `${k} new ${k === 1 ? r.name : plural(r.name)} at the best free spots, scored by the check with the first ${k} built`,
  };
}

/** buynext.rs plural: "Boulders", "Dense Wheats", "Bakeries". */
export function plural(name: string): string {
  if (name.endsWith('s')) return name;
  if (/[^aeiou]y$/.test(name)) return `${name.slice(0, -1)}ies`;
  return `${name}s`;
}
