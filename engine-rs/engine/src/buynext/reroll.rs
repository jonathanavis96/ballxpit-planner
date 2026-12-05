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
/// More outcomes than this for one character: a coordinate climb instead of every outcome. 500 scores every outcome of
/// three picks from his pool of 13 (390), which the stopping rules need: an outcome not scored never counts as reaching a
/// rule's gain, so with a climb the chances are a lower bound.
pub const EXHAUSTIVE_MAX: usize = 500;
/// Outcomes listed (to say whether a rule is exactly "holds these upgrades") up to this many; past it, the scored ones.
const OUTCOMES_LISTED: usize = 20_000;
/// The stopping rules' work per character (states x offered pairs, summed over the rules).
const RULES_WORK: f64 = 60e6;
/// The pick-guide search's work per rule (states followed, summed over its trials).
const GUIDE_WORK: f64 = 6e6;
/// A guide's unnamed types may change a state's chance or expected gain by at most this share of the rule's own (the
/// card shows chances and gains to about 1 %).
const NAMED_TOL: f64 = 1e-3;
/// A rule reached by at most this many outcomes names them ("until it is A or B").
pub const SET_LISTED: usize = 3;
/// The soonest rules (by the best picking) given a pick guide and advised.
pub const GUIDED: usize = 8;
/// At most this many stopping rules scored per character (spread over the outcomes' gains, the biggest always in).
pub const MAX_RULES: usize = 200;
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
    /// the next re-roll's gold, the chance one re-roll reaches the rule (picking for it), the re-rolls that takes on
    /// average and their gold on average (each costs 100 more than the one before)
    pub cost: f64,
    pub chance: f64,
    pub exp_rerolls: f64,
    pub exp_cost: f64,
    /// hours the outcome's gain takes to earn exp_cost back (gold equivalents)
    pub payback_h: f64,
    /// the gain is big enough to advise the re-roll (WORTH_PCT)
    pub worth: bool,
    /// the rule: "re-roll until the upgrades gain at least min_gain_pct"; `outcomes` of the scored outcomes reach it, all
    /// of them hold `need`, and need_exact: they are every outcome holding `need` ("until it has <need>"). `best` is the
    /// outcome it most often ends on, and the value, gain, chance, gold and payback are the rule's expected ones.
    pub need: IndexMap<String, f64>,
    pub need_exact: bool,
    pub outcomes: usize,
    pub min_gain_pct: f64,
    /// what to take at every pick: of the two offered, the one earlier here (types named in priority order; past them any).
    /// The chance, gold and payback are for following it.
    pub guide: Vec<String>,
    /// how many of `guide`'s first types the card names (shown_types); past them, anything when `shown_enough`, else
    /// the guide's order goes on (the card says "...")
    pub shown: usize,
    pub shown_enough: bool,
    /// the outcomes that reach the rule, when there are at most SET_LISTED of them (biggest gain first), to name them
    pub set: Vec<IndexMap<String, f64>>,
    /// outcomes scored
    pub tried: usize,
    /// the next soonest rules to pay back: (the outcome each most often ends on, gain in %, chance per re-roll)
    pub alts: Vec<(IndexMap<String, f64>, f64, f64)>,
    /// the biggest gain (re-rolling until the best outcome itself), when it is another rule
    pub top: Option<RerollChoice>,
}

/// One stopping rule, as RerollRow has its fields.
#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RerollChoice {
    pub guide: Vec<String>,
    pub shown: usize,
    pub shown_enough: bool,
    pub set: Vec<IndexMap<String, f64>>,
    pub best: IndexMap<String, f64>,
    pub need: IndexMap<String, f64>,
    pub need_exact: bool,
    pub outcomes: usize,
    pub min_gain_pct: f64,
    pub gain_h: f64,
    pub gain_pct: f64,
    pub chance: f64,
    pub exp_rerolls: f64,
    pub exp_cost: f64,
    pub payback_h: f64,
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

/// What one re-roll gives under a stopping rule "keep re-rolling until the upgrades gain at least G" (`gains`: the
/// outcomes whose gain is known; an outcome missing from it never counts as reaching G), the player picking at each pick
/// the offered type that gives the better chance of reaching G (exact optimal picking: a recursion over the picks so far,
/// each pick two of the still-allowed types, any two equally likely; on equal chances the bigger expected gain).
#[derive(Clone, Debug, PartialEq)]
pub struct Reach {
    /// the chance one re-roll ends at or above G
    pub p: f64,
    /// the expected gain of the outcome it ends on, given it reached G
    pub gain: f64,
    /// the outcome it most often ends on among those reaching G
    pub likely: Vec<u8>,
}

pub fn reach(pool: &[&str], slots: usize, gains: &FxHashMap<Vec<u8>, f64>, g: f64) -> Reach {
    let once: Vec<bool> = pool.iter().map(|t| ONCE.contains(t)).collect();
    let avail = |s: &[u8]| -> Vec<usize> { (0..s.len()).filter(|&i| !(once[i] && s[i] > 0)).collect() };
    // backward: (chance of reaching G, expected gain x chance) from a state (the counts picked so far)
    fn back(
        s: &mut Vec<u8>,
        left: usize,
        g: f64,
        gains: &FxHashMap<Vec<u8>, f64>,
        avail: &dyn Fn(&[u8]) -> Vec<usize>,
        memo: &mut FxHashMap<Vec<u8>, (f64, f64)>,
    ) -> (f64, f64) {
        if left == 0 {
            return match gains.get(s.as_slice()) {
                Some(v) if *v >= g => (1.0, *v),
                _ => (0.0, 0.0),
            };
        }
        if let Some(v) = memo.get(s.as_slice()) {
            return *v;
        }
        let av = avail(s);
        let kids: Vec<(f64, f64)> = av
            .iter()
            .map(|&i| {
                s[i] += 1;
                let r = back(s, left - 1, g, gains, avail, memo);
                s[i] -= 1;
                r
            })
            .collect();
        let better = |a: (f64, f64), b: (f64, f64)| if b.0 > a.0 || (b.0 == a.0 && b.1 > a.1) { b } else { a };
        let v = match kids.len() {
            0 => (0.0, 0.0),
            1 => kids[0],
            m => {
                let (mut p, mut e, mut n) = (0.0, 0.0, 0.0);
                for x in 0..m {
                    for y in x + 1..m {
                        let k = better(kids[x], kids[y]);
                        p += k.0;
                        e += k.1;
                        n += 1.0;
                    }
                }
                (p / n, e / n)
            }
        };
        memo.insert(s.clone(), v);
        v
    }
    let mut memo: FxHashMap<Vec<u8>, (f64, f64)> = FxHashMap::default();
    let mut s = vec![0u8; pool.len()];
    let (p, e) = back(&mut s, slots, g, gains, &avail, &mut memo);
    // forward: where the policy ends, to name the outcome it most often lands
    let mut layer: FxHashMap<Vec<u8>, f64> = FxHashMap::default();
    layer.insert(vec![0u8; pool.len()], 1.0);
    for d in 0..slots {
        let mut next: FxHashMap<Vec<u8>, f64> = FxHashMap::default();
        for (st, pr) in &layer {
            let av = avail(st);
            let val = |i: usize| -> (f64, f64) {
                let mut c = st.clone();
                c[i] += 1;
                if d + 1 == slots {
                    match gains.get(&c) {
                        Some(v) if *v >= g => (1.0, *v),
                        _ => (0.0, 0.0),
                    }
                } else {
                    memo.get(&c).copied().unwrap_or((0.0, 0.0))
                }
            };
            let mut add = |i: usize, w: f64| {
                let mut c = st.clone();
                c[i] += 1;
                *next.entry(c).or_insert(0.0) += w;
            };
            match av.len() {
                0 => {}
                1 => add(av[0], *pr),
                m => {
                    let w = pr / ((m * (m - 1) / 2) as f64);
                    for x in 0..m {
                        for y in x + 1..m {
                            let (a, b) = (val(av[x]), val(av[y]));
                            add(if b.0 > a.0 || (b.0 == a.0 && b.1 > a.1) { av[y] } else { av[x] }, w);
                        }
                    }
                }
            }
        }
        layer = next;
    }
    let likely = layer
        .iter()
        .filter(|(o, _)| gains.get(*o).is_some_and(|v| *v >= g))
        .max_by(|a, b| a.1.total_cmp(b.1).then(b.0.cmp(a.0)))
        .map(|(o, _)| o.clone())
        .unwrap_or_default();
    Reach { p, gain: if p > 0.0 { e / p } else { 0.0 }, likely }
}

/// What one re-roll gives when the player follows a pick guide: at each pick, of the two offered, the type earlier in
/// `order` (an index per pool type, every type once). Exact for that guide (a pass over the picks, each pick two of the
/// still-allowed types, any two equally likely); `reach` is the best any picking can do.
pub fn follow(pool: &[&str], slots: usize, gains: &FxHashMap<Vec<u8>, f64>, g: f64, order: &[usize]) -> Reach {
    let once: Vec<bool> = pool.iter().map(|t| ONCE.contains(t)).collect();
    let mut rank = vec![usize::MAX; pool.len()];
    for (k, &i) in order.iter().enumerate() {
        rank[i] = k;
    }
    let mut layer: FxHashMap<Vec<u8>, f64> = FxHashMap::default();
    layer.insert(vec![0u8; pool.len()], 1.0);
    for _ in 0..slots {
        let mut next: FxHashMap<Vec<u8>, f64> = FxHashMap::default();
        for (st, pr) in &layer {
            let av: Vec<usize> = (0..st.len()).filter(|&i| !(once[i] && st[i] > 0)).collect();
            let mut add = |i: usize, w: f64| {
                let mut c = st.clone();
                c[i] += 1;
                *next.entry(c).or_insert(0.0) += w;
            };
            match av.len() {
                0 => {}
                1 => add(av[0], *pr),
                m => {
                    // in rank order, the k-th type is taken whenever it is offered with a later one: m - 1 - k pairs
                    let mut by: Vec<usize> = av.clone();
                    by.sort_by_key(|i| (rank[*i], *i));
                    let w = pr / ((m * (m - 1) / 2) as f64);
                    for (k, &i) in by.iter().enumerate() {
                        let n = m - 1 - k;
                        if n > 0 {
                            add(i, w * n as f64);
                        }
                    }
                }
            }
        }
        layer = next;
    }
    let (mut p, mut e) = (0.0, 0.0);
    let mut likely: (Vec<u8>, f64) = (vec![], -1.0);
    let mut ends: Vec<(&Vec<u8>, &f64)> = layer.iter().collect();
    ends.sort_by(|a, b| a.0.cmp(b.0));
    for (o, pr) in ends {
        if let Some(v) = gains.get(o).filter(|v| **v >= g) {
            p += pr;
            e += pr * v;
            if *pr > likely.1 {
                likely = (o.clone(), *pr);
            }
        }
    }
    Reach { p, gain: if p > 0.0 { e / p } else { 0.0 }, likely: likely.0 }
}

/// The pick guide for the rule "until the upgrades gain at least G" whose re-rolls pay back soonest: a priority order
/// over the pool (the types the rule's outcomes hold most first, then improved by moving one type at a time while the
/// payback shortens), what following it gives, and how many of its first types the guide needs to name (past them, the
/// order changes neither the chance nor the gain: checked by reversing the rest).
pub fn guide(pool: &[&str], slots: usize, gains: &FxHashMap<Vec<u8>, f64>, g: f64, rerolled: f64) -> (Vec<usize>, Reach, usize) {
    let n = pool.len();
    let pay = |r: &Reach| if r.p > 0.0 && r.gain > 0.0 { expected_cost(slots, rerolled, r.p) / r.gain } else { f64::INFINITY };
    // first: how many levels of each type the rule's outcomes hold (their gain as weight), most first
    let mut w = vec![0.0; n];
    for (o, v) in gains {
        if *v >= g {
            for i in 0..n {
                w[i] += o[i] as f64 * v.max(1e-9);
            }
        }
    }
    let mut order: Vec<usize> = (0..n).collect();
    order.sort_by(|a, b| w[*b].total_cmp(&w[*a]).then(a.cmp(b)));
    let mut best = follow(pool, slots, gains, g, &order);
    let mut best_pay = pay(&best);
    // a work budget: each trial follows every state of the picks (about C(n + slots - 1, slots) at the last pick), so
    // more picks try fewer moves (3 picks from 13: every move; 6 picks: about 26 trials, ~0.1 s)
    let states = (1..=slots).fold(1.0f64, |a, k| a * (n + k - 1) as f64 / k as f64);
    let mut trials = (GUIDE_WORK / (states * n as f64)).max(2.0 * n as f64) as usize;
    'search: for _round in 0..4 {
        let mut moved = false;
        for from in 0..n {
            for to in 0..n {
                if to == from || to + 1 == from {
                    continue;
                }
                if trials == 0 {
                    break 'search;
                }
                trials -= 1;
                let mut o = order.clone();
                let t = o.remove(from);
                o.insert(if to > from { to - 1 } else { to }, t);
                let r = follow(pool, slots, gains, g, &o);
                let pr = pay(&r);
                if pr < best_pay * (1.0 - 1e-9) {
                    (order, best, best_pay, moved) = (o, r, pr, true);
                }
            }
        }
        if !moved {
            break;
        }
    }
    let named = named_types(pool, slots, gains, g, &order);
    (order, best, named)
}

/// How many of `order`'s first types a guide must name so that any order of the rest gives the same chance and gain
/// (within NAMED_TOL, under what the card shows). Exact by backward induction: under `order`, every state's chance of
/// reaching G and expected gain x chance (every state, reachable or not); the rest may go in any order when, at every
/// state, every type of the rest still allowed leads to the same value (a pick between two of them then never changes
/// what follows, whatever order decides it). The fewest first types for which that holds; else all of them.
pub fn named_types(pool: &[&str], slots: usize, gains: &FxHashMap<Vec<u8>, f64>, g: f64, order: &[usize]) -> usize {
    let n = pool.len();
    let once: Vec<bool> = pool.iter().map(|t| ONCE.contains(t)).collect();
    let mut rank = vec![usize::MAX; n];
    for (k, &i) in order.iter().enumerate() {
        rank[i] = k;
    }
    fn val(
        s: &mut Vec<u8>,
        left: usize,
        g: f64,
        gains: &FxHashMap<Vec<u8>, f64>,
        once: &[bool],
        rank: &[usize],
        memo: &mut FxHashMap<Vec<u8>, (f64, f64)>,
    ) -> (f64, f64) {
        if left == 0 {
            return match gains.get(s.as_slice()) {
                Some(v) if *v >= g => (1.0, *v),
                _ => (0.0, 0.0),
            };
        }
        if let Some(v) = memo.get(s.as_slice()) {
            return *v;
        }
        let mut av: Vec<usize> = (0..s.len()).filter(|&i| !(once[i] && s[i] > 0)).collect();
        av.sort_by_key(|i| (rank[*i], *i));
        let m = av.len();
        let kids: Vec<(f64, f64)> = av
            .iter()
            .map(|&i| {
                s[i] += 1;
                let r = val(s, left - 1, g, gains, once, rank, memo);
                s[i] -= 1;
                r
            })
            .collect();
        let v = match m {
            0 => (0.0, 0.0),
            1 => kids[0],
            _ => {
                let w = 1.0 / ((m * (m - 1) / 2) as f64);
                let (mut p, mut e) = (0.0, 0.0);
                for (k, kv) in kids.iter().enumerate() {
                    let c = (m - 1 - k) as f64 * w;
                    p += c * kv.0;
                    e += c * kv.1;
                }
                (p, e)
            }
        };
        memo.insert(s.clone(), v);
        v
    }
    let mut memo: FxHashMap<Vec<u8>, (f64, f64)> = FxHashMap::default();
    let mut s0 = vec![0u8; n];
    let root = val(&mut s0, slots, g, gains, &once, &rank, &mut memo);
    // the value of every state one pick on, leaves included
    let child = |st: &Vec<u8>, i: usize| -> (f64, f64) {
        let mut c = st.clone();
        c[i] += 1;
        if c.iter().map(|x| *x as usize).sum::<usize>() == slots {
            match gains.get(&c) {
                Some(v) if *v >= g => (1.0, *v),
                _ => (0.0, 0.0),
            }
        } else {
            memo.get(&c).copied().unwrap_or((0.0, 0.0))
        }
    };
    let tol_p = NAMED_TOL * root.0.max(1e-12);
    let tol_e = NAMED_TOL * root.1.abs().max(1e-12);
    let mut states: Vec<&Vec<u8>> = memo.keys().collect();
    states.push(&s0);
    (1..n)
        .find(|&k| {
            let rest: Vec<usize> = order[k..].to_vec();
            states.iter().all(|st| {
                let vs: Vec<(f64, f64)> = rest.iter().filter(|&&i| !(once[i] && st[i] > 0)).map(|&i| child(st, i)).collect();
                vs.windows(2).all(|w| (w[0].0 - w[1].0).abs() <= tol_p && (w[0].1 - w[1].1).abs() <= tol_e)
            })
        })
        .unwrap_or(n)
}

/// The card names at most this many of a guide's types.
pub const SHOWN_MAX: usize = 3;
/// The card's guide stops naming types once the rest, picked at random, costs less than this share of the guide's
/// chance and expected gain ("take Stone Master, else Sprinter"; past them, anything).
pub const SHOWN_TOL: f64 = 0.05;

/// The guide's chance of reaching G (`by_gain` false) or its expected gain (chance x gain at the end, `by_gain` true)
/// when only `order[..k]` is followed and a pick between two other types is either of them, 50/50: what "anything"
/// means on the card (director, 5 Dec; it was the worse of the two, which left most cards ending in "...").
pub fn random_rest(pool: &[&str], slots: usize, gains: &FxHashMap<Vec<u8>, f64>, g: f64, order: &[usize], k: usize, by_gain: bool) -> f64 {
    let n = pool.len();
    let once: Vec<bool> = pool.iter().map(|t| ONCE.contains(t)).collect();
    let mut rank = vec![usize::MAX; n];
    for (r, &i) in order[..k.min(order.len())].iter().enumerate() {
        rank[i] = r;
    }
    #[allow(clippy::too_many_arguments)]
    fn val(s: &mut Vec<u8>, left: usize, g: f64, gains: &FxHashMap<Vec<u8>, f64>, once: &[bool], rank: &[usize], by_gain: bool, memo: &mut FxHashMap<Vec<u8>, f64>) -> f64 {
        if left == 0 {
            return match gains.get(s.as_slice()) {
                Some(v) if *v >= g => if by_gain { *v } else { 1.0 },
                _ => 0.0,
            };
        }
        if let Some(v) = memo.get(s.as_slice()) {
            return *v;
        }
        let av: Vec<usize> = (0..s.len()).filter(|&i| !(once[i] && s[i] > 0)).collect();
        let kids: Vec<f64> = av
            .iter()
            .map(|&i| {
                s[i] += 1;
                let r = val(s, left - 1, g, gains, once, rank, by_gain, memo);
                s[i] -= 1;
                r
            })
            .collect();
        let m = av.len();
        let v = match m {
            0 => 0.0,
            1 => kids[0],
            _ => {
                let mut t = 0.0;
                for a in 0..m {
                    for b in a + 1..m {
                        let (ra, rb) = (rank[av[a]], rank[av[b]]);
                        t += if ra == usize::MAX && rb == usize::MAX { 0.5 * (kids[a] + kids[b]) } else if ra < rb { kids[a] } else { kids[b] };
                    }
                }
                t / ((m * (m - 1) / 2) as f64)
            }
        };
        memo.insert(s.clone(), v);
        v
    }
    let mut memo = FxHashMap::default();
    val(&mut vec![0u8; n], slots, g, gains, &once, &rank, by_gain, &mut memo)
}

/// How many of the guide's first types the card names: the fewest (at most SHOWN_MAX and at most `named`) whose rest,
/// picked at random, keeps the chance and the expected gain within SHOWN_TOL of following all of `order`; and
/// whether that many are enough. Not enough (the first SHOWN_MAX fail the check, e.g. four once-only types all needed):
/// the card names the first SHOWN_MAX and says the order goes on ("take A, B, C, ..."), the whole guide in its hover.
pub fn shown_types(pool: &[&str], slots: usize, gains: &FxHashMap<Vec<u8>, f64>, g: f64, order: &[usize], named: usize) -> (usize, bool) {
    let full = (random_rest(pool, slots, gains, g, order, order.len(), false), random_rest(pool, slots, gains, g, order, order.len(), true));
    let ok = |k: usize| {
        k >= named
            || (random_rest(pool, slots, gains, g, order, k, false) >= full.0 * (1.0 - SHOWN_TOL)
                && random_rest(pool, slots, gains, g, order, k, true) >= full.1 * (1.0 - SHOWN_TOL))
    };
    match (0..=named.min(SHOWN_MAX)).find(|&k| ok(k)) {
        Some(k) => (k, true),
        None => (named.min(SHOWN_MAX), false),
    }
}

/// The upgrades every outcome in `set` holds (the counts' minimum per type), and whether `set` is exactly the outcomes
/// (of `all`) holding them: then "until it has <need>" says the rule in full.
pub fn common_need(set: &[&Vec<u8>], all: &[Vec<u8>]) -> (Vec<u8>, bool) {
    let Some(first) = set.first() else { return (vec![], false) };
    let need: Vec<u8> = (0..first.len()).map(|i| set.iter().map(|o| o[i]).min().unwrap_or(0)).collect();
    if need.iter().all(|n| *n == 0) {
        return (need, false);
    }
    let holds = |o: &Vec<u8>| o.iter().zip(&need).all(|(a, b)| a >= b);
    let n_hold = all.iter().filter(|o| holds(o)).count();
    let exact = n_hold == set.len() && set.iter().all(|o| holds(o));
    (need, exact)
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
        // hand aim: every outcome's screen score, for the stopping rules (the check scores only the screen's best)
        let mut screened: Option<Vec<(Vec<u8>, f64, IndexMap<String, f64>)>> = None;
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
                screened = Some(all.iter().cloned().zip(quick).map(|(o, (v, r))| (o, v, r)).collect());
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
        let rerolled = rerolled_of(&c.ty);
        let pct_of = |gain: f64| if b0.v.abs() > 0.0 { 100.0 * gain / b0.v.abs() } else { 0.0 };
        // every outcome's gain over the town now: the check's; for hand aim the screen's (against the town now on the
        // screen's harvests) where the check did not score it
        let mut known: FxHashMap<Vec<u8>, (f64, IndexMap<String, f64>)> = FxHashMap::default();
        if let Some(sc) = &screened {
            let (sb, _) = Scorer::new(&f, &base, &launch).score_on(base.as_ref().clone(), SCREEN_RUNS);
            for (o, v, r) in sc {
                known.insert(o.clone(), (v - sb, r.clone()));
            }
        }
        for (o, v, r) in &scored {
            known.insert(o.clone(), (v - b0.v, r.clone()));
        }
        let gains: FxHashMap<Vec<u8>, f64> = known.iter().map(|(o, (g, _))| (o.clone(), *g)).collect();
        // the stopping rules: "re-roll until the upgrades gain at least G", one per outcome's gain (of those gaining at
        // least MIN_GAIN_PCT; at most MAX_RULES of them, spread over the gains, the biggest always in)
        let mut gs: Vec<f64> = gains.values().copied().filter(|g| pct_of(*g) >= MIN_GAIN_PCT).collect();
        gs.sort_by(|a, b| b.total_cmp(a));
        gs.dedup();
        // fewer rules when the picks are many: each rule's recursion follows every state of the picks with every pair
        // offered (3 picks from 13: all 200; 6 picks: about 40)
        let states = (1..=slots).fold(1.0f64, |a, k| a * (pl.len() + k - 1) as f64 / k as f64);
        let pairs = (pl.len() * pl.len().saturating_sub(1) / 2).max(1) as f64;
        let max_rules = ((RULES_WORK / (states * pairs)) as usize).clamp(GUIDED + 1, MAX_RULES);
        if gs.len() > max_rules {
            let step = gs.len() as f64 / max_rules as f64;
            gs = (0..max_rules).map(|i| gs[(i as f64 * step) as usize]).collect();
        }
        if gs.is_empty() {
            out.keep.push(c.ty.clone());
            continue;
        }
        struct Rule {
            g: f64,
            r: Reach,
            cost: f64,
            pay: f64,
            /// the pick guide (pool indices, priority order) and how many of it the card names
            order: Vec<usize>,
            named: usize,
        }
        let mut rules: Vec<Rule> = gs
            .iter()
            .map(|&g| {
                let r = reach(&pl, slots, &gains, g);
                let cost = expected_cost(slots, rerolled, r.p);
                let pay = if r.gain > 0.0 { cost / r.gain } else { f64::INFINITY };
                Rule { g, r, cost, pay, order: vec![], named: 0 }
            })
            .collect();
        // soonest payback first; then the bigger gain, then the higher threshold (a stable answer)
        let by_pay = |a: &Rule, b: &Rule| a.pay.total_cmp(&b.pay).then(b.r.gain.total_cmp(&a.r.gain)).then(b.g.total_cmp(&a.g));
        rules.sort_by(by_pay);
        // a pick guide for the GUIDED soonest by the best picking (an upper bound), the GUIDED soonest of those gaining
        // WORTH_PCT or more (the advice prefers them), and the biggest gain; their chance, gold and payback become the
        // guide's own, which the card shows, and only they are advised
        let top_g = gs[0];
        let worth_i: Vec<usize> = (0..rules.len()).filter(|i| pct_of(rules[*i].r.gain) >= WORTH_PCT).take(GUIDED).collect();
        let mut rules: Vec<Rule> = rules
            .into_iter()
            .enumerate()
            .filter(|(i, r)| *i < GUIDED || worth_i.contains(i) || r.g == top_g)
            .map(|(_, mut ru)| {
                let (order, r, named) = guide(&pl, slots, &gains, ru.g, rerolled);
                ru.cost = expected_cost(slots, rerolled, r.p);
                ru.pay = if r.gain > 0.0 { ru.cost / r.gain } else { f64::INFINITY };
                (ru.r, ru.order, ru.named) = (r, order, named);
                ru
            })
            .collect();
        rules.sort_by(by_pay);
        // the soonest to pay back of those worth advising (WORTH_PCT); only when none is, the soonest of the rest
        let first = rules.remove(pick_target(&rules.iter().map(|r| pct_of(r.r.gain)).collect::<Vec<_>>()));
        rules.insert(0, first);
        let all_outs = if n_all <= OUTCOMES_LISTED { outcomes(&pl, slots) } else { known.keys().cloned().collect() };
        let row_of = |ru: &Rule| -> RerollChoice {
            let (shown, shown_enough) = shown_types(&pl, slots, &gains, ru.g, &ru.order, ru.named);
            let mut set: Vec<(&Vec<u8>, f64)> = known.iter().filter(|(_, (g, _))| *g >= ru.g).map(|(o, (g, _))| (o, *g)).collect();
            set.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(b.0)));
            let set: Vec<&Vec<u8>> = set.into_iter().map(|(o, _)| o).collect();
            let (need, need_exact) = common_need(&set, &all_outs);
            RerollChoice {
                set: if set.len() <= SET_LISTED { set.iter().map(|o| as_map(&pl, o)).collect() } else { vec![] },
                guide: ru.order[..ru.named].iter().map(|i| pl[*i].to_string()).collect(),
                shown,
                shown_enough,
                best: as_map(&pl, &ru.r.likely),
                need: as_map(&pl, &need),
                need_exact,
                outcomes: set.len(),
                min_gain_pct: pct_of(ru.g),
                gain_h: ru.r.gain,
                gain_pct: pct_of(ru.r.gain),
                chance: ru.r.p,
                exp_rerolls: if ru.r.p > 0.0 { 1.0 / ru.r.p } else { f64::INFINITY },
                exp_cost: ru.cost,
                payback_h: ru.pay,
            }
        };
        let pick = row_of(&rules[0]);
        let likely_rates = known.get(&rules[0].r.likely).map(|k| k.1.clone()).unwrap_or_default();
        let rates_delta: IndexMap<String, f64> =
            likely_rates.iter().map(|(k, v)| (k.clone(), v - b0.rates.get(k).copied().unwrap_or(0.0))).collect();
        // the biggest gain (the highest threshold: its outcome exactly), when it is another rule
        let top_i = (0..rules.len()).max_by(|a, b| rules[*a].g.total_cmp(&rules[*b].g).then(b.cmp(a))).unwrap_or(0);
        let top = if top_i != 0 { Some(row_of(&rules[top_i])) } else { None };
        let alts = (1..rules.len())
            .filter(|i| *i != top_i)
            .take(2)
            .map(|i| (as_map(&pl, &rules[i].r.likely), pct_of(rules[i].r.gain), rules[i].r.p))
            .collect();
        out.rows.push(RerollRow {
            char: c.ty.clone(),
            name,
            slots,
            now: c.harvest_upgrades.clone(),
            best: pick.best.clone(),
            value: b0.v + pick.gain_h,
            gain_h: pick.gain_h,
            gain_pct: pick.gain_pct,
            rates_delta,
            cost: GOLD_PER * (slots as f64 + rerolled),
            chance: pick.chance,
            exp_rerolls: pick.exp_rerolls,
            exp_cost: pick.exp_cost,
            payback_h: pick.payback_h,
            worth: pick.gain_pct >= WORTH_PCT,
            need: pick.need,
            need_exact: pick.need_exact,
            outcomes: pick.outcomes,
            min_gain_pct: pick.min_gain_pct,
            guide: pick.guide,
            shown: pick.shown,
            shown_enough: pick.shown_enough,
            set: pick.set,
            tried,
            alts,
            top,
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

    /// His pool (5 Dec save: 13 types) and the Juggler's 3 picks, Gold Digger worth 200/h a level and nothing else
    /// valued (his card: Gold Digger x3 +599/h).
    fn juggler() -> (Vec<&'static str>, FxHashMap<Vec<u8>, f64>, usize) {
        let pool = vec![
            "kFasterWheat", "kFasterWood", "kFasterStone", "kWheatRange", "kPierceWood", "kPierceStone", "kExtraHarvestLength",
            "kHarvestSpeed", "kWheatTime", "kWoodTime", "kStoneTime", "kMoreBuildPts", "kExtraGoldMined",
        ];
        let gd = pool.iter().position(|t| *t == "kExtraGoldMined").unwrap();
        let gains = outcomes(&pool, 3).into_iter().map(|o| (o.clone(), [0.0, 200.0, 400.0, 599.0][o[gd] as usize])).collect();
        (pool, gains, gd)
    }

    #[test]
    fn juggler_exact_target_is_275_tries() {
        // the old target (Gold Digger x3 exactly): 2 of 13 offered each pick, (2/13)^3 = 1/274.6; 7.6 M gold at 300 g a try
        // rising 100 a try; 12,692 h at +599/h, as his card showed
        let (pool, gains, gd) = juggler();
        assert_eq!(outcomes(&pool, 3).len(), 390);
        let r = reach(&pool, 3, &gains, 599.0);
        assert!((r.p - (2.0f64 / 13.0).powi(3)).abs() < 1e-12, "{}", r.p);
        assert!((r.p - chance(&pool, &r.likely)).abs() < 1e-12);
        assert_eq!(r.likely[gd], 3);
        assert!((r.gain - 599.0).abs() < 1e-9);
        let cost = expected_cost(3, 0.0, r.p);
        assert!((cost - 7_596_814.0).abs() < 1.0, "{cost}");
        assert!((cost / 599.0 - 12_682.5).abs() < 15.0, "{}", cost / 599.0);
    }

    #[test]
    fn juggler_until_it_has_gold_digger() {
        // "until it has Gold Digger": better than taking it when offered and anything else otherwise (1 - (11/13)^3 =
        // 0.394), because a once-only type taken drops out of the next picks' offers, so Gold Digger comes up more often:
        // 0.4131 (an independent recursion in Python over the same rules, 5 Dec); about 1,050 g, pays back in about 5 h
        let (pool, gains, gd) = juggler();
        let r = reach(&pool, 3, &gains, 200.0);
        let q = 2.0 / 13.0;
        assert!((r.p - 0.4130905404439562).abs() < 1e-12, "{}", r.p);
        assert!(r.p > 1.0 - (1.0f64 - q).powi(3));
        assert!((r.gain - 96.7890988337465 / 0.4130905404439562).abs() < 1e-9, "{}", r.gain);
        let cost = expected_cost(3, 0.0, r.p);
        assert!(cost > 900.0 && cost < 1_200.0, "{cost}");
        assert!(cost / r.gain < 6.0);
        // at least two (same recursion): 0.0672
        let r2 = reach(&pool, 3, &gains, 400.0);
        assert!((r2.p - 0.06723183128508567).abs() < 1e-12, "{}", r2.p);
        // the words: every outcome reaching 200 holds one Gold Digger, and every outcome holding one reaches 200
        let all = outcomes(&pool, 3);
        let set: Vec<&Vec<u8>> = all.iter().filter(|o| gains[*o] >= 200.0).collect();
        let (need, exact) = common_need(&set, &all);
        assert_eq!(need[gd], 1);
        assert_eq!(need.iter().map(|n| *n as usize).sum::<usize>(), 1);
        assert!(exact);
        let set3: Vec<&Vec<u8>> = all.iter().filter(|o| gains[*o] >= 599.0).collect();
        assert_eq!(set3.len(), 1);
        assert!(common_need(&set3, &all).1);
        // a set that is not "holds X": no common upgrade
        let set_mixed: Vec<&Vec<u8>> = all.iter().filter(|o| o[gd] >= 1 || o[0] >= 3).collect();
        assert!(common_need(&set_mixed, &all).0.iter().all(|n| *n == 0));
    }

    #[test]
    fn juggler_guide_says_take_gold_digger() {
        // "until it has Gold Digger": take Gold Digger, else a once-only type (5 of them, in any order), which reaches the
        // rule as often as the best picking; for x3, Gold Digger alone, (2/13)^3
        let (pool, gains, gd) = juggler();
        let (order, r, named) = guide(&pool, 3, &gains, 200.0, 0.0);
        assert_eq!((order[0], named), (gd, 6));
        assert!(order[1..6].iter().all(|i| ONCE.contains(&pool[*i])), "{:?}", order);
        assert!((r.p - 0.4130905404439562).abs() < 1e-12, "{}", r.p);
        let (order, r, named) = guide(&pool, 3, &gains, 599.0, 0.0);
        assert_eq!((order[0], named), (gd, 1));
        assert!((r.p - (2.0f64 / 13.0).powi(3)).abs() < 1e-12, "{}", r.p);
        // a rule wanting two types: Gold Digger and Sprinter each once (Sprinter worth less alone): both named, Gold
        // Digger first, and the guide's chance never above the best picking's
        let hs = pool.iter().position(|t| *t == "kHarvestSpeed").unwrap();
        let gains2: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 3)
            .into_iter()
            .map(|o| {
                let v = if o[gd] >= 1 && o[hs] >= 1 { 500.0 } else if o[gd] >= 1 { 200.0 } else if o[hs] >= 1 { 50.0 } else { 0.0 };
                (o, v)
            })
            .collect();
        let (order, r, named) = guide(&pool, 3, &gains2, 500.0, 0.0);
        let mut first2 = order[..2].to_vec();
        first2.sort();
        let mut want = vec![gd, hs];
        want.sort();
        assert_eq!(first2, want);
        assert!(named >= 2);
        assert!(r.p <= reach(&pool, 3, &gains2, 500.0).p + 1e-12);
        assert!(r.p > 0.05, "{}", r.p);
    }

    #[test]
    fn card_names_only_the_types_that_carry_the_value() {
        // "until it has Gold Digger": the guide names Gold Digger and 5 once-only types (0.4131); taking Gold Digger and
        // anything else, either of two others at random, reaches 0.4056 (within 5 %; an independent Python recursion,
        // 5 Dec, which gives 0.3983 for the worse of the two, the rule before): the card says "take Gold Digger"
        let (pool, gains, gd) = juggler();
        let (order, r, named) = guide(&pool, 3, &gains, 200.0, 0.0);
        assert_eq!(named, 6);
        let full = random_rest(&pool, 3, &gains, 200.0, &order, order.len(), false);
        assert!((full - r.p).abs() < 1e-12, "{full} {}", r.p);
        let one = random_rest(&pool, 3, &gains, 200.0, &order, 1, false);
        assert!((one - 0.4056150470721475).abs() < 1e-12, "{one}");
        assert_eq!(shown_types(&pool, 3, &gains, 200.0, &order, named), (1, true));
        // naming nothing loses about half the chance (every pick at random: 0.2203, the same Python recursion)
        let none = random_rest(&pool, 3, &gains, 200.0, &order, 0, false);
        assert!((none - 0.2203075934584809).abs() < 1e-12, "{none}");
        assert!(none < r.p * (1.0 - SHOWN_TOL));
        // two types both needed: both named, never more than SHOWN_MAX
        let hs = pool.iter().position(|t| *t == "kHarvestSpeed").unwrap();
        let gains2: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 3)
            .into_iter()
            .map(|o| (o.clone(), if o[gd] >= 1 && o[hs] >= 1 { 500.0 } else { 0.0 }))
            .collect();
        let (order, _, named) = guide(&pool, 3, &gains2, 500.0, 0.0);
        let (k, enough) = shown_types(&pool, 3, &gains2, 500.0, &order, named);
        assert!(k >= 2 && k <= SHOWN_MAX && enough, "{k}");
        // a guide whose picks all lead to the same value names nothing
        let flat: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 3).into_iter().map(|o| (o, 100.0)).collect();
        let (order, _, named) = guide(&pool, 3, &flat, 100.0, 0.0);
        assert_eq!(shown_types(&pool, 3, &flat, 100.0, &order, named), (0, true));
        // Codex's case (PR #300): four picks needing four once-only types at once; with three named the fourth is taken only
        // when a random pick between two others lands on it, far under the guide's chance, so three names are not enough
        // and the card says the order goes on
        let need: Vec<usize> = ["kPierceWood", "kPierceStone", "kWheatTime", "kWoodTime"].iter().map(|t| pool.iter().position(|p| p == t).unwrap()).collect();
        let gains4: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 4)
            .into_iter()
            .map(|o| (o.clone(), if need.iter().all(|i| o[*i] == 1) { 900.0 } else { 0.0 }))
            .collect();
        let (order, r, named) = guide(&pool, 4, &gains4, 900.0, 0.0);
        assert!(r.p > 0.0 && named >= 4, "{} {named}", r.p);
        let three = random_rest(&pool, 4, &gains4, 900.0, &order, 3, false);
        assert!(three > 0.0 && three < r.p * (1.0 - SHOWN_TOL), "{three} {}", r.p);
        assert_eq!(shown_types(&pool, 4, &gains4, 900.0, &order, named), (SHOWN_MAX, false));
    }

    #[test]
    fn unnamed_types_cannot_change_the_chance() {
        // Codex's case (PR #296): five stacking types, two picks, the rule reached only by {0,0}, {1,4} and {2,3}. With
        // order [0,2,3,1,4], reversing the rest keeps the chance (0.28), but [0,2,1,3,4] gives 0.22: so the rest is not
        // interchangeable and the guide must name more than type 0
        let pool = ["kFasterWheat", "kFasterWood", "kFasterStone", "kWheatRange", "kHarvestSpeed"];
        let mk = |v: [u8; 5]| v.to_vec();
        let gains: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 2)
            .into_iter()
            .map(|o| {
                let hit = o == mk([2, 0, 0, 0, 0]) || o == mk([0, 1, 0, 0, 1]) || o == mk([0, 0, 1, 1, 0]);
                (o, if hit { 10.0 } else { 0.0 })
            })
            .collect();
        let a = follow(&pool, 2, &gains, 10.0, &[0, 2, 3, 1, 4]).p;
        let b = follow(&pool, 2, &gains, 10.0, &[0, 2, 1, 3, 4]).p;
        assert!((a - 0.28).abs() < 1e-12 && (b - 0.22).abs() < 1e-12, "{a} {b}");
        let k = named_types(&pool, 2, &gains, 10.0, &[0, 2, 3, 1, 4]);
        assert!(k >= 3, "{k}");
        // and every order of what it leaves unnamed gives the same chance
        let rest: Vec<usize> = [0usize, 2, 3, 1, 4][k..].to_vec();
        if rest.len() >= 2 {
            let mut o = vec![0usize, 2, 3, 1, 4];
            o[k..].reverse();
            assert!((follow(&pool, 2, &gains, 10.0, &o).p - a).abs() < 1e-12);
        }
        // the Juggler's "has Gold Digger": Gold Digger and the five once-only types named, the stacking rest interchangeable
        let (pool, gains, gd) = juggler();
        let (order, _, named) = guide(&pool, 3, &gains, 200.0, 0.0);
        assert_eq!((order[0], named), (gd, 6));
    }

    #[test]
    fn guide_stays_quick_with_many_picks() {
        // 6 picks from his pool (more levels than any of his characters has today): every outcome valued, the guide
        // still found within the work budget (well under a second here)
        let (pool, _, gd) = juggler();
        let gains: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 6).into_iter().map(|o| (o.clone(), 100.0 * o[gd] as f64 + o[0] as f64)).collect();
        let t = std::time::Instant::now();
        let (order, r, _) = guide(&pool, 6, &gains, 200.0, 0.0);
        let ms = t.elapsed().as_millis();
        assert_eq!(order[0], gd);
        assert!(r.p > 0.0);
        assert!(ms < 5_000, "{ms} ms");
        eprintln!("guide, 6 picks: {ms} ms");
    }

    #[test]
    fn reach_matches_chance_for_one_outcome() {
        // a rule only one outcome reaches is the old exact target, picking for it: the same chance, once-only types too
        let pool = ["kPierceWood", "kFasterWood", "kFasterStone", "kHarvestSpeed"];
        for t in outcomes(&pool, 2) {
            let gains: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 2).into_iter().map(|o| (o.clone(), if o == t { 5.0 } else { 1.0 })).collect();
            let r = reach(&pool, 2, &gains, 5.0);
            assert!((r.p - chance(&pool, &t)).abs() < 1e-12, "{:?}: {} vs {}", t, r.p, chance(&pool, &t));
            assert_eq!(r.likely, t);
        }
        // and a rule every outcome reaches is certain
        let gains: FxHashMap<Vec<u8>, f64> = outcomes(&pool, 2).into_iter().map(|o| (o, 1.0)).collect();
        assert!((reach(&pool, 2, &gains, 1.0).p - 1.0).abs() < 1e-12);
    }

    #[test]
    fn expected_cost_sums_rising_costs() {
        // certain: one re-roll at 100 x slots
        assert!((expected_cost(2, 0.0, 1.0) - 200.0).abs() < 1e-9);
        // p = 1/2, 2 slots: sum (1/2)^k x 100 (2 + k) = 100 (4 + 2) = 600
        assert!((expected_cost(2, 0.0, 0.5) - 600.0).abs() < 1e-9);
    }
}
