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
/// apply it to their candidates through pick_json below (`bxp pick`, wasm pickRows).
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
    let name = |b: &Bld| gd.def(&b.ty).name.clone().unwrap_or_else(|| b.ty.clone());
    let unreached_names = unreached_of(ctx, l, &r1);
    let unreached = unreached_names.len();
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

/// The build sites a layout's harvest (the relations `r1`, the check's) leaves under min(SITE_REACH_BP, points left) build
/// points: their names, in layout order (layout.sites_unreached_of; none when the goal has no site target).
pub fn unreached_of(ctx: &ScoreCtx, l: &[Bld], r1: &crate::score::Rel) -> Vec<String> {
    let gd = &*ctx.gd;
    let site_on = r1.model.opts.site_min_bp != 0.0 && !r1.model.opts.site_min_bp.is_nan();
    let sb = |id: i64| ctx.town.buildings.iter().find(|b| b.id == id);
    let mut out = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if b.planned || !needs_bp(&b.state) || !site_on {
            continue;
        }
        let got = r1.harvest.as_ref().map(|h| h.bp_by[i]).unwrap_or(0.0);
        if got < SITE_REACH_BP.min(bp_left(gd, b, sb(b.id))) - 1e-9 {
            out.push(gd.def(&b.ty).name.clone().unwrap_or_else(|| b.ty.clone()));
        }
    }
    out
}

/// layout.check_reach: (the check score, build sites unreached on the check's harvests): the order the screen of a
/// search's bests assesses them in (layout::screen_bests), from one checked score (assess counts unreached the same way).
pub fn check_reach(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch) -> (f64, usize) {
    let (check, r1, _) = with_runs(ctx, Some(CHECK_RUNS), None, || total_score(ctx, l, tiles, base, launch));
    (check, unreached_of(ctx, l, &r1).len())
}

/// Keep the current layout instead of the search's best? When the best does not rank above it (Assess::rank; a tie
/// keeps the current layout, which needs no moves).
pub fn keep_current(cur: &Assess, best: &Assess) -> bool {
    cur.rank() <= best.rank()
}

/// One candidate of the final pick between several layouts (each search's best, the earlier plans, the save's own): THE
/// pick rule, one copy for layout.py (`bxp pick`), the helper and the page (wasm `pick`), and tools/websearch_repro.py
/// (onecopy, 8 Dec: it was in Python pick_final, TypeScript nearTie.ts and the repro script, three copies).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct PickRow {
    /// Assess::rank (sites unreached, unlocks open, minus the value ranked: the one exact run in helper aim, the check
    /// without a trapped worker's lift by hand). None: not assessed (ranked by `total` alone, after nothing).
    pub rank: Option<(usize, usize, f64)>,
    /// The search's own total (with planned buildings the pick ranks by it, under build first and unlock first).
    pub total: f64,
    /// The mean of its next NEXT_HARVESTS harvests' one exact runs (sim::next_harvests), when it has them.
    pub next_mean: Option<f64>,
    /// The game will not fire its launch (a red aim preview: rules::FirstBounce): no candidate at all.
    pub red: bool,
    /// ENCLOSED RULE (enclosed.rs): its resource tiles inside the building cluster (the result's `enclosedRule.inside`; 0
    /// when the row does not say). The pick ranks the fewest first, above everything else (the maintainer's hard rule, 8 Dec; a
    /// seed that could not be cleared never wins on score over one that was: enclosed2, 9 Dec).
    pub inside: usize,
    /// THE RING RULE FIRST (ringzero; 9 Dec 12:5x: "count first, then score"): its tiles of another resource in a
    /// harvester's range (the result's `ringRule.violations` while the rule is on, else 0; 0 when the row does not say).
    /// Ranked after the enclosed rule's count, build first and unlock first, above the value.
    pub ring: usize,
}

/// The sort keys of pick_order (smaller first): the enclosed rule's count, build first, unlock first, the ring rule's count,
/// the value ranked; with `by_total` (planned buildings) the total instead of the value and no near-tie break. In a near
/// tie at the top (the acceptable rows with the fewest inside and then the fewest ring violations, within TIE_SHARE of the
/// best value, at least two) the tied rows rank as the best one and then by their next harvests, a tied row without next
/// harvests by its own value after them (layout.py _pick_rank / next_harvest_scores).
pub fn pick_keys(rows: &[PickRow], by_total: bool) -> Vec<[f64; 6]> {
    let mut keys: Vec<[f64; 6]> = rows
        .iter()
        .map(|r| match r.rank {
            Some((u, o, v)) => [r.inside as f64, u as f64, o as f64, r.ring as f64, if by_total { -r.total } else { v }, 0.0],
            None => [r.inside as f64, 0.0, 0.0, r.ring as f64, -r.total, 0.0],
        })
        .collect();
    if by_total {
        return keys;
    }
    let ok: Vec<usize> = tied_candidates(rows);
    if ok.len() < 2 {
        return keys;
    }
    let top = ok.iter().map(|&i| -keys[i][4]).fold(f64::NEG_INFINITY, f64::max);
    let tied: Vec<usize> = ok.into_iter().filter(|&i| -keys[i][4] >= top - TIE_SHARE * top.abs()).collect();
    if tied.len() < 2 {
        return keys;
    }
    for i in tied {
        keys[i] = match rows[i].next_mean {
            Some(nm) if nm.is_finite() => [rows[i].inside as f64, 0.0, 0.0, rows[i].ring as f64, -top, -nm],
            _ => [keys[i][0], keys[i][1], keys[i][2], keys[i][3], keys[i][4], f64::INFINITY],
        };
    }
    keys
}

/// The rows a near tie can take in (acceptable: every build site reached and every unlock finished, assessed, not red),
/// of those the ones with the fewest resource tiles inside the cluster (0 whenever a row has none: review of #418, a tie
/// is still broken when every row keeps the same count).
fn tied_candidates(rows: &[PickRow]) -> Vec<usize> {
    let ok: Vec<usize> = (0..rows.len()).filter(|&i| !rows[i].red && matches!(rows[i].rank, Some((0, 0, _)))).collect();
    let least = ok.iter().map(|&i| rows[i].inside).min().unwrap_or(0);
    let ok: Vec<usize> = ok.into_iter().filter(|&i| rows[i].inside == least).collect();
    // ... and of those the fewest ring violations (THE RING RULE FIRST, ringzero)
    let fewest = ok.iter().map(|&i| rows[i].ring).min().unwrap_or(0);
    ok.into_iter().filter(|&i| rows[i].ring == fewest).collect()
}

/// The rows in the near tie at the top (they need next_mean for the break; fewer than two: no tie). by_total: none.
pub fn near_tie(rows: &[PickRow], by_total: bool) -> Vec<usize> {
    if by_total {
        return vec![];
    }
    let ok = tied_candidates(rows);
    if ok.len() < 2 {
        return vec![];
    }
    let v = |i: usize| -rows[i].rank.map(|r| r.2).unwrap_or(f64::INFINITY);
    let top = ok.iter().map(|&i| v(i)).fold(f64::NEG_INFINITY, f64::max);
    let tied: Vec<usize> = ok.into_iter().filter(|&i| v(i) >= top - TIE_SHARE * top.abs()).collect();
    if tied.len() < 2 {
        vec![]
    } else {
        tied
    }
}

/// The rows best first (a stable order: of equal keys the first given first); red rows are left out. Empty: no candidate.
pub fn pick_order(rows: &[PickRow], by_total: bool) -> Vec<usize> {
    let keys = pick_keys(rows, by_total);
    let mut idx: Vec<usize> = (0..rows.len()).filter(|&i| !rows[i].red).collect();
    idx.sort_by(|&a, &b| keys[a].partial_cmp(&keys[b]).unwrap_or(std::cmp::Ordering::Equal));
    idx
}

/// The row the pick takes (pick_order's first), None when every row is red or there is none.
pub fn pick_index(rows: &[PickRow], by_total: bool) -> Option<usize> {
    pick_order(rows, by_total).first().copied()
}

impl PickRow {
    /// From JSON {"rank": [u, o, v] | null, "total": x, "nextMean": x | null, "red": bool, "inside": n, "ring": n} (the page's search reply, the
    /// helper's, `bxp pick`'s rows).
    pub fn from_json(v: &serde_json::Value) -> PickRow {
        let rank = v.get("rank").and_then(|r| r.as_array()).filter(|a| a.len() == 3).map(|a| {
            (a[0].as_f64().unwrap_or(0.0) as usize, a[1].as_f64().unwrap_or(0.0) as usize, a[2].as_f64().unwrap_or(f64::INFINITY))
        });
        PickRow {
            rank,
            total: v.get("total").and_then(|x| x.as_f64()).unwrap_or(f64::NEG_INFINITY),
            next_mean: v.get("nextMean").and_then(|x| x.as_f64()),
            red: v.get("red").and_then(|x| x.as_bool()).unwrap_or(false),
            inside: v.get("inside").and_then(|x| x.as_u64()).unwrap_or(0) as usize,
            ring: v.get("ring").and_then(|x| x.as_u64()).unwrap_or(0) as usize,
        }
    }
}

/// A search result's "ring" for its pick row (result_json "ringRule": its violations while the rule was on, else 0).
pub fn ring_of_result(r: &serde_json::Value) -> u64 {
    match r.get("ringRule") {
        Some(g) if g.get("on").and_then(|x| x.as_bool()).unwrap_or(false) => g.get("violations").and_then(|x| x.as_u64()).unwrap_or(0),
        _ => 0,
    }
}

/// `bxp pick` / wasm `pick`: {"rows": [PickRow JSON], "byTotal": bool} -> {"order": [indices best first], "pick": index
/// or null, "tied": [the near tie's rows]}.
pub fn pick_json(req: &serde_json::Value) -> serde_json::Value {
    let rows: Vec<PickRow> = req.get("rows").and_then(|r| r.as_array()).map(|a| a.iter().map(PickRow::from_json).collect()).unwrap_or_default();
    let by_total = req.get("byTotal").and_then(|b| b.as_bool()).unwrap_or(false);
    let order = pick_order(&rows, by_total);
    serde_json::json!({"order": order, "pick": order.first(), "tied": near_tie(&rows, by_total)})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn r(one: f64, next: Option<f64>, rank0: usize) -> PickRow {
        PickRow { rank: Some((rank0, 0, -one)), total: one, next_mean: next, red: false, inside: 0, ring: 0 }
    }

    /// THE RING RULE FIRST (ringzero): fewer ring violations rank above any value, below the enclosed rule's count, build
    /// first and unlock first; the near tie is only among the rows with the fewest.
    #[test]
    fn pick_ranks_the_ring_count_before_the_value() {
        let w = |one: f64, next: Option<f64>, rank0: usize, ring: usize| PickRow { ring, ..r(one, next, rank0) };
        assert_eq!(pick_index(&[w(90000.0, None, 0, 1), w(80000.0, None, 0, 0)], false), Some(1));
        assert_eq!(pick_index(&[w(80000.0, None, 0, 2), w(90000.0, None, 0, 1), w(70000.0, None, 0, 1)], false), Some(1));
        // below build first
        assert_eq!(pick_index(&[w(90000.0, None, 0, 3), w(99000.0, None, 1, 0)], false), Some(0));
        // below the enclosed rule
        assert_eq!(pick_index(&[PickRow { inside: 1, ..w(90000.0, None, 0, 0) }, w(80000.0, None, 0, 2)], false), Some(1));
        // with planned buildings too
        assert_eq!(pick_index(&[w(90000.0, None, 0, 1), w(80000.0, None, 0, 0)], true), Some(1));
        // a near tie with a row of more violations: that row is not in it, and the tie's next harvests do not lift it
        assert_eq!(pick_index(&[w(1000.0, Some(9999.0), 0, 1), w(999.0, Some(10.0), 0, 0), w(998.0, Some(20.0), 0, 0)], false), Some(2));
        assert_eq!(near_tie(&[w(1000.0, None, 0, 1), w(999.0, None, 0, 0), w(998.0, None, 0, 0)], false), vec![1, 2]);
        // a row without "ring" reads 0
        assert_eq!(PickRow::from_json(&serde_json::json!({"rank": [0, 0, -5.0], "total": 5.0})).ring, 0);
        assert_eq!(PickRow::from_json(&serde_json::json!({"rank": [0, 0, -5.0], "total": 5.0, "ring": 4})).ring, 4);
        assert_eq!(ring_of_result(&serde_json::json!({"ringRule": {"on": true, "violations": 3}})), 3);
        assert_eq!(ring_of_result(&serde_json::json!({"ringRule": {"on": false, "violations": 3}})), 0);
    }

    /// ENCLOSED RULE (enclosed2, 9 Dec): a row with fewer resource tiles inside the cluster ranks first, above build first,
    /// the score and the near tie; equal counts rank as before; a row without the count counts 0.
    #[test]
    fn fewer_inside_first() {
        let ins = |one: f64, n: usize| PickRow { inside: n, ..r(one, None, 0) };
        assert_eq!(pick_index(&[ins(2000.0, 3), ins(1000.0, 0)], false), Some(1));
        assert_eq!(pick_index(&[ins(2000.0, 3), ins(1000.0, 1), ins(5000.0, 2)], false), Some(1));
        assert_eq!(pick_index(&[ins(2000.0, 0), ins(1000.0, 0)], false), Some(0));
        // above build first too, and with planned buildings (by the total)
        assert_eq!(pick_index(&[PickRow { inside: 0, ..r(1000.0, None, 1) }, ins(9000.0, 1)], false), Some(0));
        assert_eq!(pick_index(&[ins(9000.0, 1), ins(1000.0, 0)], true), Some(1));
        // a row with tiles inside is no member of the near tie
        let mut tied = ins(1000.0, 1);
        tied.next_mean = Some(99999.0);
        assert_eq!(pick_index(&[PickRow { next_mean: Some(10.0), ..ins(1001.0, 0) }, tied.clone()], false), Some(0));
        assert!(near_tie(&[ins(1001.0, 0), tied.clone()], false).is_empty());
        // every row with the same count: the near tie breaks by the next harvests as before
        let a = PickRow { next_mean: Some(10.0), ..ins(1001.0, 1) };
        assert_eq!(pick_index(&[a.clone(), tied.clone()], false), Some(1));
        assert_eq!(near_tie(&[a.clone(), tied.clone()], false), vec![0, 1]);
        // and a row with fewer inside still wins over the tie
        assert_eq!(pick_index(&[a, tied, ins(500.0, 0)], false), Some(2));
        // from JSON: the count read, a missing count 0
        let v = serde_json::json!({"rows": [{"rank": [0, 0, -2000.0], "total": 2000.0, "inside": 4}, {"rank": [0, 0, -1000.0], "total": 1000.0}]});
        assert_eq!(pick_json(&v)["pick"], serde_json::json!(1));
    }

    /// web/app/src/engine/nearTie.test.ts, case for case (the page's pick before onecopy).
    #[test]
    fn final_pick() {
        assert_eq!(pick_index(&[r(1000.0, Some(900.0), 0), r(1100.0, Some(500.0), 0), r(900.0, Some(999.0), 0)], false), Some(1));
        // within 0.5 % of the best, the best next harvests win (his 4 Dec 20:08 save, seed 101)
        assert_eq!(pick_index(&[r(81420.4, Some(64550.4), 0), r(81542.5, Some(67363.8), 0)], false), Some(1));
        assert_eq!(pick_index(&[r(81542.5, Some(64550.4), 0), r(81420.4, Some(67363.8), 0)], false), Some(1));
        // a tied best without next harvests ranks after the tied ones that have them
        assert_eq!(pick_index(&[r(1000.0, None, 0), r(999.0, Some(800.0), 0)], false), Some(1));
        // build first stays above everything, and an unacceptable best is no tie
        assert_eq!(pick_index(&[r(2000.0, Some(9999.0), 1), r(1000.0, Some(10.0), 0)], false), Some(1));
        assert_eq!(pick_index(&[r(1000.0, Some(10.0), 0), r(1001.0, Some(9999.0), 1)], false), Some(0));
        // with planned buildings: by the total under build first, no tie break
        assert_eq!(pick_index(&[r(1000.0, Some(10.0), 0), r(999.0, Some(9999.0), 0)], true), Some(0));
        // a red row is no candidate, however good
        let mut red = r(5000.0, None, 0);
        red.red = true;
        assert_eq!(pick_index(&[red.clone(), r(1000.0, None, 0)], false), Some(1));
        assert_eq!(pick_index(&[red], false), None);
        // the near tie's members
        assert_eq!(near_tie(&[r(1000.0, None, 0), r(999.0, None, 0), r(900.0, None, 0), r(1001.0, None, 1)], false), vec![0, 1]);
        assert!(near_tie(&[r(1000.0, None, 0), r(900.0, None, 0)], false).is_empty());
        // equal keys: the first given first
        assert_eq!(pick_order(&[r(1000.0, None, 0), r(1000.0, None, 0)], false), vec![0, 1]);
    }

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
