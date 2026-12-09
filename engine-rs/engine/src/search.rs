//! The layout search of tools/layout.py (web/engine/src/search.ts): simulated annealing over valid layouts, with a
//! pluggable incremental Scorer, the launch tuned with the layout. Always runs its whole budget (no early stop).
//!
//! The screen (layout.search, 2 Dec): with a scorer that reuses runs (FastScore), each trial is first scored on a few
//! of the score's runs; it is rejected without the full score when even a generous margin cannot get it accepted.

use crate::gamedata::GameData;
use crate::harvest::sim_count;
use crate::reuse::HarvestStats;
use crate::geometry::{bounces, cells_of, in_range, tkey, tx, ty, Bld, Tiles};
use crate::harvest::Ensemble;
use crate::score::RepairInfo;
use std::rc::Rc;
use crate::rng::Rng;
use crate::town::Launch;
use rustc_hash::FxHashMap;

/// An incremental score of the layout the search mutates in place.
pub trait Scorer {
    /// The buildings at these indices moved (l already holds the new positions).
    fn update(&mut self, l: &[Bld], idxs: &[usize]);
    /// subset: average only these of the score's simulated runs (the screen); None: all.
    fn total(&mut self, l: &[Bld], subset: Option<&[usize]>) -> f64;
    /// The launch the score simulates.
    fn set_launch(&mut self, _l: &Launch) {}
    /// The independent check's score of l (layout.check_score: CHECK_RUNS harvests, seed CHECK_SEED) at `launch`
    /// (None: the scorer's), for AnnealOpts.check_every. None: this scorer cannot check.
    fn check(&mut self, _l: &[Bld], _base: &[Bld], _launch: Option<&Launch>) -> Option<f64> {
        None
    }
    /// One-run scoring: score at draw k from now on (ScoreCtx.draw). false: this scorer has none.
    fn set_draw(&mut self, _k: u32) -> bool {
        false
    }
    /// The harvests run on share k of the harvest clock from now on (ScoreCtx.clock_scale). false: this scorer has no
    /// clock to change. The search makes a new scorer after it (a scorer's cached runs are for the clock it was made on).
    fn set_clock(&mut self, _k: f64) -> bool {
        false
    }
    /// The search accepted the last scored state (a scorer that reuses runs keeps them).
    fn accept(&mut self) {}
    /// True when total(subset) screens on reused runs (FastScore with the run cache).
    fn can_screen(&self) -> bool {
        false
    }
    /// Simulated runs asked for and reused so far.
    fn harvest_stats(&self) -> Option<HarvestStats> {
        None
    }
    /// Stage 0's simulated harvest means of the last accepted state (the repair move's bounce side).
    fn accepted_harvest(&self) -> Option<Rc<Ensemble>> {
        None
    }
    /// How many tiles break the resource-tile rule in stage 0 of the last accepted state (layout.FastScore dead_acc;
    /// the search keeps its rule-clean bests apart). None: not known.
    fn accepted_dead(&self) -> Option<usize> {
        None
    }
    /// The search's pocket guard (layout.new_best_traps, CONF opts pocket_guard): true when a new best l with this
    /// launch traps a worker in a pocket (pocket_check, stop at the first trapped run), so it is not recorded as a
    /// best and the walk goes on. FastScore and FullScorer call pocket::guard_traps (on with ScoreCtx.pocket_guard);
    /// this default (a scorer without a context) has no guard.
    fn traps(&mut self, _l: &[Bld], _launch: Option<&Launch>) -> bool {
        false
    }
    /// WEDGE LOCK: when the first worker of `launch` reaches top speed on l, within `secs` (-1: not within them)
    /// (layout::first_t100). None: this scorer has no context to fly it (the lock's check is then off).
    fn wedge_t100(&mut self, _l: &[Bld], _launch: &Launch, _secs: f64) -> Option<(f64, f64)> {
        None
    }
    /// The path-aware moves' view of l's one exact run (sim::path_info). None: this scorer has none.
    fn path_info(&mut self, _l: &[Bld], _launch: Option<&Launch>) -> Option<crate::sim::PathInfo> {
        None
    }
    /// The held moves' swaps for l's one exact run (held::held_swaps: pairs of layout indices). None: this scorer has none.
    fn held_swaps(&mut self, _l: &[Bld], _launch: Option<&Launch>) -> Option<Vec<(usize, usize)>> {
        None
    }
}

/// layout.REPAIR_P / REPAIR_WIN: share of building moves that repair a tile breaking the resource-tile rule while one
/// does; how far (tiles) from the harvester's origin the repair looks for slots.
pub const REPAIR_P: f64 = 0.3;
pub const REPAIR_WIN: i64 = 7;
pub const REPAIR_MAX_DISPLACED: usize = 2;
/// layout.BOUNCE_PATH_P: share of the repairs of a tile out of its harvesters' range that try the bounce path instead
/// (next to a building the harvest hits reliably; the tile rule passes a tile bounced there, the maintainer 3 Dec). Without
/// it a boulder could only go into the Theater's range, full on the 15:22 save of 3 Dec (17 boulders), and 2 ended dead.
pub const BOUNCE_PATH_P: f64 = 0.5;
/// Path-aware moves: how many of the most crossed cells a short tile may go to, and the share of those moves that do
/// that (the rest move a dead-end building) when both kinds have candidates.
pub const PATH_TOP: usize = 30;
pub const PATH_SHORT_P: f64 = 0.7;
/// EXIT MOVES (optimal, 7 Dec). A worker with Pierce Wood / Pierce Stone flies through the slab or tree it takes from:
/// the game moves it the rest of that frame's step (up to 0.58 world units at top speed) without looking at what is in
/// the way. In an edge row or column the town wall's face lies 0.14-0.19 inside the cells, so that step ends inside the
/// wall, the wall no longer stops the worker and the game removes it once it is out of bounds (BaseMgr.MoveBalls). The
/// game's own memory traces show it: 6 of 17 workers of the recorded harvest of 6 Dec 01:40 (two read at y 33.9 and
/// 33.8, past the top wall's face at 33.025), 4, 4 and 2 of 17 on 5 Dec, each a piercing worker; on his 7 Dec town the
/// one exact run of the save loses 4, the search's pick 4 (222 of 1,408 worker-seconds). The move: with `exit_p`, and
/// only while the one exact run has such a tile (PathInfo.exits: the tile a worker pierced last before it left), that
/// tile swaps places with a building of one cell that no worker pierces (a wheat field, a 1 x 1 building). Its own
/// random stream, so a town whose workers all stay searches exactly as before. Scorer::path_info: one-run scoring only.
pub const EXIT_P: f64 = 0.0;
/// HELD MOVES (fortone, 8 Dec; held.rs). A worker held in one place gaining nothing (three of 17 in the Iron Fortress's
/// pocket for the rest of the harvest once its sites were complete, on his save of 8 Dec at 25 Hz: 246 of 1,377
/// worker-seconds) is priced by the score already, but among 830 buildings a random move seldom picks the one tile that
/// lets it in. The move: with `held_p`, and only while the state's one exact run has a held worker (Scorer::held_swaps),
/// one of the swaps that concern it is tried: the tile it took from as it came in, or a tile in the cell it is held in,
/// swaps places with a plain one-cell building, a wheat field or a tile of another resource; a one-cell building it
/// bounces on there swaps places with a wheat field. Its own random stream, so a town with no held worker searches
/// exactly as before. As a step after the pick the same swaps never paid (his save, the 12 seeds' picks: every trial
/// scored 16,000-58,000 below the pick's 395,000, the pick's one run being tuned move by move), so they are moves of
/// the search. One-run scoring only.
pub const HELD_P: f64 = 0.0;

/// layout.search's occupants: ascending indices of the buildings other than k on the cells of mask m.
fn occupants(owner: &[i32], m: &[usize], k: usize) -> Vec<usize> {
    let mut out: Vec<usize> = m.iter().map(|&c| owner[c]).filter(|&o| o != -1 && o as usize != k).map(|o| o as usize).collect();
    out.sort_unstable();
    out.dedup();
    out
}

/// The search's screen: runs = their indices (screen_set), z = margin in RMS screen errors, cal = full evaluations
/// of changed harvests before anything is rejected.
#[derive(Clone, Debug)]
pub struct Screen {
    pub runs: Vec<usize>,
    pub z: f64,
    pub cal: usize,
}

/// layout.screen_set: indices of the screen's k runs among `runs` stratified ones.
pub fn screen_set(runs: usize, k: usize) -> Vec<usize> {
    let mut out: Vec<usize> = (0..k).map(|j| (runs * (2 * j + 1)) / (2 * k)).collect();
    out.sort();
    out.dedup();
    out
}

pub type LaunchMoveFn = fn(&mut Rng, &Launch, (f64, f64)) -> Option<Launch>;

pub struct Tune {
    pub launch: Launch,
    pub xr: (f64, f64),
    pub mv: LaunchMoveFn,
    /// Staffing moves (staffing.rs): who works the Gold Mines, as part of the launch; None: the save's workers stay.
    pub staff: Option<crate::staffing::StaffMoves>,
}

/// FORTRESS TO THE SITES (4 Dec: on his 02:3x save the search kept the Fortress by the launch, away from the
/// 4 build sites; moved into the free block next to them the 64-run check rose by +2,694, and the search's own score
/// agreed, but a random single move almost never draws "the Fortress into that block"). `fort`: the active Iron
/// Fortress's index (seeds::fortress_of); `p`: the share of trial moves that put it on a random free spot whose range
/// covers every open build site, or when no spot can (sites spread wider than its range: his six upgrades of 4 Dec
/// 18:1x spanned 17 tiles), as many as any spot covers, and more than it covers now (drawn only while some site is out
/// of its range, so a town where it already covers them searches exactly as before); `start`: at the start, the best
/// of up to this many such spots (nearest the sites first) replaces the start's when it scores higher.
#[derive(Clone, Debug)]
pub struct FortMove {
    pub fort: usize,
    pub p: f64,
    pub start: usize,
}

/// FortMove's defaults (layout.py --fort-p / --fort-start; the browser search uses them as they are).
pub const FORT_P: f64 = 0.02;
pub const FORT_START_SPOTS: usize = 32;

/// TRADE MOVES (reach, 7 Dec: his town of 7 Dec is full, 1,200 of 1,200 cells, after he bought a block of 286 forests,
/// slabs and wheat fields that no harvester reaches). A building of several cells can only relocate onto free cells
/// or swap with a building whose spot it fits, so in a full town a Stone Mine (2 x 2) never moves into a block of
/// 1 x 1 tiles; moved there by hand, his six Stone Mines raised the one exact run by 5.0 % (390,503 -> 409,912). The
/// trade: a building of several cells takes a spot whose occupants all lie wholly inside its footprint there, and they
/// move by the same offset into the cells it left (its rotation kept, so the shapes match cell for cell). A harvester
/// or a regrowth booster aims at a tile of its resource (TRADE_AIM of its draws), anything else at a random cell.
/// AnnealOpts.trade_p is the share of trial moves that try one, on a random stream of their own: a draw that finds no
/// trade falls through to the usual move, so 0 searches exactly as before.
/// Off by default (0.0; director, 7 Dec): the regression benchmark (seed 1, 12 towns + his 7 Dec save, one exact run)
/// with 0.05 averaged +0.71 % but town-1741-pickbest fell 1.46 %, past the 1 % tolerance. layout.py --trade-moves 0.05
/// turns it on to measure it again.
pub const TRADE_P: f64 = 0.0;
pub const TRADE_AIM: f64 = 0.8;
/// THE RING FOCUS (ringzero), off: while the current state has ring violations, this share of the usual moves moves one of
/// them (a wrong tile or its harvester) instead of a random building, from its own stream (with none left the walk is the
/// one it was). Off: on his 9 Dec save (8 seeds x 4,000 moves) 0.3 lowered the count on no seed, as without it: every
/// move that would lower it is undone by the edge rule (a pierced slab or tree into the wall rows), and it only spends
/// moves (notes/search-options-off.md).
pub const RING_FOCUS_P: f64 = 0.0;

impl FortMove {
    /// The move for this stage: None without an active Iron Fortress or without an open build site.
    pub fn new(ctx: &crate::score::ScoreCtx, l: &[Bld], p: f64, start: usize) -> Option<FortMove> {
        if p <= 0.0 && start == 0 {
            return None;
        }
        let f = crate::seeds::fortress_of(ctx, l)?;
        if !crate::seeds::sites_of(l).iter().any(|&s| s != f) {
            return None;
        }
        Some(FortMove { fort: f, p: p.max(0.0), start })
    }
}

/// The epochs of a one-run search (AnnealOpts.draw_every), moves: 0 (none) when scores are means of several runs. 500: the
/// best or near the best of 50 to 2,000 on four towns (4 Dec).
pub fn draw_every(_ctx: &crate::score::ScoreCtx) -> u64 {
    // helper aim (4 Dec): the one exact run at the planned aim is the harvest; no confirmations on other stocks
    0
}

/// The game's launch rule inside the search (rules::launch_rule: no red aim preview, the same FirstBounce.ok the final
/// pick drops rows by): ok(gd, layout, launch) is false when the game disables that launch on that layout.
pub type LaunchOk = Box<dyn FnMut(&GameData, &[Bld], &Launch) -> bool>;

/// The launch rule of one anneal: `ok`, and the launch the score uses when the launch is not tuned (tune None), which
/// building moves are checked against then.
pub struct LaunchRule {
    pub ok: LaunchOk,
    pub fixed: Option<Launch>,
}

/// The legal launch nearest `ln` (its order kept): x every 0.05 tile in `xr`, aim every 0.5 degrees in
/// AIM_MIN_DEG..AIM_MAX_DEG, the first that `ok` allows by |dx| in tiles + |da| / 5 degrees (a tile's shift weighs
/// about as much as 5 degrees of aim). None when no launch on that grid is legal.
pub fn nearest_legal(gd: &GameData, l: &[Bld], ln: &Launch, xr: (f64, f64), ok: &mut LaunchOk) -> Option<Launch> {
    use crate::decode::TILE;
    use crate::fdlibm::{atan2, cos, degrees, radians, sin};
    use crate::sim::{AIM_MAX_DEG, AIM_MIN_DEG};
    if ok(gd, l, ln) {
        return Some(ln.clone());
    }
    let a0 = degrees(atan2(ln.aim[1], ln.aim[0]));
    let dxs: Vec<f64> = {
        let lo = ((xr.0 - ln.x) / (0.05 * TILE)).ceil() as i64;
        let hi = ((xr.1 - ln.x) / (0.05 * TILE)).floor() as i64;
        (lo..=hi).map(|k| k as f64 * 0.05).collect()
    };
    let das: Vec<f64> = {
        let lo = ((AIM_MIN_DEG - a0) / 0.5).ceil() as i64;
        let hi = ((AIM_MAX_DEG - a0) / 0.5).floor() as i64;
        (lo..=hi).map(|k| k as f64 * 0.5).collect()
    };
    let mut cand: Vec<(f64, f64, f64)> = Vec::with_capacity(dxs.len() * das.len());
    for &dx in &dxs {
        for &da in &das {
            cand.push((dx.abs() + da.abs() / 5.0, dx, da));
        }
    }
    // ties: the smaller x shift, then the left / lower one (a fixed order: the same answer on every machine)
    cand.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.abs().total_cmp(&b.1.abs())).then(a.1.total_cmp(&b.1)).then(a.2.total_cmp(&b.2)));
    for (_, dx, da) in cand {
        let a = radians(a0 + da);
        let c = Launch { x: ln.x + dx * TILE, aim: [cos(a), sin(a)], order: ln.order.clone(), staff: ln.staff.clone() };
        if ok(gd, l, &c) {
            return Some(c);
        }
    }
    None
}

/// REAIM_TILES / REAIM_DEG: how far the search's re-aim (reaim_near) looks from a launch the game disables: x within
/// this many tiles, aim within this many degrees, on nearest_legal's grid (0.05 tile, 0.5 degrees).
pub const REAIM_TILES: f64 = 3.0;
pub const REAIM_DEG: f64 = 15.0;

/// The (dx tiles, da degrees) offsets reaim_near tries, nearest first (nearest_legal's distance and tie order).
pub fn reaim_offsets() -> Vec<(f64, f64)> {
    let nx = (REAIM_TILES / 0.05).round() as i64;
    let na = (REAIM_DEG / 0.5).round() as i64;
    let mut v: Vec<(f64, f64)> = Vec::new();
    for i in -nx..=nx {
        for j in -na..=na {
            v.push((i as f64 * 0.05, j as f64 * 0.5));
        }
    }
    let d = |o: &(f64, f64)| o.0.abs() + o.1.abs() / 5.0;
    v.sort_by(|a, b| d(a).total_cmp(&d(b)).then(a.0.abs().total_cmp(&b.0.abs())).then(a.0.total_cmp(&b.0)).then(a.1.total_cmp(&b.1)));
    v
}

/// The legal launch nearest `ln` within REAIM_TILES / REAIM_DEG (its order kept), or None: the search's re-aim of a
/// launch a move turned red.
pub fn reaim_near(gd: &GameData, l: &[Bld], ln: &Launch, xr: (f64, f64), offs: &[(f64, f64)], ok: &mut LaunchOk) -> Option<Launch> {
    use crate::decode::TILE;
    use crate::fdlibm::{atan2, cos, degrees, radians, sin};
    use crate::sim::{AIM_MAX_DEG, AIM_MIN_DEG};
    let a0 = degrees(atan2(ln.aim[1], ln.aim[0]));
    for &(dx, da) in offs {
        let x = ln.x + dx * TILE;
        let a = a0 + da;
        if x < xr.0 || x > xr.1 || !(AIM_MIN_DEG..=AIM_MAX_DEG).contains(&a) {
            continue;
        }
        let c = if dx == 0.0 && da == 0.0 {
            ln.clone()
        } else {
            let r = radians(a);
            Launch { x, aim: [cos(r), sin(r)], order: ln.order.clone(), staff: ln.staff.clone() }
        };
        if ok(gd, l, &c) {
            return Some(c);
        }
    }
    None
}

pub struct AnnealOpts {
    pub seed: u32,
    pub iters: Option<u64>,
    pub seconds: Option<f64>,
    pub t0: f64,
    pub t1: f64,
    pub movable: Option<Vec<i64>>,
    pub progress_ms: f64,
    pub abort: Option<std::sync::Arc<std::sync::atomic::AtomicBool>>,
    pub tune: Option<Tune>,
    pub screen: Option<Screen>,
    /// Keep the last this many best states (layout.KEEP_BESTS, for layout.py's final pick); 0: none.
    pub keep_bests: usize,
    /// The repair move (layout.search; score::repair_info).
    pub repair: Option<RepairInfo>,
    /// Also keep the last this many best states with no tile breaking the resource-tile rule (layout.KEEP_CLEAN, for
    /// the final pick; needs Scorer::accepted_dead); 0: none.
    pub keep_clean: usize,
    /// The game's launch rule (rules::launch_rule): a red start launch is re-aimed to the nearest legal one
    /// (nearest_legal); a launch move to a red launch and a building move that turns the current launch red are
    /// re-aimed to the nearest legal launch (reaim_near) or rejected when none is near, so no state the search keeps
    /// has a launch the game disables. When the start's launch is red and no
    /// legal launch exists (or the launch is not tuned), the rule is off for this anneal (`launch_rule_off`).
    pub launch_rule: Option<LaunchRule>,
    /// Ruin-and-recreate moves (zones.rs): None keeps the loop's draws exactly as before (parity with layout.search).
    pub ruin: Option<crate::zones::RuinOpts>,
    /// Re-check the best state on the independent check (Scorer::check) at most every this many iterations, and hand
    /// the check-best back as one more of `bests` (noise study, 3 Dec: the search's 8-run score ranks a packed town's
    /// states differently from the 64-run check). 0: off.
    pub check_every: u64,
    /// FORTRESS TO THE SITES (4 Dec): the Iron Fortress tried on every free spot whose range covers every open build
    /// site, at the start and as an occasional move (FortMove). None: no such move (the loop as before).
    pub fort: Option<FortMove>,
    /// One-run scoring (Scorer::set_draw): walk this many moves on one draw's exact run, then score the best state found on
    /// it and the incumbent on `draw_runs` other draws each (as launched) and keep the better as the next start. 0: off.
    pub draw_every: u64,
    pub draw_runs: u32,
    /// Path-aware moves (one-run scoring; Scorer::path_info): the share of building moves that put a tile still holding
    /// stock (or a Gold Mine below its cap) on a cell the workers' paths cross most (empty, or swapped with a plain
    /// building), or move a building a worker's path dead-ends on. 0: off (the loop's draws as before).
    pub path_p: f64,
    /// Compacting moves (the maintainer's "tighter layouts bounce faster", 4 Dec): the share of building moves that step a
    /// building one cell toward the buildings' centre. 0: off (the loop's draws as before).
    pub compact_p: f64,
    /// Trade moves (TRADE_P): the share of trial moves that try one. 0: off (the loop's draws as before).
    pub trade_p: f64,
    /// Exit moves (EXIT_P): the share of trial moves that take a tile a piercing worker left the town through off the edge.
    pub exit_p: f64,
    /// Held moves (HELD_P): the share of trial moves that try a swap for a worker held gaining nothing.
    pub held_p: f64,
    /// EDGE RULE (seeds::EDGE_HARD): per building, a one-cell slab or tree the crew pierces (seeds::edge_pierced); a trial
    /// move that leaves more of them on wall-side cells than before it is undone before it is scored. Empty: off (the
    /// loop exactly as before).
    pub edge_hard: Vec<bool>,
    /// EDGE RULE DEPTH (ScoreCtx.edge_depth): the rule counts the marked tiles within this many cells of a wall, and those
    /// on the wall-side cells apart: neither count may rise. 1: the wall-side cells only.
    pub edge_depth: i64,
    /// NO RESOURCE TILE INSIDE THE CLUSTER (enclosed.rs; ScoreCtx.enclosed): a trial move after which more resource tiles
    /// stand outside the field (closed in by buildings) than before it is undone before it is scored. false: off (the loop
    /// exactly as before).
    pub enclosed: bool,
    /// EVERY HARVESTER NEXT TO ITS RESOURCE (reach.rs; ScoreCtx.reach): per building, reach::marks (+r a ruled harvester of
    /// r, -r a built tile of r); a trial move after which more harvesters have no tile of their resource in range than before
    /// is undone before it is scored. Empty: off (the loop exactly as before).
    pub reach: crate::reach::Marks,
    /// SHORT CLOCK FIRST (ScoreCtx.clock_scale; optimal, 7 Dec): a search whose scorer starts on a share of the harvest
    /// clock goes on on the game's own clock, from the short clock's best state, once this share of its budget is spent
    /// (Scorer::set_clock(1)). 0 (the default) or 1: no switch. Measured on his 7 Dec town (60,000 moves a seed): on
    /// half the clock the search reached 613,657 against 634,508 for the search on the whole clock, and that layout on
    /// the whole clock had every statue and 88 % of the stone by 40 s (the whole-clock pick: 45 %), but scored 612,839
    /// there: what the short clock leaves on the table (the Gold Mines' last hits, the houses' bonuses) is what the rest
    /// of the budget on the real clock is for.
    pub clock_until: f64,
    /// WEDGE LOCK (zones::wedge_lock): the wedge building never moves and every launch the search tries stays in its
    /// wedge (a step out of it is rejected, and a re-aim that leaves it too). None: as before.
    pub lock: Option<crate::zones::WedgeLock>,
    /// TIDY FOCUS (tidy.rs): ids half the draws move first (a swap or a relocation of one of them), and half the trade
    /// moves aim at; empty (every other search): the draws as before, the random streams untouched.
    pub focus: Vec<i64>,
    /// Diagnostics: the ids whose trial moves are printed on stderr (with BXP_TRACE_IDS); empty: none.
    pub trace: Vec<i64>,
    /// VALUE PAIRS (tidy.rs): (id, partner ids cheapest first); a share of the draws swaps one with one of its cheapest.
    /// Empty (every other search): the draws as before, the random stream untouched.
    pub pairs: Vec<(i64, Vec<i64>)>,
}

impl Default for AnnealOpts {
    fn default() -> Self {
        AnnealOpts { seed: 1, iters: None, seconds: None, t0: 30.0, t1: 0.3, movable: None, progress_ms: 250.0, abort: None, tune: None, screen: None, keep_bests: 0, repair: None, keep_clean: 0, launch_rule: None, ruin: None, check_every: 0, draw_every: 0, draw_runs: 16, path_p: 0.0, compact_p: 0.0, fort: None, trade_p: 0.0 , exit_p: EXIT_P, held_p: HELD_P, edge_hard: vec![], edge_depth: 1, enclosed: false, reach: crate::reach::Marks::default(), clock_until: 0.0, lock: None, focus: vec![], trace: vec![], pairs: vec![]}
    }
}

#[derive(Clone, Debug)]
pub struct AnnealProgress {
    pub iters: u64,
    pub best: f64,
    pub current: f64,
    pub elapsed_ms: f64,
    pub temperature: f64,
    /// single harvests simulated since this anneal started (scripted aim: a few per layout tried; by hand: a spread)
    pub harvests: u64,
    /// ids of the buildings the best layout so far has moved or turned from the save
    pub changed: Vec<i64>,
    /// the best layout so far and its launch, when it changed since the last report that carried one (the first report
    /// carries the start). A caller that stops the search from outside keeps it (the website's Stop).
    pub found: Option<(Vec<Bld>, Option<Launch>)>,
}

pub struct AnnealResult {
    pub layout: Vec<Bld>,
    pub score: f64,
    pub iters: u64,
    pub elapsed_ms: f64,
    pub moves_per_sec: f64,
    pub launch: Option<Launch>,
    /// Simulated runs asked for / reused, and trials the screen rejected out of those scored.
    pub harvest: Option<HarvestStats>,
    pub screened: u64,
    pub full_evals: u64,
    /// The last keep_bests best states (layout, score, launch), oldest first, the start included; then the last
    /// keep_clean rule-clean best states (layout.search's bests + clean).
    pub bests: Vec<(Vec<Bld>, f64, Option<Launch>)>,
    /// The launch rule's work: trials that met a red launch (a launch move to one, or a building move turning the
    /// launch red; re-aimed to the nearest legal launch when one is near, else rejected),
    /// whether it re-aimed the start's launch, and whether it was off (a red start with no legal launch to re-aim to).
    pub red_rejected: u64,
    /// WEDGE LOCK: trial moves undone because the first worker no longer reached top speed in time.
    pub wedge_rejected: u64,
    /// EDGE RULE: trial moves undone because they put one more pierced slab or tree on a wall-side cell.
    pub edge_rejected: u64,
    /// ENCLOSED RULE: trial moves undone because they closed one more resource tile in.
    pub enclosed_rejected: u64,
    /// REACH RULE: trial moves undone because one more harvester was left with nothing of its resource in range.
    pub reach_rejected: u64,
    /// THE RING RULE (reach.rs): trial moves undone because a harvester's range would hold one more tile of another resource.
    pub ring_rejected: u64,
    /// THE RING RULE FIRST (ringzero): trial moves kept only because they lowered the ring count (the score alone would
    /// have undone them).
    pub ring_forced: u64,
    /// Trial moves that would have lowered the ring count but another rule undid: the edge rule, the reach rule, the
    /// spacing, the enclosed rule, the wedge lock, the launch rule.
    pub ring_blocked: [u64; 6],
    /// trial moves undone by the ring rule's spacing (two harvesters of one type sharing more ring cells)
    pub space_rejected: u64,
    pub start_reaimed: bool,
    pub launch_rule_off: bool,
    /// How many of bests are the rule-clean ones (at the end).
    pub clean: usize,
    /// Ruin-and-recreate trials made and accepted, block moves made and accepted (0 without AnnealOpts.ruin).
    pub ruin: [u64; 4],
    /// Staffing moves tried and accepted (staffing.rs).
    pub staff_moves: [u64; 2],
    /// Checks made with check_every, and the check-best's check score (None: off or never checked).
    pub checks: (u64, Option<f64>),
    /// FortMove: [the start moved the Fortress (0/1), occasional moves tried, accepted, draws that found no spot].
    pub fort: [u64; 4],
    /// Path-aware moves made and accepted, and the traced runs they read (0 without AnnealOpts.path_p).
    pub path: [u64; 3],
    /// Trade moves made, accepted, and draws that found no trade (0 without AnnealOpts.trade_p).
    pub trade: [u64; 3],
    /// Exit moves made and accepted, and the draws that found no worker leaving (0 without AnnealOpts.exit_p).
    pub exit: [u64; 3],
    /// Held moves made and accepted, and the draws that found no held worker to try a swap for (0 without AnnealOpts.held_p).
    pub held: [u64; 3],
    /// The trial move at which the search went from the short clock to the game's (AnnealOpts.clock_until; 0: never).
    pub clock_at: u64,
}

/// Buildings b wants to be near (layout.partners).
pub fn partners(gd: &GameData, bi: usize, l: &[Bld]) -> Vec<usize> {
    let b = &l[bi];
    let ro = gd.roles(&b.ty);
    let mut out = Vec::new();
    for (oi, o) in l.iter().enumerate() {
        if oi == bi {
            continue;
        }
        let rr = gd.roles(&o.ty);
        let res = rr.resource.clone();
        let c1 = ro.harvest.as_ref().map(|h| res.as_deref() == Some(h.0.as_str())).unwrap_or(false);
        let c2 = ro.has_regrow && res == ro.regrow;
        let c3 = ro.has_resource
            && (rr.harvest.as_ref().map(|h| Some(h.0.as_str()) == ro.resource.as_deref()).unwrap_or(false) || rr.regrow == ro.resource);
        let c4 = ro.aura == Some(crate::gamedata::Aura::House) && rr.cat.as_deref() == Some("kHousing");
        let c5 = ro.cat.as_deref() == Some("kHousing") && rr.aura == Some(crate::gamedata::Aura::House);
        if c1 || c2 || c3 || c4 || c5 {
            out.push(oi);
        }
    }
    out
}

/// WEDGE LOCK: on l, `launch` no longer gets the first worker (within the lock's limit) or the whole crew (within its
/// limit_all) to top speed. false when the scorer cannot fly it (the check is then off).
fn wedge_out(scorer: &mut dyn Scorer, l: &[Bld], launch: &Launch, k: &crate::zones::WedgeLock) -> bool {
    scorer.wedge_t100(l, launch, k.limit_all + 0.01).is_some_and(|(first, all)| !(0.0..=k.limit).contains(&first) || !(0.0..=k.limit_all).contains(&all))
}

/// Milliseconds on a monotonic clock (performance.now / Date.now in WebAssembly).
pub fn now_ms() -> f64 {
    #[cfg(target_arch = "wasm32")]
    {
        js_sys::Date::now()
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        use std::sync::OnceLock;
        use std::time::Instant;
        static T0: OnceLock<Instant> = OnceLock::new();
        T0.get_or_init(Instant::now).elapsed().as_secs_f64() * 1000.0
    }
}

/// Whether swapping a and b leaves the town as it was, up to building ids: two resource tiles alike in type, level,
/// state and rotation. Only resource tiles: a workstation's worker (Launch.staff, the save's WorkerChar) and a Gatherer's
/// Hut's aim are kept by building id, so two alike Gold Mines, one staffed, are a different town after a swap (review of
/// #347), and so is a scaffold's saved build progress (not skipped either). A tile's stock is kept by id too; such swaps
/// change the score in under 1 % of cases (mltest).
fn same_kind(gd: &GameData, a: &Bld, b: &Bld) -> bool {
    a.ty == b.ty && a.lvl == b.lvl && a.state == b.state && a.planned == b.planned && a.rot == b.rot
        && gd.roles(&a.ty).has_resource && !crate::economy::needs_bp(&a.state)
}

/// Simulated annealing from `start` over the owned `tiles`; `base` is the save's town (the "back home" move).
#[allow(clippy::type_complexity)]
pub fn anneal<'s>(
    gd: &GameData,
    start: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    make_scorer: &mut dyn FnMut(&[Bld]) -> Box<dyn Scorer + 's>,
    opts: AnnealOpts,
    on_progress: &mut dyn FnMut(&AnnealProgress),
) -> AnnealResult {
    let (t0, t1) = (opts.t0, opts.t1);
    assert!(opts.iters.is_some() || opts.seconds.is_some(), "anneal: give iters, seconds or both");
    let mut cur: Vec<Bld> = start.to_vec();
    let mut scorer = make_scorer(&cur);
    let mut rnd = Rng::new(opts.seed);
    // staffing moves draw from a stream of their own: the layout and launch moves draw exactly as without them
    let mut srnd = Rng::new(opts.seed ^ 0x5741_4646);
    let mut tl: Vec<i64> = tiles.iter().copied().collect();
    tl.sort_by(|a, b| tx(*a).cmp(&tx(*b)).then(ty(*a).cmp(&ty(*b))));
    let lock = opts.lock.clone();
    let mut wedge_rejected = 0u64;
    let mut edge_rejected = 0u64;
    let fixed_w: Vec<usize> = lock.as_ref().map(|k| k.fixed.clone()).unwrap_or_default();
    let locked = |i: usize| fixed_w.contains(&i);
    let mov: Vec<usize> = (0..cur.len()).filter(|&i| !locked(i) && opts.movable.as_ref().map(|m| m.contains(&cur[i].id)).unwrap_or(true)).collect();
    let mut trace_ids: Vec<i64> = std::env::var("BXP_TRACE_IDS")
        .ok()
        .map(|v| v.split(',').filter_map(|x| x.trim().parse().ok()).collect())
        .unwrap_or_default();
    trace_ids.extend(opts.trace.iter().copied());
    let focus_ix: Vec<usize> = mov.iter().copied().filter(|&k| opts.focus.contains(&cur[k].id)).collect();
    let ix_of = |id: i64| mov.iter().copied().find(|&k| cur[k].id == id);
    let pairs_ix: Vec<(usize, Vec<usize>)> = opts
        .pairs
        .iter()
        .filter_map(|(a, ps)| {
            let a = ix_of(*a)?;
            let ps: Vec<usize> = ps.iter().filter_map(|p| ix_of(*p)).collect();
            (!ps.is_empty()).then_some((a, ps))
        })
        .collect();
    let part: Vec<Vec<usize>> = (0..cur.len()).map(|i| partners(gd, i, &cur)).collect();
    let home: FxHashMap<i64, (i64, i64)> = base.iter().map(|b| (b.id, (b.x, b.y))).collect();
    let saved: FxHashMap<i64, (i64, i64, i64)> = base.iter().map(|b| (b.id, (b.x, b.y, b.rot))).collect();
    let h0 = sim_count();
    let changed_of = |l: &[Bld]| -> Vec<i64> {
        l.iter().filter(|q| saved.get(&q.id).map(|o| *o != (q.x, q.y, q.rot)).unwrap_or(false)).map(|q| q.id).collect()
    };
    let tix: Vec<usize> = cur.iter().map(|b| gd.tix(&b.ty).expect("unknown building type")).collect();
    let drot: Vec<Vec<i64>> = tix.iter().map(|&t| gd.def_ix(t).distinct.clone()).collect();

    let (mut minx, mut miny, mut maxx, mut maxy) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
    for &k in tiles {
        minx = minx.min(tx(k));
        maxx = maxx.max(tx(k));
        miny = miny.min(ty(k));
        maxy = maxy.max(ty(k));
    }
    let (gx0, gy0) = (minx - 1, miny - 1);
    let (wd, hd) = (maxx - gx0 + 2, maxy - gy0 + 2);
    let mut is_tile = vec![0u8; (wd * hd) as usize];
    for &k in tiles {
        is_tile[((ty(k) - gy0) * wd + (tx(k) - gx0)) as usize] = 1;
    }
    let mut owner = vec![-1i32; (wd * hd) as usize];
    let mut mask_cache: FxHashMap<(usize, i64, i64, i64), Option<std::rc::Rc<Vec<usize>>>> = FxHashMap::default();
    let mut mask = |t: usize, x: i64, y: i64, rot: i64| -> Option<std::rc::Rc<Vec<usize>>> {
        mask_cache
            .entry((t, x, y, rot))
            .or_insert_with(|| {
                let fp = &gd.def_ix(t).fp[rot.rem_euclid(4) as usize].cells;
                let mut m = Vec::with_capacity(fp.len());
                for (a, c) in fp {
                    let cx = x + a - gx0;
                    let cy = y + c - gy0;
                    if cx < 0 || cy < 0 || cx >= wd || cy >= hd || is_tile[(cy * wd + cx) as usize] == 0 {
                        return None;
                    }
                    m.push((cy * wd + cx) as usize);
                }
                Some(std::rc::Rc::new(m))
            })
            .clone()
    };
    let mut cm: Vec<Option<std::rc::Rc<Vec<usize>>>> = (0..cur.len()).map(|i| mask(tix[i], cur[i].x, cur[i].y, cur[i].rot)).collect();
    for (i, b) in cur.iter().enumerate() {
        match &cm[i] {
            Some(m) => m.iter().for_each(|&c| owner[c] = i as i32),
            None => {
                for (x, y) in cells_of(gd, b) {
                    if tiles.contains(&tkey(x, y)) {
                        owner[((y - gy0) * wd + (x - gx0)) as usize] = i as i32;
                    }
                }
            }
        }
    }
    // NO RESOURCE TILE INSIDE THE CLUSTER (enclosed.rs): the field test on this loop's own grid, and the current state's count
    let enc_res: Vec<bool> = if opts.enclosed { crate::enclosed::res_of(gd, &cur) } else { vec![] };
    let mut enc_field = opts.enclosed.then(|| crate::enclosed::Field::new(tiles));
    let mut enc_cur: usize = enc_field.as_mut().map(|f| f.inside_owner(&owner, &enc_res)).unwrap_or(0);
    let mut enclosed_rejected = 0u64;
    // EVERY HARVESTER NEXT TO ITS RESOURCE (reach.rs): the current state's stranded harvesters
    let reach_on = crate::reach::active(&opts.reach) && opts.reach.res.len() == cur.len();
    let mut reach_cur: usize = if reach_on { crate::reach::count(gd, &cur, tiles, &opts.reach) } else { 0 };
    let mut reach_rejected = 0u64;
    // THE RING RULE (reach.rs): the current state's ring violations (a harvester's range holding another resource's tile)
    let ring_on = reach_on && opts.reach.ring;
    let mut ring_cur: usize = if ring_on { crate::reach::ring_count(gd, &cur, &opts.reach) } else { 0 };
    let mut ring_rejected = 0u64;
    // THE RING RULE FIRST (ringzero; 9 Dec 12:5x: a hard 0 even when it costs score): the count ranks before the
    // score. A move that lowers it is kept whatever its score, the best state is the one with the fewest, then the highest
    // score (ring_best: its count), and the kept bests the pick screens are only those with the best's count.
    let mut ring_best = ring_cur;
    let mut ring_forced = 0u64;
    // trial moves that would have lowered the ring count, undone by another rule: edge, reach, spacing, enclosed, wedge, launch
    let mut ring_blocked = [0u64; 6];
    // THE RING RULE'S SPACING (reach.rs): the current state's ring cells shared by two harvesters of one type
    let space_on = ring_on && opts.reach.space;
    let mut space_cur: usize = if space_on { crate::reach::shared_count(gd, &cur, tiles, &opts.reach) } else { 0 };
    let mut space_rejected = 0u64;
    let fits = |owner: &[i32], m: &[usize], a: usize, b: i64, extra: Option<&[usize]>| -> bool {
        for &c in m {
            let o = owner[c];
            if o != -1 && o != a as i32 && o as i64 != b {
                return false;
            }
            if let Some(e) = extra {
                if e.contains(&c) {
                    return false;
                }
            }
        }
        true
    };
    fn lift(owner: &mut [i32], cm: &[Option<std::rc::Rc<Vec<usize>>>], i: usize) {
        if let Some(m) = &cm[i] {
            for &c in m.iter() {
                if owner[c] == i as i32 {
                    owner[c] = -1;
                }
            }
        }
    }
    fn drop_(owner: &mut [i32], cm: &[Option<std::rc::Rc<Vec<usize>>>], i: usize) {
        if let Some(m) = &cm[i] {
            for &c in m.iter() {
                owner[c] = i as i32;
            }
        }
    }

    let rep_info = opts.repair.as_ref();
    let pairs: &[(usize, Vec<usize>)] = rep_info.map(|r| &r.pairs[..]).unwrap_or(&[]);
    let btiles: &[usize] = rep_info.map(|r| &r.btiles[..]).unwrap_or(&[]);
    let thr_hit = rep_info.map(|r| r.thr_hit).unwrap_or(0.0);
    let thr_b = rep_info.map(|r| r.thr_b).unwrap_or(0.0);
    let hs_of: FxHashMap<usize, Vec<usize>> = pairs.iter().cloned().collect();
    let mov_t: Vec<bool> = (0..cur.len()).map(|i| !locked(i) && opts.movable.as_ref().map(|m| m.contains(&cur[i].id)).unwrap_or(true)).collect();
    let tmpl: Option<Bld> = cur.first().cloned();
    let probe = |t: &str, x: i64, y: i64, rot: i64| -> Bld {
        let mut b = tmpl.clone().unwrap();
        b.id = 0;
        b.ty = t.to_string();
        b.x = x;
        b.y = y;
        b.rot = rot;
        b.lvl = 0;
        b.state = "kNormal".to_string();
        b.planned = false;
        b
    };
    let tune = opts.tune;
    let ruin = opts.ruin;
    let mut n_ruin = [0u64; 4];
    let mut n_staff = [0u64; 2]; // staffing moves tried, accepted
    let mut launch: Option<Launch> = tune.as_ref().map(|t| t.launch.clone());
    // the game's launch rule: start from a legal launch, or switch the rule off when there is none to be had
    let mut rule: Option<LaunchOk> = None;
    let mut rule_fixed: Option<Launch> = None;
    let (mut red_rejected, mut start_reaimed, mut launch_rule_off) = (0u64, false, false);
    if let Some(mut lr) = opts.launch_rule {
        match (&tune, &launch) {
            (Some(t), Some(l0)) => match nearest_legal(gd, &cur, l0, t.xr, &mut lr.ok) {
                Some(nl) => {
                    start_reaimed = nl.x != l0.x || nl.aim != l0.aim;
                    launch = Some(nl);
                    rule = Some(lr.ok);
                }
                None => launch_rule_off = true,
            },
            _ => match lr.fixed {
                Some(f) if (lr.ok)(gd, &cur, &f) => {
                    rule = Some(lr.ok);
                    rule_fixed = Some(f);
                }
                _ => launch_rule_off = true,
            },
        }
    }
    let offs: Vec<(f64, f64)> = if rule.is_some() && tune.is_some() { reaim_offsets() } else { Vec::new() };
    if let Some(l) = &launch {
        scorer.set_launch(l);
    }
    let mut cur_s = scorer.total(&cur, None);
    scorer.accept();
    let screen = if scorer.can_screen() { opts.screen.clone() } else { None };
    let mut cur_scr = match &screen {
        Some(sc) => scorer.total(&cur, Some(&sc.runs)),
        None => 0.0,
    };
    let mut errs: Vec<f64> = Vec::new();
    let (mut n_scr, mut n_full) = (0u64, 0u64);
    let rerun = |s: &dyn Scorer| s.harvest_stats().map(|h| h.runs - h.reused).unwrap_or(0);
    // Score the trial state: (accept, score, screen score); with the screen a trial may be rejected on its screen.
    let mut judge = |scorer: &mut Box<dyn Scorer + 's>,
                     cur: &[Bld],
                     rnd: &mut Rng,
                     temp: f64,
                     cur_s: f64,
                     cur_scr: f64|
     -> (bool, f64, f64) {
        let sc = match &screen {
            None => {
                let s = scorer.total(cur, None);
                return (s >= cur_s || rnd.random() < ((s - cur_s) / temp).exp(), s, 0.0);
            }
            Some(sc) => sc,
        };
        let u = rnd.random();
        let thr = if u > 0.0 { cur_s + temp * u.ln() } else { f64::NEG_INFINITY };
        let before = rerun(scorer.as_ref());
        let s3 = scorer.total(cur, Some(&sc.runs));
        let changed = rerun(scorer.as_ref()) > before || s3 != cur_scr;
        if errs.len() >= sc.cal {
            let w = &errs[errs.len().saturating_sub(400)..];
            let mut q = 0.0;
            for e in w {
                q += e * e;
            }
            let margin = sc.z * (q / w.len() as f64).sqrt();
            if cur_s + (s3 - cur_scr) < thr.min(cur_s) - margin {
                n_scr += 1;
                return (false, f64::NAN, s3);
            }
        }
        let s = scorer.total(cur, None);
        n_full += 1;
        if changed {
            errs.push((s - cur_s) - (s3 - cur_scr));
        }
        (s >= cur_s || s >= thr, s, s3)
    };
    let mut best = cur.clone();
    let mut best_s = cur_s;
    let mut best_l = launch.clone();
    // whether the current state (score s) beats the best: fewer ring violations, or as few and a higher score
    macro_rules! beats_best {
        ($s:expr) => {
            (ring_on && ring_cur < ring_best) || ((!ring_on || ring_cur <= ring_best) && $s > best_s)
        };
    }
    let keep = opts.keep_bests;
    let mut bests: Vec<(Vec<Bld>, f64, Option<Launch>)> = Vec::new();
    let keep_best = |bests: &mut Vec<(Vec<Bld>, f64, Option<Launch>)>, b: &[Bld], s: f64, l: &Option<Launch>| {
        if keep > 0 {
            bests.push((b.to_vec(), s, l.clone()));
            if bests.len() > keep {
                bests.remove(0);
            }
        }
    };
    keep_best(&mut bests, &best, best_s, &best_l);
    // the last keep_clean best states with no tile breaking the rule (layout.search keep_clean)
    let keep_c = opts.keep_clean;
    let mut clean: Vec<(Vec<Bld>, f64, Option<Launch>)> = Vec::new();
    let mut clean_s = f64::NEG_INFINITY;
    // (THE RING RULE FIRST: the bar is the best score at the fewest ring violations so far; a state with fewer starts it
    // again, or a move kept for the count alone would leave no clean state above the old bar: review of #424)
    let mut clean_ring = usize::MAX;
    let mut keep_clean = |scorer: &dyn Scorer, cur: &[Bld], s: f64, l: &Option<Launch>, ring: usize| {
        if ring < clean_ring {
            clean_ring = ring;
            clean_s = f64::NEG_INFINITY;
        }
        if keep_c > 0 && scorer.accepted_dead() == Some(0) && ring <= clean_ring && s > clean_s {
            clean_s = s;
            clean.push((cur.to_vec(), s, l.clone()));
            if clean.len() > keep_c {
                clean.remove(0);
            }
        }
    };
    keep_clean(scorer.as_ref(), &cur, cur_s, &launch, ring_cur);
    // FORTRESS TO THE SITES (FortMove): the open build sites, how many the Fortress covers, and the free spots (every
    // cell a tile and empty, or its own) where it would cover the most of them: all when some spot can, else as many
    // as any spot can (4 Dec 18:1x: his six upgrades spanned x 0..17, no spot covered all six, and the move never
    // fired at all)
    let fort = opts.fort.clone().filter(|fm| fm.fort < cur.len() && mov_t[fm.fort]);
    let fsites: Vec<usize> = if fort.is_some() {
        // (an upgrading Fortress is not its own site: it cannot bounce build points into itself; layout.py's
        // economy.fortress_hub skips it the same way)
        let f = fort.as_ref().map(|fm| fm.fort).unwrap_or(usize::MAX);
        (0..cur.len()).filter(|&k| k != f && !cur[k].planned && crate::economy::needs_bp(&cur[k].state)).collect()
    } else {
        Vec::new()
    };
    let covered = |cur: &[Bld], fb: &Bld| fsites.iter().filter(|&&s| in_range(gd, fb, &cur[s])).count();
    let covers = |cur: &[Bld], f: usize| covered(cur, &cur[f]) == fsites.len();
    // the spots covering more open sites than the Fortress covers now, keeping only those that cover the most
    let fort_spots = |cur: &[Bld],
                      owner: &[i32],
                      mask: &mut dyn FnMut(usize, i64, i64, i64) -> Option<Rc<Vec<usize>>>,
                      f: usize|
     -> Vec<(i64, i64, i64)> {
        let mut out = Vec::new();
        let mut most = covered(cur, &cur[f]) + 1;
        let mut fb = cur[f].clone();
        for &k in &tl {
            let (x, y) = (tx(k), ty(k));
            for &r in &drot[f] {
                if (x, y, r) == (cur[f].x, cur[f].y, cur[f].rot) {
                    continue;
                }
                match mask(tix[f], x, y, r) {
                    Some(m) if fits(owner, &m, f, -1, None) => {}
                    _ => continue,
                }
                fb.x = x;
                fb.y = y;
                fb.rot = r;
                let c = covered(cur, &fb);
                if c > most {
                    most = c;
                    out.clear();
                }
                if c == most {
                    out.push((x, y, r));
                }
            }
        }
        out
    };
    // the clock starts before the Fortress's start trials, so they count against a --seconds / browser budget
    let t_start = now_ms();
    let mut n_fort = [0u64; 4];
    let mut n_fort_full = 0u64; // the start trials' full evaluations (judge holds n_full)
    let mut frnd = Rng::new(opts.seed ^ 0x5f07_7a11);
    // TRADE MOVES: the movable buildings of several cells, each with the movable tiles of the resource it harvests or
    // boosts (empty: it aims at a random cell); their own stream
    let mut trnd = Rng::new(opts.seed ^ 0x7ade_0b1d);
    let mut n_trade = [0u64; 3];
    // exit moves: their own stream too
    let mut xrnd = Rng::new(opts.seed ^ 0x0e71_7ed9);
    let mut n_exit = [0u64; 3];
    let mut hrnd = Rng::new(opts.seed ^ 0x4e1d_3a07);
    let mut n_held = [0u64; 3];
    let mut grnd = Rng::new(opts.seed ^ 0x2196_0c0f);
    let mut hinfo: Option<(u64, Option<std::rc::Rc<Vec<(usize, usize)>>>)> = None;
    let trade_c: Vec<(usize, Vec<usize>)> = if opts.trade_p > 0.0 {
        (0..cur.len())
            .filter(|&i| mov_t[i] && gd.def_ix(tix[i]).fp[cur[i].rot.rem_euclid(4) as usize].cells.len() > 1)
            .map(|i| {
                let ro = gd.roles(&cur[i].ty);
                let want = ro.harvest.as_ref().map(|h| h.0.clone()).or_else(|| ro.regrow.clone());
                let ts = match want {
                    Some(r) => (0..cur.len())
                        .filter(|&j| mov_t[j] && gd.roles(&cur[j].ty).has_resource && gd.roles(&cur[j].ty).resource.as_deref() == Some(r.as_str()))
                        .collect(),
                    None => Vec::new(),
                };
                (i, ts)
            })
            .collect()
    } else {
        Vec::new()
    };
    if let Some(fm) = &fort {
        let f = fm.fort;
        if fm.start > 0 && !locked(f) && !covers(&cur, f) {
            let mut spots = fort_spots(&cur, &owner, &mut mask, f);
            let n = fsites.len().max(1) as f64;
            let sx = fsites.iter().map(|&s| cur[s].x as f64).sum::<f64>() / n;
            let sy = fsites.iter().map(|&s| cur[s].y as f64).sum::<f64>() / n;
            let d = |p: &(i64, i64, i64)| (p.0 as f64 - sx).abs() + (p.1 as f64 - sy).abs();
            spots.sort_by(|a, b| d(a).partial_cmp(&d(b)).unwrap().then(a.cmp(b)));
            spots.truncate(fm.start);
            let home = (cur[f].x, cur[f].y, cur[f].rot);
            let mut put = |cur: &mut [Bld], owner: &mut [i32], cm: &mut [Option<Rc<Vec<usize>>>], p: (i64, i64, i64)| {
                lift(owner, cm, f);
                cur[f].x = p.0;
                cur[f].y = p.1;
                cur[f].rot = p.2;
                cm[f] = mask(tix[f], p.0, p.1, p.2);
                drop_(owner, cm, f);
            };
            let mut top: Option<((i64, i64, i64), f64)> = None;
            for &sp in &spots {
                if opts.abort.as_ref().map(|a| a.load(std::sync::atomic::Ordering::Relaxed)).unwrap_or(false) {
                    break;
                }
                // (a --seconds / browser budget ends the trials too: they count against it)
                if opts.seconds.map(|sec| now_ms() - t_start > sec * 1000.0).unwrap_or(false) {
                    break;
                }
                put(&mut cur, &mut owner, &mut cm, sp);
                n_fort_full += 1;
                scorer.update(&cur, &[f]);
                let s = scorer.total(&cur, None);
                if top.map(|t| s > t.1).unwrap_or(true) {
                    top = Some((sp, s));
                }
                put(&mut cur, &mut owner, &mut cm, home);
                scorer.update(&cur, &[f]);
            }
            if let Some((sp, s)) = top {
                if s > cur_s {
                    put(&mut cur, &mut owner, &mut cm, sp);
                    scorer.update(&cur, &[f]);
                }
                // the guard (pocket_guard): a spot that traps a worker is no start, since the walk (and one-run scoring's
                // epoch incumbent) would begin from it; the start stays where it was
                // ... and under the WEDGE LOCK a spot after which the first worker no longer reaches top speed in time
                let unwedged = s > cur_s
                    && lock.as_ref().zip(launch.as_ref()).is_some_and(|(k, ln)| wedge_out(scorer.as_mut(), &cur, ln, k));
                if unwedged {
                    wedge_rejected += 1;
                }
                // ... and a spot that closes a resource tile in (ENCLOSED RULE)
                let closed = s > cur_s && enc_field.as_mut().is_some_and(|f| f.inside_owner(&owner, &enc_res) > enc_cur);
                if closed {
                    enclosed_rejected += 1;
                }
                // ... and a spot that leaves one more harvester with nothing of its resource in range (REACH RULE)
                let strands = s > cur_s && reach_on && opts.reach.res[f] != 0 && crate::reach::count(gd, &cur, tiles, &opts.reach) > reach_cur;
                if strands {
                    reach_rejected += 1;
                }
                // ... and a spot that puts one more tile of another resource in a harvester's range (RING RULE)
                let ringed = s > cur_s && !strands && ring_on && opts.reach.res[f] != 0 && crate::reach::ring_count(gd, &cur, &opts.reach) > ring_cur;
                if ringed {
                    ring_rejected += 1;
                }
                // ... and a spot whose ring shares more cells with a harvester of its type (THE SPACING)
                let spaced = s > cur_s && !strands && !ringed && space_on && opts.reach.res[f] > 0 && crate::reach::shared_count(gd, &cur, tiles, &opts.reach) > space_cur;
                if spaced {
                    space_rejected += 1;
                }
                if s > cur_s && (unwedged || closed || strands || ringed || spaced || scorer.traps(&cur, launch.as_ref())) {
                    put(&mut cur, &mut owner, &mut cm, home);
                    scorer.update(&cur, &[f]);
                } else if s > cur_s {
                    cur_s = scorer.total(&cur, None);
                    scorer.accept();
                    if let Some(sc) = &screen {
                        cur_scr = scorer.total(&cur, Some(&sc.runs));
                    }
                    n_fort[0] = 1;
                    if let Some(f) = enc_field.as_mut() {
                        enc_cur = f.inside_owner(&owner, &enc_res);
                    }
                    if reach_on {
                        reach_cur = crate::reach::count(gd, &cur, tiles, &opts.reach);
                    }
                    if ring_on {
                        ring_cur = crate::reach::ring_count(gd, &cur, &opts.reach);
                    }
                    if space_on {
                        space_cur = crate::reach::shared_count(gd, &cur, tiles, &opts.reach);
                    }
                    keep_clean(scorer.as_ref(), &cur, cur_s, &launch, ring_cur);
                    if beats_best!(cur_s) {
                        ring_best = ring_cur;
                        best_s = cur_s;
                        best = cur.clone();
                        best_l = launch.clone();
                        keep_best(&mut bests, &best, best_s, &best_l);
                    }
                }
            }
        }
    }
    let every = opts.progress_ms;
    let mut last_report = 0.0;
    let mut sent_best = f64::NAN; // best_s of the last report that carried the layout
    let mut i: u64 = 0;
    // check_every: the check-best state (layout, check score, search score, launch)
    let mut cbest: Option<(Vec<Bld>, f64, f64, Option<Launch>)> = None;
    let (mut n_checks, mut last_check, mut checked_s) = (0u64, 0u64, f64::NAN);
    let check_best = |scorer: &mut Box<dyn Scorer + 's>, b: &[Bld], s: f64, l: &Option<Launch>,
                      cbest: &mut Option<(Vec<Bld>, f64, f64, Option<Launch>)>, n: &mut u64| {
        if let Some(c) = scorer.check(b, base, l.as_ref()) {
            *n += 1;
            if cbest.as_ref().map(|x| c > x.1).unwrap_or(true) {
                *cbest = Some((b.to_vec(), c, s, l.clone()));
            }
        }
    };
    // one-run scoring (AnnealOpts.draw_every): the incumbent state, the sum and count of its as-launched scores, the draws used
    let epochs = opts.draw_every > 0 && scorer.set_draw(0);
    let mut inc: (Vec<Bld>, Option<Launch>) = (cur.clone(), launch.clone());
    let (mut inc_sum, mut inc_n, mut draw, mut ep_end) = (0.0f64, 0u32, 1u32, opts.draw_every);
    if epochs {
        bests.clear(); // (the start's one-run score is no as-launched score)
    }
    // put the walk on another state: its buildings, launch and occupancy (the scorer told of every building that moved)
    macro_rules! go_to {
        ($b:expr, $l:expr) => {{
            let (b, l): (&Vec<Bld>, &Option<Launch>) = ($b, $l);
            let ch: Vec<usize> = (0..cur.len()).filter(|&k| (cur[k].x, cur[k].y, cur[k].rot) != (b[k].x, b[k].y, b[k].rot)).collect();
            for &k in &ch {
                lift(&mut owner, &cm, k);
            }
            for &k in &ch {
                (cur[k].x, cur[k].y, cur[k].rot) = (b[k].x, b[k].y, b[k].rot);
                cm[k] = mask(tix[k], cur[k].x, cur[k].y, cur[k].rot);
            }
            for &k in &ch {
                drop_(&mut owner, &cm, k);
            }
            launch = l.clone();
            if let Some(nl) = &launch {
                scorer.set_launch(nl);
            }
            scorer.update(&cur, &ch);
            if let Some(f) = enc_field.as_mut() {
                enc_cur = f.inside_owner(&owner, &enc_res);
            }
            if reach_on {
                reach_cur = crate::reach::count(gd, &cur, tiles, &opts.reach);
            }
            if ring_on {
                ring_cur = crate::reach::ring_count(gd, &cur, &opts.reach);
            }
            if space_on {
                space_cur = crate::reach::shared_count(gd, &cur, tiles, &opts.reach);
            }
        }};
    }
    // the end of an epoch: the epoch's best state against the incumbent, each on the same fresh draws
    macro_rules! epoch {
        () => {{
            let runs = opts.draw_runs.max(1);
            let new = best_s.is_finite() && (best.iter().zip(&inc.0).any(|(a, b)| (a.x, a.y, a.rot) != (b.x, b.y, b.rot)) || best_l.as_ref().map(|l| (l.x, l.aim, l.order.clone())) != inc.1.as_ref().map(|l| (l.x, l.aim, l.order.clone())));
            let cand = (best.clone(), best_l.clone());
            let mean = |sc: &mut Box<dyn Scorer + 's>, at: &[Bld], d0: u32| -> f64 {
                let mut t = 0.0;
                for d in d0..d0 + runs {
                    sc.set_draw(d);
                    t += sc.total(at, None);
                    sc.accept();
                }
                t / runs as f64
            };
            let d0 = draw;
            draw += runs;
            go_to!(&inc.0.clone(), &inc.1.clone());
            let a = mean(&mut scorer, &cur, d0);
            inc_sum += a * runs as f64;
            inc_n += runs;
            if new {
                go_to!(&cand.0, &cand.1);
                let b = mean(&mut scorer, &cur, d0);
                if b > a && b > inc_sum / inc_n as f64 - 1e-9 {
                    // the walk keeps the launch rule and the guard's word for every state it called a best
                    inc = cand;
                    inc_sum = b * runs as f64;
                    inc_n = runs;
                    keep_best(&mut bests, &inc.0, b, &inc.1);
                    keep_clean(scorer.as_ref(), &inc.0, b, &inc.1, ring_cur);
                } else {
                    go_to!(&inc.0.clone(), &inc.1.clone());
                }
            }
            scorer.set_draw(draw);
            draw += 1;
            cur_s = scorer.total(&cur, None);
            scorer.accept();
            best = cur.clone();
            best_s = cur_s;
            best_l = launch.clone();
            ring_best = ring_cur;
        }};
    }
    if epochs {
        scorer.set_draw(draw);
        draw += 1;
        cur_s = scorer.total(&cur, None);
        scorer.accept();
        best_s = cur_s;
    }
    // the path-aware moves' view of the current state, keyed by its positions and launch
    let mut pinfo: Option<(u64, Option<std::rc::Rc<crate::sim::PathInfo>>)> = None;
    let mut n_path = [0u64; 3];
    let state_key = |cur: &[Bld], l: &Option<Launch>| -> u64 {
        use std::hash::{Hash, Hasher};
        let mut h = rustc_hash::FxHasher::default();
        for b in cur {
            (b.x, b.y, b.rot).hash(&mut h);
        }
        if let Some(l) = l {
            (l.x.to_bits(), l.aim[0].to_bits(), l.aim[1].to_bits()).hash(&mut h);
        }
        h.finish()
    };
    let mut temp = t0;
    // AnnealOpts.clock_until (not with one-run epochs: their incumbents are scored draw by draw)
    let mut clock_switch = !epochs && opts.clock_until > 0.0 && opts.clock_until < 1.0;
    let mut n_clock = 0u64;
    loop {
        if epochs && i >= ep_end {
            epoch!();
            ep_end = i + opts.draw_every;
        }
        let el = now_ms() - t_start;
        let mut frac = 0.0;
        if let Some(it) = opts.iters {
            if i >= it {
                break;
            }
            frac = i as f64 / it as f64;
        }
        if let Some(sec) = opts.seconds {
            if el > sec * 1000.0 {
                break;
            }
            frac = f64::max(frac, el / (sec * 1000.0));
        }
        if opts.abort.as_ref().map(|a| a.load(std::sync::atomic::Ordering::Relaxed)).unwrap_or(false) {
            break;
        }
        if clock_switch && frac >= opts.clock_until {
            // AnnealOpts.clock_until: the rest of the search on the game's own clock, from the short clock's best state
            clock_switch = false;
            if scorer.set_clock(1.0) {
                let (b, l) = (best.clone(), best_l.clone());
                go_to!(&b, &l);
                scorer = make_scorer(&cur);
                if let Some(nl) = &launch {
                    scorer.set_launch(nl);
                }
                cur_s = scorer.total(&cur, None);
                scorer.accept();
                best_s = cur_s;
                ring_best = ring_cur;
                bests.clear();
                keep_best(&mut bests, &best, best_s, &best_l);
                cbest = None; // its check score was made on the short clock
                pinfo = None;
                n_clock = i;
            }
        }
        if el - last_report >= every {
            last_report = el;
            on_progress(&AnnealProgress {
                iters: i,
                best: if epochs && inc_n > 0 { inc_sum / inc_n as f64 } else { best_s },
                current: cur_s,
                elapsed_ms: el,
                temperature: temp,
                harvests: sim_count() - h0,
                changed: changed_of(&best),
                found: (best_s != sent_best).then(|| (best.clone(), best_l.clone())),
            });
            sent_best = best_s;
        }
        if opts.check_every > 0 && i >= last_check + opts.check_every && best_s != checked_s {
            check_best(&mut scorer, &best, best_s, &best_l, &mut cbest, &mut n_checks);
            checked_s = best_s;
            last_check = i;
        }
        temp = t0 * (t1 / t0).powf(frac);
        i += 1;
        // a staffing move (staffing.rs), from its own stream, before the trial of this iteration and in addition to it; it
        // changes who works the Gold Mines, never the launch x or aim
        if let Some((Some(sm), Some(cl))) = tune.as_ref().map(|t| (t.staff.as_ref(), launch.clone())) {
            // WEDGE LOCK: a staffing move changes who flies; one after which the first worker no longer reaches top speed in
            // time is not tried (8 Dec: only launch and building moves were checked)
            let nl = sm.mv(&mut srnd, &cl).filter(|nl| {
                let out = lock.as_ref().is_some_and(|k| wedge_out(scorer.as_mut(), &cur, nl, k));
                if out {
                    wedge_rejected += 1;
                }
                !out
            });
            if let Some(nl) = nl {
                n_staff[0] += 1;
                launch = Some(nl.clone());
                scorer.set_launch(&nl);
                let (ok, s, s3) = judge(&mut scorer, &cur, &mut srnd, temp, cur_s, cur_scr);
                if ok {
                    n_staff[1] += 1;
                    cur_s = s;
                    cur_scr = s3;
                    scorer.accept();
                    keep_clean(scorer.as_ref(), &cur, s, &launch, ring_cur);
                    if beats_best!(s) && !scorer.traps(&cur, launch.as_ref()) {
                        ring_best = ring_cur;
                        best_s = s;
                        best = cur.clone();
                        best_l = launch.clone();
                        keep_best(&mut bests, &best, best_s, &best_l);
                    }
                } else {
                    launch = Some(cl.clone());
                    scorer.set_launch(&cl);
                }
            }
        }
        let nl = match (&tune, &launch, &lock) {
            (Some(_), Some(l), Some(k)) => k.launch_move(&mut rnd, l),
            (Some(t), Some(l), None) => (t.mv)(&mut rnd, l, t.xr),
            _ => None,
        };
        if let Some(mut nl) = nl {
            if lock.as_ref().is_some_and(|k| !k.allows(&nl)) {
                continue;
            }
            // the wedge on the layout as it now stands: the first worker still at top speed in time
            if lock.as_ref().is_some_and(|k| wedge_out(scorer.as_mut(), &cur, &nl, k)) {
                wedge_rejected += 1;
                continue;
            }
            if let Some(ok) = rule.as_mut() {
                if !ok(gd, &cur, &nl) {
                    // the game disables this launch: the nearest legal one instead (never a red state)
                    red_rejected += 1;
                    let cl = launch.as_ref().unwrap();
                    match reaim_near(gd, &cur, &nl, tune.as_ref().unwrap().xr, &offs, ok) {
                        Some(r) if !(r.x == cl.x && r.aim == cl.aim && r.order == cl.order) && lock.as_ref().is_none_or(|k| k.allows(&r)) => nl = r,
                        _ => continue,
                    }
                }
            }
            let old_l = launch.replace(nl.clone()).unwrap();
            scorer.set_launch(&nl);
            let (ok, s, s3) = judge(&mut scorer, &cur, &mut rnd, temp, cur_s, cur_scr);
            if ok {
                cur_s = s;
                cur_scr = s3;
                scorer.accept();
                if !epochs {
                    keep_clean(scorer.as_ref(), &cur, s, &launch, ring_cur);
                }
                if beats_best!(s) && !scorer.traps(&cur, launch.as_ref()) {
                    ring_best = ring_cur;
                    best_s = s;
                    best = cur.clone();
                    best_l = launch.clone();
                    if !epochs {
                        keep_best(&mut bests, &best, best_s, &best_l);
                    }
                }
            } else {
                launch = Some(old_l.clone());
                scorer.set_launch(&old_l);
            }
            continue;
        }
        // ruin and recreate (zones.rs, AnnealOpts.ruin): a rectangle rebuilt, or a group of inert buildings moved as
        // one piece; drawn only when ruin is on, so the loop without it is unchanged
        let mut rr: Option<Vec<(usize, i64, i64, i64)>> = None;
        let mut rr_kind = 0usize;
        // FortMove: the Fortress onto a free spot covering the most open sites, all when a spot can and more than it covers
        // now (drawn only while one is out of its range)
        let mut fmv: Option<Vec<(usize, i64, i64, i64)>> = None;
        // (its own random stream, and a draw with no such spot falls through to the usual move: where it never finds a
        // spot the search runs exactly as without it)
        if let Some(fm) = &fort {
            if fm.p > 0.0 && !covers(&cur, fm.fort) && frnd.random() < fm.p {
                let sp = fort_spots(&cur, &owner, &mut mask, fm.fort);
                if sp.is_empty() {
                    n_fort[3] += 1;
                } else {
                    let (x, y, r) = *frnd.choice(&sp);
                    fmv = Some(vec![(fm.fort, x, y, r)]);
                    n_fort[1] += 1;
                }
            }
        }
        let is_fm = fmv.is_some();
        // TRADE MOVES (TRADE_P): a building of several cells onto a spot whose occupants fit wholly inside its footprint
        // there, they into the cells it left (a draw that finds none falls through to the usual move)
        let mut tmv: Option<Vec<(usize, i64, i64, i64)>> = None;
        if !is_fm && !trade_c.is_empty() && trnd.random() < opts.trade_p {
            let (ai, ts) = &trade_c[trnd.randint(0, trade_c.len() as i64 - 1) as usize];
            let ai = *ai;
            let rot = cur[ai].rot;
            let fp = &gd.def_ix(tix[ai]).fp[rot.rem_euclid(4) as usize];
            let (fw, fh) = (fp.w, fp.h);
            let (x, y) = if !focus_ix.is_empty() && trnd.random() < 0.5 {
                // TIDY FOCUS: onto a stranded tile, so the tiles there move into the cells it left
                let t = &cur[*trnd.choice(&focus_ix)];
                (t.x + trnd.randint(-fw, 1), t.y + trnd.randint(-fh, 1))
            } else if !ts.is_empty() && trnd.random() < TRADE_AIM {
                // round a tile of its resource: the footprint overlapping or touching it
                let t = &cur[*trnd.choice(ts)];
                (t.x + trnd.randint(-fw, 1), t.y + trnd.randint(-fh, 1))
            } else {
                let k = *trnd.choice(&tl);
                (tx(k), ty(k))
            };
            let dx = cur[ai].x - x;
            let dy = cur[ai].y - y;
            let mut found: Option<Vec<(usize, i64, i64, i64)>> = None;
            if (dx, dy) != (0, 0) {
                if let (Some(m), Some(old)) = (mask(tix[ai], x, y, rot), cm[ai].clone()) {
                    if !m.iter().any(|c| old.contains(c)) {
                        let mut occ: Vec<usize> = Vec::new();
                        for &c in m.iter() {
                            let o = owner[c];
                            if o >= 0 && !occ.contains(&(o as usize)) {
                                occ.push(o as usize);
                            }
                        }
                        let fit = occ.iter().all(|&o| mov_t[o] && cm[o].as_ref().map(|co| co.iter().all(|c| m.contains(c))).unwrap_or(false));
                        if fit {
                            let mut out = vec![(ai, x, y, rot)];
                            for &o in &occ {
                                let (ox, oy, orot) = (cur[o].x + dx, cur[o].y + dy, cur[o].rot);
                                if mask(tix[o], ox, oy, orot).is_none() {
                                    out.clear();
                                    break;
                                }
                                out.push((o, ox, oy, orot));
                            }
                            if !out.is_empty() {
                                found = Some(out);
                            }
                        }
                    }
                }
            }
            match found {
                Some(mv) => {
                    n_trade[0] += 1;
                    tmv = Some(mv);
                }
                None => n_trade[2] += 1,
            }
        }
        let is_tm = tmv.is_some();
        // EXIT_P: the tile a piercing worker left the town through swaps places with a one-cell building nobody pierces
        let mut xmv: Option<(usize, usize)> = None;
        if !is_fm && !is_tm && opts.exit_p > 0.0 && xrnd.random() < opts.exit_p {
            let k = state_key(&cur, &launch);
            if pinfo.as_ref().map(|p| p.0) != Some(k) {
                n_path[2] += 1;
                pinfo = Some((k, scorer.path_info(&cur, launch.as_ref()).map(std::rc::Rc::new)));
            }
            if let Some(pi) = pinfo.as_ref().and_then(|p| p.1.clone()) {
                let exits: Vec<usize> = pi.exits.iter().copied().filter(|&i| mov_t[i]).collect();
                let cand: Vec<usize> = if exits.is_empty() {
                    Vec::new()
                } else {
                    mov.iter().copied().filter(|&i| !pi.pierced[i] && cells_of(gd, &cur[i]).len() == 1).collect()
                };
                if cand.is_empty() {
                    n_exit[2] += 1;
                } else {
                    n_exit[0] += 1;
                    xmv = Some((*xrnd.choice(&exits), *xrnd.choice(&cand)));
                }
            }
        }
        let is_xm = xmv.is_some();
        // HELD_P: a swap for a worker the state's one exact run holds in one place gaining nothing
        let mut hmv: Option<(usize, usize)> = None;
        if !is_fm && !is_tm && !is_xm && opts.held_p > 0.0 && hrnd.random() < opts.held_p {
            let k = state_key(&cur, &launch);
            if hinfo.as_ref().map(|p| p.0) != Some(k) {
                hinfo = Some((k, scorer.held_swaps(&cur, launch.as_ref()).map(std::rc::Rc::new)));
            }
            let cand: Vec<(usize, usize)> =
                hinfo.as_ref().and_then(|p| p.1.clone()).map(|v| v.iter().copied().filter(|&(a, b)| a != b && mov_t[a] && mov_t[b]).collect()).unwrap_or_default();
            if cand.is_empty() {
                n_held[2] += 1;
            } else {
                n_held[0] += 1;
                hmv = Some(*hrnd.choice(&cand));
            }
        }
        let is_hm = hmv.is_some();
        if let (Some(ru), false) = (&ruin, is_fm || is_tm || is_xm || is_hm) {
            let u = rnd.random();
            if u < ru.p() {
                let lx = launch.as_ref().map(|l| l.x).unwrap_or((gx0 + wd / 2) as f64 * crate::decode::TILE);
                let mut g = crate::zones::Grid { owner: &owner, gx0, gy0, wd, hd, is_tile: &is_tile, mask: &mut mask };
                rr_kind = if u < ru.p_rect { 0 } else { 2 };
                rr = if rr_kind == 0 {
                    crate::zones::ruin_move(gd, &cur, &tix, &drot, &mov_t, ru, &mut g, &mut rnd, lx)
                } else {
                    crate::zones::block_move(gd, &cur, &tix, &drot, &mov_t, ru, &mut g, &mut rnd, lx)
                };
                if rr.is_none() {
                    continue;
                }
                n_ruin[rr_kind] += 1;
            }
        }
        let is_rr = rr.is_some();
        let mut is_path = false;
        // a move: relocate ai to (x, y, rot), or swap ai and bi (sh: a repair swap must bring ai into its range)
        let ai: usize;
        let mut rel: Option<(i64, i64, i64)> = None;
        let mut multi: Option<Vec<(usize, i64, i64, i64)>> = None;
        let mut sbi: Option<usize> = None;
        // layout.repair_lists
        let mut broken: Vec<usize> = Vec::new();
        let mut weak: Vec<usize> = Vec::new();
        let mut hot: Vec<usize> = Vec::new();
        // the accepted state's harvest, when it has the runs' hit shares (layout.repair_lists `sim`)
        let hv_acc = if thr_hit != 0.0 { scorer.accepted_harvest().filter(|hv| !hv.hit.is_empty()) } else { None };
        for (t, hs) in pairs {
            if mov_t[*t] && !hs.iter().any(|&h| in_range(gd, &cur[h], &cur[*t])) {
                // out of range but bounced reliably: it keeps the tile rule (the bounce path), nothing to repair
                if let Some(hv) = &hv_acc {
                    if hv.bounces[*t] >= thr_b && hv.hit[*t] >= thr_hit {
                        continue;
                    }
                }
                broken.push(*t);
            }
        }
        if let Some(hv) = &hv_acc {
            {
                for &t in btiles {
                    if mov_t[t] && hv.hit[t] < thr_hit {
                        weak.push(t);
                    }
                }
                if !weak.is_empty() || !broken.is_empty() {
                    for (k, b) in cur.iter().enumerate() {
                        if !b.planned && bounces(gd, &b.ty) && hv.bounces[k] >= 1.0 && hv.hit[k] >= thr_hit {
                            hot.push(k);
                        }
                    }
                }
            }
        }
        if let Some(mv) = rr {
            ai = mv[0].0;
            multi = Some(mv);
        } else if let Some(mv) = fmv {
            ai = mv[0].0;
            multi = Some(mv);
        } else if let Some(mv) = tmv {
            ai = mv[0].0;
            multi = Some(mv);
        } else if let Some((a, b)) = xmv.or(hmv) {
            ai = a;
            sbi = Some(b);
        } else if (!broken.is_empty() || !weak.is_empty()) && rnd.random() < REPAIR_P {
            let cand: Vec<usize> = broken.iter().chain(weak.iter()).copied().collect();
            let t = *rnd.choice(&cand);
            ai = t;
            // a tile with harvesters tries the bounce path in BOUNCE_PATH_P of its repairs (when a hot building exists)
            let bounce_path = match hs_of.get(&t) {
                None => true,
                Some(_) => !hot.is_empty() && rnd.random() < BOUNCE_PATH_P,
            };
            match if bounce_path { None } else { hs_of.get(&t) } {
                None => {
                    if hot.is_empty() {
                        continue;
                    }
                    let qk = *rnd.choice(&hot);
                    let q = &cur[qk];
                    let fq = &gd.def_ix(tix[qk]).fp[q.rot.rem_euclid(4) as usize];
                    let (qx, qy, qw, qh) = (q.x, q.y, fq.w, fq.h);
                    let x = qx + rnd.randint(-1, qw);
                    let y = qy + rnd.randint(-1, qh);
                    rel = Some((x, y, *rnd.choice(&drot[ai])));
                }
                Some(hs) => {
                    // out of range: onto a spot in range of one of its harvesters, displacing up to 2 buildings
                    let hk = *rnd.choice(hs);
                    let mut spots: Vec<(i64, i64, i64)> = Vec::new();
                    for &k in &tl {
                        let (x, y) = (tx(k), ty(k));
                        if (x - cur[hk].x).abs() > REPAIR_WIN || (y - cur[hk].y).abs() > REPAIR_WIN {
                            continue;
                        }
                        for &r in &drot[ai] {
                            let o = match mask(tix[ai], x, y, r) {
                                Some(m) => occupants(&owner, &m, ai),
                                None => continue,
                            };
                            if o.len() > REPAIR_MAX_DISPLACED || o.contains(&hk) || !o.iter().all(|&j| mov_t[j]) {
                                continue;
                            }
                            if in_range(gd, &cur[hk], &probe(&cur[ai].ty, x, y, r)) {
                                spots.push((x, y, r));
                            }
                        }
                    }
                    if spots.is_empty() {
                        continue;
                    }
                    let (x, y, r) = *rnd.choice(&spots);
                    let m0 = mask(tix[ai], x, y, r).unwrap();
                    let dsp = occupants(&owner, &m0, ai);
                    if dsp.is_empty() {
                        rel = Some((x, y, r));
                    } else {
                        // layout.search's displace: each displaced building to the free spot nearest where it was
                        let mut taken: Vec<bool> = owner.iter().map(|&o| o != -1 && o as usize != ai && !dsp.contains(&(o as usize))).collect();
                        for &c in m0.iter() {
                            taken[c] = true;
                        }
                        let mut out = vec![(ai, x, y, r)];
                        let mut ok = true;
                        for &j in &dsp {
                            let (dx, dy) = (cur[j].x, cur[j].y);
                            let mut best: Option<(i64, i64, i64)> = None;
                            let mut bd = -1i64;
                            for &k in &tl {
                                let (px, py) = (tx(k), ty(k));
                                let dd = (px - dx) * (px - dx) + (py - dy) * (py - dy);
                                if best.is_some() && dd >= bd {
                                    continue;
                                }
                                for &r2 in &drot[j] {
                                    if let Some(m) = mask(tix[j], px, py, r2) {
                                        if m.iter().all(|&c| !taken[c]) {
                                            best = Some((px, py, r2));
                                            bd = dd;
                                            break;
                                        }
                                    }
                                }
                            }
                            match best {
                                Some((px, py, r2)) => {
                                    for &c in mask(tix[j], px, py, r2).unwrap().iter() {
                                        taken[c] = true;
                                    }
                                    out.push((j, px, py, r2));
                                }
                                None => {
                                    ok = false;
                                    break;
                                }
                            }
                        }
                        if !ok {
                            continue;
                        }
                        multi = Some(out);
                    }
                }
            }
        } else if opts.path_p > 0.0 && rnd.random() < opts.path_p {
            let k = state_key(&cur, &launch);
            if pinfo.as_ref().map(|p| p.0) != Some(k) {
                n_path[2] += 1;
                pinfo = Some((k, scorer.path_info(&cur, launch.as_ref()).map(std::rc::Rc::new)));
            }
            let Some(pi) = pinfo.as_ref().and_then(|p| p.1.clone()) else { continue };
            let short: Vec<usize> = pi.short.iter().copied().filter(|&i| mov_t[i]).collect();
            let dead: Vec<usize> = pi.dead_end.iter().copied().filter(|&i| mov_t[i]).collect();
            let top = &pi.busy[..pi.busy.len().min(PATH_TOP)];
            if !short.is_empty() && !top.is_empty() && (dead.is_empty() || rnd.random() < PATH_SHORT_P) {
                // a tile still holding stock (or a mine below cap) onto one of the most crossed cells
                ai = *rnd.choice(&short);
                let (x, y, _) = top[rnd.randint(0, top.len() as i64 - 1) as usize];
                let o = if x >= gx0 && y >= gy0 && x - gx0 < wd && y - gy0 < hd { owner[((y - gy0) * wd + (x - gx0)) as usize] } else { -1 };
                if o == -1 {
                    rel = Some((x, y, *rnd.choice(&drot[ai])));
                } else if o as usize != ai && mov_t[o as usize] && pi.plain[o as usize] {
                    sbi = Some(o as usize);
                } else {
                    continue;
                }
            } else if !dead.is_empty() {
                // a building a path dead-ends on: anywhere else, or swapped with any building
                ai = *rnd.choice(&dead);
                if rnd.random() < 0.5 {
                    let k = *rnd.choice(&tl);
                    rel = Some((tx(k), ty(k), *rnd.choice(&drot[ai])));
                } else {
                    let bi = *rnd.choice(&mov);
                    if bi == ai {
                        continue;
                    }
                    sbi = Some(bi);
                }
            } else {
                continue;
            }
            n_path[0] += 1;
            is_path = true;
        } else if opts.compact_p > 0.0 && rnd.random() < opts.compact_p {
            // one cell toward the buildings' centre
            ai = *rnd.choice(&mov);
            let nb = cur.len() as f64;
            let (cx, cy) = (cur.iter().map(|b| b.x as f64).sum::<f64>() / nb, cur.iter().map(|b| b.y as f64).sum::<f64>() / nb);
            let (sx, sy) = (((cx - cur[ai].x as f64).round() as i64).signum(), ((cy - cur[ai].y as f64).round() as i64).signum());
            if sx == 0 && sy == 0 {
                continue;
            }
            let (dx, dy) = *rnd.choice(&[(sx, sy), (sx, 0), (0, sy)]);
            if dx == 0 && dy == 0 {
                continue;
            }
            rel = Some((cur[ai].x + dx, cur[ai].y + dy, cur[ai].rot));
        } else {
          if !pairs_ix.is_empty() && rnd.random() < crate::tidy::PAIR_P {
            // VALUE PAIRS: a stranded tile swaps with one of its cheapest partners
            let (a, ps) = &pairs_ix[rnd.randint(0, pairs_ix.len() as i64 - 1) as usize];
            ai = *a;
            sbi = Some(ps[rnd.randint(0, ps.len().min(crate::tidy::PAIR_TOP) as i64 - 1) as usize]);
          } else {
            // THE RING RULE FIRST: a wrong tile or its harvester (RING_FOCUS_P of the draws while there are any)
            let ring_ix: Vec<usize> = if RING_FOCUS_P > 0.0 && ring_on && ring_cur > 0 && grnd.random() < RING_FOCUS_P {
                let mut v: Vec<usize> = crate::reach::ring_list(gd, &cur, &opts.reach).into_iter().flat_map(|(h, t)| [h, t]).filter(|&k| mov_t[k] && !locked(k)).collect();
                v.sort_unstable();
                v.dedup();
                v
            } else {
                vec![]
            };
            ai = if !ring_ix.is_empty() {
                *grnd.choice(&ring_ix)
            } else if !focus_ix.is_empty() && rnd.random() < 0.5 {
                *rnd.choice(&focus_ix)
            } else {
                *rnd.choice(&mov)
            };
            let kind = rnd.random();
            if kind < 0.55 {
                let (x, y);
                let pa = &part[ai];
                if kind < 0.15 {
                    let k = *rnd.choice(&tl);
                    x = tx(k);
                    y = ty(k);
                } else if kind < 0.35 && !pa.is_empty() {
                    let p = &cur[*rnd.choice(pa)];
                    let (px, py) = (p.x, p.y);
                    x = px + rnd.randint(-4, 4);
                    y = py + rnd.randint(-4, 4);
                } else if kind < 0.5 {
                    x = cur[ai].x + *rnd.choice(&[-1i64, 0, 1]);
                    y = cur[ai].y + *rnd.choice(&[-1i64, 0, 1]);
                } else if let Some(&(hx, hy)) = home.get(&cur[ai].id) {
                    x = hx;
                    y = hy;
                } else {
                    continue;
                }
                let rots = &drot[ai];
                let rot = if rnd.random() < 0.5 && rots.contains(&cur[ai].rot) { cur[ai].rot } else { *rnd.choice(rots) };
                rel = Some((x, y, rot));
            } else {
                let bi = *rnd.choice(&mov);
                if bi == ai {
                    continue;
                }
                sbi = Some(bi);
            }
          }
        }
        let moved: Vec<usize>;
        let old: Vec<(i64, i64, i64)>;
        if let Some(mv) = multi {
            // the locked wedge building never moves (WEDGE LOCK)
            if mv.iter().any(|e| locked(e.0)) {
                continue;
            }
            moved = mv.iter().map(|e| e.0).collect();
            old = moved.iter().map(|&k| (cur[k].x, cur[k].y, cur[k].rot)).collect();
            for &k in &moved {
                lift(&mut owner, &cm, k);
            }
            for &(k, x, y, r) in &mv {
                cur[k].x = x;
                cur[k].y = y;
                cur[k].rot = r;
                cm[k] = mask(tix[k], x, y, r);
            }
            for &k in &moved {
                drop_(&mut owner, &cm, k);
            }
        } else if let Some((x, y, rot)) = rel {
            if locked(ai) {
                continue;
            }
            let m = match mask(tix[ai], x, y, rot) {
                Some(m) if fits(&owner, &m, ai, -1, None) => m,
                _ => continue,
            };
            moved = vec![ai];
            old = vec![(cur[ai].x, cur[ai].y, cur[ai].rot)];
            lift(&mut owner, &cm, ai);
            let a = &mut cur[ai];
            a.x = x;
            a.y = y;
            a.rot = rot;
            cm[ai] = Some(m);
            drop_(&mut owner, &cm, ai);
        } else {
            let bi = sbi.unwrap();
            if locked(ai) || locked(bi) {
                continue;
            }
            // two alike resource tiles (same_kind) swapped give the same town up to ids: never
            // simulated (mltest, 7 Dec: 12-23 % of the harvest time went to them and none of the score gain). Like the
            // other draws that cannot be tried (bi == ai, no fit), it still counts as a move
            if same_kind(gd, &cur[ai], &cur[bi]) {
                continue;
            }
            let (ax, ay, arot) = (cur[ai].x, cur[ai].y, cur[ai].rot);
            let (bx, by, brot) = (cur[bi].x, cur[bi].y, cur[bi].rot);
            let mut found: Option<(i64, i64, std::rc::Rc<Vec<usize>>, std::rc::Rc<Vec<usize>>)> = None;
            let ra_list: Vec<i64> = std::iter::once(arot).chain(drot[ai].iter().copied()).collect();
            let rb_list: Vec<i64> = std::iter::once(brot).chain(drot[bi].iter().copied()).collect();
            'outer: for &r1 in &ra_list {
                let m1 = match mask(tix[ai], bx, by, r1) {
                    Some(m) if fits(&owner, &m, ai, bi as i64, None) => m,
                    _ => continue,
                };
                for &r2 in &rb_list {
                    if let Some(m2) = mask(tix[bi], ax, ay, r2) {
                        if fits(&owner, &m2, ai, bi as i64, Some(&m1)) {
                            found = Some((r1, r2, m1, m2));
                            break 'outer;
                        }
                    }
                }
            }
            let (ra, rb, ma, mb) = match found {
                Some(f) => f,
                None => continue,
            };
            moved = vec![ai, bi];
            old = vec![(ax, ay, arot), (bx, by, brot)];
            lift(&mut owner, &cm, ai);
            lift(&mut owner, &cm, bi);
            cur[ai].x = bx;
            cur[ai].y = by;
            cur[ai].rot = ra;
            cur[bi].x = ax;
            cur[bi].y = ay;
            cur[bi].rot = rb;
            cm[ai] = Some(ma);
            cm[bi] = Some(mb);
            drop_(&mut owner, &cm, ai);
            drop_(&mut owner, &cm, bi);
        }
        // EDGE RULE (seeds::EDGE_HARD): a move that leaves more pierced slabs or trees on wall-side cells than before is undone;
        // with a depth (edge_depth > 1: Fast harvest) also one that leaves more of them within that many cells of a wall
        if !opts.edge_hard.is_empty() {
            let depth = opts.edge_depth.max(1);
            let (mut after, mut before, mut after1, mut before1) = (0, 0, 0, 0);
            for (j, &k) in moved.iter().enumerate() {
                if opts.edge_hard[k] {
                    let (da, db) = (crate::seeds::wall_dist(tiles, cur[k].x, cur[k].y, depth), crate::seeds::wall_dist(tiles, old[j].0, old[j].1, depth));
                    after += (da <= depth) as u32;
                    before += (db <= depth) as u32;
                    after1 += (da == 1) as u32;
                    before1 += (db == 1) as u32;
                }
            }
            if after > before || after1 > before1 {
                edge_rejected += 1;
                if ring_on && ring_cur > 0 && crate::reach::ring_delta(gd, &cur, &opts.reach, &moved, &old) < 0 {
                    ring_blocked[0] += 1;
                }
                for &k in &moved {
                    lift(&mut owner, &cm, k);
                }
                for (j, &k) in moved.iter().enumerate() {
                    let q = &mut cur[k];
                    q.x = old[j].0;
                    q.y = old[j].1;
                    q.rot = old[j].2;
                    cm[k] = mask(tix[k], q.x, q.y, q.rot);
                }
                for &k in &moved {
                    drop_(&mut owner, &cm, k);
                }
                continue;
            }
        }
        // REACH RULE (reach.rs): a move after which more harvesters have no tile of their resource in range is undone (only a
        // move of a harvester or of a resource tile can change that)
        let mut reach_trial: Option<usize> = None;
        if reach_on && moved.iter().any(|&k| opts.reach.res[k] != 0) {
            let after = crate::reach::count(gd, &cur, tiles, &opts.reach);
            if after > reach_cur {
                reach_rejected += 1;
                if ring_on && ring_cur > 0 && crate::reach::ring_delta(gd, &cur, &opts.reach, &moved, &old) < 0 {
                    ring_blocked[1] += 1;
                }
                for &k in &moved {
                    lift(&mut owner, &cm, k);
                }
                for (j, &k) in moved.iter().enumerate() {
                    let q = &mut cur[k];
                    q.x = old[j].0;
                    q.y = old[j].1;
                    q.rot = old[j].2;
                    cm[k] = mask(tix[k], q.x, q.y, q.rot);
                }
                for &k in &moved {
                    drop_(&mut owner, &cm, k);
                }
                continue;
            }
            reach_trial = Some(after);
        }
        // RING RULE (reach.rs): a move after which a harvester's range holds more tiles of another resource is undone (only the
        // pairs with a moved harvester or tile can change: reach::ring_delta)
        let mut ring_trial: Option<usize> = None;
        if ring_on && moved.iter().any(|&k| opts.reach.res[k] != 0) {
            let d = crate::reach::ring_delta(gd, &cur, &opts.reach, &moved, &old);
            if d > 0 {
                ring_rejected += 1;
                for &k in &moved {
                    lift(&mut owner, &cm, k);
                }
                for (j, &k) in moved.iter().enumerate() {
                    let q = &mut cur[k];
                    q.x = old[j].0;
                    q.y = old[j].1;
                    q.rot = old[j].2;
                    cm[k] = mask(tix[k], q.x, q.y, q.rot);
                }
                for &k in &moved {
                    drop_(&mut owner, &cm, k);
                }
                continue;
            }
            if d != 0 {
                ring_trial = Some((ring_cur as i64 + d) as usize);
            }
        }
        // THE SPACING (reach.rs): a move after which harvesters of one type share more ring cells is undone (only the pairs
        // with a moved harvester can change: reach::shared_delta)
        let mut space_trial: Option<usize> = None;
        if space_on && moved.iter().any(|&k| opts.reach.res[k] > 0) {
            let d = crate::reach::shared_delta(gd, &cur, tiles, &opts.reach, &moved, &old);
            if d > 0 {
                space_rejected += 1;
                if ring_on && ring_cur > 0 && crate::reach::ring_delta(gd, &cur, &opts.reach, &moved, &old) < 0 {
                    ring_blocked[2] += 1;
                }
                for &k in &moved {
                    lift(&mut owner, &cm, k);
                }
                for (j, &k) in moved.iter().enumerate() {
                    let q = &mut cur[k];
                    q.x = old[j].0;
                    q.y = old[j].1;
                    q.rot = old[j].2;
                    cm[k] = mask(tix[k], q.x, q.y, q.rot);
                }
                for &k in &moved {
                    drop_(&mut owner, &cm, k);
                }
                continue;
            }
            if d != 0 {
                space_trial = Some((space_cur as i64 + d) as usize);
            }
        }
        // ENCLOSED RULE (enclosed.rs): a move after which more resource tiles are closed in by buildings than before is undone
        // (one-cell resource tiles changing places among themselves change nothing: not counted. Tiles of more than one
        // cell are counted: a Forest and a wheat tile changing places keep the positions but not the cells)
        let mut enc_trial: Option<usize> = None;
        if let Some(f) = enc_field.as_mut() {
            let among = moved.iter().all(|&k| enc_res[k] && cm[k].as_ref().is_some_and(|m| m.len() == 1)) && {
                let mut a = old.clone();
                let mut b: Vec<(i64, i64, i64)> = moved.iter().map(|&k| (cur[k].x, cur[k].y, cur[k].rot)).collect();
                a.sort_unstable();
                b.sort_unstable();
                a == b
            };
            if !among {
                let after = f.inside_owner(&owner, &enc_res);
                if after > enc_cur {
                    enclosed_rejected += 1;
                    if ring_on && ring_cur > 0 && crate::reach::ring_delta(gd, &cur, &opts.reach, &moved, &old) < 0 {
                        ring_blocked[3] += 1;
                    }
                    for &k in &moved {
                        lift(&mut owner, &cm, k);
                    }
                    for (j, &k) in moved.iter().enumerate() {
                        let q = &mut cur[k];
                        q.x = old[j].0;
                        q.y = old[j].1;
                        q.rot = old[j].2;
                        cm[k] = mask(tix[k], q.x, q.y, q.rot);
                    }
                    for &k in &moved {
                        drop_(&mut owner, &cm, k);
                    }
                    continue;
                }
                enc_trial = Some(after);
            }
        }
        // WEDGE LOCK: a building move after which the first worker no longer reaches top speed in time is undone
        if lock.is_some() {
            if let Some(ln) = launch.as_ref() {
                if lock.as_ref().is_some_and(|k| wedge_out(scorer.as_mut(), &cur, ln, k)) {
                    wedge_rejected += 1;
                    if ring_on && ring_cur > 0 && crate::reach::ring_delta(gd, &cur, &opts.reach, &moved, &old) < 0 {
                        ring_blocked[4] += 1;
                    }
                    for &k in &moved {
                        lift(&mut owner, &cm, k);
                    }
                    for (j, &k) in moved.iter().enumerate() {
                        let q = &mut cur[k];
                        q.x = old[j].0;
                        q.y = old[j].1;
                        q.rot = old[j].2;
                        cm[k] = mask(tix[k], q.x, q.y, q.rot);
                    }
                    for &k in &moved {
                        drop_(&mut owner, &cm, k);
                    }
                    continue;
                }
            }
        }
        // the game's launch rule: a move that turns the current launch red is scored at the nearest legal launch
        // (reaim_near), or rejected before it is scored when there is none near (or the launch is not tuned)
        let mut reaimed_from: Option<Launch> = None;
        if let Some(ok) = rule.as_mut() {
            let ln = launch.as_ref().or(rule_fixed.as_ref()).unwrap();
            let mut red = !ok(gd, &cur, ln);
            if red {
                red_rejected += 1;
                let near = match (&tune, &launch) {
                    // under the wedge lock a move that turns the launch red is undone, not re-aimed (the wedge check above
                    // flew the launch it had; a re-aimed one would not have been flown)
                    (Some(t), Some(cl)) if lock.is_none() => reaim_near(gd, &cur, cl, t.xr, &offs, ok),
                    _ => None,
                };
                if let Some(r) = near {
                    scorer.set_launch(&r);
                    reaimed_from = launch.replace(r);
                    red = false;
                }
            }
            if red {
                if ring_on && ring_cur > 0 && crate::reach::ring_delta(gd, &cur, &opts.reach, &moved, &old) < 0 {
                    ring_blocked[5] += 1;
                }
                for &k in &moved {
                    lift(&mut owner, &cm, k);
                }
                for (j, &k) in moved.iter().enumerate() {
                    let q = &mut cur[k];
                    q.x = old[j].0;
                    q.y = old[j].1;
                    q.rot = old[j].2;
                    cm[k] = mask(tix[k], q.x, q.y, q.rot);
                }
                for &k in &moved {
                    drop_(&mut owner, &cm, k);
                }
                continue;
            }
        }
        scorer.update(&cur, &moved);
        let (mut ok, mut s, s3) = judge(&mut scorer, &cur, &mut rnd, temp, cur_s, cur_scr);
        // THE RING RULE FIRST (ringzero): a move that lowers the ring count is kept whatever its score (scored in full when
        // the screen turned it away)
        if !ok && ring_trial.is_some_and(|n| n < ring_cur) {
            if s.is_nan() {
                s = scorer.total(&cur, None);
            }
            ok = true;
            ring_forced += 1;
        }
        // BXP_TRACE_IDS (diagnostics, off unless set): every trial move that moves one of these building ids, on stderr
        if !trace_ids.is_empty() && moved.iter().any(|&k| trace_ids.contains(&cur[k].id)) {
            let mv: Vec<String> = moved
                .iter()
                .enumerate()
                .map(|(j, &k)| format!("{} {} ({},{})->({},{})", cur[k].ty, cur[k].id, old[j].0, old[j].1, cur[k].x, cur[k].y))
                .collect();
            eprintln!("TRACE seed {} iter {}: {} | score {:.1} vs current {:.1}: {}", opts.seed, i, mv.join(" + "), s, cur_s,
                      if ok { "kept" } else if s.is_nan() { "screened out" } else { "lower" });
        }
        if ok && is_fm {
            n_fort[2] += 1;
        }
        if ok && is_tm {
            n_trade[1] += 1;
        }
        if ok && is_xm {
            n_exit[1] += 1;
        }
        if ok && is_hm {
            n_held[1] += 1;
        }
        if ok && is_rr {
            n_ruin[rr_kind + 1] += 1;
        }
        if ok && is_path {
            n_path[1] += 1;
        }
        if ok {
            cur_s = s;
            cur_scr = s3;
            scorer.accept();
            if let Some(n) = enc_trial {
                enc_cur = n;
            }
            if let Some(n) = reach_trial {
                reach_cur = n;
            }
            if let Some(n) = ring_trial {
                ring_cur = n;
            }
            if let Some(n) = space_trial {
                space_cur = n;
            }
            #[cfg(test)]
            if ring_on {
                assert_eq!(ring_cur, crate::reach::ring_count(gd, &cur, &opts.reach), "the ring rule's running count is stale after an accepted move");
            }
            #[cfg(test)]
            if space_on {
                assert_eq!(space_cur, crate::reach::shared_count(gd, &cur, tiles, &opts.reach), "the spacing's running count is stale after an accepted move");
            }
            #[cfg(test)]
            if reach_on {
                assert_eq!(reach_cur, crate::reach::count(gd, &cur, tiles, &opts.reach), "the reach rule's running count is stale after an accepted move");
            }
            #[cfg(test)]
            if let Some(f) = enc_field.as_mut() {
                assert_eq!(enc_cur, f.inside_owner(&owner, &enc_res), "the enclosed rule's running count is stale after an accepted move");
            }
            keep_clean(scorer.as_ref(), &cur, s, &launch, ring_cur);
            if beats_best!(s) && !scorer.traps(&cur, launch.as_ref()) {
                ring_best = ring_cur;
                best_s = s;
                best = cur.clone();
                best_l = launch.clone();
                keep_best(&mut bests, &best, best_s, &best_l);
            }
        } else {
            for &k in &moved {
                lift(&mut owner, &cm, k);
            }
            for (j, &k) in moved.iter().enumerate() {
                let q = &mut cur[k];
                q.x = old[j].0;
                q.y = old[j].1;
                q.rot = old[j].2;
                cm[k] = mask(tix[k], q.x, q.y, q.rot);
            }
            for &k in &moved {
                drop_(&mut owner, &cm, k);
            }
            scorer.update(&cur, &moved);
            if let Some(o) = reaimed_from {
                scorer.set_launch(&o);
                launch = Some(o);
            }
        }
    }
    if epochs {
        epoch!();
        best = inc.0.clone();
        best_l = inc.1.clone();
        best_s = inc_sum / inc_n as f64;
        scorer.set_draw(0);
    }
    if opts.check_every > 0 && best_s != checked_s {
        check_best(&mut scorer, &best, best_s, &best_l, &mut cbest, &mut n_checks);
    }
    let cb_score = cbest.as_ref().map(|x| x.1);
    if let Some((l, _, s, ln)) = cbest {
        if l != best {
            bests.push((l, s, ln)); // one more candidate for the final pick (it checks every one again)
        }
    }
    let elapsed_ms = now_ms() - t_start;
    on_progress(&AnnealProgress {
        iters: i,
        best: best_s,
        current: cur_s,
        elapsed_ms,
        temperature: temp,
        harvests: sim_count() - h0,
        changed: changed_of(&best),
        found: (best_s != sent_best).then(|| (best.clone(), best_l.clone())),
    });
    // THE RING RULE FIRST: the kept bests with more ring violations than the best are no candidates for the pick's screen
    if ring_on {
        let rb = crate::reach::ring_count(gd, &best, &opts.reach);
        bests.retain(|(l, _, _)| crate::reach::ring_count(gd, l, &opts.reach) <= rb);
        clean.retain(|(l, _, _)| crate::reach::ring_count(gd, l, &opts.reach) <= rb);
    }
    let n_clean = clean.len();
    let bests: Vec<(Vec<Bld>, f64, Option<Launch>)> = bests.into_iter().chain(clean).collect();
    AnnealResult {
        layout: best,
        score: best_s,
        iters: i,
        elapsed_ms,
        moves_per_sec: i as f64 / (elapsed_ms / 1000.0).max(1e-9),
        launch: best_l,
        harvest: scorer.harvest_stats(),
        screened: n_scr,
        full_evals: n_full + n_fort_full,
        clean: n_clean,
        red_rejected,
        wedge_rejected,
        edge_rejected,
        enclosed_rejected,
        reach_rejected,
        ring_rejected,
        ring_forced,
        ring_blocked,
        space_rejected,
        start_reaimed,
        launch_rule_off,
        ruin: n_ruin,
        staff_moves: n_staff,
        checks: (n_checks, cb_score),
        fort: n_fort,
        path: n_path,
        trade: n_trade,
        exit: n_exit,
        held: n_held,
        clock_at: n_clock,
        bests,
    }
}

#[cfg(test)]
mod tests {
    use super::screen_set;

    #[test]
    fn exit_p_default_is_the_const() {
        assert_eq!(super::AnnealOpts::default().exit_p, super::EXIT_P);
    }

    /// A scorer with no path_info (the trait's default) and a cheap made-up total of the positions.
    struct Toy;
    impl super::Scorer for Toy {
        fn update(&mut self, _l: &[crate::geometry::Bld], _idxs: &[usize]) {}
        fn total(&mut self, l: &[crate::geometry::Bld], _subset: Option<&[usize]>) -> f64 {
            l.iter().map(|b| ((b.x * 31 + b.y * 17 + b.id).rem_euclid(13)) as f64 - 0.25 * b.y as f64).sum()
        }
    }

    /// The exit move draws from its own stream: with a scorer that reports no path (so no exit is ever found) an anneal
    /// with exit_p 0.3 walks exactly as with exit_p 0, and counts no exit move.
    #[test]
    fn exit_moves_without_path_info_change_nothing() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo("data/fixtures/save-2dec-pre-harvest5.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let town = Town::from_json_str(&s).unwrap();
        let tiles = owned_tiles(&town, &[]);
        let l = town_from_save(&town, &[]);
        let run = |exit_p: f64, seed: u32| {
            anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(400), exit_p, ..Default::default() }, &mut |_| {})
        };
        for seed in [3, 11] {
            let (a, b) = (run(0.0, seed), run(0.3, seed));
            assert_eq!(b.exit, [0, 0, 0], "seed {seed}: no path, no exit move");
            assert_eq!(a.exit, [0, 0, 0]);
            assert_eq!(a.iters, b.iters);
            assert_eq!(a.layout, b.layout, "seed {seed}: the exit draws moved the main stream");
            assert_eq!(a.score, b.score);
            assert_eq!(a.launch, b.launch);
            assert_eq!(a.bests.len(), b.bests.len());
            assert!(a.layout != l, "seed {seed}: the anneal moved nothing (the test proves little)");
            eprintln!("seed {seed}: score {}, path counters {:?} vs {:?}", a.score, a.path, b.path);
        }
    }

    #[test]
    fn held_p_default_is_the_const() {
        assert_eq!(super::AnnealOpts::default().held_p, super::HELD_P);
    }

    /// The held move draws from its own stream: with a scorer that reports no held worker (the trait's default) an anneal
    /// with held_p 0.3 walks exactly as with held_p 0, makes no held move and counts its draws as finding none.
    #[test]
    fn held_moves_without_a_held_worker_change_nothing() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo("data/fixtures/save-2dec-pre-harvest5.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let town = Town::from_json_str(&s).unwrap();
        let tiles = owned_tiles(&town, &[]);
        let l = town_from_save(&town, &[]);
        let run = |held_p: f64, seed: u32| {
            anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(400), held_p, ..Default::default() }, &mut |_| {})
        };
        for seed in [3, 11] {
            let (a, b) = (run(0.0, seed), run(0.3, seed));
            assert_eq!(a.held, [0, 0, 0]);
            assert_eq!(b.held[..2], [0, 0], "seed {seed}: no held worker, no held move");
            assert!(b.held[2] > 0, "seed {seed}: the move was never drawn (the test proves little)");
            assert_eq!(a.iters, b.iters);
            assert_eq!(a.layout, b.layout, "seed {seed}: the held draws moved the main stream");
            assert_eq!(a.score, b.score);
            assert_eq!(a.launch, b.launch);
            assert!(a.layout != l, "seed {seed}: the anneal moved nothing (the test proves little)");
        }
    }

    /// EDGE RULE (AnnealOpts.edge_hard): with every one-cell resource tile marked (the rule takes any marking), the number of marked tiles on wall-side
    /// cells never rises over a walk that moves many of them, moves are undone for it, and the layout stays valid; with
    /// the option empty (the default) nothing is undone for it.
    #[test]
    fn edge_rule_never_adds_a_marked_tile_to_the_edge() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{cells_of, is_valid, owned_tiles, tkey, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo("data/fixtures/save-3dec-2129.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let town = Town::from_json_str(&s).unwrap();
        let tiles = owned_tiles(&town, &[]);
        let l = town_from_save(&town, &[]);
        let marked: Vec<bool> = l
            .iter()
            .map(|b| !b.planned && cells_of(&gd, b).len() == 1 && gd.roles(&b.ty).resource.is_some())
            .collect();
        assert!(marked.iter().filter(|m| **m).count() > 20, "the fixture has too few one-cell resource tiles for the test");
        let at_edge = |b: &crate::geometry::Bld| [(1, 0), (-1, 0), (0, 1), (0, -1)].iter().any(|(dx, dy)| !tiles.contains(&tkey(b.x + dx, b.y + dy)));
        let on_edge = |x: &[crate::geometry::Bld]| x.iter().zip(&marked).filter(|(b, m)| **m && at_edge(b)).count();
        let n0 = on_edge(&l);
        for seed in [3, 11] {
            let off = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), ..Default::default() }, &mut |_| {});
            let on = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy),
                            AnnealOpts { seed, iters: Some(3000), edge_hard: marked.clone(), ..Default::default() }, &mut |_| {});
            assert_eq!(off.edge_rejected, 0, "seed {seed}: the rule acted with the option off");
            assert!(on.edge_rejected > 0, "seed {seed}: no move was undone (the test proves little)");
            assert!(on_edge(&on.layout) <= n0, "seed {seed}: {} marked tiles on the edge, {n0} at the start", on_edge(&on.layout));
            for (lay, _, _) in &on.bests {
                assert!(on_edge(lay) <= n0, "seed {seed}: a kept best has more marked tiles on the edge than the start");
            }
            assert!(is_valid(&gd, &on.layout, &tiles), "seed {seed}: the rule's undo left an invalid layout");
            assert!(on.layout != l, "seed {seed}: the anneal moved nothing");
            eprintln!("seed {seed}: on the edge {n0} at the start, {} without the rule, {} with it ({} moves undone)",
                      on_edge(&off.layout), on_edge(&on.layout), on.edge_rejected);
            // two cells deep (edge_depth 2): neither the wall-side count nor the count within two cells of a wall rises
            let near = |x: &[crate::geometry::Bld]| x.iter().zip(&marked).filter(|(b, m)| **m && crate::seeds::wall_dist(&tiles, b.x, b.y, 2) <= 2).count();
            let m0 = near(&l);
            let deep = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy),
                              AnnealOpts { seed, iters: Some(3000), edge_hard: marked.clone(), edge_depth: 2, ..Default::default() }, &mut |_| {});
            assert!(deep.edge_rejected >= on.edge_rejected.min(1), "seed {seed}: the two-cell rule undid nothing");
            assert!(on_edge(&deep.layout) <= n0 && near(&deep.layout) <= m0, "seed {seed}: two cells deep, {} on the wall ({n0} at the start), {} within two cells ({m0})", on_edge(&deep.layout), near(&deep.layout));
            for (lay, _, _) in &deep.bests {
                assert!(on_edge(lay) <= n0 && near(lay) <= m0, "seed {seed}: a kept best of the two-cell rule has more near the wall than the start");
            }
            assert!(is_valid(&gd, &deep.layout, &tiles), "seed {seed}: the two-cell rule's undo left an invalid layout");
        }
    }

    /// REACH RULE (AnnealOpts.reach, reach.rs): over a walk that moves many buildings the number of harvesters with nothing
    /// of their resource in range never rises (not at the end, not in any kept best), moves are undone for it and the
    /// layout stays valid; with the option off nothing is undone for it.
    #[test]
    fn reach_rule_never_strands_a_harvester() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{is_valid, owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        use std::sync::Arc;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        for save in ["data/fixtures/save-3dec-2129.json", "data/fixtures/save-3dec-0230.json"] {
            let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo(save)) else { return };
            let gd = Arc::new(GameData::from_json_str(&g).unwrap());
            let town = Arc::new(Town::from_json_str(&s).unwrap());
            let tiles = owned_tiles(&town, &[]);
            let l = town_from_save(&town, &[]);
            let ctx = crate::layout::ctx_for(gd.clone(), town.clone(), &Default::default());
            let mk = crate::reach::marks(&ctx, &l, &ctx.launch, true);
            assert!(crate::reach::active(&mk), "{save}: no harvester to watch");
            let n = |x: &[crate::geometry::Bld]| crate::reach::count(&gd, x, &tiles, &mk);
            let n0 = n(&l);
            for seed in [3, 11] {
                let off = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, ..Default::default() }, &mut |_| {});
                let on = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, reach: mk.clone(), ..Default::default() }, &mut |_| {});
                eprintln!("{save} seed {seed}: stranded harvesters {n0} at the start, {} without the rule, {} with it ({} moves undone)", n(&off.layout), n(&on.layout), on.reach_rejected);
                assert_eq!(off.reach_rejected, 0, "{save} seed {seed}: the rule acted with the option off");
                assert!(on.reach_rejected > 0, "{save} seed {seed}: no move was undone (the test proves little)");
                assert!(n(&on.layout) <= n0, "{save} seed {seed}: {} stranded harvesters, {n0} at the start", n(&on.layout));
                for (lay, _, _) in &on.bests {
                    assert!(n(lay) <= n0, "{save} seed {seed}: a kept best has more stranded harvesters than the start");
                }
                assert!(is_valid(&gd, &on.layout, &tiles), "{save} seed {seed}: the rule's undo left an invalid layout");
                assert!(on.layout != l, "{save} seed {seed}: the anneal moved nothing");
            }
        }
    }

    /// RING RULE (AnnealOpts.reach with Marks.ring, reach.rs): over a walk that moves many buildings the number of tiles of
    /// another resource in a harvester's range never rises (not at the end, not in any kept best; the running count is
    /// checked against a recount after every accepted move, cfg(test)), moves are undone for it; with ring off, none.
    #[test]
    fn ring_rule_never_adds_a_wrong_tile() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{is_valid, owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        use std::sync::Arc;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        for save in ["data/fixtures/save-3dec-2129.json", "data/fixtures/save-3dec-0230.json"] {
            let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo(save)) else { return };
            let gd = Arc::new(GameData::from_json_str(&g).unwrap());
            let town = Arc::new(Town::from_json_str(&s).unwrap());
            let tiles = owned_tiles(&town, &[]);
            let l = town_from_save(&town, &[]);
            let ctx = crate::layout::ctx_for(gd.clone(), town.clone(), &Default::default());
            let mk = crate::reach::marks(&ctx, &l, &ctx.launch, true);
            assert!(mk.ring, "the ring rule is off by default");
            let n = |x: &[crate::geometry::Bld]| crate::reach::ring_count(&gd, x, &mk);
            let n0 = n(&l);
            for seed in [3, 11] {
                let off = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, reach: crate::reach::Marks { ring: false, ..mk.clone() }, ..Default::default() }, &mut |_| {});
                let on = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, reach: mk.clone(), ..Default::default() }, &mut |_| {});
                eprintln!("{save} seed {seed}: ring violations {n0} at the start, {} without the rule, {} with it ({} moves undone)", n(&off.layout), n(&on.layout), on.ring_rejected);
                assert_eq!(off.ring_rejected, 0, "{save} seed {seed}: the rule acted with ring off");
                assert!(on.ring_rejected > 0, "{save} seed {seed}: no move was undone (the test proves little)");
                assert!(n(&on.layout) <= n0, "{save} seed {seed}: {} ring violations, {n0} at the start", n(&on.layout));
                for (lay, _, _) in &on.bests {
                    assert!(n(lay) <= n0, "{save} seed {seed}: a kept best has more ring violations than the start");
                }
                assert!(is_valid(&gd, &on.layout, &tiles));
            }
        }
    }

    /// THE RING RULE FIRST (ringzero): from a town with ring violations, a walk keeps the moves that lower the count whatever
    /// their score (some of them only for that), its best has the fewest it saw (fewer than the start), and every kept best
    /// it hands the pick's screen has the best's count, no more.
    #[test]
    fn ring_first_lowers_the_count_whatever_the_score() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{is_valid, owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        use std::sync::Arc;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let mut forced = 0u64;
        for save in ["data/fixtures/save-3dec-2129.json", "data/fixtures/save-3dec-0230.json"] {
            let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo(save)) else { return };
            let gd = Arc::new(GameData::from_json_str(&g).unwrap());
            let town = Arc::new(Town::from_json_str(&s).unwrap());
            let tiles = owned_tiles(&town, &[]);
            let l = town_from_save(&town, &[]);
            let ctx = crate::layout::ctx_for(gd.clone(), town.clone(), &Default::default());
            let mk = crate::reach::marks(&ctx, &l, &ctx.launch, true);
            let n = |x: &[crate::geometry::Bld]| crate::reach::ring_count(&gd, x, &mk);
            let n0 = n(&l);
            assert!(n0 > 0, "{save}: no ring violation at the start (the test proves little)");
            for seed in [3, 11] {
                let on = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, keep_clean: 0, reach: mk.clone(), ..Default::default() }, &mut |_| {});
                let nb = n(&on.layout);
                eprintln!("{save} seed {seed}: ring violations {n0} at the start, {nb} in the best ({} moves kept for the count alone)", on.ring_forced);
                assert!(nb < n0, "{save} seed {seed}: the walk lowered nothing ({nb} of {n0})");
                for (lay, _, _) in &on.bests {
                    assert_eq!(n(lay), nb, "{save} seed {seed}: a kept best has another ring count than the best");
                }
                assert!(is_valid(&gd, &on.layout, &tiles));
                forced += on.ring_forced;
            }
        }
        assert!(forced > 0, "no move was kept for the count alone (the test proves little)");
    }

    /// THE RING RULE'S SPACING (Marks.space, reach.rs): over a walk that moves many buildings, harvesters included, the ring
    /// cells shared by two harvesters of one type never rise (not at the end, not in any kept best; the running count is
    /// checked against a recount after every accepted move, cfg(test)); with the spacing off the walk shares more.
    #[test]
    fn spacing_never_shares_more() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{is_valid, owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        use std::sync::Arc;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let mut acted = 0u64;
        for save in ["data/fixtures/save-3dec-2129.json", "data/fixtures/save-3dec-0230.json", "data/save.json"] {
            let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo(save)) else { return };
            let gd = Arc::new(GameData::from_json_str(&g).unwrap());
            let town = Arc::new(Town::from_json_str(&s).unwrap());
            let tiles = owned_tiles(&town, &[]);
            let l = town_from_save(&town, &[]);
            let ctx = crate::layout::ctx_for(gd.clone(), town.clone(), &Default::default());
            let mk = crate::reach::marks(&ctx, &l, &ctx.launch, true);
            assert!(mk.space, "the spacing is off by default");
            let n = |x: &[crate::geometry::Bld]| crate::reach::shared_count(&gd, x, &tiles, &mk);
            let n0 = n(&l);
            for seed in [3, 11] {
                let off = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, reach: crate::reach::Marks { space: false, ..mk.clone() }, ..Default::default() }, &mut |_| {});
                let on = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, reach: mk.clone(), ..Default::default() }, &mut |_| {});
                eprintln!("{save} seed {seed}: shared ring cells {n0} at the start, {} without the spacing, {} with it ({} moves undone)", n(&off.layout), n(&on.layout), on.space_rejected);
                assert_eq!(off.space_rejected, 0, "{save} seed {seed}: the spacing acted while off");
                acted += on.space_rejected;
                assert!(n(&on.layout) <= n0, "{save} seed {seed}: {} shared ring cells, {n0} at the start", n(&on.layout));
                for (lay, _, _) in &on.bests {
                    assert!(n(lay) <= n0, "{save} seed {seed}: a kept best shares more ring cells than the start");
                }
                assert!(is_valid(&gd, &on.layout, &tiles));
            }
        }
        assert!(acted > 0, "no move was undone for the spacing (the test proves little)");
    }

    /// ENCLOSED RULE (AnnealOpts.enclosed, enclosed.rs): over a walk that moves many buildings the number of resource
    /// tiles inside the building cluster never rises (not at the end, not in any kept best), moves are undone for it and
    /// the layout stays valid; with the option off (the default) nothing is undone for it and the walk closes tiles in.
    #[test]
    fn enclosed_rule_never_closes_a_tile_in() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{is_valid, owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        for save in ["data/fixtures/save-3dec-2129.json", "data/fixtures/save-3dec-0230.json"] {
            let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo(save)) else { return };
            let gd = GameData::from_json_str(&g).unwrap();
            let town = Town::from_json_str(&s).unwrap();
            let tiles = owned_tiles(&town, &[]);
            let l = town_from_save(&town, &[]);
            let inside = |x: &[crate::geometry::Bld]| crate::enclosed::count(&gd, x, &tiles);
            let n0 = inside(&l);
            for seed in [3, 11] {
                let off = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, ..Default::default() }, &mut |_| {});
                let on = anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed, iters: Some(3000), keep_bests: 8, enclosed: true, ..Default::default() }, &mut |_| {});
                eprintln!("{save} seed {seed}: inside the cluster {n0} at the start, {} without the rule, {} with it ({} moves undone)",
                          inside(&off.layout), inside(&on.layout), on.enclosed_rejected);
                assert_eq!(off.enclosed_rejected, 0, "{save} seed {seed}: the rule acted with the option off");
                assert!(on.enclosed_rejected > 0, "{save} seed {seed}: no move was undone (the test proves little)");
                assert!(inside(&on.layout) <= n0, "{save} seed {seed}: {} resource tiles inside the cluster, {n0} at the start", inside(&on.layout));
                for (lay, _, _) in &on.bests {
                    assert!(inside(lay) <= n0, "{save} seed {seed}: a kept best has more resource tiles inside the cluster than the start");
                }
                assert!(is_valid(&gd, &on.layout, &tiles), "{save} seed {seed}: the rule's undo left an invalid layout");
                assert!(on.layout != l, "{save} seed {seed}: the anneal moved nothing");
            }
        }
    }

    #[test]
    fn clock_until_default_is_off() {
        assert_eq!(super::AnnealOpts::default().clock_until, 0.0);
    }

    /// A scorer that cannot change its clock (set_clock: the trait default, false): clock_until changes nothing.
    #[test]
    fn clock_until_without_set_clock_changes_nothing() {
        use super::{anneal, AnnealOpts};
        use crate::geometry::{owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo("data/fixtures/save-2dec-pre-harvest5.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let town = Town::from_json_str(&s).unwrap();
        let tiles = owned_tiles(&town, &[]);
        let l = town_from_save(&town, &[]);
        let run = |clock_until: f64| {
            anneal(&gd, &l, &tiles, &l, &mut |_| Box::new(Toy), AnnealOpts { seed: 5, iters: Some(400), clock_until, ..Default::default() }, &mut |_| {})
        };
        let (a, b) = (run(0.0), run(0.5));
        assert_eq!((a.clock_at, b.clock_at), (0, 0));
        assert_eq!((a.iters, &a.layout, a.score, &a.launch), (b.iters, &b.layout, b.score, &b.launch));
        assert_eq!(a.bests.len(), b.bests.len());
    }

    /// clock_until on a real one-run scorer (layout::make_scorer) whose context starts on half the clock: the search
    /// switches at half its trial moves, leaves the context on the game's clock, and its best score is the game-clock
    /// score of the layout and launch it returns (a fresh scorer's total).
    #[test]
    fn clock_until_ends_on_the_games_clock() {
        use super::{anneal, AnnealOpts};
        use crate::economy::HarvestModel;
        use crate::harvest::{fixed_frame_dt, AimMode};
        use crate::layout::{ctx_for, make_scorer, ScoreOpts};
        use crate::score::build_start;
        use crate::town::Town;
        use crate::GameData;
        use std::sync::Arc;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let Some(g) = repo("web/app/src/data/gamedata.json") else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let o = ScoreOpts {
            aim: Some(AimMode::Scripted),
            harvest_model: Some(HarvestModel::Sim),
            frame_dt: fixed_frame_dt(172.0),
            one_run: Some(true),
            ..Default::default()
        };
        // the first fixture whose start scores differently on half the clock (the switch has something to change)
        let mut found = None;
        for f in ["data/fixtures/save-3dec-0230.json", "data/fixtures/save-3dec-1448.json", "data/fixtures/save-3dec-2129.json"] {
            let Some(s) = repo(f) else { continue };
            let ctx = ctx_for(gd.clone(), Arc::new(Town::from_json_str(&s).unwrap()), &o);
            assert!(ctx.det());
            let st = build_start(&ctx, &o.start_opts()).unwrap();
            ctx.clock_scale.set(0.5);
            ctx.hcache.borrow_mut().clear();
            let short = make_scorer(&ctx, &st.tiles, &st.base, &st.start).total(&st.start, None);
            ctx.clock_scale.set(1.0);
            ctx.hcache.borrow_mut().clear();
            let whole = make_scorer(&ctx, &st.tiles, &st.base, &st.start).total(&st.start, None);
            eprintln!("{f}: start scores {short} on half the clock, {whole} on the game's");
            if short != whole {
                found = Some((ctx, st, short, whole));
                break;
            }
        }
        let (ctx, st, short, whole) = found.expect("no fixture's start scores differently on half the clock");
        let (tiles, base, l) = (&st.tiles, &st.base, &st.start);
        ctx.clock_scale.set(0.5);
        ctx.hcache.borrow_mut().clear();
        let iters = 120;
        let r = anneal(&gd, l, tiles, base, &mut |x| make_scorer(&ctx, tiles, base, x),
                       AnnealOpts { seed: 7, iters: Some(iters), clock_until: 0.5, ..Default::default() }, &mut |_| {});
        assert_eq!(r.clock_at, iters / 2, "switched at half the trial moves");
        assert_eq!(ctx.clock_scale.get(), 1.0, "the context is left on the game's clock");
        ctx.hcache.borrow_mut().clear();
        let mut fresh = make_scorer(&ctx, tiles, base, &r.layout);
        if let Some(ln) = &r.launch {
            fresh.set_launch(ln);
        }
        let again = fresh.total(&r.layout, None);
        eprintln!("short {short}, whole {whole}; best {} (fresh game-clock total {again}), clock_at {}", r.score, r.clock_at);
        assert!((r.score - again).abs() <= 1e-9 * again.abs().max(1.0), "best {} is not the game-clock score {again}", r.score);
    }

    /// path_info's exits on the fixtures' one exact run (scripted aim, 1/172 s): every exit is a wood or stone tile
    /// (`pierced`) with a cell on the town's edge. Prints how many fixtures lose a worker that way.
    #[test]
    fn path_info_exits_are_pierced_edge_tiles() {
        use crate::economy::HarvestModel;
        use crate::geometry::{cells_of, tkey};
        use crate::harvest::{fixed_frame_dt, AimMode};
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::score::build_start;
        use crate::town::Town;
        use crate::GameData;
        use std::sync::Arc;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let Some(g) = repo("web/app/src/data/gamedata.json") else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let mut with_exits = Vec::new();
        for f in ["data/fixtures/save-3dec-0230.json", "data/fixtures/save-3dec-1448.json", "data/fixtures/save-3dec-1741.json",
                  "data/fixtures/save-3dec-2129.json", "data/fixtures/bench/town-1819.json", "data/fixtures/save-2dec-2342.json"] {
            let Some(s) = repo(f) else { continue };
            let town = Arc::new(Town::from_json_str(&s).unwrap());
            let o = ScoreOpts {
                aim: Some(AimMode::Scripted),
                harvest_model: Some(HarvestModel::Sim),
                frame_dt: fixed_frame_dt(172.0),
                one_run: Some(true),
                ..Default::default()
            };
            let ctx = ctx_for(gd.clone(), town.clone(), &o);
            assert!(ctx.det(), "{f}: one-run scoring");
            let st = build_start(&ctx, &o.start_opts()).unwrap();
            let launch = crate::sim::full_launch(&ctx.town, &ctx.launch);
            let pi = crate::sim::path_info(&ctx, &st.start, &st.tiles, &launch).expect("one-run scoring has a path");
            assert_eq!(pi.pierced.len(), st.start.len(), "{f}: pierced is per layout index");
            for (i, b) in st.start.iter().enumerate() {
                let ws = matches!(gd.roles(&b.ty).resource.as_deref(), Some("kWood") | Some("kStone"));
                assert!(!pi.pierced[i] || ws, "{f}: pierced[{i}] ({}) is not a wood or stone tile", b.ty);
                assert!(pi.pierced[i] || !ws || b.planned, "{f}: the wood/stone tile #{} ({}) is not marked pierced", b.id, b.ty);
            }
            assert!(pi.exits.windows(2).all(|w| w[0] < w[1]), "{f}: exits sorted, distinct");
            for &i in &pi.exits {
                let b = &st.start[i];
                assert!(pi.pierced[i], "{f}: exit #{} ({}) is not a wood or stone tile", b.id, b.ty);
                assert!(pi.dead_end.contains(&i), "{f}: exit #{} is a dead end too", b.id);
                let edge = cells_of(&gd, b).iter().any(|&(x, y)| {
                    [(1, 0), (-1, 0), (0, 1), (0, -1)].iter().any(|(dx, dy)| !st.tiles.contains(&tkey(x + dx, y + dy)))
                });
                assert!(edge, "{f}: exit #{} ({}) at ({}, {}) is not on an edge cell", b.id, b.ty, b.x, b.y);
            }
            eprintln!("{f}: exits {:?}", pi.exits.iter().map(|&i| (st.start[i].id, st.start[i].ty.clone(), st.start[i].x, st.start[i].y)).collect::<Vec<_>>());
            if !pi.exits.is_empty() {
                with_exits.push(f);
            }
        }
        eprintln!("fixtures whose one exact run loses a worker through a pierced tile: {with_exits:?}");
    }

    #[test]
    fn screen_set_matches_layout_py() {
        // layout.screen_set: floor(runs * (2j + 1) / 6) for j = 0..2, distinct and sorted
        assert_eq!(screen_set(12, 3), vec![2, 6, 10]);
        assert_eq!(screen_set(8, 3), vec![1, 4, 6]);
        assert_eq!(screen_set(3, 3), vec![0, 1, 2]);
        assert_eq!(screen_set(1, 3), vec![0]);
    }

    /// The game's launch rule inside the search, on the pre-harvest-5 town (layout.selftest_red_preview's fixture):
    /// the rule refuses x 16.93, 20 degrees (its first hit is a row-0 bottom face) and allows the game's own launch;
    /// an anneal started from the red launch re-aims it to the nearest legal one, and every state it keeps (its best
    /// and the bests it hands the final pick) has a launch the game allows.
    #[test]
    fn launch_rule_keeps_no_red_launch() {
        use super::{anneal, nearest_legal, AnnealOpts, Tune};
        use crate::economy::HarvestModel;
        use crate::fdlibm::{cos, radians, sin};
        use crate::geometry::{owned_tiles, town_from_save};
        use crate::harvest::AimMode;
        use crate::score::{make_ctx, CtxOpts};
        use crate::sim::{full_launch, launch_move, launch_range};
        use crate::town::{Launch, Town};
        use crate::GameData;
        use std::sync::Arc;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap();
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Arc::new(Town::from_json_str(&repo("data/fixtures/save-2dec-pre-harvest5.json")).unwrap());
        let tiles = owned_tiles(&town, &[]);
        let l = town_from_save(&town, &[]);
        let own = full_launch(&town, &Launch { x: 24.28359603881836, aim: [0.29433849453926086, 0.9557012915611267], order: None, staff: None });
        let a = radians(20.0);
        let red = Launch { x: 16.93125, aim: [cos(a), sin(a)], order: own.order.clone(), staff: None };
        let ctx = make_ctx(
            gd.clone(),
            town.clone(),
            &CtxOpts {
                launch: Some(own.clone()),
                save_launch: Some(own.clone()),
                aim: Some(AimMode::Scripted),
                harvest_model: Some(HarvestModel::Sim),
                staff: Some(Default::default()),
                ..Default::default()
            },
        );
        assert!(crate::sim::sim_mode(&ctx));
        let mut rule = crate::rules::launch_rule(&ctx, &l, &tiles, None);
        assert!((rule.ok)(&gd, &l, &own), "the game's own launch is allowed");
        assert!(!(rule.ok)(&gd, &l, &red), "x 16.93, 20 deg is red");
        let xr = launch_range(&tiles);
        let near = nearest_legal(&gd, &l, &red, xr, &mut rule.ok).expect("a legal launch near the red one");
        assert!((rule.ok)(&gd, &l, &near));
        assert!((near.x - red.x).abs() <= 2.0 * crate::decode::TILE, "re-aimed nearby: x {}", near.x);
        let r = anneal(
            &gd,
            &l,
            &tiles,
            &l,
            &mut |x| crate::layout::make_scorer(&ctx, &tiles, &l, x),
            AnnealOpts {
                seed: 3,
                iters: Some(150),
                tune: Some(Tune { launch: red.clone(), xr, mv: launch_move, staff: None }),
                keep_bests: 40,
                keep_clean: 20,
                launch_rule: Some(crate::rules::launch_rule(&ctx, &l, &tiles, None)),
                ..Default::default()
            },
            &mut |_| {},
        );
        assert!(r.start_reaimed && !r.launch_rule_off);
        let mut check = crate::rules::launch_rule(&ctx, &l, &tiles, None);
        assert!((check.ok)(&gd, &r.layout, r.launch.as_ref().unwrap()), "the best state's launch is allowed");
        for (bl, _, ln) in &r.bests {
            assert!((check.ok)(&gd, bl, ln.as_ref().unwrap()), "every kept state's launch is allowed");
        }
        // the launch not tuned (buy-next's movable relayout): the rule checks building moves against the fixed launch
        let r2 = anneal(
            &gd,
            &l,
            &tiles,
            &l,
            &mut |x| crate::layout::make_scorer(&ctx, &tiles, &l, x),
            AnnealOpts {
                seed: 5,
                iters: Some(150),
                launch_rule: Some(crate::rules::launch_rule(&ctx, &l, &tiles, Some(own.clone()))),
                ..Default::default()
            },
            &mut |_| {},
        );
        assert!(!r2.launch_rule_off && r2.launch.is_none());
        assert!((check.ok)(&gd, &r2.layout, &own), "the fixed launch stays allowed on the best layout");
    }
}
