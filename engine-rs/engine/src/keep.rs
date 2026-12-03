//! The current layout is always a candidate (director, 3 Dec): a search never walks away from a layout that passes
//! to propose one that does not. layout.py's final pick has the save's layout as a row ("earlier: current (save)") and
//! logs "kept the current layout" when nothing beats it; this is the same guarantee for engine-rs's own search
//! (layout::search, `bxp search`, the web app), on layout.assess's rules.

use crate::economy::{bp_left, needs_bp, unlocks_char};
use crate::geometry::{Bld, Tiles};
use crate::pocket::{pocket_check, POCKET_SECS};
use crate::score::{total_score, ScoreCtx};
use crate::sim::{sim_mode, with_runs, CHECK_RUNS};
use crate::town::Launch;

/// layout.SITE_REACH_BP: a build site counts as reached at min(this, points left) build points per harvest.
pub const SITE_REACH_BP: f64 = 1.0;

/// layout.assess, the parts the pick's acceptance reads: the check score (CHECK_RUNS harvests), tiles breaking the
/// resource-tile rule, build sites not reached, character unlocks not finished in one harvest (the score's own
/// runs), runs of pocket_check (12) that trap a worker. ok: all four 0.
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
}

impl Assess {
    pub fn ok(&self) -> bool {
        self.dead == 0 && self.unreached == 0 && self.unlock_open == 0 && self.trapped == 0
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
    ctx.check_trap.set(true);
    let pick = with_runs(ctx, Some(CHECK_RUNS), None, || total_score(ctx, l, tiles, base, launch)).0;
    ctx.check_trap.set(false);
    let sb = |id: i64| ctx.town.buildings.iter().find(|b| b.id == id);
    let site_on = r1.model.opts.site_min_bp != 0.0 && !r1.model.opts.site_min_bp.is_nan();
    let hv = r1.harvest.clone();
    let mut unreached = 0;
    for (i, b) in l.iter().enumerate() {
        if b.planned || !needs_bp(&b.state) || !site_on {
            continue;
        }
        let got = hv.as_ref().map(|h| h.bp_by[i]).unwrap_or(0.0);
        if got < SITE_REACH_BP.min(bp_left(gd, b, sb(b.id))) - 1e-9 {
            unreached += 1;
        }
    }
    let mut unlock_open = 0;
    if l.iter().any(|b| !b.planned && needs_bp(&b.state) && unlocks_char(gd, b)) {
        let (_, rs, _) = total_score(ctx, l, tiles, base, launch);
        for (i, b) in l.iter().enumerate() {
            if !b.planned && needs_bp(&b.state) && unlocks_char(gd, b) {
                let got = rs.harvest.as_ref().map(|h| h.bp_by[i]).unwrap_or(0.0);
                if got < bp_left(gd, b, sb(b.id)) - 1e-6 {
                    unlock_open += 1;
                }
            }
        }
    }
    let trapped = if sim_mode(ctx) { pocket_check(ctx, l, tiles, launch, 12, None, POCKET_SECS, false, None).trapped } else { 0 };
    Assess { check, pick, dead, unreached, unlock_open, trapped }
}

/// Keep the current layout instead of the search's best? When the current one passes and the best does not, or both
/// pass and the best's check score is not above the current's (layout.pick_final: the best check among the rows that
/// pass; a tie keeps the current layout, which needs no moves).
pub fn keep_current(cur: &Assess, best: &Assess) -> bool {
    cur.ok() && (!best.ok() || best.pick <= cur.pick)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn a(check: f64, dead: usize, trapped: usize) -> Assess {
        Assess { check, pick: check, dead, unreached: 0, unlock_open: 0, trapped }
    }

    /// A passing current layout is never given up for a best that fails, whatever its check score (05:25 on 3 Dec:
    /// the search reported nothing acceptable); a passing best above it wins; a failing current one never blocks.
    #[test]
    fn current_layout_kept() {
        assert!(keep_current(&a(-3000.0, 0, 0), &a(-1800.0, 17, 12)));
        assert!(keep_current(&a(500.0, 0, 0), &a(400.0, 0, 0)));
        assert!(keep_current(&a(500.0, 0, 0), &a(500.0, 0, 0)));
        assert!(!keep_current(&a(500.0, 0, 0), &a(600.0, 0, 0)));
        assert!(!keep_current(&a(500.0, 22, 0), &a(-2000.0, 17, 12)));
        assert!(!keep_current(&a(500.0, 0, 1), &a(100.0, 0, 0)));
        // a best whose check a trapped worker lifts is ranked without the lift (layout.assess check_pick)
        let lifted = Assess { pick: 450.0, ..a(520.0, 0, 0) };
        assert!(keep_current(&a(500.0, 0, 0), &lifted));
    }
}
