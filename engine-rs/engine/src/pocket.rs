//! The pocket check of tools/layout.py (`pocket_check`, harvest_sim `pocket_spans`): does a layout trap a worker? A
//! worker whose bounces stay inside a 2 x 2 tile box for more than 4 s of harvest clock is trapped (harvest 6, the Guild
//! Hall pocket: dozens of bounces a second in one spot until the clock ends). 12 simulated harvests over the aim mode's
//! spread (seed 11) around the launch, at the tiles' mean stock: the same harvests as Python's, so the counts match.
//! A stretch on an active Iron Fortress with a build site in its range that ends before the worker's last bounce is
//! allowed (the worker leaves the pocket; layout.py, 3 Dec).

use crate::bits::{bit, mask_of};
use crate::decode::TILE;
use crate::economy::{char_levels, house_ability, needs_bp, opts_with, EconOptsPartial};
use crate::geometry::{in_range, Bld, Tiles};
use crate::harvest::{aim_launches, pack, run_full, sample_stock, town_bonuses, AimMode, Field, RunEvent, RunScratch, BOTTOM};
use crate::py::{py_fmt_f, py_fmt_g};
use crate::score::ScoreCtx;
use crate::sim::{aim_spec_of, full_launch, stage_crew, stock_model};
use crate::town::Launch;
use serde_json::{json, Value};
use std::collections::VecDeque;

pub const POCKET_BOX: f64 = 2.0 * TILE;
pub const POCKET_SECS: f64 = 4.0;

/// One worker's longest stay in a box: seconds, from t0 to t1, and the shapes (layout indices; walls < 0) it bounced on.
#[derive(Clone, Debug, PartialEq)]
pub struct PocketSpan {
    pub secs: f64,
    pub t0: f64,
    pub t1: f64,
    pub shapes: Vec<i32>,
}

impl PocketSpan {
    pub fn to_json(&self) -> Value {
        json!([self.secs, self.t0, self.t1, self.shapes])
    }
}

/// harvest_sim.pocket_spans over one worker's bounces ([x, y, t] and the shape each hit, in order): the longest stretch
/// in which every bounce stays inside a box x box square.
pub fn pocket_span(p: &[[f64; 3]], shapes: &[i32], box_: f64) -> PocketSpan {
    let mut best = PocketSpan { secs: 0.0, t0: 0.0, t1: 0.0, shapes: vec![] };
    // monotonic deques of indices: min x, max x, min y, max y
    let mut qs: [(VecDeque<usize>, usize, bool); 4] =
        [(VecDeque::new(), 0, true), (VecDeque::new(), 0, false), (VecDeque::new(), 1, true), (VecDeque::new(), 1, false)];
    let mut i = 0usize;
    for j in 0..p.len() {
        for (q, key, low) in qs.iter_mut() {
            while let Some(&b) = q.back() {
                let pop = if *low { p[b][*key] >= p[j][*key] } else { p[b][*key] <= p[j][*key] };
                if !pop {
                    break;
                }
                q.pop_back();
            }
            q.push_back(j);
        }
        while p[qs[1].0[0]][0] - p[qs[0].0[0]][0] > box_ || p[qs[3].0[0]][1] - p[qs[2].0[0]][1] > box_ {
            i += 1;
            for (q, _, _) in qs.iter_mut() {
                while q.front().is_some_and(|&f| f < i) {
                    q.pop_front();
                }
            }
        }
        if p[j][2] - p[i][2] > best.secs {
            let hi = (j + 1).min(shapes.len());
            let mut sh: Vec<i32> = shapes[i.min(hi)..hi].to_vec();
            sh.sort();
            sh.dedup();
            best = PocketSpan { secs: p[j][2] - p[i][2], t0: p[i][2], t1: p[j][2], shapes: sh };
        }
    }
    best
}

/// pocket_spans over traced paths (run(..., trace) paths: [x, y, t] for the launch point, every bounce, the exit or the
/// clock's end) and the shape each bounce hit per worker (optional): only the bounces count, so the launch point and
/// the last point are dropped.
pub fn pocket_spans(paths: &[Vec<[f64; 3]>], shapes: Option<&[Vec<i32>]>, box_: f64) -> Vec<PocketSpan> {
    paths
        .iter()
        .enumerate()
        .map(|(w, path)| {
            let p: &[[f64; 3]] = if path.len() > 2 { &path[1..path.len() - 1] } else { &[] };
            let sh: &[i32] = shapes.and_then(|s| s.get(w)).map(|v| v.as_slice()).unwrap_or(&[]);
            pocket_span(p, sh, box_)
        })
        .collect()
}

#[derive(Clone, Debug)]
pub struct PocketWorst {
    pub secs: f64,
    pub ch: String,
    pub run: usize,
    pub shapes: Vec<String>,
}

#[derive(Clone, Debug)]
pub struct PocketCheck {
    pub runs: usize,
    /// runs in which a worker stays in a pocket longer than secs (and does not leave an earning Fortress pocket)
    pub trapped: usize,
    pub secs: f64,
    pub worst: Option<PocketWorst>,
    pub text: String,
    /// layout indices of the buildings the trapping stretches bounced on
    pub involved: Vec<i32>,
    /// runs in which a worker stays on the Iron Fortress long enough and then leaves (allowed)
    pub earning: usize,
}

impl PocketCheck {
    pub fn to_json(&self) -> Value {
        json!({"runs": self.runs, "trapped": self.trapped, "secs": self.secs,
               "worst": self.worst.as_ref().map(|w| json!({"secs": w.secs, "char": w.ch, "run": w.run, "shapes": w.shapes})),
               "text": self.text, "involved": self.involved, "earning": self.earning})
    }
}

/// layout.fortress_of: index of the Iron Fortress (kBrickHouse) built in this stage whose ability is active.
pub fn fortress_of(ctx: &ScoreCtx, l: &[Bld], bmask: &[u32]) -> Option<usize> {
    let levels = char_levels(&ctx.town);
    let opts = opts_with(&EconOptsPartial { lookahead_levels: Some(0.0), ..Default::default() });
    for (i, b) in l.iter().enumerate() {
        if b.ty == "kBrickHouse" && b.state != "kScaffold" && bit(bmask, i) {
            let (w, _, _) = house_ability(&ctx.gd, &b.ty, &levels, &opts);
            if w >= 1.0 {
                return Some(i);
            }
        }
    }
    None
}

/// Trapped runs of pocket_check's 12 the search's opt-in guard allows (layout.new_best_traps; 3 Dec: a trap
/// is no veto, the check score prices it in).
pub const GUARD_MAX_TRAPPED: usize = 2;

/// layout.new_best_traps: the search's pocket guard. With ctx.pocket_guard, does l trap workers OFTEN at this launch
/// (the search's current one; else ctx.launch)? pocket_check's 12 runs over the aim mode's spread, stopping once more
/// than GUARD_MAX_TRAPPED runs trap one (a Fortress pocket the worker leaves is allowed). Without the guard: false.
/// fort-hub, 3 Dec: with "any trap" every improving state of the Fortress-hub seed (a hub is a pocket by design) was
/// refused as a best, and its best stayed at its start for the whole search.
pub fn guard_traps(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: Option<&Launch>) -> bool {
    if !ctx.pocket_guard {
        return false;
    }
    let ln = launch.cloned().unwrap_or_else(|| ctx.launch.clone());
    // one-run scoring (pocket_runs 1): the one exact harvest is the harvest, so a trap in it is a trap every time
    let max = if pocket_runs(ctx, 12, None) == 1 { 0 } else { GUARD_MAX_TRAPPED };
    pocket_check(ctx, l, tiles, &ln, 12, None, POCKET_SECS, false, Some(max + 1)).trapped > max
}

/// The pocket check's harvests: `runs`, or the one exact run when the score is one-run (ScoreCtx::det: helper aim at a
/// fixed frame time, the maintainer 4 Dec: 8 or 64 runs are for hand aim only; there the spread is 0, so more runs would
/// repeat the same harvest). `mode`: the aim the check is asked in (None: the context's).
pub fn pocket_runs(ctx: &ScoreCtx, runs: usize, mode: Option<AimMode>) -> usize {
    if ctx.det() && mode.is_none_or(|m| m == AimMode::Scripted) {
        runs.min(1)
    } else {
        runs
    }
}

/// layout.pocket_check: `runs` simulated harvests of L's built stage (all of it with build_all) over the aim mode's
/// spread (seed 11). stop_at: stop once that many runs trap a worker.
#[allow(clippy::too_many_arguments)]
pub fn pocket_check(
    ctx: &ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    launch: &Launch,
    runs: usize,
    mode: Option<AimMode>,
    secs: f64,
    build_all: bool,
    stop_at: Option<usize>,
) -> PocketCheck {
    let runs = pocket_runs(ctx, runs, mode);
    let gd = &ctx.gd;
    let bmask = mask_of(l.len(), |i| build_all || !l[i].planned);
    let stage: Vec<bool> = (0..l.len()).map(|i| bit(&bmask, i)).collect();
    let field = Field::new(gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &ctx.field_opts_of(launch));
    let (ce, sm) = town_bonuses(gd, l, Some(&stage));
    let full = full_launch(&ctx.town, launch);
    let crew = stage_crew(ctx, l, &bmask, &full);
    let stock = sample_stock(&stock_model(ctx, l, tiles, build_all), None);
    let p = pack(&field, &crew, Some(&stock), ce, sm);
    let m = mode.unwrap_or(ctx.aim.get());
    let fi = fortress_of(ctx, l, &bmask);
    let earn = fi.is_some_and(|f| (0..l.len()).any(|j| needs_bp(&l[j].state) && bit(&bmask, j) && j != f && in_range(gd, &l[f], &l[j])));
    let (mut trapped, mut earning) = (0usize, 0usize);
    let mut worst: Option<PocketWorst> = None;
    let mut involved: Vec<i32> = Vec::new();
    let mut sc = RunScratch::default();
    for (k, (lx, [ax, ay])) in aim_launches((full.x, full.aim), runs, aim_spec_of(ctx, Some(m)), 11, true).into_iter().enumerate() {
        let mut events: Vec<RunEvent> = Vec::new();
        let r = run_full(&p, lx, ax, ay, k as u64, true, None, &mut sc, None, Some(&mut events));
        let mut shapes: Vec<Vec<i32>> = vec![Vec::new(); crew.len()];
        for &(_, w, s, kind, _) in &events {
            if kind == 0 {
                shapes[w].push(s);
            }
        }
        let paths = r.paths.unwrap_or_default();
        let sp = pocket_spans(&paths, Some(&shapes), POCKET_BOX);
        // the time of each worker's last bounce
        let last: Vec<f64> = paths.iter().map(|path| if path.len() > 2 { path[path.len() - 2][2] } else { 0.0 }).collect();
        let left: Vec<bool> = sp
            .iter()
            .enumerate()
            .map(|(w, v)| earn && fi.is_some_and(|f| v.shapes.contains(&(f as i32))) && v.t1 < last[w] - 1e-9)
            .collect();
        let bad: Vec<&PocketSpan> = sp.iter().enumerate().filter(|(w, v)| v.secs > secs && !left[*w]).map(|(_, v)| v).collect();
        if sp.iter().any(|v| v.secs > secs) && bad.is_empty() {
            earning += 1;
        }
        if !bad.is_empty() {
            trapped += 1;
        }
        for v in &bad {
            for &s in &v.shapes {
                if s >= 0 && !involved.contains(&s) {
                    involved.push(s);
                }
            }
        }
        if stop_at.is_some_and(|s| trapped >= s) {
            break;
        }
        for (w, v) in sp.iter().enumerate() {
            if v.secs > secs && left[w] {
                continue;
            }
            if worst.as_ref().is_none_or(|x| v.secs > x.secs) {
                worst = Some(PocketWorst {
                    secs: v.secs,
                    ch: crew[w].ch.clone(),
                    run: k,
                    shapes: v
                        .shapes
                        .iter()
                        .map(|&s| {
                            if s < 0 {
                                (if s == BOTTOM { "the bottom wall" } else { "the town wall" }).to_string()
                            } else {
                                let b = &l[s as usize];
                                format!("{} #{}", gd.name_of(&b.ty), b.id)
                            }
                        })
                        .collect(),
                });
            }
        }
    }
    involved.sort();
    let mut text = format!(
        "{} of {} simulated harvests ({} aim) trap a worker in a pocket for more than {} s",
        trapped,
        runs,
        m.as_str(),
        py_fmt_g(secs, 6)
    );
    if let Some(w) = worst.as_ref().filter(|w| w.secs > secs) {
        text += &format!("; worst: {} for {} s against {}", w.ch, py_fmt_f(w.secs, 1), w.shapes.join(", "));
    }
    if earning > 0 {
        text += &format!(
            "; in {} more a worker bounces on Iron Fortress #{} (build sites in its range) for more than {} s and then leaves: allowed",
            earning,
            l[fi.unwrap()].id,
            py_fmt_g(secs, 6)
        );
    }
    PocketCheck { runs, trapped, secs, worst, text, involved, earning }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn span_is_the_longest_stay_in_a_box() {
        // the launch point and the last point are left out
        let p = vec![[0.0, -1.0, 0.0], [1.0, 1.0, 1.0], [1.5, 1.2, 2.0], [2.0, 2.0, 3.0], [9.0, 9.0, 4.0], [9.5, 9.0, 9.0], [9.5, 9.4, 10.0], [0.0, 0.0, 11.0]];
        let sp = pocket_spans(&[p], Some(&[vec![3, 4, 3, 5, 6, 6]]), POCKET_BOX);
        assert_eq!(sp[0], PocketSpan { secs: 6.0, t0: 4.0, t1: 10.0, shapes: vec![5, 6] });
    }
}

/// One worker that passed `limit` bounces (walls included) in a simulated harvest (layout.TRAP_BOUNCES): where it was
/// in its last `tail` seconds of harvest clock (world box, cells x0..=x1, y0..=y1 by TILE) and what it bounced on then.
#[derive(Clone, Debug)]
pub struct TrapHit {
    pub run: usize,
    pub ch: String,
    pub bounces: i32,
    pub launch: (f64, [f64; 2]),
    pub world: [f64; 4],
    pub cells: [i64; 4],
    /// (shape: layout index, WALL or BOTTOM; bounces on it in the tail)
    pub shapes: Vec<(i32, usize)>,
}

/// bxp traps: `runs` simulated harvests of l's built stage over the aim mode's spread around launch (seed 11, as
/// pocket_check, stock sampled per run as the score does), and every worker that passed `limit` bounces in one.
#[allow(clippy::too_many_arguments)]
pub fn trap_scan(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, runs: usize, mode: Option<AimMode>, limit: i32, tail: f64) -> Vec<TrapHit> {
    use crate::harvest::PyRandom;
    let runs = pocket_runs(ctx, runs, mode);
    let gd = &ctx.gd;
    let bmask = mask_of(l.len(), |i| !l[i].planned);
    let stage: Vec<bool> = (0..l.len()).map(|i| bit(&bmask, i)).collect();
    let field = Field::new(gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &ctx.field_opts_of(launch));
    let (ce, sm) = town_bonuses(gd, l, Some(&stage));
    let full = full_launch(&ctx.town, launch);
    let crew = stage_crew(ctx, l, &bmask, &full);
    let model = stock_model(ctx, l, tiles, false);
    let p = pack(&field, &crew, None, ce, sm);
    let m = mode.unwrap_or(ctx.aim.get());
    let mut out = Vec::new();
    let mut sc = RunScratch::default();
    for (k, (lx, [ax, ay])) in aim_launches((full.x, full.aim), runs, aim_spec_of(ctx, Some(m)), 11, true).into_iter().enumerate() {
        let mut r_ = PyRandom::from_i64(11 * 1000 + k as i64 + 1);
        let st = sample_stock(&model, Some(&mut r_));
        let held: Vec<i32> = (0..field.n).map(|i| st.get(&i).map(|v| v.trunc().max(0.0) as i32).unwrap_or(p.held[i])).collect();
        let mut events: Vec<RunEvent> = Vec::new();
        let r = run_full(&p, lx, ax, ay, 11 * 1000 + k as u64, true, Some(&held), &mut sc, None, Some(&mut events));
        let paths = r.paths.unwrap_or_default();
        for (w, &wb) in r.wb.iter().enumerate() {
            if wb <= limit {
                continue;
            }
            let path = &paths[w];
            let t_end = path.last().map(|q| q[2]).unwrap_or(0.0);
            let pts: Vec<&[f64; 3]> = path.iter().filter(|q| q[2] >= t_end - tail).collect();
            let mut bx = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
            for q in &pts {
                bx = [bx[0].min(q[0]), bx[1].min(q[1]), bx[2].max(q[0]), bx[3].max(q[1])];
            }
            let mut shapes: Vec<(i32, usize)> = Vec::new();
            for &(t, ew, s, kind, _) in &events {
                if ew == w && kind == 0 && t >= t_end - tail {
                    match shapes.iter_mut().find(|e| e.0 == s) {
                        Some(e) => e.1 += 1,
                        None => shapes.push((s, 1)),
                    }
                }
            }
            shapes.sort_by(|a, b| b.1.cmp(&a.1));
            let c = |v: f64| (v / TILE).round() as i64;
            out.push(TrapHit {
                run: k,
                ch: crew[w].ch.clone(),
                bounces: wb,
                launch: (lx, [ax, ay]),
                world: bx,
                cells: [c(bx[0]), c(bx[1]), c(bx[2]), c(bx[3])],
                shapes,
            });
        }
    }
    out
}
