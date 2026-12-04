//! layout.helper_launch: the helper's own launch (scripted aim) near the launch a person tuned by eye, for the aim view.

use crate::decode::TILE;
use crate::fdlibm::{atan2, cos, radians, sin};
use crate::geometry::{Bld, Tiles};
use crate::harvest::AimMode;
use crate::score::ScoreCtx;
use crate::sim::{aim_set, full_launch, launch_range, score_runs, with_aim, AIM_MAX_DEG, AIM_MIN_DEG};
use crate::town::Launch;

/// layout.HELPER_DX_TILES / HELPER_DEG: helper_launch's grid of x offsets (tiles) and aim offsets (degrees).
pub const HELPER_DX_TILES: [f64; 5] = [-0.5, -0.25, 0.0, 0.25, 0.5];
pub const HELPER_DEG: [f64; 17] = [-8.0, -7.0, -6.0, -5.0, -4.0, -3.0, -2.0, -1.0, 0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0];

/// helper_launch's result: the launch, its total score in scripted aim, and that score at the launch it started from.
#[derive(Clone, Debug)]
pub struct HelperLaunch {
    pub launch: Launch,
    pub score: f64,
    pub given: f64,
}

/// layout.helper_launch: the best launch for the helper (scripted aim) near `launch`. A launch tuned for a person aiming
/// by eye can sit on a dip of the exact-aim score; this searches x offsets HELPER_DX_TILES x aim offsets HELPER_DEG, then
/// two passes of +-0.1 tile / +-0.5 degrees around the best, and when that is still below `human` (the by-hand total)
/// the launches the by-hand score averages over, so the helper is never scored below a person. Worker order kept.
pub fn helper_launch(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, human: Option<f64>) -> HelperLaunch {
    let val = |ln: &Launch| with_aim(ctx, AimMode::Scripted, None, || crate::score::total_score(ctx, l, tiles, base, ln).0);
    let cur = full_launch(&ctx.town, launch);
    let given = val(&cur);
    let mut best = cur.clone();
    let mut bv = given;
    let xr = launch_range(tiles);
    let a0 = atan2(cur.aim[1], cur.aim[0]);
    // the game clamps the aim to 20-160 degrees and the save writer refuses anything outside (writer::check_launch)
    let at = |x: f64, a: f64| {
        let a = a.max(radians(AIM_MIN_DEG)).min(radians(AIM_MAX_DEG));
        Launch { x: x.max(xr.0).min(xr.1), aim: [cos(a), sin(a)], order: cur.order.clone(), staff: cur.staff.clone() }
    };
    for dx in HELPER_DX_TILES {
        for dd in HELPER_DEG {
            if dx == 0.0 && dd == 0.0 {
                continue;
            }
            let ln = at(cur.x + dx * TILE, a0 + radians(dd));
            let v = val(&ln);
            if v > bv {
                best = ln;
                bv = v;
            }
        }
    }
    for _ in 0..2 {
        let b0 = best.clone();
        let ab = atan2(b0.aim[1], b0.aim[0]);
        for dx in [-0.1, 0.0, 0.1] {
            for dd in [-0.5, 0.0, 0.5] {
                if dx == 0.0 && dd == 0.0 {
                    continue;
                }
                let ln = at(b0.x + dx * TILE, ab + radians(dd));
                let v = val(&ln);
                if v > bv {
                    best = ln;
                    bv = v;
                }
            }
        }
    }
    if let Some(h) = human {
        if bv < h {
            let hs = with_aim(ctx, AimMode::Human, None, || aim_set(ctx, &cur, score_runs(ctx), Some(AimMode::Human), 0, true));
            for (x, aim) in hs {
                let ln = at(x, atan2(aim[1], aim[0]));
                let v = val(&ln);
                if v > bv {
                    best = ln;
                    bv = v;
                }
            }
        }
    }
    HelperLaunch { launch: best, score: bv, given }
}
