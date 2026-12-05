// The Buy next panel's request to the engine carries the Upgrades sheet's "Gold per run" (Codex, PR #13: the setting
// stopped reaching the engine when the panel replaced the old list), and a change to it changes the request, so the
// panel runs again.
import { describe, expect, it } from 'vitest';
import { boughtWords, buyCostText, buyNextRequest, buyPhaseText, buyTimeText, goldAt, goldPos, goldRange, holdIds, holdOrder, keptText, layoutChange, waitText, noIncomeWhy, plainWhy, rankRows, requestKey, runGold, shortWhy, trapText, upgradeLines } from './buynext';
import type { MapInfo } from '../engine/types';

const t = { num_harvests: 40, stats: { PlayTime: 36000 } };

describe('buy next request', () => {
  it('passes the Gold per run setting (null: the save average)', () => {
    expect(buyNextRequest(t, { aim: 'human', harvestsPerHour: null, goldPerRun: 450 }).goldPerRun).toBe(450);
    expect(buyNextRequest(t, { aim: 'human', harvestsPerHour: null, goldPerRun: null }).goldPerRun).toBeNull();
  });
  it('changes when Gold per run changes, so the panel runs the engine again', () => {
    const a = requestKey(buyNextRequest(t, { aim: 'human', harvestsPerHour: 2, goldPerRun: 300 }));
    const b = requestKey(buyNextRequest(t, { aim: 'human', harvestsPerHour: 2, goldPerRun: 600 }));
    expect(a).not.toBe(b);
  });
  it('keeps the harvests per hour rule (Town sheet setting, else engine-rs\'s estimate from the save)', () => {
    expect(buyNextRequest(t, { aim: 'scripted', harvestsPerHour: 3, goldPerRun: null })).toMatchObject({ aim: 'scripted', harvestsPerHour: 3 });
    const eng = { lookahead_levels: 0, harvests_per_hour: 4, harvests_per_hour_source: 'your average: 40 harvests in 10 h of play' };
    expect(buyNextRequest(t, { aim: 'human', harvestsPerHour: null, goldPerRun: null, cadence: eng })).toMatchObject(
      { harvestsPerHour: 4, harvestsPerHourSource: 'your average: 40 harvests in 10 h of play' });
    expect(buyNextRequest(t, { aim: 'human', harvestsPerHour: null, goldPerRun: null }).harvestsPerHour).toBe(0.5);
  });
});

describe('buy next words', () => {
  it('gold a run is the average, unless another value is set to plan with', () => {
    const save = { total_resources_ever: { kGold: 12376 }, stats: { NumBattlesPlayed: 34 } };
    expect(runGold(save, null)).toMatchObject({ used: 364, average: 364, runs: 34, own: null });
    expect(runGold(save, 100)).toMatchObject({ used: 100, average: 364, own: 100 });
    expect(runGold({ total_resources_ever: {}, stats: {} } as never, null)).toMatchObject({ used: 0, runs: 0 });
  });
  it('says what it is doing, n of m, and how long is left', () => {
    expect(buyPhaseText({ phase: 'score', done: 120, total: 198 })).toBe('Step 1 of 4 · trying every purchase on your town: 120 of 198');
    expect(buyTimeText({ elapsedMs: 4200, leftMs: 8600 })).toBe('4 s so far · about 9 s left');
    expect(buyTimeText({ elapsedMs: 1000, leftMs: null })).toContain('working out');
  });
  it('a refund reads as money back, not as a negative price', () => {
    expect(buyCostText({ kGold: -950, kWheat: 2, kStone: -4 })).toBe('2 wheat · 950 gold, 4 stone back');
    expect(buyCostText({ kGold: -970 })).toBe('970 gold back');
    expect(buyCostText({ kGold: 300, kWheat: 3 })).toBe('300 gold, 3 wheat');
  });
  it('the reason in plain words', () => {
    expect(plainWhy('-76.6 gold/h; the full plan -1.2 h (114 h); traps a worker in a pocket in 2 of 12 harvests, 0 now (ranked by the check all the same)'))
      .toBe('-76.6 gold/h; maxing out everything 1.2 h sooner; with hand aim, a worker gets stuck in 2 of 12 harvests (0 now)');
    expect(plainWhy('+3.0 stone/h; the full plan -0.0 h (129 h); cost, gain and payback are one upgrade\'s, scored once on #165 (a harvester\'s tile first, then the one the town\'s harvest bounces on most; which one is re-layout noise: the re-layout moves them anyway); click any of #165 (10,14), #140 (12,16)'))
      .toBe('+3.0 stone/h; the cost and gain are for one of them, any of #165 (10,14), #140 (12,16)');
    expect(plainWhy(undefined)).toBe('');
  });
  it('why a resource makes nothing between harvests', () => {
    const farm = { id: 1, type: 'kFarm', state: 'kNormal' };
    const town = (buildings: unknown[], at: number | null) => ({ buildings, chars: [{ unlocked: true, worker_building_id: at }] }) as never;
    expect(noIncomeWhy(town([], null), 'kWood')).toBe('no Lumberyard built: you get it from harvests');
    void farm;
  });
});

describe('buy next on the layout the page has', () => {
  it('sends the layout only when it is not the save\'s', () => {
    const saved = { 1: { x: 2, y: 3, rot: 0 }, 2: { x: 5, y: 5, rot: 1 } } as never;
    expect(layoutChange(saved, saved)).toBeNull();
    const now = { 2: { x: 6, y: 5, rot: 1 }, 1: { x: 2, y: 3, rot: 0 }, 9000: { x: 0, y: 0, rot: 0 } } as never;
    expect(layoutChange(saved, now)).toEqual([[1, 2, 3, 0], [2, 6, 5, 1]]);
    const r = buyNextRequest({ num_harvests: 0, stats: {} }, { aim: 'human', harvestsPerHour: 1, goldPerRun: null, layout: layoutChange(saved, now), launch: { x: 4, aim: [0, 1] } });
    expect(r.layout).toHaveLength(2);
    expect(requestKey(r)).not.toBe(requestKey(buyNextRequest({ num_harvests: 0, stats: {} }, { aim: 'human', harvestsPerHour: 1, goldPerRun: null })));
  });
});

describe('what you can upgrade', () => {
  it('identical buildings are one line, and what is at its highest level is left out', () => {
    const row = (id: number, type: string, level: number, state: string, maxLevel = 3) => ({ id, type, name: type, level, maxLevel, state, cost: {}, shortBy: {}, nextEffect: '' }) as never;
    const l = upgradeLines([row(1, 'kDenseWheat', 2, 'afford'), row(2, 'kDenseWheat', 2, 'afford'), row(3, 'kDenseWheat', 1, 'afford'), row(4, 'kBoulder', 3, 'max'),
      row(5, 'kForest', 1, 'busy'), row(6, 'kForest', 1, 'busy'), row(7, 'kHouse', 1, 'none', 1)]);
    expect(l.map((x) => [x.row.type, x.row.level, x.ids])).toEqual([['kDenseWheat', 2, [1, 2]], ['kDenseWheat', 1, [3]], ['kForest', 1, [5]], ['kForest', 1, [6]]]);
  });
  it('a row says in one line what it brings', () => {
    expect(shortWhy({ rates_delta: { kGold: -2, kWood: 12.4, kStone: 0.01 } } as never)).toBe('+12 wood, −2 gold an hour');
    expect(shortWhy({ rates_delta: { kWood: 3 }, relaid_moves: 2 } as never)).toBe('+3 wood an hour · after moving 2 buildings');
    expect(shortWhy({ unlock: true, why: '+1.0 gold/h; unlocks kRadical (unlock first)' } as never)).toBe('new character: Radical');
  });
});

describe('gold a run: a slider over what his Gold Mines can give', () => {
  it('is engine-rs\'s when the economy info has it, else 0 to twice the average', () => {
    expect(goldRange({ gold_range: { average: 364, min: 214, max: 414, mines: 1 } }, 364)).toEqual({ min: 214, max: 414, mines: 1 });
    expect(goldRange(null, 364)).toEqual({ min: 0, max: 728, mines: 0 });
  });
  it('the average sits in the middle, and nothing outside the range can be set', () => {
    const r = { min: 214, max: 414 };
    expect(goldAt(50, r, 364)).toBe(364);
    expect(goldAt(0, r, 364)).toBe(214);
    expect(goldAt(100, r, 364)).toBe(414);
    for (const p of [0, 10, 25, 50, 75, 100]) expect(Math.abs(goldPos(goldAt(p, r, 364), r, 364) - p)).toBeLessThan(1.5);
    expect(goldPos(1e6, r, 364)).toBe(100);
  });
});

describe('rank by payback time or by gain per hour', () => {
  const r = (key: string, gain_h: number, payback_h: number, more = {}) => ({ key, gain_h, payback_h, ...more }) as never;
  const rows = [r('a', 161, 0.1), r('b', 1131, 5), r('c', 317, 1), r('h', 1, 90, { unlock: true }), r('x', 9999, 0.01, { rough: true })];
  it('both keep new characters first and rough rows last', () => {
    expect(rankRows(rows, 'payback').map((x) => x.key)).toEqual(['h', 'a', 'c', 'b', 'x']);
    expect(rankRows(rows, 'gain').map((x) => x.key)).toEqual(['h', 'b', 'c', 'a', 'x']);
  });
});

describe('the stuck worker of the town now', () => {
  const m = { chunks: [], defs: {}, buildings: [
    { id: 4, type: 'kSpa', name: 'Spa', role: 'aura', planned: false, cells: [[5, 5], [6, 5]] },
    { id: 8, type: 'kBoulder', name: 'Boulder', role: 'resource', planned: false, cells: [[3, 5]] },
  ] } as unknown as MapInfo;
  const chars = [{ type: 'kRepentant', name: 'The Repentant' }] as never;
  const now = (trapped: number, trap?: object) => ({ value: 0, rates: {}, launch: [0, [0, 1]] as [number, [number, number]], trapped, trap: trap as never });
  const tr = { ch: 'kRepentant', t0: 41.6, secs: 12.2, ids: [8], walls: false, run: 0, runs: 1 };
  it('helper aim: the one exact harvest, who, from when, how long, against what', () => {
    expect(trapText({ aim: 'scripted', pocket_runs: 1, now: now(1, tr) }, { chars }, m))
      .toBe('The Repentant gets stuck in the exact harvest of your town now: from 42 s into it, for 12 s against the Boulder left of the Spa.');
    expect(trapText({ aim: 'scripted', pocket_runs: 1, now: now(0) }, { chars }, m)).toBeNull();
  });
  it('hand aim: a count of the spread, said to be hand aim', () => {
    expect(trapText({ aim: 'human', pocket_runs: 12, now: now(3, { ...tr, runs: 12, walls: true }) }, { chars }, m))
      .toBe('With hand aim, a worker gets stuck in 3 of 12 simulated harvests of your town now (the longest: The Repentant, 12 s against the Boulder left of the Spa and the wall).');
    // an older engine: no pocket_runs, no trap
    expect(trapText({ aim: 'human', now: now(1) }, null, null)).toBe('With hand aim, a worker gets stuck in 1 of 12 simulated harvests of your town now.');
  });
});

describe('hand aim: the first answer holds its order while the rest are checked', () => {
  it('keeps each row where it was, a row filled in keeps its place, an unknown row goes last', () => {
    const rows = [{ key: 'c' }, { key: 'new' }, { key: 'a' }, { key: 'b' }];
    expect(holdOrder(rows, [['a'], ['b'], ['c']]).map((r) => r.key)).toEqual(['a', 'b', 'c', 'new']);
    expect(holdOrder(rows, []).map((r) => r.key)).toEqual(['c', 'new', 'a', 'b']);
  });
  it('a plot whose close check comes back under another key (a fill) keeps the plot\'s place', () => {
    const held = [{ key: 'a' }, { key: 'build:kIdleLauncher:land3,2', chunk: [3, 2] as [number, number] }, { key: 'b' }];
    const now = [{ key: 'b' }, { key: 'a' }, { key: 'landfill:3,2', chunk: [3, 2] as [number, number] }];
    expect(holdOrder(now, held.map((r) => holdIds(r))).map((r) => r.key)).toEqual(['a', 'landfill:3,2', 'b']);
  });
  it('a replacement checked as an upgrade (another key, no plot) keeps its place through out.rest.was', () => {
    const held = [{ key: 'a' }, { key: 'replace:7,8' }, { key: 'b' }];
    const now = [{ key: 'b' }, { key: 'upgrade-these:7,8' }, { key: 'a' }];
    expect(holdOrder(now, held.map((r) => holdIds(r)), { 'upgrade-these:7,8': 'replace:7,8' }).map((r) => r.key)).toEqual(['a', 'upgrade-these:7,8', 'b']);
  });
});

describe('boughtWords', () => {
  it('names what gold buys to finish the plan, in plain words', () => {
    expect(boughtWords({ pooled: ['kWood'] })).toBe(' (gold buys wood at the Market)');
    expect(boughtWords({ pooled: ['kWheat', 'kWood'] })).toBe(' (gold buys wheat and wood at the Market)');
    expect(boughtWords({ pooled: [] })).toBe('');
    expect(boughtWords(undefined)).toBe('');
    expect(boughtWords({})).toBe('');
  });
});

describe('the Market box keeps what the full plan buys back (5 Dec: 13,000 wheat sold at 4, bought back at 18)', () => {
  it('says why it keeps a resource gold buys for the plan', () => {
    expect(keptText({ res: 'kWheat', have: 18375, keep: 18375, plan_needs: 34355, buy: 18, sell: 4, gold_buys: true }))
      .toBe('Keep all your wheat: your full plan still needs 34,355 more than you have, and gold buys it at 18 each. Selling it at 4 would cost you.');
  });
  it('names a part kept', () => {
    expect(keptText({ res: 'kStone', have: 17850, keep: 6959, plan_needs: 16370, buy: 180, sell: 7, gold_buys: false }))
      .toBe('Keep 6,959 stone: your full plan still needs 16,370 more than you have (it sells for 7).');
  });
});

describe('the Market box says when to sell a surplus (stockpile, one big order when the price is back: 5 Dec)', () => {
  const w = { res: 'kStone', size: 10000, at_price: 25, price_now: 7, spare: 10891, price_days: 3, stock_days: 0, days: 3, hours: 2.6, per_unit: 27.02, every_days: 8.6, share: 1 };
  it('waits for the price', () => {
    expect(waitText(w)).toBe('Sell 10,000 stone in one order when its price is back to 25 (7 now): in about 3 game days (about 2.6 h of play). Each unit then brings 27 gold.');
  });
  it('waits for the stock', () => {
    expect(waitText({ ...w, price_now: 40, spare: 4000, stock_days: 6, days: 6, hours: 5.2 }))
      .toBe('Sell 10,000 stone in one order when its price is back to 25 and you have 10,000 spare (4,000 now): in about 6 game days (about 5.2 h of play). Each unit then brings 27 gold.');
  });
});
