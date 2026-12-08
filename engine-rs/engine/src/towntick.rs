//! The town's idle tick (harvest_sim.idle_plan / project_stock, ported and carried into the harvest).
//!
//! `WorldTimeMgr.Update` adds max(TimeMgr._gameDeltaTime, Time.deltaTime) to a float every frame and, each whole second
//! in the town scene, calls `AddWorldSeconds(n)`: WorldTime += n and `BuildingInst.AddTaskSecs(n)` on every building in
//! the save's order. WorldTimeMgr runs before TimeMgr.MyUpdate, so `_gameDeltaTime` is still the previous frame's: the
//! clock gains max(dt[i-1], dt[i]) per frame and runs ~8 % fast at 240 fps with 9 % doubled frames (3 Dec, five memory
//! traces: every regrowth and Farm take in their K lines falls on such a tick). It has no harvest-state gate: during a
//! harvest resource tiles regrow (a drained tile turns solid again) and Farms, Lumberyards, Stone Mines and houses
//! whose resident has the ability take from the tiles in their range, and the harvest's tally counts those takes.
//!
//! A tile below its capacity runs its timer and gains 1 unit at its target (timer back to 0); a full tile's timer
//! stands still. A harvester's timer runs; at its target it takes min(units, held) from every tile of its resource in
//! range that holds at least 1.
//!
//! Offline time (the reload's idle credit, BuildingMgr.OnSaveLoaded) is not one tick a second: for a gap of `gap` seconds
//! since the save (at most a day) the load makes up to 125 calls `WorldTimeMgr.AddWorldSeconds(step, isIdle, idleScale)`
//! of step = max(1, gap / 125) seconds (idle_calls). In each call a resource tile gets AddTaskSecs(step) and every other
//! building AddTaskSecs(RoundToInt(step x idleScale)), none without a Worker's Guild (idle_scale). AddTaskSecs(n) adds n
//! to the timer and, once it reaches the target, does one thing (a tile +1 unit, a harvester one visit) and sets the
//! timer to 0: the overshoot is lost. So 81 minutes closed give a tile at most 125 units of regrowth and one per call,
//! and with a Worker's Guild the harvesters work through it (5 Dec 23:52, n-20261205-2352: 4,998 s closed, 125 calls of
//! 39 s, harvesters 27 s each at the level-3 Guild's 0.7; the forecast that had them stand still and every tile regrow a
//! unit a second missed the stock at the launch on 126 tiles).
//!
//! From 7,500 s with a Guild the load makes none of those calls: it runs its own idle-harvest pass instead ("Calculating
//! idle harvests", idle_harvest_pass), which regrows every tile by gap / its target at once, lets every harvester take
//! its cycles in one go, clamps the tiles to their capacity and adds the whole gap to WorldTime (7 Dec 12:56,
//! n-20261207-1256: 43,997 s closed; the 125 calls the forecast made instead missed gold, wheat and wood by up to 21 %).

use crate::economy::{build_model, needs_bp, EconOptsPartial};
use crate::gamedata::GameData;
use crate::geometry::{in_range, Bld};
use crate::py::py_round;
use crate::score::sources;
use crate::economy::SrcKind;
use crate::town::Town;
use std::collections::BTreeMap;

/// A resource tile's regrowth, now ([0]) and once its upgrade in progress completes ([1]). `tgt` has the boosters in
/// range at their level now (BuildingInst.GetTaskTgtSecs = RoundToInt(base / (1 + speed))); `base` is without them and
/// `boost` lists each booster (layout index) with its bonus on this tile now and once its own upgrade completes, so a
/// booster upgraded mid-harvest changes the target from then on. `scaffold`: a scaffold has no active task
/// (BuildingInst.HasActiveTask is false for CurState kScaffold): it neither regrows nor is taken from until built.
#[derive(Clone, Debug)]
pub struct TickTile {
    pub i: usize,
    pub res: i32,
    pub tgt: [i32; 2],
    pub cap: [i32; 2],
    pub base: [i32; 2],
    pub boost: Vec<(usize, [f64; 2])>,
    pub scaffold: bool,
}

impl TickTile {
    /// The timer target now: its own level (`own1`: its upgrade completed) and each booster's (`lvl1`).
    #[inline]
    fn target(&self, own1: bool, lvl1: &dyn Fn(usize) -> bool) -> i32 {
        let s = own1 as usize;
        if self.boost.is_empty() || !self.boost.iter().any(|&(b, _)| lvl1(b)) {
            return self.tgt[s];
        }
        let bonus = self.boost.iter().map(|&(b, v)| v[lvl1(b) as usize]).fold(0.0f64, f64::max);
        if bonus > 0.0 {
            (py_round(self.base[s] as f64 / (1.0 + bonus)) as i32).max(1)
        } else {
            self.base[s]
        }
    }
}

/// A harvester: units per visit and its visit timer, now ([0]) and once its upgrade completes ([1]); 0 units: none.
/// `scaffold`: its timer stands still until it is built (BuildingInst.HasActiveTask).
#[derive(Clone, Debug)]
pub struct TickHarv {
    pub i: usize,
    pub res: i32,
    pub units: [i32; 2],
    pub tgt: [i32; 2],
    pub reach: [Vec<usize>; 2],
    pub scaffold: bool,
    /// Its UpgradeLvl now: the long offline pass takes (UpgradeLvl + 1) units per cycle (idle_harvest_pass).
    pub lvl: i32,
    /// A house (its resident's ability): BuildingInst.HasActiveTask holds it only while its store has room
    /// (GetRemainingCapacityForResource > 0, HOUSE_STORE). Its takes go into that store, which the town empties at once
    /// (scene 2) but which fills up through a reload's offline credit (the main menu): then it stops, timer and all.
    pub house: bool,
}

/// A house's store (BuildingUtl.GetResourceCapacity of the resource houses: 100 at every level, data/buildings.json).
pub const HOUSE_STORE: i32 = 100;

/// A staffed Gatherer's Hut (kIdleLauncher). In the town its timer runs with every world second (BuildingInst.AddTaskSecs,
/// as a harvester's) and at its target it goes back to 0 and the hut sends its worker out (TickEv::Fire: BaseMgr.
/// LaunchIdleLauncher; harvest.rs flies it, Pack.huts), also in the middle of a harvest (8 Dec, n-20261208-0457: the
/// hut fired 26 s into the harvest and its worker bounced 112 times before the clock ran out). Outside the town scene
/// (a reload's offline credit) AddTaskSecs replays its last run instead: at its target, every
/// building in its LauncherHitBuildings (the save's launcher_hit_buildings, in order) that holds anything is harvested
/// once by its worker (BuildingInst.Harvest(worker, isDirect): the worker's take per hit), into the hut's store while it
/// has room (HOUSE_STORE: with none its task is not active). Not modelled: the replay's cut when the walk between the
/// hits (over BuildingMgr's speed) passes the hut's harvest length; a run that fitted in the game fits again.
/// (n-20261205-2352: Granite Slab #206, hit 4 times in the hut's last run, held 0 at the launch.)
#[derive(Clone, Debug)]
pub struct TickHut {
    pub i: usize,
    pub tgt: i32,
    /// (layout index, units per hit) of each hit on a resource tile, in the run's order (empty: no last run to replay)
    pub hits: Vec<(usize, i32)>,
}

/// Per layout index: 1 a tile (index into tiles), 2 a harvester (index into harv); the tick runs in index order.
#[derive(Clone, Debug, Default)]
pub struct IdlePlan {
    pub n: usize,
    pub tiles: Vec<TickTile>,
    pub harv: Vec<TickHarv>,
    pub order: Vec<(u8, usize)>,
    /// Per layout index: the resource of the tile there, -1 when none.
    pub res: Vec<i32>,
    /// The offline credit's scale for every building but the tiles (idle_scale): 0 without a built Worker's Guild.
    pub idle_scale: f32,
    /// Staffed Gatherer's Huts with a last run to replay offline (order kind 3).
    pub huts: Vec<TickHut>,
}

/// The Worker's Guild's (kIdleManagement) InfoStatBonusAmt by UpgradeLvl, the save's level (data/buildings.json): "Resources
/// are gathered {bonus}% slower" offline.
pub const IDLE_BONUS: [i32; 10] = [50, 40, 30, 20, 10, 0, -10, -20, -30, -40];

/// BuildingMgr.OnSaveLoaded's idleScale: (100 - GetStatBonusAmt) x 0.01f of a Worker's Guild that is not a scaffold
/// (CurState != kScaffold), in f32 as the game computes it; 0 without one (the last one in the save's order wins).
pub fn idle_scale(l: &[Bld], built: &[bool]) -> f32 {
    let mut scale = 0.0f32;
    for (i, b) in l.iter().enumerate() {
        if built[i] && b.ty == "kIdleManagement" && b.state != "kScaffold" {
            let lvl = (b.lvl.max(0) as usize).min(IDLE_BONUS.len() - 1);
            scale = (100 - IDLE_BONUS[lvl]) as f32 * 0.01f32;
        }
    }
    scale
}

/// The AddWorldSeconds amounts BuildingMgr.OnSaveLoaded passes for `offline` credited seconds: step = max(1, offline / 125),
/// at most 125 calls, the last one what is left (the game's loop over its gap, which credits step x 125 when the gap is
/// longer than 125 s: helper/harvest.py idle_credit).
pub fn idle_calls(offline: i64) -> Vec<i64> {
    let mut out = Vec::new();
    let offline = offline.min(86400);   // the load credits at most a day (helper/harvest.py IDLE_CAP)
    let step = (offline / 125).max(1);
    let mut left = offline;
    while left > 0 && out.len() < 125 {
        let a = step.min(left);
        out.push(a);
        left -= a;
    }
    out
}

/// Whether a load can credit exactly `offline` seconds (helper/harvest.py idle_credit): a gap under 125 s is credited
/// whole, a longer one in 125 calls of gap / 125 s, so only whole multiples of 125 (at most a day).
pub fn creditable(offline: i64) -> bool {
    (0..125).contains(&offline) || (offline > 0 && offline % 125 == 0 && offline <= 86400)
}

/// The gap from which BuildingMgr.OnSaveLoaded runs its idle-harvest pass (idle_harvest_pass) instead of the 125
/// AddWorldSeconds calls, when a Worker's Guild gives an idle scale above 0 (`cmp r8d, 1D4Ch; jl`).
pub const IDLE_LONG: i64 = 7500;

/// creditable for a town with (`guild`: idle_scale > 0) or without a Worker's Guild: with one, a gap from IDLE_LONG is
/// credited whole (the idle-harvest pass adds the gap itself to WorldTime), so every second of it can be the credit.
pub fn creditable_in(offline: i64, guild: bool) -> bool {
    creditable(offline) || (guild && (IDLE_LONG..=86400).contains(&offline))
}

/// Mathf.RoundToInt of an f32 (Math.Round: halves to even).
fn round_to_int(x: f32) -> i32 {
    (x as f64).round_ties_even() as i32
}

impl IdlePlan {
    #[inline]
    pub fn res_at(&self, j: usize) -> i32 {
        self.res[j]
    }
}

/// The ticking state: per layout index units held, a tile's timer, a harvester's timer.
#[derive(Clone, Debug, Default)]
pub struct TownTimers {
    pub held: Vec<i32>,
    pub timer: Vec<i32>,
}

fn i32_of(v: Option<f64>) -> i32 {
    v.filter(|x| x.is_finite()).map(|x| x.trunc() as i32).unwrap_or(0)
}

/// The layout once every upgrade or scaffold in progress has completed (what a mid-harvest completion turns it into).
fn completed(l: &[Bld]) -> Vec<Bld> {
    l.iter()
        .map(|b| {
            let mut c = b.clone();
            if needs_bp(&b.state) {
                if b.state != "kScaffold" {
                    c.lvl += 1;
                }
                c.state = "kNormal".into();
            }
            c
        })
        .collect()
}

/// harvest_sim.idle_plan for layout `l` (built: `stage`, default every building not planned), with the level after
/// each upgrade in progress as the second set of parameters.
pub fn idle_plan(gd: &GameData, l: &[Bld], town: &Town, stage: Option<&[bool]>, staff: &BTreeMap<i64, String>) -> IdlePlan {
    let n = l.len();
    let built: Vec<bool> = match stage {
        Some(s) => s.to_vec(),
        None => l.iter().map(|b| !b.planned).collect(),
    };
    let l1 = completed(l);
    let src = sources(gd, l);
    let opts = EconOptsPartial::default();
    let m = [
        build_model(gd, l, town, &opts, staff, src.iter().map(|x| (x.i, x.kind)).collect()),
        build_model(gd, &l1, town, &opts, staff, src.iter().map(|x| (x.i, x.kind)).collect()),
    ];
    let mut tile_of: Vec<Option<usize>> = vec![None; n];
    let mut tiles: Vec<TickTile> = Vec::new();
    for i in 0..n {
        if !built[i] {
            continue;
        }
        if let Some((res, tts0, cap)) = m[0].b[i].tile {
            let (t1, c1) = m[1].b[i].tile.map(|(_, a, b)| (a, b)).unwrap_or((tts0, cap));
            tile_of[i] = Some(tiles.len());
            let base = [i32_of(tts0), i32_of(t1)];
            tiles.push(TickTile { i, res, tgt: base, cap: [i32_of(cap), i32_of(c1)], base, boost: Vec::new(), scaffold: l[i].state == "kScaffold" });
        }
    }
    let mut harv: Vec<TickHarv> = Vec::new();
    // per tile: each booster in range, its bonus now and once its own upgrade (or scaffold) completes
    let mut boost: BTreeMap<usize, Vec<(usize, [f64; 2])>> = BTreeMap::new();
    for s in &src {
        let i = s.i;
        if !built[i] {
            continue;
        }
        let reach = |lv: &[Bld]| -> Vec<usize> {
            (0..n).filter(|&j| crate::bits::bit(&s.cand, j) && built[j] && in_range(gd, &lv[i], &lv[j]) && tile_of[j].is_some()).collect()
        };
        match s.kind {
            SrcKind::Ws | SrcKind::House => {
                let lv = |k: usize| -> (i32, i32, i32) {
                    match m[k].b[i].harv {
                        Some((res, units, secs, w)) if w >= 1.0 && secs.map(|x| x != 0.0).unwrap_or(false) => {
                            (res, units as i32, i32_of(secs))
                        }
                        _ => (-1, 0, 0),
                    }
                };
                let (a, b) = (lv(0), lv(1));
                if a.1 > 0 || b.1 > 0 {
                    let res = if a.1 > 0 { a.0 } else { b.0 };
                    harv.push(TickHarv { i, res, units: [a.1, b.1], tgt: [a.2, b.2], reach: [reach(l), reach(&l1)], scaffold: l[i].state == "kScaffold",
                                         lvl: l[i].lvl as i32,
                                         house: matches!(s.kind, SrcKind::House) });
                }
            }
            SrcKind::Regrow => {
                // a scaffold's boost starts once built; [k]: the bonus on tile j at level k (0 when out of reach)
                let on = |k: usize| -> Option<(i32, f64)> {
                    match m[k].b[i].boost {
                        Some((res, bonus, w)) if w >= 1.0 && bonus > 0.0 && (k == 1 || l[i].state != "kScaffold") => Some((res, bonus)),
                        _ => None,
                    }
                };
                let r = [reach(l), reach(&l1)];
                let mut per: BTreeMap<usize, [f64; 2]> = BTreeMap::new();
                for k in 0..2 {
                    if let Some((res, bonus)) = on(k) {
                        for &j in &r[k] {
                            if tiles[tile_of[j].unwrap()].res == res {
                                per.entry(j).or_insert([0.0, 0.0])[k] = bonus;
                            }
                        }
                    }
                }
                for (j, v) in per {
                    boost.entry(j).or_default().push((i, v));
                }
            }
            _ => {}
        }
    }
    for (j, list) in boost {
        let t = &mut tiles[tile_of[j].unwrap()];
        // now: every booster at its current level (as harvest_sim.idle_plan)
        let bonus = list.iter().map(|&(_, v)| v[0]).fold(0.0f64, f64::max);
        if bonus > 0.0 {
            for k in 0..2 {
                t.tgt[k] = (py_round(t.base[k] as f64 / (1.0 + bonus)) as i32).max(1);
            }
        }
        t.boost = list;
    }
    let huts = huts_of(gd, l, town, &built, &tile_of, &tiles);
    let mut order: Vec<(u8, usize)> = Vec::new();
    let harv_of: BTreeMap<usize, usize> = harv.iter().enumerate().map(|(q, h)| (h.i, q)).collect();
    let hut_of: BTreeMap<usize, usize> = huts.iter().enumerate().map(|(q, h)| (h.i, q)).collect();
    for i in 0..n {
        if let Some(q) = tile_of[i] {
            order.push((1, q));
        }
        if let Some(&q) = harv_of.get(&i) {
            order.push((2, q));
        }
        if let Some(&q) = hut_of.get(&i) {
            order.push((3, q));
        }
    }
    let mut res = vec![-1; n];
    for t in &tiles {
        res[t.i] = t.res;
    }
    let idle_scale = idle_scale(l, &built);
    IdlePlan { n, tiles, harv, order, res, idle_scale, huts }
}

/// The staffed, built Gatherer's Huts (TickHut), each with the last run its save holds.
fn huts_of(gd: &GameData, l: &[Bld], town: &Town, built: &[bool], tile_of: &[Option<usize>], tiles: &[TickTile]) -> Vec<TickHut> {
    let idx: BTreeMap<i64, usize> = l.iter().enumerate().map(|(i, b)| (b.id, i)).collect();
    let mut out = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if !built[i] || b.ty != "kIdleLauncher" || b.state == "kScaffold" {
            continue;
        }
        let Some(tb) = town.buildings.iter().find(|x| x.id == b.id) else { continue };
        let Some(ch) = tb.worker_char.as_str().filter(|c| !c.is_empty()) else { continue };
        let raw = town.raw.get("buildings").and_then(|v| v.as_array()).and_then(|a| a.iter().find(|x| x.get("id").and_then(|v| v.as_i64()) == Some(b.id)));
        let ids: Vec<i64> = raw.and_then(|x| x.get("launcher_hit_buildings")).and_then(|v| v.as_array())
            .map(|a| a.iter().filter_map(|v| v.as_i64()).collect()).unwrap_or_default();
        let upg = crate::gatherer::worker_of(town, ch).upg;
        let hits: Vec<(usize, i32)> = ids.iter().filter_map(|id| idx.get(id).copied())
            .filter_map(|j| tile_of[j].map(|q| (j, crate::harvest::hit_take(&upg, tiles[q].res)))).collect();
        out.push(TickHut { i, tgt: crate::gatherer::hut_timing(gd, b.lvl).0 as i32, hits });
    }
    out
}

impl TownTimers {
    /// The save's stock (at most the capacity; full when the save has none) and timers (CurTaskSecs).
    pub fn from_save(plan: &IdlePlan, l: &[Bld], town: &Town) -> TownTimers {
        let by_id: BTreeMap<i64, &crate::town::TownBuilding> = town.buildings.iter().map(|b| (b.id, b)).collect();
        let mut st = TownTimers { held: vec![0; plan.n], timer: vec![0; plan.n] };
        for t in &plan.tiles {
            let sb = by_id.get(&l[t.i].id);
            let cap = t.cap[0];
            let h = sb
                .and_then(|b| b.held_resources.as_ref())
                .and_then(|h| h.get(crate::harvest::rname(t.res)).copied())
                .map(|v| v as i32)
                .unwrap_or(cap);
            st.held[t.i] = h.min(cap);
            st.timer[t.i] = sb.and_then(|b| b.cur_task_secs).map(|v| v as i32).unwrap_or(0);
        }
        for h in &plan.harv {
            st.timer[h.i] = by_id.get(&l[h.i].id).and_then(|b| b.cur_task_secs).map(|v| v as i32).unwrap_or(0);
        }
        for u in &plan.huts {
            st.timer[u.i] = by_id.get(&l[u.i].id).and_then(|b| b.cur_task_secs).map(|v| v as i32).unwrap_or(0);
        }
        st
    }
}

/// A change one tick made: harvester `h` took `units` from tile `tile`, which holds `left` now; tile `tile` regrew to `now`;
/// the Gatherer's Hut at layout index `hut` reached its target in the town and sends its worker out.
#[derive(Clone, Copy, Debug)]
pub enum TickEv {
    Take { h: usize, tile: usize, units: i32, left: i32 },
    Regrow { tile: usize, now: i32 },
    Fire { hut: usize },
}

/// One AddTaskSecs(1) over the town, in index order, on `held` and `timer` (per layout index). `lvl1(i)`: building i's
/// upgrade has completed (its second set of parameters applies). `town`: false: the tiles alone (harvesters stand still).
pub fn tick(plan: &IdlePlan, held: &mut [i32], timer: &mut [i32], town: bool, lvl1: &dyn Fn(usize) -> bool, ev: &mut dyn FnMut(TickEv)) {
    tick_n(plan, held, timer, 1, if town { Some(1) } else { None }, None, lvl1, ev)
}

/// One AddWorldSeconds over the town, in index order: AddTaskSecs(tile_secs) on each tile and AddTaskSecs(harv_secs) on
/// each harvester (None: not called, as offline without a Worker's Guild). Each adds its seconds to the timer and, at the
/// target, does one thing and sets the timer to 0 (BuildingInst.AddTaskSecs): one unit or one visit a call at most.
/// `store`: each harvester's own store while the town does not empty it (the reload's offline credit); None: in the town,
/// emptied at once.
#[allow(clippy::too_many_arguments)]
pub fn tick_n(plan: &IdlePlan, held: &mut [i32], timer: &mut [i32], tile_secs: i32, harv_secs: Option<i32>,
              mut store: Option<&mut [i32]>, lvl1: &dyn Fn(usize) -> bool, ev: &mut dyn FnMut(TickEv)) {
    for &(k, q) in &plan.order {
        if k == 1 {
            let t = &plan.tiles[q];
            let own1 = lvl1(t.i);
            if t.scaffold && !own1 {
                continue;
            }
            let s = own1 as usize;
            if held[t.i] < t.cap[s] {
                timer[t.i] += tile_secs;
                if timer[t.i] >= t.target(own1, lvl1) {
                    held[t.i] += 1;
                    timer[t.i] = 0;
                    ev(TickEv::Regrow { tile: t.i, now: held[t.i] });
                }
            }
        } else if k == 3 {
            // without the idle scale (offline with no Worker's Guild) a hut does nothing
            let Some(hs) = harv_secs else { continue };
            let u = &plan.huts[q];
            let Some(st) = store.as_deref_mut() else {
                // in the town: the timer runs and at its target the worker goes out (the caller flies it)
                timer[u.i] += hs;
                if timer[u.i] >= u.tgt {
                    timer[u.i] = 0;
                    ev(TickEv::Fire { hut: u.i });
                }
                continue;
            };
            // a hut's offline replay: outside the town (store given), with the idle scale (harv_secs)
            if st[u.i] >= HOUSE_STORE {
                continue;
            }
            timer[u.i] += hs;
            if timer[u.i] >= u.tgt {
                timer[u.i] = 0;
                for &(j, amt) in &u.hits {
                    if held[j] >= 1 {
                        let a = amt.min(held[j]);
                        held[j] -= a;
                        st[u.i] += a.min((HOUSE_STORE - st[u.i]).max(0));   // its store takes what fits
                        ev(TickEv::Take { h: u.i, tile: j, units: a, left: held[j] });
                    }
                }
            }
        } else if let Some(hs) = harv_secs {
            let h = &plan.harv[q];
            let own1 = lvl1(h.i);
            if h.scaffold && !own1 {
                continue;
            }
            let s = own1 as usize;
            if h.units[s] <= 0 {
                continue;
            }
            if h.house && store.as_ref().is_some_and(|st| st[h.i] >= HOUSE_STORE) {
                continue;   // no room: no active task, the timer stands still
            }
            timer[h.i] += hs;
            if timer[h.i] >= h.tgt[s] {
                timer[h.i] = 0;
                let mut got = 0;
                for &j in &h.reach[s] {
                    if plan.res_at(j) == h.res && held[j] >= 1 {
                        let a = h.units[s].min(held[j]);
                        held[j] -= a;
                        got += a;
                        ev(TickEv::Take { h: h.i, tile: j, units: a, left: held[j] });
                    }
                }
                if let Some(st) = store.as_deref_mut() {
                    st[h.i] += got;   // AddResources: no cap; the room is checked before the next visit
                }
            }
        }
    }
}

/// harvest_sim.project_stock: the state `secs` town seconds after the save, the first `offline` of them offline.
/// Returns the units each harvester took ([layout index] -> units).
pub fn project(plan: &IdlePlan, st: &mut TownTimers, secs: i64, offline: i64) -> Vec<i32> {
    project_in_flight(plan, st, secs, offline).0
}

/// The reload's offline credit: OnSaveLoaded's AddWorldSeconds calls (idle_calls) for `offline` seconds, the harvesters
/// at idle_scale; from IDLE_LONG with a Worker's Guild its idle-harvest pass instead. Adds each harvester's takes to `took`.
fn offline_credit(plan: &IdlePlan, st: &mut TownTimers, offline: i64, took: &mut [i32]) {
    if offline >= IDLE_LONG && plan.idle_scale > 0.0 {
        idle_harvest_pass(plan, st, offline, took);
        return;
    }
    // the harvesters' stores (the save's are emptied by the town before it saves: 0), filling at the main menu
    let mut store = vec![0i32; plan.n];
    for a in idle_calls(offline) {
        let hs = if plan.idle_scale > 0.0 { Some(round_to_int(a as f32 * plan.idle_scale)) } else { None };
        tick_n(plan, &mut st.held, &mut st.timer, a as i32, hs, Some(&mut store), &|_| false, &mut |e| {
            if let TickEv::Take { h, units, .. } = e {
                took[h] += units;
            }
        });
    }
}

/// BuildingMgr.OnSaveLoaded's idle-harvest pass (0x1804B95F0, "Calculating idle harvests....") for a gap of `gap`
/// seconds (at most a day) from IDLE_LONG with a Worker's Guild, read from the game's code (7 Dec):
/// 1. Every resource tile (InfoDB.ResourceBuildings, all of them) gains gap / GetTaskTgtSecs units into HeldResources,
///    over its capacity for now; its CurTaskSecs is left as it was.
/// 2. idleSecs = (int)((float)gap x idleScale). In the save's order (MetaSaveData.Buildings):
///    - an idle harvester (BuildingUtl.IsIdleHarvester: Farm, Lumberyard, Stone Mine, resource houses) with an active
///      task: cycles = idleSecs / GetTaskTgtSecs; from every tile of its resource in range that holds anything
///      (IsValidIdleHarvesterTgt, IsInRange) it takes min(cycles x (UpgradeLvl + 1), held). CurTaskSecs =
///      (gap - cycles x target) % target.
///    - a staffed Gatherer's Hut (kIdleLauncher) with an active task: cycles = idleSecs / its target; every entry of
///      LauncherHitBuildings (repeats included) that holds anything gives min(cycles, held). The walk's cut at the harvest
///      length never comes: the distance it adds per hit is the hut's own position minus itself (`subss xmm0, xmm0`), 0.
///      CurTaskSecs as above.
///    - the Mansion gets AddTaskSecs(idleSecs) (no tiles: not modelled here); nothing else ticks.
/// 3. Every tile's HeldResources is cut to its capacity (GetResourceCapacity).
/// 4. WorldTime += gap; no AddWorldSeconds call. Scaffold tiles are left as they are (not checked against the game).
fn idle_harvest_pass(plan: &IdlePlan, st: &mut TownTimers, gap: i64, took: &mut [i32]) {
    let gap = gap.min(86400) as i32;
    for t in &plan.tiles {
        if t.scaffold {
            continue;
        }
        let tgt = t.target(false, &|_| false).max(1);
        st.held[t.i] += gap / tgt;
    }
    let idle_secs = (gap as f32 * plan.idle_scale) as i32;
    for &(k, q) in &plan.order {
        if k == 2 {
            let h = &plan.harv[q];
            if h.scaffold || h.units[0] <= 0 || h.tgt[0] <= 0 {
                continue;
            }
            let tgt = h.tgt[0];
            let cycles = idle_secs / tgt;
            let most = cycles * (h.lvl + 1);
            for &j in &h.reach[0] {
                if plan.res_at(j) == h.res && st.held[j] > 0 {
                    let a = most.min(st.held[j]);
                    st.held[j] -= a;
                    took[h.i] += a;
                }
            }
            st.timer[h.i] = (gap - cycles * tgt) % tgt;
        } else if k == 3 {
            let u = &plan.huts[q];
            if u.tgt <= 0 {
                continue;
            }
            let cycles = idle_secs / u.tgt;
            for &(j, _) in &u.hits {
                if st.held[j] > 0 {
                    let a = cycles.min(st.held[j]);
                    st.held[j] -= a;
                    took[u.i] += a;
                }
            }
            st.timer[u.i] = (gap - cycles * u.tgt) % u.tgt;
        }
    }
    for t in &plan.tiles {
        if !t.scaffold {
            st.held[t.i] = st.held[t.i].min(t.cap[0]);
        }
    }
}

/// The last online town ticks before the launch whose takes still count in the harvest's tally. A harvester's take
/// reaches the tally only when its resource sprite lands on the HUD counter: BaseGridMgr.TakeResourcesFromBuilding
/// spawns it at the building, BaseMgr.MyUpdate holds it 0.25 s and then flies it at 25 world units per game second to the
/// resource's HUD icon, and BaseMgr.CompleteResourceNum adds it to ResourcesGathered on arrival. BaseMgr._LaunchWorkers
/// clears ResourcesGathered at the launch, so a take still in flight then counts in the harvest (4 Dec, polytri's
/// reader of the game's code). The flight is 1.6-2.3 s (it depends on the camera and the HUD, not modelled): the takes on
/// the launch's own tick and the one before land after the launch (n-20261204-0859: Single Family Home #34's 6 wheat on
/// the launch tick, -0.67 s, landed +1.42 s; -0947: Lumberyard #29's 13 wood one tick earlier, landed +0.96 s), those two
/// ticks earlier landed before it (n-20261203-0712, -1058).
pub const IN_FLIGHT_TICKS: i64 = 2;

/// project, and the takes on the last IN_FLIGHT_TICKS online ticks before the launch, (harvester, tile, units) by layout
/// index: what lands in the harvest's tally after the launch.
pub fn project_in_flight(plan: &IdlePlan, st: &mut TownTimers, secs: i64, offline: i64) -> (Vec<i32>, Vec<(usize, usize, i32)>) {
    let (took, late, _) = project_ticks(plan, st, secs, offline, secs);
    (took, late)
}

/// project_in_flight up to town second `stop` (at most `secs`, the launch), and the town seconds (counted from the save)
/// of the online ticks on which a Gatherer's Hut's timer ran out (TickEv::Fire).
fn project_ticks(plan: &IdlePlan, st: &mut TownTimers, secs: i64, offline: i64, stop: i64) -> (Vec<i32>, Vec<(usize, usize, i32)>, Vec<i64>) {
    let mut took = vec![0i32; plan.n];
    let mut late = Vec::new();
    let mut fires = Vec::new();
    let secs = secs.max(0);
    let offline = offline.clamp(0, secs);
    offline_credit(plan, st, offline, &mut took);
    for sec in offline..stop.min(secs) {
        let counts = sec >= secs - IN_FLIGHT_TICKS;
        tick(plan, &mut st.held, &mut st.timer, true, &|_| false, &mut |e| match e {
            TickEv::Take { h, tile, units, .. } => {
                took[h] += units;
                if counts {
                    late.push((h, tile, units));
                }
            }
            TickEv::Fire { .. } => fires.push(sec),
            TickEv::Regrow { .. } => {}
        });
    }
    (took, late, fires)
}

/// The longest a Gatherer's Hut's launch before the harvest's is still played (TickPack.pre_ticks), in town seconds. A
/// hut's run lasts 20 s at most (level 3), so its worker is long home, and most of what it took has regrown, when it
/// went out earlier than this; such a run is left out, as every hut run before the save is.
pub const PRE_MAX: i64 = 60;

/// project_in_flight for a harvest's pack, with the Gatherer's Hut that goes out shortly before the launch: when a
/// hut's timer runs out on one of the last PRE_MAX online ticks before the launch, the projection stops that many town
/// seconds short (at least IN_FLIGHT_TICKS, at most the online ticks there are) and the harvest's run plays them
/// (returned as the third value, for TickPack.pre_ticks: the hut's worker out before the launch, still out at it or
/// not; the takes in flight at the launch are then the run's own, and `late` holds only those of ticks before). 0: no
/// hut goes out then, and the state is the launch's, as project_in_flight's.
/// (7 Dec 14:44 and 16:19: the hut went out on the 17th and 19th tick before the launch; its level-3 run lasts 20 s, so its worker was
/// out at the launch and stayed for the whole harvest: BaseMgr's launch does not clear ActiveBalls.)
pub fn project_to_launch(plan: &IdlePlan, st: &mut TownTimers, secs: i64, offline: i64) -> (Vec<i32>, Vec<(usize, usize, i32)>, i32) {
    let secs = secs.max(0);
    let offline = offline.clamp(0, secs);
    let fires = if plan.huts.is_empty() { Vec::new() } else { project_ticks(plan, &mut st.clone(), secs, offline, secs).2 };
    let pre = match fires.iter().copied().filter(|f| secs - f <= PRE_MAX).min() {
        Some(f) => (secs - f).max(IN_FLIGHT_TICKS).min(secs - offline),
        None => 0,
    };
    let (took, late, _) = project_ticks(plan, st, secs, offline, secs - pre);
    (took, late, pre as i32)
}

fn world_time(save: &serde_json::Value) -> Option<i64> {
    save.get("saved")?.get("world_time")?.as_f64().map(|v| v as i64)
}

/// The offline seconds before the launch from the save before and the save after the harvest: (offline, online ticks,
/// harvesters agreeing, town seconds between the saves). The town's harvesters (idle plan) run their timers only while
/// the game runs (offline they stand still), so a harvester that did not fire in between gained exactly the online
/// seconds; the rest of the town seconds between the saves were offline, all before the launch (the job reloads the
/// game only before it). A harvester that fired has a smaller gain: the gain shared by the most harvesters (at least
/// two; ties to the larger) wins. Scaffolds and harvesters idle until an upgrade do not vote. None without two
/// agreeing harvesters, world times or a plausible fit. (3 Dec 15:34: online 41 of 52 s, offline 11, the
/// split the Farms' ticks in the memory trace gave; 06:40: 67, its fixture said 0.)
pub fn offline_from_timers(plan: &IdlePlan, l: &[Bld], before: &Town, after: &serde_json::Value, secs: i64) -> Option<(i64, i64, usize, i64)> {
    if plan.idle_scale > 0.0 {
        return None;   // with a Worker's Guild the harvesters' timers run offline too: they cannot tell the split
    }
    let total = world_time(after)? - world_time(&before.raw)?;
    if total < secs || total > 86400 {
        return None;
    }
    let by = |town_b: &[serde_json::Value], id: i64| -> Option<f64> {
        town_b.iter().find(|b| b.get("id").and_then(|x| x.as_i64()) == Some(id))?.get("cur_task_secs")?.as_f64()
    };
    let ab = after.get("buildings")?.as_array()?;
    let mut count: std::collections::BTreeMap<i64, usize> = std::collections::BTreeMap::new();
    for h in &plan.harv {
        // only a harvester that ticks now: a scaffold's timer stands still, one with no visit before its upgrade too
        if h.scaffold || h.units[0] <= 0 {
            continue;
        }
        let id = l[h.i].id;
        let b0 = before.buildings.iter().find(|b| b.id == id).and_then(|b| b.cur_task_secs);
        let (Some(t0), Some(t1)) = (b0, by(ab, id)) else { continue };
        let d = (t1 - t0) as i64;
        // the online seconds are at least total - secs (the offline part lies before the launch); a smaller gain is a
        // harvester that fired in between
        if d >= (total - secs).max(0) && d <= total {
            *count.entry(d).or_insert(0) += 1;
        }
    }
    let (&online, &n) = count.iter().max_by_key(|(d, n)| (**n, **d))?;
    let off = total - online;
    // two harvesters must agree: one alone may have fired at a gain that still looks plausible
    if n < 2 || off < 0 || off > secs {
        return None;
    }
    Some((off, online, n, total))
}

/// The world clock (WorldTimeMgr._timeProgress, f32) through a harvest's frames: per frame it gains max(previous dt,
/// dt) and ticks on each whole second. `phase`: its fractional progress before the first frame; `prev_dt`: the frame
/// before's dt. Returns the number of ticks due this frame (usually 0 or 1).
#[derive(Clone, Copy, Debug)]
pub struct WorldClock {
    pub progress: f32,
    pub prev_dt: f32,
}

impl WorldClock {
    pub fn new(phase: f64, prev_dt: f64) -> WorldClock {
        WorldClock { progress: phase as f32, prev_dt: prev_dt as f32 }
    }
    #[inline]
    pub fn frame(&mut self, dt: f64) -> i32 {
        let d = dt as f32;
        self.progress += if d > self.prev_dt { d } else { self.prev_dt };
        self.prev_dt = d;
        if self.progress >= 1.0 {
            let n = self.progress.floor();
            self.progress -= n;
            n as i32
        } else {
            0
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geometry::{owned_tiles, town_from_save};
    use crate::harvest::{self as hs, FieldOpts, RunScratch};
    use std::sync::Arc;

    fn repo(p: &str) -> String {
        std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap()
    }

    /// A fixed frame time (FieldOpts.frame_dt, helper/fixeddt.py): every frame exactly the game's f32 dt, so with no
    /// jitter and no missed vsyncs the workers' paths no longer depend on the seed (only the Gold Mine rolls do), and
    /// each frame of the log is that dt.
    #[test]
    fn fixed_frame_time_runs_alike() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Town::from_json_str(&repo("data/fixtures/harvests/n-20261203-1534/before.json")).unwrap();
        let l = town_from_save(&town, &[]);
        let tiles = owned_tiles(&town, &[]);
        let dt = 0.004162500146776438; // (float)0.0041625, what count 587412 at 141120000/s reads back as
        let fo = |fixed: bool| FieldOpts {
            staff: Some(BTreeMap::new()),
            frame_dt: if fixed { Some(dt) } else { None },
            frame_jitter: Some(if fixed { 0.0 } else { 0.002 }),
            frame_double: Some(if fixed { 0.0 } else { 0.08 }),
            frame_triple: Some(0.0),
            ..Default::default()
        };
        let order: Vec<String> = town.char_worker_order.clone();
        let crew = hs::crew_from_save(&town, &[], Some(&order));
        let (ce, sm) = hs::town_bonuses(&gd, &l, None);
        let run_opts = |o: &FieldOpts, seed: u64| {
            let field = hs::Field::new(&gd, &l, &tiles, &town, None, o);
            let p = hs::pack(&field, &crew, None, ce, sm);
            let mut sc = RunScratch::default();
            let r = hs::run_full(&p, 14.772899627685547, 0.6691612601280212, 0.7431172132492065, seed, false, None, &mut sc, None, None);
            (r.bounces, r.wb)
        };
        let run = |fixed: bool, seed: u64| run_opts(&fo(fixed), seed);
        assert_eq!(hs::Field::new(&gd, &l, &tiles, &town, None, &fo(true)).frame_dt, Some(dt));
        assert_eq!(hs::Field::new(&gd, &l, &tiles, &town, None, &fo(false)).frame_dt, None);
        assert_eq!(run(true, 1), run(true, 7), "a fixed frame time: the same paths whatever the seed");
        // with frame_dt the jitter and missed-vsync shares are ignored: a fixed frame never doubles
        let noisy = FieldOpts { frame_jitter: Some(0.01), frame_double: Some(0.5), frame_triple: Some(0.1), ..fo(true) };
        assert_eq!(run_opts(&noisy, 3), run(true, 3), "frame_dt: no jitter, no missed vsyncs");
        assert_ne!(run(false, 1), run(false, 7), "measured frame times: the seed moves the paths");
        // the search's scores take it too (bxp anneal opts frame_dt -> CtxOpts -> ScoreCtx -> every harvest's field)
        let ctx = crate::score::make_ctx(
            gd.clone(),
            Arc::new(town.clone()),
            &crate::score::CtxOpts { frame_dt: Some(dt), ..Default::default() },
        );
        assert_eq!(ctx.field_opts().frame_dt, Some(dt));
        let none = crate::score::make_ctx(gd.clone(), Arc::new(town.clone()), &crate::score::CtxOpts::default());
        assert_eq!(none.field_opts().frame_dt, None);
    }

    /// Takes in flight at the launch (IN_FLIGHT_TICKS): 4 Dec 08:59 (c66, 28 town seconds, 15 offline) Single Family Home
    /// #34 takes 2 wheat from each of three fields on the launch's own tick, and that 6 lands in the harvest's tally
    /// (game 70 = 64 ball takes + 6); the Farms #24 and #95 do not fire. 09:47 (c70, 30 s, 15 offline): Lumberyard #29's
    /// 13 wood one tick earlier.
    #[test]
    fn takes_in_flight_at_the_launch() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        for (id, secs, offline, who, res, units) in [("0859", 28, 15, 34, 1, 6), ("0947", 30, 15, 29, 2, 13)] {
            let town = Town::from_json_str(&repo(&format!("data/fixtures/harvests/n-20261204-{id}/before.json"))).unwrap();
            let l = town_from_save(&town, &[]);
            let plan = idle_plan(&gd, &l, &town, None, &BTreeMap::new());
            let mut st = TownTimers::from_save(&plan, &l, &town);
            let (_, late) = project_in_flight(&plan, &mut st, secs, offline);
            let by: Vec<i64> = late.iter().map(|&(h, _, _)| l[h].id).collect();
            let got: i32 = late.iter().filter(|&&(_, tile, _)| plan.res[tile] == res).map(|&(_, _, u)| u).sum();
            assert_eq!(got, units, "{id}: in flight {late:?} from {by:?}");
            assert!(by.iter().all(|&b| b == who), "{id}: takes from {by:?}");
        }
    }

    /// The 3 Dec 15:34 harvest (fixture n-20261203-1534, memory trace): the plan finds the two Farms with their timers,
    /// the projection to the launch (20 town seconds, 11 of them offline) gives the stock the K lines show, and in the
    /// harvest Farm #95 (level 0 -> 1 at +1.03 s) and Farm #24 fire on the 6th and 13th tick: 2 + 29 wheat.
    #[test]
    fn farms_fire_during_the_1534_harvest() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Town::from_json_str(&repo("data/fixtures/harvests/n-20261203-1534/before.json")).unwrap();
        let l = town_from_save(&town, &[]);
        let plan = idle_plan(&gd, &l, &town, None, &BTreeMap::new());
        let idx = |id: i64| l.iter().position(|b| b.id == id).unwrap();
        let f24 = plan.harv.iter().find(|h| h.i == idx(24)).expect("Farm #24");
        let f95 = plan.harv.iter().find(|h| h.i == idx(95)).expect("Farm #95");
        assert_eq!((f24.units, f24.tgt), ([3, 3], [240, 240]));
        assert_eq!((f95.units, f95.tgt), ([1, 2], [360, 300]));
        let mut ids24: Vec<i64> = f24.reach[0].iter().map(|&j| l[j].id).collect();
        ids24.sort();
        // the ten fields it took from in the game (78, 81 and 84 are in range too, empty when it fired)
        for id in [76, 77, 79, 80, 82, 83, 87, 89, 93, 94] {
            assert!(ids24.contains(&id), "Farm #24 reaches #{id}: {ids24:?}");
        }
        assert!(f95.reach[1].iter().any(|&j| l[j].id == 92));
        let mut st = TownTimers::from_save(&plan, &l, &town);
        project(&plan, &mut st, 20, 11);
        assert_eq!((st.timer[idx(24)], st.timer[idx(95)]), (227, 294));
        let sum = |r: i32| plan.tiles.iter().filter(|t| t.res == r).map(|t| st.held[t.i]).sum::<i32>();
        // the K lines' first held: wheat 93, wood 84, stone 167
        assert_eq!((sum(1), sum(2), sum(3)), (93, 84, 167));
        // the harvest with the town ticking
        let tiles = owned_tiles(&town, &[]);
        let field = hs::Field::new(&gd, &l, &tiles, &town, None, &FieldOpts { staff: Some(BTreeMap::new()), ..Default::default() });
        let order: Vec<String> = town.char_worker_order.clone();
        let crew = hs::crew_from_save(&town, &[], Some(&order));
        let (ce, sm) = hs::town_bonuses(&gd, &l, None);
        let stock: hs::Stock = plan.tiles.iter().map(|t| (t.i, st.held[t.i] as f64)).collect();
        let mut p = hs::pack(&field, &crew, Some(&stock), ce, sm);
        p.tick = Some(Arc::new(hs::TickPack { plan: plan.clone(), timer: st.timer.clone(), phase: Some(0.773), prev_dt: 1.0 / 240.0, pre_ticks: 0 }));
        let mut sc = RunScratch::default();
        sc.log = Some(Vec::new());
        let r = hs::run_full(&p, 14.772899627685547, 0.6691612601280212, 0.7431172132492065, 1, false, None, &mut sc, None, None);
        let log = sc.log.unwrap();
        let tick_no = |h: usize| -> Vec<i64> {
            let mut n = 0i64;
            let mut out = Vec::new();
            for e in &log {
                if e.kind == 9 {
                    n = e.a as i64;
                } else if e.kind == 10 && e.w as usize == h && out.last() != Some(&n) {
                    out.push(n);
                }
            }
            out
        };
        assert_eq!(tick_no(idx(95)), vec![6]);
        assert_eq!(tick_no(idx(24)), vec![13]);
        assert!(r.ticks >= 31 && r.ticks <= 35, "ticks {}", r.ticks);
        let wheat: i32 = (0..p.n).filter(|&i| p.res[i] == 1).map(|i| r.took[i] + r.ttook[i]).sum();
        assert!(wheat >= 75, "wheat {}", wheat);
    }

    /// A plan of one tile (index 0, wheat, below capacity) and, at index 1, its regrowth booster / at index 2 a Farm.
    fn tiny(scaffold_tile: bool, scaffold_farm: bool) -> IdlePlan {
        let t = TickTile { i: 0, res: 1, tgt: [20, 20], cap: [5, 5], base: [30, 30], boost: vec![(1, [0.5, 1.0])], scaffold: scaffold_tile };
        let h = TickHarv { i: 2, res: 1, units: [2, 2], tgt: [10, 10], reach: [vec![0], vec![0]], scaffold: scaffold_farm, lvl: 0, house: false };
        IdlePlan { n: 3, tiles: vec![t], harv: vec![h], order: vec![(1, 0), (2, 0)], res: vec![1, -1, -1], idle_scale: 0.0, huts: Vec::new() }
    }

    fn regrow_secs(plan: &IdlePlan, lvl1: &dyn Fn(usize) -> bool) -> Option<i32> {
        let (mut held, mut timer) = (vec![0, 0, 0], vec![0, 0, 0]);
        for sec in 1..=100 {
            let mut grew = false;
            tick(plan, &mut held, &mut timer, false, lvl1, &mut |e| grew |= matches!(e, TickEv::Regrow { .. }));
            if grew {
                return Some(sec);
            }
        }
        None
    }

    /// sim-exact review: a regrowth booster upgraded mid-harvest speeds the tile up from then on (round(30 / 2) = 15 s
    /// at its new bonus, 20 s at its old one).
    #[test]
    fn booster_upgrade_changes_the_target() {
        let plan = tiny(false, false);
        assert_eq!(regrow_secs(&plan, &|_| false), Some(20));
        assert_eq!(regrow_secs(&plan, &|i| i == 1), Some(15));
        // the tile's own upgrade alone keeps the booster's current bonus
        assert_eq!(regrow_secs(&plan, &|i| i == 0), Some(20));
    }

    /// A scaffold has no active task (BuildingInst.HasActiveTask: CurState kScaffold): it neither regrows nor visits
    /// its tiles until it is built.
    #[test]
    fn scaffolds_stand_still_until_built() {
        let plan = tiny(true, false);
        assert_eq!(regrow_secs(&plan, &|_| false), None);
        assert_eq!(regrow_secs(&plan, &|i| i == 0), Some(20));
        let plan = tiny(false, true);
        let (mut held, mut timer) = (vec![5, 0, 0], vec![0, 0, 0]);
        let mut took = 0;
        for _ in 0..30 {
            tick(&plan, &mut held, &mut timer, true, &|_| false, &mut |e| if let TickEv::Take { units, .. } = e { took += units });
        }
        assert_eq!((took, timer[2]), (0, 0));
        for _ in 0..10 {
            tick(&plan, &mut held, &mut timer, true, &|i| i == 2, &mut |e| if let TickEv::Take { units, .. } = e { took += units });
        }
        assert_eq!(took, 2);
    }

    /// The saves around a harvest settle the offline split: 15:34 online 41 of 52 town seconds, so 11 offline (what
    /// the Farms' ticks in the memory trace gave); 06:40 67 (its fixture said 0); 08:55 23 (the two clocks said 26).
    #[test]
    fn offline_split_from_the_harvesters_timers() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        for (id, secs, want) in [("n-20261203-1534", 20, 11), ("n-20261203-0640", 86, 67), ("n-20261203-0855", 45, 23)] {
            let town = Town::from_json_str(&repo(&format!("data/fixtures/harvests/{id}/before.json"))).unwrap();
            let after: serde_json::Value = serde_json::from_str(&repo(&format!("data/fixtures/harvests/{id}/after.json"))).unwrap();
            let l = town_from_save(&town, &[]);
            let plan = idle_plan(&gd, &l, &town, None, &BTreeMap::new());
            let fit = offline_from_timers(&plan, &l, &town, &after, secs).expect(id);
            assert_eq!(fit.0, want, "{id}: {fit:?}");
        }
    }

    /// A load credits a gap under 125 s whole and a longer one in 125 calls (idle_calls): 5 Dec 23:52's 4,998 s closed
    /// gave 4,875, the only creditable value in its two-clock range 4835-4888.
    #[test]
    fn creditable_offline_splits() {
        assert_eq!(idle_calls(4875).iter().sum::<i64>(), 4875);
        assert_eq!(idle_calls(200000).iter().sum::<i64>(), 125 * 691);   // a day: 125 calls of 86400 / 125 s
        assert_eq!((4835..=4888).filter(|&o| creditable(o)).collect::<Vec<_>>(), vec![4875]);
        assert!(creditable(0) && creditable(13) && creditable(124) && creditable(125) && creditable(250));
        assert!(!creditable(126) && !creditable(-1) && !creditable(86500));
        for gap in [1i64, 13, 124, 125, 244, 300, 4998] {
            let credit = idle_calls((gap / 125).max(1) * 125.min(gap)).iter().sum::<i64>();
            assert!(creditable(credit), "{gap}: {credit}");
        }
    }

    /// The long offline pass (idle_harvest_pass): a tile regrows gap / target at once, the Farm takes cycles x (level + 1)
    /// from the unclamped stock, then the tile is cut to its capacity; the Farm's timer keeps the remainder of the gap.
    #[test]
    fn long_gap_with_a_guild_is_one_pass() {
        let mut plan = tiny(false, false);
        plan.idle_scale = 0.7;
        plan.harv[0].lvl = 1;
        plan.harv[0].tgt = [300, 300];
        // tile target 20 (booster 0.5 on base 30), cap 5: 9000 s regrow 450; Farm: idleSecs 6300, 21 cycles x 2 = 42
        let mut st = TownTimers { held: vec![1, 0, 0], timer: vec![7, 0, 0] };
        let mut took = vec![0; 3];
        offline_credit(&plan, &mut st, 9000, &mut took);
        assert_eq!((st.held[0], st.timer[0]), (5, 7));
        assert_eq!((took[2], st.timer[2]), (42, (9000 - 21 * 300) % 300));
        // a Farm that empties the tile before the cut: 30 cycles x 20 take all 451
        plan.harv[0].lvl = 19;
        plan.harv[0].tgt = [210, 210];
        let mut st = TownTimers { held: vec![1, 0, 0], timer: vec![0, 0, 0] };
        let mut took = vec![0; 3];
        offline_credit(&plan, &mut st, 9000, &mut took);
        assert_eq!((st.held[0], took[2]), (0, 451));
        // under 7,500 s, or without a Guild, the 125 calls as before
        let mut st = TownTimers { held: vec![1, 0, 0], timer: vec![0, 0, 0] };
        offline_credit(&plan, &mut st, 7375, &mut vec![0; 3]);
        assert_eq!(st.timer[2], 5 * 41);   // 125 calls of 59 s, the Farm round(59 x 0.7) = 41 a call: fires every 6th
        assert!(creditable_in(7500, true) && creditable_in(43997, true) && !creditable_in(43997, false));
        assert!(!creditable_in(7499, true) && creditable_in(7375, true) && !creditable_in(86401, true));
    }

    /// tiny() with a Gatherer's Hut at index 3 (target `tgt`), ticking last.
    fn tiny_hut(tgt: i32) -> IdlePlan {
        let mut plan = tiny(false, false);
        plan.n = 4;
        plan.res.push(-1);
        plan.huts.push(TickHut { i: 3, tgt, hits: Vec::new() });
        plan.order.push((3, 0));
        plan
    }

    /// A Gatherer's Hut's timer runs with the town's online seconds and at its target goes back to 0 and sends the worker
    /// out (TickEv::Fire), whatever the town is doing (BuildingInst.AddTaskSecs reads no harvest state). It stands still
    /// while only the tiles tick, and offline without a Worker's Guild.
    #[test]
    fn a_huts_timer_runs_in_the_town_and_fires() {
        let plan = tiny_hut(5);
        let (mut held, mut timer) = (vec![5, 0, 0, 0], vec![0, 0, 0, 3]);
        let mut fires = Vec::new();
        for sec in 0..7 {
            tick(&plan, &mut held, &mut timer, true, &|_| false, &mut |e| if let TickEv::Fire { hut } = e { fires.push((sec, hut)) });
        }
        assert_eq!((fires, timer[3]), (vec![(1, 3), (6, 3)], 0));
        let mut timer = vec![0, 0, 0, 3];
        for _ in 0..7 {
            tick(&plan, &mut held, &mut timer, false, &|_| false, &mut |e| assert!(!matches!(e, TickEv::Fire { .. })));
        }
        assert_eq!(timer[3], 3, "the tiles alone: the hut stands still");
        let mut st = TownTimers { held: vec![5, 0, 0, 0], timer: vec![0, 0, 0, 3] };
        offline_credit(&plan, &mut st, 20, &mut vec![0; 4]);
        assert_eq!(st.timer[3], 3, "offline without a Worker's Guild: nothing");
    }

    /// project_to_launch stops short of the launch when a hut goes out on one of the last online ticks, so that the run
    /// plays them (TickPack.pre_ticks): the hut's timer is then one tick from its target (or more, when the stop is the
    /// IN_FLIGHT_TICKS minimum). 7 Dec 14:44: the timer at 465 in the save, 31 town seconds to the launch, 3 offline: with
    /// the Worker's Guild's level-3 idle scale an offline second ticks the hut too, so it went out 16 s before the launch.
    #[test]
    fn a_hut_out_before_the_launch_is_played_by_the_run() {
        let mut plan = tiny_hut(480);
        let at = |timer: i32| TownTimers { held: vec![5, 0, 0, 0], timer: vec![0, 0, 0, timer] };
        // no Guild: 5 s offline do nothing, the 10th online tick fires (town second 14), 16 s before the launch
        let mut st = at(470);
        assert_eq!(project_to_launch(&plan, &mut st, 30, 5).2, 16);
        assert_eq!(st.timer[3], 479);
        // on the last tick before the launch: the two in-flight ticks are played
        let mut st = at(455);
        assert_eq!(project_to_launch(&plan, &mut st, 30, 5).2, 2);
        assert_eq!(st.timer[3], 478);
        // none in the lead: the launch's own state
        let mut st = at(100);
        assert_eq!(project_to_launch(&plan, &mut st, 30, 5).2, 0);
        assert_eq!(st.timer[3], 125);
        // longer ago than PRE_MAX: left out (the timer went round)
        let mut st = at(400);
        assert_eq!(project_to_launch(&plan, &mut st, 200, 0).2, 0);
        assert_eq!(st.timer[3], 120);
        // with a Guild at 0.7: RoundToInt(1 x 0.7) = 1 a call, so the 3 offline seconds tick the hut too (468), and it
        // goes out on the 12th online tick, the 17th before the launch
        plan.idle_scale = 0.7;
        let mut st = at(465);
        assert_eq!(project_to_launch(&plan, &mut st, 31, 3).2, 17);
        // the same harvest's takes in flight are the run's own then: nothing of the last two ticks is reported twice
        let mut st = at(465);
        assert!(project_to_launch(&plan, &mut st, 31, 3).1.is_empty());
    }

    /// 8 Dec 04:57 (n-20261208-0457, the first memory trace with a hut launch in it): Gatherer's Hut #529 (level 3, target
    /// 480 s; 456 in the save) fired 26.08 s after the first launch's frame, and its worker (speed 6.5, the save's
    /// LauncherAimDir) bounced 112 times before the harvest ended, on its own hut too. The save's timer through the
    /// reload's 10,893 s offline (the idle-harvest pass: 10,893 mod 480 = 333) and the 120 online seconds gives 453 at the
    /// launch, so the 27th tick of the harvest sends the worker out; its takes are in the harvest's.
    #[test]
    fn the_hut_fires_during_the_0457_harvest() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Town::from_json_str(&repo("data/fixtures/harvests/n-20261208-0457/before.json")).unwrap();
        let l = town_from_save(&town, &[]);
        let plan = idle_plan(&gd, &l, &town, None, &BTreeMap::new());
        let hi = l.iter().position(|b| b.id == 529).unwrap();
        let hut = plan.huts.iter().find(|u| u.i == hi).expect("the hut in the plan");
        assert_eq!(hut.tgt, 480);
        let mut st = TownTimers::from_save(&plan, &l, &town);
        assert_eq!(st.timer[hi], 456);
        let pre = project_to_launch(&plan, &mut st, 11013, 10893).2;
        assert_eq!((pre, st.timer[hi]), (0, 453));
        let tiles = owned_tiles(&town, &[]);
        let fo = FieldOpts { staff: Some(BTreeMap::new()), exact_f32: true, frame_dt: Some(hs::fast_frame_dt()), physics_t0: Some(120.95081329345703),
                             frame_jitter: Some(0.0), frame_double: Some(0.0), frame_triple: Some(0.0), fly_huts: true, ..Default::default() };
        let field = hs::Field::new(&gd, &l, &tiles, &town, None, &fo);
        assert_eq!(field.huts.len(), 1);
        let shot = &field.huts[0];
        assert_eq!((shot.i, shot.ch.as_str(), shot.len), (hi, "kTactician", 20.0));
        assert_eq!(shot.aim, [0.8524324297904968, 0.5228372812271118]);
        let crew = hs::crew_from_save(&town, &[], None);
        assert!(crew.iter().all(|w| w.ch != "kTactician"), "the hut's character stays out of the crew");
        let (ce, sm) = hs::town_bonuses(&gd, &l, None);
        let stock: hs::Stock = plan.tiles.iter().map(|t| (t.i, st.held[t.i] as f64)).collect();
        let mut p = hs::pack(&field, &crew, Some(&stock), ce, sm);
        let run = |p: &hs::Pack| {
            let mut sc = RunScratch::default();
            sc.log = Some(Vec::new());
            let r = hs::run_full(p, 0.490033894777298, -0.1820654273033142, 0.983286440372467, 1, false, None, &mut sc, None, None);
            (r, sc.log.unwrap())
        };
        let (plain, _) = run(&p);
        assert!(plain.huts.is_empty(), "no town tick: no hut launch");
        p.tick = Some(Arc::new(hs::TickPack { plan: plan.clone(), timer: st.timer.clone(), phase: Some(0.9143452048301697), prev_dt: p.dt, pre_ticks: 0 }));
        let (r, log) = run(&p);
        assert_eq!(r.huts.len(), 1, "the hut's worker went out");
        let h = &r.huts[0];
        assert_eq!(h.i, hi);
        // the game: 26.08 s after the first launch's frame (the trace's B lines)
        assert!((h.t - 26.08).abs() < 0.1, "went out at {}", h.t);
        // the game's ball: 112 bounces, then out of bounds and straight back to its hut (state kReturning, last seen
        // 50.7 s in beside the hut; no bounce and no take on the way). The run's: the same 112, gone at the bounds 49.72 s
        // in (it follows the game's path since a ray inside one box stops on another box reaching into it, harvest.rs),
        // with the game's 27 wheat, 58 wood, 30 stone
        assert_eq!((h.bounces, h.took), (112, [0, 27, 58, 30, 0]), "{h:?}");
        assert!((h.end + 49.72).abs() < 0.05, "left at the bounds: {h:?}");
        // its launch in the log: worker crew + 0, from the hut, at the harvest's launch speed (5 x the Road Keeper's 1.3)
        let launch = log.iter().find(|e| e.kind == 0 && e.w as usize == crew.len()).expect("the hut worker's launch");
        assert_eq!((launch.s as usize, launch.a), (hi, 6.5));
        // the crew's results stay the crew's
        assert_eq!((r.ends.len(), r.wb.len(), r.wt.len()), (crew.len(), crew.len(), crew.len() * 5));
        // what it took is in the harvest's takes: with it the harvest takes more than without
        let total = |r: &hs::RunResult| r.took.iter().sum::<i32>() + r.ttook.iter().sum::<i32>();
        assert!(h.took.iter().sum::<i32>() > 0, "{h:?}");
        let mut plan0 = plan.clone();
        plan0.huts.clear();
        plan0.order.retain(|o| o.0 != 3);
        p.tick = Some(Arc::new(hs::TickPack { plan: plan0, timer: st.timer.clone(), phase: Some(0.9143452048301697), prev_dt: p.dt, pre_ticks: 0 }));
        let (r0, _) = run(&p);
        assert!(r0.huts.is_empty());
        assert!(total(&r) > total(&r0), "with the hut {} units, without {}", total(&r), total(&r0));
    }

    /// A hut that goes out before the launch (TickPack.pre_ticks): the run plays the last town seconds first. Its worker
    /// flies by a run's own rules there (home after its length), the launch finds it out or home, and only what was
    /// taken on the last two ticks before the launch is in the harvest's tally. Same save as above, the timer moved.
    #[test]
    fn a_hut_run_before_the_launch_is_played_first() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Town::from_json_str(&repo("data/fixtures/harvests/n-20261208-0457/before.json")).unwrap();
        let l = town_from_save(&town, &[]);
        let plan = idle_plan(&gd, &l, &town, None, &BTreeMap::new());
        let hi = l.iter().position(|b| b.id == 529).unwrap();
        let tiles = owned_tiles(&town, &[]);
        let fo = FieldOpts { staff: Some(BTreeMap::new()), exact_f32: true, frame_dt: Some(hs::fast_frame_dt()), frame_jitter: Some(0.0),
                             frame_double: Some(0.0), frame_triple: Some(0.0), fly_huts: true, ..Default::default() };
        let field = hs::Field::new(&gd, &l, &tiles, &town, None, &fo);
        let crew = hs::crew_from_save(&town, &[], None);
        let (ce, sm) = hs::town_bonuses(&gd, &l, None);
        // the timer `left` town seconds from its target, `secs` online seconds before the launch
        let run = |left: i32, secs: i64| {
            let mut st = TownTimers::from_save(&plan, &l, &town);
            st.timer[hi] = 480 - left;
            let pre = project_to_launch(&plan, &mut st, secs, 0).2;
            let stock: hs::Stock = plan.tiles.iter().map(|t| (t.i, st.held[t.i] as f64)).collect();
            let mut p = hs::pack(&field, &crew, Some(&stock), ce, sm);
            p.tick = Some(Arc::new(hs::TickPack { plan: plan.clone(), timer: st.timer.clone(), phase: Some(0.5), prev_dt: p.dt, pre_ticks: pre }));
            let mut sc = RunScratch::default();
            (pre, hs::run_full(&p, 0.490033894777298, -0.1820654273033142, 0.983286440372467, 1, false, None, &mut sc, None, None))
        };
        // out on the 17th tick before the launch (7 Dec 14:44's case), half a second into it by the clock's phase: its
        // 20 s run is still going at the launch, so it stays for the harvest
        let (pre, r) = run(14, 30);
        assert_eq!(pre, 17);
        assert_eq!(r.huts.len(), 1);
        assert!(r.huts[0].t > -17.0 && r.huts[0].t < -16.0, "went out at {}", r.huts[0].t);
        assert!(r.huts[0].end > 0.0, "still out when the harvest ended: {:?}", r.huts[0]);
        // out 51 ticks before the launch: home (its length, or its own hut) long before it
        let (pre, r) = run(10, 60);
        assert_eq!(pre, 51);
        assert!(r.huts[0].end < 0.0 && r.huts[0].t < -50.0, "{:?}", r.huts[0]);
        // the harvest itself runs from its launch either way: the same clock and duration as with no hut out
        let (pre0, r0) = run(400, 30);
        assert_eq!((pre0, r0.huts.len()), (0, 0));
        assert!(r.duration > 40.0 && (r.duration - r0.duration).abs() < 5.0, "{} vs {}", r.duration, r0.duration);
    }

    #[test]
    fn clock_counts_doubled_frames_twice() {
        // 240 fps with every 10th frame doubled: the frame after a doubled one counts it again (max(prev, dt))
        // phase 0.5 keeps the end (12.5) off a whole second, where f32 rounding decides
        let mut c = WorldClock::new(0.5, 1.0 / 240.0);
        let mut ticks = 0;
        let mut t = 0.0;
        for k in 0..2400 {
            let dt = if k % 10 == 9 { 2.0 / 240.0 } else { 1.0 / 240.0 };
            t += dt;
            ticks += c.frame(dt);
        }
        // game time 11 s (2400 frames, 240 of them doubled); the clock 11 s + 240 x 1/240 s = 12 s past its phase
        assert!((t - 11.0f64).abs() < 1e-9);
        assert_eq!(ticks, 12);
    }
}

#[cfg(test)]
mod tick_flight_tests {
    use super::*;
    use crate::gamedata::GameData;
    use crate::geometry::{owned_tiles, town_from_save};
    use crate::harvest::{self as hs, FieldOpts, RunScratch};
    use std::sync::Arc;

    fn repo(p: &str) -> String {
        std::fs::read_to_string(std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..").join(p)).unwrap()
    }

    /// The flight cast with the town ticking (harvest.rs fly: a regrowing collider or wheat field casts every flight
    /// again) gives the same harvest, bit for bit, as stepping every ray (no_fly): the one exact run's town tick is cheap
    /// and still exact. Several saves, the game's f32 physics, a fixed frame time, aims across the fan, phases.
    #[test]
    fn tick_flight_cast_is_exact() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let mut n_runs = 0;
        let mut regrew = 0;
        // the PC's own rate, the default exact one, and the Fast harvest's two 0.02 s passes a frame (5 Dec: untested there)
        for hz in [240.0, 172.0, hs::FAST_FRAME_HZ] {
        for fx in ["n-20261203-1534", "n-20261203-0640", "n-20261203-0724"] {
            let path = format!("data/fixtures/harvests/{fx}/before.json");
            if !std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..").join(&path).exists() {
                continue;
            }
            let town = Town::from_json_str(&repo(&path)).unwrap();
            let l = town_from_save(&town, &[]);
            let plan = idle_plan(&gd, &l, &town, None, &BTreeMap::new());
            let mut st = TownTimers::from_save(&plan, &l, &town);
            project(&plan, &mut st, 300, 0);
            let tiles = owned_tiles(&town, &[]);
            let fo = FieldOpts { staff: Some(BTreeMap::new()), exact_f32: true, frame_dt: hs::fixed_frame_dt(hz), frame_jitter: Some(0.0),
                                 frame_double: Some(0.0), frame_triple: Some(0.0), ..Default::default() };
            let field = hs::Field::new(&gd, &l, &tiles, &town, None, &fo);
            let crew = hs::crew_from_save(&town, &[], None);
            let (ce, sm) = hs::town_bonuses(&gd, &l, None);
            let stock: hs::Stock = plan.tiles.iter().map(|t| (t.i, st.held[t.i] as f64)).collect();
            let mut p = hs::pack(&field, &crew, Some(&stock), ce, sm);
            for (k, deg) in [24.0f64, 41.5, 63.0, 88.8, 101.25, 117.0, 132.000949, 150.5].iter().enumerate() {
                for phase in [0.1, 0.773] {
                    p.tick = Some(Arc::new(hs::TickPack { plan: plan.clone(), timer: st.timer.clone(), phase: Some(phase), prev_dt: p.dt, pre_ticks: 0 }));
                    let (ax, ay) = (deg.to_radians().cos(), deg.to_radians().sin());
                    let run = |no_fly: bool| {
                        let mut sc = RunScratch::default();
                        sc.no_fly = no_fly;
                        hs::run_full(&p, 16.117393493652344, ax, ay, k as u64, false, None, &mut sc, None, None)
                    };
                    let (a, b) = (run(false), run(true));
                    assert_eq!((&a.took, &a.ttook, &a.regrown, &a.bounces, &a.bp, a.gold), (&b.took, &b.ttook, &b.regrown, &b.bounces, &b.bp, b.gold), "{fx} {hz} Hz aim {deg} phase {phase}");
                    assert_eq!(a.ends.iter().map(|e| e.to_bits()).collect::<Vec<_>>(), b.ends.iter().map(|e| e.to_bits()).collect::<Vec<_>>(), "{fx} {hz} Hz aim {deg} phase {phase}: ends");
                    n_runs += 1;
                    regrew += a.regrown.iter().sum::<i32>();
                }
            }
        }
        }
        assert!(n_runs >= 16, "runs {n_runs}");
        assert!(regrew > 0, "no tile regrew in flight: the test proves nothing");
    }
}

/// One-run scoring at the coming harvest (ScoreCtx.launch_stock and tick_timers): the save's town ticked `secs` town
/// seconds on (`offline` of them with the game closed), as harvest_sim.project_stock: each tile's stock at the launch
/// (equal to the game's on 122 of 122 tiles) and, with `tick_in_flight`, each tile's and idle harvester's timer then, so
/// the one exact run ticks the town during the flight. A stock already set (a request's own launch_stock) is kept.
/// The one code path of `bxp anneal`'s opts launch_secs (layout.py --launch-secs) and the website's / helper's
/// ScoreOpts launchSecs (onesearch2, 5 Dec).
pub fn set_launch_secs(ctx: &mut crate::score::ScoreCtx, secs: f64, offline: f64, tick_in_flight: bool) {
    let secs = if secs.is_finite() { secs.max(0.0) as i64 } else { 0 };
    let off = if offline.is_finite() { offline.max(0.0) as i64 } else { 0 };
    let town = ctx.town.clone();
    let l0 = crate::geometry::town_from_save(&town, &[]);
    let stage: Vec<bool> = l0.iter().map(|b| !b.planned).collect();
    let plan = idle_plan(&ctx.gd, &l0, &town, Some(&stage), &BTreeMap::new());
    let mut st = TownTimers::from_save(&plan, &l0, &town);
    // (the search's runs fly no Gatherer's Hut worker, FieldOpts.fly_huts: nothing is played before the launch here,
    // as bxp forecast's project_to_launch does)
    project(&plan, &mut st, secs, off.min(secs));
    if ctx.launch_stock.is_none() {
        let ls: rustc_hash::FxHashMap<i64, i32> = plan.tiles.iter().map(|t| (l0[t.i].id, st.held[t.i])).collect();
        ctx.launch_stock = Some(std::sync::Arc::new(ls));
    }
    if tick_in_flight {
        ctx.tick_timers = Some(std::sync::Arc::new(l0.iter().enumerate().map(|(i, b)| (b.id, st.timer[i])).collect()));
    }
}
