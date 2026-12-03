// The order of the "Buildings I mean to build" picker: the buildings most useful for this town first (ones it can build
// now: a blueprint it owns or a starter building), each with a short plain reason, then every other building A to Z.
import type { Town } from '../engine/types';
import { AD } from './appdata';

export interface PickItem { type: string; name: string; why?: string }

/** When the save lists no blueprints: a fixed list of buildings that pay in most towns. */
export const FALLBACK_TOP = ['kGoldMine', 'kIdleFarm', 'kIdleLumberyard', 'kIdleStoneMine', 'kWheatField', 'kForest', 'kBoulder', 'kVilla'];
const TOP_MAX = 10;

function rank(t: string, built: Set<string>, unlocked: Set<string>): { score: number; why: string } | null {
  const d = AD.buildings[t];
  if (!d) return null;
  const fresh = built.has(t) ? 0 : 2;
  if (d.housesChar && !unlocked.has(d.housesChar)) return { score: 6 + fresh, why: 'brings a new character to town' };
  if (t === 'kGoldMine') return { score: 5 + fresh, why: 'gold every harvest' };
  if (d.harvestKind === 'workstation') return { score: 4 + fresh, why: `gathers ${resWord(d.workstation)} all day` };
  if (d.resource) return { score: 3, why: `more ${resWord(d.resource)} to harvest` };
  if (d.cat === 'kEconomy') return { score: 2 + fresh, why: 'helps your income' };
  if (!built.has(t)) return { score: 1 + fresh, why: 'blueprint you own, not built yet' };
  return null;
}

const RES_WORD: Record<string, string> = { kWheat: 'wheat', kWood: 'wood', kStone: 'stone', kGem: 'crystal', kGold: 'gold' };
const resWord = (r: string | null | undefined) => (r && RES_WORD[r]) || 'resources';

/** [most useful first, the rest A to Z] over the plannable buildings. */
export function pickOrder(town: Town | null, plannable: { type: string; name: string }[]): [PickItem[], PickItem[]] {
  const byName = (a: PickItem, b: PickItem) => a.name.localeCompare(b.name);
  const all = plannable.map((p) => ({ type: p.type, name: p.name }));
  const owned = new Set((town?.blueprints ?? []).filter((b) => b.has).map((b) => b.type));
  let top: PickItem[];
  if (!town || !owned.size) {
    const set = new Set(plannable.map((p) => p.type));
    top = FALLBACK_TOP.filter((t) => set.has(t)).map((t) => ({ type: t, name: plannable.find((p) => p.type === t)!.name }));
  } else {
    const built = new Set(town.buildings.map((b) => b.type));
    const unlocked = new Set(town.chars.filter((c) => c.unlocked).map((c) => c.type));
    top = all.filter((p) => owned.has(p.type) || AD.buildings[p.type]?.starter)
      .map((p) => ({ p, r: rank(p.type, built, unlocked) }))
      .filter((x): x is { p: PickItem; r: { score: number; why: string } } => x.r !== null)
      .sort((a, b) => b.r.score - a.r.score || byName(a.p, b.p))
      .slice(0, TOP_MAX)
      .map(({ p, r }) => ({ ...p, why: r.why }));
  }
  const inTop = new Set(top.map((p) => p.type));
  return [top, all.filter((p) => !inTop.has(p.type)).sort(byName)];
}

/** Items whose name has every typed word (case-insensitive). */
export function filterPick(items: PickItem[], q: string): PickItem[] {
  const words = q.toLowerCase().split(/\s+/).filter(Boolean);
  return words.length ? items.filter((p) => words.every((w) => p.name.toLowerCase().includes(w))) : items;
}
