//! Gatherer's Hut (kIdleLauncher) inside the score: tools/gatherer_hut.py's layout.relations layer (hut_runs,
//! drained_params, hut_proxy, mine_gold_h, hut_income, merge_huts, wrap_harvest's callback, best_aim), line for line.
//!
//! Every 10 / 9 / 8 minutes (level 1-3) a staffed hut sends its character out from the hut along a preset direction;
//! the worker bounces like a harvest worker and comes home after 10 / 15 / 20 s or when it bounces on its own hut
//! (harvest.rs: Pack.mini, Pack.own). Its character stays home from the main harvest. In hand aim the hut's runs are
//! spread by the hut's aim mode (human +-6 degrees, scripted +-0.3); in helper aim (one-run scoring) the helper writes
//! the direction and the game launches exactly along it, so it is one exact run (HutPlan). The tiles' stock is sampled
//! from the economy model (its median in one-run scoring); two
//! passes, the second with every tile the hut drains holding only what regrows between its visits. Its income joins
//! the main harvest's result per harvest (per hour / harvests per hour), and the main harvest sees the tiles it drains
//! drained. The search holds each hut's direction while it moves buildings and chooses it on its pick (choose_dirs,
//! layout::search: by the pick's own score, never lower than the direction it held); staffing a hut nobody works and the
//! hand-aim re-aim are assign_huts and retune_aims (layout.py's request `huts`).
//!
//! One divergence: while the save's own values are being derived (score::values), a hut with no direction (no
//! hut_aim, no LauncherAimDir) cannot be aimed by value, so it is left out of that harvest (Python recurses there).
use crate::bits::bit;
use crate::economy::{StockParam, Values};
use crate::fdlibm::{atan2, cos, degrees, radians, sin};
use crate::gamedata::GameData;
use crate::geometry::{centre, Bld};
use crate::harvest::{aim_launches, hu_bonus, pack, run_with, AimMode, RunScratch, AimSpec, Dist, Effect, Ensemble, Field, Pack, StockDraws, Worker, PICKUP};
use crate::py::py_sum;
use crate::score::ScoreCtx;
use crate::town::{js_str, truthy, Town};
use indexmap::IndexMap;

pub const HUT: &str = "kIdleLauncher";
pub const AIM_MIN: f64 = 20.0;
pub const AIM_MAX: f64 = 160.0;
/// hut runs per direction while screening (best_aim) and per pass in the proxy (relations)
pub const SCREEN_RUNS: usize = 6;
pub const PROXY_RUNS: usize = 12;

/// HUT_AIM: the spread of the hut's direction in its aim mode.
pub fn hut_spec(mode: AimMode) -> AimSpec {
    AimSpec { deg: if mode == AimMode::Scripted { 0.3 } else { 6.0 }, x: 0.0, dist: Dist::Uniform }
}

/// How a hut's runs are scored: the spread of its direction, and runs per direction while screening (best_aim) and per
/// proxy pass.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct HutPlan {
    pub spec: AimSpec,
    pub screen: usize,
    pub proxy: usize,
}

impl HutPlan {
    /// One run exactly along the direction (notes/gatherer-hut.md "Exact launch").
    pub const EXACT: HutPlan = HutPlan { spec: AimSpec { deg: 0.0, x: 0.0, dist: Dist::Uniform }, screen: 1, proxy: 1 };

    pub fn of_mode(mode: AimMode) -> HutPlan {
        HutPlan { spec: hut_spec(mode), screen: SCREEN_RUNS, proxy: PROXY_RUNS }
    }

    /// The score's plan. Helper aim (ScoreCtx::det: one-run scoring) is one exact run: the helper writes the hut's
    /// LauncherAimDir, and the game launches the worker exactly along it (BaseMgr.LaunchIdleLauncher 0x180487B10 passes
    /// the BuildingInst's +0x4C/+0x50 straight to CreateWorker 0x180485C00 -> BallObj.InitWorker; no random call on the
    /// way). Hand aim keeps the hut's aim mode's spread (hut_aim_mode, default human: set by eye in launcher mode).
    pub fn of(ctx: &ScoreCtx) -> HutPlan {
        if ctx.det() {
            HutPlan::EXACT
        } else {
            HutPlan::of_mode(ctx.hut_mode)
        }
    }
}

pub fn aim_vec(deg: f64) -> [f64; 2] {
    let a = radians(deg);
    [cos(a), sin(a)]
}

/// harvest_sim.hut_timing: (seconds between runs, seconds a run lasts) at stored level lvl.
pub fn hut_timing(gd: &GameData, lvl: i64) -> (f64, f64) {
    let d = gd.def(HUT);
    let t = match &d.raw.task_secs {
        Some(crate::gamedata::NumOrList::List(l)) if !l.is_empty() => l[(lvl.max(0) as usize).min(l.len() - 1)],
        Some(crate::gamedata::NumOrList::Num(x)) => *x,
        _ => 600.0,
    };
    // native GetHarvestLength: 10, 15, 20, ... (gamedata's levels give the first three)
    let len = d
        .raw
        .levels
        .get(lvl.max(0) as usize)
        .and_then(|l| l.params.get("harvest_length"))
        .and_then(|s| s.parse::<f64>().ok())
        .unwrap_or(10.0 + 5.0 * lvl.clamp(0, 9) as f64); // GetHarvestLength's 10 entries, clamped as harvest_sim._at
    (t.trunc(), len)
}

/// harvest_sim.worker_of: one character's crew entry for a hut's run (no Time Keeper clock: the hut's length rules).
pub fn worker_of(town: &Town, ch: &str) -> Worker {
    let up = town.chars.iter().find(|c| c.ty == ch).map(|c| c.harvest_upgrades.clone()).unwrap_or_default();
    let g = |k: &str| up.get(k).copied().unwrap_or(0.0);
    Worker {
        ch: ch.to_string(),
        speed_mult: 1.0 + hu_bonus("kHarvestSpeed", g("kHarvestSpeed")) / 100.0,
        pickup: PICKUP + 0.5 * g("kWheatRange"),
        upg: up.clone(),
        clock_bonus: 0.0,
    }
}

/// saved_aim: the direction the save records for hut bid (degrees), None when it has none ((0, 0)).
pub fn saved_aim(town: &Town, bid: i64) -> Option<f64> {
    let sb = town.buildings.iter().find(|b| b.id == bid)?;
    let v = sb.launcher_aim?;
    if v[0].abs() > 1e-9 || v[1].abs() > 1e-9 {
        Some(degrees(atan2(v[1], v[0])))
    } else {
        None
    }
}

/// staff_of: the character working hut bid (ctx staff, else the save's).
pub fn staff_of(ctx: &ScoreCtx, bid: i64) -> Option<String> {
    if let Some(c) = ctx.staff.borrow().get(&bid) {
        return Some(c.clone());
    }
    let sb = ctx.town.buildings.iter().find(|b| b.id == bid)?;
    if truthy(&sb.worker_char) {
        Some(js_str(&sb.worker_char))
    } else {
        None
    }
}

/// huts_in: [(index, char, aim degrees or None)] for every built, staffed hut in the stage.
pub fn huts_in(ctx: &ScoreCtx, l: &[Bld], bmask: &[u32]) -> Vec<(usize, String, Option<f64>)> {
    let mut out = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if b.ty != HUT || !bit(bmask, i) || b.state == "kScaffold" {
            continue;
        }
        let Some(ch) = staff_of(ctx, b.id) else { continue };
        let a = ctx.hut_aim.get(&b.id).copied().or_else(|| saved_aim(&ctx.town, b.id));
        out.push((i, ch, a));
    }
    out
}

/// layout.py's CONF opts hut_aim {building id: degrees} and hut_aim_mode (human / scripted) into the context.
pub fn set_opts(ctx: &mut ScoreCtx, o: &serde_json::Value) {
    if let Some(m) = o.get("hut_aim").and_then(|x| x.as_object()) {
        ctx.hut_aim = m.iter().filter_map(|(k, v)| Some((k.parse::<i64>().ok()?, v.as_f64()?))).collect();
    }
    if let Some(m) = o.get("hut_aim_mode").and_then(|x| x.as_str()).and_then(AimMode::parse) {
        ctx.hut_mode = m;
    }
}

/// A layout's staffed huts change the harvest (FastScore then scores through harvest_fn, not the run cache).
pub fn has_hut(l: &[Bld]) -> bool {
    l.iter().any(|b| b.ty == HUT)
}

/// limits_b0: the bounce counts a hut's runs start from: the Haunted House's and the Monastery's limits (the main
/// harvest used their first bounces).
pub fn limits_b0(field: &Field) -> Vec<i32> {
    field
        .effect
        .iter()
        .map(|e| match e {
            Some(Effect::Haunt { limit, .. }) | Some(Effect::Monk { limit, .. }) => limit.trunc() as i32,
            _ => 0,
        })
        .collect()
}

/// harvest_sim.mini_pack: a Pack for the hut at layout index hi with `w`: launched from the hut's centre, clock = its
/// run length, ended by a bounce on the hut itself.
pub fn mini_pack(gd: &GameData, field: &Field, l: &[Bld], hi: usize, w: &Worker, speed_mult: f64, b0: &[i32]) -> Pack {
    let mut p = pack(field, std::slice::from_ref(w), None, 0.0, speed_mult);
    p.clock0 = hut_timing(gd, l[hi].lvl).1;
    p.bp_cut = f64::INFINITY; // a hut's run is not the harvest: early build points (ScoreCtx.bp_until) leave it alone
    p.ly = centre(gd, &l[hi]).1;
    p.own = hi as i32;
    p.mini = true;
    p.b0 = b0.to_vec();
    p
}

/// mini_pack from `base`, a pack of the same layout and stage with any crew (the run cache's PackBuilder pack: no new
/// Field per try): the same Pack as mini_pack(field of that layout) field by field, as pack() takes its crew part last
/// (harvest::set_crew) and every other part from the field alone.
pub fn mini_pack_from(gd: &GameData, base: &Pack, l: &[Bld], hi: usize, w: &Worker, speed_mult: f64, b0: &[i32]) -> Pack {
    let mut p = base.clone();
    crate::harvest::set_crew(&mut p, std::slice::from_ref(w), speed_mult);
    p.tick = None;
    p.clock0 = hut_timing(gd, l[hi].lvl).1;
    p.bp_cut = f64::INFINITY;
    p.ly = centre(gd, &l[hi]).1;
    p.own = hi as i32;
    p.mini = true;
    p.b0 = b0.to_vec();
    p
}

/// Per-run means of a hut's runs (hut_runs).
#[derive(Clone, Debug, Default)]
pub struct HutRuns {
    pub took: Vec<f64>,
    pub bounces: Vec<f64>,
    pub bp_by: Vec<f64>,
    pub hit_share: Vec<f64>,
    pub gold: f64,
    pub t_end: f64,
    pub home: f64,
}

/// hut_runs: `runs` hut runs aimed at deg (spread by `spec`), the stock sampled from `sp` (StockDraws(seed); each tile at
/// its median in one-run scoring, field.expected).
#[allow(clippy::too_many_arguments)]
pub fn hut_runs(gd: &GameData, field: &Field, l: &[Bld], hi: usize, w: &Worker, deg: f64, sp: &[StockParam], runs: usize, spec: AimSpec, speed_mult: f64, b0: &[i32], seed: i64) -> HutRuns {
    let p = mini_pack(gd, field, l, hi, w, speed_mult, b0);
    hut_runs_p(gd, field, l, hi, &p, deg, sp, runs, spec, seed, &mut RunScratch::default())
}

/// hut_runs on the hut's mini pack made once (mini_pack: the same for every direction and pass), its runs on one
/// scratch (as an ensemble's): the same result.
#[allow(clippy::too_many_arguments)]
pub fn hut_runs_p(gd: &GameData, field: &Field, l: &[Bld], hi: usize, p: &Pack, deg: f64, sp: &[StockParam], runs: usize, spec: AimSpec, seed: i64, sc: &mut RunScratch) -> HutRuns {
    let base = p.held.clone();
    let mut draws = StockDraws::new(seed);
    draws.median = field.expected;
    let cx = centre(gd, &l[hi]).0;
    let n = field.n;
    let (mut took, mut bnc, mut bpb, mut hit) = (vec![0.0; n], vec![0.0; n], vec![0.0; n], vec![0.0; n]);
    let (mut gold, mut t_end, mut home) = (0.0, 0.0, 0.0);
    let dirs = if spec.deg == 0.0 { vec![(0.0, aim_vec(deg)); runs] } else { aim_launches((0.0, aim_vec(deg)), runs, spec, seed, true) };
    for (k, &(_, [ax, ay])) in dirs.iter().enumerate() {
        let held = if sp.is_empty() { base.clone() } else { draws.held(sp, k, &base) };
        let r = run_with(p, cx, ax, ay, (seed * 1000 + k as i64) as u64, false, Some(&held), sc);
        for i in 0..n {
            took[i] += r.took[i] as f64;
            bnc[i] += (r.bounces[i] - p.b0[i]) as f64;
            bpb[i] += r.bp[i] as f64;
            if r.took[i] != 0 {
                hit[i] += 1.0;
            }
        }
        gold += r.gold as f64;
        let e = r.ends[0];
        t_end += e.abs();
        if e < 0.0 {
            home += 1.0;
        }
    }
    let m = dirs.len() as f64;
    let d = |v: Vec<f64>| v.into_iter().map(|x| x / m).collect::<Vec<f64>>();
    HutRuns { took: d(took), bounces: d(bnc), bp_by: d(bpb), hit_share: d(hit), gold: gold / m, t_end: t_end / m, home: home / m }
}

/// drained_params: the stock params as the hut leaves them.
pub fn drained_params(sp: &[StockParam], r: &HutRuns, rph: f64) -> Vec<StockParam> {
    sp.iter()
        .map(|&(i, cap, g, f)| {
            let p = r.hit_share[i];
            if p == 0.0 {
                (i, cap, g, f)
            } else if f > 0.0 {
                (i, cap, g, f + p * rph)
            } else if r.took[i] * rph >= g {
                (i, cap, g, p * rph)
            } else {
                (i, cap, g, f)
            }
        })
        .collect()
}

/// mine_gold_h: gold per hour from the hut's Gold Mine bounces (each mine pays its first `limit` bounces after a
/// main harvest, which used main_bounces of them).
pub fn mine_gold_h(field: &Field, bounces: &[f64], rph: f64, hph: f64, main_bounces: Option<&[f64]>) -> f64 {
    let mut g = 0.0;
    for (i, e) in field.effect.iter().enumerate() {
        if let Some(Effect::Mine { bonus, limit, gdig, .. }) = e {
            let left = (limit - main_bounces.map(|m| m[i]).unwrap_or(0.0)).max(0.0);
            let a = bounces[i] * rph;
            let b = left * hph;
            g += (if a < b { a } else { b }) * ((1.0 + bonus.trunc()) / 2.0 + gdig);
        }
    }
    g
}

/// hut_proxy: the hut's steady state: runs per hour, the second pass and the stock params the main harvest then sees.
pub struct Proxy {
    pub rph: f64,
    pub pass2: HutRuns,
    pub sp: Vec<StockParam>,
}

#[allow(clippy::too_many_arguments)]
pub fn hut_proxy(gd: &GameData, field: &Field, l: &[Bld], hi: usize, w: &Worker, deg: f64, sp: &[StockParam], plan: HutPlan, speed_mult: f64) -> Proxy {
    let p = mini_pack(gd, field, l, hi, w, speed_mult, &limits_b0(field));
    hut_proxy_p(gd, field, l, hi, &p, deg, sp, plan)
}

/// hut_proxy on the hut's mini pack `p` (mini_pack or mini_pack_from): the same result.
#[allow(clippy::too_many_arguments)]
pub fn hut_proxy_p(gd: &GameData, field: &Field, l: &[Bld], hi: usize, p: &Pack, deg: f64, sp: &[StockParam], plan: HutPlan) -> Proxy {
    let rph = 3600.0 / hut_timing(gd, l[hi].lvl).0;
    let mut sc = RunScratch::default();
    let r1 = hut_runs_p(gd, field, l, hi, p, deg, sp, plan.proxy, plan.spec, 0, &mut sc);
    let sp2 = drained_params(sp, &r1, rph);
    let r2 = hut_runs_p(gd, field, l, hi, p, deg, &sp2, plan.proxy, plan.spec, 1, &mut sc);
    Proxy { rph, pass2: r2, sp: sp2 }
}

/// hut_income: per hour from a proxy: collected {res}, took, bounces, bp_by, bp, gold.
pub struct Income {
    pub collected: IndexMap<String, f64>,
    pub took: Vec<f64>,
    pub bounces: Vec<f64>,
    pub bp_by: Vec<f64>,
    pub bp: f64,
    pub gold: f64,
}

pub fn hut_income(field: &Field, px: &Proxy, hph: f64, main_bounces: Option<&[f64]>) -> Income {
    let (r, rph) = (&px.pass2, px.rph);
    let mut coll: IndexMap<String, f64> = IndexMap::new();
    for i in 0..field.n {
        if r.took[i] != 0.0 {
            if let Some(res) = &field.res[i] {
                *coll.entry(res.clone()).or_insert(0.0) += r.took[i] * rph;
            }
        }
    }
    Income {
        collected: coll,
        took: r.took.iter().map(|v| v * rph).collect(),
        bounces: r.bounces.iter().map(|v| v * rph).collect(),
        bp_by: r.bp_by.iter().map(|v| v * rph).collect(),
        bp: py_sum(&r.bp_by) * rph,
        gold: mine_gold_h(field, &r.bounces, rph, hph, main_bounces),
    }
}

/// collected_extra: {res: units per hour} the hut takes from tiles no idle harvester drains.
fn collected_extra(field: &Field, took_h: &[f64], sp: &[StockParam]) -> IndexMap<String, f64> {
    let mut out: IndexMap<String, f64> = IndexMap::new();
    for (i, &u) in took_h.iter().enumerate() {
        if u == 0.0 {
            continue;
        }
        let Some(res) = &field.res[i] else { continue };
        if sp.iter().any(|p| p.0 == i && p.3 != 0.0) {
            continue;
        }
        *out.entry(res.clone()).or_insert(0.0) += u;
    }
    out
}

/// hut_value over screen_value's income: gold equivalents per hour.
fn screen_value(v: &Values, field: &Field, r: &HutRuns, rph: f64, sp: &[StockParam], hph: f64) -> f64 {
    let took_h: Vec<f64> = r.took.iter().map(|x| x * rph).collect();
    let bp = py_sum(&r.bp_by) * rph;
    let gold = mine_gold_h(field, &r.bounces, rph, hph, None);
    let base = v.get("kGold").copied().unwrap_or(1.0) * gold + v.get("bp").copied().unwrap_or(0.0) * bp;
    let ex: Vec<f64> = collected_extra(field, &took_h, sp).iter().map(|(res, u)| v.get(res).copied().unwrap_or(0.0) * u).collect();
    base + py_sum(&ex)
}

/// aim_grid: lo..hi in `step` degree steps.
pub fn aim_grid(step: f64, lo: f64, hi: f64) -> Vec<f64> {
    let k = ((hi - lo) / step).round() as i64;
    (0..=k).map(|j| lo + j as f64 * (hi - lo) / k as f64).collect()
}

/// best_aim: (degrees, value/h) of the best direction for the hut at hi: the 2-degree grid, then +-1.5 in 0.5 steps
/// around the best, on the hut's own two-pass value (HutPlan: SCREEN_RUNS runs each in the hut's aim mode, one exact
/// run in helper aim). Cached.
#[allow(clippy::too_many_arguments)]
pub fn best_aim(ctx: &ScoreCtx, field: &Field, l: &[Bld], hi: usize, w: &Worker, sp: &[StockParam], speed_mult: f64, v: &Values) -> (f64, f64) {
    let gd = &*ctx.gd;
    let hph = crate::economy::opts_with(&ctx.opts).harvests_per_hour;
    let mut key: Vec<u8> = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if field.kind[i].is_some() {
            key.extend_from_slice(&b.id.to_le_bytes());
            key.extend_from_slice(b.ty.as_bytes());
            for x in [b.x, b.y, b.rot, b.lvl] {
                key.extend_from_slice(&x.to_le_bytes());
            }
            key.extend_from_slice(b.state.as_bytes());
        }
    }
    key.extend_from_slice(&(hi as u64).to_le_bytes());
    key.extend_from_slice(w.ch.as_bytes());
    for p in sp {
        key.extend_from_slice(&(p.0 as u64).to_le_bytes());
        for x in [p.1, p.2, p.3] {
            key.extend_from_slice(&x.to_bits().to_le_bytes());
        }
    }
    let plan = HutPlan::of(ctx);
    for x in [speed_mult, hph, ctx.hut_mode as u8 as f64, plan.screen as f64, plan.spec.deg] {
        key.extend_from_slice(&x.to_bits().to_le_bytes());
    }
    for (k, x) in v {
        key.extend_from_slice(k.as_bytes());
        key.extend_from_slice(&x.to_bits().to_le_bytes());
    }
    if let Some(r) = ctx.hut_aim_cache.borrow().get(&key) {
        return *r;
    }
    // every scoring context of the process shares the answers (Buy next scores one town in many contexts: each spot,
    // its re-evaluation, every launch of its re-tune, its check), keyed by everything the hut's runs read
    // (the game data only as the hut's runs read it: its timing and its centre, the same in every Web Worker)
    let shared = shared_key(&key, field, l, w, &(hut_timing(gd, l[hi].lvl), centre(gd, &l[hi])));
    if let Some(r) = shared_get(shared) {
        ctx.hut_aim_cache.borrow_mut().insert(key, r);
        return r;
    }
    let rph = 3600.0 / hut_timing(gd, l[hi].lvl).0;
    let b0 = limits_b0(field);
    let p = mini_pack(gd, field, l, hi, w, speed_mult, &b0);
    let val = |d: f64, sc: &mut RunScratch| dir_value(gd, field, l, hi, &p, d, sp, plan, rph, v, hph, sc);
    // each direction's value alone (on rayon's threads when there are: the same values), folded in grid order below
    let vals = |ds: &[f64]| dir_values(ds, &val);
    // max over (value, degrees) tuples: a tie goes to the larger direction, as Python's max
    let (mut best_v, mut best_d) = (f64::NEG_INFINITY, f64::NAN);
    let grid = aim_grid(2.0, AIM_MIN, AIM_MAX);
    for (&d, x) in grid.iter().zip(vals(&grid)) {
        if best_d.is_nan() || x > best_v || (x == best_v && d > best_d) {
            best_v = x;
            best_d = d;
        }
    }
    // Python's `(best_d + o for o in ...)` is a generator: each offset is taken from the best so far (the offsets
    // around the grid's best are valued at once; a point the walk moves to after a better one is valued then)
    const OFFS: [f64; 6] = [-1.5, -1.0, -0.5, 0.5, 1.0, 1.5];
    let d0 = best_d;
    let first: Vec<f64> = if threads() { OFFS.iter().map(|o| d0 + o).filter(|d| (AIM_MIN..=AIM_MAX).contains(d)).collect() } else { Vec::new() };
    let fv = vals(&first);
    let mut sc = RunScratch::default();
    for o in OFFS {
        let d = best_d + o;
        if (AIM_MIN..=AIM_MAX).contains(&d) {
            let x = match first.iter().position(|f| f.to_bits() == d.to_bits()) {
                Some(i) => fv[i],
                None => val(d, &mut sc),
            };
            if x > best_v {
                best_v = x;
                best_d = d;
            }
        }
    }
    let mut c = ctx.hut_aim_cache.borrow_mut();
    if c.len() > 5000 {
        c.clear();
    }
    c.insert(key, (best_d, best_v));
    shared_put(shared, (best_d, best_v));
    (best_d, best_v)
}

/// One direction's value for the hut at hi on its mini pack `p`: gold equivalents an hour from its own runs (best_aim's
/// screen). Both passes: a first pass alone sees full tiles at every run and overrates a direction that empties them.
#[allow(clippy::too_many_arguments)]
fn dir_value(gd: &GameData, field: &Field, l: &[Bld], hi: usize, p: &Pack, d: f64, sp: &[StockParam], plan: HutPlan, rph: f64, v: &Values, hph: f64, sc: &mut RunScratch) -> f64 {
    let r1 = hut_runs_p(gd, field, l, hi, p, d, sp, plan.screen, plan.spec, 0, sc);
    let r2 = hut_runs_p(gd, field, l, hi, p, d, &drained_params(sp, &r1, rph), plan.screen, plan.spec, 1, sc);
    screen_value(v, field, &r2, rph, sp, hph)
}

/// `val` of every direction in `ds`, each alone (on rayon's threads when there are: the same values), in `ds` order.
fn dir_values(ds: &[f64], val: &(impl Fn(f64, &mut RunScratch) -> f64 + Sync)) -> Vec<f64> {
    #[cfg(feature = "parallel")]
    {
        use rayon::prelude::*;
        if ds.len() > 1 && threads() {
            return ds.par_iter().map_init(RunScratch::default, |sc, &d| val(d, sc)).collect();
        }
    }
    let mut sc = RunScratch::default();
    ds.iter().map(|&d| val(d, &mut sc)).collect()
}

/// Whether rayon has several threads here (best_aim values its directions on them).
fn threads() -> bool {
    #[cfg(feature = "parallel")]
    {
        rayon::current_num_threads() > 1
    }
    #[cfg(not(feature = "parallel"))]
    {
        false
    }
}

/// best_aim's answers across scoring contexts (and threads): a 128-bit hash of its inputs (the context's own key, the
/// whole field, the layout, the worker and the game data) to (degrees, value/h). best_aim is a pure function of these.
static SHARED_AIM: std::sync::OnceLock<std::sync::Mutex<rustc_hash::FxHashMap<u128, (f64, f64)>>> = std::sync::OnceLock::new();
const SHARED_AIM_MAX: usize = 50_000;

fn shared_key(key: &[u8], field: &Field, l: &[Bld], w: &Worker, gd: &((f64, f64), (f64, f64))) -> u128 {
    use std::hash::{Hash, Hasher};
    let text = format!("{:?}|{:?}|{:?}|{:?}", field, l, w, gd);
    let h = |salt: u8| {
        let mut s = std::collections::hash_map::DefaultHasher::new();
        salt.hash(&mut s);
        key.hash(&mut s);
        text.hash(&mut s);
        s.finish()
    };
    ((h(1) as u128) << 64) | h(2) as u128
}

fn shared_get(k: u128) -> Option<(f64, f64)> {
    SHARED_AIM.get_or_init(Default::default).lock().ok()?.get(&k).copied()
}

/// A hut direction best_aim found, as it travels between the site's Web Workers (the key in hex: JSON numbers stop at
/// 2^53 in JavaScript).
pub type AimEntry = (String, f64, f64);

thread_local! {
    /// The entries best_aim adds on this thread while recording (aims_recorded).
    static RECORD: std::cell::RefCell<Option<Vec<AimEntry>>> = const { std::cell::RefCell::new(None) };
}

/// f, with the hut directions best_aim worked out on this thread meanwhile (to hand to other workers: aims_preload).
pub fn aims_recorded<T>(f: impl FnOnce() -> T) -> (T, Vec<AimEntry>) {
    let saved = RECORD.with(|r| r.borrow_mut().replace(Vec::new()));
    let out = f();
    let got = RECORD.with(|r| std::mem::replace(&mut *r.borrow_mut(), saved)).unwrap_or_default();
    (out, got)
}

/// Hut directions another worker worked out (aims_recorded), into this process's shared answers.
pub fn aims_preload(es: &[AimEntry]) {
    if es.is_empty() {
        return;
    }
    if let Ok(mut m) = SHARED_AIM.get_or_init(Default::default).lock() {
        for (k, d, v) in es {
            if let Ok(k) = u128::from_str_radix(k, 16) {
                m.insert(k, (*d, *v));
            }
        }
    }
}

fn shared_put(k: u128, v: (f64, f64)) {
    RECORD.with(|r| {
        if let Some(rec) = r.borrow_mut().as_mut() {
            rec.push((format!("{:x}", k), v.0, v.1));
        }
    });
    if let Ok(mut m) = SHARED_AIM.get_or_init(Default::default).lock() {
        if m.len() >= SHARED_AIM_MAX {
            m.clear();
        }
        m.insert(k, v);
    }
}

/// The huts' part of harvest_fn's callback (wrap_harvest): each staffed hut's proxy, in layout order, each seeing the
/// stock the ones before it leave. Returns the proxies and the stock params the main harvest then sees.
#[allow(clippy::type_complexity)]
pub fn proxies(ctx: &ScoreCtx, field: &Field, l: &[Bld], bmask: &[u32], sp: &[StockParam], speed_mult: f64) -> (Vec<(usize, Proxy)>, Vec<StockParam>) {
    let gd = &*ctx.gd;
    let mut cur = sp.to_vec();
    let mut out = Vec::new();
    let plan = HutPlan::of(ctx);
    for (hi, ch, deg) in huts_in(ctx, l, bmask) {
        let w = worker_of(&ctx.town, &ch);
        let deg = match deg {
            Some(d) => d,
            None => {
                // best_aim needs the save's values; while those are being derived the hut has no direction yet
                let vc = ctx.values_cache.borrow().clone();
                match vc {
                    Some(v) => best_aim(ctx, field, l, hi, &w, &cur, speed_mult, &v.0).0,
                    None => continue,
                }
            }
        };
        let px = hut_proxy(gd, field, l, hi, &w, deg, &cur, plan, speed_mult);
        cur = px.sp.clone();
        out.push((hi, px));
    }
    (out, cur)
}

/// proxies for the run cache (reuse.rs): each hut's mini pack from `base`, the stage's pack of this layout
/// (mini_pack_from), and `field` read only for what does not move with the buildings (n, res, effects' limits,
/// expected). None when a hut has no direction while the save's values are known: best_aim then needs the layout's own
/// Field (the caller scores that harvest through harvest_fn).
#[allow(clippy::type_complexity)]
pub fn proxies_on(ctx: &ScoreCtx, field: &Field, base: &Pack, l: &[Bld], bmask: &[u32], sp: &[StockParam], speed_mult: f64) -> Option<(Vec<(usize, Proxy)>, Vec<StockParam>)> {
    let gd = &*ctx.gd;
    let mut cur = sp.to_vec();
    let mut out = Vec::new();
    let plan = HutPlan::of(ctx);
    let b0 = limits_b0(field);
    for (hi, ch, deg) in huts_in(ctx, l, bmask) {
        let deg = match deg {
            Some(d) => d,
            None if ctx.values_cache.borrow().is_some() => return None,
            None => continue,
        };
        let w = worker_of(&ctx.town, &ch);
        let p = mini_pack_from(gd, base, l, hi, &w, speed_mult, &b0);
        let px = hut_proxy_p(gd, field, l, hi, &p, deg, &cur, plan);
        cur = px.sp.clone();
        out.push((hi, px));
    }
    Some((out, cur))
}

/// merge_huts: the main harvest's result with each hut's income added per harvest (a Gold Mine's budget shared: the
/// main harvest's bounces first, then each hut in turn). A build site takes at most the points it still needs
/// (Field.bp_need) from the main harvest and the huts together (reach, 7 Dec: the hut's proxy runs each start from the
/// site's whole need, so at 6 runs an hour his hut added ~5,000 points a harvest to six statues the harvest had already
/// finished, 10,292 against the 5,700 they need, and build points were 40 % of the search's score).
pub fn merge_huts(field: &Field, main: &Ensemble, huts: &[(usize, Proxy)], hph: f64) -> Ensemble {
    let mut r = main.clone();
    let n = field.n;
    if r.bp_harvest.is_none() {
        r.bp_harvest = Some(main.bp_by.clone());
    }
    if r.bounces.len() < n {
        r.bounces = vec![0.0; n];
    }
    if r.took.len() < n {
        r.took = vec![0.0; n];
    }
    if r.bp_by.len() < n {
        r.bp_by = vec![0.0; n];
    }
    for (_, px) in huts {
        let inc = hut_income(field, px, hph, Some(&r.bounces));
        for i in 0..n {
            r.took[i] += inc.took[i] / hph;
            r.bounces[i] += inc.bounces[i] / hph;
            r.bp_by[i] += inc.bp_by[i] / hph;
        }
        for (res, u) in &inc.collected {
            *r.collected.entry(res.clone()).or_insert(0.0) += u / hph;
        }
        r.gold += inc.gold / hph;
    }
    let mut bp = 0.0;
    for i in 0..n {
        let need = field.bp_need.get(i).copied().unwrap_or(0.0).max(0.0);
        if r.bp_by[i] > need {
            r.bp_by[i] = need;
        }
        bp += r.bp_by[i];
    }
    r.bp = bp;
    r
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geometry::{cells_of, owned_tiles, tkey, town_from_save};
    use crate::harvest::{run, FieldOpts};
    use crate::score::{make_ctx, CtxOpts};
    use std::sync::Arc;

    fn repo(p: &str) -> String {
        std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap()
    }

    /// A staffed hut on the 3 Dec h13 town: its mini pack launches from the hut and ends on it, its runs last at most
    /// the hut's run length, the proxy runs 6 times an hour (level 1), and merge_huts adds its income per harvest.
    #[test]
    fn hut_runs_and_joins_the_harvest() {
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Arc::new(Town::from_json_str(&repo("data/fixtures/harvests/h13/before.json")).unwrap());
        let tiles = owned_tiles(&town, &[]);
        let mut l = town_from_save(&town, &[]);
        // the first 2 x 2 square of owned cells with only one-tile buildings in it, cleared (gatherer_hut.placements)
        let occ: std::collections::HashMap<(i64, i64), usize> =
            l.iter().enumerate().flat_map(|(i, b)| cells_of(&gd, b).into_iter().map(move |c| (c, i))).collect();
        let mut spots: Vec<(i64, i64)> = tiles.iter().map(|&k| (crate::geometry::tx(k), crate::geometry::ty(k))).collect();
        spots.sort_by_key(|&(x, y)| (y, x));
        let (hx, hy) = spots
            .into_iter()
            .find(|&(x, y)| {
                [(x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)].iter().all(|&(a, b)| {
                    tiles.contains(&tkey(a, b)) && occ.get(&(a, b)).is_none_or(|&i| cells_of(&gd, &l[i]).len() == 1)
                })
            })
            .expect("a 2 x 2 spot");
        let gone: Vec<usize> = [(hx, hy), (hx + 1, hy), (hx, hy + 1), (hx + 1, hy + 1)].iter().filter_map(|c| occ.get(c).copied()).collect();
        l = l.into_iter().enumerate().filter(|(i, _)| !gone.contains(i)).map(|(_, b)| b).collect();
        l.push(Bld { id: 6000, ty: HUT.into(), x: hx, y: hy, rot: 0, lvl: 0, state: "kNormal".into(), planned: false });
        let hi = l.len() - 1;
        let ch = town.chars.iter().find(|c| truthy(&c.unlocked)).unwrap().ty.clone();
        let mut staff = std::collections::BTreeMap::new();
        staff.insert(6000, ch.clone());
        let mut ctx = make_ctx(gd.clone(), town.clone(), &CtxOpts { staff: Some(staff.clone()), ..Default::default() });
        ctx.hut_aim.insert(6000, 90.0);
        let mask = vec![u32::MAX; crate::bits::nwords(l.len())];
        let huts = huts_in(&ctx, &l, &mask);
        assert_eq!(huts, vec![(hi, ch.clone(), Some(90.0))]);
        let field = Field::new(&gd, &l, &tiles, &town, None, &FieldOpts { staff: Some(staff), ..Default::default() });
        let w = worker_of(&town, &ch);
        let b0 = limits_b0(&field);
        let p = mini_pack(&gd, &field, &l, hi, &w, 1.0, &b0);
        assert!(p.mini && p.own == hi as i32 && p.clock0 == 10.0 && p.ly == centre(&gd, &l[hi]).1 && p.b0 == b0);
        assert_eq!(hut_timing(&gd, 0), (600.0, 10.0));
        assert_eq!(hut_timing(&gd, 2), (480.0, 20.0));
        assert_eq!(hut_timing(&gd, 12), (60.0, 55.0)); // both lists clamped at their last entry, as harvest_sim._at
        let px = hut_proxy(&gd, &field, &l, hi, &w, 90.0, &[], HutPlan::of_mode(AimMode::Human), 1.0);
        assert_eq!(px.rph, 6.0);
        assert!(px.pass2.t_end > 0.0 && px.pass2.t_end <= 10.0 + 1e-6, "t_end {}", px.pass2.t_end);
        assert!((0.0..=1.0).contains(&px.pass2.home));
        assert!(px.pass2.bounces.iter().sum::<f64>() > 0.0, "the hut's worker bounces on something");
        let n = field.n;
        let main = Ensemble {
            collected: IndexMap::new(),
            bp: 0.0,
            gold: 0.0,
            bounces: vec![0.0; n],
            took: vec![0.0; n],
            bp_by: vec![0.0; n],
            runs: 1,
            hit: vec![0.0; n],
            trapped: 0,
            wedge: vec![],
            slow: vec![],
            town: None,
            bp_harvest: None,
        };
        let r = merge_huts(&field, &main, &[(hi, px)], 2.0);
        // a site never takes more than it still needs, the main harvest's points and the hut's together (reach, 7 Dec)
        for i in 0..n {
            assert!(r.bp_by[i] <= field.bp_need[i] + 1e-9, "site {} got {} of {}", i, r.bp_by[i], field.bp_need[i]);
        }
        assert!((r.bp - r.bp_by.iter().sum::<f64>()).abs() < 1e-9);
        let px = hut_proxy(&gd, &field, &l, hi, &w, 90.0, &[], HutPlan::of_mode(AimMode::Human), 1.0);
        let one_site = |pts: f64| -> Vec<f64> {
            let mut v = vec![0.0; n];
            v[0] = pts;
            v
        };
        // the hut's worker would add 100 points an hour to site 0
        let px_bp = |rph: f64| Proxy { rph, pass2: HutRuns { bp_by: one_site(100.0 / rph), ..px.pass2.clone() }, sp: vec![] };
        let mut field = field;
        let saved_need = field.bp_need[0];
        field.bp_need[0] = 950.0;
        // finished by the harvest: the hut's points are worth nothing
        let full = Ensemble { bp_by: one_site(950.0), bp: 950.0, ..main.clone() };
        let r2 = merge_huts(&field, &full, &[(hi, px_bp(6.0))], 2.0);
        assert_eq!((r2.bp_by[0], r2.bp), (950.0, 950.0));
        // 50 short: the hut's 50 a harvest (100 an hour at 2 harvests an hour) all count
        let short = Ensemble { bp_by: one_site(900.0), bp: 900.0, ..main.clone() };
        let r3 = merge_huts(&field, &short, &[(hi, px_bp(6.0))], 2.0);
        assert!((r3.bp_by[0] - 950.0).abs() < 1e-9 && (r3.bp - 950.0).abs() < 1e-9, "{}", r3.bp_by[0]);
        field.bp_need[0] = saved_need;
        for i in 0..n {
            assert!((r.took[i] - px.pass2.took[i] * 6.0 / 2.0).abs() < 1e-9);
            assert!((r.bounces[i] - px.pass2.bounces[i] * 6.0 / 2.0).abs() < 1e-9);
        }
        // the hut's worker leaves the main harvest's crew only through the staff (stage_crew), as a Gold Mine's
        assert!(has_hut(&l) && !has_hut(&l[..hi]));
        // scripted aim spreads its runs over +-0.3 degrees, human over +-6
        assert_eq!(hut_spec(AimMode::Scripted).deg, 0.3);
        assert_eq!(hut_spec(AimMode::Human).deg, 6.0);
        assert_eq!(aim_grid(2.0, AIM_MIN, AIM_MAX).len(), 71);
        // hand aim spreads the hut's runs; helper aim (one-run scoring) is one run exactly along the written direction
        assert_eq!(HutPlan::of(&ctx), HutPlan::of_mode(AimMode::Human));
        ctx.aim.set(AimMode::Scripted);
        assert_eq!(HutPlan::of(&ctx), HutPlan::of_mode(AimMode::Human), "scripted aim without one-run scoring keeps the spread");
        ctx.deterministic = true;
        assert_eq!(HutPlan::of(&ctx), HutPlan::EXACT);
        let e = hut_runs(&gd, &field, &l, hi, &w, 90.0, &[], 1, HutPlan::EXACT.spec, 1.0, &b0, 0);
        let [ax, ay] = aim_vec(90.0);
        let one = run(&p, centre(&gd, &l[hi]).0, ax, ay, 0, false, Some(&p.held));
        for i in 0..n {
            assert_eq!(e.took[i], one.took[i] as f64);
            assert_eq!(e.bounces[i], (one.bounces[i] - p.b0[i]) as f64);
        }
        let px1 = hut_proxy(&gd, &field, &l, hi, &w, 90.0, &[], HutPlan::EXACT, 1.0);
        assert!(px1.pass2.home == 0.0 || px1.pass2.home == 1.0, "one run ends home or not");
    }
}

/// The best direction (degrees) and its value per hour for the hut at layout index `hi` worked by `ch` (the `bxp sim` ask
/// "hut_aim", layout.py gatherer_hut.best_aim): the hut's runs from the stock its stage starts with (a planned hut's with
/// every planned building built, kept to its stage; a built hut's with the planned ones left out).
pub fn hut_aim_of(ctx: &ScoreCtx, l: &[Bld], tiles: &crate::geometry::Tiles, launch: &crate::town::Launch, hi: usize, ch: &str) -> (f64, f64) {
    let gd = &*ctx.gd;
    let stage: Vec<bool> = l.iter().enumerate().map(|(j, b)| !b.planned || j == hi).collect();
    let field = crate::sim::field_for(ctx, l, tiles, &stage, launch);
    let sm = crate::harvest::town_bonuses(gd, l, Some(&stage)).1;
    let sp: Vec<StockParam> = if l[hi].planned {
        crate::sim::stock_model(ctx, l, tiles, true).into_iter().filter(|p| stage[p.0]).collect()
    } else {
        crate::sim::stock_model(ctx, l, tiles, false)
    };
    let w = worker_of(&ctx.town, ch);
    best_aim(ctx, &field, l, hi, &w, &sp, sm, &crate::score::values(ctx).0)
}

/// What a town makes per hour in gold equivalents (layout.py gatherer_hut.econ): production, XP and build points from the
/// relations' metrics, without the score's rule penalties and structure terms.
fn econ(m: &crate::score::Metrics) -> f64 {
    ["v_production", "v_xp", "v_bp"].iter().map(|k| m.get(*k).and_then(|v| v.as_f64()).unwrap_or(0.0)).sum()
}

/// GATHERER'S HUTS BEFORE THE SEARCH (layout.py gatherer_hut.assign_huts; onecopy, 8 Dec: the helper's and the website's
/// search never did it): a hut with no worker gets the idle character who makes the town most (its production with them in
/// the hut and out of the harvest), and every staffed hut without a direction (the context's, else the save's
/// LauncherAimDir) gets hut_aim_of's. The search keeps these fixed while it moves buildings; retune_aims redoes the
/// directions on the final layout. Writes ctx.staff and ctx.hut_aim; returns what it decided, as text lines.
pub fn assign_huts(ctx: &mut ScoreCtx, l: &[Bld], tiles: &crate::geometry::Tiles, launch: &crate::town::Launch) -> Vec<String> {
    let mut lines = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if b.ty != HUT || b.state == "kScaffold" {
            continue;
        }
        let mut ch = staff_of(ctx, b.id);
        if ch.is_none() {
            let taken: std::collections::HashSet<String> = ctx.staff.borrow().values().cloned().collect();
            let pool: Vec<String> = ctx
                .town
                .chars
                .iter()
                .filter(|c| crate::sim::available_char(&ctx.town, c) && c.state_is("kIdle") && !taken.contains(&c.ty))
                .map(|c| c.ty.clone())
                .collect();
            if pool.is_empty() {
                lines.push(format!("Gatherer's Hut #{}: no idle character to work it: it sends nobody", b.id));
                continue;
            }
            let d0 = ctx.hut_aim.get(&b.id).copied().unwrap_or_else(|| hut_aim_of(ctx, l, tiles, launch, i, &pool[0]).0);
            let had_aim = ctx.hut_aim.get(&b.id).copied();
            ctx.hut_aim.insert(b.id, d0);
            let mut rows: Vec<(f64, String)> = Vec::new();
            for c in &pool {
                ctx.staff.borrow_mut().insert(b.id, c.clone());
                let r = crate::score::relations(ctx, l, tiles, false, crate::score::VArg::Derived, launch, false);
                rows.push((econ(&r.metrics), c.clone()));
                ctx.staff.borrow_mut().remove(&b.id);
            }
            match had_aim {
                Some(a) => ctx.hut_aim.insert(b.id, a),
                None => ctx.hut_aim.remove(&b.id),
            };
            // (Python's rows.sort(reverse=True): the best value first, a tie to the later name)
            rows.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal).then(b.1.cmp(&a.1)));
            lines.push(format!(
                "Gatherer's Hut #{} ({}) worked by {} (town value with each idle character in it, gold eq./h: {}); {} stays home from the harvest",
                b.id,
                if b.planned { "planned" } else { "built" },
                rows[0].1,
                rows.iter().map(|(v, c)| format!("{c} {v:.1}")).collect::<Vec<_>>().join(", "),
                rows[0].1
            ));
            ch = Some(rows[0].1.clone());
        }
        let ch = ch.unwrap();
        ctx.staff.borrow_mut().insert(b.id, ch.clone());
        if !ctx.hut_aim.contains_key(&b.id) {
            let d = match saved_aim(&ctx.town, b.id) {
                Some(d) => d,
                None => {
                    let d = hut_aim_of(ctx, l, tiles, launch, i, &ch).0;
                    lines.push(format!("Gatherer's Hut #{}: direction {:.1} degrees (best_aim, {:?} aim)", b.id, d, ctx.hut_mode));
                    d
                }
            };
            ctx.hut_aim.insert(b.id, d);
        }
    }
    lines
}

/// GATHERER'S HUTS AFTER THE SEARCH (layout.py gatherer_hut.retune_aims): hut_aim_of for every hut the save has a worker in,
/// on the final layout at the save's own launch (the search held the directions fixed). Writes ctx.hut_aim; returns
/// [(building id, degrees, value per hour)].
pub fn retune_aims(ctx: &mut ScoreCtx, l: &[Bld], tiles: &crate::geometry::Tiles, save_launch: &crate::town::Launch) -> Vec<(i64, f64, f64)> {
    let mut out = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if b.ty != HUT {
            continue;
        }
        let Some(ch) = ctx.town.buildings.iter().find(|s| s.id == b.id).filter(|s| truthy(&s.worker_char)).map(|s| js_str(&s.worker_char)) else {
            continue;
        };
        let (d, v) = hut_aim_of(ctx, l, tiles, save_launch, i, &ch);
        ctx.hut_aim.insert(b.id, d);
        out.push((b.id, d, v));
    }
    out
}

/// THE SEARCH CHOOSES A HUT'S DIRECTION (hutfloor, 8 Dec; layout::search runs it on its pick in one-run scoring). On by
/// default; ScoreOpts `hutChoose` false switches it off (A/B tests).
pub const CHOOSE: bool = true;
/// The screen's grid: every direction from AIM_MIN to AIM_MAX in steps of this many degrees (141 directions; a hut run
/// is chaotic well below a degree, so a finer grid is only more draws at twice the screen's time).
pub const CHOOSE_STEP: f64 = 1.0;
/// How many of the screen's best directions are judged by the pick's own score (the direction the search held is always
/// judged first). One exact run decides: a hut's run is one worker's 10-20 s flight, and the main harvest sees the tiles
/// it drains, so the hut's own value only orders the candidates.
pub const CHOOSE_TOP: usize = 12;
/// With a wall time (the page's and the helper's search): the share of the search's own seconds kept for the choice,
/// and its cap in seconds (his 830-building town at 1/172 s: one scored direction is one exact harvest, about 0.5-1 s on
/// a thread of its own; a 2-minute search keeps about 7 s; at Fast harvest's 1/25 s a run is several times shorter).
/// The first 2-minute proof (8 Dec, 3 %: about 2 s) left 7 of 16 seeds no time to screen and 5 more none to score.
pub const CHOOSE_WALL_SHARE: f64 = 0.10;
pub const CHOOSE_WALL_MAX: f64 = 15.0;

/// The built, staffed huts of `l` whose direction the search may choose: (layout index, building id, character). A
/// planned hut is not in the save yet (the save writer skips it), a scaffold sends nobody.
pub fn choosable(ctx: &ScoreCtx, l: &[Bld]) -> Vec<(usize, i64, String)> {
    l.iter()
        .enumerate()
        .filter(|(_, b)| b.ty == HUT && !b.planned && b.state != "kScaffold")
        .filter_map(|(i, b)| Some((i, b.id, staff_of(ctx, b.id)?)))
        .collect()
}

/// The screen of the search's choice: every direction of the CHOOSE_STEP grid for the hut at `hi` worked by `ch`, by the
/// hut's own two-pass value (best_aim's, on hut_aim_of's field and stock at the plan's `launch`), best first (a tie to
/// the smaller direction): [(degrees, value per hour)].
pub fn aim_screen(ctx: &ScoreCtx, l: &[Bld], tiles: &crate::geometry::Tiles, launch: &crate::town::Launch, hi: usize, ch: &str) -> Vec<(f64, f64)> {
    let gd = &*ctx.gd;
    let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
    let field = crate::sim::field_for(ctx, l, tiles, &stage, launch);
    let sm = crate::harvest::town_bonuses(gd, l, Some(&stage)).1;
    let sp = crate::sim::stock_model(ctx, l, tiles, false);
    let w = worker_of(&ctx.town, ch);
    let vals_of = crate::score::values(ctx);
    let v = &vals_of.0;
    let hph = crate::economy::opts_with(&ctx.opts).harvests_per_hour;
    let rph = 3600.0 / hut_timing(gd, l[hi].lvl).0;
    let plan = HutPlan::of(ctx);
    let p = mini_pack(gd, &field, l, hi, &w, sm, &limits_b0(&field));
    let grid = aim_grid(CHOOSE_STEP, AIM_MIN, AIM_MAX);
    let vals = dir_values(&grid, &|d: f64, sc: &mut RunScratch| dir_value(gd, &field, l, hi, &p, d, &sp, plan, rph, v, hph, sc));
    // (a value that is not a number ranks last, so the order is total and such a direction is never among the best)
    let mut out: Vec<(f64, f64)> = grid.into_iter().zip(vals).map(|(d, v)| (d, if v.is_nan() { f64::NEG_INFINITY } else { v })).collect();
    out.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal).then(a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal)));
    out
}
