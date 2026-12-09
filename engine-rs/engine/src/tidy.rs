//! THE TIDY PASS and the stranded/idle report (director, 8 Dec: one search for everything). layout.py's final pick ran it
//! since #355, but the helper's and the website's search (layout::search) did not, so a 2-minute search on v0.2.59 left
//! stone, wood and wheat tiles stranded inside the building block. Now both run this code: layout::search after its
//! staffing climb, layout.py through `bxp anneal`'s tidy request (cli/src/anneal.rs run_tidy).
//!
//! From a finished layout: SEEDS near-greedy searches (temperature T0 down to T1, ITERS moves each) where only the
//! stranded harvesters (built harvesters with no tile of their resource in range), the idle tiles (no harvester of their
//! resource in range, never bounced on the one exact run) and the tiles and harvesters of those resources move, with
//! trade moves on (TRADE). The launch stays the one given (no launch moves). The caller keeps a result only when its one
//! exact run beats the layout's own and it keeps every rule.

use crate::bits::{bit, bits_of};
use crate::gamedata::GameData;
use crate::geometry::{Bld, Tiles};
use crate::score::{relations, ScoreCtx, VArg};
use crate::search::{anneal, AnnealOpts, Screen};
use crate::town::Launch;
use std::sync::Arc;

/// Moves per tidy search (layout.py TIDY iters; 8 Dec: his town +0.62 % over 16 paired chains, none lower).
pub const ITERS: u64 = 3000;
/// Tidy searches, seeds SEED0.. (layout.py TIDY seeds, TIDY_SEED).
pub const SEEDS: u32 = 4;
pub const SEED0: u32 = 7001;
/// Trade moves' share in the tidy searches (search.rs TRADE_P is 0 for the main search: measured no gain there).
pub const TRADE: f64 = 0.05;
pub const T0: f64 = 1.0;
pub const T1: f64 = 0.3;
/// With a wall time (the page's and the helper's search): the share of the search's own seconds kept for the tidy, and
/// the tidy searches it is split over (fewer, longer ones than ITERS' SEEDS: 8 Dec, a 2-minute search left ~2 s each).
pub const WALL_SHARE: f64 = 0.2;
pub const WALL_SEEDS: u32 = 2;
/// WIDE moves (off; 8 Dec, the maintainer's three "obvious" moves for a tile nothing reaches): half the draws and half the trades
/// start from a stranded tile, every one-cell building that is not a tile (never the Wishing Well) is a swap partner, and
/// the big buildings within 3 cells of the patch may trade into it. Measured on his town (the site's search, fixed moves,
/// seed 6, every trial move traced): of 1,169 swaps of a stranded tile with a reached tile of another type 16 were kept
/// (median -2,862: what it pushes out loses its harvest, and the workers' paths change), of 22 swaps with a decoration
/// (Idols) none scored higher, of 67 trades into the patch none (median -5,670); the tidy ended at 43,135 against
/// 44,197 without them. BXP_TIDY_FOCUS=1 turns them on to measure again (notes/search-options-off.md).
pub const WIDE: bool = false;
/// VALUE PAIRS (8 Dec, director: pick the swap partner by value, not at random): for each tile nothing reaches, the cells
/// inside a harvester's range of its resource, cheapest first: a tile of another resource by what it brings where it is
/// (its bounces on the one exact run plus PAIR_RANGE_W for each harvester of its own resource that has it in range), and an
/// inert one-cell building (no harvest, resource, aura, stat or launch; never the Wishing Well) at 0. Half the tidy's
/// draws (PAIR_P) swap a stranded tile with one of its PAIR_TOP cheapest. BXP_TIDY_PAIRS=0/1 overrides (A/B).
/// Off: on his town (the site's search, fixed moves, 8 seeds) -1.00 %, SE 1.18 %, 3 better and 3 worse, no fewer idle
/// tiles; only 4 of 15 stranded tiles had a partner (notes/search-options-off.md).
pub const PAIRS: bool = false;
pub const PAIR_P: f64 = 0.5;
pub const PAIR_TOP: usize = 3;
pub const PAIR_KEEP: usize = 8;
pub const PAIR_RANGE_W: f64 = 50.0;

/// Whether the value pairs are on (PAIRS, or BXP_TIDY_PAIRS).
pub fn pairs_on() -> bool {
    std::env::var("BXP_TIDY_PAIRS").map(|v| v != "0").unwrap_or(PAIRS)
}

/// What a layout leaves idle on its one exact run (layout.py stranded()): layout indices of the built harvesters with no
/// tile of their resource in range, and of the resource tiles (wheat, wood, stone) no harvester of their resource has in
/// range and the harvest never bounced off. res: each one's resource (RES index).
#[derive(Clone, Debug, Default)]
pub struct Stranded {
    pub harvesters: Vec<(usize, i32)>,
    pub idle: Vec<(usize, i32)>,
    /// tiles per resource (built, wheat / wood / stone), and harvesters per resource
    pub tiles_by_res: Vec<(i32, usize)>,
    pub harv_by_res: Vec<(i32, usize)>,
    /// capacity (GetResourceCapacity at its level) of each idle tile, in `idle` order
    pub idle_cap: Vec<f64>,
    /// per layout index: the resource of a resource tile, and of a built harvester's harvest (movable's partners)
    pub tile_of: Vec<Option<i32>>,
    pub harv_of: Vec<Option<i32>>,
    /// VALUE PAIRS: per idle tile (by id), the ids of its partners in range of a harvester of its resource, cheapest first
    pub pairs: Vec<(i64, Vec<i64>)>,
}

fn tile_res(r: i32) -> bool {
    r == 1 || r == 2 || r == 3 // economy dead_res: wheat, wood, stone
}

pub fn stranded(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Stranded {
    let r = relations(ctx, l, tiles, false, VArg::None, launch, false);
    let m = &r.model;
    // the harvesting sources (workstations and harvesting houses: src_code 0/1) with a harvest that counts, and the
    // scaffold harvesters (src_code 0 with harv_built): as tile_rule and layout.py tile_rows count them
    let mut harv_src: Vec<(usize, i32)> = Vec::new(); // (source k, resource)
    let mut site_src: Vec<(usize, i32)> = Vec::new();
    for (k, _) in &r.active {
        let k = *k;
        if m.src_code[k] > 1 {
            continue;
        }
        let i = m.src[k].0;
        if let Some((hres, _, secs, hw)) = m.b[i].harv {
            if hw > 0.0 && secs.is_some_and(|x| x != 0.0 && !x.is_nan()) {
                harv_src.push((k, hres));
            }
        } else if m.src_code[k] == 0 {
            if let Some(hb) = m.b[i].harv_built {
                site_src.push((k, hb.0));
            }
        }
    }
    let hk = |k: usize| -> &[u32] { &r.active.iter().find(|(kk, _)| *kk == k).unwrap().1 };
    let mut out = Stranded {
        tile_of: (0..l.len()).map(|i| m.b[i].tile.map(|t| t.0)).collect(),
        harv_of: (0..l.len())
            .map(|i| m.b[i].harv.filter(|h| h.2.is_some_and(|x| x != 0.0 && !x.is_nan())).map(|h| h.0))
            .collect(),
        ..Default::default()
    };
    // harvesters: a building is stranded when none of its harvesting sources has a tile of its resource in range
    let mut seen: Vec<usize> = Vec::new();
    for &(k, hres) in &harv_src {
        let i = m.src[k].0;
        if l[i].planned || seen.contains(&i) {
            continue;
        }
        seen.push(i);
        let any = harv_src.iter().filter(|(k2, _)| m.src[*k2].0 == i).any(|&(k2, hr)| {
            bits_of(hk(k2)).iter().any(|&j| m.b[j].tile.is_some_and(|t| t.0 == hr) && !l[j].planned)
        });
        match out.harv_by_res.iter_mut().find(|(rr, _)| *rr == hres) {
            Some(e) => e.1 += 1,
            None => out.harv_by_res.push((hres, 1)),
        }
        if !any {
            out.harvesters.push((i, hres));
        }
    }
    let bounces = r.harvest.as_ref().map(|h| h.bounces.clone());
    for &t in &m.tiles {
        if l[t].planned {
            continue;
        }
        let Some((res, _, cap)) = m.b[t].tile else { continue };
        if !tile_res(res) {
            continue;
        }
        match out.tiles_by_res.iter_mut().find(|(rr, _)| *rr == res) {
            Some(e) => e.1 += 1,
            None => out.tiles_by_res.push((res, 1)),
        }
        let in_range = harv_src.iter().chain(site_src.iter()).any(|&(k, hr)| hr == res && bit(hk(k), t));
        let bounced = bounces.as_ref().is_some_and(|b| b.get(t).copied().unwrap_or(0.0) > 0.0);
        if !in_range && !bounced {
            out.idle.push((t, res));
            out.idle_cap.push(cap.unwrap_or(0.0));
        }
    }
    // VALUE PAIRS: the cells a stranded tile would be reached in, cheapest first
    let gd = &*ctx.gd;
    let inert = |j: usize| -> bool {
        let b = &l[j];
        let ro = gd.roles(&b.ty);
        let cells = gd.def(&b.ty).fp.first().map(|f| f.cells.len()).unwrap_or(1);
        cells == 1 && m.b[j].tile.is_none() && ro.harvest.is_none() && !ro.has_resource && ro.aura.is_none() && !ro.launch && !ro.stat
            && b.ty != "kWishingWell"
    };
    let value = |j: usize| -> Option<f64> {
        if let Some((r2, _, _)) = m.b[j].tile {
            let own = harv_src.iter().filter(|&&(k, hr)| hr == r2 && bit(hk(k), j)).count() as f64;
            Some(bounces.as_ref().and_then(|b| b.get(j).copied()).unwrap_or(0.0) + PAIR_RANGE_W * own)
        } else if inert(j) {
            Some(0.0)
        } else {
            None
        }
    };
    for &(t, res) in &out.idle {
        // (the harvesters' masks hold only the tiles of their own resource: the range itself, as relations() draws it)
        let hs: Vec<(usize, f64)> = harv_src
            .iter()
            .filter(|(_, hr)| *hr == res)
            .map(|(k, _)| m.src[*k].0)
            .map(|i| (i, crate::geometry::range_world(gd, &l[i])))
            .collect();
        let mut c: Vec<(f64, i64)> = (0..l.len())
            .filter(|&j| {
                j != t && !l[j].planned && m.b[j].tile.is_none_or(|x| x.0 != res)
                    && hs.iter().any(|&(i, rr)| crate::geometry::in_range_r(gd, &l[i], &l[j], rr))
            })
            .filter_map(|j| value(j).map(|v| (v, l[j].id)))
            .collect();
        c.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1)));
        c.truncate(PAIR_KEEP);
        if !c.is_empty() {
            out.pairs.push((l[t].id, c.into_iter().map(|x| x.1).collect()));
        }
    }
    out
}

/// The ids the tidy may move (layout.py tidy_movable): the stranded harvesters and idle tiles, with every resource tile
/// and every built harvester of their resources as the partners a swap or a trade needs. Empty: nothing stranded.
pub fn movable(gd: &GameData, l: &[Bld], s: &Stranded) -> Vec<i64> {
    if s.harvesters.is_empty() && s.idle.is_empty() {
        return vec![];
    }
    let res: Vec<i32> = s.harvesters.iter().chain(s.idle.iter()).map(|(_, r)| *r).collect();
    let mut ids: Vec<i64> = s.harvesters.iter().chain(s.idle.iter()).map(|(i, _)| l[*i].id).collect();
    let wide = std::env::var("BXP_TIDY_FOCUS").map(|v| v != "0").unwrap_or(WIDE);
    let near = |b: &Bld| s.idle.iter().chain(s.harvesters.iter()).any(|(t, _)| (l[*t].x - b.x).abs() <= 3 && (l[*t].y - b.y).abs() <= 3);
    for (i, b) in l.iter().enumerate() {
        if b.planned || ids.contains(&b.id) {
            continue;
        }
        let tile = s.tile_of[i].is_some_and(|t| res.contains(&t));
        let harv = gd.roles(&b.ty).harvest.is_some() && s.harv_of[i].is_some_and(|h| res.contains(&h));
        let cells = gd.def(&b.ty).fp.first().map(|f| f.cells.len()).unwrap_or(1);
        // (8 Dec, the maintainer: a tile nothing reaches is worth 0 where it is) every one-cell building that is not a resource
        // tile is a swap partner (a decoration in the reached area for a stranded tile), and a building of several cells
        // next to the stranded patch may trade into it (the tiles there move into the cells it left)
        let one_cell = wide && cells == 1 && s.tile_of[i].is_none() && b.ty != "kWishingWell" && !gd.roles(&b.ty).launch;
        let big_near = wide && cells > 1 && near(b);
        if tile || harv || one_cell || big_near {
            ids.push(b.id);
        }
    }
    // VALUE PAIRS: the partners move too
    if pairs_on() {
        for (_, ps) in &s.pairs {
            for p in ps {
                if !ids.contains(p) {
                    ids.push(*p);
                }
            }
        }
    }
    ids.sort();
    ids
}

/// One tidy search's result: its best layout, the anneal's score, its seed and how many buildings it moved.
#[derive(Clone, Debug)]
pub struct TidyRun {
    pub layout: Vec<Bld>,
    pub score: f64,
    pub seed: u32,
    pub moved: usize,
}

/// What the tidy searches tried: their count and their trial moves in all.
#[derive(Clone, Copy, Debug, Default)]
pub struct Tried {
    pub searches: usize,
    pub moves: u64,
}

/// The tidy searches from `l` at `ctx.launch` (the caller builds ctx with the launch to keep, staffing included):
/// `seeds` of them, `iters` moves each (or until `seconds` per search, whichever comes first). Returns the stranded report
/// of `l` and the searches that changed the layout, best score first.
#[allow(clippy::too_many_arguments)]
pub fn run(
    gd: &Arc<GameData>,
    ctx: &ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    screen: Option<Screen>,
    iters: u64,
    seeds: &[u32],
    seconds: Option<f64>,
    abort: Option<Arc<std::sync::atomic::AtomicBool>>,
    // WEDGE LOCK (the pick's own, #359): the tidy keeps it like every step after the pick
    lock: Option<crate::zones::WedgeLock>,
) -> (Stranded, Vec<TidyRun>, Tried) {
    let launch = ctx.launch.clone();
    let s = stranded(ctx, l, tiles, &launch);
    let mov = movable(gd, l, &s);
    let mut tried = Tried::default();
    if mov.is_empty() {
        return (s, vec![], tried);
    }
    // the stranded ones go first in half the draws (search.rs TIDY FOCUS); BXP_TIDY_TRACE prints their trial moves
    let focus: Vec<i64> = s.idle.iter().chain(s.harvesters.iter()).map(|(i, _)| l[*i].id).collect();
    let focus_on = std::env::var("BXP_TIDY_FOCUS").map(|v| v != "0").unwrap_or(WIDE);
    let trace = if std::env::var("BXP_TIDY_TRACE").is_ok() { focus.clone() } else { vec![] };
    if !trace.is_empty() {
        eprintln!("TIDY idle {} harvesters {} pairs {} (on {}): {:?}", s.idle.len(), s.harvesters.len(), s.pairs.len(), pairs_on(),
                  s.pairs.iter().take(3).collect::<Vec<_>>());
    }
    let mut out = Vec::new();
    for &seed in seeds {
        let pairs = if pairs_on() { s.pairs.clone() } else { vec![] };
        let focus = if focus_on { focus.clone() } else { vec![] };
        let r = climb(gd, ctx, l, tiles, base, screen.clone(), AnnealOpts { seed, iters: Some(iters), seconds, movable: Some(mov.clone()), t0: T0, focus, pairs, trace: trace.clone(), ..Default::default() }, abort.clone(), lock.clone());
        tried.searches += 1;
        tried.moves += r.iters;
        let moved = r.layout.iter().zip(l.iter()).filter(|(a, b)| (a.x, a.y, a.rot) != (b.x, b.y, b.rot)).count();
        if moved > 0 {
            out.push(TidyRun { layout: r.layout, score: r.score, seed, moved });
        }
    }
    out.sort_by(|a, b| b.score.partial_cmp(&a.score).unwrap_or(std::cmp::Ordering::Equal));
    (s, out, tried)
}

/// One climb from `l` at the context's launch (the tidy pass's and polish's): `what` gives the seed, the budget, the
/// start temperature and which buildings move; every hard rule of the search is kept.
#[allow(clippy::too_many_arguments)]
fn climb(
    gd: &Arc<GameData>,
    ctx: &ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    screen: Option<Screen>,
    what: AnnealOpts,
    abort: Option<Arc<std::sync::atomic::AtomicBool>>,
    lock: Option<crate::zones::WedgeLock>,
) -> crate::search::AnnealResult {
    let launch = ctx.launch.clone();
    let sim = crate::sim::sim_mode(ctx);
    anneal(
        gd,
        l,
        tiles,
        base,
        &mut |x| {
            let mut sc = crate::layout::make_scorer(ctx, tiles, base, x);
            sc.set_launch(&launch);
            sc
        },
        AnnealOpts {
            abort,
            t1: T1,
            trade_p: TRADE,
            screen,
            repair: Some(crate::score::repair_info(ctx, l)),
            launch_rule: if sim { Some(crate::rules::launch_rule(ctx, l, tiles, Some(launch.clone()))) } else { None },
            draw_every: crate::search::draw_every(ctx),
            lock,
            // EDGE RULE (seeds::EDGE_HARD): the tidy keeps it like the search
            edge_hard: if ctx.edge_hard && ctx.det() { crate::seeds::edge_pierced(ctx, l, &launch) } else { vec![] },
            edge_depth: ctx.edge_depth,
            // ENCLOSED RULE (enclosed.rs): the tidy closes no resource tile in either
            enclosed: ctx.enclosed,
            // REACH RULE (reach.rs): nor strands a harvester
            reach: if ctx.reach { crate::reach::marks(ctx, l, &launch, ctx.edge_hard && ctx.det()) } else { Default::default() },
            ..what
        },
        &mut |_| {},
    )
}

/// THE LEFTOVER TIME of a timed search (9 Dec: the search time is the whole time, and is used): after the tidy
/// pass, `seconds` of local moves of every building from the pick at its launch (temperature `t0` down to T1). The
/// caller keeps the result only if it scores strictly higher, as the tidy's.
#[allow(clippy::too_many_arguments)]
pub fn polish(
    gd: &Arc<GameData>,
    ctx: &ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    screen: Option<Screen>,
    t0: f64,
    seconds: f64,
    abort: Option<Arc<std::sync::atomic::AtomicBool>>,
    lock: Option<crate::zones::WedgeLock>,
) -> (Vec<Bld>, usize, u64) {
    let r = climb(gd, ctx, l, tiles, base, screen, AnnealOpts { seed: SEED0, seconds: Some(seconds), t0, ..Default::default() }, abort, lock);
    let moved = r.layout.iter().zip(l.iter()).filter(|(a, b)| (a.x, a.y, a.rot) != (b.x, b.y, b.rot)).count();
    (r.layout, moved, r.iters)
}

/// The report's text for a stranded result (layout.py stranded_text).
pub fn text(gd: &GameData, l: &[Bld], s: &Stranded) -> String {
    let names: Vec<String> = s
        .harvesters
        .iter()
        .map(|(i, _)| format!("{} #{} at ({},{})", gd.def(&l[*i].ty).name.clone().unwrap_or_default(), l[*i].id, l[*i].x, l[*i].y))
        .collect();
    format!(
        "{} harvesters with no tile of their resource in range{}, {} resource tiles nothing harvests",
        s.harvesters.len(),
        if names.is_empty() { String::new() } else { format!(" ({})", names.join(", ")) },
        s.idle.len()
    )
}

fn res_name(r: i32) -> &'static str {
    match r {
        0 => "gold",
        1 => "wheat",
        2 => "wood",
        3 => "stone",
        4 => "crystal",
        _ => "?",
    }
}

/// The fault report of a final layout (layout.py fault_check (1) and (2)): every harvester with no tile of its resource
/// in range and every tile nothing reaches, with where it is, its capacity and why it stays (`why`: the tidy pass ran
/// and found no higher move, or it did not run). {"harvesters": [...], "idle": [...], "counts": {...}, "text"}.
pub fn faults_json(gd: &GameData, l: &[Bld], s: &Stranded, why: &str) -> serde_json::Value {
    use serde_json::json;
    let name = |i: usize| gd.def(&l[i].ty).name.clone().unwrap_or_default();
    let hv: Vec<serde_json::Value> = s
        .harvesters
        .iter()
        .map(|&(i, r)| json!({"id": l[i].id, "name": name(i), "x": l[i].x, "y": l[i].y, "res": res_name(r)}))
        .collect();
    let idle: Vec<serde_json::Value> = s
        .idle
        .iter()
        .zip(s.idle_cap.iter())
        .map(|(&(i, r), c)| json!({"id": l[i].id, "name": name(i), "x": l[i].x, "y": l[i].y, "res": res_name(r), "capacity": c}))
        .collect();
    let mut parts: Vec<String> = s
        .harvesters
        .iter()
        .map(|&(i, r)| format!("{} #{} at ({},{}) has no {} in range", name(i), l[i].id, l[i].x, l[i].y, res_name(r)))
        .collect();
    for (r, n_all) in &s.tiles_by_res {
        let n = s.idle.iter().filter(|(_, rr)| rr == r).count();
        if n > 0 {
            let cap: f64 = s.idle.iter().zip(s.idle_cap.iter()).filter(|((_, rr), _)| rr == r).map(|(_, c)| c).sum();
            let nh = s.harv_by_res.iter().find(|(rr, _)| rr == r).map(|x| x.1).unwrap_or(0);
            parts.push(format!(
                "{n} of {n_all} {} tiles never reached, capacity {:.0}{}",
                res_name(*r),
                cap,
                if nh == 0 { " (no harvester of it in the town)" } else { "" }
            ));
        }
    }
    let text = if parts.is_empty() { "none".to_string() } else { format!("{}: {} ({why})", parts.len(), parts.join("; ")) };
    json!({"harvesters": hv, "idle": idle, "why": why,
           "counts": {"harvesters_none": s.harvesters.len(), "idle_tiles": s.idle.len()}, "text": text})
}
