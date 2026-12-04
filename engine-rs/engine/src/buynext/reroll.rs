//! Re-rolls at the Guild Hall: per character, the harvest upgrades worth re-rolling to, what they add to the town's
//! score, and what hitting them costs (notes/reroll.md has the game code every rule here is read from).
//!
//! The game (AssignWorkerUI.OnRerollClicked / SetRerollingActive / SelectHarvestUpgrade, CharMetaInst):
//! - a re-roll costs 100 gold x (the character's harvest-upgrade levels + its NumTimesRerolled) (GetHarvestRerollCost);
//! - it takes every harvest upgrade away, then the player picks again, one pick per level taken away;
//! - each pick offers 2 upgrades (the panel's two HarvestUpgradeBtns), the first two of every type the character can
//!   take (CanAddHarvestUpgrade) shuffled by an unseeded System.Random: any two of them, equally likely.
//!
//! Every outcome is scored as Buy next scores a purchase: on a copy of the town with the character's upgrades
//! replaced, by the check (the economy model plus the simulated harvest in the page's aim mode) at the save's values,
//! on the town's own layout and launch (a re-roll moves nothing and changes no worker's building).

use super::{fit_launch, layout_of, par_map, tiles_of, Fixed};
use crate::economy::rates_per_hour;
use crate::geometry::{Bld, Tiles};
use crate::score::{make_ctx, relations, ScoreCtx, VArg};
use crate::sim::with_runs;
use crate::town::Launch;
use crate::decode::default_launch;
use crate::gamedata::GameData;
use crate::sim::full_launch;
use crate::town::{truthy, Town};
use super::{apply_layout, BuyNextOpts};
use indexmap::IndexMap;
use rustc_hash::FxHashMap;
use serde::Serialize;
use std::sync::Arc;

/// The Guild Hall's building type.
pub const GUILD_HALL: &str = "kGuildHall";
/// Upgrades offered per pick (AssignWorkerUI.HarvestUpgradeBtns: 2 in the game's level2 prefab).
pub const OFFERS: usize = 2;
/// Gold per upgrade level and per earlier re-roll (CharMetaInst.GetHarvestRerollCost: imul 64h).
pub const GOLD_PER: f64 = 100.0;
/// Hand aim (a spread of harvests per score): every outcome is screened on SCREEN_RUNS harvests, and the TOP_CHECKED
/// best of the screen are scored again on the check's own (CHECK_RUNS); only those are ranked. Helper aim at a fixed frame
/// time scores one exact harvest per outcome and needs no screen.
pub const SCREEN_RUNS: usize = 8;
pub const TOP_CHECKED: usize = 4;
/// More outcomes than this for one character: a coordinate climb instead of every outcome.
pub const EXHAUSTIVE_MAX: usize = 260;
/// A gain below this share of the town's score is not reported at all.
pub const MIN_GAIN_PCT: f64 = 0.1;
/// A gain below this share is reported but not advised (RerollRow::worth): swapping upgrades the score barely values
/// moves a simulated harvest's paths by about this much (his town, 4 Dec: up to 0.23 % for swaps of that kind).
pub const WORTH_PCT: f64 = 1.0;

/// HarvestUpgradeType, in enum order (Enums.harvest_upgrade).
const TYPES: [&str; 21] = [
    "kStamina", "kFasterWheat", "kFasterWood", "kFasterStone", "kWheatRange", "kPierceWood", "kPierceStone", "kPierceBuildings",
    "kExtraHarvestLength", "kHarvestSpeed", "kWheatTime", "kWoodTime", "kStoneTime", "kMoreBuildPts", "kFarmSpeed",
    "kLumberyardSpeed", "kStoneMineSpeed", "kExtraGoldMined", "kCantDestroyCrystal", "kFasterCrystal", "kExtraCrystalMined",
];
/// CanAddHarvestUpgrade's switch (jump table at RVA 0x4C50D0): types taken at most once (GetHarvestUpgrade == null).
pub(super) const ONCE: [&str; 7] = ["kPierceWood", "kPierceStone", "kPierceBuildings", "kWheatTime", "kWoodTime", "kStoneTime", "kCantDestroyCrystal"];
/// ... and types offered only once the player has a blueprint (MetaSaveData.Blueprints[type].HasBlueprint).
const NEEDS_BLUEPRINT: [(&str, &str); 5] = [
    ("kFarmSpeed", "kFarm"),
    ("kLumberyardSpeed", "kLumberyard"),
    ("kStoneMineSpeed", "kStoneMine"),
    ("kExtraGoldMined", "kGoldMine"),
    ("kExtraCrystalMined", "kCrystalCavern"),
];
/// HarvestUpgradeInfo.DLCVersion > 0 (data/harvest_upgrades.json): offered only with the DLC (DLCUtl.CanAccessDLC).
const DLC: [&str; 3] = ["kCantDestroyCrystal", "kFasterCrystal", "kExtraCrystalMined"];
/// Farmer, Lumberjack and Stone Miner do nothing in this build (notes/reroll.md "Workstation upgrades"): the game reads
/// their bonus (GetHarvestUpgradeBonusAmt 14 / 15 / 16) only in BuildingInst.GetTaskTgtSecs for building types 8 / 10 / 12,
/// the old kFarm / kLumberyard / kStoneMine (IsInGame false); the Farms, Lumberyards and Stone Mines a town builds are
/// kIdleFarm / kIdleLumberyard / kIdleStoneMine (72-74), whose timer is GetHarvestTime x 60 with no worker bonus. So an
/// outcome with them scores exactly as one without, and they are not "unvalued": their value is 0. (They are offered only
/// with the old types' blueprints, NEEDS_BLUEPRINT, which no save we have holds.)
pub const NO_EFFECT: [&str; 3] = ["kFarmSpeed", "kLumberyardSpeed", "kStoneMineSpeed"];
/// Upgrades the score does not value where they would count: Crystal Whisperer (kCantDestroyCrystal) keeps a Crystal
/// Monolith its worker empties (BaseGridMgr.WorkerHarvestResource, RVA 0x482833: an emptied crystal tile is destroyed
/// unless an upgraded Guard House is in range or the worker HasHarvestUpgrade 18), and the simulated harvest never
/// destroys one. In a town without a Crystal Monolith it changes nothing (value 0), so it is listed only where one stands.
pub const UNVALUED: [&str; 1] = ["kCantDestroyCrystal"];

/// UNVALUED's types that would count in `town`: Crystal Whisperer only where a Crystal Monolith stands.
pub fn unvalued_in(town: &Town, pool: &[&str]) -> Vec<String> {
    let monolith = town.buildings.iter().any(|b| b.ty == "kCrystalMonolith");
    UNVALUED.iter().filter(|u| pool.contains(u) && monolith).map(|s| s.to_string()).collect()
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RerollRow {
    pub char: String,
    pub name: String,
    /// picks a re-roll gives (the character's upgrade levels)
    pub slots: usize,
    pub now: IndexMap<String, f64>,
    pub best: IndexMap<String, f64>,
    /// the check's value of the town with the best outcome, its gain over the town now (per hour) and that in %
    pub value: f64,
    pub gain_h: f64,
    pub gain_pct: f64,
    pub rates_delta: IndexMap<String, f64>,
    /// the next re-roll's gold, the chance one re-roll lands the best outcome (picking for it), the re-rolls that takes
    /// on average and their gold on average (each costs 100 more than the one before)
    pub cost: f64,
    pub chance: f64,
    pub exp_rerolls: f64,
    pub exp_cost: f64,
    /// hours the outcome's gain takes to earn exp_cost back (gold equivalents)
    pub payback_h: f64,
    /// the gain is big enough to advise the re-roll (WORTH_PCT)
    pub worth: bool,
    /// outcomes scored
    pub tried: usize,
    /// the biggest gain (when it is another outcome) and the next soonest to pay back: (upgrades, gain in %, chance per
    /// re-roll)
    pub alts: Vec<(IndexMap<String, f64>, f64, f64)>,
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RerollOut {
    /// a Guild Hall stands in the town (built, not a scaffold)
    pub unlocked: bool,
    pub aim: String,
    /// the town's check value now
    pub base: f64,
    /// characters worth re-rolling, best gain first
    pub rows: Vec<RerollRow>,
    /// characters with upgrades that are best as they are
    pub keep: Vec<String>,
    pub pool: Vec<String>,
    pub unvalued: Vec<String>,
    pub ms: f64,
}

/// The types `town`'s characters can be offered (CanAddHarvestUpgrade without the once-only rule).
pub fn pool(gd: &GameData, town: &Town) -> Vec<&'static str> {
    let has_bp = |b: &str| town.blueprints.iter().any(|x| x.ty == b && truthy(&x.has));
    // DLC access (DLCUtl.CanAccessDLC reads the platform's ownership, which no save holds): a DLC character unlocked, or
    // the DLC's lift raised (MetaSaveData.ElevatorDLCLvl)
    let dlc = town.chars.iter().any(|c| truthy(&c.unlocked) && gd.characters.get(&c.ty).and_then(|d| d.dlc).unwrap_or(0) > 0)
        || town.raw.get("elevator_dlc_lvl").and_then(|v| v.as_f64()).unwrap_or(0.0) > 0.0;
    TYPES
        .iter()
        .copied()
        .filter(|t| gd.harvest_upgrades.get(*t).and_then(|v| v.get("in_game")).and_then(|v| v.as_bool()).unwrap_or(false))
        .filter(|t| dlc || !DLC.contains(t))
        .filter(|t| NEEDS_BLUEPRINT.iter().all(|(u, b)| u != t || has_bp(b)))
        .collect()
}

/// Every outcome of `n` picks from `pool`: a count per type, once-only types at most 1.
pub fn outcomes(pool: &[&str], n: usize) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    let mut cur = vec![0u8; pool.len()];
    fn rec(pool: &[&str], i: usize, left: usize, cur: &mut Vec<u8>, out: &mut Vec<Vec<u8>>) {
        if left == 0 {
            out.push(cur.clone());
            return;
        }
        if i == pool.len() {
            return;
        }
        let cap = if ONCE.contains(&pool[i]) { 1 } else { left };
        for k in (0..=cap.min(left)).rev() {
            cur[i] = k as u8;
            rec(pool, i + 1, left - k, cur, out);
        }
        cur[i] = 0;
    }
    rec(pool, 0, n, &mut cur, &mut out);
    out
}

/// The chance one re-roll lands exactly `target` (a count per pool type), the player picking for it: each pick offers
/// two of the types still allowed (a once-only type taken drops out), any two equally likely.
pub fn chance(pool: &[&str], target: &[u8]) -> f64 {
    let once: Vec<bool> = pool.iter().map(|t| ONCE.contains(t)).collect();
    let mut memo: FxHashMap<Vec<u8>, f64> = FxHashMap::default();
    fn p(rem: &[u8], target: &[u8], once: &[bool], memo: &mut FxHashMap<Vec<u8>, f64>) -> f64 {
        if rem.iter().all(|r| *r == 0) {
            return 1.0;
        }
        if let Some(v) = memo.get(rem) {
            return *v;
        }
        // offered: every type except a once-only one already taken
        let avail: Vec<usize> = (0..rem.len()).filter(|&i| !(once[i] && target[i] > 0 && rem[i] == 0)).collect();
        let m = avail.len();
        let mut sum = 0.0;
        let mut pairs = 0.0;
        let take = |i: usize, memo: &mut FxHashMap<Vec<u8>, f64>| -> f64 {
            if rem[i] == 0 {
                return 0.0;
            }
            let mut r = rem.to_vec();
            r[i] -= 1;
            p(&r, target, once, memo)
        };
        if m < OFFERS {
            for &a in &avail {
                sum += take(a, memo);
            }
            pairs = 1.0;
            sum = sum.min(1.0);
        } else {
            for x in 0..m {
                for y in x + 1..m {
                    let (a, b) = (avail[x], avail[y]);
                    sum += take(a, memo).max(take(b, memo));
                    pairs += 1.0;
                }
            }
        }
        let v = sum / pairs;
        memo.insert(rem.to_vec(), v);
        v
    }
    p(target, target, &once, &mut memo)
}

/// The gold the re-rolls take on average until one lands the outcome: the k-th (from 0) costs 100 x (slots + rerolled
/// + k), and a re-roll lands it with chance p: sum over k of (1-p)^k x cost_k.
pub fn expected_cost(slots: usize, rerolled: f64, p: f64) -> f64 {
    if p <= 0.0 {
        return f64::INFINITY;
    }
    GOLD_PER * ((slots as f64 + rerolled) / p + (1.0 - p) / (p * p))
}

fn as_map(pool: &[&str], counts: &[u8]) -> IndexMap<String, f64> {
    pool.iter().zip(counts).filter(|(_, c)| **c > 0).map(|(t, c)| (t.to_string(), *c as f64)).collect()
}

fn counts_of(pool: &[&str], m: &IndexMap<String, f64>) -> Option<Vec<u8>> {
    let mut v = vec![0u8; pool.len()];
    for (k, n) in m {
        let i = pool.iter().position(|t| t == k)?;
        v[i] = *n as u8;
    }
    Some(v)
}

/// One scoring context for every outcome scored on one thread: Buy next's check (buynext::check, at the save's
/// values), with the town's characters swapped in and the harvest cache cleared for each outcome. The economy model is
/// cached on the layout, which a re-roll leaves as it is (nor does it change who works where), so it is built once;
/// test reused_context_scores_as_a_fresh_one checks the scores bit for bit against a fresh context per outcome.
pub(super) struct Scorer<'f> {
    f: &'f Fixed,
    ctx: ScoreCtx,
    launch: Launch,
    layout: Vec<Bld>,
    tiles: Tiles,
}

impl<'f> Scorer<'f> {
    /// One exact harvest per score (helper aim at a fixed frame time).
    pub(super) fn one_run(f: &Fixed) -> bool {
        crate::score::one_run_default(&f.opts)
    }
    pub(super) fn new(f: &'f Fixed, base: &Arc<Town>, launch: &Launch) -> Scorer<'f> {
        let mut ctx = make_ctx(f.gd.clone(), base.clone(), &f.opts);
        // helper aim at a fixed frame time: one exact harvest at the planned aim (ScoreCtx.deterministic, as the layout
        // search's oneRun); hand aim: the check's spread of harvests
        ctx.deterministic = Scorer::one_run(f);
        // as buynext::ctx_of: the check's harvests without a wedged worker's lift, the values held fixed
        ctx.check_trap.set(true);
        *ctx.values_cache.borrow_mut() = Some(f.vw.clone());
        Scorer { f, ctx, launch: fit_launch(base, launch), layout: layout_of(base), tiles: tiles_of(base) }
    }
    pub(super) fn score(&mut self, town: Town) -> (f64, IndexMap<String, f64>) {
        self.score_on(town, self.f.fid.check_runs)
    }
    /// The best score over `grid` (buynext::fit_grid: the launches a re-plan chooses among), and its index.
    pub(super) fn score_fit(&mut self, town: Town, grid: &[Launch]) -> (f64, usize) {
        let keep = self.launch.clone();
        let mut best = (f64::NEG_INFINITY, 0);
        for (i, l) in grid.iter().enumerate() {
            self.launch = l.clone();
            let v = self.score(town.clone()).0;
            if v > best.0 {
                best = (v, i);
            }
        }
        self.launch = keep;
        best
    }
    /// On `runs` harvests (the check's seed; one exact harvest whatever `runs` when deterministic).
    fn score_on(&mut self, town: Town, runs: usize) -> (f64, IndexMap<String, f64>) {
        self.ctx.town = Arc::new(town);
        self.ctx.hcache.borrow_mut().clear();
        let (ctx, l, t, ln) = (&self.ctx, &self.layout, &self.tiles, &self.launch);
        let r = with_runs(ctx, Some(runs), None, || relations(ctx, l, t, false, VArg::Derived, ln, false));
        let v = r.metrics.get("value").and_then(|x| x.as_f64()).unwrap_or(r.value) + self.f.run_value(&self.ctx.town);
        (v, rates_per_hour(&r.economy, self.f.hph))
    }
}

fn threads() -> usize {
    #[cfg(feature = "parallel")]
    {
        rayon::current_num_threads()
    }
    #[cfg(not(feature = "parallel"))]
    {
        1
    }
}

/// The outcomes of character `ci`, scored: one Scorer per thread, the outcomes dealt out in runs; results in order.
/// `runs`: the harvests per score (None: the check's).
pub(super) fn score_many(f: &Fixed, base: &Arc<Town>, launch: &Launch, ci: usize, pl: &[&str], outs: &[Vec<u8>]) -> Vec<(f64, IndexMap<String, f64>)> {
    score_many_on(f, base, launch, ci, pl, outs, None)
}
fn score_many_on(
    f: &Fixed,
    base: &Arc<Town>,
    launch: &Launch,
    ci: usize,
    pl: &[&str],
    outs: &[Vec<u8>],
    runs: Option<usize>,
) -> Vec<(f64, IndexMap<String, f64>)> {
    if outs.is_empty() {
        return vec![];
    }
    let per = outs.len().div_ceil(threads().clamp(1, outs.len()));
    let chunks: Vec<&[Vec<u8>]> = outs.chunks(per).collect();
    par_map(chunks, |ch| {
        let mut s = Scorer::new(f, base, launch);
        ch.iter()
            .map(|o| {
                let mut t = base.as_ref().clone();
                t.chars[ci].harvest_upgrades = as_map(pl, o);
                match runs {
                    Some(r) => s.score_on(t, r),
                    None => s.score(t),
                }
            })
            .collect::<Vec<_>>()
    })
    .into_iter()
    .flatten()
    .collect()
}

/// Of outcomes in payback order (their gains in %), the one to advise: the first worth advising (WORTH_PCT), else the
/// first.
fn pick_target(pcts: &[f64]) -> usize {
    pcts.iter().position(|p| *p >= WORTH_PCT).unwrap_or(0)
}

/// Whether the town has a working Guild Hall.
pub fn unlocked(town: &Town) -> bool {
    town.buildings.iter().any(|b| b.ty == GUILD_HALL && b.state == "kNormal")
}

/// Per character: the best re-roll outcome and its gain, by the check (opts: Buy next's; layout and launch as the page
/// has them).
///
/// `only`: score these characters alone (the site splits the characters over its workers and merges the rows).
pub fn reroll(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts, only: Option<&[String]>, progress: &mut dyn FnMut(usize, usize, &str)) -> RerollOut {
    let t0 = crate::search::now_ms();
    let f = Fixed::new(gd.clone(), town, opts);
    let mut t = match &opts.layout {
        Some(l) => apply_layout(&gd, town, l),
        None => town.clone(),
    };
    if opts.launch.is_some() {
        t.last_harvest = opts.launch.clone();
    }
    let open = unlocked(&t);
    let pl = pool(&gd, &t);
    let mut out = RerollOut {
        unlocked: open,
        aim: opts.aim.as_str().into(),
        base: 0.0,
        rows: vec![],
        keep: vec![],
        pool: pl.iter().map(|s| s.to_string()).collect(),
        unvalued: unvalued_in(&t, &pl),
        ms: 0.0,
    };
    if !open {
        out.ms = crate::search::now_ms() - t0;
        return out;
    }
    let launch = fit_launch(&t, &full_launch(&t, &t.last_harvest.clone().unwrap_or_else(default_launch)));
    let base = Arc::new(t);
    let (b0v, b0r) = Scorer::new(&f, &base, &launch).score(base.as_ref().clone());
    struct B0 {
        v: f64,
        rates: IndexMap<String, f64>,
    }
    let b0 = B0 { v: b0v, rates: b0r };
    out.base = b0.v;
    let raw_chars = base.raw.get("chars").and_then(|c| c.as_array()).cloned().unwrap_or_default();
    let rerolled_of = |ty: &str| {
        raw_chars
            .iter()
            .find(|c| c.get("type").and_then(|x| x.as_str()) == Some(ty))
            .and_then(|c| c.get("num_times_rerolled"))
            .and_then(|x| x.as_f64())
            .unwrap_or(0.0)
    };
    let who: Vec<usize> = base
        .chars
        .iter()
        .enumerate()
        .filter(|(_, c)| truthy(&c.unlocked) && c.harvest_upgrades.values().sum::<f64>() >= 1.0)
        .filter(|(_, c)| only.map(|o| o.contains(&c.ty)).unwrap_or(true))
        .map(|(i, _)| i)
        .collect();
    let total = who.len();
    for (k, &ci) in who.iter().enumerate() {
        let c = &base.chars[ci];
        let name = c.name.clone().unwrap_or_else(|| c.ty.trim_start_matches('k').to_string());
        progress(k, total, &name);
        let slots = c.harvest_upgrades.values().sum::<f64>().round() as usize;
        let all = outcomes(&pl, slots);
        let n_all = all.len();
        let scored: Vec<(Vec<u8>, f64, IndexMap<String, f64>)> = if all.len() <= EXHAUSTIVE_MAX {
            if Scorer::one_run(&f) {
                let res = score_many(&f, &base, &launch, ci, &pl, &all);
                all.into_iter().zip(res).map(|(o, (v, r))| (o, v, r)).collect()
            } else {
                // the screen, then the best of it on the check's harvests
                let quick = score_many_on(&f, &base, &launch, ci, &pl, &all, Some(SCREEN_RUNS));
                let mut idx: Vec<usize> = (0..all.len()).collect();
                idx.sort_by(|a, b| quick[*b].0.total_cmp(&quick[*a].0).then(a.cmp(b)));
                let top: Vec<Vec<u8>> = idx.into_iter().take(TOP_CHECKED).map(|i| all[i].clone()).collect();
                let res = score_many(&f, &base, &launch, ci, &pl, &top);
                top.into_iter().zip(res).map(|(o, (v, r))| (o, v, r)).collect()
            }
        } else {
            // a coordinate climb from the upgrades now: each pick in turn swapped for every type, the best kept
            let mut cur = counts_of(&pl, &c.harvest_upgrades).unwrap_or_else(|| {
                let mut v = vec![0u8; pl.len()];
                v[0] = slots as u8;
                v
            });
            let mut seen: FxHashMap<Vec<u8>, (f64, IndexMap<String, f64>)> = FxHashMap::default();
            let (v0, r0) = score_many(&f, &base, &launch, ci, &pl, std::slice::from_ref(&cur)).remove(0);
            seen.insert(cur.clone(), (v0, r0));
            let mut best_v = v0;
            for _round in 0..4 {
                let mut moved = false;
                for from in 0..pl.len() {
                    if cur[from] == 0 {
                        continue;
                    }
                    let cands: Vec<Vec<u8>> = (0..pl.len())
                        .filter(|&to| to != from)
                        .map(|to| {
                            let mut v = cur.clone();
                            v[from] -= 1;
                            v[to] += 1;
                            v
                        })
                        .filter(|v| v.iter().zip(&pl).all(|(n, t)| !ONCE.contains(t) || *n <= 1))
                        .filter(|v| !seen.contains_key(v))
                        .collect();
                    let res = score_many(&f, &base, &launch, ci, &pl, &cands);
                    for (o, r) in cands.into_iter().zip(res) {
                        seen.insert(o, r);
                    }
                    let (bo, bv) = seen.iter().map(|(o, (v, _))| (o, *v)).fold((cur.clone(), best_v), |a, (o, v)| if v > a.1 { (o.clone(), v) } else { a });
                    if bv > best_v {
                        cur = bo;
                        best_v = bv;
                        moved = true;
                    }
                }
                if !moved {
                    break;
                }
            }
            seen.into_iter().map(|(o, (v, r))| (o, v, r)).collect()
        };
        // outcomes scored (screened, for hand aim)
        let tried = if n_all <= EXHAUSTIVE_MAX { n_all } else { scored.len() };
        // the outcome to aim for: of those gaining at least MIN_GAIN_PCT, the one whose re-rolls pay back soonest (its
        // expected gold over its gain): an outcome a re-roll rarely lands can cost more than its gain ever pays
        let rerolled = rerolled_of(&c.ty);
        let pct_of = |v: f64| if b0.v.abs() > 0.0 { 100.0 * (v - b0.v) / b0.v.abs() } else { 0.0 };
        let now_counts = counts_of(&pl, &c.harvest_upgrades);
        let mut ranked: Vec<(Vec<u8>, f64, IndexMap<String, f64>, f64, f64)> = scored
            .into_iter()
            .filter(|(o, v, _)| pct_of(*v) >= MIN_GAIN_PCT && now_counts.as_ref() != Some(o))
            .map(|(o, v, r)| {
                let p = chance(&pl, &o);
                let pay = expected_cost(slots, rerolled, p) / (v - b0.v);
                (o, v, r, p, pay)
            })
            .collect();
        // soonest payback first; then the bigger gain, then the order of the types (a stable answer)
        ranked.sort_by(|a, b| a.4.total_cmp(&b.4).then(b.1.total_cmp(&a.1)).then(b.0.cmp(&a.0)));
        if ranked.is_empty() {
            out.keep.push(c.ty.clone());
            continue;
        }
        // the soonest to pay back of those worth advising (WORTH_PCT); only when none is, the soonest of the rest
        let first = ranked.remove(pick_target(&ranked.iter().map(|r| pct_of(r.1)).collect::<Vec<_>>()));
        ranked.insert(0, first);
        let (bo, bv, br, bp, bpay) = ranked[0].clone();
        let gain = bv - b0.v;
        let pct = pct_of(bv);
        let rates_delta: IndexMap<String, f64> =
            br.iter().map(|(k, v)| (k.clone(), v - b0.rates.get(k).copied().unwrap_or(0.0))).collect();
        // the biggest gain, when it is another outcome, and the next soonest
        let top = ranked.iter().enumerate().max_by(|a, b| a.1 .1.total_cmp(&b.1 .1).then(b.0.cmp(&a.0))).map(|(i, _)| i).unwrap_or(0);
        let mut alt_i: Vec<usize> = if top != 0 { vec![top] } else { vec![] };
        alt_i.extend((1..ranked.len()).filter(|i| *i != top).take(2));
        let alts = alt_i.into_iter().map(|i| (as_map(&pl, &ranked[i].0), pct_of(ranked[i].1), ranked[i].3)).collect();
        out.rows.push(RerollRow {
            char: c.ty.clone(),
            name,
            slots,
            now: c.harvest_upgrades.clone(),
            best: as_map(&pl, &bo),
            value: bv,
            gain_h: gain,
            gain_pct: pct,
            rates_delta,
            cost: GOLD_PER * (slots as f64 + rerolled),
            chance: bp,
            exp_rerolls: if bp > 0.0 { 1.0 / bp } else { f64::INFINITY },
            exp_cost: expected_cost(slots, rerolled, bp),
            payback_h: bpay,
            worth: pct >= WORTH_PCT,
            tried,
            alts,
        });
    }
    progress(total, total, "");
    out.rows.sort_by(|a, b| b.gain_h.total_cmp(&a.gain_h));
    out.ms = crate::search::now_ms() - t0;
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn repo(p: &str) -> String {
        std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap()
    }

    #[test]
    fn reused_context_scores_as_a_fresh_one() {
        // the demo town (a Guild Hall, characters with upgrades): a few outcomes of one character scored through one
        // Scorer in a row equal Buy next's check on a fresh context each, bit for bit, in both aim modes
        use super::super::{check, Vs, G};
        use crate::harvest::AimMode;
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&repo("data/fixtures/bench/demo.json")).unwrap()).unwrap());
        let ci = town.chars.iter().position(|c| truthy(&c.unlocked) && c.harvest_upgrades.values().sum::<f64>() >= 2.0).unwrap();
        let pl = pool(&gd, &town);
        let outs: Vec<Vec<u8>> = outcomes(&pl, 2).into_iter().step_by(17).take(4).collect();
        for aim in [AimMode::Scripted, AimMode::Human] {
            let opts = BuyNextOpts { aim, harvests_per_hour: 2.0, fast: true, dead_penalty: Some(0.0), ..Default::default() };
            let f = Fixed::new(gd.clone(), &town, &opts);
            let launch = fit_launch(&town, &full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch)));
            let mut s = Scorer::new(&f, &town, &launch);
            let mut seen = vec![];
            for o in &outs {
                let mut t = town.as_ref().clone();
                t.chars[ci].harvest_upgrades = as_map(&pl, o);
                let fresh = check(&G::new(&f), &Vs::new(t.clone()), &launch);
                let (v, rates) = s.score(t);
                assert_eq!(v.to_bits(), fresh.v.to_bits(), "{:?} {:?}: {v} vs {}", aim, o, fresh.v);
                assert_eq!(rates, fresh.rates);
                seen.push(v);
            }
            // and the check sees the upgrades: two levels of Extra Harvest Length (a longer harvest) against none score apart
            // (the sampled outcomes may all score alike on helper aim's one exact run)
            for hu in [IndexMap::new(), IndexMap::from([("kExtraHarvestLength".to_string(), 2.0)])] {
                let mut t = town.as_ref().clone();
                t.chars[ci].harvest_upgrades = hu;
                seen.push(s.score(t).0);
            }
            let n = seen.len();
            assert!(seen[n - 1] != seen[n - 2], "{:?}: {:?}", aim, seen);
        }
    }

    #[test]
    fn workstation_upgrades_change_nothing() {
        // Farmer, Lumberjack, Stone Miner (NO_EFFECT): a town's workstations are the kIdle* types, whose timers the game
        // does not shorten for them, so the demo town scores the same with its Farm / Lumberyard workers holding them; and
        // Crystal Whisperer is not listed as unvalued where no Crystal Monolith stands
        use crate::harvest::AimMode;
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&repo("data/fixtures/bench/demo.json")).unwrap()).unwrap());
        for t in NO_EFFECT {
            assert!(gd.def(match t {
                "kFarmSpeed" => "kFarm",
                "kLumberyardSpeed" => "kLumberyard",
                _ => "kStoneMine",
            })
            .in_game
                == Some(false));
        }
        let ws: Vec<usize> = town
            .chars
            .iter()
            .enumerate()
            .filter(|(_, c)| {
                let id = c.worker_building_id.unwrap_or(-1);
                town.buildings.iter().any(|b| b.id == id && b.ty.starts_with("kIdle") && b.ty != "kIdleLauncher")
            })
            .map(|(i, _)| i)
            .collect();
        assert!(!ws.is_empty(), "the demo town staffs a Farm, Lumberyard or Stone Mine");
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 2.0, fast: true, dead_penalty: Some(0.0), ..Default::default() };
        let f = Fixed::new(gd.clone(), &town, &opts);
        let launch = fit_launch(&town, &full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch)));
        let mut s = Scorer::new(&f, &town, &launch);
        let (v0, r0) = s.score(town.as_ref().clone());
        let mut t = town.as_ref().clone();
        for &i in &ws {
            for u in NO_EFFECT {
                t.chars[i].harvest_upgrades.insert(u.to_string(), 3.0);
            }
        }
        let (v1, r1) = s.score(t.clone());
        assert_eq!(v0.to_bits(), v1.to_bits());
        assert_eq!(r0, r1);
        assert!(!t.buildings.iter().any(|b| b.ty == "kCrystalMonolith"));
        assert!(unvalued_in(&t, &["kCantDestroyCrystal"]).is_empty());
        let mut m = t.clone();
        let mut b = m.buildings[0].clone();
        b.ty = "kCrystalMonolith".into();
        m.buildings.push(b);
        assert_eq!(unvalued_in(&m, &["kCantDestroyCrystal"]), vec!["kCantDestroyCrystal".to_string()]);
    }

    #[test]
    fn advice_prefers_an_outcome_worth_it() {
        // a quicker payback under 1 % gives way to a slower one at 1 % or more; with none at 1 %, the quickest
        assert_eq!(pick_target(&[0.4, 0.2, 1.3, 2.0]), 2);
        assert_eq!(pick_target(&[0.4, 0.2]), 0);
        assert_eq!(pick_target(&[1.0, 3.0]), 0);
    }

    #[test]
    fn outcomes_respect_once_only() {
        let pool = ["kFasterWheat", "kPierceWood", "kHarvestSpeed"];
        let o = outcomes(&pool, 2);
        // wheat x2, wheat+pierce, wheat+speed, pierce+speed, speed x2 (no pierce x2)
        assert_eq!(o.len(), 5);
        assert!(o.iter().all(|v| v[1] <= 1));
    }

    #[test]
    fn chance_of_one_pick() {
        // one pick, 4 types: a given type is in the pair with chance 2/4
        let pool = ["kFasterWheat", "kFasterWood", "kFasterStone", "kHarvestSpeed"];
        let p = chance(&pool, &[1, 0, 0, 0]);
        assert!((p - 0.5).abs() < 1e-12, "{p}");
    }

    #[test]
    fn chance_two_picks_distinct_and_double() {
        let pool = ["kFasterWheat", "kFasterWood", "kFasterStone", "kHarvestSpeed"];
        // the same type twice: 1/2 per pick
        assert!((chance(&pool, &[2, 0, 0, 0]) - 0.25).abs() < 1e-12);
        // two different types: the first pick needs either (5 of 6 pairs hold one of them), the second the other (1/2)
        assert!((chance(&pool, &[1, 1, 0, 0]) - 5.0 / 6.0 * 0.5).abs() < 1e-12);
        // a once-only type taken drops out of the next pick's offers
        let pool2 = ["kPierceWood", "kFasterWood", "kFasterStone"];
        // first: pierce or wood offered (all 3 pairs hold one); then 2 left if pierce taken (wood certain), or 3 with
        // pierce still there if wood taken first (pierce in 2 of 3 pairs); the player takes pierce first when offered
        let p = chance(&pool2, &[1, 1, 0]);
        // pairs: {P,W}: take P -> next {W,S}: 1; {P,S}: P -> 1; {W,S}: W -> next pick of 3 types, P in 2/3
        assert!((p - (1.0 + 1.0 + 2.0 / 3.0) / 3.0).abs() < 1e-12, "{p}");
    }

    #[test]
    fn expected_cost_sums_rising_costs() {
        // certain: one re-roll at 100 x slots
        assert!((expected_cost(2, 0.0, 1.0) - 200.0).abs() < 1e-9);
        // p = 1/2, 2 slots: sum (1/2)^k x 100 (2 + k) = 100 (4 + 2) = 600
        assert!((expected_cost(2, 0.0, 0.5) - 600.0).abs() < 1e-9);
    }
}
