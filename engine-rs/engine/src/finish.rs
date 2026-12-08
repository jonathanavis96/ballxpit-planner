//! What the final pick does to its pick before it is final (layout.py's final pick; onecopy, 8 Dec: in the engine, so the
//! helper's and the website's search do it too, from the same code).
//!
//! THE SITE SWAP (layout.py site_swap; 3 Dec: Farm #95 finished in a corner with no wheat round it): the search
//! seldom moves a 2x2 scaffold across the town, so every swap of a scaffold harvester (a Farm or Lumberyard scaffold) with a
//! built building of the same footprint that gives it more to harvest once built (site_yields, economy::site_future) is
//! tried, ranked by the score, and the best SITE_SWAP_ASSESS are assessed in full. layout.py ran it with the frozen Python
//! economy; this is engine-rs's own site_future.

use crate::bits::{nwords, set_bit, Mask};
use crate::economy::{needs_bp, site_future};
use crate::gamedata::GameData;
use crate::geometry::{cells_of, is_valid, Bld, Tiles};
use crate::keep::{assess, Assess};
use crate::score::{relations, total_score, ScoreCtx, VArg};
use crate::town::Launch;
use std::collections::HashSet;

/// The site swap stops trying new swaps after this long (layout.py SITE_SWAP_SECONDS) ...
pub const SITE_SWAP_SECONDS: f64 = 90.0;
/// ... and assesses at most this many of the best-scoring ones (layout.py SITE_SWAP_ASSESS).
pub const SITE_SWAP_ASSESS: usize = 3;

/// (layout index, units per hour it would harvest once built) of each scaffold harvester of the built stage, on the
/// score's own harvests (layout.py site_yields: economy.site_future, unweighted). Empty: none.
pub fn site_yields(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Vec<(usize, f64)> {
    let r = relations(ctx, l, tiles, false, VArg::Derived, launch, false);
    let mut built = vec![0u32; nwords(l.len())];
    for (i, b) in l.iter().enumerate() {
        if !b.planned {
            set_bit(&mut built, i);
        }
    }
    let ks: Vec<usize> = r.active.iter().map(|(k, _)| *k).collect();
    let mut hk: Vec<Mask> = vec![Vec::new(); r.model.src.len()];
    for (k, h) in &r.active {
        hk[*k] = h.clone();
    }
    let mut per = Vec::new();
    site_future(&r.model, &ks, &hk, &built, &r.economy.tile_gd, r.harvest.as_deref(), &r.reached, Some(&mut per));
    // (a dict in Python: a layout index once, at its first place, with its last value)
    let mut out: Vec<(usize, f64)> = Vec::new();
    for (i, v) in per {
        match out.iter_mut().find(|e| e.0 == i) {
            Some(e) => e.1 = v,
            None => out.push((i, v)),
        }
    }
    out
}

/// Put b at (x, y) in the first of its distinct rotations whose cells are exactly `cells` (layout.py _fit_onto).
fn fit_onto(gd: &GameData, b: &mut Bld, x: i64, y: i64, cells: &HashSet<(i64, i64)>) -> bool {
    for &rot in &gd.def(&b.ty).distinct {
        b.x = x;
        b.y = y;
        b.rot = rot;
        if cells_of(gd, b).into_iter().collect::<HashSet<_>>() == *cells {
            return true;
        }
    }
    false
}

/// The site swap on a layout at its launch (layout.py site_swap): [(layout, its assessment, what was swapped)] of the
/// swaps that keep every rule (build first, unlock first), best-scoring first. Stops scoring new swaps at `deadline_ms`.
pub fn site_swap(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, deadline_ms: f64) -> Vec<(Vec<Bld>, Assess, String)> {
    let gd = ctx.gd.clone();
    let y0 = site_yields(ctx, l, tiles, launch);
    let mut trials: Vec<(f64, usize, usize, f64, Vec<Bld>)> = Vec::new();
    for &(i, yi) in &y0 {
        let ci: HashSet<(i64, i64)> = cells_of(&gd, &l[i]).into_iter().collect();
        for (j, b) in l.iter().enumerate() {
            if j == i || b.planned || needs_bp(&b.state) || cells_of(&gd, b).len() != ci.len() {
                continue;
            }
            if crate::search::now_ms() >= deadline_ms {
                break;
            }
            let cj: HashSet<(i64, i64)> = cells_of(&gd, b).into_iter().collect();
            let mut l2 = l.to_vec();
            if !(fit_onto(&gd, &mut l2[i], b.x, b.y, &cj) && fit_onto(&gd, &mut l2[j], l[i].x, l[i].y, &ci)) || !is_valid(&gd, &l2, tiles) {
                continue;
            }
            let y2 = site_yields(ctx, &l2, tiles, launch).into_iter().find(|e| e.0 == i).map(|e| e.1).unwrap_or(0.0);
            if y2 <= yi + 1e-9 {
                continue;
            }
            trials.push((total_score(ctx, &l2, tiles, base, launch).0, i, j, y2, l2));
        }
    }
    trials.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
    let name = |b: &Bld| gd.def(&b.ty).name.clone().unwrap_or_else(|| b.ty.clone());
    let mut out = Vec::new();
    for (_, i, j, y, l2) in trials.into_iter().take(SITE_SWAP_ASSESS) {
        let a = assess(ctx, &l2, tiles, base, launch);
        if a.unreached == 0 && a.unlock_open == 0 {
            let was = y0.iter().find(|e| e.0 == i).map(|e| e.1).unwrap_or(0.0);
            let txt = format!("{} #{} swapped with {} #{}: {:.1} a hour once built (was {:.1}); {}", name(&l[i]), l[i].id, name(&l[j]), l[j].id, y, was, a.text());
            out.push((l2, a, txt));
        }
    }
    out
}
