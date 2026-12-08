//! Staffing: who works which building, as part of the plan (asked 4 Dec 2026). A character working a Gold Mine stays
//! home from the launch and mines for it (Gold Digger: +1 gold per paying hit and level); one on a Farm, Lumberyard or
//! Stone Mine launches too. Reassigning is free in the game (AssignWorkerUI.SelectItem), so the search tries it like
//! any other move: the staffing is carried by the launch (Launch.staff, only what differs from the save), every score
//! reads the town through it (ScoreCtx::town_of), and the plan's launch, order and staffing are chosen together.

use crate::harvest::EXCLUDED_WORKSTATIONS;
use crate::rng::Rng;
use crate::score::ScoreCtx;
use crate::sim::available_char;
use crate::geometry::Bld;
use crate::town::{js_str, truthy, Launch, Staff, Town};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub const MINE: &str = "kGoldMine";
/// The share of the search's trials that are staffing moves.
pub const P_STAFF: f64 = 0.015;

/// A staffing from JSON ({"41": "kWimp", "70": null}); None when it is absent or empty.
pub fn from_json(v: &Value) -> Option<Staff> {
    let m: Staff = v
        .as_object()?
        .iter()
        .filter_map(|(k, c)| Some((k.parse::<i64>().ok()?, c.as_str().filter(|s| !s.is_empty()).map(String::from))))
        .collect();
    (!m.is_empty()).then_some(m)
}

/// The launch's staffing as a cache key ("" without one).
pub fn sig(launch: &Launch) -> String {
    let mut s = String::new();
    for (id, c) in launch.staff.iter().flatten() {
        s.push_str(&format!("{}:{};", id, c.as_deref().unwrap_or("-")));
    }
    s
}

/// The buildings whose having a worker at all differs from the context's town (score::model_of's key).
pub fn presence(ctx: &ScoreCtx, launch: &Launch) -> String {
    let mut s = String::new();
    for (id, c) in launch.staff.iter().flatten() {
        let had = worker_of(&ctx.town, *id).is_some() || ctx.staff.borrow().get(id).map(|c| !c.is_empty()).unwrap_or(false);
        if had != c.is_some() {
            s.push_str(&format!("{}{};", if c.is_some() { '+' } else { '-' }, id));
        }
    }
    s
}

/// The save's worker of a building.
pub fn worker_of(town: &Town, id: i64) -> Option<String> {
    let b = town.buildings.iter().find(|b| b.id == id)?;
    truthy(&b.worker_char).then(|| js_str(&b.worker_char))
}

/// The moves: which built Gold Mines may change hands, and between whom.
#[derive(Clone, Debug)]
pub struct StaffMoves {
    /// The built Gold Mines of the layout.
    mines: Vec<i64>,
    /// Who works the mines and the other jobs a worker can be swapped with (Farm, Lumberyard, Stone Mine) in the save.
    start: Staff,
    /// The characters that may be moved: on one of those jobs, or idle and in the worker order.
    pool: Vec<String>,
}

impl StaffMoves {
    /// The staffing moves of a town, None when there is nothing to choose (no built mine). Workers of Gatherer's Huts,
    /// Crystal Caverns and planned buildings are left alone, and so is a character the game cannot send to work.
    pub fn new(ctx: &ScoreCtx, l: &[Bld]) -> Option<StaffMoves> {
        let town = &ctx.town;
        let given = ctx.staff.borrow();
        let mut start: Staff = BTreeMap::new();
        let mut mines = Vec::new();
        let mut fixed: Vec<String> = Vec::new();
        for (id, c) in given.iter() {
            if !town.buildings.iter().any(|b| b.id == *id && b.ty == MINE) {
                fixed.push(c.clone());
            }
        }
        for b in l {
            if b.planned || b.state == "kScaffold" || !town.buildings.iter().any(|s| s.id == b.id) {
                continue;
            }
            let who = worker_of(town, b.id).or_else(|| given.get(&b.id).cloned().filter(|c| !c.is_empty()));
            if b.ty == MINE {
                mines.push(b.id);
                start.insert(b.id, who);
            } else if let Some(c) = who {
                if EXCLUDED_WORKSTATIONS.contains(&b.ty.as_str()) {
                    fixed.push(c);
                } else {
                    start.insert(b.id, Some(c));
                }
            }
        }
        let pool: Vec<String> = town
            .chars
            .iter()
            .filter(|c| {
                let job = start.values().any(|w| w.as_deref() == Some(c.ty.as_str()));
                available_char(town, c)
                    && c.ty != "kInfluencer"
                    && town.char_worker_order.contains(&c.ty)
                    && !fixed.contains(&c.ty)
                    && (c.state_is("kIdle") || (c.state_is("kWorking") && job))
            })
            .map(|c| c.ty.clone())
            .collect();
        (!mines.is_empty() && !pool.is_empty()).then_some(StaffMoves { mines, start, pool })
    }

    /// Who works what under `launch`'s staffing.
    pub fn jobs(&self, launch: &Launch) -> Staff {
        let mut s = self.start.clone();
        for (id, c) in launch.staff.iter().flatten() {
            s.insert(*id, c.clone());
        }
        s
    }

    /// The launch with mine `m` worked by `to` (None: nobody): a character with another job swaps with the mine's
    /// worker, an idle one takes over and the mine's worker goes idle (and launches). None when it changes nothing, or
    /// would leave a Farm, Lumberyard or Stone Mine empty.
    pub fn assign(&self, launch: &Launch, m: i64, to: Option<&str>) -> Option<Launch> {
        let mut jobs = self.jobs(launch);
        let old = jobs.get(&m)?.clone();
        if old.as_deref() == to {
            return None;
        }
        if let Some(c) = to {
            if let Some(j) = jobs.iter().find(|(_, w)| w.as_deref() == Some(c)).map(|(j, _)| *j) {
                if old.is_none() && !self.mines.contains(&j) {
                    return None;
                }
                jobs.insert(j, old);
            }
        }
        jobs.insert(m, to.map(String::from));
        Some(self.with_jobs(launch, &jobs))
    }

    /// The launch with that staffing, kept as what differs from the save.
    fn with_jobs(&self, launch: &Launch, jobs: &Staff) -> Launch {
        let d: Staff = jobs.iter().filter(|(id, c)| self.start.get(id) != Some(c)).map(|(id, c)| (*id, c.clone())).collect();
        Launch { staff: (!d.is_empty()).then_some(d), ..launch.clone() }
    }

    /// A trial staffing move, or None (most trials): a random mine and a random character, or nobody.
    pub fn mv(&self, rnd: &mut Rng, launch: &Launch) -> Option<Launch> {
        if rnd.random() >= P_STAFF {
            return None;
        }
        let m = *rnd.choice(&self.mines);
        let k = rnd.randbelow(self.pool.len() as u64 + 1) as usize;
        self.assign(launch, m, self.pool.get(k).map(|s| s.as_str()))
    }

    /// Every staffing one move away from `launch`'s.
    pub fn neighbours(&self, launch: &Launch) -> Vec<Launch> {
        let mut out = Vec::new();
        for &m in &self.mines {
            for c in self.pool.iter().map(|c| Some(c.as_str())).chain([None]) {
                if let Some(x) = self.assign(launch, m, c) {
                    if !out.contains(&x) {
                        out.push(x);
                    }
                }
            }
        }
        out
    }
}

/// The plan's staffing for the save writer and the page: {"staffing": every built job's worker, "staffing_changes":
/// what differs from the save, "crew": who launches, in order}.
pub fn plan_json(ctx: &ScoreCtx, l: &[Bld], bmask: &[u32], launch: &Launch) -> (Value, Value, Value) {
    let mut jobs = serde_json::Map::new();
    let mut changes = Vec::new();
    let town = ctx.town_of(launch);
    let given = ctx.staff_of(launch);
    for b in l {
        if b.planned || !ctx.town.buildings.iter().any(|s| s.id == b.id) {
            continue;
        }
        let from = worker_of(&ctx.town, b.id);
        let to = worker_of(&town, b.id).or_else(|| given.get(&b.id).cloned().filter(|c| !c.is_empty()));
        if from.is_none() && to.is_none() {
            continue;
        }
        jobs.insert(b.id.to_string(), json!(to));
        if from != to {
            changes.push(json!({"id": b.id, "type": b.ty, "name": ctx.gd.def(&b.ty).name, "from": from, "to": to}));
        }
    }
    let crew: Vec<String> = crate::sim::stage_crew(ctx, l, bmask, launch).into_iter().map(|w| w.ch).collect();
    (Value::Object(jobs), Value::Array(changes), json!(crew))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::gamedata::GameData;
    use crate::geometry::{owned_tiles, town_from_save};
    use crate::score::{make_ctx, total_score, CtxOpts};
    use crate::sim::{full_launch, stage_crew, stage_mask};
    use std::sync::Arc;

    fn repo(p: &str) -> String {
        std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap()
    }

    fn setup() -> (Arc<GameData>, Arc<Town>) {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Arc::new(Town::from_json_str(&repo("data/fixtures/save-3dec-2129.json")).unwrap());
        (gd, town)
    }

    /// Both sides of a job stay consistent (the game resets a worker whose own record disagrees, SaveMgr.LoadMetaInSlot).
    fn consistent(t: &Town) -> bool {
        let sb: Vec<(i64, String)> = t.buildings.iter().filter(|b| truthy(&b.worker_char)).map(|b| (b.id, js_str(&b.worker_char))).collect();
        sb.iter().all(|(id, c)| t.chars.iter().any(|x| x.ty == *c && x.state_is("kWorking") && x.worker_building_id == Some(*id)))
            && t.chars.iter().filter(|c| c.state_is("kWorking")).all(|c| sb.iter().any(|(id, w)| *w == c.ty && Some(*id) == c.worker_building_id))
    }

    #[test]
    fn moves_keep_every_job_consistent() {
        let (gd, town) = setup();
        assert!(consistent(&town));
        let ctx = make_ctx(gd, town.clone(), &CtxOpts::default());
        let l = town_from_save(&town, &[]);
        let sm = StaffMoves::new(&ctx, &l).expect("built mines");
        let mut launch = full_launch(&town, &ctx.launch);
        let mut rnd = Rng::new(3);
        let (mut made, mut empty) = (0, 0);
        for _ in 0..20000 {
            if let Some(n) = sm.mv(&mut rnd, &launch) {
                assert_ne!(n.staff, launch.staff);
                assert!((n.x, n.aim, &n.order) == (launch.x, launch.aim, &launch.order));
                launch = n;
                made += 1;
                let t = ctx.town_of(&launch);
                assert!(consistent(&t), "{:?}", launch.staff);
                // a mine may be left empty; a Farm, Lumberyard or Stone Mine never is
                for (id, c) in sm.start.iter() {
                    if !sm.mines.contains(id) {
                        assert!(worker_of(&t, *id).is_some(), "{id} lost {c:?}");
                    }
                }
                empty += sm.mines.iter().any(|m| worker_of(&t, *m).is_none()) as i32;
            }
        }
        assert!(made > 100 && empty > 0, "{made} moves, {empty} with an empty mine");
        // swapping back by hand returns to the save's own staffing: no staffing at all
        let m = sm.mines[0];
        let own = sm.start[&m].clone();
        let base = full_launch(&town, &ctx.launch);
        let other = sm.pool.iter().find(|c| Some(c.as_str()) != own.as_deref()).unwrap();
        let there = sm.assign(&base, m, Some(other)).unwrap();
        assert_eq!(sm.assign(&there, m, own.as_deref()).unwrap().staff, None);
        assert_eq!(sm.neighbours(&base).iter().filter(|n| n.staff.is_none()).count(), 0);
    }

    #[test]
    fn a_mine_worker_stays_home_and_an_empty_mine_frees_one() {
        let (gd, town) = setup();
        let ctx = make_ctx(gd, town.clone(), &CtxOpts::default());
        let l = town_from_save(&town, &[]);
        let bm = stage_mask(&l, false);
        let sm = StaffMoves::new(&ctx, &l).unwrap();
        let base = full_launch(&town, &ctx.launch);
        let crew = |ln: &Launch| stage_crew(&ctx, &l, &bm, ln).into_iter().map(|w| w.ch).collect::<Vec<_>>();
        let c0 = crew(&base);
        let m = *sm.mines.iter().find(|m| sm.start[m].is_some()).expect("a staffed mine");
        let own = sm.start[&m].clone().unwrap();
        assert!(!c0.contains(&own));
        // nobody in the mine: its worker launches
        let e = sm.assign(&base, m, None).unwrap();
        assert!(crew(&e).contains(&own) && crew(&e).len() == c0.len() + 1);
        assert_eq!(presence(&ctx, &e), format!("-{m};"));
        // an idle launcher takes the mine: they swap places
        let idle = c0.iter().find(|c| sm.pool.contains(c) && !sm.start.values().any(|w| w.as_ref() == Some(*c))).unwrap().clone();
        let s = sm.assign(&base, m, Some(&idle)).unwrap();
        assert!(crew(&s).contains(&own) && !crew(&s).contains(&idle) && crew(&s).len() == c0.len());
        assert_eq!(presence(&ctx, &s), "");
        let (jobs, changes, _) = plan_json(&ctx, &l, &bm, &s);
        assert_eq!(jobs[m.to_string()], json!(idle));
        assert_eq!(changes.as_array().unwrap().len(), 1);
        // the JSON round trip (bxp anneal's 4th item)
        assert_eq!(from_json(&json!(s.staff)), s.staff);
        assert_eq!(serde_json::from_value::<Launch>(serde_json::to_value(&s).unwrap()).unwrap(), s);
    }

    /// FastScore, kept through staffing moves, equals the full score (the model follows an emptied mine).
    #[test]
    fn fast_score_follows_the_staffing() {
        use crate::search::Scorer;
        let (gd, town) = setup();
        let ctx = make_ctx(gd, town.clone(), &CtxOpts::default());
        let l = town_from_save(&town, &[]);
        let tiles = owned_tiles(&town, &[]);
        let sm = StaffMoves::new(&ctx, &l).unwrap();
        let base = full_launch(&town, &ctx.launch);
        let mut fs = crate::fastscore::FastScore::new(&ctx, &l, &tiles, &l, base.clone());
        let all = sm.neighbours(&base);
        let mut seen = std::collections::BTreeSet::new();
        for ln in all.iter().step_by(7).chain(all.iter().filter(|n| n.staff.iter().flatten().any(|(_, c)| c.is_none())).take(2)).chain([&base]) {
            fs.set_launch(ln);
            let a = fs.total(&l, None);
            let b = total_score(&ctx, &l, &tiles, &l, ln).0;
            assert!((a - b).abs() < 1e-6 * b.abs().max(1.0), "{a} != {b} at {:?}", ln.staff);
            seen.insert(format!("{b:.3}"));
        }
        assert!(seen.len() > 3, "the staffing changes the score");
    }
}

/// What `restaff` found: the launch with the better staffing and order (or the one it started from), its score, the
/// score it started from, the rounds and candidates it took and its time.
#[derive(Clone, Debug)]
pub struct Restaff {
    pub launch: Launch,
    pub check: f64,
    pub from: f64,
    pub rounds: usize,
    pub evals: usize,
    pub seconds: f64,
}

/// layout.py's restaff (RESTAFF_SECONDS, at most): the climb's time limit.
pub const RESTAFF_SECONDS: f64 = 15.0;
/// ... and at least, past the pick's deadline.
pub const RESTAFF_MIN: f64 = 10.0;
/// ... and at least, past a website search's wall time (the page's watchdog allows 5 s at the least: local.ts overdueMs).
pub const RESTAFF_WALL_MIN: f64 = 1.0;
/// layout.py RETUNE_WAIT_MAX: the limit with a fixed number of moves (--iters), where no deadline should count.
pub const RESTAFF_NO_DEADLINE: f64 = 600.0;

/// The final pick's staffing and order climb (layout.py restaff, `bxp anneal`'s `restaff`, the website's search at its
/// end: this one function for all of them). The layout `start` stays; who works the Gold Mines (when `staffing`) and the
/// worker order are climbed on the search's own score (`eval`: the same total_score its moves are judged by, one exact
/// run at the planned aim for the helper, the aim spread by hand; NaN for a candidate past the time limit), best single
/// change each round, staffing first, then two launching workers swapped, inside `seconds` from `t0_ms`
/// (search::now_ms). `launch` is a full launch (sim::full_launch).
pub fn restaff(
    ctx: &ScoreCtx,
    start: &[Bld],
    launch: &Launch,
    staffing: bool,
    t0_ms: f64,
    seconds: f64,
    eval: &mut dyn FnMut(&[Launch]) -> Vec<f64>,
) -> Restaff {
    use crate::sim::{stage_crew, stage_mask};
    let elapsed = || (crate::search::now_ms() - t0_ms) / 1000.0;
    let mut evals = 0usize;
    let mut eval = |cands: &[Launch]| -> Vec<f64> {
        evals += cands.len();
        eval(cands)
    };
    let sm = StaffMoves::new(ctx, start); // None: no built mine, the order alone
    let bm = stage_mask(start, false);
    let best_of = |cands: &[Launch], v: &[f64], cv: f64| -> Option<(Launch, f64)> {
        let mut b: Option<(usize, f64)> = None;
        for (i, &x) in v.iter().enumerate() {
            if x > cv + 1e-9 && b.is_none_or(|(_, y)| x > y) {
                b = Some((i, x));
            }
        }
        b.map(|(i, x)| (cands[i].clone(), x))
    };
    let from = eval(std::slice::from_ref(launch))[0];
    let (mut cur, mut cv, mut rounds) = (launch.clone(), from, 0);
    while elapsed() < seconds && cv.is_finite() {
        rounds += 1;
        let cands = sm.as_ref().filter(|_| staffing).map(|s| s.neighbours(&cur)).unwrap_or_default();
        let v = eval(&cands);
        if let Some((l, x)) = best_of(&cands, &v, cv) {
            (cur, cv) = (l, x);
            continue;
        }
        // the order: swap two of the workers who launch
        let crew: Vec<String> = stage_crew(ctx, start, &bm, &cur).into_iter().map(|w| w.ch).collect();
        let order = cur.order.clone().unwrap_or_default();
        let at: Vec<usize> = crew.iter().filter_map(|c| order.iter().position(|o| o == c)).collect();
        let mut cands = Vec::new();
        for i in 0..at.len() {
            for j in i + 1..at.len() {
                let mut o = order.clone();
                o.swap(at[i], at[j]);
                cands.push(Launch { order: Some(o), ..cur.clone() });
            }
        }
        let v = eval(&cands);
        match best_of(&cands, &v, cv) {
            Some((l, x)) => (cur, cv) = (l, x),
            None => break,
        }
    }
    Restaff { launch: cur, check: cv, from, rounds, evals, seconds: elapsed() }
}

/// `restaff` on one thread with `ctx` as its judge (the website's search, one search per core).
pub fn restaff_serial(ctx: &ScoreCtx, start: &[Bld], tiles: &crate::geometry::Tiles, base: &[Bld], launch: &Launch, staffing: bool, seconds: f64) -> Restaff {
    restaff_serial_kept(ctx, start, tiles, base, launch, staffing, seconds, &|_| true)
}

/// restaff_serial that only climbs to launches `keep` allows (the WEDGE LOCK, layout::wedge_holds: a staffing or an order
/// after which the first worker no longer reaches top speed in the wedge is no candidate; a change of either changes who
/// flies and when).
#[allow(clippy::too_many_arguments)]
pub fn restaff_serial_kept(
    ctx: &ScoreCtx,
    start: &[Bld],
    tiles: &crate::geometry::Tiles,
    base: &[Bld],
    launch: &Launch,
    staffing: bool,
    seconds: f64,
    keep: &dyn Fn(&Launch) -> bool,
) -> Restaff {
    let t0 = crate::search::now_ms();
    let mut first = true;
    // the best score the climb can stand on so far: its start's, then each kept candidate's. `keep` (a flight) is asked
    // only of a candidate that scores above it: one that does not can never be the climb's next step.
    let mut floor = f64::NEG_INFINITY;
    let mut eval = |cands: &[Launch]| -> Vec<f64> {
        // (the first call is the launch the climb starts from: scored as it is)
        let own = std::mem::replace(&mut first, false);
        cands
            .iter()
            .map(|ln| {
                if (crate::search::now_ms() - t0) / 1000.0 > seconds {
                    return f64::NAN;
                }
                let s = crate::score::total_score(ctx, start, tiles, base, ln).0;
                if own {
                    floor = s;
                } else if s > floor {
                    if !keep(ln) {
                        return f64::NEG_INFINITY;
                    }
                    floor = s;
                }
                s
            })
            .collect()
    };
    restaff(ctx, start, launch, staffing, t0, seconds, &mut eval)
}
