//! The current layout is always a candidate (director, 3 Dec): a search never proposes a layout the check ranks below
//! the save's own. layout.py's final pick has the save's layout as a row ("earlier: current (save)") and logs "kept the
//! current layout" when nothing beats it; this is the same guarantee for engine-rs's own search (layout::search, `bxp
//! search`, the web app). Ranked by the check score; only build first and unlock first come above it (no trap veto, and
//! a layout that breaks a layout rule but checks higher is still offered).

use crate::economy::{bp_left, needs_bp, unlocks_char};
use crate::geometry::{Bld, Tiles};
use crate::pocket::{pocket_check, POCKET_SECS};
use crate::score::{total_score, ScoreCtx};
use crate::sim::{sim_mode, with_runs, CHECK_RUNS};
use crate::town::Launch;

/// layout.py TIE_SHARE / NEXT_HARVESTS (Director, 4 Dec): helper aim's final pick takes, among the acceptable bests within
/// TIE_SHARE of the best one exact run, the one whose next NEXT_HARVESTS harvests (sim::next_harvests) score best on
/// average: the pick that stays best, not a 0.1 % winner of one harvest. layout.py next_harvest_scores and the page
/// (web/app/src/engine/nearTie.ts) apply it to their candidates.
pub const TIE_SHARE: f64 = 0.005;
pub const NEXT_HARVESTS: usize = 3;

/// layout.SITE_REACH_BP: a build site counts as reached at min(this, points left) build points per harvest.
pub const SITE_REACH_BP: f64 = 1.0;

/// layout.assess, the parts the pick's acceptance reads: the check score (CHECK_RUNS harvests), tiles breaking the
/// resource-tile rule, build sites not reached, character unlocks not finished in one harvest (the score's own
/// runs), runs of pocket_check (12) that trap a worker (reported; never a veto).
#[derive(Clone, Debug, PartialEq)]
pub struct Assess {
    pub check: f64,
    /// The check score the pick compares: without a trapped worker's lift (layout.assess check_pick; the cover-slot
    /// penalty is in the score itself).
    pub pick: f64,
    pub dead: usize,
    pub unreached: usize,
    pub unlock_open: usize,
    pub trapped: usize,
    /// The names of the build sites not reached and of the character unlocks not finished in one harvest, in layout
    /// order (the result and Apply name them: "Leaves 2 sites unbuilt: University, Diplomacy Hall").
    pub unreached_names: Vec<String>,
    pub unlock_names: Vec<String>,
}

impl Assess {
    /// Every rule kept (what the search's summary calls acceptable).
    pub fn ok(&self) -> bool {
        self.dead == 0 && self.unreached == 0 && self.unlock_open == 0 && self.trapped == 0
    }
    /// What puts one layout above another: the fewest build sites never reached (build first), then the fewest character
    /// unlocks left open (unlock first), then the check score. Nothing else excludes a layout: what a trapped worker or
    /// a resource tile out of reach loses is already in the check score (3 and 4 Dec).
    pub fn rank(&self) -> (usize, usize, f64) {
        (self.unreached, self.unlock_open, -self.pick)
    }
    pub fn text(&self) -> String {
        format!(
            "check {:.1} (ranked at {:.1}), {} tiles breaking the rule, {} sites unreached, {} unlocks open, {} pocket runs",
            self.check, self.pick, self.dead, self.unreached, self.unlock_open, self.trapped
        )
    }
}

pub fn assess(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch) -> Assess {
    let gd = &*ctx.gd;
    let (check, r1, _) = with_runs(ctx, Some(CHECK_RUNS), None, || total_score(ctx, l, tiles, base, launch));
    let dead = r1.dead_n.unwrap_or(0);
    // what the pick ranks by: in helper aim's one exact run the run itself, as layout.py's final pick ranks its rows (the
    // one_run of bxp rescore: total_score, not the check's settings; on his 4 Dec 20:08 save at the coming harvest's
    // stock the check differed from it by 439 on one search's best: onesearch2); by hand the check without a trapped
    // worker's lift (layout.assess check_pick)
    let pick = if ctx.det() {
        total_score(ctx, l, tiles, base, launch).0
    } else {
        ctx.check_trap.set(true);
        let p = with_runs(ctx, Some(CHECK_RUNS), None, || total_score(ctx, l, tiles, base, launch)).0;
        ctx.check_trap.set(false);
        p
    };
    let sb = |id: i64| ctx.town.buildings.iter().find(|b| b.id == id);
    let site_on = r1.model.opts.site_min_bp != 0.0 && !r1.model.opts.site_min_bp.is_nan();
    let hv = r1.harvest.clone();
    let name = |b: &Bld| gd.def(&b.ty).name.clone().unwrap_or_else(|| b.ty.clone());
    let mut unreached = 0;
    let mut unreached_names = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if b.planned || !needs_bp(&b.state) || !site_on {
            continue;
        }
        let got = hv.as_ref().map(|h| h.bp_by[i]).unwrap_or(0.0);
        if got < SITE_REACH_BP.min(bp_left(gd, b, sb(b.id))) - 1e-9 {
            unreached += 1;
            unreached_names.push(name(b));
        }
    }
    let mut unlock_open = 0;
    let mut unlock_names = Vec::new();
    if l.iter().any(|b| !b.planned && needs_bp(&b.state) && unlocks_char(gd, b)) {
        let (_, rs, _) = total_score(ctx, l, tiles, base, launch);
        for (i, b) in l.iter().enumerate() {
            if !b.planned && needs_bp(&b.state) && unlocks_char(gd, b) {
                let got = rs.harvest.as_ref().map(|h| h.bp_by[i]).unwrap_or(0.0);
                if got < bp_left(gd, b, sb(b.id)) - 1e-6 {
                    unlock_open += 1;
                    unlock_names.push(name(b));
                }
            }
        }
    }
    let trapped = if sim_mode(ctx) { pocket_check(ctx, l, tiles, launch, 12, None, POCKET_SECS, false, None).trapped } else { 0 };
    Assess { check, pick, dead, unreached, unlock_open, trapped, unreached_names, unlock_names }
}

/// Keep the current layout instead of the search's best? When the best does not rank above it (Assess::rank; a tie
/// keeps the current layout, which needs no moves).
pub fn keep_current(cur: &Assess, best: &Assess) -> bool {
    cur.rank() <= best.rank()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn a(check: f64, dead: usize, trapped: usize) -> Assess {
        Assess { check, pick: check, dead, unreached: 0, unlock_open: 0, trapped, unreached_names: vec![], unlock_names: vec![] }
    }

    /// The best check score wins, whatever rules either breaks, except that a layout leaving a build site unreached or
    /// an unlock open never replaces one that does not.
    #[test]
    fn current_layout_kept() {
        // 05:25 on 3 Dec: 17 dead tiles and traps; kept there by those rules, here by the check score when it is higher
        assert!(keep_current(&a(-1500.0, 0, 0), &a(-1800.0, 17, 12)));
        assert!(!keep_current(&a(-3000.0, 0, 0), &a(-1800.0, 17, 12)));
        assert!(keep_current(&a(500.0, 0, 0), &a(400.0, 0, 0)));
        assert!(keep_current(&a(500.0, 0, 0), &a(500.0, 0, 0)));
        assert!(!keep_current(&a(500.0, 0, 0), &a(600.0, 0, 0)));
        // a failing current layout is kept too when nothing beats it
        assert!(keep_current(&a(500.0, 22, 0), &a(-2000.0, 17, 12)));
        assert!(!keep_current(&a(500.0, 0, 0), &a(600.0, 3, 1)));
        // build first, then unlock first, above any check score
        let unbuilt = Assess { unreached: 1, ..a(9000.0, 0, 0) };
        let open = Assess { unlock_open: 1, ..a(9000.0, 0, 0) };
        assert!(keep_current(&a(500.0, 0, 0), &unbuilt));
        assert!(keep_current(&a(500.0, 0, 0), &open));
        assert!(!keep_current(&unbuilt, &a(500.0, 0, 0)));
        assert!(!keep_current(&unbuilt, &open));
        // never a layout reaching fewer build sites than the current one, however much better its check (fortstart, 4 Dec)
        let two = Assess { unreached: 2, ..a(500.0, 0, 0) };
        let three = Assess { unreached: 3, ..a(90000.0, 0, 0) };
        assert!(keep_current(&two, &three));
        assert!(!keep_current(&three, &two));
        // a best whose check a trapped worker lifts is ranked without the lift (layout.assess check_pick)
        let lifted = Assess { pick: 450.0, ..a(520.0, 0, 0) };
        assert!(keep_current(&a(500.0, 0, 0), &lifted));
    }
}
