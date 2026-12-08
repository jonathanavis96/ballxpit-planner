//! The simulated-harvest layer of tools/layout.py (web/engine/src/sim.ts): harvest_fn (cached), aim modes,
//! stage_crew, wheat penalty, the search's launch moves, Gold Mine staff, best_launch, harvest_check, the aim report.

use crate::bits::{bit, nwords, Mask};
use crate::decode::TILE;
use crate::economy::{opts_with, HarvestModel, StockParam, Values};
use crate::fdlibm::{atan2, cos, degrees, radians, sin};
use crate::geometry::{cells_of, tkey, tx, ty, Bld, Tiles};
use crate::harvest::{
    aim_launches, alive_of, crew_from_save, ensemble_stock, ensemble_stock_trap, first_hits, pack, raycast_pack, run_with, sample_stock, town_bonuses,
    AimMode, AimSpec, Dist, Ensemble, Field, LaunchXY, PyRandom, RunScratch, Worker, BOTTOM,
};
use crate::py::{py_fmt_f, py_fmt_g, py_hypot, py_round_to, py_sum};
use crate::rng::Rng;
use crate::score::{relations, values, ScoreCtx, VArg};
use crate::town::{Launch, Town};
use indexmap::IndexMap;
use serde_json::{json, Value};
use std::rc::Rc;

pub fn sim_mode(ctx: &ScoreCtx) -> bool {
    opts_with(&ctx.opts).harvest_model == HarvestModel::Sim
}

/// layout.aim_spec_of: the aim spread of a mode; overrides change 'human'.
pub fn aim_spec_of(ctx: &ScoreCtx, mode: Option<AimMode>) -> AimSpec {
    let m = mode.unwrap_or(ctx.aim.get());
    let mut sp = m.spec();
    if ctx.deterministic && m == AimMode::Scripted {
        (sp.deg, sp.x) = (0.0, 0.0); // the exact aim
    }
    if m == AimMode::Human {
        if let Some(d) = ctx.aim_deg.get() {
            sp.deg = d;
        }
        if let Some(x) = ctx.aim_x.get() {
            sp.x = x;
        }
        if let Some(d) = ctx.aim_dist.get() {
            sp.dist = d;
        }
    }
    sp
}

pub fn aim_set(ctx: &ScoreCtx, launch: &Launch, runs: usize, mode: Option<AimMode>, seed: i64, stratified: bool) -> Vec<LaunchXY> {
    aim_launches((launch.x, launch.aim), runs, aim_spec_of(ctx, mode), seed, stratified)
}

/// layout.score_runs: simulated harvests per evaluation: harvest_runs in human aim, scripted_runs (8) in scripted aim
/// (save-written launches: x exact, +-0.05 degrees; harvest::SCRIPTED_AIM_DEG).
pub fn score_runs(ctx: &ScoreCtx) -> usize {
    if ctx.det() {
        return 1;
    }
    if let Some(c) = ctx.check_runs.get().filter(|c| *c > 0) {
        return c;
    }
    let (hr, sr) = match ctx.runs_override.get() {
        Some(r) => r,
        None => {
            let o = opts_with(&ctx.opts);
            (o.harvest_runs, o.scripted_runs)
        }
    };
    if ctx.aim.get() == AimMode::Scripted {
        sr
    } else {
        hr
    }
}

/// layout.CHECK_RUNS / CHECK_SEED: the independent check (harvest_check, check_score, buy next's gains).
pub const CHECK_RUNS: usize = 64;
pub const CHECK_SEED: i64 = 7;

/// layout.score_launches: aim_set(launch, runs), stratified over the aim mode's spread (the check: seed CHECK_SEED,
/// not stratified).
pub fn score_launches(ctx: &ScoreCtx, launch: &Launch, runs: Option<usize>) -> Vec<LaunchXY> {
    if !ctx.det() && ctx.check_runs.get().filter(|c| *c > 0).is_some() {
        return aim_set(ctx, launch, runs.unwrap_or_else(|| score_runs(ctx)), None, CHECK_SEED, false);
    }
    if ctx.det() {
        // one exact run at the plan's aim
        return vec![(launch.x, launch.aim); runs.unwrap_or(1)];
    }
    aim_set(ctx, launch, runs.unwrap_or_else(|| score_runs(ctx)), None, 0, true)
}

/// buy_next.runs_as (buynext.ts withRuns): score with other run counts for the duration of f: `check` the independent
/// check's (CHECK_RUNS, seed CHECK_SEED), else (harvest_runs, scripted_runs). The harvest cache keys on both.
pub fn with_runs<T>(ctx: &ScoreCtx, check: Option<usize>, runs: Option<(usize, usize)>, f: impl FnOnce() -> T) -> T {
    let saved = (ctx.check_runs.get(), ctx.runs_override.get());
    if check.filter(|c| *c > 0).is_some() {
        ctx.check_runs.set(check);
    } else {
        ctx.runs_override.set(runs);
    }
    let r = f();
    ctx.check_runs.set(saved.0);
    ctx.runs_override.set(saved.1);
    r
}

/// Spec overrides for with_aim: Some(None) clears one, None leaves it.
#[derive(Clone, Copy, Default)]
pub struct AimSpecOverride {
    pub deg: Option<Option<f64>>,
    pub x: Option<Option<f64>>,
    pub dist: Option<Option<Dist>>,
}

/// layout.aim_as: run f scoring in that aim mode.
pub fn with_aim<T>(ctx: &ScoreCtx, mode: AimMode, spec: Option<AimSpecOverride>, f: impl FnOnce() -> T) -> T {
    let saved = (ctx.aim.get(), ctx.aim_deg.get(), ctx.aim_x.get(), ctx.aim_dist.get());
    ctx.aim.set(mode);
    if let Some(s) = spec {
        if let Some(d) = s.deg {
            ctx.aim_deg.set(d);
        }
        if let Some(x) = s.x {
            ctx.aim_x.set(x);
        }
        if let Some(d) = s.dist {
            ctx.aim_dist.set(d);
        }
    }
    let r = f();
    ctx.aim.set(saved.0);
    ctx.aim_deg.set(saved.1);
    ctx.aim_x.set(saved.2);
    ctx.aim_dist.set(saved.3);
    r
}

pub fn stage_of(l: &[Bld], bmask: &[u32]) -> Vec<bool> {
    (0..l.len()).map(|i| bit(bmask, i)).collect()
}

/// layout.stage_crew: the worker order minus the characters staffing a Gold Mine of the stage.
pub fn stage_crew(ctx: &ScoreCtx, l: &[Bld], bmask: &[u32], launch: &Launch) -> Vec<Worker> {
    let mut excl: Vec<String> = Vec::new();
    for (bid, c) in ctx.staff_of(launch).iter() {
        if l.iter().enumerate().any(|(i, b)| b.id == *bid && bit(bmask, i)) && !excl.contains(c) {
            excl.push(c.clone());
        }
    }
    let order = launch.order.as_deref().filter(|o| !o.is_empty());
    crew_from_save(&ctx.town_of(launch), &excl, order)
}

fn push_f(k: &mut Vec<u8>, v: f64) {
    k.extend_from_slice(&v.to_bits().to_le_bytes());
}
fn push_i(k: &mut Vec<u8>, v: i64) {
    k.extend_from_slice(&v.to_le_bytes());
}
fn push_s(k: &mut Vec<u8>, s: &str) {
    push_i(k, s.len() as i64);
    k.extend_from_slice(s.as_bytes());
}

/// layout.harvest_fn: economy.evaluate's harvest callback for the stage bmask of L (None in 'reach' mode).
#[allow(clippy::type_complexity)]
pub fn harvest_fn<'a>(
    ctx: &'a ScoreCtx,
    l: &'a [Bld],
    tiles: &'a Tiles,
    bmask: &'a [u32],
    launch: &'a Launch,
) -> Option<Box<dyn FnMut(&[StockParam]) -> Rc<Ensemble> + 'a>> {
    if !sim_mode(ctx) {
        return None;
    }
    Some(Box::new(move |sp0: &[StockParam]| {
        let sp1 = launch_params(ctx, l, sp0);
        let sp: &[StockParam] = &sp1;
        let runs = score_runs(ctx);
        let spec = aim_spec_of(ctx, None);
        let mut key: Vec<u8> = Vec::with_capacity(1024);
        push_f(&mut key, spec.deg);
        push_f(&mut key, spec.x);
        push_i(&mut key, spec.dist as i64);
        for (i, b) in l.iter().enumerate() {
            if bit(bmask, i) {
                push_i(&mut key, b.id);
                push_s(&mut key, &b.ty);
                push_i(&mut key, b.x);
                push_i(&mut key, b.y);
                push_i(&mut key, b.rot);
                push_i(&mut key, b.lvl);
                push_s(&mut key, &b.state);
            }
        }
        key.push(0xff);
        push_f(&mut key, launch.x);
        push_f(&mut key, launch.aim[0]);
        push_f(&mut key, launch.aim[1]);
        for o in launch.order.iter().flatten() {
            push_s(&mut key, o);
        }
        push_s(&mut key, &crate::staffing::sig(launch));
        key.push(0xfe);
        for p in sp {
            push_i(&mut key, p.0 as i64);
            push_f(&mut key, p.1);
            push_f(&mut key, p.2);
            push_f(&mut key, p.3);
        }
        push_i(&mut key, runs as i64);
        push_i(&mut key, if ctx.det() { ctx.draw.get() as i64 } else { -1 });
        push_f(&mut key, ctx.clock_scale.get());
        if ctx.bp_until < 1.0 {
            // early build points (ScoreCtx.bp_until): another bp in the same runs; the default's key stays as it was
            key.push(0xfb);
            push_f(&mut key, ctx.bp_until);
        }
        for (id, c) in ctx.staff.borrow().iter() {
            push_i(&mut key, *id);
            push_s(&mut key, c);
        }
        let checking = ctx.check_runs.get().filter(|c| *c > 0).is_some();
        key.push(checking as u8);
        // Gatherer's Huts (gatherer.rs): their directions, aim mode, and whether an unaimed one can be aimed yet
        let huts = crate::gatherer::has_hut(l);
        if huts {
            for (id, d) in ctx.hut_aim.iter() {
                push_i(&mut key, *id);
                push_f(&mut key, *d);
            }
            key.push(ctx.hut_mode as u8);
            key.push(ctx.values_cache.borrow().is_some() as u8);
        }
        let rule_on = (!checking || ctx.check_trap.get()) && trap_rule_on(ctx);
        key.push(rule_on as u8);
        if let Some(r) = ctx.hcache.borrow().get(&key) {
            return r.clone();
        }
        let stage = stage_of(l, bmask);
        let field = Field::new(&ctx.gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &ctx.field_opts_of(launch));
        let rule = if rule_on { trap_rule(ctx, &field.res) } else { None };
        let crew = stage_crew(ctx, l, bmask, launch);
        let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
        // a staffed hut runs first: the main harvest sees the tiles it drains drained, and its income is added
        let (pxs, sp2) = if huts { crate::gatherer::proxies(ctx, &field, l, bmask, sp, sm) } else { (Vec::new(), Vec::new()) };
        let spm: &[StockParam] = if pxs.is_empty() { sp } else { &sp2 };
        let tp = tick_pack(ctx, l, &stage, &field, &crew, ce, sm, checking);
        let mut e = ensemble_stock_trap(&field, &crew, (launch.x, launch.aim), spm, runs, if checking { CHECK_SEED } else { 0 }, ce, sm, Some(score_launches(ctx, launch, Some(runs))), tp.as_ref(), rule.as_ref());
        if !pxs.is_empty() {
            e = crate::gatherer::merge_huts(&field, &e, &pxs, opts_with(&ctx.opts).harvests_per_hour);
        }
        let r = Rc::new(e);
        let mut hc = ctx.hcache.borrow_mut();
        if hc.len() > 5000 {
            hc.clear();
        }
        hc.insert(key, r.clone());
        r
    }))
}

/// The one exact run's pack with the town ticking in flight (ScoreCtx.tick_timers; only det(), draw 0, not a check):
/// the idle plan of this layout and stage, each building's timer at the launch by id. None: the plain pack.
#[allow(clippy::too_many_arguments)]
pub fn tick_pack(ctx: &ScoreCtx, l: &[Bld], stage: &[bool], field: &Field, crew: &[Worker], ce: f64, sm: f64, checking: bool) -> Option<crate::harvest::Pack> {
    let tt = ctx.tick_timers.as_ref().filter(|_| ctx.det() && ctx.draw.get() == 0 && !checking)?;
    let plan = crate::towntick::idle_plan(&ctx.gd, l, &ctx.town, Some(stage), &ctx.staff.borrow());
    let timer: Vec<i32> = l.iter().map(|b| tt.get(&b.id).copied().unwrap_or(0)).collect();
    let mut p = pack(field, crew, None, ce, sm);
    p.tick = Some(std::sync::Arc::new(crate::harvest::TickPack { plan, timer, phase: None, prev_dt: p.dt, pre_ticks: 0 }));
    Some(p)
}

/// The score's trap check (EconOpts trap_bounces; harvest::TrapRule) for a field whose buildings take `res_of`: None
/// when it is off, or while the save's values are still being derived (values() scores the save first; the rule needs
/// them). The values as layout.trap_runs weighs a run: wheat, wood, stone, gems taken, build points, Gold Mine gold.
pub fn trap_rule_on(ctx: &ScoreCtx) -> bool {
    crate::economy::opts_with(&ctx.opts).trap_bounces > 0.0 && ctx.values_cache.borrow().is_some()
}

pub fn trap_rule(ctx: &ScoreCtx, res_of: &[Option<String>]) -> Option<crate::harvest::TrapRule> {
    if ctx.det() {
        // one exact run (Director, 4 Dec): what it takes is the income. A held worker cannot hold the harvest: the game's
        // harvest clock (BASE_CLOCK + 1 s a worker + bonuses) ends every worker, and the next harvest is 600 world s after
        // the launch, not after the end; so no lift is left out and nothing is lost. Only the several-run check keeps the rule.
        return None;
    }
    let limit = crate::economy::opts_with(&ctx.opts).trap_bounces;
    if !(limit > 0.0) {
        return None;
    }
    let vc = ctx.values_cache.borrow();
    let v = &vc.as_ref()?.0;
    let g = |k: &str| v.get(k).copied().unwrap_or(0.0);
    let w_took = res_of
        .iter()
        .map(|r| match r.as_deref() {
            Some(k @ ("kWheat" | "kWood" | "kStone" | "kGem")) => g(k),
            _ => 0.0,
        })
        .collect();
    Some(crate::harvest::TrapRule { limit: limit as i32, w_took, w_bp: g("bp"), w_gold: v.get("kGold").copied().unwrap_or(1.0) })
}

/// Wheat fields built in the stage that none of the simulated harvests touched.
pub fn wheat_untouched(l: &[Bld], bmask: &[u32], bounces: Option<&[f64]>) -> usize {
    let b = match bounces {
        Some(b) => b,
        None => return 0,
    };
    (0..l.len()).filter(|&i| bit(bmask, i) && l[i].ty == "kWheatField" && b[i] == 0.0).count()
}

pub fn wheat_penalty(ctx: &ScoreCtx, l: &[Bld], bmask: &[u32], bounces: Option<&[f64]>) -> f64 {
    let w = ctx.wheat_touch;
    if w != 0.0 && !w.is_nan() {
        w * wheat_untouched(l, bmask, bounces) as f64
    } else {
        0.0
    }
}

// ---------------------------------------------------------------- launch moves (the search)

pub const P_LAUNCH: f64 = 0.08;
/// The game clamps the harvest aim to 20-160 degrees (0 = right, 90 = up): layout.AIM_MIN_DEG / AIM_MAX_DEG.
pub const AIM_MIN_DEG: f64 = 20.0;
pub const AIM_MAX_DEG: f64 = 160.0;

pub fn launch_range(tiles: &Tiles) -> (f64, f64) {
    let y0 = tiles.iter().map(|&k| ty(k)).min().unwrap_or(0);
    let cols: Vec<i64> = tiles.iter().filter(|&&k| ty(k) == y0).map(|&k| tx(k)).collect();
    let lo = *cols.iter().min().unwrap_or(&0);
    let hi = *cols.iter().max().unwrap_or(&0);
    ((lo as f64 - 0.45) * TILE, (hi as f64 + 0.45) * TILE)
}

/// World x a player can walk the launcher to in harvest mode: BasePlayer.ClampPlayerPos (0x4F7900) keeps it one tile
/// inside chunk 2 whatever land is owned: GetChunkBotLeft x (8 * 2 - 0.5) * 1.125 + 1.125 to GetChunkTopRight x
/// (8 * 3 - 0.5) * 1.125 - 1.125 (tiles 16.5-22.5; notes/harvest-aim.md "What a player can reach"). Only moves are
/// clamped: a launch written into the save (LastHarvestX: the helper, the site's new save) stands anywhere on the bottom
/// row, and the player keeps it while aiming (MyUpdate sets the position only in its walk-axis branch).
pub const WALK_X: (f64, f64) = (18.5625, 25.3125);

/// The launch x a plan may use: the whole bottom row (launch_range) wherever the launch is written into the save (the
/// helper, the site's new save), in either aim mode; only a hand-aim plan the player must walk to (ctx.walk_to_launch:
/// nothing writes the launch) keeps within WALK_X. layout.start_launch.
pub fn aim_launch_range(ctx: &ScoreCtx, tiles: &Tiles) -> (f64, f64) {
    let (lo, hi) = launch_range(tiles);
    if ctx.aim.get() != AimMode::Human || !ctx.walk_to_launch {
        return (lo, hi);
    }
    let (a, b) = (lo.max(WALK_X.0), hi.min(WALK_X.1));
    if a <= b {
        (a, b)
    } else {
        (lo, hi) // a town without the lift's chunk (synthetic tests): nothing to narrow
    }
}

/// Where a search's launch starts: in hand aim within the walkable x (WALK_X, as the walked search starts) even when the
/// launch is written and may then move over the whole row (aim_launch_range), so the written search starts where the
/// walked one does and only adds spots to it (the save's own launch outside WALK_X as the start lost 6-12 % on
/// town-1613, both seeds); in helper aim the range itself.
pub fn start_launch_range(ctx: &ScoreCtx, tiles: &Tiles) -> (f64, f64) {
    let (lo, hi) = aim_launch_range(ctx, tiles);
    if ctx.aim.get() != AimMode::Human {
        return (lo, hi);
    }
    let (a, b) = (lo.max(WALK_X.0), hi.min(WALK_X.1));
    if a <= b {
        (a, b)
    } else {
        (lo, hi)
    }
}

/// `launch` with its x inside `xr` and its aim inside the game's 20-160 degrees (unchanged when it already is).
pub fn reachable_launch(launch: &Launch, xr: (f64, f64)) -> Launch {
    let a = atan2(launch.aim[1], launch.aim[0]);
    let c = a.max(radians(AIM_MIN_DEG)).min(radians(AIM_MAX_DEG));
    Launch {
        x: launch.x.max(xr.0).min(xr.1),
        aim: if c == a { launch.aim } else { [cos(c), sin(c)] },
        order: launch.order.clone(),
        staff: launch.staff.clone(),
    }
}

/// The launch with the save's worker order filled in.
pub fn full_launch(town: &Town, launch: &Launch) -> Launch {
    let order = match &launch.order {
        Some(o) if !o.is_empty() => o.clone(),
        _ => town.char_worker_order.clone(),
    };
    Launch { x: launch.x, aim: launch.aim, order: Some(order), staff: launch.staff.clone() }
}

#[inline]
fn uniform(rnd: &mut Rng, a: f64, b: f64) -> f64 {
    rnd.uniform(a, b)
}

/// layout.launch_move: a trial move of the launch, or None (most trials).
pub fn launch_move(rnd: &mut Rng, launch: &Launch, xr: (f64, f64)) -> Option<Launch> {
    if rnd.random() >= P_LAUNCH {
        return None;
    }
    let v = rnd.random();
    let mut x = launch.x;
    let mut a = atan2(launch.aim[1], launch.aim[0]);
    let mut order = launch.order.clone().unwrap_or_default();
    if v < 0.4 {
        x = (x + uniform(rnd, -1.2, 1.2)).max(xr.0).min(xr.1);
    } else if v < 0.8 {
        a = (a + radians(uniform(rnd, -6.0, 6.0))).max(radians(AIM_MIN_DEG)).min(radians(AIM_MAX_DEG));
    } else if v < 0.9 {
        x = uniform(rnd, xr.0, xr.1);
        a = radians(uniform(rnd, AIM_MIN_DEG, AIM_MAX_DEG));
    } else {
        if order.len() < 2 {
            return None;
        }
        let (i, j) = rnd.sample2(order.len()); // Python: i, j = rnd.sample(range(len(order)), 2)
        order.swap(i, j);
    }
    Some(Launch { x, aim: [cos(a), sin(a)], order: Some(order), staff: launch.staff.clone() })
}

// ---------------------------------------------------------------- stock model and harvest value

/// harvest_sim.stock_model per resource tile of the stage.
pub fn stock_model(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, build_all: bool) -> Vec<StockParam> {
    let sl = ctx.save_launch.clone();
    let r = relations(ctx, l, tiles, build_all, VArg::None, &sl, true);
    let mut out = Vec::new();
    for p in r.economy.per_tile.as_deref().unwrap_or(&[]) {
        if !build_all && l[p.i].planned {
            continue;
        }
        let drained = p.draw_h >= p.regrow_h && p.freq_h != 0.0 && !p.freq_h.is_nan();
        out.push((p.i, p.stock_cap, p.regrow_h, if drained { p.freq_h } else { 0.0 }));
    }
    launch_params(ctx, l, &out).into_owned()
}

/// One-run scoring at the coming harvest's stock (ScoreCtx.launch_stock, opts launch_stock / launch_secs): the stock
/// parameters with each named tile fixed at its projected units (a whole cap, no draw). The rest, and every other
/// scoring, keep theirs.
pub fn launch_params<'a>(ctx: &ScoreCtx, l: &[Bld], sp: &'a [StockParam]) -> std::borrow::Cow<'a, [StockParam]> {
    match ctx.launch_stock.as_ref().filter(|_| ctx.det() && ctx.draw.get() == 0) {
        None => std::borrow::Cow::Borrowed(sp),
        Some(ls) => std::borrow::Cow::Owned(
            sp.iter().map(|&p| match ls.get(&l[p.0].id) {
                Some(&s) => (p.0, s.max(0) as f64, p.2, 0.0),
                None => p,
            }).collect(),
        ),
    }
}

pub fn stage_mask(l: &[Bld], build_all: bool) -> Mask {
    let mut m = vec![0u32; nwords(l.len())];
    for (i, b) in l.iter().enumerate() {
        if build_all || !b.planned {
            m[i >> 5] |= 1 << (i & 31);
        }
    }
    m
}

pub fn field_for(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, stage: &[bool], launch: &Launch) -> Field {
    Field::new(&ctx.gd, l, tiles, &ctx.town_of(launch), Some(stage.to_vec()), &ctx.field_opts_of(launch))
}

pub fn value_of(v: &Values, collected: &IndexMap<String, f64>, bp: f64, gold: f64, with_gold: bool) -> f64 {
    let s = py_sum(&collected.iter().map(|(k, u)| v.get(k).copied().unwrap_or(0.0) * u).collect::<Vec<_>>());
    let x = s + v.get("bp").copied().unwrap_or(f64::NAN) * bp;
    if with_gold {
        x + gold
    } else {
        x
    }
}

/// layout.harvest_value: gold equivalents of one harvest over the launches.
pub fn harvest_value(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, launches: Vec<LaunchXY>, build_all: bool) -> f64 {
    let vv = values(ctx);
    let bmask = stage_mask(l, build_all);
    let stage = stage_of(l, &bmask);
    let field = field_for(ctx, l, tiles, &stage, launch);
    let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
    let model = stock_model(ctx, l, tiles, build_all);
    let n = launches.len();
    let r = ensemble_stock(&field, &stage_crew(ctx, l, &bmask, launch), (launch.x, launch.aim), &model, n, 5, ce, sm, Some(launches), None);
    value_of(&vv.0, &r.collected, r.bp, r.gold, true)
}

// ---------------------------------------------------------------- staff

/// layout.available_char: a character that can be sent to work: unlocked and in the harvest order, or levelled, or
/// played. The save marks kInfluencer (the False Messiah, the Twitch-streaming character) unlocked at level 0, but it
/// cannot be selected in the game.
pub fn available_char(town: &Town, c: &crate::town::TownChar) -> bool {
    crate::town::truthy(&c.unlocked)
        && (town.char_worker_order.contains(&c.ty) || c.lvl.unwrap_or(0.0) > 0.0 || c.num_battles.unwrap_or(0.0) > 0.0)
}

/// layout.unstaffed_mines: Gold Mines (built or planned, not scaffolds) with no worker in the save.
pub fn unstaffed_mines(town: &Town, l: &[Bld]) -> Vec<Bld> {
    let workers: std::collections::HashMap<i64, &Value> = town.buildings.iter().map(|b| (b.id, &b.worker_char)).collect();
    l.iter()
        .filter(|b| b.ty == "kGoldMine" && b.state != "kScaffold" && !workers.get(&b.id).map(|w| crate::town::truthy(w)).unwrap_or(false))
        .cloned()
        .collect()
}

/// layout.pick_staff: the idle character whose absence from the harvest costs least.
pub fn pick_staff(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, taken: &[String]) -> (Option<String>, Vec<(f64, f64, String)>) {
    let vv = values(ctx);
    let bmask = stage_mask(l, false);
    let stage = stage_of(l, &bmask);
    let field = field_for(ctx, l, tiles, &stage, launch);
    let model = stock_model(ctx, l, tiles, false);
    let (ce, mult) = town_bonuses(&ctx.gd, l, Some(&stage));
    let runs = score_runs(ctx);
    let order = launch.order.as_deref().filter(|o| !o.is_empty());
    let val = |excl: &[String]| {
        let crew = crew_from_save(&ctx.town_of(launch), excl, order);
        let r = ensemble_stock(&field, &crew, (launch.x, launch.aim), &model, runs, 0, ce, mult, Some(score_launches(ctx, launch, Some(runs))), None);
        value_of(&vv.0, &r.collected, r.bp, r.gold, false)
    };
    let v0 = val(&[]);
    let mut rows: Vec<(f64, f64, String)> = Vec::new();
    for c in &ctx.town_of(launch).chars {
        let t = c.ty.clone();
        if !available_char(&ctx.town, c) || !c.state_is("kIdle") || taken.contains(&t) {
            continue;
        }
        let gdig = c.upg("kExtraGoldMined");
        rows.push((v0 - val(std::slice::from_ref(&t)), -gdig, t));
    }
    rows.sort_by(|a, b| {
        a.0.partial_cmp(&b.0)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal))
            .then(a.2.cmp(&b.2))
    });
    (rows.first().map(|r| r.2.clone()), rows)
}

/// layout.assign_staff: staff every Gold Mine, built or planned, without a worker in the save (want: {type: char}, else
/// pick_staff); that character stays home from the harvest. Returns the decisions (also logged).
pub fn assign_staff(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, want: &IndexMap<String, String>, log: &mut dyn FnMut(String)) -> Vec<String> {
    let mut staff = ctx.staff.borrow().clone();
    let mut taken: Vec<String> = staff.values().cloned().chain(launch.staff.iter().flatten().filter_map(|(_, c)| c.clone())).collect();
    let mut lines: Vec<String> = Vec::new();
    for b in unstaffed_mines(&ctx.town, l) {
        if staff.contains_key(&b.id) || launch.staff.as_ref().is_some_and(|s| s.contains_key(&b.id)) {
            continue;
        }
        let name = format!("{} #{}", ctx.gd.def(&b.ty).name.clone().unwrap_or_default(), b.id);
        let what = if b.planned { "planned" } else { "built, no worker in the save" };
        let mut ch = want.get(&b.ty).cloned().filter(|s| !s.is_empty());
        if let Some(c0) = ch.clone() {
            let ok = ctx.town.chars.iter().find(|x| x.ty == c0).map(|c| available_char(&ctx.town, c)).unwrap_or(false);
            if !ok {
                lines.push(format!("{} ({}): --staff {} is not an available character; picking instead", name, what, c0));
                ch = None;
            } else {
                lines.push(format!("{} ({}) staffed by {} (--staff); {} stays home from the harvest", name, what, c0, c0));
            }
        }
        if ch.is_none() {
            let unplanned: Vec<Bld> = l.iter().filter(|x| !x.planned).cloned().collect();
            let (c, rows) = pick_staff(ctx, &unplanned, tiles, launch, &taken);
            ch = c.clone();
            lines.push(match &c {
                Some(c) => format!(
                    "{} ({}) staffed by {} (harvest value each idle character's absence costs, gold equivalents per harvest: {})",
                    name,
                    what,
                    c,
                    rows.iter().map(|(loss, _, t)| format!("{} {}", t, py_fmt_f(*loss, 1))).collect::<Vec<_>>().join(", ")
                ),
                None => format!("{} ({}): no idle character to staff it: it mines 0 gold", name, what),
            });
        }
        if let Some(c) = ch {
            staff.insert(b.id, c.clone());
            taken.push(c);
        }
    }
    for l in &lines {
        log(l.clone());
    }
    if staff != *ctx.staff.borrow() {
        *ctx.staff.borrow_mut() = staff;
        ctx.clear_caches();
    }
    lines
}

// ---------------------------------------------------------------- best launch (--launch-only)

/// layout.best_launch: launch x, aim and worker order with the most harvest value on L as it stands.
#[allow(clippy::too_many_arguments)]
pub fn best_launch(
    ctx: &ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    launch: &Launch,
    step_tiles: f64,
    step_deg: f64,
    runs: Option<usize>,
    log: &mut dyn FnMut(String),
) -> (Launch, f64, f64) {
    let vv = values(ctx);
    let n = runs.unwrap_or_else(|| score_runs(ctx));
    let bmask = stage_mask(l, false);
    let stage = stage_of(l, &bmask);
    let field = field_for(ctx, l, tiles, &stage, launch);
    let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
    let model = stock_model(ctx, l, tiles, false);
    let mut packs: std::collections::HashMap<Vec<String>, crate::harvest::Pack> = Default::default();
    // always: a launch the game disables (red aim preview, rules::preview_red) is never chosen (layout.best_launch)
    let mut fb = crate::rules::FirstBounce::new(ctx, l, tiles, Some(&bmask));
    let mut val = |ln: &Launch| {
        if !fb.ok(&ctx.gd, l, ln) {
            return f64::NEG_INFINITY;
        }
        let crew = stage_crew(ctx, l, &bmask, ln);
        let key: Vec<String> = crew.iter().map(|w| w.ch.clone()).collect();
        let p = packs.entry(key).or_insert_with(|| pack(&field, &crew, None, ce, sm));
        let r = ensemble_stock(&field, &crew, (ln.x, ln.aim), &model, n, 0, ce, sm, Some(score_launches(ctx, ln, Some(n))), Some(p));
        value_of(&vv.0, &r.collected, r.bp, r.gold, true)
    };
    let xr = aim_launch_range(ctx, tiles);
    let given = full_launch(&ctx.town, launch);
    let v_given = val(&given); // the launch as it is: a player who does not move keeps it
    let cur = reachable_launch(&given, xr);
    let mut best = cur.clone();
    let mut bv = if cur == given { v_given } else { val(&cur) };
    let mut x = xr.0;
    while x <= xr.1 {
        for k in 0..(((AIM_MAX_DEG - AIM_MIN_DEG) / step_deg).trunc() as i64 + 1) {
            let a = radians(AIM_MIN_DEG + k as f64 * step_deg);
            let ln = Launch { x, aim: [cos(a), sin(a)], order: cur.order.clone(), staff: cur.staff.clone() };
            let v = val(&ln);
            if v > bv {
                best = ln;
                bv = v;
            }
        }
        x += step_tiles * TILE;
    }
    if ctx.wedge {
        // --wedge: the launches into a slot beside the launch line (wedge::entry_launches)
        for (x, aim) in crate::wedge::entry_launches(&field, tiles, xr) {
            let ln = Launch { x, aim, order: cur.order.clone(), staff: cur.staff.clone() };
            let v = val(&ln);
            if v > bv {
                best = ln;
                bv = v;
            }
        }
    }
    log(format!(
        "  grid: best {} at x {}, {} deg",
        py_fmt_f(bv, 1),
        py_fmt_f(best.x, 2),
        py_fmt_f(degrees(atan2(best.aim[1], best.aim[0])), 1)
    ));
    for (dx, dd) in [(0.1, 2.0), (0.04, 0.7)] {
        for _ in 0..3 {
            let a0 = atan2(best.aim[1], best.aim[0]);
            for ddx in [-dx, 0.0, dx] {
                for dda in [-dd, 0.0, dd] {
                    let a = (a0 + radians(dda)).max(radians(AIM_MIN_DEG)).min(radians(AIM_MAX_DEG));
                    let xx = (best.x + ddx).max(xr.0).min(xr.1);
                    let ln = Launch { x: xx, aim: [cos(a), sin(a)], order: best.order.clone(), staff: best.staff.clone() };
                    let v = val(&ln);
                    if v > bv {
                        best = ln;
                        bv = v;
                    }
                }
            }
        }
    }
    let mut order = best.order.clone().unwrap_or_default();
    let mut improved = true;
    while improved && order.len() > 1 {
        improved = false;
        for i in 0..order.len() {
            for j in i + 1..order.len() {
                let mut o = order.clone();
                o.swap(i, j);
                let ln = Launch { x: best.x, aim: best.aim, order: Some(o.clone()), staff: best.staff.clone() };
                let v = val(&ln);
                if v > bv {
                    best = ln;
                    bv = v;
                    order = o;
                    improved = true;
                }
            }
        }
    }
    (best, bv, v_given)
}

// ---------------------------------------------------------------- reports

#[derive(Clone, Debug)]
pub struct HarvestCheck {
    pub collected: IndexMap<String, f64>,
    pub bp: f64,
    pub gold: f64,
    pub bounces: Vec<f64>,
    pub took: Vec<f64>,
    pub hit: IndexMap<String, f64>,
    pub unreached_wheat: Vec<String>,
    pub planned: Vec<String>,
    pub runs: usize,
}

impl HarvestCheck {
    pub fn to_json(&self) -> Value {
        json!({"collected": self.collected, "bp": self.bp, "gold": self.gold, "bounces": self.bounces, "took": self.took,
               "hit": self.hit, "unreached_wheat": self.unreached_wheat, "planned": self.planned, "runs": self.runs})
    }
}

fn res_key(r: &str) -> String {
    match r {
        "kWheat" => "wheat",
        "kWood" => "wood",
        "kStone" => "stone",
        "kGem" => "crystal",
        "kGold" => "gold",
        other => other,
    }
    .to_string()
}

fn lab(ctx: &ScoreCtx, b: &Bld) -> String {
    format!("{}#{}", ctx.gd.def(&b.ty).name.clone().unwrap_or_default(), b.id)
}

/// layout.harvest_check: `runs` independent harvests (seed 7, unstratified launches, sampled stock).
#[allow(clippy::too_many_arguments)]
pub fn harvest_check(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, build_all: bool, runs: usize, seed: i64, mode: Option<AimMode>) -> HarvestCheck {
    let bmask = stage_mask(l, build_all);
    let stage = stage_of(l, &bmask);
    // the field of the mode checked: several runs, whatever the search scores on (one-run scoring: ScoreCtx.deterministic)
    // helper aim with one-run scoring: the check is the one exact run at the planned aim (4 Dec)
    let one = ctx.deterministic && mode.unwrap_or(ctx.aim.get()) == AimMode::Scripted;
    let runs = if one { 1 } else { runs };
    let field = with_runs(ctx, Some(runs), None, || with_aim(ctx, mode.unwrap_or(ctx.aim.get()), None, || field_for(ctx, l, tiles, &stage, launch)));
    let crew = stage_crew(ctx, l, &bmask, launch);
    let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
    // the stock of the mode checked (a hand-aim check from a helper ctx draws its stock; review of #167)
    let model = with_aim(ctx, mode.unwrap_or(ctx.aim.get()), None, || stock_model(ctx, l, tiles, build_all));
    let launches = if one { vec![(launch.x, launch.aim)] } else { with_runs(ctx, Some(runs), None, || aim_set(ctx, launch, runs, mode, seed, false)) };
    let p = pack(&field, &crew, None, ce, sm);
    let n = field.n;
    let mut hit = vec![0i64; n];
    let mut acc = HarvestCheck {
        collected: IndexMap::new(),
        bp: 0.0,
        gold: 0.0,
        bounces: vec![0.0; n],
        took: vec![0.0; n],
        hit: IndexMap::new(),
        unreached_wheat: vec![],
        planned: vec![],
        runs,
    };
    let mut held = vec![0i32; n];
    let mut sc = RunScratch::default();
    let rf = runs as f64;
    for (k, &(lx, [ax, ay])) in launches.iter().enumerate() {
        let mut rr = PyRandom::from_i64(seed * 1000 + k as i64 + 1);
        let stock = sample_stock(&model, if field.expected { None } else { Some(&mut rr) });
        for i in 0..n {
            held[i] = match stock.get(&i) {
                Some(v) => {
                    let t = v.trunc().max(0.0);
                    if t.is_finite() {
                        t as i64 as i32
                    } else {
                        0
                    }
                }
                None => p.held[i],
            };
        }
        let r = run_with(&p, lx, ax, ay, (seed * 1000 + k as i64) as u64, false, Some(&held), &mut sc);
        let mut bp_sum = 0.0;
        for i in 0..n {
            hit[i] += (r.bounces[i] > 0) as i64;
            acc.bounces[i] += r.bounces[i] as f64 / rf;
            if r.took[i] != 0 {
                acc.took[i] += r.took[i] as f64 / rf;
                let rr = res_key(field.res[i].as_deref().unwrap_or(""));
                *acc.collected.entry(rr).or_insert(0.0) += r.took[i] as f64 / rf;
            }
            bp_sum += r.bp[i] as f64;
        }
        acc.bp += bp_sum / rf;
        acc.gold += r.gold as f64 / rf;
    }
    for i in 0..n {
        if field.kind[i].is_some() && (field.res[i].is_some() || field.bp_state[i] != 0 || field.effect[i].is_some()) {
            acc.hit.insert(lab(ctx, &l[i]), py_round_to(hit[i] as f64 / rf, 2));
        }
    }
    acc.unreached_wheat = field.wheat.iter().filter(|&&i| hit[i] == 0).map(|&i| lab(ctx, &l[i])).collect();
    for (i, b) in l.iter().enumerate() {
        if !b.planned || !bit(&bmask, i) {
            continue;
        }
        let res = &field.res[i];
        let tail = if b.ty == "kGoldMine" {
            format!("{} gold", py_fmt_f(acc.gold, 1))
        } else if let Some(r) = res {
            format!("{} {} taken", py_fmt_f(acc.took[i], 2), res_key(r))
        } else {
            "no yield".into()
        };
        acc.planned.push(format!("{}: {} bounces, {}", lab(ctx, b), py_fmt_f(acc.bounces[i], 1), tail));
    }
    acc
}

/// layout.turned: the launch with the aim turned by deg degrees.
pub fn turned(launch: &Launch, deg: f64) -> Launch {
    let a = atan2(launch.aim[1], launch.aim[0]) + radians(deg);
    Launch { x: launch.x, aim: [cos(a), sin(a)], order: launch.order.clone(), staff: launch.staff.clone() }
}

/// layout.aim_sensitivity.
#[allow(clippy::type_complexity)]
pub fn aim_sensitivity(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, build_all: bool, runs: usize) -> (Vec<(f64, f64)>, Vec<(f64, f64)>) {
    let off = [-8.0, -6.0, -4.0, -2.0, 0.0, 2.0, 4.0, 6.0, 8.0]
        .iter()
        .map(|&d| (d, harvest_value(ctx, l, tiles, launch, aim_set(ctx, &turned(launch, d), runs, Some(AimMode::Scripted), 3, true), build_all)))
        .collect();
    let spread = [2.0, 4.0, 6.0, 8.0]
        .iter()
        .map(|&w| {
            let ls = aim_launches((launch.x, launch.aim), runs, AimSpec { deg: w, x: 0.5 * TILE, dist: Dist::Uniform }, 3, true);
            (w, harvest_value(ctx, l, tiles, launch, ls, build_all))
        })
        .collect();
    (off, spread)
}

fn bbox(gd: &crate::gamedata::GameData, b: &Bld) -> (i64, i64, i64, i64) {
    let cs = cells_of(gd, b);
    (
        cs.iter().map(|c| c.0).min().unwrap(),
        cs.iter().map(|c| c.1).min().unwrap(),
        cs.iter().map(|c| c.0).max().unwrap(),
        cs.iter().map(|c| c.1).max().unwrap(),
    )
}

fn pct0(v: f64) -> String {
    py_fmt_f(v * 100.0, 0) + "%"
}

#[derive(Clone, Debug)]
pub struct FarPoint {
    pub world: [f64; 2],
    pub tile: [f64; 2],
    pub landmark: String,
    pub dist_world: f64,
    pub dist_tiles: f64,
    pub deg_per_tile: f64,
    pub deg_per_10px: f64,
    pub first_dist_tiles: Option<f64>,
    pub first_deg_per_tile: Option<f64>,
    pub first_deg_per_10px: Option<f64>,
    pub px_per_tile: f64,
}

impl FarPoint {
    pub fn to_json(&self) -> Value {
        json!({"world": self.world, "tile": self.tile, "landmark": self.landmark, "dist_world": self.dist_world,
               "dist_tiles": self.dist_tiles, "deg_per_tile": self.deg_per_tile, "deg_per_10px": self.deg_per_10px,
               "first_dist_tiles": self.first_dist_tiles, "first_deg_per_tile": self.first_deg_per_tile,
               "first_deg_per_10px": self.first_deg_per_10px, "px_per_tile": self.px_per_tile})
    }
}

#[derive(Clone, Debug)]
pub struct Landmark {
    pub stand: String,
    pub target: String,
    pub angle_deg: f64,
    pub window_deg: [f64; 2],
    pub then: Vec<String>,
    /// Where to put the cursor: the farthest point of the aim line on the town (layout.aim_far_point).
    pub far: Option<FarPoint>,
}

impl Landmark {
    pub fn to_json(&self) -> Value {
        json!({"stand": self.stand, "target": self.target, "angle_deg": self.angle_deg, "window_deg": self.window_deg, "then": self.then,
               "far": self.far.as_ref().map(|f| f.to_json())})
    }
}

/// layout.PX_PER_TILE: screen pixels per tile in the harvest view (2560 x 1509 game monitor).
pub const PX_PER_TILE: f64 = 78.0;

/// layout._bld_label: 'on <name> #id', or '<d> tiles <side> (of) <name> #id', for the point at tile coordinates (cx, cy).
fn bld_label(ctx: &ScoreCtx, b: &Bld, cx: f64, cy: f64) -> String {
    let gd = &*ctx.gd;
    let name = gd.def(&b.ty).name.clone().unwrap_or_default();
    let (fx, fy) = ((cx + 0.5).floor() as i64, (cy + 0.5).floor() as i64);
    if cells_of(gd, b).iter().any(|&(x, y)| x == fx && y == fy) {
        return format!("on {} #{}", name, b.id);
    }
    let (bx0, by0, bx1, by1) = bbox(gd, b);
    let (bx0, by0, bx1, by1) = (bx0 as f64, by0 as f64, bx1 as f64, by1 as f64);
    let dx = if bx0 - 0.5 <= cx && cx <= bx1 + 0.5 {
        0.0
    } else if cx > bx1 {
        cx - bx1 - 0.5
    } else {
        cx - bx0 + 0.5
    };
    let dy = if by0 - 0.5 <= cy && cy <= by1 + 0.5 {
        0.0
    } else if cy > by1 {
        cy - by1 - 0.5
    } else {
        cy - by0 + 0.5
    };
    let v = if dy > 0.0 {
        "above"
    } else if dy < 0.0 {
        "below"
    } else {
        ""
    };
    let h = if dx > 0.0 {
        "right"
    } else if dx < 0.0 {
        "left"
    } else {
        ""
    };
    let side = format!("{} {}", v, h).trim().to_string();
    format!("{} tiles {}{} {} #{}", py_fmt_f(py_hypot(dx, dy), 1), side, if h.is_empty() { "" } else { " of" }, name, b.id)
}

/// layout.aim_far_point: the farthest point of the aim line (from the player) on an owned tile before the line leaves
/// the town's bounding box, the building it is on or nearest to, and the angle a 1-tile and a 10-pixel cursor error
/// cause there and at the first-hit point.
#[allow(clippy::too_many_arguments)]
pub fn aim_far_point(
    ctx: &ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    launch: &Launch,
    bmask: &[u32],
    player_y: f64,
    first_pt: Option<(f64, f64)>,
    step: f64,
) -> Option<FarPoint> {
    let x0 = launch.x;
    let [ax, ay] = launch.aim;
    let nrm = (ax * ax + ay * ay).sqrt();
    let (dx, dy) = (ax / nrm, ay / nrm);
    let (mut minx, mut maxx, mut maxy) = (f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for &k in tiles {
        minx = minx.min(tx(k) as f64);
        maxx = maxx.max(tx(k) as f64);
        maxy = maxy.max(ty(k) as f64);
    }
    let (wx0, wx1, wy1) = ((minx - 0.5) * TILE, (maxx + 0.5) * TILE, (maxy + 0.5) * TILE);
    let mut best: Option<(f64, f64, f64)> = None;
    let mut k: i64 = 0;
    loop {
        let t = k as f64 * step;
        let px = x0 + dx * t;
        let py = player_y + dy * t;
        if px < wx0 || px > wx1 || py > wy1 || py < player_y - 1e-9 {
            break;
        }
        if tiles.contains(&tkey((px / TILE + 0.5).floor() as i64, (py / TILE + 0.5).floor() as i64)) {
            best = Some((t, px, py));
        }
        k += 1;
    }
    let (t, px, py) = best?;
    let (cx, cy) = (px / TILE, py / TILE);
    let built: Vec<&Bld> = l.iter().enumerate().filter(|(i, _)| bit(bmask, *i)).map(|(_, b)| b).collect();
    let mut lm = "on an empty tile".to_string();
    if !built.is_empty() {
        let dist = |b: &Bld| cells_of(&ctx.gd, b).iter().map(|&(x, y)| py_hypot(x as f64 - cx, y as f64 - cy)).fold(f64::INFINITY, f64::min);
        let mut bb = built[0];
        let mut bd = dist(bb);
        for b in &built[1..] {
            let d = dist(b);
            if d < bd || (d == bd && b.id < bb.id) {
                bb = b;
                bd = d;
            }
        }
        lm = bld_label(ctx, bb, cx, cy);
    }
    let ppt = ctx.px_per_tile.filter(|v| *v != 0.0 && !v.is_nan()).unwrap_or(PX_PER_TILE);
    let deg = |off: f64, d: f64| if d > 0.0 { degrees(atan2(off, d)) } else { 90.0 };
    let d1 = first_pt.map(|(fx, fy)| py_hypot(fx - x0, fy - player_y));
    Some(FarPoint {
        world: [py_round_to(px, 3), py_round_to(py, 3)],
        tile: [py_round_to(cx, 2), py_round_to(cy, 2)],
        landmark: lm,
        dist_world: py_round_to(t, 3),
        dist_tiles: py_round_to(t / TILE, 2),
        deg_per_tile: py_round_to(deg(TILE, t), 3),
        deg_per_10px: py_round_to(deg((10.0 * TILE) / ppt, t), 3),
        first_dist_tiles: d1.map(|d| py_round_to(d / TILE, 2)),
        first_deg_per_tile: d1.map(|d| py_round_to(deg(TILE, d), 3)),
        first_deg_per_10px: d1.map(|d| py_round_to(deg((10.0 * TILE) / ppt, d), 3)),
        px_per_tile: ppt,
    })
}

/// layout.aim_landmark: where to stand and what the aim preview line must touch, plus the angle window.
pub fn aim_landmark(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, build_all: bool) -> (String, Landmark) {
    let gd = &*ctx.gd;
    let bmask = stage_mask(l, build_all);
    let stage = stage_of(l, &bmask);
    let field = field_for(ctx, l, tiles, &stage, launch);
    let crew = stage_crew(ctx, l, &bmask, launch);
    let p = pack(&field, &crew[..crew.len().min(1)], None, 0.0, 1.0);
    let alive0 = alive_of(&p);
    let x = launch.x;
    let y = p.player_y;
    let first = |aim_deg: f64| -> Option<(i32, &'static str, f64, f64)> {
        let a = radians(aim_deg);
        let h = raycast_pack(&p, &alive0, x, y, cos(a), sin(a), 1e9)?;
        let (th, nx, ny, sh) = h;
        let face = if ny < -0.5 {
            "bottom"
        } else if ny > 0.5 {
            "top"
        } else if nx < 0.0 {
            "left"
        } else {
            "right"
        };
        Some((sh, face, x + cos(a) * th, y + sin(a) * th))
    };
    let ang = degrees(atan2(launch.aim[1], launch.aim[0]));
    let f0 = first(ang);
    let y0 = tiles.iter().map(|&k| ty(k)).min().unwrap_or(0);
    let col = x / TILE;
    let cell = tkey((col + 0.5).floor() as i64, y0);
    let under: Vec<&Bld> =
        l.iter().enumerate().filter(|(i, b)| bit(&bmask, *i) && cells_of(gd, b).iter().any(|&(cx, cy)| tkey(cx, cy) == cell)).map(|(_, b)| b).collect();
    let stand = if let Some(u) = under.first() {
        let (bx0, _, bx1, _) = bbox(gd, u);
        format!(
            "under {} #{}, {} of the way from its left edge to its right edge",
            gd.def(&u.ty).name.clone().unwrap_or_default(),
            u.id,
            pct0((col - (bx0 as f64 - 0.5)) / (bx1 - bx0 + 1) as f64)
        )
    } else {
        "under an empty bottom-row tile".into()
    };
    let mut lo = 0.0f64;
    let mut hi = 0.0f64;
    let target;
    if let Some(f0) = f0 {
        let same = |r: Option<(i32, &'static str, f64, f64)>| matches!(r, Some(r) if r.0 == f0.0 && r.1 == f0.1);
        while lo > -15.0 && same(first(ang + lo - 0.1)) {
            lo -= 0.1;
        }
        while hi < 15.0 && same(first(ang + hi + 0.1)) {
            hi += 0.1;
        }
        let (sh, face, hx, hy) = f0;
        if sh >= 0 {
            let b = &l[sh as usize];
            let (bx0, by0, bx1, by1) = bbox(gd, b);
            let (frac, end) = if face == "bottom" || face == "top" {
                ((hx / TILE - (bx0 as f64 - 0.5)) / (bx1 - bx0 + 1) as f64, "left")
            } else {
                ((hy / TILE - (by0 as f64 - 0.5)) / (by1 - by0 + 1) as f64, "bottom")
            };
            target = format!(
                "{} #{} on its {} face, {} of the way from its {} end",
                gd.def(&b.ty).name.clone().unwrap_or_default(),
                b.id,
                face,
                pct0(frac),
                end
            );
        } else {
            target = if sh != BOTTOM { "the town wall".into() } else { "the bottom edge".into() };
        }
    } else {
        target = "nothing".into();
    }
    let names: std::collections::HashMap<String, String> = l
        .iter()
        .map(|b| (format!("{}#{}", b.ty, b.id), format!("{} #{}", gd.def(&b.ty).name.clone().unwrap_or_default(), b.id)))
        .collect();
    let nxt: Vec<String> = first_hits(&field, &crew, (launch.x, launch.aim), None, 3)
        .into_iter()
        .map(|h| names.get(&h).cloned().unwrap_or_else(|| if h == "wall" || h == "bottom" { format!("the {}", h) } else { h }))
        .collect();
    let wlo = if lo <= -15.0 { "more than 15 degrees".to_string() } else { format!("{} degrees", py_fmt_f(-lo, 1)) };
    let whi = if hi >= 15.0 { "more than 15 degrees".to_string() } else { format!("{} degrees", py_fmt_f(hi, 1)) };
    let then: Vec<String> = nxt.iter().skip(1).cloned().collect();
    let then_txt = if then.is_empty() { "nothing more".to_string() } else { then.join(", then ") };
    let far = aim_far_point(ctx, l, tiles, launch, &bmask, y, f0.map(|f| (f.2, f.3)), 0.01);
    let mut text = format!(
        "Stand at x {} world units (tile column {}), {}. Aim {} degrees (0 = right, 90 = straight up): the aim preview line first touches {}. The first worker then hits {}. The aim can be off by {} clockwise and {} anticlockwise and still first touch that same face.",
        py_fmt_f(x, 2),
        py_fmt_f(col, 2),
        stand,
        py_fmt_f(ang, 1),
        target,
        then_txt,
        wlo,
        whi
    );
    if let Some(far) = &far {
        text += &format!(
            " Put the cursor far along the line, at tile ({}, {}), {}: {} tiles from the player, where a 10-pixel cursor slip turns the aim {} degrees{}",
            py_fmt_f(far.tile[0], 1),
            py_fmt_f(far.tile[1], 1),
            far.landmark,
            py_fmt_f(far.dist_tiles, 1),
            py_fmt_f(far.deg_per_10px, 2),
            match far.first_deg_per_10px {
                Some(v) => format!(" (at the first-hit point {} degrees).", py_fmt_f(v, 2)),
                None => ".".to_string(),
            }
        );
    }
    (text, Landmark { stand, target, angle_deg: ang, window_deg: [py_round_to(lo, 1), py_round_to(hi, 1)], then, far })
}

/// layout.launch_info: the launch as it is set in the game (rounded).
pub fn launch_info(ctx: &ScoreCtx, launch: &Launch) -> Value {
    let order = match &launch.order {
        Some(o) if !o.is_empty() => o.clone(),
        _ => ctx.town.char_worker_order.clone(),
    };
    json!({
        "x_world": py_round_to(launch.x, 3), "x_tile": py_round_to(launch.x / TILE, 2),
        "aim": [py_round_to(launch.aim[0], 4), py_round_to(launch.aim[1], 4)],
        "angle_deg": py_round_to(degrees(atan2(launch.aim[1], launch.aim[0])), 1), "order": order,
    })
}

/// layout.launch_exact: the launch at full precision for the helper.
pub fn launch_exact(ctx: &ScoreCtx, tiles: &Tiles, launch: &Launch) -> Value {
    let y0 = tiles.iter().map(|&k| ty(k)).min().unwrap_or(0);
    json!({
        "x_world": launch.x, "aim": [launch.aim[0], launch.aim[1]], "angle_deg": degrees(atan2(launch.aim[1], launch.aim[0])),
        "player_y_world": (y0 - 1) as f64 * TILE + 0.28125, "order": launch_info(ctx, launch)["order"].clone(),
    })
}

pub struct AimReport {
    pub landmark: Landmark,
    pub text: String,
    pub offset_value: Vec<(f64, f64)>,
    pub spread_value: Vec<(f64, f64)>,
    pub markdown: String,
}

impl AimReport {
    pub fn to_json(&self) -> Value {
        json!({"landmark": self.landmark.to_json(), "text": self.text,
               "offset_value": self.offset_value.iter().map(|(a, b)| json!([a, b])).collect::<Vec<_>>(),
               "spread_value": self.spread_value.iter().map(|(a, b)| json!([a, b])).collect::<Vec<_>>(),
               "markdown": self.markdown})
    }
}

/// layout.aim_report: exact launch, landmark instruction and sensitivity tables.
pub fn aim_report(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, build_all: bool) -> AimReport {
    let (text, data) = aim_landmark(ctx, l, tiles, launch, build_all);
    let (off, spread) = aim_sensitivity(ctx, l, tiles, launch, build_all, 24);
    let v0 = off.iter().find(|(d, _)| *d == 0.0).unwrap().1;
    let sgn = |d: f64| format!("{}{}", if d >= 0.0 { "+" } else { "" }, crate::py::js_num(d));
    let info = launch_info(ctx, launch);
    let order_repr = format!(
        "[{}]",
        info["order"].as_array().unwrap().iter().map(|o| format!("'{}'", o.as_str().unwrap_or(""))).collect::<Vec<_>>().join(", ")
    );
    let lines = [
        String::new(),
        "## Aim".into(),
        String::new(),
        format!(
            "Exact launch (scripted, for the helper): x {} world units, angle {} degrees, aim vector ({}, {}), worker order {}. The game keeps it for the next harvest (MetaSaveData.LastHarvestX / LastHarvestAim).",
            py_fmt_f(launch.x, 4),
            py_fmt_f(degrees(atan2(launch.aim[1], launch.aim[0])), 3),
            py_fmt_f(launch.aim[0], 5),
            py_fmt_f(launch.aim[1], 5),
            order_repr
        ),
        String::new(),
        format!("By eye: {}", text),
        String::new(),
    ];
    let mut lines: Vec<String> = lines.to_vec();
    if let Some(far) = data.far.as_ref().filter(|f| f.first_dist_tiles.is_some()) {
        lines.push(format!(
            "Cursor target: tile ({}, {}), world ({}, {}), {}, {} tiles along the line. A cursor error of 1 tile turns the aim {} degrees there and {} at the first-hit point ({} tiles); 10 pixels (at {} px per tile): {} against {} degrees.",
            py_fmt_f(far.tile[0], 1),
            py_fmt_f(far.tile[1], 1),
            py_fmt_f(far.world[0], 2),
            py_fmt_f(far.world[1], 2),
            far.landmark,
            py_fmt_f(far.dist_tiles, 1),
            py_fmt_f(far.deg_per_tile, 2),
            py_fmt_f(far.first_deg_per_tile.unwrap(), 2),
            py_fmt_f(far.first_dist_tiles.unwrap(), 1),
            py_fmt_g(far.px_per_tile, 6),
            py_fmt_f(far.deg_per_10px, 2),
            py_fmt_f(far.first_deg_per_10px.unwrap(), 2)
        ));
        lines.push(String::new());
    }
    lines.extend([
        format!("| aim off by (degrees) | {} |", off.iter().map(|(d, _)| sgn(*d)).collect::<Vec<_>>().join(" | ")),
        format!("|---|{}", "---|".repeat(off.len())),
        format!("| value of one harvest (gold equivalents) | {} |", off.iter().map(|(_, v)| py_fmt_f(*v, 0)).collect::<Vec<_>>().join(" | ")),
        format!(
            "| share of the exact aim | {} |",
            off.iter().map(|(_, v)| if v0 != 0.0 && !v0.is_nan() { pct0(v / v0) } else { "-".into() }).collect::<Vec<_>>().join(" | ")
        ),
        String::new(),
        format!(
            "| human spread, uniform +- (degrees; x +- half a tile) | {} |",
            spread.iter().map(|(w, _)| crate::py::js_num(*w)).collect::<Vec<_>>().join(" | ")
        ),
        format!("|---|{}", "---|".repeat(spread.len())),
        format!("| mean value of one harvest | {} |", spread.iter().map(|(_, v)| py_fmt_f(*v, 0)).collect::<Vec<_>>().join(" | ")),
    ]);
    AimReport { landmark: data, text, offset_value: off, spread_value: spread, markdown: lines.join("\n") + "\n" }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hand_aim_keeps_to_the_walkable_x_only_when_the_player_walks_to_the_launch() {
        use crate::gamedata::GameData;
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::town::Town;
        use std::path::PathBuf;
        use std::sync::Arc;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (Ok(g), Ok(sv)) = (
            std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")),
            std::fs::read_to_string(repo.join("data/fixtures/bench/town-1819.json")),
        ) else {
            return;
        };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let row = launch_range(&tiles);
        assert!(row.0 < WALK_X.0 && row.1 > WALK_X.1, "town-1819's bottom row is wider than the walkable x: {row:?}");
        let range = |aim, walk| {
            let o = ScoreOpts { aim: Some(aim), walk_to_launch: walk, ..Default::default() };
            aim_launch_range(&ctx_for(gd.clone(), town.clone(), &o), &tiles)
        };
        // a written launch (the helper, the site's new save): the whole row, by hand too (the game starts the harvest
        // there and only a walked step clamps it; the 4 Dec 05:46 cursor-aimed launch fired from x 9.93)
        assert_eq!(range(AimMode::Human, false), row);
        assert_eq!(range(AimMode::Scripted, false), row);
        assert_eq!(range(AimMode::Scripted, true), row);
        // nothing writes the launch: the player walks there, so only the walkable x
        assert_eq!(range(AimMode::Human, true), WALK_X);
    }

    #[test]
    fn reachable_launch_keeps_what_is_reachable_and_clamps_the_rest() {
        let ok = Launch { x: 18.98130226135254, aim: [0.9053872227668762, 0.42458686232566833], order: None, staff: None };
        assert_eq!(reachable_launch(&ok, WALK_X), ok);
        let deg = |l: &Launch| degrees(atan2(l.aim[1], l.aim[0]));
        // the far left of the bottom row, written through the save on 2 December: not walkable
        let l = reachable_launch(&Launch { x: 13.317, aim: [cos(radians(113.0)), sin(radians(113.0))], order: None, staff: None }, WALK_X);
        assert!(l.x == WALK_X.0 && (deg(&l) - 113.0).abs() < 1e-9);
        for (a, want) in [(12.0, 20.0), (168.0, 160.0), (20.0, 20.0)] {
            let l = reachable_launch(&Launch { x: 30.0, aim: [cos(radians(a)), sin(radians(a))], order: None, staff: None }, WALK_X);
            assert!(l.x == WALK_X.1 && (deg(&l) - want).abs() < 1e-9, "{a}: {}", deg(&l));
        }
    }
}

// ---------------------------------------------------------------- paths (the search's path-aware moves)

/// What the one exact run of a layout does, for the search's path-aware moves (search.rs PATH moves): how often the
/// workers' paths cross each cell, which resource tiles still hold stock after the harvest, which Gold Mines stay
/// below their 100 paying hits, and which buildings end a worker's useful path (it returns early after hitting it, or
/// it is held there bouncing with nothing to take until the clock ends it).
#[derive(Clone, Debug, Default)]
pub struct PathInfo {
    /// (x, y, crossings), most crossed first (straight legs between bounces, sampled a quarter tile apart)
    pub busy: Vec<(i64, i64, i32)>,
    /// layout indices: resource tiles holding stock after the harvest, and Gold Mines below 100 hits (in stage)
    pub short: Vec<usize>,
    /// layout indices of the buildings a worker's path dead-ends on
    pub dead_end: Vec<usize>,
    /// per layout index: no resource and not a Gold Mine (a swap partner the move may put on a busy cell)
    pub plain: Vec<bool>,
    /// layout indices of the wood and stone tiles a worker hit last before it left the town. A worker with Pierce Wood /
    /// Pierce Stone is moved the rest of its frame step through the tile it pierces (harvest.rs: `!bounce`), and in an
    /// edge row or column that step ends inside the town wall, which no longer stops it (the game's traces of 5 and
    /// 6 Dec: 2 to 6 of 17 workers a harvest, each a piercing one, each after a tile on the edge).
    pub exits: Vec<usize>,
    /// per layout index: a wood or stone tile (what a piercing worker goes through)
    pub pierced: Vec<bool>,
}

/// The seconds a worker must go on hitting without a take for its path to count as held (dead-ended) there.
pub const HELD_SECS: f64 = 5.0;

/// PathInfo of layout `l` at `launch`: the score's one exact run (det(), draw 0; with the town tick when the score has
/// it), traced. None outside one-run scoring.
pub fn path_info(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<PathInfo> {
    if !ctx.det() || ctx.draw.get() != 0 || !sim_mode(ctx) {
        return None;
    }
    let bmask = stage_mask(l, false);
    let stage = stage_of(l, &bmask);
    let field = field_for(ctx, l, tiles, &stage, launch);
    let crew = stage_crew(ctx, l, &bmask, launch);
    let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
    let model = stock_model(ctx, l, tiles, false);
    let stock = sample_stock(&model, None);
    let p = tick_pack(ctx, l, &stage, &field, &crew, ce, sm, false).unwrap_or_else(|| pack(&field, &crew, None, ce, sm));
    let held: Vec<i32> = (0..field.n).map(|i| stock.get(&i).map(|v| v.trunc().max(0.0) as i32).unwrap_or(p.held[i])).collect();
    let (lx, [ax, ay]) = score_launches(ctx, launch, Some(1))[0];
    let mut sc = RunScratch::default();
    sc.log = Some(Vec::new());
    let r = crate::harvest::run_full(&p, lx, ax, ay, 0, false, Some(&held), &mut sc, None, None);
    let log = sc.log.take().unwrap_or_default();
    let n = field.n;
    let nw = r.ends.len();
    let mut last_at: Vec<Option<(f64, f64)>> = vec![None; nw];
    let mut cross: rustc_hash::FxHashMap<(i64, i64), i32> = rustc_hash::FxHashMap::default();
    // per worker: its last hit building, its last take's time, and its hits per building since that take
    let mut last_hit: Vec<i32> = vec![-1; nw];
    let mut last_take: Vec<f64> = vec![0.0; nw];
    let mut since: Vec<rustc_hash::FxHashMap<usize, i32>> = vec![Default::default(); nw];
    for e in &log {
        let w = e.w;
        if w < 0 || w as usize >= nw {
            continue;
        }
        let w = w as usize;
        match e.kind {
            1 if e.s >= 0 && (e.s as usize) < n => {
                last_hit[w] = e.s;
                *since[w].entry(e.s as usize).or_insert(0) += 1;
            }
            4 => {
                last_take[w] = e.t;
                since[w].clear();
            }
            2 => {
                if let Some((x0, y0)) = last_at[w] {
                    let (dx, dy) = (e.a - x0, e.b - y0);
                    let steps = (((dx * dx + dy * dy).sqrt() / (TILE * 0.25)).ceil() as i64).max(1);
                    let mut prev = (i64::MIN, i64::MIN);
                    for k in 0..=steps {
                        let f = k as f64 / steps as f64;
                        let c = (((x0 + dx * f) / TILE + 0.5).floor() as i64, ((y0 + dy * f) / TILE + 0.5).floor() as i64);
                        if c != prev {
                            *cross.entry(c).or_insert(0) += 1;
                            prev = c;
                        }
                    }
                }
                last_at[w] = Some((e.a, e.b));
            }
            _ => {}
        }
    }
    let mut busy: Vec<(i64, i64, i32)> = cross.into_iter().filter(|(c, _)| tiles.contains(&tkey(c.0, c.1))).map(|(c, k)| (c.0, c.1, k)).collect();
    busy.sort_by(|a, b| b.2.cmp(&a.2).then(a.0.cmp(&b.0)).then(a.1.cmp(&b.1)));
    let regrown = |i: usize| r.regrown.get(i).copied().unwrap_or(0);
    let ttook = |i: usize| r.ttook.get(i).copied().unwrap_or(0);
    let mut short = Vec::new();
    for i in 0..n {
        if !stage[i] {
            continue;
        }
        if l[i].ty == "kGoldMine" {
            if r.bounces[i] < 100 {
                short.push(i);
            }
        } else if field.res[i].as_deref().map(|x| x != "kGold").unwrap_or(false) && held[i] + regrown(i) - r.took[i] - ttook(i) > 0 {
            short.push(i);
        }
    }
    let pierced: Vec<bool> = (0..n).map(|i| matches!(field.res[i].as_deref(), Some("kWood") | Some("kStone"))).collect();
    let mut exits = Vec::new();
    let mut dead_end = Vec::new();
    for w in 0..nw {
        let end = r.ends[w];
        if end < 0.0 && last_hit[w] >= 0 {
            if pierced[last_hit[w] as usize] {
                exits.push(last_hit[w] as usize);
            }
            dead_end.push(last_hit[w] as usize); // returned before the clock: the last building it hit sent it out
        } else if end.abs() - last_take[w] > HELD_SECS {
            // held: the building it hit most since its last take
            if let Some((&b, _)) = since[w].iter().max_by(|a, b| a.1.cmp(b.1).then(b.0.cmp(a.0))) {
                dead_end.push(b);
            }
        }
    }
    dead_end.sort_unstable();
    dead_end.dedup();
    let plain = (0..n).map(|i| field.res[i].is_none() && l[i].ty != "kGoldMine").collect();
    exits.sort_unstable();
    exits.dedup();
    Some(PathInfo { busy, short, dead_end, plain, exits, pierced })
}

/// The `n` harvests after the coming one (bxp rescore next_harvests; the final pick's near tie, layout.py
/// next_harvest_scores, and the website's: onesearch2): each one exact run at the stock the one before leaves, projected
/// 600 world s on (the harvest refresh), the town's idle tick included. `c`: a one-run context at the coming harvest's
/// stock (launch_stock); `h0`: that harvest (its total_score's). Empty without a launch stock or one-run scoring. The
/// context's stock and timers are as before when it returns.
pub fn next_harvests(c: &mut ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, h0: &crate::harvest::Ensemble, n: usize) -> Vec<f64> {
    let mut next: Vec<f64> = Vec::new();
    let Some(ls0) = c.launch_stock.clone().filter(|_| n > 0 && c.det()) else { return next };
    let (saved_stock, saved_timers) = (c.launch_stock.clone(), c.tick_timers.clone());
    let town = c.town.clone();
    let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
    let plan = crate::towntick::idle_plan(&c.gd, l, &town, Some(&stage), &std::collections::BTreeMap::new());
    let mut cur: std::collections::HashMap<i64, i32> = ls0.iter().map(|(k, v)| (*k, *v)).collect();
    let mut took: Vec<f64> = h0.took.clone();
    let mut trun = h0.town.clone();
    for _ in 0..n {
        // the stock the harvest left (the workers' take; with the town ticking in flight also the town's take and
        // regrowth), the timers where the flight left them, then the rest of the 600 s from the launch (the refresh
        // counts from the launch)
        let mut st = crate::towntick::TownTimers::from_save(&plan, l, &town);
        for t in &plan.tiles {
            let h = cur.get(&l[t.i].id).copied().unwrap_or(st.held[t.i]);
            let (tt, rg) = trun.as_ref().map(|x| (x.ttook[t.i], x.regrown[t.i])).unwrap_or((0, 0));
            st.held[t.i] = (h - took.get(t.i).copied().unwrap_or(0.0).round() as i32 - tt + rg).max(0);
        }
        let rest = match trun.as_ref() {
            Some(x) if x.timer_end.len() == st.timer.len() => {
                st.timer = x.timer_end.clone();
                (600 - x.ticks as i64).max(0)
            }
            _ => 600,
        };
        crate::towntick::project(&plan, &mut st, rest, 0);
        cur = plan.tiles.iter().map(|t| (l[t.i].id, st.held[t.i])).collect();
        c.launch_stock = Some(std::sync::Arc::new(cur.iter().map(|(k, v)| (*k, *v)).collect()));
        if c.tick_timers.is_some() {
            c.tick_timers = Some(std::sync::Arc::new(l.iter().enumerate().map(|(i, b)| (b.id, st.timer[i])).collect()));
        }
        c.clear_caches();
        let (v, r, _) = crate::score::total_score(c, l, tiles, base, launch);
        next.push(v);
        let Some(h) = r.harvest.as_ref() else { break };
        took = h.took.clone();
        trun = h.town.clone();
    }
    c.launch_stock = saved_stock;
    c.tick_timers = saved_timers;
    c.clear_caches();
    next
}
