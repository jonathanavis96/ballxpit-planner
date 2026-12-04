//! Wedges: a worker running along the narrow slot between a chunk cover and a building, adding up to 10 bounces a
//! frame (the 10 sub-steps of BaseMgr.MoveBalls) until it leaves the slot again (notes/wedge.md).
//!
//! The slots come from the scene's wall boxes (harvest::COVER, audit #3): the cover of a chunk that is not bought ends
//! 0.0075 left of the cells of the bought chunk to its right (a vertical slot 0.0075 wide beside that chunk's first
//! column) and 0.1035 below the cells of the bought chunk above it (a horizontal slot 0.1035 tall under that chunk's
//! bottom row). Covers on the other two sides reach into the bought cells, and adjacent buildings share their faces, so
//! nothing else leaves a gap with parallel faces.
//!
//! A worker gets in only at an open end of a slot (a cell beside it with no box collider), by hitting the cover within
//! one leg of the corner of the first building; it then moves along the slot one leg per bounce (0.0075 x tan(angle)
//! along a vertical slot), turns at a closed end (a building or wall across the slot) and leaves at an open one. Its
//! aim keeps the launch's |dx|, |dy| (box faces are axis-aligned), so the legs and the bounces per wedge follow from
//! the launch angle and the slot's length.

use crate::economy::{StockParam, Values};
use crate::geometry::{tkey, Bld, Tiles};
use crate::harvest::{
    aggregate_runs, pack, run_full, sample_stock, town_bonuses, Effect, Field, Kind, Pack, PyRandom, RunCore, RunResult, RunScratch,
    COVER, TILE,
};
use crate::score::{values, ScoreCtx};
use crate::sim::{full_launch, stage_crew, stage_mask, stage_of, stock_model, value_of};
use crate::town::Launch;

/// Two bounces of one worker closer than this are one leg of a wedge (the horizontal slot is 0.1035 tall; a leg along it
/// at the steepest launch, 20 degrees from vertical, is under 0.11 long).
pub const LEG_MAX: f64 = 0.12;
/// Legs in a row that make a wedge (a corner hit gives two or three short legs; a slot gives tens to thousands).
pub const MIN_LEGS: usize = 20;

/// The gap a cover leaves beside a bought chunk's cells: x0 - x1 of the slot left of column 8i (vertical), y0 - y1 of
/// the slot under row 6j (horizontal).
pub const LEFT_GAP: (f64, f64) = (COVER.2 - 9.0, -0.5 * TILE);
pub const BOTTOM_GAP: (f64, f64) = (COVER.3 - 6.75, -0.5 * TILE);

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Side {
    /// Left of a bought chunk whose left neighbour is not bought: vertical, 0.0075 wide.
    Left,
    /// Under a bought chunk whose lower neighbour is not bought: horizontal, 0.1035 tall.
    Bottom,
}

/// One slot: the chunk it borders, its gap across (world), and the cells along it (column 8i rows up, or row 6j
/// columns right), each with the shape that faces the slot: a box building's layout index, or None (no face: an
/// open stretch, also a circle's or a wheat field's cell).
#[derive(Clone, Debug)]
pub struct Slot {
    pub side: Side,
    pub chunk: (i64, i64),
    pub gap: (f64, f64),
    pub cells: Vec<((i64, i64), Option<usize>)>,
}

impl Slot {
    /// Runs of cells with a face: (first cell index, last cell index, open below/left, open above/right). A run is
    /// enterable at an open end only; a closed end is a wall (board or cover) or the slot's continuation in the next chunk.
    pub fn faced_runs(&self) -> Vec<(usize, usize)> {
        let mut out = Vec::new();
        let mut i = 0;
        while i < self.cells.len() {
            if self.cells[i].1.is_some() {
                let j0 = i;
                while i + 1 < self.cells.len() && self.cells[i + 1].1.is_some() {
                    i += 1;
                }
                out.push((j0, i));
            }
            i += 1;
        }
        out
    }
}

fn bought(tiles: &Tiles, i: i64, j: i64) -> bool {
    tiles.contains(&tkey(8 * i, 6 * j))
}

/// The slots of the bought chunks of `tiles`, with the field's shapes along them.
pub fn slots(field: &Field, tiles: &Tiles) -> Vec<Slot> {
    let mut chunks: Vec<(i64, i64)> = Vec::new();
    for &k in tiles.iter() {
        let c = (crate::geometry::tx(k).div_euclid(8), crate::geometry::ty(k).div_euclid(6));
        if !chunks.contains(&c) && bought(tiles, c.0, c.1) {
            chunks.push(c);
        }
    }
    chunks.sort();
    let face = |x: i64, y: i64| -> Option<usize> {
        let s = *field.cells.get(&tkey(x, y))?;
        if s < 0 {
            return None;
        }
        match field.kind[s as usize] {
            Some(Kind::Sq) => Some(s as usize),
            _ => None,
        }
    };
    let mut out = Vec::new();
    for &(i, j) in &chunks {
        // the board's own walls reach into the outer cells (audit #14): chunk column 0 has no slot on its left
        if i > 0 && !bought(tiles, i - 1, j) {
            let x = 8 * i;
            out.push(Slot {
                side: Side::Left,
                chunk: (i, j),
                gap: (9.0 * i as f64 + LEFT_GAP.0, 9.0 * i as f64 + LEFT_GAP.1),
                cells: (6 * j..6 * j + 6).map(|y| ((x, y), face(x, y))).collect(),
            });
        }
        if j > 0 && !bought(tiles, i, j - 1) {
            let y = 6 * j;
            out.push(Slot {
                side: Side::Bottom,
                chunk: (i, j),
                gap: (6.75 * j as f64 + BOTTOM_GAP.0, 6.75 * j as f64 + BOTTOM_GAP.1),
                cells: (8 * i..8 * i + 8).map(|x| ((x, y), face(x, y))).collect(),
            });
        }
    }
    out
}

/// One wedge in a simulated harvest: the worker (launch order), its first and last bounce time, the legs (bounces) in
/// it and the hits each building took in it (layout index, hits).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Wedge {
    pub worker: usize,
    pub t0: f64,
    pub t1: f64,
    pub legs: usize,
    pub hits: Vec<(usize, i32)>,
}

impl Wedge {
    pub fn hits_on(&self, s: usize) -> i32 {
        self.hits.iter().filter(|h| h.0 == s).map(|h| h.1).sum()
    }
}

/// The wedges in a run's bounce log (RunScratch.at_log: t, worker, shape (walls < 0), x, y after the bounce): runs of
/// at least `min_legs` bounces of one worker, each within LEG_MAX of the one before, at least one of them on a wall.
pub fn find(at: &[(f64, usize, i32, f64, f64)], min_legs: usize) -> Vec<Wedge> {
    let nw = at.iter().map(|e| e.1 + 1).max().unwrap_or(0);
    let mut per: Vec<Vec<(f64, i32, f64, f64)>> = vec![Vec::new(); nw];
    for &(t, w, s, x, y) in at {
        per[w].push((t, s, x, y));
    }
    let mut out = Vec::new();
    for (w, evs) in per.iter().enumerate() {
        let mut i = 0;
        while i < evs.len() {
            let mut j = i;
            while j + 1 < evs.len() {
                let (a, b) = (evs[j], evs[j + 1]);
                if (b.2 - a.2).hypot(b.3 - a.3) < LEG_MAX {
                    j += 1;
                } else {
                    break;
                }
            }
            let run = &evs[i..=j];
            if run.len() >= min_legs && run.iter().any(|e| e.1 < 0) {
                let mut hits: Vec<(usize, i32)> = Vec::new();
                for e in run.iter().filter(|e| e.1 >= 0) {
                    match hits.iter_mut().find(|h| h.0 == e.1 as usize) {
                        Some(h) => h.1 += 1,
                        None => hits.push((e.1 as usize, 1)),
                    }
                }
                out.push(Wedge { worker: w, t0: run[0].0, t1: run[run.len() - 1].0, legs: run.len(), hits });
            }
            i = j + 1;
        }
    }
    out
}

/// One simulated harvest with its wedges: the pack, a launch, the run seed (frame times, Gold Mine rolls) and the stock
/// drawn from `stock` with PyRandom(stock_seed) (harvest_sim.sample_stock, as ensemble_stock draws it; empty: the
/// pack's stock).
pub fn probe(p: &Pack, lx: f64, aim: [f64; 2], seed: u64, stock: &[StockParam], stock_seed: i64, sc: &mut RunScratch) -> (RunResult, Vec<Wedge>) {
    let mut held: Vec<i32> = p.held.clone();
    if !stock.is_empty() {
        let mut r = PyRandom::from_i64(stock_seed);
        for (i, v) in sample_stock(stock, Some(&mut r)) {
            held[i] = v.trunc().max(0.0) as i32;
        }
    }
    sc.at_log = Some(Vec::new());
    let r = run_full(p, lx, aim[0], aim[1], seed, false, Some(&held), sc, None, None);
    let at = sc.at_log.take().unwrap_or_default();
    let w = find(&at, MIN_LEGS);
    (r, w)
}

/// A town ready for wedge probes: the stage's field (f32 ball movement when `exact_f32`), the pack with the crew the
/// launch sends, the stock model the score samples from, and the score's values (gold equivalents).
pub struct Setup {
    pub field: Field,
    pub pack: Pack,
    pub stock: Vec<StockParam>,
    pub values: Values,
    pub tiles: Tiles,
    pub slots: Vec<Slot>,
}

pub fn setup(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, build_all: bool, exact_f32: bool) -> Setup {
    let bmask = stage_mask(l, build_all);
    let stage = stage_of(l, &bmask);
    let mut fo = ctx.field_opts_of(launch);
    fo.exact_f32 = exact_f32;
    let field = Field::new(&ctx.gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &fo);
    let crew = stage_crew(ctx, l, &bmask, &full_launch(&ctx.town, launch));
    let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
    let pack = pack(&field, &crew, None, ce, sm);
    let stock = stock_model(ctx, l, tiles, build_all);
    let values = values(ctx).0.clone();
    let slots = slots(&field, tiles);
    Setup { field, pack, stock, values, tiles: tiles.clone(), slots }
}

impl Setup {
    /// One run's value in gold equivalents (the score's value_of: resources, build points and gold).
    pub fn value(&self, r: &RunResult) -> f64 {
        let core = RunCore { bounces: r.bounces.clone(), took: r.took.clone(), bp: r.bp.clone(), gold: r.gold, max_wb: r.wb.iter().copied().max().unwrap_or(0), wedge: r.wedge.clone(), slow: r.slow.clone(), town: None };
        let e = aggregate_runs(&self.field.res, self.field.n, std::iter::once(&core));
        value_of(&self.values, &e.collected, e.bp, e.gold, true)
    }

    /// What a hit on layout index i pays: "gold mine" (first 100 a harvest), "monastery" (first 100: clock),
    /// "haunted house" (first 2-11: speed), "iron fortress" (every hit: points to the sites in range), "site" (a scaffold
    /// or upgrade: its points), "resource" (its stock), or "" (nothing).
    pub fn payer(&self, i: usize) -> &'static str {
        if let Some(e) = &self.field.effect[i] {
            return match e {
                Effect::Mine { .. } => "gold mine",
                Effect::Monk { .. } => "monastery",
                Effect::Haunt { .. } => "haunted house",
                Effect::Fort { .. } => "iron fortress",
            };
        }
        if self.field.bp_state[i] != 0 {
            return "site";
        }
        if self.field.res[i].is_some() {
            return "resource";
        }
        ""
    }

    /// Layout indices facing a slot.
    pub fn on_slots(&self) -> Vec<usize> {
        let mut v: Vec<usize> = self.slots.iter().flat_map(|s| s.cells.iter().filter_map(|c| c.1)).collect();
        v.sort();
        v.dedup();
        v
    }
}

/// Launches that aim a worker straight into a slot beside the launch line (ScoreCtx.wedge's extra candidates for
/// best_launch): for each Left slot of the lowest bought chunk row, launch x from the slot (or the launch range's left
/// end) to 1.3 units right of it (0.1 steps, inside `xr`) and aims 92-130 degrees (1 degree steps): up and to the left, into the slot's open foot
/// below the bottom wall. Returns (x, aim unit vector).
pub fn entry_launches(field: &Field, tiles: &Tiles, xr: (f64, f64)) -> Vec<(f64, [f64; 2])> {
    let sl = slots(field, tiles);
    let j0 = sl.iter().map(|s| s.chunk.1).min().unwrap_or(0);
    let row0 = tiles.iter().map(|&k| crate::geometry::ty(k)).min().unwrap_or(0).div_euclid(6);
    let mut out = Vec::new();
    for s in sl.iter().filter(|s| s.side == Side::Left && s.chunk.1 == j0 && j0 == row0) {
        let x0 = xr.0.max(s.gap.1 + 0.05);
        for k in 0..13 {
            let x = x0 + 0.1 * k as f64;
            if x > xr.1 || x > s.gap.1 + 1.3 {
                continue;
            }
            for d in 92..=130 {
                let a = crate::fdlibm::radians(d as f64);
                out.push((x, [crate::fdlibm::cos(a), crate::fdlibm::sin(a)]));
            }
        }
    }
    out
}

/// The k-th of n aims spread evenly over +-half_deg around deg (stratified, as the scripted score's runs), as a unit
/// vector.
pub fn spread_aim(deg: f64, k: usize, n: usize, half_deg: f64) -> [f64; 2] {
    let d = if n <= 1 { deg } else { deg - half_deg + 2.0 * half_deg * (k as f64 + 0.5) / n as f64 };
    let a = d.to_radians();
    [a.cos(), a.sin()]
}

/// Legs a worker at `deg` (launch angle, degrees from the +x axis) makes per world unit along a slot: vertical slot
/// (Side::Left) 1 / (0.0075 tan), horizontal (Side::Bottom) tan / 0.1035. The measured leg in n-20261203-0917 (137.11
/// degrees, f32): 0.006967 per bounce, 1 / 0.006967 = 143.5 legs per unit; this gives 143.5.
pub fn legs_per_unit(side: Side, deg: f64) -> f64 {
    let a = deg.to_radians();
    let (dx, dy) = (a.cos().abs(), a.sin().abs());
    match side {
        Side::Left => dx / (dy * (LEFT_GAP.1 - LEFT_GAP.0)),
        Side::Bottom => dy / (dx * (BOTTOM_GAP.1 - BOTTOM_GAP.0)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::harvest::AimMode;
    use crate::layout::{ctx_for, layout_blds, ScoreOpts};
    use crate::town::Town;
    use crate::GameData;
    use std::path::PathBuf;
    use std::sync::Arc;

    /// The town of cycle 16 (n-20261203-0917, the save before its harvest): slots in column 8 beside chunk column 0.
    const SAVE_0917: &str = "data/fixtures/harvests/n-20261203-0917/before.json";
    /// Launch into the column-8 slot's foot from the left end of the launch range.
    const WEDGE_X: f64 = 8.4938;
    const WEDGE_DEG: f64 = 104.0;

    fn town(wedge: bool, rules: bool) -> Option<(ScoreCtx, crate::layout::Blds)> {
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (gp, sp) = (repo.join("web/app/src/data/gamedata.json"), repo.join(SAVE_0917));
        if !gp.exists() || !sp.exists() {
            eprintln!("note: {} or {} missing; wedge tests skipped", gp.display(), sp.display());
            return None;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap()).unwrap());
        let a = WEDGE_DEG.to_radians();
        let launch = Launch { x: WEDGE_X, aim: [a.cos(), a.sin()], order: None, staff: None };
        // the scripted spread with its frame times (the prototype's runs), not helper aim's one exact run
        let mut o = ScoreOpts { aim: Some(AimMode::Scripted), launch: Some(launch), wedge, one_run: Some(false), ..Default::default() };
        if rules {
            o.rules.set("inert_bounce_penalty", "1");
        }
        let ctx = ctx_for(gd, town, &o);
        let b = layout_blds(&ctx, None, &o).unwrap();
        Some((ctx, b))
    }

    #[test]
    fn slots_of_0917() {
        let Some((ctx, b)) = town(true, false) else { return };
        let s = setup(&ctx, &b.l, &b.tiles, &ctx.launch, false, true);
        let chunks: Vec<(i64, i64)> = s.slots.iter().map(|q| q.chunk).collect();
        assert_eq!(chunks, vec![(1, 0), (1, 1), (1, 2)]);
        assert!(s.slots.iter().all(|q| q.side == Side::Left && (q.gap.0 - 8.43).abs() < 1e-9 && (q.gap.1 - 8.4375).abs() < 1e-9));
        let top: Vec<String> = s.slots[2].cells.iter().map(|c| c.1.map(|i| s.field.name[i].clone()).unwrap_or_default()).collect();
        assert_eq!(top, vec!["kCasino#52", "kCasino#52", "kCasino#52", "kCasino#52", "kSchoolhouse#15", "kSchoolhouse#15"]);
        // the Gold Mine at (8, 5) faces the slot and pays per hit
        let gm = s.slots[0].cells[5].1.unwrap();
        assert_eq!(s.payer(gm), "gold mine");
    }

    /// The first worker is in the slot within 0.1 s of the launch in every run over the scripted spread (+-0.05 deg,
    /// frame times and stock varied by the run seed), f32 and f64.
    #[test]
    fn entry_beside_the_launch_line_is_reliable() {
        let Some((ctx, b)) = town(true, false) else { return };
        for f32_ in [true, false] {
            let s = setup(&ctx, &b.l, &b.tiles, &ctx.launch, false, f32_);
            let mut sc = RunScratch::default();
            for k in 0..16 {
                let (_, ws) = probe(&s.pack, WEDGE_X, spread_aim(WEDGE_DEG, k, 16, 0.05), k as u64, &s.stock, k as i64 + 1, &mut sc);
                let w0 = ws.iter().find(|w| w.worker == 0).expect("worker 0 wedged");
                assert!(w0.t0 < 0.1 && w0.legs >= 100, "run {k} (f32 {f32_}): {w0:?}");
            }
        }
    }

    /// Counting the wedges changes nothing in the run; it only adds RunResult.wedge and .slow.
    #[test]
    fn counting_is_passive() {
        let Some((ctx, b)) = town(true, false) else { return };
        let on = setup(&ctx, &b.l, &b.tiles, &ctx.launch, false, true);
        let mut off_p = on.pack.clone();
        off_p.wedge = false;
        let aim = spread_aim(WEDGE_DEG, 0, 1, 0.0);
        let mut sc = RunScratch::default();
        let a = run_full(&on.pack, WEDGE_X, aim[0], aim[1], 3, false, None, &mut sc, None, None);
        let z = run_full(&off_p, WEDGE_X, aim[0], aim[1], 3, false, None, &mut sc, None, None);
        assert_eq!((&a.bounces, &a.took, &a.bp, a.gold), (&z.bounces, &z.took, &z.bp, z.gold));
        assert!(z.wedge.is_empty() && z.slow.is_empty());
        let in_wedges: i32 = a.wedge.iter().sum();
        assert!(in_wedges > 100, "{in_wedges}");
        // what find() reads from the bounce log, the run counts itself
        sc.at_log = Some(Vec::new());
        run_full(&on.pack, WEDGE_X, aim[0], aim[1], 3, false, None, &mut sc, None, None);
        let ws = find(sc.at_log.as_ref().unwrap(), MIN_LEGS);
        let by_find: i32 = ws.iter().map(|w| w.hits.iter().map(|h| h.1).sum::<i32>()).sum();
        assert_eq!(by_find, in_wedges);
        // slow: every hit outside wedges at most 1 (a worker never goes slower than its launch speed)
        for i in 0..a.slow.len() {
            assert!(a.slow[i] <= (a.bounces[i] - a.wedge[i]) as f64 + 1e-9 && a.slow[i] >= -1e-9);
        }
    }

    /// The inert-bounce rule under --wedge counts worker time: the wedge launch's inert bounces fall from thousands to
    /// a few hundred launch-speed equivalents; without --wedge nothing changes.
    #[test]
    fn inert_rule_counts_time_under_wedge() {
        let (Some((c1, b1)), Some((c0, b0))) = (town(true, true), town(false, true)) else { return };
        let inert = |c: &ScoreCtx, b: &crate::layout::Blds| {
            let r = crate::layout::score_blds(c, &b.l, &b.tiles, &b.base, &c.launch, false);
            let m = r["metrics"].as_array().unwrap().iter().find(|m| m["key"] == "inert_bounces").unwrap()["value"].as_f64().unwrap();
            let gold = r["metrics"].as_array().unwrap().iter().find(|m| m["key"] == "harvest").unwrap()["value"]["gold"].as_f64().unwrap();
            (m, gold)
        };
        let (i0, g0) = inert(&c0, &b0);
        let (i1, g1) = inert(&c1, &b1);
        assert!(i0 > 2000.0 && i1 < i0 / 4.0, "inert {i0} -> {i1}");
        assert!(g0 > 800.0 && g1 > 800.0, "gold {g0}, {g1}");
    }

    #[test]
    fn entry_launches_beside_the_slot() {
        let Some((ctx, b)) = town(true, false) else { return };
        let s = setup(&ctx, &b.l, &b.tiles, &ctx.launch, false, true);
        let xr = crate::sim::launch_range(&b.tiles);
        let e = entry_launches(&s.field, &b.tiles, xr);
        assert!(!e.is_empty());
        assert!(e.iter().all(|(x, a)| *x >= xr.0 && *x <= 8.4375 + 1.3 && a[0] < 0.0 && a[1] > 0.0));
        assert!(e.iter().any(|(x, a)| (*x - WEDGE_X).abs() < 0.06 && (a[1].atan2(a[0]).to_degrees() - WEDGE_DEG).abs() < 0.5));
    }

    #[test]
    fn gaps() {
        assert!((LEFT_GAP.1 - LEFT_GAP.0 - 0.0075).abs() < 1e-12);
        assert!((BOTTOM_GAP.1 - BOTTOM_GAP.0 - 0.1035).abs() < 1e-12);
    }

    /// 0917's wedge: 1,910 legs over the slot from the Casino's foot (y 12.9375) to the top cover (19.584) and back.
    #[test]
    fn legs_of_0917() {
        let per = legs_per_unit(Side::Left, 137.11);
        assert!((per - 143.5).abs() < 0.3, "{per}");
        let legs = 2.0 * (19.584 - 12.9375) * per;
        assert!((legs - 1910.0).abs() < 10.0, "{legs}");
    }

    #[test]
    fn find_runs() {
        let mut at = vec![(0.0, 0, 3, 5.0, 5.0), (0.1, 1, 4, 1.0, 1.0)];
        for k in 0..30 {
            let s = if k % 2 == 0 { -1 } else { 7 };
            at.push((1.0 + k as f64 * 0.001, 0, s, 8.43 + (k % 2) as f64 * 0.006, 13.0 + k as f64 * 0.007));
        }
        at.push((2.0, 0, 2, 12.0, 9.0));
        let w = find(&at, MIN_LEGS);
        assert_eq!(w.len(), 1);
        assert_eq!(w[0].legs, 30);
        assert_eq!(w[0].hits, vec![(7, 15)]);
        assert_eq!(w[0].hits_on(7), 15);
        // no wall in the run: a pocket between buildings, not a slot
        let at2: Vec<_> = at.iter().map(|e| (e.0, e.1, e.2.abs(), e.3, e.4)).collect();
        assert!(find(&at2, MIN_LEGS).is_empty());
    }
}
