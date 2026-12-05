// The request the Buy next panel sends to the engine (tools/buy_next.py in the worker), from the app's settings:
// harvests per hour (the Town sheet's, else the save's average), the aim mode, and the Upgrades sheet's "Gold per run"
// (null: the save's average, total gold ever / battles), which sets the gold income behind affordability and order.
import type { AimMode, BuyNextProgress, BuyNextRequest, EconInfo } from '../engine/types';
import type { BuyRow, Cost, Layout, MapInfo, Res, Town, UpgradeRow, WorldLaunch } from '../engine/types';
import type { BuyNextOut, MarketKept, MarketWait } from '../engine/engine-types';
import { buildingWords } from './place';
import { bdef, RES_NAME } from './appdata';
import { costText, num, num1 } from './format';

/** Harvests per hour: the Town sheet's setting, else engine-rs's estimate from the save (harvest_cadence, sent with the
 *  economy info at load: EconInfo.opts), else the engine's default 0.5 while the town is still loading. */
export function cadence(set: number | null, eng?: EconInfo['opts'] | null): [number, string] {
  if (set) return [set, 'set on the Town sheet'];
  if (eng?.harvests_per_hour) return [eng.harvests_per_hour, eng.harvests_per_hour_source ?? 'estimated from your save'];
  return [0.5, 'default (the town is still loading)'];
}

/** Where each building stands in the page's layout ([id, x, y, rotation]), or null when that is where the save has it. */
export function layoutChange(saved: Layout, now: Layout): [number, number, number, number][] | null {
  const out: [number, number, number, number][] = [];
  let moved = false;
  for (const [id, p] of Object.entries(now)) {
    const a = saved[Number(id)];
    if (!a) continue; // planned, not built yet
    moved ||= a.x !== p.x || a.y !== p.y || a.rot !== p.rot;
    out.push([Number(id), p.x, p.y, p.rot]);
  }
  return moved ? out.sort((a, b) => a[0] - b[0]) : null;
}

/** A row's one line: what it brings an hour, by resource (the biggest first), or what it unlocks. */
export function shortWhy(r: Pick<BuyRow, 'rates_delta' | 'why' | 'unlock' | 'relaid_moves' | 'trapped'>): string {
  const u = r.unlock ? /unlocks ([^;(]+)/.exec(r.why ?? '')?.[1]?.trim() : undefined;
  const d = Object.entries(r.rates_delta ?? {}).filter(([, v]) => Math.abs(v) >= 0.05).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1])).slice(0, 3)
    .map(([k, v]) => `${v > 0 ? '+' : '−'}${num1(Math.abs(v))} ${RES_NAME[k as Res] ?? k}`);
  const parts = [u ? `new character: ${u.replace(/^k(?=[A-Z])/, '')}` : '', d.length ? `${d.join(', ')} an hour` : '',
    r.relaid_moves ? `after moving ${r.relaid_moves} building${r.relaid_moves === 1 ? '' : 's'}` : ''];
  return parts.filter(Boolean).join(' · ');
}

/** The upgrade table's lines: buildings of one type, level and state together, nothing at its highest level. */
export interface UpgradeLine { key: string; row: UpgradeRow; ids: number[] }
export function upgradeLines(rows: UpgradeRow[]): UpgradeLine[] {
  const by = new Map<string, UpgradeLine>();
  for (const r of rows) {
    if (r.state === 'max' || (r.maxLevel <= 1 && r.state !== 'busy') || r.state === 'none') continue;
    const key = r.state === 'busy' ? `busy:${r.id}` : `${r.type}:${r.level}:${r.state}`;
    const at = by.get(key);
    if (at) at.ids.push(r.id); else by.set(key, { key, row: r, ids: [r.id] });
  }
  return [...by.values()];
}

export type RankBy = 'payback' | 'gain';

/** The rows in the order chosen: houses that bring a new character first, rough rows after the closely checked, then the
 *  soonest payback or the biggest gain an hour. */
export function rankRows(rows: BuyRow[], by: RankBy): BuyRow[] {
  const pay = (r: BuyRow) => r.payback_h ?? Infinity, gain = (r: BuyRow) => r.gain_h ?? -Infinity;
  const cmp = (a: number, b: number) => (a === b ? 0 : a < b ? -1 : 1);
  return [...rows].sort((a, b) => Number(!a.unlock) - Number(!b.unlock) || Number(!!a.rough) - Number(!!b.rough)
    || (by === 'gain' ? cmp(gain(b), gain(a)) : cmp(pay(a), pay(b)) || cmp(gain(b), gain(a))) || (a.key < b.key ? -1 : 1));
}

/** What a row of the held order is known by: its key, the rough row's it stands for when its close check changed the key
 *  (out.rest.was: a plot's fill, a replacement that is an upgrade), and for land its plot. */
export function holdIds(r: { key: string; chunk?: [number, number] | null }, was?: Record<string, string>): string[] {
  const ids = [r.key];
  if (was?.[r.key]) ids.push(was[r.key]!);
  if (r.chunk) ids.push(`plot:${r.chunk[0]},${r.chunk[1]}`);
  return ids;
}

/** The rows in an order held from before (hand aim's first answer while the rest are checked closely: no row jumps while
 *  it is filled in): `order` lists each held row's ids (holdIds); a row takes the place of the first id it matches; a
 *  row the order does not know goes last, the others keep theirs. */
export function holdOrder<T extends { key: string; chunk?: [number, number] | null }>(rows: T[], order: string[][], was?: Record<string, string>): T[] {
  const at = new Map<string, number>();
  order.forEach((ids, i) => { for (const id of ids) if (!at.has(id)) at.set(id, i); });
  const place = (r: T) => holdIds(r, was).map((id) => at.get(id)).find((x) => x !== undefined);
  return rows.map((r, i) => ({ r, i, k: place(r) ?? order.length + i })).sort((a, b) => a.k - b.k || a.i - b.i).map((x) => x.r);
}

/** The gold a run can bring with the Gold Mines that have a worker, from none of their gold (min) to every paying hit at
 *  its best roll (max): engine-rs's (economy.rs gold_range, sent with the economy info). Until it arrives, 0 to twice
 *  the average. */
export function goldRange(e: Pick<EconInfo, 'gold_range'> | null | undefined, average: number): { min: number; max: number; mines: number } {
  const g = e?.gold_range;
  return g ? { min: g.min, max: g.max, mines: g.mines } : { min: 0, max: Math.max(2 * average, 1), mines: 0 };
}

/** The slider: 0..100 with the average in the middle, each half its own straight scale. */
export function goldAt(pos: number, r: { min: number; max: number }, average: number): number {
  const v = pos <= 50 ? r.min + (average - r.min) * (pos / 50) : average + (r.max - average) * ((pos - 50) / 50);
  return Math.abs(pos - 50) < 1 ? average : Math.round(v);
}
export function goldPos(v: number, r: { min: number; max: number }, average: number): number {
  if (v === average) return 50;
  const p = v < average ? 50 * ((v - r.min) / Math.max(1, average - r.min)) : 50 + 50 * ((v - average) / Math.max(1, r.max - average));
  return Math.min(100, Math.max(0, p));
}

/** Gold a run: the player's average so far, or the value set to plan with (own). */
export function runGold(t: { total_resources_ever: Record<string, number>; stats: Record<string, unknown> }, own: number | null):
  { used: number; average: number; runs: number; total: number; own: number | null } {
  const runs = Number(t.stats.NumBattlesPlayed ?? 0) || 0;
  const total = Number(t.total_resources_ever.kGold ?? 0) || 0;
  const average = runs ? Math.round(total / runs) : 0;
  return { used: own ?? average, average, runs, total, own };
}

/** Why a resource's income between harvests is nothing: no building for it, no worker in it, or no tile in its range. */
export function noIncomeWhy(t: Pick<Town, 'buildings' | 'chars'>, res: 'kWheat' | 'kWood'): string {
  const what = res === 'kWheat' ? { b: 'Farm', tiles: 'wheat field' } : { b: 'Lumberyard', tiles: 'forest' };
  const mine = t.buildings.filter((b) => { const d = bdef(b.type); return d?.workstation === res && d.harvestKind === 'workstation'; });
  if (!mine.length) return `no ${what.b} built: you get it from harvests`;
  const staffed = new Set(t.chars.filter((c) => c.unlocked && c.worker_building_id != null).map((c) => c.worker_building_id));
  if (!mine.some((b) => b.state !== 'kScaffold' && staffed.has(b.id))) return `no worker in your ${what.b}`;
  return `no ${what.tiles} in your ${what.b}'s range`;
}

/** A cost in words: what you pay and, for a replacement, what the game gives back. */
export function buyCostText(c: Cost): string {
  const pay: Cost = {}, back: Cost = {};
  for (const [r, v] of Object.entries(c) as [keyof Cost, number][]) { if (v > 0) pay[r] = v; else if (v < 0) back[r] = -v; }
  const b = Object.keys(back).length ? `${costText(back)} back` : '';
  if (b && !Object.keys(pay).length) return b;
  return b ? `${costText(pay)} · ${b}` : costText(c);
}

/** The engine's reason for a row, in plainer words (its text is the one the Python tool prints, kept the same there). */
export function plainWhy(why: string | undefined): string {
  if (!why) return '';
  return why
    .replace(/the full plan ([+-])([\d.]+) h \([\d.]+ h\)/g, (_, sign: string, h: string) => (Number(h) === 0 ? '' : `maxing out everything ${h} h ${sign === '-' ? 'sooner' : 'later'}`))
    .replace(/traps a worker in a pocket in its one exact harvest, (\d+) now \(ranked by the check all the same\)/g, 'a worker gets stuck in the exact harvest')
    .replace(/traps a worker in a pocket in (\d+) of (\d+) harvests, (\d+) now \(ranked by the check all the same\)/g, 'with hand aim, a worker gets stuck in $1 of $2 harvests ($3 now)')
    .replace(/cost, gain and payback are one upgrade's, scored once on #\d+ \(.*?\); click any of/g, 'the cost and gain are for one of them, any of')
    .replace(/scored once on #\d+ \(a harvester's tile first[^)]*\); the others:/g, 'the gain is for one of them; the others:')
    .replace(/\(the game refunds everything spent on it: ([^)]*)\)/g, '(you get back $1)')
    .replace(/(\d+) bounces a harvest on it/g, 'workers hit it $1 times per harvest')
    .replace(/(; )+/g, '; ').replace(/^; |; $/g, '');
}

/** The town now's stuck worker, in words: helper aim scores the one exact harvest, so the worker is stuck in it or not
 *  (who, from when, for how long, against what); hand aim counts a spread of harvests and says so. Null: nobody stuck. */
export function trapText(out: Pick<BuyNextOut, 'now' | 'pocket_runs' | 'aim'>, t: Pick<Town, 'chars'> | null, m: MapInfo | null): string | null {
  const n = out.now.trapped;
  if (!(n > 0)) return null;
  const tr = out.now.trap;
  const who = tr ? t?.chars.find((c) => c.type === tr.ch)?.name ?? tr.ch.replace(/^k(?=[A-Z])/, '') : null;
  const what = tr && m ? tr.ids.slice(0, 2).map((id) => buildingWords(m, id)) : [];
  if (tr?.walls) what.push('the wall');
  const against = what.length ? ` against ${what.join(' and ')}` : '';
  const s = (v: number) => `${Math.round(v)} s`;
  // an older engine sends no pocket_runs: its count is of 12 (hand aim) or of 1 (helper aim)
  const runs = out.pocket_runs ?? (out.aim === 'human' ? 12 : null);
  if (runs === 1) {
    return tr ? `${who} gets stuck in the exact harvest of your town now: from ${s(tr.t0)} into it, for ${s(tr.secs)}${against}.`
      : 'A worker gets stuck in the exact harvest of your town now.';
  }
  if (runs == null) return `A worker gets stuck in a simulated harvest of your town now.`;
  return `With hand aim, a worker gets stuck in ${n} of ${runs} simulated harvests of your town now${tr ? ` (the longest: ${who}, ${s(tr.secs)}${against})` : ''}.`;
}

/** What a run is doing, in plain words. */
export function buyPhaseText(p: Pick<BuyNextProgress, 'phase' | 'done' | 'total'>): string {
  const n = p.total > 0 ? `: ${Math.min(p.done, p.total)} of ${p.total}` : '';
  switch (p.phase) {
    case 'base': return 'Simulating your town as it is';
    case 'score': return `Step 1 of 4 · trying every purchase on your town${n}`;
    case 'deep': return `Step 2 of 4 · checking the best ones closely${n}`;
    case 'relaid': return `Step 3 of 4 · moving buildings around the best ones${n}`;
    case 'order': return `Step 4 of 4 · working out the buying order${n}`;
  }
}

export function buyTimeText(p: Pick<BuyNextProgress, 'elapsedMs' | 'leftMs'>): string {
  const s = `${Math.round(p.elapsedMs / 1000)} s so far`;
  if (p.leftMs === null) return `${s} · working out how long it takes`;
  const left = Math.max(1, Math.round(p.leftMs / 1000));
  return `${s} · about ${left < 90 ? `${left} s` : `${Math.round(left / 60)} min`} left`;
}

export interface BuyNextSettings { aim: AimMode; harvestsPerHour: number | null; goldPerRun: number | null; fps?: number | null; frameJitter?: number | null;
  frameDouble?: number | null; frameTriple?: number | null; frameDt?: number | null;
  layout?: [number, number, number, number][] | null; launch?: WorldLaunch | null;
  /** engine-rs's harvest rate from the save (econ.opts) */
  cadence?: EconInfo['opts'] | null;
  /** harvests a game day of recent play (lib/saveHistory), for the Market's price; null: the save's lifetime */
  harvestsPerDay?: { rate: number; source: string } | null }

export function buyNextRequest(_t: { num_harvests: unknown; stats: Record<string, unknown> }, s: BuyNextSettings): BuyNextRequest {
  const [hph, src] = cadence(s.harvestsPerHour, s.cadence);
  return { aim: s.aim, harvestsPerHour: hph, harvestsPerHourSource: src, goldPerRun: s.goldPerRun, steps: 4, ...(s.fps ? { fps: s.fps } : {}),
    ...(s.frameJitter != null ? { frameJitter: s.frameJitter } : {}), ...(s.frameDouble != null ? { frameDouble: s.frameDouble } : {}),
    ...(s.frameTriple != null ? { frameTriple: s.frameTriple } : {}), ...(s.frameDt ? { frameDt: s.frameDt } : {}),
    ...(s.layout ? { layout: s.layout } : {}), ...(s.launch ? { launch: s.launch } : {}),
    ...(s.harvestsPerDay ? { harvestsPerDay: s.harvestsPerDay.rate, harvestsPerDaySource: s.harvestsPerDay.source } : {}) };
}

/** Changes whenever a setting the result depends on changes (the panel runs the engine again). */
export const requestKey = (r: BuyNextRequest) => JSON.stringify(r);

/** " (gold buys wood and wheat at the Market)": said after "by how much you still need them" when the plan's hours
 *  count gold buying those (out.plan.pooled, economy.rs plan_hours_buy); "" when nothing is bought or an older engine. */
export function boughtWords(plan: { pooled?: string[] } | null | undefined): string {
  const names = (plan?.pooled ?? []).map((r) => RES_NAME[r as Res] ?? r);
  if (!names.length) return '';
  const list = names.length === 1 ? names[0] : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  return ` (gold buys ${list} at the Market)`;
}

/** A resource the full plan keeps (MarketKept): "Keep all your wheat: your full plan still needs 51,476 more than you
 *  have, and gold buys it at 18 each. Selling it at 4 would cost you." */
export function keptText(k: MarketKept): string {
  const all = k.keep >= k.have;
  const what = all ? `all your ${RES_NAME[k.res as Res]}` : `${num(k.keep)} ${RES_NAME[k.res as Res]}`;
  const buys = k.gold_buys && k.buy != null ? `, and gold buys it at ${num(k.buy)} each. Selling it at ${num(k.sell)} would cost you` : ` (it sells for ${num(k.sell)})`;
  return `Keep ${what}: your full plan still needs ${num(k.plan_needs)} more than you have${buys}.`;
}

/** The best way to sell a surplus when it is not now (MarketWait; director, 5 Dec: stockpile and sell in one big order
 *  when the price is back): "Sell 10,000 stone in one order when its price is back to 25 (7 now): in about 3 game days
 *  (about 2.6 h of play). Each unit then brings 27 gold." */
export function waitText(w: MarketWait): string {
  const res = RES_NAME[w.res as Res];
  const short = w.spare < w.size ? ` and you have ${num(w.size)} spare (${num(w.spare)} now)` : '';
  const when = w.days == null ? 'not at this income'
    : w.days === 0 ? 'now'
    : `in about ${num(w.days)} game day${w.days === 1 ? '' : 's'}${w.hours != null ? ` (about ${num1(w.hours)} h of play)` : ''}`;
  const price = w.price_now < w.at_price ? ` (${num(w.price_now)} now)` : '';
  return `Sell ${num(w.size)} ${res} in one order when its price is back to ${num(w.at_price)}${price}${short}: ${when}. Each unit then brings ${num1(w.per_unit)} gold.`;
}
