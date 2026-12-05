// The buy basket (4 Dec 17:1x): Buy on a row adds it here instead of asking at once; several rows, then one
// "Yes, buy all N" makes them in order through the helper (one backup, one job). Pure: the basket's request, what is left
// of the stock after it (so a row's button sees the rows before it), a plain line when two rows clash, the sheet's title
// in short form and its steps in place words, never grid coordinates (lib/place).
//
// Who checks what: rows are priced by the engine (Buy next's rows); this file refuses what it can name plainly (the
// same building upgraded or taken down by two rows, two rows wanting the same ground or plot, not enough stock for the
// later rows); the helper then checks the whole list on the save itself, in order (tools/save_buy.py: each purchase
// sees the stock and the cells the earlier ones leave), and that check is what the sheet shows and what the job writes.
import type { Move } from '../engine/engine-types';
import type { Cell, MapInfo, Rot } from '../engine/types';
import { AD } from './appdata';
import { costWords, dismantleText, itemText, missingText, moveItems, requestOf, subCost, type BuyCtx, type BuyItem, type BuyRequest, type Rm } from './autobuy';
import { cellGap, nearCells, placeText, sideOf, spotWords } from './place';
import { cellsAt } from './scene';

/** One row in the basket: what Buy put in, priced by the engine, at the stock left when it was added. */
export interface BasketEntry {
  /** the row's key (one entry per row) */
  key: string;
  /** the row in short form (shortTitle) */
  title: string;
  items: BuyItem[];
  moves: Move[];
  /** net of refunds */
  cost: Rm;
  note: string | null;
}

/** the engine's first id for a building Buy next simulates (buynext.rs NEW_ID) */
const SIM_ID_BASE = 5000;

const nameOf = (t: string | undefined) => (t ? AD.buildings[t]?.name ?? t.replace(/^k(?=[A-Z])/, '') : 'tile');
const cap = (t: string) => t.charAt(0).toUpperCase() + t.slice(1);
const rotOf = (r: number | undefined): Rot => ((((r ?? 0) % 4) + 4) % 4) as Rot;

/** BaseGridMgr.GetExpansionCost: each plot costs (plots owned + 1) x 100 gold (engine-rs buynext.rs land_cost,
 *  tools/save_buy.py). */
export const PLOT_STEP_GOLD = 100;

/** The entries with every plot priced after the plots of the entries before it (each row was priced on the town as it
 *  is, so a second row's plot would carry the first plot's price and the helper would refuse the basket: review of #252).
 *  An entry's own plots (Buy all's) are already priced in order. */
export function landPriced(entries: readonly BasketEntry[]): BasketEntry[] {
  let before = 0;
  return entries.map((e) => {
    const n = e.items.filter((it) => it.kind === 'land').length;
    if (!n || !before) { before += n; return e; }
    const add = before * PLOT_STEP_GOLD;
    const items = e.items.map((it) => (it.kind === 'land' ? { ...it, cost: { ...(it.cost ?? {}), kGold: (it.cost?.kGold ?? 0) + add } } : it));
    before += n;
    return { ...e, items, cost: { ...e.cost, kGold: (e.cost.kGold ?? 0) + add * n } };
  });
}

/** What the stock holds after the basket's entries, in order (refunds put back). */
export function stockAfter(stock: Rm, entries: readonly BasketEntry[]): Rm {
  return entries.reduce<Rm>((left, e) => subCost(left, e.cost), { ...stock });
}

/** The basket as one request for the helper: the re-laid town's moves first (once), then every entry's items in order. */
export function basketRequest(entries: readonly BasketEntry[], relaid: Move[] = []): BuyRequest {
  return requestOf(entries.flatMap((e) => e.items), relaid);
}

/** A row's text in short form for the sheet's title (4 Dec): "Swap 1/9 Forests (lvl 3) in Lumberyard's reach
 *  for 4 Grand Trees (lvl 1)". The rest of a coordinate or #id goes into place words (placeText). */
export function shortTitle(text: string): string {
  let s = text
    .replace(/\bone of (\d+)\b/g, '1/$1')
    .replace(/ #\d+(?: at \(-?\d+, ?-?\d+\))?('s reach)/g, '$1')
    .replace(/ \(level (\d+)\)/g, ' (lvl $1)')
    .replace(/ at level (\d+)/g, ' (lvl $1)');
  // the new tiles' level, said when it is 1 too, as the old tiles' is
  if (/^(Swap|Replace)\b/.test(s) && /(?: for| with) \d+ [A-Z][\w' ]*$/.test(s) && !/ on (its|their) /.test(s)) s += ' (lvl 1)';
  return s;
}

/** A group's title: "Upgrade 17/20 Dense Wheats to lvl 3" from "Upgrade all 20 Dense Wheats level 2 -> 3" (or an older
 *  engine's "Upgrade 20 Dense Wheats level 2 -> 3 (each)"). */
export function groupTitle(label: string | undefined, k: number, n: number): string {
  const m = label?.match(/^Upgrade \d+ (.+) level \d+ -> (\d+) \(each\)$/) ?? label?.match(/^Upgrade all \d+ (.+) level \d+ -> (\d+)$/);
  if (!m) return `Upgrade ${k} of ${n}`;
  return `Upgrade ${k < n ? `${k}/${n}` : n} ${m[1]} to lvl ${m[2]}`;
}

const plural = (n: string) => (/s$/.test(n) ? n : `${n}s`);

/** The buildings a row changes (upgrades, moves, take-downs, its make-room moves included), by id. */
function touched(e: BasketEntry, m: MapInfo | null): Map<number, string | undefined> {
  const out = new Map<number, string | undefined>();
  for (const it of [...e.items, ...moveItems(e.moves)]) {
    if (it.kind !== 'upgrade' && it.kind !== 'move' && it.kind !== 'dismantle') continue;
    const t = ('type' in it ? it.type : undefined) ?? m?.buildings.find((b) => b.id === it.id)?.type;
    if (!out.has(it.id) || t) out.set(it.id, t);
  }
  return out;
}

/** The cells a row's new or moved buildings stand on, as "x,y". */
function groundOf(e: BasketEntry, m: MapInfo): Set<string> {
  const out = new Set<string>();
  const add = (cells: Cell[]) => cells.forEach(([x, y]) => out.add(`${x},${y}`));
  for (const it of e.items) {
    if (it.kind === 'build') add(cellsAt(m, { type: it.type, cells: [[it.place[0], it.place[1]]] }, it.place[0], it.place[1], rotOf(it.place[2])));
    else if (it.kind === 'move') {
      const b = m.buildings.find((x) => x.id === it.id);
      if (b) add(cellsAt(m, b, it.to[0], it.to[1], rotOf(it.to[2])));
    }
  }
  return out;
}

/** Why two rows cannot both be in the basket, as the end of "Replaced: X, it ...", or null. Rows conflict when they
 *  change the same building (take-downs, replaces, upgrades, moves), buy the same plot, or put buildings on the same
 *  cells. A fill ("+N Grand Trees (up to 82 fit)", a plot filled with tiles) names its cells, so it conflicts with
 *  another row exactly when those cells meet that row's: the fill is never recounted, the newer row wins (the maintainer,
 *  5 Dec: "conflicting list or something wont work"). */
export function entriesConflict(a: BasketEntry, b: BasketEntry, m: MapInfo | null): string | null {
  const ta = touched(a, m), tb = touched(b, m);
  const shared = [...ta.keys()].filter((id) => tb.has(id));
  if (shared.length) {
    const names = [...new Set(shared.map((id) => nameOf(ta.get(id) ?? tb.get(id))))];
    return `it used the same ${names.length === 1 && shared.length > 1 ? plural(names[0]) : names.length === 1 ? names[0] : 'buildings'}`;
  }
  const la = new Set(a.items.flatMap((it) => (it.kind === 'land' ? [it.chunk.join(',')] : [])));
  if (b.items.some((it) => it.kind === 'land' && la.has(it.chunk.join(',')))) return 'it bought the same plot';
  if (m) {
    const ga = groundOf(a, m);
    for (const c of groundOf(b, m)) if (ga.has(c)) return 'it needed the same ground';
  }
  return null;
}

/** The basket with a row added: every row already in it that conflicts with the new one comes out (the newer replaces
 *  the older), so no basket ever holds conflicting rows and "Yes, buy all" buys exactly what it lists. `replaced` is the
 *  one-line note ("Replaced: “X”, it used the same Forests."), also put on the new row's note. */
export function addEntry(entries: readonly BasketEntry[], add: BasketEntry, m: MapInfo | null): { entries: BasketEntry[]; replaced: string | null } {
  const out: BasketEntry[] = [];
  const said: string[] = [];
  for (const e of entries) {
    if (e.key === add.key) continue;
    const why = entriesConflict(e, add, m);
    if (why) said.push(`“${e.title}”, ${why}`); else out.push(e);
  }
  const replaced = said.length ? `Replaced: ${said.join('; ')}.` : null;
  out.push(replaced ? { ...add, note: [replaced, add.note].filter(Boolean).join(' ') } : add);
  return { entries: out, replaced };
}

/** Why the basket cannot be bought as it is, in a plain line, or null. The engine priced each row on the town before it;
 *  these are the clashes between rows that the helper's own check would refuse in its words (or not see at all: a
 *  building upgraded twice is priced at the wrong level). */
export function basketClash(entries: readonly BasketEntry[], stock: Rm, ctx: BuyCtx, m: MapInfo | null, relaid: Move[] = []): string | null {
  const q = (i: number) => `“${entries[i].title}”`;
  const after = 'buy one, then run Buy next again';
  const bld = (id: number) => (m ? placeText(m, `${nameOf(ctx.typeOf(id))} #${id}`) : `${nameOf(ctx.typeOf(id))} #${id}`);
  const upBy = new Map<number, number>(), goneBy = new Map<number, number>(), moveBy = new Map<number, number>(), landBy = new Map<string, number>();
  let left: Rm = { ...stock };
  for (let i = 0; i < entries.length; i++) {
    const e = entries[i];
    for (const it of [...e.items, ...moveItems(e.moves)]) {
      if (it.kind === 'upgrade' || it.kind === 'move' || it.kind === 'dismantle') {
        const g = goneBy.get(it.id);
        if (g !== undefined && g !== i) return `${q(g)} takes down ${bld(it.id)}, which ${q(i)} needs: ${after}.`;
        if (it.id >= SIM_ID_BASE && ctx.typeOf(it.id) == null) return `${q(i)} changes a building another purchase adds: ${after}.`;
      }
      if (it.kind === 'upgrade') {
        const j = upBy.get(it.id);
        if (j !== undefined && j !== i) return `${q(j)} and ${q(i)} both upgrade ${bld(it.id)}: ${after}.`;
        upBy.set(it.id, i);
      } else if (it.kind === 'move') {
        const j = moveBy.get(it.id);
        if (j !== undefined && j !== i) return `${q(j)} and ${q(i)} both move ${bld(it.id)}: ${after}.`;
        moveBy.set(it.id, i);
      } else if (it.kind === 'dismantle') {
        const j = upBy.get(it.id) ?? moveBy.get(it.id);
        if (j !== undefined && j !== i) return `${q(i)} takes down ${bld(it.id)}, which ${q(j)} needs: ${after}.`;
        goneBy.set(it.id, i);
      } else if (it.kind === 'land') {
        const k = it.chunk.join(',');
        const j = landBy.get(k);
        if (j !== undefined && j !== i) return `${q(j)} and ${q(i)} both buy ${m ? placeText(m, `land (${k})`) : 'the same plot'}: ${after}.`;
        landBy.set(k, i);
      }
    }
    const miss = missingText(e.cost, left);
    if (miss) return i ? `After the ones above it, ${q(i)} ${miss} more than you have: take one out.` : `${q(i)} ${miss} more than you have.`;
    left = subCost(left, e.cost);
  }
  return m ? groundClash(entries, m, relaid) : null;
}

/** Two entries' new or moved buildings on one cell of the town as the basket leaves it. */
function groundClash(entries: readonly BasketEntry[], m: MapInfo, relaid: Move[]): string | null {
  // every building's cells and the entry that put it there (-1: the town, or its re-laid moves)
  const at = new Map<string, { cells: Cell[]; who: number }>();
  const byId = new Map(m.buildings.map((b) => [b.id, b]));
  for (const b of m.buildings) at.set(`b${b.id}`, { cells: b.cells, who: -1 });
  const move = (id: number, to: readonly number[], who: number) => {
    const b = byId.get(id);
    if (b) at.set(`b${id}`, { cells: cellsAt(m, b, to[0], to[1], rotOf(to[2])), who });
  };
  for (const mv of relaid) move(mv.id, mv.to, -1);
  entries.forEach((e, i) => e.items.forEach((it, k) => {
    if (it.kind === 'move') move(it.id, it.to, i);
    else if (it.kind === 'dismantle') at.delete(`b${it.id}`);
    else if (it.kind === 'build') at.set(`n${i}.${k}`, { cells: cellsAt(m, { type: it.type, cells: [[it.place[0], it.place[1]]] }, it.place[0], it.place[1], rotOf(it.place[2])), who: i });
  }));
  const owner = new Map<string, number>();
  for (const { cells, who } of at.values()) {
    for (const [x, y] of cells) {
      const c = `${x},${y}`;
      const j = owner.get(c);
      if (j !== undefined && j >= 0 && who >= 0 && j !== who) {
        return `“${entries[j].title}” and “${entries[who].title}” both need ${spotWords(m, x, y)}: buy one, then run Buy next again.`;
      }
      if (j === undefined || j < 0) owner.set(c, who);
    }
  }
  return null;
}

/** One step of the sheet: its words, its price (null: none shown), and whether it takes something down. */
export interface StepLine { text: string; cost: Rm | null; off: boolean }

/** The request's purchases as the sheet lists them (moves are not listed), in place words (4 Dec): "Take down
 *  Forest #6 left of the Lumberyard: refund 350 gold, 12 wheat", "Build Grand Tree where Forest #6 stood", "Build Grand
 *  Tree right of the one in step 2". `priced`: the helper's price per request item (costsByItem), when checked. */
export function stepLines(buys: readonly BuyItem[], priced: readonly (Rm | undefined)[], m: MapInfo | null,
  at: (id: number) => [number, number] | undefined): StepLine[] {
  const gone: { id: number; name: string; cells: Cell[] }[] = [];
  const built: { step: number; name: string; cells: Cell[] }[] = [];
  const named = new Set<number>();
  const out: StepLine[] = [];
  buys.forEach((it, i) => {
    if (it.kind === 'move') return;
    const c = priced[i];
    if (it.kind === 'dismantle') {
      const b = m?.buildings.find((x) => x.id === it.id);
      const name = nameOf(it.type ?? b?.type);
      if (b) gone.push({ id: it.id, name, cells: b.cells });
      if (!m) { out.push({ text: cap(dismantleText(it, at(it.id), c)).replace(/^Takes /, 'Take '), cost: null, off: true }); return; }
      const near = b ? nearCells(m, b.cells, new Set([it.id])) : '';
      const refund = costWords(Object.fromEntries(Object.entries(c ?? it.cost ?? {}).filter(([, v]) => v < 0)));
      out.push({ text: `Take down ${name} #${it.id}${near ? ` ${near}` : ''}${refund ? `: refund ${refund}` : ''}`, cost: null, off: true });
      return;
    }
    // a price with nothing in it (a purchase priced only as part of its row) shows none, never "nothing"
    const raw = c ?? it.cost ?? null;
    const cost = raw && Object.values(raw).some((v) => Math.abs(v) > 1e-9) ? raw : null;
    if (it.kind === 'build' && m) {
      const name = nameOf(it.type);
      const cells = cellsAt(m, { type: it.type, cells: [[it.place[0], it.place[1]]] }, it.place[0], it.place[1], rotOf(it.place[2]));
      const lvl = it.to_level && it.to_level > 1 ? ` at level ${it.to_level}` : '';
      const step = out.length + 1;
      const was = gone.find((g) => g.cells.some(([x, y]) => cells.some(([a, b]) => a === x && b === y)));
      // the latest tile beside it, one straight beside it before one off a corner
      const touch = [...built].reverse().filter((p) => cellGap(p.cells, cells) <= 1);
      const near = touch.find((p) => !sideOf(p.cells, cells).includes(' and ')) ?? touch[0];
      built.push({ step, name, cells });
      // the first tile on a taken-down one's ground names it; the next ones there, the tile beside them
      if (was && !(near && named.has(was.id))) {
        named.add(was.id);
        out.push({ text: `Build ${name} where ${was.name} #${was.id} stood${lvl}`, cost, off: false });
        return;
      }
      if (near) {
        out.push({ text: `Build ${name} ${sideOf(near.cells, cells)} the ${near.name === name ? 'one' : near.name} in step ${near.step}${lvl}`, cost, off: false });
        return;
      }
    }
    out.push({ text: placeText(m, itemText(it)), cost, off: false });
  });
  return out;
}
