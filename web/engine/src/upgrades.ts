/**
 * Every building's next upgrade: cost, whether it is affordable now, or why not. A port of
 * tools/upgrades_available.py (classify) plus what the next level gives, from the game's description numbers.
 *
 * Cost rules (notes/game-data.md "Upgrade cost"): a building's own upgrade-cost table when it has one, otherwise
 * base_upgrade_cost x multiplier (stat-scaling buildings lvl^2+1, the rest 1 + k*lvl with k doubling every 5 levels).
 */
import type { BuildingDef, GameData, ResourceMap, Town, UpgradeRow, UpgradeState } from "../types.js";
import { pyRound } from "./py.js";

export const RES = ["kGold", "kWheat", "kWood", "kStone"] as const;
export const RES_NAMES: Record<string, string> = { kGold: "gold", kWheat: "wheat", kWood: "wood", kStone: "stone" };

export function mult(lvl: number, statScaling: boolean): number {
  if (statScaling) return lvl * lvl + 1;
  for (const [top, k] of [[4, 0.5], [9, 2], [14, 4], [19, 8], [24, 16], [29, 32]] as const) {
    if (lvl <= top) return 1 + k * lvl;
  }
  return 1 + 64 * lvl;
}

/** Cost of upgrading from stored level lvl (upgrades_available.next_cost). */
export function nextCost(d: BuildingDef | undefined, lvl: number): ResourceMap {
  const table = d?.upgrade_cost;
  const out: ResourceMap = {};
  if (table && table.length && lvl < table.length) {
    for (const [k, v] of Object.entries(table[lvl])) if (v) out[k] = v;
    return out;
  }
  const m = mult(lvl, !!d?.stat_scaling);
  for (const [k, v] of Object.entries(d?.base_upgrade_cost ?? {})) if (v) out[k] = pyRound(v * m);
  return out;
}

/** null: no resource upgrades; true/false: whether stored level lvl can be upgraded. */
export function canUpgrade(d: BuildingDef | undefined, lvl: number): boolean | null {
  const flags = d?.can_upgrade;
  if (flags === null || flags === undefined) return null;
  if (typeof flags === "boolean") return flags;
  return lvl < flags.length && !!flags[lvl];
}

/** Highest shown level reachable with resources (first stored level that cannot be upgraded, + 1), or null. */
export function maxLevel(d: BuildingDef | undefined): number | null {
  const f = d?.can_upgrade;
  if (!Array.isArray(f)) return null;
  const i = f.findIndex((ok) => ok !== true);
  return (i < 0 ? f.length - 1 : i) + 1;
}

export const HEADS: [UpgradeState, string][] = [
  ["afford", "Affordable now"], ["short", "Not affordable yet"],
  ["busy", "Under construction or upgrading"], ["max", "At max level"],
  ["none", "Not upgradable with resources"],
];

/** One row of upgrades_available.classify(). */
export interface ClassifyRow {
  id: number;
  name: string;
  lvl: number;
  x: number;
  y: number;
  label: string;
  state: string;
  cost?: ResourceMap;
  short?: ResourceMap;
}

/** upgrades_available.classify(save, defs): {afford, short, busy, max, none} rows, same keys and order. */
export function classify(town: Town, gd: GameData): Record<UpgradeState, ClassifyRow[]> {
  const have = town.resources;
  const rows: Record<UpgradeState, ClassifyRow[]> = { afford: [], short: [], busy: [], max: [], none: [] };
  for (const b of town.buildings) {
    const d = typeof b.type === "string" ? gd.buildings[b.type] : undefined;
    const lvl = b.upgrade_lvl as number;
    const row: ClassifyRow = {
      id: b.id, name: b.name as string, lvl: lvl + 1, x: b.x, y: b.y,
      label: `${b.name} (level ${lvl + 1}) at (${b.x},${b.y})`, state: b.state as string,
    };
    if (b.state !== "kNormal") {
      rows.busy.push(row);
      continue;
    }
    const ok = canUpgrade(d, lvl);
    if (!ok) {
      rows[ok === null ? "none" : "max"].push(row);
      continue;
    }
    row.cost = nextCost(d, lvl);
    const short: ResourceMap = {};
    for (const [k, v] of Object.entries(row.cost)) if (v > (have[k] ?? 0)) short[k] = v - (have[k] ?? 0);
    row.short = short;
    rows[Object.keys(short).length ? "short" : "afford"].push(row);
  }
  return rows;
}

function at<T>(v: T | T[] | null | undefined, i: number): T | null {
  if (Array.isArray(v)) return i >= 0 && i < v.length ? v[i] : null;
  return v ?? null;
}

/**
 * What going from stored level lvl to lvl + 1 gives: the description numbers that change and the next level's card
 * lines that differ from the current level's.
 */
export function nextLevelGives(d: BuildingDef | undefined, lvl: number): { text: string; changes: UpgradeRow["nextChanges"] } {
  if (!d) return { text: "", changes: [] };
  const cur = d.levels[lvl];
  const nxt = d.levels[lvl + 1];
  const changes: UpgradeRow["nextChanges"] = [];
  if (cur && nxt) {
    for (const k of new Set([...Object.keys(cur.params), ...Object.keys(nxt.params)])) {
      const a = cur.params[k] ?? null;
      const b = nxt.params[k] ?? null;
      if (a !== b) changes.push({ param: k, from: a, to: b });
    }
  }
  const r0 = at(d.range, lvl);
  const r1 = at(d.range, lvl + 1);
  if (r0 !== null && r1 !== null && r0 !== r1) {
    changes.push({ param: "range", from: String(r0 / 1.125), to: String(r1 / 1.125) });
  }
  let text = "";
  if (nxt) {
    const same = new Set(cur ? cur.text : []);
    text = nxt.text.filter((s) => !same.has(s)).join(" ");
  }
  if (!text && changes.length) text = changes.map((c) => `${c.param} ${c.from ?? "-"} -> ${c.to ?? "-"}`).join(", ");
  return { text, changes };
}

/** upgrades(gd, town): every building's next upgrade (docs/contracts.md UpgradeRow). */
export function upgrades(gd: GameData, town: Town): UpgradeRow[] {
  const out: UpgradeRow[] = [];
  const types = new Map(town.buildings.map((b) => [b.id, String(b.type)]));
  const lvls = new Map(town.buildings.map((b) => [b.id, b.upgrade_lvl as number]));
  for (const [state, rows] of Object.entries(classify(town, gd)) as [UpgradeState, ClassifyRow[]][]) {
    for (const r of rows) {
      const t = types.get(r.id)!;
      const d = gd.buildings[t];
      const lvl = lvls.get(r.id)!;
      const gives = state === "afford" || state === "short" ? nextLevelGives(d, lvl) : { text: "", changes: [] };
      out.push({
        id: r.id, type: t, name: r.name, level: r.lvl, maxLevel: maxLevel(d), state, buildingState: r.state,
        x: r.x, y: r.y, label: r.label, cost: r.cost ?? null,
        shortBy: r.short ?? null,
        buildPoints: state === "afford" || state === "short" ? at(d?.upgrade_pts, lvl) : null,
        nextEffect: gives.text, nextChanges: gives.changes,
      });
    }
  }
  return out;
}

/** The text tools/upgrades_available.py prints (without its --fetch). */
export function upgradesText(town: Town, gd: GameData): string {
  const have = town.resources;
  const lines = ["Have: " + RES.map((k) => `${have[k] ?? 0} ${RES_NAMES[k]}`).join(", ")];
  const rows = classify(town, gd);
  const fmt = (m: ResourceMap) => Object.entries(m).map(([k, v]) => `${v} ${RES_NAMES[k] ?? k}`).join(", ");
  for (const [key, head] of HEADS) {
    const txt: string[] = [];
    for (const r of rows[key]) {
      if (key === "busy") txt.push(`${r.label}: ${r.state}`);
      else if (key === "max" || key === "none") txt.push(r.label);
      else if (r.short && Object.keys(r.short).length) txt.push(`${r.label} -> level ${r.lvl + 1}: ${fmt(r.cost!)}  (short ${fmt(r.short)})`);
      else txt.push(`${r.label} -> level ${r.lvl + 1}: ${fmt(r.cost!)}`);
    }
    lines.push("", `${head} (${txt.length}):`);
    for (const s of pySortStrings(txt)) lines.push("  " + s);
  }
  return lines.join("\n") + "\n";
}

/** Python's sorted() on str: by code point. */
function pySortStrings(a: string[]): string[] {
  return [...a].sort((x, y) => {
    const ax = [...x];
    const ay = [...y];
    for (let i = 0; i < Math.min(ax.length, ay.length); i++) {
      const d = ax[i].codePointAt(0)! - ay[i].codePointAt(0)!;
      if (d) return d;
    }
    return ax.length - ay.length;
  });
}
