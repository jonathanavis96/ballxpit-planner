//! Workers held in a pocket with nothing left to gain there, and the step that frees them (fortone, 8 Dec).
//!
//! 8 Dec, on a 2-minute helper search of his save: about three workers jump into the Iron Fortress's pocket and
//! stay for the rest of the harvest. A Fortress hit gives build points to every site in its range, but a site completes
//! ONE level a harvest (BuildingInst.AddUpgradePts: points past the target are lost and no next level starts; the game's
//! memory traces: 37 completions in 8 harvests, each at 0 points and its new level to the end), so once the sites in
//! range are complete a worker bouncing there gathers nothing. "Just 1 worker somehow getting into the fortress would be
//! good, ideal." Measured on that layout (his save of 8 Dec 01:55, 25 Hz, one exact run): one worker gave 229 of the 235
//! Fortress hits that paid, in 4.5 s; three more entered a closed corner cell of the Fortress's plus shape (through the
//! slab standing in it: a worker with Pierce Stone flies through the slab it takes from) and bounced there until the
//! clock ended, 5,516 hits worth nothing, 246 of the harvest's 1,377 worker-seconds.
//!
//! The score already counts those bounces as nothing (the one exact run), so the search is not fooled; it seldom finds
//! the one swap that concerns such a worker among 830 buildings. This module finds the held workers in a layout's own
//! run (held_of: the timeline's `held_workers`, `bxp collect`) and lists the swaps that concern them (held_swaps), which
//! the search tries as one of its move kinds (search.rs HELD_P).
//!
//! HELD: a stretch of a worker's bounces, HELD_SECS or longer and inside a box of HELD_BOX_TILES, in which it gains
//! nothing: no unit taken, no build point given (its own or through a Fortress), no Gold Mine gold, no hit on a Haunted
//! House or Monastery that still counts.
//!
//! THE SWAPS, for the workers held longest:
//!   way in: the tile the worker took from as it came in (a worker with Pierce Stone / Pierce Wood is moved the rest of
//!          its frame's step through the tile it takes from, at 25 Hz up to 4 world units and through whatever stands
//!          there: that is how it lands in a closed pocket) swaps places with a plain one-cell building or a wheat field;
//!   close: the resource tile in a held cell swaps places with a one-cell building that no worker goes through (the
//!          nearest ones), or with a tile of another resource;
//!   open:  a one-cell building the worker bounces on there swaps places with a wheat field (no collider: a way out).
//!
//! NOT a step after the pick (tried first, 8 Dec): on his save's 12 seeds' picks every such swap scored 16,000-58,000
//! below the pick's 395,000 (one paid, +303): the pick's one exact run is tuned move by move, and a swap beside its
//! busiest pocket disturbs more than a freed worker gains. Inside the search the same swap competes while the layout is
//! still being shaped. One-run scoring only (a hand aim has no one run to read a held worker from).

use crate::geometry::{cells_of, tkey, Bld, Tiles};
use crate::harvest::{Field, Kind, Pack, RunEvent, RunResult};
use crate::score::ScoreCtx;
use crate::town::Launch;
use rustc_hash::FxHashMap;

/// A worker gaining nothing for this long, in one place, is held.
pub const HELD_SECS: f64 = 5.0;
/// ... its bounces inside a box of this many tiles a side (a one-cell pocket, a lane's dead end, a corner).
pub const HELD_BOX_TILES: f64 = 2.5;
/// ... and at least this many of them (a worker crossing an emptied field makes few).
pub const HELD_MIN_BOUNCES: usize = 20;
/// The swaps are listed for this many stretches (longest first), and per stretch for this many of its cells and of
/// its walls, each with this many partners.
pub const HELD_TRY: usize = 4;
pub const HELD_CELLS: usize = 3;
pub const HELD_WALLS: usize = 4;
pub const HELD_PARTNERS: usize = 3;
/// The tile a worker took from at most this long before it came into the place it is held in is its way in.
pub const HELD_ENTRY_SECS: f64 = 0.5;

/// One held stretch of the run.
#[derive(Clone, Debug)]
pub struct Held {
    /// the worker (launch order)
    pub w: usize,
    pub from: f64,
    pub to: f64,
    pub bounces: usize,
    /// it lasts until the worker's end (the clock, or it left the town)
    pub to_end: bool,
    /// the cells it flies through there, most crossed first
    pub cells: Vec<(i64, i64)>,
    /// (layout index, hits) of the buildings it bounces on there, most hit first
    pub walls: Vec<(usize, u32)>,
    /// the tile it took from just before it came into that place (layout index): a worker with Pierce Wood / Pierce
    /// Stone is moved the rest of its frame's step through the tile it takes from, whatever is in the way (harvest.rs:
    /// `!bounce`; at 25 Hz up to 4 world units), which is how it lands inside a closed pocket
    pub entry: Option<usize>,
}

impl Held {
    pub fn secs(&self) -> f64 {
        self.to - self.from
    }
}

/// The held stretches of a traced run (run_full with trace and events), longest first.
pub fn held_stretches(field: &Field, p: &Pack, r: &RunResult, ev: &[RunEvent]) -> Vec<Held> {
    let n = field.n;
    let nw = r.ends.len();
    let tile = crate::decode::TILE;
    let empty: Vec<Vec<[f64; 3]>> = Vec::new();
    let paths = r.paths.as_ref().unwrap_or(&empty);
    // per worker: its bounces (time, building, point), the times it gained something, the tiles it took from
    let mut bn: Vec<Vec<(f64, i32, f64, f64)>> = vec![Vec::new(); nw];
    let mut gains: Vec<Vec<f64>> = vec![Vec::new(); nw];
    let mut takes: Vec<Vec<(f64, i32)>> = vec![Vec::new(); nw];
    let mut at = vec![0usize; nw];
    let mut hits = vec![0i32; n];
    for &(t, w, s, kind, _) in ev {
        if w >= nw {
            continue;
        }
        match kind {
            0 => {
                // a hit on a Haunted House or a Monastery that still counts is a gain (GetHitByWorker: the first
                // bounce_limit hits of the building in the harvest)
                if s >= 0 && (s as usize) < n {
                    let su = s as usize;
                    if (p.eff[su] == 2 || p.eff[su] == 3) && hits[su] < p.el[su] {
                        gains[w].push(t);
                    }
                    hits[su] += 1;
                }
                let pts = paths.get(w).map(|v| v.as_slice()).unwrap_or(&[]);
                while at[w] < pts.len() && pts[at[w]][2] < t - 1e-9 {
                    at[w] += 1;
                }
                if let Some(q) = pts.get(at[w]).filter(|q| (q[2] - t).abs() <= 1e-9) {
                    bn[w].push((t, s, q[0], q[1]));
                }
            }
            // a unit taken
            1 => {
                gains[w].push(t);
                takes[w].push((t, s));
            }
            // a build point given (its own hit or a Fortress's), Gold Mine gold
            2 | 3 => gains[w].push(t),
            _ => {}
        }
    }
    let lim = HELD_BOX_TILES * tile;
    let mut out: Vec<Held> = Vec::new();
    for w in 0..nw {
        let sq = &bn[w];
        let gs = &gains[w];
        let t_end = r.ends[w].abs();
        // a gain between two bounces (or with the second) ends the stretch before the second
        let mut gi = 0usize;
        let mut cut = vec![false; sq.len()];
        for k in 0..sq.len() {
            while gi < gs.len() && gs[gi] <= sq[k].0 + 1e-9 {
                if k > 0 && gs[gi] > sq[k - 1].0 + 1e-9 {
                    cut[k] = true;
                }
                gi += 1;
            }
        }
        let mut i = 0;
        while i < sq.len() {
            // the window from bounce i that stays inside the box and gains nothing
            let (mut x0, mut x1, mut y0, mut y1) = (sq[i].2, sq[i].2, sq[i].3, sq[i].3);
            let mut j = i;
            while j + 1 < sq.len() && !cut[j + 1] {
                let q = sq[j + 1];
                let (a0, a1, b0, b1) = (x0.min(q.2), x1.max(q.2), y0.min(q.3), y1.max(q.3));
                if a1 - a0 > lim || b1 - b0 > lim {
                    break;
                }
                (x0, x1, y0, y1) = (a0, a1, b0, b1);
                j += 1;
            }
            // it ends at the first gain after its last bounce, at the next bounce (outside the box) when that comes
            // first, or with the worker
            let last = j + 1 == sq.len();
            let gain = gs.get(gs.partition_point(|g| *g <= sq[j].0 + 1e-9)).copied();
            let to = match (last, gain) {
                (true, g) => g.unwrap_or(t_end),
                (false, Some(g)) => g.min(sq[j + 1].0),
                (false, None) => sq[j + 1].0,
            };
            if to - sq[i].0 >= HELD_SECS && j + 1 - i >= HELD_MIN_BOUNCES {
                let mut cells: FxHashMap<(i64, i64), u32> = FxHashMap::default();
                let mut walls: FxHashMap<usize, u32> = FxHashMap::default();
                for k in i..=j {
                    if sq[k].1 >= 0 && (sq[k].1 as usize) < n {
                        *walls.entry(sq[k].1 as usize).or_insert(0) += 1;
                    }
                    if k > i {
                        let (mx, my) = ((sq[k].2 + sq[k - 1].2) * 0.5, (sq[k].3 + sq[k - 1].3) * 0.5);
                        *cells.entry(((mx / tile + 0.5).floor() as i64, (my / tile + 0.5).floor() as i64)).or_insert(0) += 1;
                    }
                }
                let mut cells: Vec<((i64, i64), u32)> = cells.into_iter().collect();
                cells.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
                let mut walls: Vec<(usize, u32)> = walls.into_iter().collect();
                walls.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
                // when it came into this place: back over its earlier bounces while they lie in the same box (it may
                // have gained there first: the Fortress's builder), then the tile it took from just before
                let m = 0.25 * tile;
                let mut a = i;
                while a > 0 && sq[a - 1].2 >= x0 - m && sq[a - 1].2 <= x1 + m && sq[a - 1].3 >= y0 - m && sq[a - 1].3 <= y1 + m {
                    a -= 1;
                }
                let t_in = sq[a].0;
                let entry = takes[w]
                    .iter()
                    .rev()
                    .find(|e| e.0 <= t_in + 1e-9)
                    .filter(|e| e.0 >= t_in - HELD_ENTRY_SECS && e.1 >= 0 && (e.1 as usize) < n)
                    .map(|e| e.1 as usize);
                out.push(Held { w, from: sq[i].0, to, bounces: j + 1 - i, to_end: last && to >= t_end - 1e-9, cells: cells.into_iter().map(|c| c.0).collect(), walls, entry });
                i = j + 1;
            } else {
                i += 1;
            }
        }
    }
    out.sort_by(|a, b| b.secs().partial_cmp(&a.secs()).unwrap_or(std::cmp::Ordering::Equal).then(a.w.cmp(&b.w)));
    out
}

/// The held stretches of layout `l`'s one exact run at `launch` (the score's own run: its stock, the town ticking in
/// flight and a Gatherer's Hut's harvest before it when the score has them), with the run's field. None outside one-run
/// scoring.
pub fn held_of(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<(Vec<Held>, Field)> {
    let (field, p, r, ev) = held_run(ctx, l, tiles, launch)?;
    Some((held_stretches(&field, &p, &r, &ev), field))
}

/// The score's own exact run of layout `l` at `launch`, traced: what the one-run score is, flown once more with its
/// paths and events (the coming harvest's stock when the context has it, the town ticking in flight, a Gatherer's Hut's
/// harvest first). `held`: the units each tile held at the launch.
pub struct ScoredRun {
    pub field: Field,
    pub crew: Vec<crate::harvest::Worker>,
    pub pack: Pack,
    pub held: Vec<i32>,
    pub result: RunResult,
    pub events: Vec<RunEvent>,
}

/// The score's own exact run (ScoredRun); None unless the score is one exact run (helper aim at a fixed frame time).
pub fn scored_run(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<ScoredRun> {
    use crate::sim::{field_for, score_launches, sim_mode, stage_crew, stage_mask, stage_of, stock_model, tick_pack};
    if !ctx.det() || ctx.draw.get() != 0 || !sim_mode(ctx) {
        return None;
    }
    let bmask = stage_mask(l, false);
    let stage = stage_of(l, &bmask);
    let field = field_for(ctx, l, tiles, &stage, launch);
    let crew = stage_crew(ctx, l, &bmask, launch);
    let (ce, sm) = crate::harvest::town_bonuses(&ctx.gd, l, Some(&stage));
    let model = stock_model(ctx, l, tiles, false);
    let p = tick_pack(ctx, l, &stage, &field, &crew, ce, sm, false).unwrap_or_else(|| crate::harvest::pack(&field, &crew, None, ce, sm));
    let sp = if crate::gatherer::has_hut(l) { crate::gatherer::proxies(ctx, &field, l, &bmask, &model, sm).1 } else { Vec::new() };
    let stock = crate::harvest::sample_stock(if sp.is_empty() { &model } else { &sp }, None);
    let held: Vec<i32> = (0..field.n).map(|i| stock.get(&i).map(|v| v.trunc().max(0.0) as i32).unwrap_or(p.held[i])).collect();
    let (lx, [ax, ay]) = score_launches(ctx, launch, Some(1))[0];
    let mut sc = crate::harvest::RunScratch::default();
    let mut ev: Vec<RunEvent> = Vec::new();
    let r = crate::harvest::run_full(&p, lx, ax, ay, 0, true, Some(&held), &mut sc, None, Some(&mut ev));
    Some(ScoredRun { field, crew, pack: p, held, result: r, events: ev })
}

/// The score's own exact run of layout `l` at `launch`, traced (held_of): its field, pack, result and events.
pub fn held_run(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<(Field, Pack, RunResult, Vec<RunEvent>)> {
    scored_run(ctx, l, tiles, launch).map(|s| (s.field, s.pack, s.result, s.events))
}

/// A building of one cell that no worker goes through or gains from, and that a swap may move: built, with a
/// collider, no resource, no effect, not a build site.
fn plain_block(gd: &crate::gamedata::GameData, field: &Field, l: &[Bld], i: usize) -> bool {
    !l[i].planned
        && field.res[i].is_none()
        && l[i].ty != "kGoldMine"
        && field.bp_state[i] == 0
        && field.effect[i].is_none()
        && field.effect1[i].is_none()
        && matches!(field.kind[i], Some(Kind::Sq) | Some(Kind::Circ))
        && cells_of(gd, &l[i]).len() == 1
}

/// The `k` buildings of `pick` nearest cell (x, y), nearest first (ties by layout index).
fn nearest(l: &[Bld], pick: &[usize], x: i64, y: i64, k: usize) -> Vec<usize> {
    let mut v: Vec<(i64, usize)> = pick.iter().map(|&i| ((l[i].x - x).pow(2) + (l[i].y - y).pow(2), i)).collect();
    v.sort_unstable();
    v.into_iter().take(k).map(|e| e.1).collect()
}

/// THE SWAPS (the module's header) for the held stretches of a run on layout `l`: pairs of layout indices of one-cell
/// buildings that trade cells, in the order they were found, each once.
pub fn swaps_for(gd: &crate::gamedata::GameData, field: &Field, l: &[Bld], tiles: &Tiles, held: &[Held]) -> Vec<(usize, usize)> {
    let n = l.len();
    let mut owner: FxHashMap<i64, usize> = FxHashMap::default();
    for (i, b) in l.iter().enumerate() {
        for (x, y) in cells_of(gd, b) {
            owner.insert(tkey(x, y), i);
        }
    }
    let blocks: Vec<usize> = (0..n).filter(|&i| plain_block(gd, field, l, i)).collect();
    // the one-cell resource tiles, by resource (wheat has no collider: a way through)
    let one_tile = |i: usize, res: &str| !l[i].planned && field.res[i].as_deref() == Some(res) && cells_of(gd, &l[i]).len() == 1;
    let kinds: Vec<(&str, Vec<usize>)> = ["kWheat", "kWood", "kStone"].iter().map(|&r| (r, (0..n).filter(|&i| one_tile(i, r)).collect())).collect();
    let wheat: &[usize] = &kinds[0].1;
    let movable_tile = |i: usize| kinds.iter().any(|(r, _)| one_tile(i, r));
    let mut out: Vec<(usize, usize)> = Vec::new();
    let mut add = |a: usize, b: usize| {
        if a != b && !out.contains(&(a, b)) && !out.contains(&(b, a)) {
            out.push((a, b));
        }
    };
    for h in held.iter().take(HELD_TRY) {
        // way in: the tile it took from as it came in swaps places with a plain building (nothing to pierce there) or,
        // a tile with a collider, with a wheat field
        if let Some(e) = h.entry.filter(|&e| movable_tile(e)) {
            for q in nearest(l, &blocks, l[e].x, l[e].y, HELD_PARTNERS) {
                add(e, q);
            }
            if !one_tile(e, "kWheat") {
                for q in nearest(l, wheat, l[e].x, l[e].y, 2) {
                    add(e, q);
                }
            }
        }
        for &(x, y) in h.cells.iter().take(HELD_CELLS) {
            if !tiles.contains(&tkey(x, y)) {
                continue;
            }
            let Some(o) = owner.get(&tkey(x, y)).copied().filter(|&o| movable_tile(o)) else { continue };
            // close: the resource tile standing in the cell (what a piercing worker flies through) swaps places with a
            // plain one-cell building
            for q in nearest(l, &blocks, x, y, HELD_PARTNERS) {
                add(o, q);
            }
            // another tile: one of another resource stands there instead (who pierces it, how long it holds stock and so
            // stays a wall, all change with the resource)
            for (r, list) in &kinds {
                if field.res[o].as_deref() != Some(*r) {
                    for q in nearest(l, list, x, y, 2) {
                        add(o, q);
                    }
                }
            }
        }
        // open: a one-cell building it bounces on there (a plain one, or a slab or tree) swaps places with a wheat field
        for &(wl, _) in h.walls.iter().take(HELD_WALLS) {
            if plain_block(gd, field, l, wl) || one_tile(wl, "kWood") || one_tile(wl, "kStone") {
                for q in nearest(l, wheat, l[wl].x, l[wl].y, HELD_PARTNERS) {
                    add(wl, q);
                }
            }
        }
    }
    out
}

/// The held moves' swaps for layout `l`'s one exact run at `launch` (search.rs HELD_P, Scorer::held_swaps). None outside
/// one-run scoring; empty when no worker is held or no swap concerns one.
pub fn held_swaps(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<Vec<(usize, usize)>> {
    let (held, field) = held_of(ctx, l, tiles, launch)?;
    Some(swaps_for(&ctx.gd, &field, l, tiles, &held))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::economy::HarvestModel;
    use crate::harvest::{fixed_frame_dt, AimMode};
    use crate::layout::{ctx_for, ScoreOpts};
    use crate::score::build_start;
    use crate::town::Town;
    use crate::GameData;
    use std::sync::Arc;

    /// On saved towns at 25 Hz (Fast harvest: the frame time the held workers were seen at): the traced run held_of
    /// reads is the score's own run (the same units from every tile, the same bounces on every building); every held
    /// stretch keeps the definition (HELD_SECS, HELD_MIN_BOUNCES, a worker of the crew, inside the harvest, cells and
    /// walls named); the same call twice gives the same stretches; and every swap is of two different built one-cell
    /// buildings. At least one of the towns has a held worker and a swap for it.
    #[test]
    fn held_of_reads_the_scores_own_run() {
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let Some(g) = repo("web/app/src/data/gamedata.json") else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let (mut n_held, mut n_swaps, mut towns) = (0usize, 0usize, 0usize);
        for (f, hz) in [
            ("data/fixtures/pro/apo-zarcos.json", 25.0), ("data/fixtures/save-3dec-1741.json", 25.0), ("data/fixtures/bench/town-1819.json", 25.0), ("data/fixtures/save-3dec-0230.json", 25.0),
            ("data/fixtures/harvests/n-20261207-1256/before.json", 25.0), ("data/fixtures/harvests/n-20261207-1256/before.json", 172.0),
            ("data/fixtures/harvests/n-20261207-1638/before.json", 25.0), ("data/fixtures/harvests/n-20261207-1638/before.json", 172.0),
            ("data/fixtures/harvests/n-20261208-0457/before.json", 25.0), ("data/fixtures/harvests/n-20261208-0502/before.json", 25.0),
            ("data/fixtures/harvests/n-20261205-2352/before.json", 25.0), ("data/fixtures/harvests/n-20261205-2352/before.json", 172.0),
            ("data/fixtures/save-3dec-2129.json", 25.0), ("data/fixtures/save-3dec-1448.json", 25.0), ("data/fixtures/pro/drake.json", 25.0), ("data/fixtures/pro/phoenicys.json", 25.0),
        ] {
            let Some(s) = repo(f) else { continue };
            towns += 1;
            let town = Arc::new(Town::from_json_str(&s).unwrap());
            let o = ScoreOpts { aim: Some(AimMode::Scripted), harvest_model: Some(HarvestModel::Sim), frame_dt: fixed_frame_dt(hz), one_run: Some(true), ..Default::default() };
            let ctx = ctx_for(gd.clone(), town.clone(), &o);
            assert!(ctx.det(), "{f}: one-run scoring");
            let st = build_start(&ctx, &o.start_opts()).unwrap();
            let l = &st.start;
            let launch = crate::sim::full_launch(&ctx.town, &ctx.launch);
            let (field, p, r, ev) = held_run(&ctx, l, &st.tiles, &launch).expect("one-run scoring has a run");
            // the score's own harvest of this layout (a Gatherer's Hut's own harvest is added to it afterwards)
            if !crate::gatherer::has_hut(l) {
                let bmask = crate::sim::stage_mask(l, false);
                let model = crate::sim::stock_model(&ctx, l, &st.tiles, false);
                let mut harvest = crate::sim::harvest_fn(&ctx, l, &st.tiles, &bmask, &launch).expect("sim scoring");
                let e = harvest(&model);
                for i in 0..field.n {
                    assert_eq!(r.took[i] as f64, e.took[i], "{f}: units from #{} ({})", l[i].id, l[i].ty);
                    assert_eq!(r.bounces[i] as f64, e.bounces[i], "{f}: bounces on #{} ({})", l[i].id, l[i].ty);
                }
            }
            let held = held_stretches(&field, &p, &r, &ev);
            let again = held_of(&ctx, l, &st.tiles, &launch).unwrap().0;
            assert_eq!(held.len(), again.len(), "{f}: the same stretches twice");
            let t_max = r.ends.iter().fold(0.0f64, |a, e| a.max(e.abs()));
            for (h, h2) in held.iter().zip(&again) {
                assert_eq!((h.w, h.from, h.to, h.bounces, &h.cells, &h.walls, h.entry), (h2.w, h2.from, h2.to, h2.bounces, &h2.cells, &h2.walls, h2.entry), "{f}");
                assert!(h.w < r.ends.len(), "{f}: a worker of the crew");
                assert!(h.secs() >= HELD_SECS && h.bounces >= HELD_MIN_BOUNCES, "{f}: {:.2} s, {} bounces", h.secs(), h.bounces);
                assert!(h.from >= 0.0 && h.to <= t_max + 1e-6 && h.to <= r.ends[h.w].abs() + 1e-6, "{f}: {:.2}-{:.2} s inside the harvest", h.from, h.to);
                assert!(!h.cells.is_empty() && !h.walls.is_empty(), "{f}: cells and walls named");
                assert!(h.walls.iter().all(|w| w.0 < field.n) && h.entry.map(|e| e < field.n).unwrap_or(true), "{f}: layout indices");
            }
            let swaps = swaps_for(&ctx.gd, &field, l, &st.tiles, &held);
            for &(a, b) in &swaps {
                assert!(a != b && a < l.len() && b < l.len(), "{f}: two buildings");
                for i in [a, b] {
                    assert!(!l[i].planned && cells_of(&ctx.gd, &l[i]).len() == 1, "{f}: #{} ({}) is built and of one cell", l[i].id, l[i].ty);
                }
            }
            assert_eq!(swaps, held_swaps(&ctx, l, &st.tiles, &launch).unwrap(), "{f}: held_swaps is swaps_for of held_of");
            eprintln!("{f} at {hz} Hz: {} held stretches ({:.1} worker-seconds), {} swaps", held.len(), held.iter().map(|h| h.secs()).sum::<f64>(), swaps.len());
            n_held += held.len();
            n_swaps += swaps.len();
        }
        assert!(towns == 0 || (n_held > 0 && n_swaps > 0), "no town has a held worker with a swap (the test proves little)");
    }

    /// Outside one-run scoring there is no one run to read a held worker from.
    #[test]
    fn no_held_workers_by_hand_aim() {
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).ok();
        let (Some(g), Some(s)) = (repo("web/app/src/data/gamedata.json"), repo("data/fixtures/save-3dec-0230.json")) else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_json_str(&s).unwrap());
        let o = ScoreOpts { aim: Some(AimMode::Human), harvest_model: Some(HarvestModel::Sim), ..Default::default() };
        let ctx = ctx_for(gd, town, &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        let launch = crate::sim::full_launch(&ctx.town, &ctx.launch);
        assert!(!ctx.det());
        assert!(held_of(&ctx, &st.start, &st.tiles, &launch).is_none());
        assert!(held_swaps(&ctx, &st.start, &st.tiles, &launch).is_none());
    }
}
