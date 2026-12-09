//! The contract's scoring entry points (web/engine/src/layout.ts): score, relations, search, harvest_view,
//! aim_view, launch_only, fastcheck, over a Town and a Layout with layout.py's options.

use crate::bits::bit;
use crate::economy::{Goal, HarvestModel, Values};
use crate::fastscore::FastScore;
use crate::gamedata::GameData;
use crate::geometry::{centre, first_hit, is_valid, occupancy, place_free, range_world, tx, ty, Bld, Hit, Tiles};
use crate::harvest::{sample_stock, simulate, stock_from_save, town_bonuses, AimMode, Dist, Field, RunEvent, BOTTOM};
use crate::rng::Rng;
use crate::score::{build_start, make_ctx, moved, relations, repair_info, total_score, CtxOpts, Rel, ScoreCtx, StartOpts, VArg, LABELS};
use crate::search::{anneal, screen_set, AnnealOpts, AnnealProgress, Scorer, Screen, Tune};
use crate::sim::{
    aim_report, assign_staff, aim_launch_range, full_launch, harvest_check, launch_exact, launch_info, launch_move, reachable_launch, score_runs, sim_mode,
    stage_crew, stock_model, unstaffed_mines, with_aim,
};
use crate::town::{Launch, Layout, Plan, Town};
use indexmap::IndexMap;
use serde_json::{json, Map, Value};
use std::collections::BTreeMap;
use std::sync::Arc;

/// layout.py's options (docs/contracts.md ScoreOpts).
#[derive(Clone, Debug, Default)]
pub struct ScoreOpts {
    pub scaffold: Vec<i64>,
    pub planned: Vec<String>,
    pub extra_chunks: Vec<(i64, i64)>,
    pub no_reserve: bool,
    pub lookahead_levels: Option<f64>,
    pub harvests_per_hour: Option<f64>,
    /// The scripted helper loop's harvest cycle in seconds (contract harvestCycleSecs; score::CtxOpts::harvest_cycle_s).
    pub harvest_cycle_s: Option<f64>,
    /// What the player is saving for (layout.py --goal) and its value multiplier (--goal-weight, default 4).
    pub goal: Option<Goal>,
    pub goal_weight: Option<f64>,
    /// Build first (layout.py --site-min-bp): build points each build site should get per simulated harvest (0: off).
    pub site_min_bp: Option<f64>,
    pub values: Option<Values>,
    pub start_from: Option<Plan>,
    pub launch: Option<Launch>,
    pub save_launch: Option<Launch>,
    pub harvest_model: Option<HarvestModel>,
    pub harvest_runs: Option<usize>,
    pub aim: Option<AimMode>,
    pub aim_deg: Option<f64>,
    pub aim_x_tiles: Option<f64>,
    pub aim_dist: Option<Dist>,
    pub staff: Option<BTreeMap<i64, String>>,
    pub staff_types: IndexMap<String, String>,
    /// The search may change who works the Gold Mines (staffing.rs). Default false.
    pub staff_moves: bool,
    /// Who works each building (a search result's `staffing`), scored instead of the save's workers.
    pub staffing: Option<crate::town::Staff>,
    pub wheat_touch: Option<f64>,
    /// --fps / --frame-jitter / --frame-double / --frame-triple (JSON fps, frameJitter, frameDouble, frameTriple): the
    /// player's frame rate, frame time spread and share of 2x / 3x frames.
    pub fps: Option<f64>,
    /// --frame-dt (JSON frameDt): a fixed frame time in seconds (ScoreCtx.frame_dt)
    pub frame_dt: Option<f64>,
    pub frame_jitter: Option<f64>,
    /// --pocket-guard (JSON pocketGuard): the search's pocket guard (ScoreCtx.pocket_guard; layout.py's CONF opts).
    pub pocket_guard: bool,
    /// --wedge (JSON wedge): the wedge prototype (ScoreCtx.wedge).
    pub wedge: bool,
    /// --walk-to-launch (JSON walkToLaunch): nothing writes the launch, the player walks to it (ScoreCtx.walk_to_launch).
    pub walk_to_launch: bool,
    /// (JSON oneRun) one-run scoring (ScoreCtx.deterministic), in scripted aim and with a fixed frame time (frame_dt) only.
    /// None: on whenever it can be (score::one_run_default: helper aim = one exact run); Some(false) spreads the runs.
    pub one_run: Option<bool>,
    /// (JSON launchSecs / offlineSecs) one-run scoring at the coming harvest's stock: the save's town ticked this many
    /// seconds on, offlineSecs of them with the game closed (towntick::set_launch_secs, as layout.py --launch-secs /
    /// --offline-secs). None: each tile's median stock.
    pub launch_secs: Option<f64>,
    pub offline_secs: Option<f64>,
    pub frame_double: Option<f64>,
    pub frame_triple: Option<f64>,
    /// --no-reuse: simulate every run of every trial again (benchmarks).
    pub no_reuse: bool,
    /// --no-screen: score every trial on all the score's runs.
    pub no_screen: bool,
    /// --screen-z: screen margin in RMS screen errors (default 2).
    pub screen_z: Option<f64>,
    /// --px-per-tile: screen pixels per tile in the harvest view, for the aim report's cursor error (default 78).
    pub px_per_tile: Option<f64>,
    /// --strategy-seeds / --no-strategy-seeds (JSON strategySeeds): which seed list a search of a run (SearchOpts.mix) takes
    /// its start from, the strategy seeds (onesearch::STRATEGY_SEEDS, off) or the win-rate list; None: STRATEGY_SEEDS.
    /// A single search (no mix) with Some(true) starts from the seed source's first start (seed_hook.rs) as before.
    pub strategy_seeds: Option<bool>,
    /// (JSON edgeHard) the edge rule in the search's moves (ScoreCtx.edge_hard); None: seeds::EDGE_HARD.
    pub edge_hard: Option<bool>,
    /// (JSON edgeDepth) the edge rule's depth in cells (ScoreCtx.edge_depth); None: seeds::edge_depth_for the frame time.
    pub edge_depth: Option<i64>,
    /// (JSON enclosedRule) no resource tile inside the building cluster (ScoreCtx.enclosed); None: enclosed::RULE.
    pub enclosed_rule: Option<bool>,
    /// (JSON reachRule) every harvester next to its resource (ScoreCtx.reach); None: reach::RULE.
    pub reach_rule: Option<bool>,
    /// (JSON ringRule) a harvester's range holds no tile of another resource (ScoreCtx.ring); None: reach::RING.
    pub ring_rule: Option<bool>,
    /// (JSON ringSpace) two harvesters of the same type share no ring cell (ScoreCtx.ring_space); None: reach::SPACE.
    pub ring_space: Option<bool>,
    /// (JSON keepCurrent) the town as it stands may be the search's pick (keep::keep_current); false: always the
    /// search's own best, for an A/B of the search on a town no short search beats (ScoreCtx.keep_current); None: on.
    pub keep_current: Option<bool>,
    /// (JSON heldP) the share of trial moves that are held moves (search.rs HELD_P); None: HELD_P.
    pub held_p: Option<f64>,
    /// (JSON hutAim) each Gatherer's Hut's direction in degrees by building id (a search result's `hutAim`: the direction
    /// the plan writes), scored instead of the save's LauncherAimDir (ScoreCtx.hut_aim).
    pub hut_aim: Option<BTreeMap<i64, f64>>,
    /// (JSON hutChoose) the search chooses each hut's direction on its pick (gatherer::choosable, choose_hut_dirs);
    /// None: gatherer::CHOOSE.
    pub hut_choose: Option<bool>,
    /// ... and gives its table this many ms (default seed_hook::TABLE_MS).
    pub strategy_table_ms: Option<f64>,
    /// The tile rule's settings, the rules of 3 Dec and the Market (economy.DEFAULT_OPTS keys, snake_case; the
    /// contract's `rules` object).
    pub rules: crate::economy::RuleOpts,
}

fn launch_from(v: &Value) -> Option<Launch> {
    serde_json::from_value(v.clone()).ok()
}

impl ScoreOpts {
    /// From the contract's camelCase JSON (the web app's ScoreOpts).
    pub fn from_json(v: &Value) -> Result<ScoreOpts, String> {
        let mut o = ScoreOpts::default();
        let g = |k: &str| v.get(k).filter(|x| !x.is_null());
        if let Some(a) = g("scaffold").and_then(|x| x.as_array()) {
            o.scaffold = a.iter().filter_map(|x| x.as_i64()).collect();
        }
        if let Some(a) = g("planned").and_then(|x| x.as_array()) {
            o.planned = a.iter().filter_map(|x| x.as_str().map(String::from)).collect();
        }
        if let Some(a) = g("extraChunks").and_then(|x| x.as_array()) {
            o.extra_chunks = a.iter().filter_map(|c| Some((c.get(0)?.as_i64()?, c.get(1)?.as_i64()?))).collect();
        }
        o.no_reserve = g("noReserve").and_then(|x| x.as_bool()).unwrap_or(false);
        o.lookahead_levels = g("lookaheadLevels").and_then(|x| x.as_f64());
        o.harvests_per_hour = g("harvestsPerHour").and_then(|x| x.as_f64());
        o.harvest_cycle_s = g("harvestCycleSecs").and_then(|x| x.as_f64());
        o.goal = g("goal").and_then(|x| x.as_str()).and_then(Goal::parse);
        o.goal_weight = g("goalWeight").and_then(|x| x.as_f64());
        o.site_min_bp = g("siteMinBp").and_then(|x| x.as_f64());
        o.no_reuse = g("noReuse").and_then(|x| x.as_bool()).unwrap_or(false);
        o.no_screen = g("noScreen").and_then(|x| x.as_bool()).unwrap_or(false);
        o.screen_z = g("screenZ").and_then(|x| x.as_f64());
        o.px_per_tile = g("pxPerTile").and_then(|x| x.as_f64());
        o.strategy_seeds = g("strategySeeds").and_then(|x| x.as_bool());
        o.edge_hard = g("edgeHard").and_then(|x| x.as_bool());
        o.hut_aim = g("hutAim")
            .and_then(|x| x.as_object())
            .map(|m| m.iter().filter_map(|(k, v)| Some((k.parse::<i64>().ok()?, v.as_f64().filter(|d| d.is_finite())?))).collect());
        o.hut_choose = g("hutChoose").and_then(|x| x.as_bool());
        o.edge_depth = g("edgeDepth").and_then(|x| x.as_i64()).filter(|d| (1..=6).contains(d));
        o.enclosed_rule = g("enclosedRule").and_then(|x| x.as_bool());
        o.reach_rule = g("reachRule").and_then(|x| x.as_bool());
        o.ring_rule = g("ringRule").and_then(|x| x.as_bool());
        o.ring_space = g("ringSpace").and_then(|x| x.as_bool());
        o.keep_current = g("keepCurrent").and_then(|x| x.as_bool());
        o.held_p = g("heldP").and_then(|x| x.as_f64()).filter(|v| (0.0..=1.0).contains(v));
        o.strategy_table_ms = g("strategyTableMs").and_then(|x| x.as_f64());
        o.fps = g("fps").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v > 0.0);
        o.frame_jitter = g("frameJitter").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v >= 0.0);
        o.frame_dt = g("frameDt").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v > 0.0);
        o.pocket_guard = g("pocketGuard").and_then(|x| x.as_bool()).unwrap_or(false);
        o.wedge = g("wedge").and_then(|x| x.as_bool()).unwrap_or(false);
        o.walk_to_launch = g("walkToLaunch").and_then(|x| x.as_bool()).unwrap_or(false);
        o.one_run = g("oneRun").and_then(|x| x.as_bool());
        o.launch_secs = g("launchSecs").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v >= 0.0);
        o.offline_secs = g("offlineSecs").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v >= 0.0);
        o.frame_double = g("frameDouble").and_then(|x| x.as_f64()).filter(|v| (0.0..1.0).contains(v));
        o.frame_triple = g("frameTriple").and_then(|x| x.as_f64()).filter(|v| (0.0..1.0).contains(v));
        if let Some(m) = g("values").and_then(|x| x.as_object()) {
            o.values = Some(m.iter().filter_map(|(k, x)| Some((k.clone(), x.as_f64()?))).collect());
        }
        if let Some(p) = g("startFrom") {
            o.start_from = Some(Plan::from_value(p)?);
        }
        o.launch = g("launch").and_then(launch_from);
        o.save_launch = g("saveLaunch").and_then(launch_from);
        o.harvest_model = g("harvestModel").and_then(|x| x.as_str()).and_then(HarvestModel::parse);
        o.harvest_runs = g("harvestRuns").and_then(|x| x.as_u64()).map(|x| x as usize);
        o.aim = g("aim").and_then(|x| x.as_str()).and_then(AimMode::parse);
        o.aim_deg = g("aimDeg").and_then(|x| x.as_f64());
        o.aim_x_tiles = g("aimXTiles").and_then(|x| x.as_f64());
        o.aim_dist = g("aimDist").and_then(|x| x.as_str()).and_then(Dist::parse);
        if let Some(m) = g("staff").and_then(|x| x.as_object()) {
            o.staff = Some(m.iter().filter_map(|(k, x)| Some((k.parse::<i64>().ok()?, x.as_str()?.to_string()))).collect());
        }
        o.staff_moves = g("staffMoves").and_then(|x| x.as_bool()).unwrap_or(false);
        o.staffing = g("staffing").and_then(crate::staffing::from_json);
        if let Some(m) = g("staffTypes").and_then(|x| x.as_object()) {
            o.staff_types = m.iter().filter_map(|(k, x)| Some((k.clone(), x.as_str()?.to_string()))).collect();
        }
        o.wheat_touch = g("wheatTouch").and_then(|x| x.as_f64());
        if let Some(r) = g("rules") {
            o.rules = crate::economy::RuleOpts::from_json(r);
        }
        Ok(o)
    }

    pub fn start_opts(&self) -> StartOpts {
        StartOpts {
            scaffold: self.scaffold.clone(),
            start_from: self.start_from.clone(),
            extra_chunks: self.extra_chunks.clone(),
            no_reserve: self.no_reserve,
            planned: self.planned.clone(),
        }
    }
}

pub fn ctx_for(gd: Arc<GameData>, town: Arc<Town>, o: &ScoreOpts) -> ScoreCtx {
    let mut ctx = make_ctx(
        gd,
        town,
        &CtxOpts {
            launch: o.launch.clone(),
            save_launch: o.save_launch.clone(),
            lookahead_levels: o.lookahead_levels,
            harvests_per_hour: o.harvests_per_hour,
            harvest_cycle_s: o.harvest_cycle_s,
            goal: o.goal,
            goal_weight: o.goal_weight,
            site_min_bp: o.site_min_bp,
            values: o.values.clone(),
            harvest_model: o.harvest_model,
            harvest_runs: o.harvest_runs,
            aim: o.aim,
            aim_deg: o.aim_deg,
            aim_x_tiles: o.aim_x_tiles,
            aim_dist: o.aim_dist,
            staff: o.staff.clone(),
            wheat_touch: o.wheat_touch,
            rules: o.rules.clone(),
            fps: o.fps,
            frame_dt: o.frame_dt,
            frame_jitter: o.frame_jitter,
            frame_double: o.frame_double,
            frame_triple: o.frame_triple,
        },
    );
    if let (Some(st), None) = (&o.staffing, &ctx.launch.staff) {
        // what differs from the save, as the search carries it
        let d: crate::town::Staff =
            st.iter().filter(|(id, c)| crate::staffing::worker_of(&ctx.town, **id) != **c).map(|(id, c)| (*id, c.clone())).collect();
        ctx.launch.staff = (!d.is_empty()).then_some(d);
    }
    if o.no_reuse {
        ctx.reuse = false;
    }
    if o.no_screen {
        ctx.screen = false;
    }
    ctx.pocket_guard = o.pocket_guard;
    ctx.wedge = o.wedge;
    ctx.walk_to_launch = o.walk_to_launch;
    if let Some(d) = o.edge_depth {
        ctx.edge_depth = d;
    }
    if let Some(e) = o.edge_hard {
        ctx.edge_hard = e;
    }
    if let Some(e) = o.enclosed_rule {
        ctx.enclosed = e;
    }
    if let Some(e) = o.reach_rule {
        ctx.reach = e;
    }
    if let Some(e) = o.ring_rule {
        ctx.ring = e;
    }
    if let Some(e) = o.ring_space {
        ctx.ring_space = e;
    }
    if let Some(e) = o.keep_current {
        ctx.keep_current = e;
    }
    if let Some(on) = o.one_run {
        if !on {
            // the spread asked for: as before one-run scoring, the frame time only when given (else 1 / fps and its jitter)
            ctx.frame_dt = o.frame_dt.filter(|d| d.is_finite() && *d > 0.0);
        }
        ctx.deterministic = on && ctx.frame_dt.is_some(); // (ScoreCtx::det: scripted aim only)
    } // else make_ctx's default: one exact run in helper aim at a fixed frame time
    if o.px_per_tile.map(|v| v != 0.0 && !v.is_nan()).unwrap_or(false) {
        ctx.px_per_tile = o.px_per_tile;
    }
    if let Some(secs) = o.launch_secs {
        // the coming harvest's stock, the town ticking during the flight (bxp anneal's opts launch_secs: the same function)
        crate::towntick::set_launch_secs(&mut ctx, secs, o.offline_secs.unwrap_or(0.0), true);
    }
    if let Some(h) = &o.hut_aim {
        // (last: the context is as any other's when its values are derived) the save's values first, at the save's own
        // hut direction: they come from a harvest of the save's layout, which a hut's direction changes; a pick scored
        // with its hutAim is then on the scale its search scored on
        let _ = crate::score::values(&ctx);
        ctx.hut_aim = h.clone();
    }
    ctx
}

/// layout.search's screen default: on when the score averages at least 2 x 3 simulated runs (human aim), runs reused.
pub fn screen_of(ctx: &ScoreCtx, z: Option<f64>) -> Option<Screen> {
    if !ctx.screen || !ctx.reuse || !sim_mode(ctx) {
        return None;
    }
    let runs = score_runs(ctx);
    if runs >= 6 {
        Some(Screen { runs: screen_set(runs, 3), z: z.unwrap_or(2.0), cal: 30 })
    } else {
        None
    }
}

const POINTS: [&str; 6] = ["v_production", "v_xp", "v_bp", "v_structure", "v_wheat_penalty", "v_dead_penalty"];

/// The simulated harvest of one stage as the score saw it.
pub fn summary(l: &[Bld], r: Option<&Rel>) -> Value {
    let r = match r {
        Some(r) => r,
        None => return Value::Null,
    };
    let hv = match &r.harvest {
        Some(h) => h,
        None => return Value::Null,
    };
    // the harvest covers the stage's buildings: past them (planned buildings left out of stage 1) layout.ts reads
    // undefined, which the filter drops
    let nz = |v: &[f64], i: usize| v.get(i).is_some_and(|x| *x != 0.0);
    let buildings: Vec<Value> = l
        .iter()
        .enumerate()
        .filter(|(i, _)| nz(&hv.bounces, *i) || nz(&hv.took, *i) || nz(&hv.bp_by, *i))
        .map(|(i, b)| {
            json!({"id": b.id, "type": b.ty, "bounces": hv.bounces[i], "took": hv.took[i], "bp": hv.bp_by[i],
                   "res": crate::harvest::res_of_type(&b.ty)})
        })
        .collect();
    json!({"collected": hv.collected, "gold": hv.gold, "bp": hv.bp, "runs": hv.runs, "buildings": buildings,
           "wheatUntouched": r.metrics.get("wheat_untouched").cloned().unwrap_or(json!(0)),
           "deadTiles": r.metrics.get("dead").cloned().unwrap_or(json!([]))})
}

fn metrics_json(m: &crate::score::Metrics) -> Value {
    Value::Object(m.iter().map(|(k, v)| (k.clone(), v.clone())).collect())
}

/// ScoreResult of a layout of Bld (layout.total_score with its metric tables; both aim modes when simulated).
pub fn score_blds(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, both_modes: bool) -> Value {
    let (s, r1, r2) = total_score(ctx, l, tiles, base, launch);
    let label: IndexMap<&str, &str> = LABELS.iter().copied().collect();
    let metrics: Vec<Value> = r1
        .metrics
        .iter()
        .map(|(k, v)| {
            json!({"key": k, "label": label.get(k.as_str()).copied().unwrap_or(k.as_str()), "value": v,
                   "points": if POINTS.contains(&k.as_str()) { v.clone() } else { json!(0) }})
        })
        .collect();
    let mut out = Map::new();
    out.insert("total".into(), json!(s));
    out.insert("metrics".into(), Value::Array(metrics));
    out.insert("stage1".into(), metrics_json(&r1.metrics));
    out.insert("stage2".into(), r2.as_ref().map(|r| metrics_json(&r.metrics)).unwrap_or(Value::Null));
    out.insert("moved".into(), json!(moved(&ctx.gd, l, base).iter().map(|&i| l[i].id).collect::<Vec<_>>()));
    out.insert("aimMode".into(), json!(ctx.aim.get().as_str()));
    out.insert("launch".into(), serde_json::to_value(full_launch(&ctx.town, launch)).unwrap());
    if sim_mode(ctx) {
        out.insert("harvest".into(), json!({"stage1": summary(l, Some(&r1)), "stage2": summary(l, r2.as_ref())}));
        if both_modes {
            let other = if ctx.aim.get() == AimMode::Human { AimMode::Scripted } else { AimMode::Human };
            let so = with_aim(ctx, other, None, || total_score(ctx, l, tiles, base, launch).0);
            out.insert(
                "scores".into(),
                if ctx.aim.get() == AimMode::Human { json!({"human": s, "scripted": so}) } else { json!({"human": so, "scripted": s}) },
            );
        }
    }
    Value::Object(out)
}

pub struct Blds {
    pub l: Vec<Bld>,
    pub base: Vec<Bld>,
    pub tiles: Tiles,
}

/// The start layout of ScoreOpts (save + planned buildings + reserved houses) with `layout`'s positions applied.
pub fn layout_blds(ctx: &ScoreCtx, layout: Option<&Layout>, opts: &ScoreOpts) -> Result<Blds, String> {
    let st = build_start(ctx, &opts.start_opts())?;
    let mut l = st.start;
    if let Some(lay) = layout {
        for b in l.iter_mut() {
            if let Some(&(x, y, r)) = lay.get(&b.id) {
                b.x = x;
                b.y = y;
                b.rot = r;
            }
        }
    }
    let mut nid = 2100;
    for t in &st.late {
        if let Some(&(x, y, r)) = layout.and_then(|lay| lay.get(&nid)) {
            l.push(Bld { id: nid, ty: t.clone(), x, y, rot: r, lvl: 0, state: "kNormal".into(), planned: true });
        } else if let Some(b) = place_free(&ctx.gd, &l, &st.tiles, t, nid) {
            l.push(b);
        }
        nid += 1;
    }
    Ok(Blds { l, base: st.base, tiles: st.tiles })
}

/// Staff Gold Mines the options leave unstaffed (layout.assign_staff), when the score simulates the harvest.
fn staff_planned(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, opts: &ScoreOpts, launch: &Launch, log: &mut dyn FnMut(String)) {
    if sim_mode(ctx) && !unstaffed_mines(&ctx.town, l).is_empty() {
        assign_staff(ctx, l, tiles, launch, &opts.staff_types, log);
    }
}

/// score(gd, town, layout, opts).
pub fn score(gd: Arc<GameData>, town: Arc<Town>, layout: &Layout, opts: &ScoreOpts) -> Result<Value, String> {
    let ctx = ctx_for(gd, town, opts);
    let b = layout_blds(&ctx, Some(layout), opts)?;
    let launch = ctx.launch.clone();
    staff_planned(&ctx, &b.l, &b.tiles, opts, &launch, &mut |_| {});
    Ok(score_blds(&ctx, &b.l, &b.tiles, &b.base, &launch, true))
}

/// relations(gd, town, layout, opts): what the overlays draw for the layout as built now.
pub fn relations_view(gd: Arc<GameData>, town: Arc<Town>, layout: &Layout, opts: &ScoreOpts) -> Result<Value, String> {
    let ctx = ctx_for(gd.clone(), town, opts);
    let b = layout_blds(&ctx, Some(layout), opts)?;
    let launch = ctx.launch.clone();
    staff_planned(&ctx, &b.l, &b.tiles, opts, &launch, &mut |_| {});
    let l = &b.l;
    let r = relations(&ctx, l, &b.tiles, false, VArg::Derived, &launch, false);
    let srcs: Vec<(i64, String, Vec<i64>, Value)> = r
        .active
        .iter()
        .map(|(k, h)| {
            let (i, kind) = r.model.src[*k];
            let bb = &l[i];
            let (sx, sy) = centre(&gd, bb);
            let rr = range_world(&gd, bb);
            let hits: Vec<i64> = (0..l.len()).filter(|&j| bit(h, j)).map(|j| l[j].id).collect();
            (bb.id, kind.as_str().to_string(), hits.clone(), json!({"id": bb.id, "type": bb.ty, "kind": kind.as_str(),
                "square": [sx - rr, sy - rr, sx + rr, sy + rr], "hits": hits}))
        })
        .collect();
    let harvested: std::collections::HashSet<i64> =
        srcs.iter().filter(|s| s.1 == "ws" || s.1 == "house").flat_map(|s| s.2.iter().copied()).collect();
    let fh = first_hit(&gd, l, &occupancy(&gd, l, false), &b.tiles, launch.x, launch.aim);
    let e = &r.economy;
    let m5 = |a: &[f64; 5]| Value::Object(crate::economy::RES.iter().enumerate().map(|(i, k)| (k.to_string(), json!(a[i]))).collect());
    Ok(json!({
        "sources": srcs.iter().map(|s| s.3.clone()).collect::<Vec<_>>(),
        "launch": {"x": launch.x, "aim": launch.aim, "path": fh.path.iter().map(|p| json!([p.0, p.1])).collect::<Vec<_>>(),
                   "firstHit": match fh.hit { Hit::None => Value::Null, Hit::Edge => json!("edge"), Hit::B(i) => json!(l[i].id) }},
        "uncovered": l.iter().filter(|x| !x.planned && gd.roles(&x.ty).has_resource && !harvested.contains(&x.id)).map(|x| x.id).collect::<Vec<_>>(),
        "metrics": metrics_json(&r.metrics),
        "economy": {"hourly": m5(&e.hourly), "burst": m5(&e.burst), "xp_h": e.xp_h, "gold_h": e.gold_h, "stat": e.stat, "bp_h": e.bp_h},
        "harvest": summary(l, Some(&r)),
    }))
}

/// One traced harvest at the launch (worker paths), the score's means and harvest_check in both aim modes.
/// replay: Some(stock_from_save) also records the traced harvest's timeline (events, stock at launch); with true it is
/// traced with what each tile holds in the save instead of the economy model's mean stock. Neither changes any score.
pub fn harvest_view_blds(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, build_all: bool, replay: Option<bool>) -> Value {
    let gd = &*ctx.gd;
    let full = full_launch(&ctx.town, launch);
    let stage: Vec<bool> = l.iter().map(|b| build_all || !b.planned).collect();
    let bmask = crate::sim::stage_mask(l, build_all);
    let from_save = replay == Some(true);
    // THE SCORED RUN (8 Dec): when the score is one exact run at the coming harvest's stock (ScoreCtx.launch_stock: the
    // page's and the helper's launchSecs), a replay asked for with the save's stock flies that run itself: the launch's
    // stock, the town ticking in flight, a Gatherer's Hut's harvest first (held::scored_run). The save's stock is hours
    // old by the launch, and a tile with no units is not there to bounce on, so the workers of the two fly different
    // paths: his 13:37 pick of 8 Dec lost 5 of 19 workers in the run the search scored and 10 in the replay beside it.
    let scored = if from_save && !build_all && ctx.launch_stock.is_some() { crate::held::scored_run(ctx, l, tiles, &full) } else { None };
    let is_scored = scored.is_some();
    let mut ev: Vec<RunEvent> = Vec::new();
    let (field, h) = match scored {
        Some(s) => {
            ev = s.events;
            let h = crate::harvest::harvest_run_of(&s.field, &s.crew, &s.pack, s.held, s.result);
            (s.field, h)
        }
        None => {
            let field = Field::new(gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &ctx.field_opts_of(launch));
            let crew = stage_crew(ctx, l, &bmask, &full);
            let (ce, sm) = town_bonuses(gd, l, Some(&stage));
            let stock = if from_save { stock_from_save(l, &ctx.town) } else { sample_stock(&stock_model(ctx, l, tiles, build_all), None) };
            let h = simulate(&field, &crew, (full.x, full.aim), Some(&stock), 0, true, ce, sm, if replay.is_some() { Some(&mut ev) } else { None });
            (field, h)
        }
    };
    let (_, r1, r2) = total_score(ctx, l, tiles, base, &full);
    let paths: Vec<Value> = h
        .workers
        .iter()
        .map(|w| json!({"char": w["char"], "points": if w["path"].is_null() { json!([]) } else { w["path"].clone() },
                        "bounces": w["bounces"], "end": w["end"], "took": w["took"]}))
        .collect();
    let traced: Vec<Value> = l
        .iter()
        .enumerate()
        .filter(|(i, _)| bit(&bmask, *i) && (h.bounces[*i] != 0 || h.took[*i] != 0 || h.bp[*i] != 0))
        .map(|(i, b)| json!({"id": b.id, "type": b.ty, "bounces": h.bounces[i], "took": h.took[i], "bp": h.bp[i]}))
        .collect();
    // what every built tile of each resource held at launch, reached or not: the replay's "so far / available", so stock
    // no worker reaches shows as missed instead of the harvest's own total (4 Dec, the maintainer). A plain traced harvest
    // does not tick the town, so the launch stock is all there is to take; the scored run ticks it, and what a tile
    // regrows in flight is there to take too (HarvestRun.regrown), so it counts as available
    let mut available: IndexMap<String, f64> = IndexMap::new();
    for (i, r) in field.res.iter().enumerate() {
        if let Some(r) = r {
            if bit(&bmask, i) {
                *available.entry(r.clone()).or_insert(0.0) += (h.held[i].max(0) + h.regrown.get(i).copied().unwrap_or(0).max(0)) as f64;
            }
        }
    }
    let mut tr = json!({"buildings": traced, "collected": h.collected, "available": available, "gold": h.gold,
                        "wallBounces": h.wall_bounces, "clockStart": h.clock_start, "duration": h.duration});
    if replay.is_some() {
        let tag = |s: i32| if s >= 0 { json!(l[s as usize].id) } else if s == BOTTOM { json!("bottom") } else { json!("wall") };
        let events: Vec<Value> = ev.iter().map(|&(t, w, s, k, a)| json!([t, w, tag(s), k, a])).collect();
        let mut stock_m = Map::new();
        let mut need_m = Map::new();
        for (i, b) in l.iter().enumerate() {
            if let Some(r) = &field.res[i] {
                if bit(&bmask, i) {
                    stock_m.insert(b.id.to_string(), json!({"held": h.held[i], "cap": field.cap[i], "res": r}));
                }
            }
            if h.need[i] > 0 && bit(&bmask, i) {
                need_m.insert(b.id.to_string(), json!(h.need[i]));
            }
        }
        let o = tr.as_object_mut().unwrap();
        o.insert("events".into(), Value::Array(events));
        o.insert("stock".into(), Value::Object(stock_m));
        o.insert("need".into(), Value::Object(need_m));
        o.insert("speed".into(), json!(h.speed));
        // 'launch': the coming harvest's stock (the scored run); 'save': what the save records; 'model': the mean stock
        o.insert("stockFrom".into(), json!(if is_scored { "launch" } else if from_save { "save" } else { "model" }));
    }
    json!({
        "launch": full,
        "paths": paths,
        "traced": tr,
        "mean": {"stage1": summary(l, Some(&r1)), "stage2": summary(l, r2.as_ref())},
        "check": {"human": harvest_check(ctx, l, tiles, &full, build_all, 64, 7, Some(AimMode::Human)).to_json(),
                  "scripted": harvest_check(ctx, l, tiles, &full, build_all, 64, 7, Some(AimMode::Scripted)).to_json()},
        "playerY": field.player_y,
    })
}

/// One launch of a pocket scan (pocket_rows).
#[derive(Clone, Debug)]
pub struct PocketRow {
    /// the launch: world x and aim in degrees; legal: the game allows it (no red aim preview)
    pub x: f64,
    pub deg: f64,
    pub legal: bool,
    /// when the first worker reached top speed (-1: not within the scan's seconds; WEDGE_LOST: it left the town out of
    /// the wedge), and when the last of the crew did (-1: one never did, or was lost there)
    pub t100: f64,
    pub all: f64,
    /// the first worker's bounces and speed at the end
    pub bounces: u64,
    pub speed: f64,
    /// build points given and units taken from resource tiles, by the whole crew
    pub bp: f64,
    pub took: f64,
    /// the three shapes (layout index; < 0: a wall, harvest::BOTTOM the floor) the first worker bounced on most until t100
    pub top: Vec<(i32, u32)>,
    /// each worker's time to top speed, in launch order (-1: never; WEDGE_LOST: lost out of the wedge)
    pub each: Vec<f64>,
}

/// POCKET SCAN (optimal, 7 Dec; `bxp pocketscan`, zones::pocket_start): how fast a launch gets the crew to top speed.
/// Every bounce adds 0.2 speed whatever it is on (harvest.rs ACCEL, cap MAX_SPEED), so a launch into a narrow gap is at
/// top speed after about 465 bounces: 13.5 s x the gap. Squares on the 1.125 grid leave no gap under one tile (14 s);
/// the Wishing Well's hexagon in the bottom row leaves a wedge 0.16 high between its slanted underside and the floor,
/// which a worker launched from below enters through the floor (the floor only stops what comes from above): 1.2 s
/// (the maintainer's town, 7 Dec: all 17 workers 1.2-1.4 s after their own launch). For each launch (x in `xs`, world units;
/// aim in `degs`, degrees) the first `crew_n` workers fly `secs` seconds of the layout's own exact harvest (the
/// WEDGE LOCK's check inside the search: when the first worker of `launch` (its exact x and aim bits) reaches top speed on
/// l, the whole crew flying for `secs` seconds (in a gap wedge the workers behind it slow it: on save-3dec-0230 alone
/// under 5 s, with its crew 5.66 s); -1 when it does not within them.
pub fn first_t100(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, secs: f64) -> f64 {
    crew_t100(ctx, l, tiles, launch, secs, usize::MAX).first().copied().unwrap_or(-1.0)
}

/// The stock a wedge flight starts with (crew_t100, wedge_walls, pocket_rows): the coming harvest's when the search scores
/// at it (ScoreCtx.launch_stock: the helper's and the page's launchSecs, layout.py --launch-secs), as the one exact run
/// that scores the launch has it; else the save's. A tile with no units is not there to bounce on, and a save written
/// just after a harvest has many of those that have regrown by the launch (8 Dec: the lock's flights flew the save's
/// stock and the score the launch's, two different towns).
fn flight_stock(ctx: &ScoreCtx, l: &[Bld]) -> crate::harvest::Stock {
    let mut s = stock_from_save(l, &ctx.town);
    if let Some(ls) = ctx.launch_stock.as_ref().filter(|_| ctx.det()) {
        for (i, b) in l.iter().enumerate() {
            if let (Some(&u), true) = (ls.get(&b.id), s.contains_key(&i)) {
                s.insert(i, u.max(0) as f64);
            }
        }
    }
    s
}

/// A planned building that found no room at the start, placed after the search (the engine's stage 2 and layout.py's,
/// `bxp place`): the first free spot (top row first, then left; geometry::place_free) that closes no more resource tiles
/// inside the building cluster than there are (ENCLOSED RULE, `enclosed`); when every free spot closes one in, the first
/// free spot as before (logged; the result says the count). None: no room.
pub fn place_planned(gd: &GameData, l: &[Bld], tiles: &Tiles, t: &str, id: i64, enclosed: bool, log: &mut dyn FnMut(String)) -> Option<Bld> {
    if !enclosed {
        return place_free(gd, l, tiles, t, id);
    }
    let n0 = crate::enclosed::count(gd, l, tiles);
    let mut l2 = l.to_vec();
    crate::geometry::place_free_where(gd, l, tiles, t, id, &mut |b: &Bld| {
        l2.push(b.clone());
        let ok = crate::enclosed::count(gd, &l2, tiles) <= n0;
        l2.pop();
        ok
    })
    .or_else(|| {
        let b = place_free(gd, l, tiles, t, id);
        if b.is_some() {
            log(format!("enclosed rule: every free spot for planned {} closes a resource tile in; it takes the first free spot", gd.def(t).name.clone().unwrap_or_default()));
        }
        b
    })
}

/// How long the pick's launch is flown for the result's wedge report (layout::search "wedge").
pub const WEDGE_REPORT_S: f64 = 20.0;

/// WEDGE LOCK: `launch` is one of the lock's launches (its exact bits) and on l its first worker reaches top speed within
/// the lock's limit and its whole crew within the lock's limit_all: what every state of a locked search keeps (search.rs), and every step after it
/// that changes the launch, the order or who flies (layout::search: the staffing guard, the staffing and order climb).
/// ENCLOSED RULE (enclosed::clear_start) on a seed's start, with the checks its result must pass: the wedge lock's
/// buildings stay and the lock still holds, and a launch the game allows on the start (no red aim preview) is still
/// allowed (else the anneal could find no legal launch near it and switch its launch rule off for the whole seed).
pub fn clear_start_checked(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, launch: &Launch, lock: Option<&crate::zones::WedgeLock>) -> crate::enclosed::Cleared {
    let keep: Vec<usize> = lock.map(|k| k.fixed.clone()).unwrap_or_default();
    let mut fb = crate::sim::sim_mode(ctx).then(|| crate::rules::FirstBounce::new(ctx, l, tiles, None));
    let legal = fb.as_mut().is_some_and(|f| f.ok(&ctx.gd, l, launch));
    crate::enclosed::clear_start(ctx, l, tiles, &keep, &mut |l2: &[Bld]| {
        lock.is_none_or(|k| wedge_holds(ctx, l2, tiles, launch, k)) && (!legal || fb.as_mut().is_some_and(|f| f.ok(&ctx.gd, l2, launch)))
    })
}

/// THE RING RULE's trades (reach::fix_ring) on a search's best, with fix_start_checked's checks.
pub fn fix_ring_checked(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, launch: &Launch, lock: Option<&crate::zones::WedgeLock>, edge: bool) -> crate::reach::RingFixed {
    let keep: Vec<usize> = lock.map(|k| k.fixed.clone()).unwrap_or_default();
    let mut fb = crate::sim::sim_mode(ctx).then(|| crate::rules::FirstBounce::new(ctx, l, tiles, None));
    let legal = fb.as_mut().is_some_and(|f| f.ok(&ctx.gd, l, launch));
    let pierced = if edge && ctx.edge_hard && ctx.det() { crate::seeds::edge_pierced(ctx, l, launch) } else { vec![] };
    let mk = crate::reach::marks(ctx, l, launch, edge && ctx.edge_hard && ctx.det());
    crate::reach::fix_ring(ctx, l, tiles, &mk, &pierced, ctx.edge_depth, &keep, &mut |l2: &[Bld]| {
        lock.is_none_or(|k| wedge_holds(ctx, l2, tiles, launch, k)) && (!legal || fb.as_mut().is_some_and(|f| f.ok(&ctx.gd, l2, launch)))
    })
}

/// REACH RULE (reach::fix_start) on a seed's start, with the same checks as clear_start_checked (the wedge lock holds, a
/// legal launch stays legal) and the edge rule as the search keeps it (`edge`: the search's edge rule is on for this seed).
pub fn fix_start_checked(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, launch: &Launch, lock: Option<&crate::zones::WedgeLock>, edge: bool) -> crate::reach::Fixed {
    let keep: Vec<usize> = lock.map(|k| k.fixed.clone()).unwrap_or_default();
    let mut fb = crate::sim::sim_mode(ctx).then(|| crate::rules::FirstBounce::new(ctx, l, tiles, None));
    let legal = fb.as_mut().is_some_and(|f| f.ok(&ctx.gd, l, launch));
    let pierced = if edge && ctx.edge_hard && ctx.det() { crate::seeds::edge_pierced(ctx, l, launch) } else { vec![] };
    let mk = crate::reach::marks(ctx, l, launch, edge && ctx.edge_hard && ctx.det());
    crate::reach::fix_start(ctx, l, tiles, &mk, &pierced, ctx.edge_depth, &keep, &mut |l2: &[Bld]| {
        lock.is_none_or(|k| wedge_holds(ctx, l2, tiles, launch, k)) && (!legal || fb.as_mut().is_some_and(|f| f.ok(&ctx.gd, l2, launch)))
    })
}

pub fn wedge_holds(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, k: &crate::zones::WedgeLock) -> bool {
    if !k.allows(launch) {
        return false;
    }
    let (first, all) = wedge_times(ctx, l, tiles, launch, k.limit_all + 0.01);
    (0.0..=k.limit).contains(&first) && (0.0..=k.limit_all).contains(&all)
}

/// When the first worker of `launch`, and the last of its crew, reach top speed on l within `secs` seconds, the whole
/// crew flying (-1: not within them; the crew's is -1 when any worker is not).
pub fn wedge_times(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, secs: f64) -> (f64, f64) {
    let each = crew_t100(ctx, l, tiles, launch, secs, usize::MAX);
    let first = each.first().copied().unwrap_or(-1.0);
    let all = if !each.is_empty() && each.iter().all(|t| *t >= 0.0) { each.iter().cloned().fold(0.0, f64::max) } else { -1.0 };
    (first, all)
}

/// When each of the first `n` workers of `launch` (its exact x and aim bits, its order) reaches top speed on l within
/// `secs` seconds of the harvest's start (-1: not within them; WEDGE_LOST: it left the town out of the wedge within
/// them, mark_wedge_lost), in launch order.
pub fn crew_t100(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, secs: f64, n: usize) -> Vec<f64> {
    use crate::harvest::{pack, run_full, RunScratch, MAX_SPEED};
    let gd = &*ctx.gd;
    let full = full_launch(&ctx.town, launch);
    let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
    let bmask = crate::sim::stage_mask(l, false);
    let field = Field::new(gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &ctx.field_opts_of(launch));
    let mut crew = stage_crew(ctx, l, &bmask, &full);
    crew.truncate(n.max(1));
    let nw = crew.len();
    if nw == 0 {
        return Vec::new();
    }
    let (ce, sm) = town_bonuses(gd, l, Some(&stage));
    let stock = flight_stock(ctx, l);
    let mut p = pack(&field, &crew, Some(&stock), ce, sm);
    p.clock0 = secs;
    let mut sc = RunScratch::default();
    let mut ev: Vec<RunEvent> = Vec::new();
    let r = run_full(&p, full.x, full.aim[0], full.aim[1], 0, false, None, &mut sc, None, Some(&mut ev));
    // (only within `secs`: the run flies on past them, the harvest's clock grows with what the crew takes, and every
    // worker is at top speed after some 465 bounces anywhere in the town; that is not the wedge)
    let mut t = vec![-1.0f64; nw];
    for e in &ev {
        if e.3 == 0 && e.1 < nw && t[e.1] < 0.0 && e.4 >= MAX_SPEED - 1e-9 && e.0 <= secs {
            t[e.1] = e.0;
        }
    }
    mark_wedge_lost(&mut t, &ev, &r.ends, secs);
    t
}

/// A worker's time in crew_t100 / PocketRow when it left the town OUT OF THE WEDGE within the flight's seconds: never
/// "at top speed" for the lock, whatever speed it had when it went (every check reads a time < 0 as not there).
pub const WEDGE_LOST: f64 = -2.0;

/// LOST OUT OF THE WEDGE (hutfloor, 8 Dec). The lock's scan and checks read one thing from a flight: when each worker
/// first reaches top speed. A worker can reach it in the wedge and never come out: his 8 Dec proof pick at 1/172 s had
/// the Wishing Well in the bottom-right corner, and the four workers launched at speed 7.80 were at top speed 0.54 s
/// after their launch and out of the town 1.03 s after it. A bounce on the Well at the corner, moved on the game's
/// 0.001, landed exactly on the right board wall's face (44.3 in f32); a ray that starts on a collider's face ignores
/// that collider (Box2D RayCast / TestPoint, as harvest::wall_hit), so the next step went into the wall and the bounds
/// check removed the worker. The game's code does the same. All 17 counted as "at top speed", so the lock held that
/// launch. Here every worker of `t` (its time to top speed, -1: none) that reached top speed and that the run then
/// removed within `secs` (`ends` < 0) without ever bouncing on, or taking from, a building it had not already hit
/// while it sped up is marked WEDGE_LOST: it never left the wedge. (Buildings, not faces: a worker that left the wedge
/// and came back onto the wedge building without touching another one would be marked too; in a town that does not
/// happen.) A worker lost later, out in the town (a pierced tile on an edge), is not the wedge's loss and keeps its
/// time; one removed before it reached top speed stays -1, which fails every check the same way.
pub fn mark_wedge_lost(t: &mut [f64], ev: &[RunEvent], ends: &[f64], secs: f64) {
    for w in 0..t.len() {
        if t[w] < 0.0 || !ends.get(w).is_some_and(|e| *e < 0.0 && e.abs() <= secs) {
            continue;
        }
        let cut = t[w];
        let mut on: Vec<i32> = Vec::new();
        let mut strayed = false;
        // (bounces and takes only: a build-point event names the site that got the point, not a building it hit)
        for e in ev.iter().filter(|e| e.1 == w && e.2 >= 0 && e.3 <= 1) {
            if on.contains(&e.2) {
                continue;
            }
            if e.0 <= cut {
                on.push(e.2);
            } else {
                strayed = true;
                break;
            }
        }
        if !strayed {
            t[w] = WEDGE_LOST;
        }
    }
}

/// WEDGE WALLS (zones::wedge_lock): the buildings the crew bounces on while it speeds up from `launch` (each worker until it
/// reaches top speed, or for its first `secs` seconds after its own launch when it never does), most hit first, with
/// their hits. The wedge lock holds them still with the wedge building, so the search keeps the wedge the crew leaves
/// at top speed (7 Dec: with the Well alone locked, the search moved the buildings beside it and on his town at 25 Hz the
/// first worker no longer reached top speed in 20 s, where the start's whole crew did by 6.9 s).
pub fn wedge_walls(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, secs: f64) -> Vec<(usize, u32)> {
    use crate::harvest::{pack, run_full, RunScratch, LAUNCH_GAP, MAX_SPEED};
    let gd = &*ctx.gd;
    let full = full_launch(&ctx.town, launch);
    let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
    let bmask = crate::sim::stage_mask(l, false);
    let field = Field::new(gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &ctx.field_opts_of(launch));
    let crew = stage_crew(ctx, l, &bmask, &full);
    let nw = crew.len();
    if nw == 0 {
        return Vec::new();
    }
    let (ce, sm) = town_bonuses(gd, l, Some(&stage));
    let stock = flight_stock(ctx, l);
    let mut p = pack(&field, &crew, Some(&stock), ce, sm);
    p.clock0 = secs + LAUNCH_GAP * nw as f64;
    let mut sc = RunScratch::default();
    let mut ev: Vec<RunEvent> = Vec::new();
    run_full(&p, full.x, full.aim[0], full.aim[1], 0, false, None, &mut sc, None, Some(&mut ev));
    let mut done = vec![false; nw];
    let mut hits: BTreeMap<usize, u32> = BTreeMap::new();
    for &(t, w, sh, k, a) in &ev {
        if k != 0 || w >= nw || done[w] {
            continue;
        }
        if a >= MAX_SPEED - 1e-9 || t > LAUNCH_GAP * w as f64 + secs {
            done[w] = true;
            continue;
        }
        if sh >= 0 && (sh as usize) < l.len() {
            *hits.entry(sh as usize).or_insert(0) += 1;
        }
    }
    let mut v: Vec<(usize, u32)> = hits.into_iter().collect();
    v.sort_by(|a, b| b.1.cmp(&a.1).then(a.0.cmp(&b.0)));
    v
}

/// context's frame time and physics, the save's stock, no town tick). Read-only: nothing is scored.
#[allow(clippy::too_many_arguments)]
pub fn pocket_rows(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, xs: &[f64], degs: &[f64], secs: f64, crew_n: usize) -> Vec<PocketRow> {
    use crate::harvest::{pack, run_full, RunScratch, MAX_SPEED};
    let gd = &*ctx.gd;
    let full = full_launch(&ctx.town, launch);
    let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
    let bmask = crate::sim::stage_mask(l, false);
    let field = Field::new(gd, l, tiles, &ctx.town_of(launch), Some(stage.clone()), &ctx.field_opts_of(launch));
    let mut crew = stage_crew(ctx, l, &bmask, &full);
    crew.truncate(crew_n.max(1));
    let nw = crew.len();
    if nw == 0 {
        return Vec::new(); // every character works a building: nobody to launch, so no pocket to find
    }
    let (ce, sm) = town_bonuses(gd, l, Some(&stage));
    let stock = flight_stock(ctx, l);
    let mut p = pack(&field, &crew, Some(&stock), ce, sm);
    p.clock0 = secs;
    let mut fb = crate::rules::FirstBounce::new(ctx, l, tiles, None);
    let mut sc = RunScratch::default();
    let mut ev: Vec<RunEvent> = Vec::new();
    let mut out = Vec::with_capacity(xs.len() * degs.len());
    for &x in xs {
        for &d in degs {
            let (ax, ay) = (crate::fdlibm::cos(crate::fdlibm::radians(d)), crate::fdlibm::sin(crate::fdlibm::radians(d)));
            let legal = fb.ok(gd, l, &Launch { x, aim: [ax, ay], order: None, staff: None });
            ev.clear();
            let r = run_full(&p, x, ax, ay, 0, false, None, &mut sc, None, Some(&mut ev));
            let mut t100 = vec![-1.0f64; nw];
            let (mut nb, mut sp, mut bp, mut took) = (0u64, 0.0f64, 0.0f64, 0.0f64);
            let mut hits: BTreeMap<i32, u32> = BTreeMap::new();
            for &(t, w, sh, k, a) in &ev {
                if k == 0 {
                    // (within the scan's seconds only: the run flies on past them, and every worker is at top speed
                    // after some 465 bounces anywhere in the town)
                    if w < nw && t100[w] < 0.0 && a >= MAX_SPEED - 1e-9 && t <= secs {
                        t100[w] = t;
                    }
                    if w == 0 {
                        nb += 1;
                        sp = a;
                        if t100[0] < 0.0 || t100[0] == t {
                            *hits.entry(sh).or_insert(0) += 1;
                        }
                    }
                } else if k == 1 {
                    took += a;
                } else if k == 2 {
                    bp += a;
                }
            }
            // (a worker that never comes out of the wedge is not at top speed for the scan: mark_wedge_lost)
            mark_wedge_lost(&mut t100, &ev, &r.ends, secs);
            let all = if t100.iter().all(|&t| t >= 0.0) { t100.iter().cloned().fold(0.0, f64::max) } else { -1.0 };
            let mut top: Vec<(i32, u32)> = hits.into_iter().collect();
            top.sort_by(|a, b| b.1.cmp(&a.1));
            top.truncate(3);
            out.push(PocketRow { x, deg: d, legal, t100: t100[0], all, bounces: nb, speed: sp, bp, took, top, each: if nw > 1 { t100 } else { Vec::new() } });
        }
    }
    out
}

/// pocket_rows as JSON rows: [x, deg, legal, t100, all, bounces, speed, build points, top hits (building id, "bottom" or
/// "wall"; count), each worker's time to top speed (crew_n > 1), units taken].
#[allow(clippy::too_many_arguments)]
pub fn pocket_scan(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, xs: &[f64], degs: &[f64], secs: f64, crew_n: usize) -> Vec<Value> {
    pocket_rows(ctx, l, tiles, launch, xs, degs, secs, crew_n)
        .into_iter()
        .map(|r| {
            let top: Vec<Value> = r.top.iter().map(|&(sh, n)| json!([if sh >= 0 { json!(l[sh as usize].id) } else if sh == BOTTOM { json!("bottom") } else { json!("wall") }, n])).collect();
            let each: Vec<f64> = r.each.iter().map(|t| (t * 100.0).round() / 100.0).collect();
            json!([r.x, r.deg, r.legal, r.t100, r.all, r.bounces, r.speed, r.bp, top, each, r.took])
        })
        .collect()
}

pub fn harvest_view(gd: Arc<GameData>, town: Arc<Town>, layout: &Layout, opts: &ScoreOpts, build_all: bool) -> Result<Value, String> {
    let ctx = ctx_for(gd, town, opts);
    let b = layout_blds(&ctx, Some(layout), opts)?;
    let launch = ctx.launch.clone();
    staff_planned(&ctx, &b.l, &b.tiles, opts, &launch, &mut |_| {});
    Ok(harvest_view_blds(&ctx, &b.l, &b.tiles, &b.base, &launch, build_all, None))
}

/// aimView: both aim scores, the exact launch, the landmark instruction and sensitivity tables.
pub fn aim_view(gd: Arc<GameData>, town: Arc<Town>, layout: &Layout, opts: &ScoreOpts) -> Result<Value, String> {
    let ctx = ctx_for(gd, town, opts);
    let b = layout_blds(&ctx, Some(layout), opts)?;
    let launch = ctx.launch.clone();
    staff_planned(&ctx, &b.l, &b.tiles, opts, &launch, &mut |_| {});
    let sc = score_blds(&ctx, &b.l, &b.tiles, &b.base, &launch, true);
    let full = full_launch(&ctx.town, &launch);
    let build_all = !sc["stage2"].is_null();
    let h = crate::helper::helper_launch(&ctx, &b.l, &b.tiles, &b.base, &full, sc["scores"]["human"].as_f64());
    Ok(json!({
        "aimMode": ctx.aim.get().as_str(), "scores": sc["scores"], "launch": full,
        "launchExact": launch_exact(&ctx, &b.tiles, &full), "launchInfo": launch_info(&ctx, &full),
        "aim": aim_report(&ctx, &b.l, &b.tiles, &full, build_all).to_json(),
        "helper": {"launch": h.launch, "launchExact": launch_exact(&ctx, &b.tiles, &h.launch),
                   "launchInfo": launch_info(&ctx, &h.launch), "score": h.score, "given": h.given},
    }))
}

/// layout.py --launch-only.
pub fn launch_only(
    gd: Arc<GameData>,
    town: Arc<Town>,
    layout: Option<&Layout>,
    opts: &ScoreOpts,
    log: &mut dyn FnMut(String),
    step_tiles: f64,
    step_deg: f64,
) -> Result<Value, String> {
    let ctx = ctx_for(gd, town, opts);
    let mut o2 = opts.clone();
    o2.planned = vec![];
    let b = layout_blds(&ctx, layout, &o2)?;
    let base: Vec<Bld> = b.l.iter().filter(|x| !x.planned).cloned().collect();
    let launch = ctx.launch.clone();
    let (best, value, given) = crate::sim::best_launch(&ctx, &base, &b.tiles, &launch, step_tiles, step_deg, None, log);
    Ok(json!({
        "aimMode": ctx.aim.get().as_str(), "asSaved": launch_info(&ctx, &launch), "best": launch_info(&ctx, &best),
        "launch": best, "launchExact": launch_exact(&ctx, &b.tiles, &best),
        "valuePerHarvest": {"asSaved": given, "best": value},
        "checkAsSaved": harvest_check(&ctx, &base, &b.tiles, &launch, false, 64, 7, None).to_json(),
        "checkBest": harvest_check(&ctx, &base, &b.tiles, &best, false, 64, 7, None).to_json(),
        "aim": aim_report(&ctx, &base, &b.tiles, &best, false).to_json(),
    }))
}

/// A full-score Scorer (layout.py's reference loop; the fallback when FastScore cannot model the layout).
pub struct FullScorer<'a> {
    ctx: &'a ScoreCtx,
    tiles: &'a Tiles,
    base: &'a [Bld],
    launch: Option<Launch>,
}
impl<'a> Scorer for FullScorer<'a> {
    fn update(&mut self, _l: &[Bld], _idxs: &[usize]) {}
    fn total(&mut self, l: &[Bld], _subset: Option<&[usize]>) -> f64 {
        let ln = self.launch.clone().unwrap_or_else(|| self.ctx.launch.clone());
        total_score(self.ctx, l, self.tiles, self.base, &ln).0
    }
    fn set_launch(&mut self, l: &Launch) {
        self.launch = Some(l.clone());
    }
    fn set_draw(&mut self, k: u32) -> bool {
        self.ctx.draw.set(k);
        self.ctx.det()
    }
    fn set_clock(&mut self, k: f64) -> bool {
        self.ctx.clock_scale.set(k);
        self.ctx.hcache.borrow_mut().clear();
        true
    }
    fn traps(&mut self, l: &[Bld], launch: Option<&Launch>) -> bool {
        crate::pocket::guard_traps(self.ctx, l, self.tiles, launch.or(self.launch.as_ref()))
    }
    fn wedge_t100(&mut self, l: &[Bld], launch: &Launch, secs: f64) -> Option<(f64, f64)> {
        Some(wedge_times(self.ctx, l, self.tiles, launch, secs))
    }
    fn check(&mut self, l: &[Bld], base: &[Bld], launch: Option<&Launch>) -> Option<f64> {
        let ln = launch.or(self.launch.as_ref()).cloned().unwrap_or_else(|| self.ctx.launch.clone());
        Some(crate::sim::with_runs(self.ctx, Some(crate::sim::CHECK_RUNS), None, || total_score(self.ctx, l, self.tiles, base, &ln).0))
    }
}

pub fn make_scorer<'a>(ctx: &'a ScoreCtx, tiles: &'a Tiles, base: &'a [Bld], l: &[Bld]) -> Box<dyn Scorer + 'a> {
    let fs = FastScore::new(ctx, l, tiles, base, ctx.launch.clone());
    if fs.supported {
        Box::new(fs)
    } else {
        Box::new(FullScorer { ctx, tiles, base, launch: None })
    }
}

/// One start from the shared layout library (helper/library.py near: a layout another search found for a town like this
/// one, mapped onto this town's buildings by type): {id: (x, y, rot)} and its launch. The zoned seeds of a mixed run
/// start from them, the k-th zoned seed from the k-th (library_start), as layout.py's elite archive takes over its zoned
/// seeds.
#[derive(Clone, Debug, Default)]
pub struct LibraryStart {
    /// The stored layout as the town that searched it had it (its ids, types, levels, positions): library_layout maps it
    /// onto this town's buildings.
    pub stored: Vec<StoredBld>,
    pub launch: Option<Launch>,
    pub label: String,
    /// The stored town's distance from this one (helper/library.py distance): 0 = the same buildings, levels and plots.
    pub dist: f64,
}

/// One building of a stored layout: its id in the town that stored it, its type, level and place.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct StoredBld {
    pub id: i64,
    pub ty: String,
    pub lvl: i64,
    pub x: i64,
    pub y: i64,
    pub rot: i64,
}

/// A stored layout on this town's built buildings, {id: (x, y, rot)}: a building with the same id and type as a stored one
/// takes its place (the same town, or the same save searched again); the rest of a type take the type's remaining places,
/// highest level to highest level (a level-3 farm where the other town had its level-3 farm). A building whose type the
/// stored town has fewer of is left out (library_start keeps it where it is, or finds it a free spot).
pub fn library_layout(l0: &[Bld], stored: &[StoredBld]) -> Layout {
    let mut out = Layout::new();
    let mut used = vec![false; stored.len()];
    let by_id: std::collections::HashMap<i64, usize> = stored.iter().enumerate().map(|(i, s)| (s.id, i)).collect();
    let mut rest: Vec<&Bld> = Vec::new();
    for b in l0.iter().filter(|b| !b.planned) {
        match by_id.get(&b.id) {
            Some(&i) if stored[i].ty == b.ty && !used[i] => {
                out.insert(b.id, (stored[i].x, stored[i].y, stored[i].rot.rem_euclid(4)));
                used[i] = true;
            }
            _ => rest.push(b),
        }
    }
    let mut free: BTreeMap<&str, Vec<&StoredBld>> = BTreeMap::new();
    for (i, s) in stored.iter().enumerate() {
        if !used[i] {
            free.entry(s.ty.as_str()).or_default().push(s);
        }
    }
    for q in free.values_mut() {
        q.sort_by_key(|s| (-s.lvl, s.id));
        q.reverse(); // popped from the end: the highest level first
    }
    rest.sort_by_key(|b| (-b.lvl, b.id));
    for b in rest {
        if let Some(s) = free.get_mut(b.ty.as_str()).and_then(|q| q.pop()) {
            out.insert(b.id, (s.x, s.y, s.rot.rem_euclid(4)));
        }
    }
    out
}

/// The last zoned seed (its variant) of a run of n searches (onesearch.rs seeds): where a similar town's layout goes.
pub fn last_zone(n: usize, scripted: bool) -> Option<usize> {
    crate::onesearch::seeds(n.max(1), scripted).iter().filter_map(|s| if let crate::onesearch::Kind::Zone(v) = s.kind { Some(v) } else { None }).max()
}

#[derive(Clone, Debug, Default)]
pub struct SearchOpts {
    pub score: ScoreOpts,
    pub seed: u32,
    pub seconds: Option<f64>,
    pub iters: Option<u64>,
    pub plan_seconds: Option<f64>,
    pub plan_iters: Option<u64>,
    /// The whole call's time (s): set-up, the main search and the checks after it end on it. The time the checks take
    /// is measured on the current layout before the search and left over at the end; `seconds` then only says there is
    /// a search to run. None (layout.py's way): `seconds` is the anneal's own time and everything else adds to it.
    pub wall_seconds: Option<f64>,
    /// The same end for the planned-building search after it (wall_seconds is then the main search's).
    pub plan_wall_seconds: Option<f64>,
    /// This search's place among the ones run side by side (0, 1, ...): the one search's k-th seed (onesearch.rs seeds:
    /// what it starts from, which moves it makes, its aim). None: the save's layout and the usual moves, as before.
    pub mix: Option<usize>,
    /// The searches of that run (the page's cores; layout.py --jobs): onesearch.rs seeds(n) is cut there. None:
    /// as many as make `mix` the last seed.
    pub mix_base: Option<usize>,
    pub tune_launch: bool,
    pub aim_report: bool,
    pub abort: Option<Arc<std::sync::atomic::AtomicBool>>,
    /// THE SCREEN OF THE SEARCH'S BESTS (screen_bests, layout.py screen_seeds): the anneal keeps its last SCREEN_KEEP
    /// best states and the best of them by the pick's rule is the search's best, not only its last. Default off.
    pub screen_bests: bool,
    /// This search starts from the `start` layout and the score's launch as given (an elite archive entry, elite.rs), not
    /// from its seed kind's own start; the text is its origin. Its moves stay the seed's, without ruin-and-recreate (layout.py
    /// elite seeds). None: the seed's own start.
    pub own_start: Option<String>,
    /// No search: the start as given goes through the checks after a search (the keep, the staffing guard and climb, the
    /// rank): an earlier plan or an elite entry as a candidate of the final pick (layout.py known_plans rows).
    pub check_only: bool,
    /// THE SITE SWAP on the search's pick (finish::site_swap, layout.py site_swap): a swapped variant that ranks above it
    /// replaces it. Default off.
    pub site_swap: bool,
    /// GATHERER'S HUTS (gatherer::assign_huts before the search, retune_aims after it, as layout.py): default off.
    pub huts: bool,
    /// ROUNDS (rounds.rs, layout.py run_rounds): the anneal's harvests on share k of the harvest clock (round 1's rebuild
    /// seeds; ScoreCtx.clock_scale). Everything after the anneal (the hand-over, the screen, the keep, the rank) is on the
    /// game's clock. None: the game's clock.
    pub clock_scale: Option<f64>,
    /// The anneal's start and end temperatures (round 2's polish starts: layout.py POLISH_TEMP). None: the seed's own.
    pub t0: Option<f64>,
    pub t1: Option<f64>,
    /// The wedge pocket on this search's own start (round 2; layout.py: bxp anneal's opts pocket).
    pub pocket: bool,
    /// THE ROUNDS' HAND-OVER (rounds.rs; layout.py rounds_handover): after the anneal its kept bests and its best get their
    /// one exact run on the game's clock and the red-preview check; the best one the game fires is the result's "handover".
    pub handover: bool,
    /// Starts from the shared layout library (LibraryStart): the k-th zoned seed of a mixed run starts from the k-th.
    pub library: Vec<LibraryStart>,
}

/// screen_bests: the best states the anneal keeps (its last ones, and the last ones with no tile breaking the rule; layout.py
/// KEEP_BESTS / KEEP_CLEAN), and how many are assessed in full when none keeps every rule (layout.py SCREEN_MAX_ASSESS).
pub const SCREEN_KEEP: (usize, usize) = (40, 20);
pub const SCREEN_MAX_ASSESS: usize = 8;

/// THE SCREEN OF A SEARCH'S BESTS (layout.py screen_seeds with SCREEN_WANT 1, onecopy 8 Dec: the script's search had it,
/// the helper's and the website's did not). The anneal's kept best states (its score: a few runs by hand, the one exact
/// run in helper aim, with the search's own rules) are deduplicated, ordered by (build sites unreached, -check) on the
/// check (keep::check_reach), and assessed in that order (keep::assess) until one reaches every build site and finishes
/// every unlock with a launch the game fires, or SCREEN_MAX_ASSESS are assessed with none (or `deadline_ms`, after the
/// first). Returns the best assessed one by the pick's rank (keep.rs Assess::rank), a red launch never: (layout, launch,
/// assess), None when none was assessed.
pub fn screen_bests(
    ctx: &ScoreCtx,
    bests: &[(Vec<Bld>, f64, Option<Launch>)],
    dflt: &Launch,
    tiles: &Tiles,
    base: &[Bld],
    deadline_ms: Option<f64>,
) -> Option<(Vec<Bld>, Launch, crate::keep::Assess)> {
    let gd = ctx.gd.clone();
    let mut seen = std::collections::HashSet::new();
    let mut rows: Vec<(Vec<Bld>, Launch)> = Vec::new();
    for (l, _, ln) in bests {
        let ln = full_launch(&ctx.town, ln.as_ref().unwrap_or(dflt));
        let key = format!("{:?}|{:?}", l.iter().map(|b| (b.id, b.x, b.y, b.rot.rem_euclid(4))).collect::<Vec<_>>(), ln);
        if seen.insert(key) {
            rows.push((l.clone(), ln));
        }
    }
    let mut order: Vec<(usize, f64, usize)> =
        rows.iter().enumerate().map(|(i, (l, ln))| { let (c, u) = crate::keep::check_reach(ctx, l, tiles, base, ln); (u, c, i) }).collect();
    order.sort_by(|a, b| (a.0, -a.1).partial_cmp(&(b.0, -b.1)).unwrap_or(std::cmp::Ordering::Equal));
    let mut out: Option<(usize, crate::keep::Assess)> = None;
    for (n, &(_, _, i)) in order.iter().enumerate() {
        if n > 0 && deadline_ms.is_some_and(|d| crate::search::now_ms() >= d) {
            break;
        }
        let (l, ln) = &rows[i];
        let a = crate::keep::assess(ctx, l, tiles, base, ln);
        let red = !crate::rules::FirstBounce::new(ctx, l, tiles, None).ok(&gd, l, ln);
        let ok = !red && a.unreached == 0 && a.unlock_open == 0;
        if !red && out.as_ref().is_none_or(|(_, b)| a.rank().partial_cmp(&b.rank()) == Some(std::cmp::Ordering::Less)) {
            out = Some((i, a));
        }
        if ok || n + 1 >= SCREEN_MAX_ASSESS {
            break; // (the first acceptable one ends it, so past SCREEN_MAX_ASSESS none was)
        }
    }
    out.map(|(i, a)| (rows[i].0.clone(), rows[i].1.clone(), a))
}

/// With wall_seconds: the shares of the wall time kept for the screen of the search's bests and for the site swap
/// (layout.py kept SCREEN_RESERVE, 12 s of a 100 s budget, for its screen).
pub const WALL_SCREEN_SHARE: f64 = 0.10;
pub const WALL_SWAP_SHARE: f64 = 0.05;

/// The share of the wall time the steps after the anneal take out of it (screen_bests, site_swap), as they are on.
pub fn post_share(o: &SearchOpts) -> f64 {
    (if o.screen_bests { WALL_SCREEN_SHARE } else { 0.0 }) + (if o.site_swap { WALL_SWAP_SHARE } else { 0.0 })
}


/// Which shared-library start the zoned seed Zone(v) takes, if any: the same town's layouts (dist 0) go to the first zoned
/// seeds, one each (their win on his shuffled save: +23 % at 8 of 8); a similar town's layout only to the run's last zoned
/// seed, the one worth least (8 Dec, his 7 Dec 04:38 save with the 19:45 save's pick on the first zoned seed: -0.55 %, the
/// zoned start it took was the run's best in 1 of 8). tools/layout.py elite_seed_assign is the same rule.
pub fn library_pick(lib: &[LibraryStart], v: usize, last_zone: Option<usize>) -> Option<&LibraryStart> {
    let same: Vec<&LibraryStart> = lib.iter().filter(|s| s.dist <= 0.0).collect();
    if let Some(s) = same.get(v) {
        return Some(s);
    }
    if Some(v) == last_zone && v >= same.len() {
        return lib.iter().find(|s| s.dist > 0.0);
    }
    None
}

/// A shared-library start on this town (tools/layout.py elite_repair, by position): a building takes its stored position
/// when those cells are owned and free; the rest keep their own spot when it is free, else take the first free one. None
/// when a building finds no room, or when fewer than half of the stored positions fit (a town too unlike this one).
pub fn library_start(gd: &GameData, l0: &[Bld], tiles: &Tiles, s: &LibraryStart, launch: &Launch) -> Option<(Vec<Bld>, Launch, String)> {
    use crate::geometry::{cells_of, tkey};
    let map = library_layout(l0, &s.stored);
    let mut occ: rustc_hash::FxHashSet<i64> = Default::default();
    let fits = |b: &Bld, occ: &rustc_hash::FxHashSet<i64>| cells_of(gd, b).iter().all(|&(x, y)| tiles.contains(&tkey(x, y)) && !occ.contains(&tkey(x, y)));
    let mut out: Vec<Option<Bld>> = vec![None; l0.len()];
    let mut placed = 0usize;
    for (i, b) in l0.iter().enumerate() {
        let Some(&(x, y, rot)) = map.get(&b.id) else { continue };
        let c = Bld { x, y, rot: rot.rem_euclid(4), ..b.clone() };
        if fits(&c, &occ) {
            occ.extend(cells_of(gd, &c).into_iter().map(|(x, y)| tkey(x, y)));
            out[i] = Some(c);
            placed += 1;
        }
    }
    if map.is_empty() || placed * 2 < map.len() {
        return None;
    }
    let mut moved_back = 0usize;
    for (i, b) in l0.iter().enumerate() {
        if out[i].is_some() {
            continue;
        }
        let c = if fits(b, &occ) {
            b.clone()
        } else {
            let now: Vec<Bld> = out.iter().flatten().cloned().collect();
            let p = place_free(gd, &now, tiles, &b.ty, b.id)?;
            moved_back += 1;
            Bld { x: p.x, y: p.y, rot: p.rot, ..b.clone() }
        };
        occ.extend(cells_of(gd, &c).into_iter().map(|(x, y)| tkey(x, y)));
        out[i] = Some(c);
    }
    let l: Vec<Bld> = out.into_iter().flatten().collect();
    let ln = s.launch.clone().map(|x| Launch { staff: None, ..x }).unwrap_or_else(|| launch.clone());
    let what = if s.label.is_empty() { "the shared library".to_string() } else { s.label.clone() };
    Some((l, ln, format!("{what}: {placed} of {} buildings at their stored place, {moved_back} moved to a free spot", l0.len())))
}

/// With wall_seconds: the shares of the wall time by which the seed's setup stops looking further: its start (the wedge
/// pocket scan: 6-20 s on a big town with every core searching) and then the start's harvester fix (3-10 s). Without
/// them 3 of 12 searches of a 30 s run on such a town had no time left for a single trial move.
/// With wall_seconds: what ranking the search's best against the current layout takes, x the current layout's checks (a
/// best layout with a fast wedge takes far longer to fly than the town as it stands: 4-5x on a big town); with the
/// staffing climb's least time it comes off the search's time, beside WALL_CHECK_SLACK.
pub const WALL_AFTER_CHECKS: f64 = 5.0;
pub const WALL_END_CHECKS: f64 = 2.0; // x the checks' own time (tail_s)
pub const WALL_END_MIN: f64 = 0.5;
pub const WALL_START_SHARE: f64 = 0.25;
pub const WALL_SETUP_SHARE: f64 = 0.45;
/// With wall_seconds: the share of the time left that the search itself always gets, however slow the checks are.
pub const WALL_MIN_SEARCH: f64 = 0.5;
/// With wall_seconds: the least time left after the tidy pass worth a climb of its own (tidy::polish). The tidy's share
/// is held back before anyone knows whether the pick has anything to tidy (on a big town most seeds do not: they
/// answered 16-22 s before a 2-minute search's end), so what is left is searched from the pick.
pub const WALL_POLISH_MIN: f64 = 1.0;
/// With wall_seconds: how much longer than the current layout's checks the best layout's may take.
pub const WALL_CHECK_SLACK: f64 = 1.3;

/// The anneal's seconds when `left` s remain and the checks after it need about `check` s.
pub fn anneal_seconds(left: f64, check: f64) -> f64 {
    (left - check * WALL_CHECK_SLACK).max(left * WALL_MIN_SEARCH).max(0.05)
}

/// Ruin-and-recreate / block moves' shares of the trial moves on the zoned, funnel and top-block seeds (layout.py
/// RUIN_DEFAULT: --ruin / --block-move), and the polish seeds' start temperature (layout.py POLISH_TEMP).
pub const MIX_RUIN: (f64, f64) = (0.05, 0.02);
pub const POLISH_T0: f64 = 5.0;

/// layout.search's harvest counters: simulated runs asked for / reused over the main search's evaluations.
#[derive(Clone, Copy, Debug, Default)]
pub struct HarvestCounts {
    pub runs: u64,
    pub reused: u64,
    pub evals: u64,
}

#[derive(Clone, Debug)]
pub struct SearchProgress {
    pub iters: u64,
    pub best: f64,
    pub current: f64,
    pub elapsed_ms: f64,
    pub phase: u8,
    /// single harvests simulated so far by this search
    pub harvests: u64,
    /// ids of the buildings the best layout so far has moved or turned from the save
    pub changed: Vec<i64>,
    /// the best layout so far, when it changed since the last report that carried one (AnnealProgress.found)
    pub found: Option<Found>,
    /// how the current layout ranks (keep.rs Assess::rank), with wall_seconds only (it is checked before the search)
    pub current_rank: Option<(usize, usize, f64)>,
    /// and what it leaves unbuilt, by name (sites never reached, unlocks not finished): the start report only
    pub current_leaves: Option<(Vec<String>, Vec<String>)>,
    /// the current layout itself, in the one report (no search numbers yet) sent before the search when it is checked
    pub start: Option<Found>,
}

/// A layout the search has found so far: what a caller that stops the search keeps.
#[derive(Clone, Debug)]
pub struct Found {
    pub layout: Vec<Bld>,
    pub launch: Launch,
    pub staff: BTreeMap<i64, String>,
    /// (staffing, changes, crew) as staffing::plan_json, when the search may change who works where.
    pub staffing: Option<(Value, Value, Value)>,
}

pub struct SearchRun {
    pub result: Value,
    pub buildings: Vec<Bld>,
    pub main_iters: u64,
    pub main_elapsed_ms: f64,
    pub main_score: f64,
    /// The main search's simulated runs asked for / reused, and trials its screen rejected.
    pub harvest: Option<HarvestCounts>,
    pub screened: Option<u64>,
}

/// The current layout at its re-tuned launch (layout.py known_plans' "current (save), re-tuned launch", _retune_row):
/// sim::best_launch on the layout as it stands, from where a search starts (sim::start_launch_range), and its assessment.
/// None when the re-tune keeps that launch or finds none the game fires. On his 4 Dec 20:08 save the save's own launch
/// left 2 build sites unreached and the re-tuned one reached every site (onesearch2).
pub fn retuned_current(ctx: &ScoreCtx, current: &[Bld], tiles: &Tiles, base: &[Bld]) -> Option<(Launch, crate::keep::Assess)> {
    let cur = crate::sim::reachable_launch(&full_launch(&ctx.town, &ctx.launch), crate::sim::start_launch_range(ctx, tiles));
    let (bl, v, _) = crate::sim::best_launch(ctx, current, tiles, &cur, 0.25, 5.0, None, &mut |_| {});
    if !v.is_finite() {
        return None;
    }
    let bl = full_launch(&ctx.town, &bl);
    if bl == cur {
        return None;
    }
    let a = crate::keep::assess(ctx, current, tiles, base, &bl);
    Some((bl, a))
}

/// search(gd, town, start, opts, on_progress): layout.py's search for the town (whole budget, no early stop).
pub fn search(
    gd: Arc<GameData>,
    town: Arc<Town>,
    start: Option<&Layout>,
    opts: &SearchOpts,
    on_progress: &mut dyn FnMut(&SearchProgress),
    log: &mut dyn FnMut(String),
) -> Result<SearchRun, String> {
    let so = &opts.score;
    let call_t0 = crate::search::now_ms();
    let elapsed_s = || (crate::search::now_ms() - call_t0) / 1000.0;
    let mut ctx = ctx_for(gd.clone(), town.clone(), so);
    let st = build_start(&ctx, &so.start_opts())?;
    // GATHERER'S HUTS (gatherer::assign_huts, layout.py's before its search): who works each hut and its direction, on
    // the start, fixed for the search (retune_aims redoes the directions on the final layout below)
    let huts = opts.huts && crate::gatherer::has_hut(&st.start) && sim_mode(&ctx);
    if huts {
        let ln0 = ctx.launch.clone();
        for line in crate::gatherer::assign_huts(&mut ctx, &st.start, &st.tiles, &ln0) {
            log(line);
        }
    }
    // (the context as an argument, not captured: the choice of the huts' directions after the pick writes to it)
    // (a layout the page may offer, a stopped search's best or its start: at a launch the game fires, never a red one;
    // re-aimed by the launch gate, rules::firing_launch, or not offered when none fires)
    let found_of = |ctx: &ScoreCtx, f: &Option<(Vec<Bld>, Option<Launch>)>, dflt: &Launch, tiles: &Tiles| {
        f.as_ref().and_then(|(l, ln)| {
            let launch = full_launch(&ctx.town, ln.as_ref().unwrap_or(dflt));
            let launch = if !crate::sim::sim_mode(ctx) {
                launch
            } else {
                match crate::rules::firing_launch(ctx, l, tiles, &launch, None) {
                    Ok(None) => launch,
                    Ok(Some((near, _))) => near,
                    Err(_) => return None,
                }
            };
            let staffing = so.staff_moves.then(|| crate::staffing::plan_json(ctx, l, &crate::sim::stage_mask(l, false), &launch));
            Some(Found { layout: l.clone(), launch, staff: ctx.staff.borrow().iter().map(|(k, v)| (*k, v.clone())).collect(), staffing })
        })
    };
    let base = st.base;
    let tiles = st.tiles;
    let late = st.late;
    let mut l0 = st.start;
    let current = l0.clone(); // the save's own layout (keep::keep_current), before any other start
    if let Some(s) = start {
        for b in l0.iter_mut() {
            if let Some(&(x, y, r)) = s.get(&b.id) {
                b.x = x;
                b.y = y;
                b.rot = r;
            }
        }
    }
    let mut launch = ctx.launch.clone();
    // the seed source (seed_hook.rs, off by default): this seed's start layout and the tuned launch's start
    let mut seed_origin: Option<String> = None;
    if so.strategy_seeds == Some(true) && opts.mix.is_none() {
        let tms = so.strategy_table_ms.unwrap_or(crate::seed_hook::TABLE_MS);
        match crate::seed_hook::strategy_starts(&ctx, &l0, &tiles, &base, &launch, &[opts.seed], tms, 0, log) {
            Ok(mut v) if !v.is_empty() => {
                let s = v.swap_remove(0);
                log(format!("seed {} starts from {}", opts.seed, s.origin));
                l0 = s.layout;
                launch = s.launch;
                seed_origin = Some(s.origin);
            }
            Ok(_) => log("note: strategy seeds gave no start; the search starts from the save".into()),
            Err(e) => log(format!("note: strategy seeds off: {e}")),
        }
    }
    // every Gold Mine without a worker, built or planned: chosen on the current layout, before a mixed start replaces it, so
    // every search of the mix scores with the same workers
    staff_planned(&ctx, &l0, &tiles, so, &launch, log);
    // the one search's seed (onesearch.rs, as layout.py builds its seeds): this search's start, moves and aim
    use crate::onesearch::Kind;
    let scripted = ctx.aim.get() == crate::harvest::AimMode::Scripted;
    let one = opts.mix.map(|k| {
        // the run's searches (the page's cores); without it, at least this one's place
        let n = opts.mix_base.unwrap_or(k + 1).max(k + 1);
        let strategy = so.strategy_seeds.unwrap_or(crate::onesearch::STRATEGY_SEEDS);
        crate::onesearch::seeds_with(n, scripted, crate::onesearch::facts(&ctx, &l0, &tiles), None, strategy)[k]
    });
    // a timed search: its setup has its share of the wall time (WALL_START_SHARE, then WALL_SETUP_SHARE for the fix)
    let setup_wall = opts.wall_seconds.filter(|_| opts.iters.unwrap_or(0) == 0);
    let setup_by = |share: f64| setup_wall.map_or(f64::INFINITY, |w| call_t0 + w * share * 1000.0);
    ctx.setup_until_ms.set(setup_by(WALL_START_SHARE));
    let kind = one.as_ref().map(|s| s.kind);
    let mut hand = one.as_ref().map(|s| s.hand).unwrap_or(false);
    // the run's last zoned seed (library_pick: where a similar town's layout goes)
    let last_zone = opts.mix.and_then(|k| last_zone(opts.mix_base.unwrap_or(k + 1).max(k + 1), scripted));
    if let Some(seed) = one {
        let named = |what: crate::seeds::Strategy, variant: usize| {
            let table_ms = opts.wall_seconds.map(|w| (w * 100.0).clamp(300.0, crate::seed_hook::TABLE_MS)).unwrap_or(crate::seed_hook::TABLE_MS);
            crate::seeds::named_start(&ctx, &l0, &tiles, &base, &launch, what, variant, opts.seed, table_ms)
        };
        let s: Option<crate::clusters::Start> = if opts.own_start.is_some() { None } else { match seed.kind {
            Kind::Pack(v) => crate::clusters::PackSeq::new(&ctx, &l0, &tiles, &base, &launch).pack(v, &mut |_| {}),
            Kind::Cluster(v) => crate::clusters::fortress_start(&ctx, &l0, &tiles, &base, &launch, v, &mut |_| {}),
            Kind::Save | Kind::Polish(_) => None,
            Kind::Random => {
                let (l, o) = crate::clusters::random_start(&gd, &l0, &tiles, opts.seed as u64);
                Some((l, launch.clone(), o))
            }
            Kind::Hub(v) => named(crate::seeds::Strategy::Hub, v),
            Kind::Pocket(v) => named(crate::seeds::Strategy::Pocket, v),
            Kind::Stone(v) => named(crate::seeds::Strategy::Stone, v),
            Kind::Table(v) => named(crate::seeds::Strategy::Table, v),
            // the shared library's v-th layout (LibraryStart), else (none, or too unlike this town) the zoned start
            Kind::Zone(v) => library_pick(&opts.library, v, last_zone)
                .and_then(|s| library_start(&gd, &l0, &tiles, s, &launch))
                .or_else(|| named(crate::seeds::Strategy::Zone, v)),
            Kind::Funnel(v) => named(crate::seeds::Strategy::Funnel, v),
            Kind::TopFree(v) => named(crate::seeds::Strategy::TopFree, v),
            Kind::WellFort(v) => named(crate::seeds::Strategy::WellFort, v),
            Kind::Gap(v) => named(crate::seeds::Strategy::Gap, v),
        } };
        let what = match seed.kind {
            Kind::Polish(v) => format!("the save, polished (local moves at temperature {} down to 0.3; polish seed {})", POLISH_T0, v),
            _ => "the save".to_string(),
        };
        let mut origin = match s {
            Some((l, ln, o)) if is_valid(&gd, &l, &tiles) => {
                l0 = l;
                if opts.tune_launch {
                    launch = ln; // without the tuned launch the search scores at the save's
                }
                o
            }
            _ => opts.own_start.clone().unwrap_or(what),
        };
        // the wedge pocket on this seed's start (onesearch POCKET_ALL; layout.py: bxp anneal's opts pocket)
        if seed.pocket && ctx.det() {
            if let Some((l2, ln2, w)) = crate::zones::pocket_start(&ctx, &l0, &tiles, &launch, 0) {
                l0 = l2;
                if opts.tune_launch {
                    launch = ln2;
                }
                origin += &format!(", with the {w}");
            }
        }
        if seed.hand {
            origin += ", searched in human aim";
        }
        seed_origin = Some(origin);
    }
    // round 2's start (rounds.rs; layout.py: bxp anneal's opts pocket): the wedge pocket on its own start
    let mut pocket_note: Option<String> = None;
    if opts.pocket && one.is_none() && ctx.det() {
        if let Some((l2, ln2, w)) = crate::zones::pocket_start(&ctx, &l0, &tiles, &launch, 0) {
            l0 = l2;
            launch = ln2;
            pocket_note = Some(w);
        }
    }
    // WEDGE LOCK (onesearch::LOCK_WEDGE, as bxp anneal's opts lock_wedge): the Wishing Well in its wedge and the launch in
    // it for the whole search; a start without the Well in a wedge gets the wedge pocket first. Helper aim only.
    // The hand-aim seed too: a hand cannot aim a wedge, so with a wedge to lock that seed is searched in helper aim with
    // the lock like the others (8 Dec: his v0.2.60 search could otherwise pick a hand seed's launch, out of the wedge).
    let mut lock: Option<crate::zones::WedgeLock> = None;
    if one.is_none() {
        if let Some(o) = &opts.own_start {
            // an elite entry or earlier plan checked as it is (check_only), or a round-2 start (with its wedge pocket)
            seed_origin = Some(match &pocket_note {
                Some(w) => format!("{o}, {w}"),
                None => o.clone(),
            });
        }
    }
    if crate::onesearch::LOCK_WEDGE && ctx.det() && !opts.check_only {
        let mut got = crate::zones::lock_any(&ctx, &l0, &tiles, &launch);
        // A start with no wedge of its own (no bottom-row cell where the Well gets the whole crew to top speed) in a town
        // whose own layout has one: the search starts from the town's layout with its wedge instead, so every seed of the
        // run is locked and none can offer a launch out of the wedge (8 Dec: a seed with no lock was searched unlocked
        // and the page takes the best-ranked seed).
        let mut fell = false;
        if got.is_none() && l0.iter().zip(&current).any(|(a, b)| (a.x, a.y, a.rot) != (b.x, b.y, b.rot)) {
            got = crate::zones::lock_any(&ctx, &current, &tiles, &ctx.launch);
            fell = got.is_some();
        }
        if let Some((l2, ln2, k, changed)) = got {
            l0 = l2;
            launch = ln2;
            if let Some(o) = seed_origin.as_mut() {
                if hand {
                    *o = o.replace(", searched in human aim", "");
                }
                if fell {
                    *o += ": no wedge the crew leaves at top speed on this start, so the search starts from the current layout";
                }
                if let Some(w) = changed {
                    *o += &format!(", with the {w}");
                }
                *o += &format!("; wedge lock: on, {}", k.what);
            }
            hand = false;
            log(format!("wedge lock: {}", k.what));
            lock = Some(k);
        }
    }
    // never silent: the seed's origin (the page's summary and the helper's searches.jsonl) says whether the wedge is locked
    if lock.is_none() {
        let why = if !crate::onesearch::LOCK_WEDGE {
            "off (onesearch LOCK_WEDGE)"
        } else if !ctx.det() {
            "off (no one-run scoring: hand aim, or no fixed frame time)"
        } else {
            "off (no wedge: no Wishing Well whose wedge gets the crew to top speed, and no slot beside an unbought plot)"
        };
        log(format!("wedge lock: {why}"));
        if let Some(o) = seed_origin.as_mut() {
            *o += &format!("; wedge lock: {why}");
        }
    }
    // WEDGE LOCK: the current layout's own wedge (its Well already standing in a fast wedge) and that wedge's launch: under
    // the lock the current layout is weighed, reported to the page as the start, and kept only there, never at a launch
    // out of the wedge (8 Dec: his v0.2.60 search kept the current layout at x 3.99, 25 degrees; and the page, when a search
    // is stopped with nothing ranked above the start, offers the start it was told)
    let cur_wedge: Option<(Launch, crate::zones::WedgeLock)> = lock.as_ref().and_then(|_| crate::zones::lock_own(&ctx, &current, &tiles, &ctx.launch));
    // NO RESOURCE TILE INSIDE THE CLUSTER (enclosed.rs, the maintainer 8 Dec): this seed's start with its harvesters out in the
    // field and its block of buildings packed with no hole, whatever the start's kind; the wedge lock's buildings stay
    // and the result must still hold the lock. Before the edge-safe start, which then only swaps resource tiles.
    let mut cleared: Option<crate::enclosed::Cleared> = None;
    if ctx.enclosed && !opts.check_only {
        let c = clear_start_checked(&ctx, &mut l0, &tiles, &launch, lock.as_ref());
        if c.before > 0 || c.out > 0 {
            log(c.text());
            if let Some(o) = seed_origin.as_mut() {
                *o += &format!("; block packed gap-free ({} buildings moved, {} harvesters out in the field, {} resource tiles put out into the field, {} left inside)", c.moved, c.out, c.evicted, c.left);
            }
        }
        cleared = Some(c);
    }
    // EDGE-SAFE START (seeds::EDGE_SAFE, as bxp anneal's opts edge_safe): the start's pierced slabs and trees off the town's
    // edge cells, where a piercing worker leaves the town. Helper aim only (one-run scoring), the hand-aim seed excepted.
    if crate::seeds::EDGE_SAFE && !hand && ctx.det() {
        let keep = lock.as_ref().map(|k| k.fixed.clone()).unwrap_or_default(); // the lock's buildings stay where it put them
        let n = crate::seeds::edge_safe(&ctx, &mut l0, &tiles, &launch, &keep);
        let left = crate::seeds::edge_count(&ctx, &l0, &tiles, &launch);
        if n > 0 || left > 0 {
            log(format!("edge-safe start: {n} pierced tiles moved off the town's edge, {left} left on it"));
        }
        if ctx.edge_depth > 1 {
            let near = crate::seeds::edge_count_within(&ctx, &l0, &tiles, &launch, ctx.edge_depth);
            log(format!("edge-safe start, {} cells deep: {near} pierced tiles left within that of a wall", ctx.edge_depth));
        }
    }
    // EVERY HARVESTER NEXT TO ITS RESOURCE (reach.rs, mineedge 8 Dec): the start's stranded harvesters to the spot with
    // the most tiles of their resource in range, keeping the edge rule, the enclosed rule, the wedge lock and a legal launch
    let mut reached: Option<crate::reach::Fixed> = None;
    // THE RING RULE FIRST: the trades made on the search's best (fix_ring_checked), when they lowered its count
    let mut ring_after: Option<crate::reach::RingFixed> = None;
    let mut ring_blocked: Option<[u64; 6]> = None;
    if ctx.reach && !opts.check_only {
        ctx.setup_until_ms.set(setup_by(WALL_SETUP_SHARE));
        let f = fix_start_checked(&ctx, &mut l0, &tiles, &launch, lock.as_ref(), !hand);
        if f.before > 0 || f.ring.before > 0 || f.space.before > 0 {
            log(f.text());
        }
        if let Some(o) = seed_origin.as_mut() {
            if f.before > 0 {
                *o += &format!("; {} of {} bad harvesters (nothing in range, or on the wall rows) moved next to their resource", f.moved.len(), f.before);
            }
            if f.ring.before > 0 {
                *o += &format!("; ring rule: {} of {} tiles of another resource in a harvester's range traded out", f.ring.before - f.ring.left, f.ring.before);
            }
            if f.space.before > 0 {
                *o += &format!("; spacing: {} harvesters moved, {} -> {} ring cells shared by harvesters of one type", f.space.moved.len(), f.space.before, f.space.left);
            }
        }
        reached = Some(f);
    }
    // ruin and recreate: on the zoned, funnel and top-block seeds only (layout.py: on every seed it changed the old seeds'
    // random streams and town-1819 lost)
    let ruin = match kind {
        Some(k) if crate::onesearch::ruins(k) && opts.own_start.is_none() => Some(crate::zones::RuinOpts::new(&ctx, &l0, &tiles, MIX_RUIN.0, MIX_RUIN.1)),
        _ => None,
    };
    let t0 = opts.t0.filter(|t| *t > 0.0).unwrap_or(if matches!(kind, Some(Kind::Polish(_))) && opts.own_start.is_none() { POLISH_T0 } else { AnnealOpts::default().t0 });
    let t1 = opts.t1.filter(|t| *t > 0.0).unwrap_or(AnnealOpts::default().t1);
    // the hand-aim seed (layout.py: the last base seed in scripted aim) anneals on a hand-aim context; what it finds is
    // judged in the run's own aim below (the keep, the rank, the score)
    // ROUNDS: round 1's rebuild seeds anneal on a share of the harvest clock, on a context of their own like the hand-aim
    // seed's: what the anneal caches on the short clock never reaches the checks after it, which are on the game's clock
    let scaled = opts.clock_scale.filter(|k| k.is_finite() && *k > 0.0 && *k < 1.0).map(|k| k.clamp(0.2, 1.0));
    let hctx = (hand || scaled.is_some()).then(|| {
        let aim = if hand { Some(crate::harvest::AimMode::Human) } else { so.aim };
        let mut h = ctx_for(gd.clone(), town.clone(), &ScoreOpts { aim, ..so.clone() });
        *h.staff.borrow_mut() = ctx.staff.borrow().clone();
        h.hut_aim = ctx.hut_aim.clone();
        // the run's own price table (score::values: in helper aim the one exact run on the game's clock), not one of its
        // own: what this seed finds is ranked on the run's table below
        let _ = crate::score::values(&ctx);
        *h.values_cache.borrow_mut() = ctx.values_cache.borrow().clone();
        if let Some(k) = scaled {
            h.clock_scale.set(k);
        }
        h
    });
    let sctx: &ScoreCtx = hctx.as_ref().unwrap_or(&ctx);
    let plan = !late.is_empty() || l0.iter().any(|b| b.planned && b.id >= 2000);
    let sim = sim_mode(&ctx);
    // staff: staffing moves too (the main search; stage 2 places planned buildings only, after the staffing guard)
    let tune_of = |c: &ScoreCtx, l: &Launch, staff: bool| {
        if sim && opts.tune_launch {
            let xr = aim_launch_range(c, &tiles); // by hand: only where the player can walk the launcher
            let sr = crate::sim::start_launch_range(c, &tiles); // hand aim starts where a walked search starts
            Some(Tune { launch: reachable_launch(&full_launch(&town, l), sr), xr, mv: launch_move, staff: if so.staff_moves && staff { crate::staffing::StaffMoves::new(c, &l0) } else { None } })
        } else {
            None
        }
    };
    ctx.setup_until_ms.set(f64::INFINITY); // the setup is over: the steps after the search have their own times
    // THE TIDY PASS (tidy.rs) after the pick: helper aim (one exact run) only, as layout.py's final pick
    let tidy_on = sim && ctx.det() && !hand && !opts.check_only;
    let mut tidy_reserved = 0.0f64;
    // THE HUTS' DIRECTIONS on the pick (choose_hut_dirs below): one-run scoring only, where the helper writes them
    let hut_on = sim && ctx.det() && !hand && so.hut_choose.unwrap_or(crate::gatherer::CHOOSE);
    let mut hut_reserved = 0.0f64;
    let mut best: Vec<Bld>;
    let mut launch_best = launch.clone();
    let mut iters = 0u64;
    let mut ms = 0.0;
    let mut main_score = f64::NAN;
    let mut harvest: Option<HarvestCounts> = None;
    let mut screened: Option<u64> = None;
    let mut cur_assess: Option<crate::keep::Assess> = None;
    let mut screened_a: Option<crate::keep::Assess> = None; // the screen's assessment of the search's best (screen_bests)
    let mut tail_s: f64 = 0.0; // with a wall time: the checks after the screen and the site swap (the current layout's, timed)
    let mut handover: Option<Value> = None; // the rounds' hand-over row (opts.handover)
    // the current layout at its re-tuned launch: a candidate beside the save's own (layout.py known_plans), weighed by one
    // search of a run (mix 0, or a lone search), as layout.py weighs it once
    // (not under the wedge lock: the current layout is weighed at its own wedge's launch only)
    let retune_here = sim && opts.tune_launch && opts.mix.is_none_or(|k| k == 0) && lock.is_none();
    let mut retuned: Option<Option<(Launch, crate::keep::Assess)>> = None;
    let mut score_s = 0.0;
    let mut end_s = WALL_END_MIN; // with a wall time: kept free at the end (WALL_END_CHECKS)
    let mut last = SearchProgress { iters: 0, best: f64::NAN, current: f64::NAN, elapsed_ms: 0.0, phase: 1, harvests: 0, changed: vec![], found: None, current_rank: None, current_leaves: None, start: None };
    if opts.iters.unwrap_or(0) == 0 && opts.seconds.unwrap_or(0.0).partial_cmp(&0.0) != Some(std::cmp::Ordering::Greater) {
        best = l0.clone();
    } else {
        // with a wall time: the checks after the search, timed on the current layout (they are needed anyway), come out
        // of it
        let mut seconds = opts.seconds;
        if let Some(wall) = opts.wall_seconds {
            if retune_here {
                // before the search, out of its wall time (it is not one of the checks after it)
                retuned = Some(retuned_current(&ctx, &current, &tiles, &base));
            }
            let t = crate::search::now_ms();
            // (under the wedge lock: at its own wedge's launch, when it has one)
            let cur_ln = cur_wedge.as_ref().map(|w| w.0.clone()).unwrap_or_else(|| ctx.launch.clone());
            if sim {
                cur_assess = Some(crate::keep::assess(&ctx, &current, &tiles, &base, &cur_ln));
            }
            let ts = crate::search::now_ms();
            let _ = score_blds(&ctx, &current, &tiles, &base, &ctx.launch, true);
            let now = crate::search::now_ms();
            score_s = (now - ts) / 1000.0;
            // with planned buildings to place, the score comes after their own search
            let check_s = if plan { (ts - t) / 1000.0 } else { (now - t) / 1000.0 };
            let c = found_of(&ctx, &Some((current.clone(), Some(cur_ln))), &launch, &tiles);
            on_progress(&SearchProgress {
                start: c,
                current_rank: cur_assess.as_ref().map(|a| a.rank()),
                current_leaves: cur_assess.as_ref().map(|a| (a.unreached_names.clone(), a.unlock_names.clone())),
                ..last.clone()
            });
            // the screen and the site swap after it come out of the search's time too (their shares of the wall time)
            tail_s = check_s * WALL_CHECK_SLACK;
            let after = check_s * WALL_AFTER_CHECKS + if so.staff_moves { crate::staffing::RESTAFF_WALL_MIN } else { 0.0 };
            let left = wall - elapsed_s() - wall * post_share(opts);
            // (still never under WALL_MIN_SEARCH of what is left, however much is reserved)
            seconds = Some(anneal_seconds(left - after, check_s).max(left * WALL_MIN_SEARCH));
            if tidy_on {
                // the tidy pass after the pick gets its share of the search's own time (tidy.rs WALL_SHARE)
                tidy_reserved = seconds.unwrap_or(0.0) * crate::tidy::WALL_SHARE;
                seconds = seconds.map(|x| x * (1.0 - crate::tidy::WALL_SHARE));
            }
            if hut_on && !crate::gatherer::choosable(&ctx, &l0).is_empty() {
                // the choice of the huts' directions after the pick gets a small share too (gatherer::CHOOSE_WALL_SHARE)
                hut_reserved = (seconds.unwrap_or(0.0) * crate::gatherer::CHOOSE_WALL_SHARE).min(crate::gatherer::CHOOSE_WALL_MAX);
                seconds = seconds.map(|x| x - hut_reserved);
            }
        }
        // after the last timed step (the huts' choice, the staffing, the tidy) the results are still judged: the launch gate,
        // the next harvests, the reports (1-2 s on a big town with every core searching), kept free at the end
        end_s = (tail_s * WALL_END_CHECKS).max(WALL_END_MIN);
        let mut res = anneal(
            &gd,
            &l0,
            &tiles,
            &base,
            &mut |l| make_scorer(sctx, &tiles, &base, l),
            AnnealOpts {
                seed: opts.seed,
                iters: opts.iters.filter(|x| *x > 0),
                seconds: if opts.iters.unwrap_or(0) > 0 { None } else { seconds },
                abort: opts.abort.clone(),
                tune: tune_of(sctx, &launch, true).map(|mut t| {
                    if lock.as_ref().is_some_and(|k| !k.allows(&t.launch)) {
                        t.launch = full_launch(&town, &launch);
                    }
                    t
                }),
                lock: lock.clone(),
                screen: screen_of(sctx, so.screen_z),
                repair: Some(repair_info(sctx, &l0)),
                launch_rule: if sim { Some(crate::rules::launch_rule(sctx, &l0, &tiles, Some(launch.clone()))) } else { None },
                t0,
                t1,
                ruin,
                // FORTRESS TO THE SITES (search.rs FortMove): the browser search gets the same move as layout.py's
                fort: crate::search::FortMove::new(sctx, &l0, crate::search::FORT_P, crate::search::FORT_START_SPOTS),
                // TRADE MOVES (search.rs): the browser and helper search get the same move as layout.py's
                trade_p: crate::search::TRADE_P,
                keep_bests: if (opts.screen_bests || opts.handover) && sim { SCREEN_KEEP.0 } else { 0 },
                keep_clean: if (opts.screen_bests || opts.handover) && sim { SCREEN_KEEP.1 } else { 0 },
                exit_p: crate::search::EXIT_P,
                // HELD MOVES (search.rs): the browser and helper search get the same move as layout.py's (one-run scoring)
                held_p: if sctx.det() { so.held_p.unwrap_or(crate::search::HELD_P) } else { 0.0 },
                // EDGE RULE (seeds::EDGE_HARD): with the edge-safe start, no move puts a pierced slab or tree back on the edge
                edge_hard: if sctx.edge_hard && !hand && sctx.det() { crate::seeds::edge_pierced(sctx, &l0, &launch) } else { vec![] },
                edge_depth: sctx.edge_depth,
                // ENCLOSED RULE (enclosed.rs): no move closes a resource tile in
                enclosed: sctx.enclosed,
                // REACH RULE (reach.rs): no move leaves one more harvester with nothing of its resource in range
                reach: if sctx.reach { crate::reach::marks(sctx, &l0, &launch, sctx.edge_hard && !hand && sctx.det()) } else { Default::default() },
                clock_until: 0.0,
                draw_every: crate::search::draw_every(sctx),
                ..Default::default()
            },
            &mut |p: &AnnealProgress| {
                last = SearchProgress {
                    iters: p.iters,
                    best: p.best,
                    current: p.current,
                    elapsed_ms: p.elapsed_ms,
                    phase: 1,
                    harvests: p.harvests,
                    changed: p.changed.clone(),
                    found: found_of(&ctx, &p.found, &launch, &tiles),
                    current_rank: cur_assess.as_ref().map(|a| a.rank()),
                    current_leaves: None,
                    start: None,
                };
                on_progress(&last);
            },
        );
        if let Some(k) = scaled {
            if let Some(o) = seed_origin.as_mut() {
                *o += &format!(" (round 1, on {k} of the clock)");
            }
        }
        // the search is over; what is left is checking its best layout (assess, score): say so
        last.found = None;
        last.phase = 3;
        on_progress(&last);
        harvest = res.harvest.map(|h| HarvestCounts { runs: h.runs, reused: h.reused, evals: h.evals });
        screened = Some(res.screened);
        best = res.layout;
        launch_best = res.launch.unwrap_or(launch.clone());
        // THE RING RULE FIRST (ringzero): what the search's best still has, the start's trades tried again on it (the town
        // has changed since the start); fewer is kept whatever the score, and the kept bests (which have the best's count)
        // are then no candidates
        if sctx.reach && sctx.ring && !opts.check_only {
            let f = fix_ring_checked(&ctx, &mut best, &tiles, &launch_best, lock.as_ref(), !hand);
            if f.before > 0 {
                log(format!("ring rule after the search: {} of {} tiles of another resource in a harvester's range traded out ({} trades)",
                            f.before - f.left, f.before, f.trades.len()));
            }
            if f.left < f.before {
                res.bests.clear();
                res.score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
            }
            if f.before > 0 {
                ring_after = Some(f);
            }
        }
        if sctx.edge_hard && sctx.det() {
            log(format!("edge rule: {} trial moves undone; {} pierced slabs or trees on wall-side cells after the search, {} within {} cells of a wall",
                        res.edge_rejected, crate::seeds::edge_count(&ctx, &best, &tiles, &launch_best),
                        crate::seeds::edge_count_within(&ctx, &best, &tiles, &launch_best, ctx.edge_depth), ctx.edge_depth));
        }
        if sctx.enclosed {
            log(format!("enclosed rule: {} trial moves undone; {} resource tiles inside the building cluster after the search",
                        res.enclosed_rejected, crate::enclosed::count(&gd, &best, &tiles)));
        }
        if sctx.reach {
            let mk = crate::reach::marks(&ctx, &best, &launch_best, ctx.edge_hard && ctx.det());
            log(format!("reach rule: {} trial moves undone; {} bad harvesters (nothing of their resource in range, or on the wall rows) after the search",
                        res.reach_rejected, crate::reach::count(&gd, &best, &tiles, &mk)));
            if mk.ring {
                let b = res.ring_blocked;
                ring_blocked = Some(b);
                log(format!("ring rule: {} trial moves undone, {} kept for the count alone (the count before the score), {} that would have lowered it undone by another rule (edge {}, reach {}, spacing {}, enclosed {}, wedge {}, launch {}); {} tiles of another resource in a harvester's range after the search",
                            res.ring_rejected, res.ring_forced, b.iter().sum::<u64>(), b[0], b[1], b[2], b[3], b[4], b[5], crate::reach::ring_count(&gd, &best, &mk)));
            }
            if mk.space {
                log(format!("ring spacing: {} trial moves undone; {} ring cells shared by harvesters of one type after the search", res.space_rejected, crate::reach::shared_count(&gd, &best, &tiles, &mk)));
            }
        }
        iters = res.iters;
        ms = res.elapsed_ms;
        main_score = if hand || scaled.is_some() { total_score(&ctx, &best, &tiles, &base, &launch_best).0 } else { res.score };
        // THE ROUNDS' HAND-OVER (rounds.rs): this search's kept bests and its best, each on its one exact run on the game's
        // clock; the best one the game fires goes on to round 2 (layout.py rounds_handover, per seed)
        if opts.handover && sim && ctx.det() {
            let mut cands: Vec<(Vec<Bld>, Launch)> = res.bests.iter().map(|(l, _, ln)| (l.clone(), ln.clone().unwrap_or_else(|| launch.clone()))).collect();
            cands.push((best.clone(), launch_best.clone()));
            handover = crate::rounds::handover_of(&gd, &ctx, &cands, &tiles, &base);
        }
        // the screen of its bests (screen_bests): the best of the kept states by the pick's rule, judged in the run's aim
        let stopped = opts.abort.as_ref().is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
        if opts.screen_bests && sim && !stopped && !res.bests.is_empty() {
            let mut bests = res.bests;
            bests.push((best.clone(), main_score, Some(launch_best.clone())));
            let swap_share = if opts.site_swap { WALL_SWAP_SHARE } else { 0.0 };
            let deadline = opts.wall_seconds.map(|w| call_t0 + (w * (1.0 - swap_share) - tail_s) * 1000.0);
            if let Some((l, ln, a)) = screen_bests(&ctx, &bests, &launch_best, &tiles, &base, deadline) {
                log(format!("screen of the search's bests: {} kept states, the pick's: {}", bests.len(), a.text()));
                if l != best || ln != launch_best {
                    best = l;
                    launch_best = ln;
                    main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
                }
                screened_a = Some(a);
            }
        }
    }
    let (main_iters, main_ms) = (iters, ms);
    // the current layout is always a candidate (keep.rs): a search never walks away from a layout that passes
    let mut kept: Option<(crate::keep::Assess, crate::keep::Assess)> = None;
    // THE KEEP, DECIDED ONCE: whether the pick is the current layout (`best` is then the save's own, at cur_launch) or the
    // search's best. Every step after the keep reads this flag and writes to that one's assessment; none derives it again
    // from the two assessments. (Derived again, a step that lowers the pick's figure flips it while `best` stays the same
    // layout: a hut never aimed gets its written direction's score, choose_hut_dirs. And with no launch to keep the
    // current layout at (cur_launch None: no wedge of its own under the wedge lock, a red preview with no launch near),
    // a current layout that ranks above the search's best read as kept although `best` was the search's.)
    let mut pick_cur = false;
    // WEDGE LOCK: the lock of the layout picked (the search's own, or the current layout's when that is kept): every step
    // from here on that changes the launch, the order or who flies keeps it (wedge_holds)
    let mut pick_lock: Option<crate::zones::WedgeLock> = lock.clone();
    let mut pick_rank: Option<(usize, usize, f64)> = None;
    let mut restaffed: Option<Value> = None;
    // with a wall time: how long one check of the pick takes (keep::assess, timed on the pick below; the current layout's
    // before it). The steps after the pick reserve their checks by it: a pick that traps a worker can take 5-10 times as
    // long to check as the current layout (9 Dec, his 02:47 town: 10-13 s against 1-2 s)
    let mut pick_check_s = tail_s;
    if sim && (iters > 0 || ms > 0.0 || opts.check_only) {
        // THE LAUNCH GATE on the pick, before it is weighed (8 Dec, bug report 20261208-202214-harvest-5ae21c): an entry
        // checked as it is (check_only: one-search's elite entries and earlier plans, at their own stored launch, never
        // annealed or screened) can carry a launch the game draws red on this town; it is weighed, staffed, kept or not and
        // ranked at the launch the game fires (rules::firing_launch, the wedge lock's own launches first), never at the red one
        match crate::rules::firing_launch(&ctx, &best, &tiles, &full_launch(&town, &launch_best), lock.as_ref()) {
            Ok(None) => {}
            Ok(Some((near, why))) => {
                log(why);
                launch_best = near;
                screened_a = None;
                main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
            }
            // (no launch fires on it: the keep below may still keep the current layout; if not, the gate at the end says why)
            Err(why) => log(format!("launch gate on the pick: {why}")),
        }
        let t_ba = crate::search::now_ms();
        let mut ba = screened_a.take().unwrap_or_else(|| crate::keep::assess(&ctx, &best, &tiles, &base, &launch_best));
        // with a wall time: the guard's check of the save's workers takes about as long as the pick's own (or the current
        // layout's checks, when the screen had judged the pick); with less than that left before the end checks it is not
        // run and the search's workers stay (9 Dec: 8 s past a 30 s search's end on a seed whose pick traps a worker)
        let guard_s = Some((crate::search::now_ms() - t_ba) / 1000.0).filter(|s| *s > 0.05).unwrap_or(tail_s);
        pick_check_s = guard_s.max(tail_s);
        let guard_late = opts.iters.unwrap_or(0) == 0 && opts.wall_seconds.is_some_and(|w| w - elapsed_s() < guard_s + end_s);
        if launch_best.staff.is_some() && guard_late {
            log(format!("staffing guard: skipped, the search's time is up (its check takes {guard_s:.1} s): the search's workers stay"));
        }
        if launch_best.staff.is_some() && !guard_late {
            // the staffing guard (layout.py staffing_guard): the search's workers stay only if they beat the save's own on the
            // same layout on the 64-run check; 8 noisy runs a trial can keep a staffing that only looks better
            let bare = Launch { staff: None, ..launch_best.clone() };
            let b0 = crate::keep::assess(&ctx, &best, &tiles, &base, &bare);
            // (WEDGE LOCK: the save's workers are another crew; they stay only if that crew leaves the wedge at top speed too)
            let holds = lock.as_ref().is_none_or(|k| wedge_holds(&ctx, &best, &tiles, &bare, k));
            if holds && b0.rank().partial_cmp(&ba.rank()) != Some(std::cmp::Ordering::Greater) {
                log(format!("staffing guard: the save's workers stay ({} vs {})", b0.text(), ba.text()));
                launch_best = bare;
                ba = b0;
                main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
            }
        }
        // WEDGE LOCK: with the wedge locked the current layout is kept only at a launch in its own wedge (its Well already
        // standing in a fast wedge, at that wedge's launch: cur_wedge), never at the save's launch or a re-tuned one out of
        // it (8 Dec: his v0.2.60 search kept the current layout at x 3.99, 25 degrees, out of the wedge)
        let mut cur_lock: Option<crate::zones::WedgeLock> = None;
        let (cur_launch, ca) = if lock.is_some() {
            match cur_wedge.clone() {
                Some((ln, k)) => {
                    // (a search with a wall time has weighed it there already)
                    let a = match cur_assess.take() {
                        Some(a) => a,
                        None => crate::keep::assess(&ctx, &current, &tiles, &base, &ln),
                    };
                    cur_lock = Some(k);
                    (Some(ln), a)
                }
                None => {
                    log("wedge lock: the current layout has no Well in a fast wedge of its own: not kept".to_string());
                    let a = match cur_assess.take() {
                        Some(a) => a,
                        None => crate::keep::assess(&ctx, &current, &tiles, &base, &ctx.launch),
                    };
                    (None, a)
                }
            }
        } else {
            let ca = match cur_assess.take() {
                Some(a) => a,
                None => crate::keep::assess(&ctx, &current, &tiles, &base, &ctx.launch),
            };
            // the save's launch on the current layout, when the game would not fire it (a red aim preview: the town was
            // rearranged after it was aimed): the nearest launch it does fire, or the current layout is no candidate
            let cur_launch = {
                let mut fb = crate::rules::FirstBounce::new(&ctx, &current, &tiles, None);
                if fb.ok(&gd, &current, &ctx.launch) {
                    Some(ctx.launch.clone())
                } else {
                    let mut ok: crate::search::LaunchOk = Box::new(move |gd, l, ln| fb.ok(gd, l, ln));
                    let near = crate::search::nearest_legal(&gd, &current, &ctx.launch, aim_launch_range(&ctx, &tiles), &mut ok);
                    log(match &near {
                        Some(_) => "the save's launch has a red aim preview on the current layout (the game will not fire it): \
                                    the current layout is weighed at the nearest launch the game fires".to_string(),
                        None => "the save's launch has a red aim preview on the current layout and no launch near it fires: \
                                 the current layout is not kept".to_string(),
                    });
                    near
                }
            };
            let ca = match &cur_launch {
                Some(cl) if *cl != ctx.launch => crate::keep::assess(&ctx, &current, &tiles, &base, cl),
                _ => ca,
            };
            // ... or at its re-tuned launch, when that ranks above it (build first, unlock first, the check)
            let rt = if retune_here { retuned.take().unwrap_or_else(|| retuned_current(&ctx, &current, &tiles, &base)) } else { None };
            let (cur_launch, ca) = match rt {
                Some((bl, ra)) if cur_launch.is_none() || ra.rank() < ca.rank() => {
                    log(format!("the current layout at its re-tuned launch ranks above it at the save's: {} (was {})", ra.text(), ca.text()));
                    (Some(bl), ra)
                }
                _ => (cur_launch, ca),
            };
            (cur_launch, ca)
        };
        // ENCLOSED RULE (enclosed.rs): the current layout is no candidate while it has more resource tiles inside its
        // cluster than the search's best (the rule is hard: a result never has more than its start could clear)
        let cur_launch = if ctx.enclosed && !opts.check_only && cur_launch.is_some() {
            let (ci, bi) = (crate::enclosed::count(&gd, &current, &tiles), crate::enclosed::count(&gd, &best, &tiles));
            if ci > bi {
                log(format!("enclosed rule: the current layout has {ci} resource tiles inside its building cluster (the search's best: {bi}): not kept"));
                None
            } else {
                cur_launch
            }
        } else {
            cur_launch
        };
        // RING RULE (reach.rs): nor while a harvester's range holds more tiles of another resource than in the best (the
        // rule only keeps the count from rising after the start, so the town as it stands is no exception); with fewer it
        // ranks above the best whatever its score, under build first and unlock first (THE RING RULE FIRST, ringzero)
        let mut cur_fewer_ring = false;
        let cur_launch = if ctx.reach && ctx.ring && !opts.check_only && cur_launch.is_some() {
            let mk = crate::reach::marks(&ctx, &current, &ctx.launch, ctx.edge_hard && ctx.det());
            let (cr, br) = (crate::reach::ring_count(&gd, &current, &mk), crate::reach::ring_count(&gd, &best, &mk));
            let (cs, bs) = (crate::reach::shared_count(&gd, &current, &tiles, &mk), crate::reach::shared_count(&gd, &best, &tiles, &mk));
            if cr > br {
                log(format!("ring rule: the current layout has {cr} tiles of another resource in a harvester's range (the search's best: {br}): not kept"));
                None
            } else if cs > bs {
                log(format!("ring spacing: the current layout has {cs} ring cells shared by harvesters of one type (the search's best: {bs}): not kept"));
                None
            } else {
                // (only when it keeps the edge rule as well as the best: a town whose wheat stands in the wall rows and
                // whose slabs and trees are on them has no wrong tile left, the very trade the edge rule forbids)
                // (and no more harvesters that break the reach rule: review of #424)
                cur_fewer_ring = cr < br && crate::reach::count(&gd, &current, &tiles, &mk) <= crate::reach::count(&gd, &best, &tiles, &mk) && {
                    let edge_on = ctx.edge_hard && ctx.det() && !hand;
                    let cl = cur_launch.as_ref().unwrap_or(&ctx.launch);
                    !edge_on
                        || crate::seeds::edge_count_within(&ctx, &current, &tiles, cl, ctx.edge_depth)
                            <= crate::seeds::edge_count_within(&ctx, &best, &tiles, &launch_best, ctx.edge_depth)
                };
                if cr < br && !cur_fewer_ring {
                    log(format!("ring rule: the current layout has {cr} tiles of another resource in a harvester's range (the search's best: {br}) but more pierced slabs or trees within {} cells of a wall or more harvesters breaking the reach rule: ranked by its score", ctx.edge_depth));
                }
                cur_launch
            }
        } else {
            cur_launch
        };
        // keepCurrent off (an A/B's option): the search's own best, whatever the town as it stands scores
        let cur_launch = if !ctx.keep_current && !opts.check_only && cur_launch.is_some() {
            log("keepCurrent off: the current layout is not a candidate".to_string());
            None
        } else {
            cur_launch
        };
        // (THE RING RULE FIRST: fewer ring violations rank above the score, under build first and unlock first, as in the pick)
        let keep_cur = cur_launch.is_some()
            && if cur_fewer_ring { (ca.unreached, ca.unlock_open) <= (ba.unreached, ba.unlock_open) } else { crate::keep::keep_current(&ca, &ba) };
        if keep_cur {
            if cur_fewer_ring {
                log("ring rule: the current layout has fewer tiles of another resource in a harvester's range than the search's best: it ranks above it".to_string());
            }
            log(format!(
                "kept the current layout: nothing the search found beats it (current: {}; the search's best: {})",
                ca.text(),
                ba.text()
            ));
            best = current.clone();
            launch_best = cur_launch.clone().unwrap();
            main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
            if lock.is_some() {
                pick_lock = cur_lock; // the kept layout's own wedge is the one the steps below hold
            }
        }
        pick_cur = keep_cur;
        pick_rank = Some(if pick_cur { ca.rank() } else { ba.rank() });
        kept = Some((ca, ba));
    }
    // the site swap on this search's pick (finish::site_swap, layout.py's final pick: after the keep, before the staffing
    // climb), when it keeps every rule: a swapped variant that ranks above it replaces it
    let stopped_now = opts.abort.as_ref().is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
    if opts.site_swap && sim && !stopped_now {
        if let Some((ca, ba)) = kept.as_mut() {
            let pa = if pick_cur { ca.clone() } else { ba.clone() };
            if pa.unreached == 0 && pa.unlock_open == 0 {
                let now = crate::search::now_ms();
                let dl = match opts.wall_seconds {
                    Some(w) => (call_t0 + (w - tail_s) * 1000.0).min(now + crate::finish::SITE_SWAP_SECONDS * 1000.0),
                    None => now + crate::finish::SITE_SWAP_SECONDS * 1000.0,
                };
                let full = full_launch(&town, &launch_best);
                let got = crate::finish::site_swap(&ctx, &best, &tiles, &base, &full, dl);
                let top = got
                    .into_iter()
                    .filter(|(_, a, _)| a.rank().partial_cmp(&pa.rank()) == Some(std::cmp::Ordering::Less))
                    // (WEDGE LOCK: a swap is kept only if its crew still leaves the wedge at top speed)
                    .filter(|(l2, _, _)| lock.as_ref().is_none_or(|k| wedge_holds(&ctx, l2, &tiles, &full, k)))
                    // (ENCLOSED RULE: a site may change places with a resource tile; not when that closes one more in)
                    .filter(|(l2, _, _)| !ctx.enclosed || crate::enclosed::count(&gd, l2, &tiles) <= crate::enclosed::count(&gd, &best, &tiles))
                    // (THE RING RULE: nor when it puts one more tile of another resource in a harvester's range, or shares more
                    // ring cells)
                    .filter(|(l2, _, _)| {
                        !(ctx.reach && ctx.ring) || {
                            let mk = crate::reach::marks(&ctx, &best, &full, ctx.edge_hard && ctx.det());
                            crate::reach::ring_count(&gd, l2, &mk) <= crate::reach::ring_count(&gd, &best, &mk)
                                && crate::reach::shared_count(&gd, l2, &tiles, &mk) <= crate::reach::shared_count(&gd, &best, &tiles, &mk)
                        }
                    })
                    .min_by(|x, y| x.1.rank().partial_cmp(&y.1.rank()).unwrap_or(std::cmp::Ordering::Equal));
                if let Some((l2, a2, txt)) = top {
                    log(format!("site swap kept: {txt} (was {})", pa.text()));
                    best = l2;
                    launch_best = full;
                    main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
                    *ba = a2; // (it ranks above the current layout too: the pick is now the swapped layout)
                    pick_cur = false;
                    pick_rank = Some(ba.rank());
                    if seed_origin.is_some() {
                        seed_origin = seed_origin.map(|o| o + ", site swap");
                    }
                }
            }
        }
    }
    // THE HUTS' DIRECTIONS ON THE PICK (choose_hut_dirs; hutfloor, 8 Dec): the search held each hut's direction (the
    // save's LauncherAimDir, or the request's hutAim) while it moved buildings. On the layout it picked, at the pick's
    // launch, each hut's direction is now chosen by the pick's own score, never lower than the one held; the steps after it
    // (the staffing climb, the tidy pass, the planned buildings) hold the chosen one. The plan writes it (result hutAim).
    // First of the steps after the pick: with a wall time it is the one that pays most for its seconds (8 Dec, his save:
    // +20 % on a seed whose start had moved the hut), so it is not the one left without time.
    let mut hut_choice: Vec<Value> = Vec::new();
    let mut hut_held: BTreeMap<i64, f64> = BTreeMap::new(); // each hut's direction before the choice
    let stopped = opts.abort.as_ref().is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
    let mut huts_took = 0.0f64; // the huts' choice on the pick: as much is kept free for the one on the final layout
    if hut_on && !stopped {
        if let Some((ca, ba)) = kept.as_mut() {
            let t_huts = crate::search::now_ms();
            // (a row checked as it is has no search seconds to take a share of: the cap, within its wall time)
            let share = if opts.check_only { crate::gatherer::CHOOSE_WALL_MAX } else { hut_reserved };
            let secs = if opts.iters.unwrap_or(0) > 0 { None } else { opts.wall_seconds.map(|w| share.min(w - elapsed_s() - end_s - tidy_reserved).max(0.0)) };
            hut_held = crate::gatherer::choosable(&ctx, &best)
                .iter()
                .filter_map(|(_, id, _)| Some((*id, ctx.hut_aim.get(id).copied().or_else(|| crate::gatherer::saved_aim(&ctx.town, *id))?)))
                .collect();
            let (rows, better) = choose_hut_dirs(&mut ctx, &best, &tiles, &base, &launch_best, secs, opts.abort.as_ref(), None, log);
            hut_choice = rows;
            if let Some(a) = better {
                let pa = if pick_cur { ca } else { ba };
                *pa = a;
                pick_rank = Some(pa.rank());
                main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
            }
            huts_took = (crate::search::now_ms() - t_huts) / 1000.0;
        }
    }
    // who works which mine, and the order, on this search's pick (staffing::restaff, the same climb as layout.py's final
    // pick, onesearch3): kept when it beats the pick as layout.py's staffing_better judges (acceptable first, then the
    // pick's score: the one exact run in helper aim, the check by hand), never reaching fewer build sites or finishing
    // fewer unlocks (the keep's rank), and, with workers moved, only if they beat the save's own on the same layout
    let stopped = opts.abort.as_ref().is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
    if so.staff_moves && !stopped {
        if let Some((ca, ba)) = kept.as_mut() {
            let tr = crate::search::now_ms();
            let k = pick_cur;
            let secs = if opts.iters.unwrap_or(0) > 0 {
                crate::staffing::RESTAFF_NO_DEADLINE // as layout.py with --iters: no deadline that counts
            } else if let Some(w) = opts.wall_seconds {
                // the page ends a search this long past its time at the earliest (local.ts overdueMs: 5 s): the climb
                // keeps well inside it (layout.py's RESTAFF_MIN of 10 s has no such watchdog; a climb takes 0.1-0.3 s)
                // (the tidy pass's reserve after it is not the climb's to spend)
                (w - elapsed_s() - end_s - tidy_reserved).clamp(crate::staffing::RESTAFF_WALL_MIN, crate::staffing::RESTAFF_SECONDS)
            } else {
                crate::staffing::RESTAFF_SECONDS
            };
            let full = full_launch(&town, &launch_best);
            let r = crate::staffing::restaff_serial_kept(&ctx, &best, &tiles, &base, &full, true, secs, &|ln| {
                pick_lock.as_ref().is_none_or(|k| wedge_holds(&ctx, &best, &tiles, ln, k))
            });
            log(format!(
                "staffing and order: score {:.1} -> {:.1} ({} rounds, {} candidates, {:.1} s)",
                r.from, r.check, r.rounds, r.evals, r.seconds
            ));
            let mut kept_climb = false;
            if r.check > r.from + 1e-9 && r.launch != full {
                let pa = if k { ca } else { ba };
                let better = |a: &crate::keep::Assess, b: &crate::keep::Assess| (a.ok(), a.pick) > (b.ok(), b.pick);
                let mut ln2 = r.launch.clone();
                let mut a2 = crate::keep::assess(&ctx, &best, &tiles, &base, &ln2);
                if ln2.staff.is_some() {
                    // the staffing guard (layout.py staffing_guard, run on the pick whenever it moves workers): the save's
                    // own workers at the climbed order, unless the moved ones beat them on the same layout
                    let bare = Launch { staff: None, ..ln2.clone() };
                    let b0 = crate::keep::assess(&ctx, &best, &tiles, &base, &bare);
                    let holds = pick_lock.as_ref().is_none_or(|k| wedge_holds(&ctx, &best, &tiles, &bare, k));
                    if holds && !better(&a2, &b0) {
                        log(format!("staffing guard: the save's workers stay ({} vs {})", b0.text(), a2.text()));
                        (ln2, a2) = (bare, b0);
                    }
                }
                if ln2 != full && better(&a2, pa) && (a2.unreached, a2.unlock_open) <= (pa.unreached, pa.unlock_open) {
                    log(format!("staffing and order kept: {} (was {})", a2.text(), pa.text()));
                    launch_best = ln2;
                    main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
                    *pa = a2;
                    pick_rank = Some(pa.rank());
                    kept_climb = true;
                } else {
                    log(format!("staffing and order not kept: {} (the pick: {})", a2.text(), pa.text()));
                }
            }
            restaffed = Some(json!({"from": r.from, "to": r.check, "rounds": r.rounds, "evals": r.evals, "seconds": r.seconds, "kept": kept_climb,
                                    "totalSeconds": (crate::search::now_ms() - tr) / 1000.0}));
        }
    }
    // THE TIDY PASS (tidy.rs; layout.py's final pick runs the same code through `bxp tidy`): from the pick at its launch,
    // the stranded harvesters, the tiles nothing reaches and their partners move; a result is kept only when its one exact
    // run (keep::assess pick) is strictly higher, it keeps every rule the pick keeps and reaches no fewer sites or unlocks
    let mut tidied: Option<Value> = None;
    let stopped = opts.abort.as_ref().is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
    // with a wall time: each of the tidy pass's results is judged on top of its own time (pick_check_s each: the pick's own check time); none is run when
    // only that is left
    let judge_s = pick_check_s * crate::tidy::WALL_SEEDS as f64;
    let no_time = tidy_on && opts.iters.unwrap_or(0) == 0 && opts.wall_seconds.is_some_and(|w| w - elapsed_s() < end_s + judge_s);
    if no_time {
        log("tidy: skipped, the search's time is up".to_string());
    }
    if tidy_on && !stopped && !no_time {
        if let Some((ca, ba)) = kept.as_mut() {
            let tt = crate::search::now_ms();
            let k = pick_cur;
            let pa = if k { ca } else { ba };
            let mut tctx = ctx_for(gd.clone(), town.clone(), &ScoreOpts { launch: Some(launch_best.clone()), ..so.clone() });
            let n_seeds = if opts.wall_seconds.is_some() { crate::tidy::WALL_SEEDS } else { crate::tidy::SEEDS };
            *tctx.staff.borrow_mut() = ctx.staff.borrow().clone();
            // (the huts' directions as chosen on the pick, on the search's own values: derived again with another hut
            // direction, the save's values and so every score would be on another scale)
            *tctx.values_cache.borrow_mut() = ctx.values_cache.borrow().clone();
            tctx.hut_aim = ctx.hut_aim.clone();
            // with a wall time: the share kept for it out of the search's seconds, never past what is left of the wall
            // time less half a second for judging the results
            let secs = opts.wall_seconds.map(|w| (tidy_reserved.min(w - elapsed_s() - end_s - judge_s) / n_seeds as f64).max(0.05));
            let seeds: Vec<u32> = (0..n_seeds).map(|i| crate::tidy::SEED0 + i).collect();
            let (st, runs, tried) = crate::tidy::run(&gd, &tctx, &best, &tiles, &base, screen_of(&tctx, so.screen_z), crate::tidy::ITERS,
                                              &seeds, secs, opts.abort.clone(), pick_lock.clone());
            let before = crate::tidy::text(&gd, &best, &st);
            // the layout the tidy started from, [[id, x, y, rot]] (layout.py --assess runs the same tidy on it)
            let start_pos: Vec<Value> = best.iter().map(|b| json!([b.id, b.x, b.y, b.rot])).collect();
            log(format!("tidy: {before}"));
            let mut won: Option<(Vec<Bld>, crate::keep::Assess, u32, usize)> = None;
            // THE RING RULE FIRST (ringzero): a tidied layout with fewer ring violations wins whatever its score; one with
            // more never does (the tidy's moves never add one)
            let ring_of = |l: &[Bld]| -> usize {
                if ctx.reach && ctx.ring {
                    crate::reach::ring_count(&gd, l, &crate::reach::marks(&ctx, l, &launch_best, ctx.edge_hard && ctx.det()))
                } else {
                    0
                }
            };
            let ring0 = ring_of(&best);
            let mut won_ring = ring0;
            for r in &runs {
                let a = crate::keep::assess(&ctx, &r.layout, &tiles, &base, &launch_best);
                let bar = won.as_ref().map(|w| &w.1).unwrap_or(pa);
                // (the pick's wedge lock holds on the tidied layout too, #359)
                let holds = pick_lock.as_ref().is_none_or(|k| wedge_holds(&ctx, &r.layout, &tiles, &launch_best, k));
                let rr = ring_of(&r.layout);
                let higher = rr < won_ring || (rr == won_ring && a.pick > bar.pick + 1e-9);
                if holds && a.ok() >= pa.ok() && higher && (a.unreached, a.unlock_open) <= (pa.unreached, pa.unlock_open) {
                    won = Some((r.layout.clone(), a, r.seed, r.moved));
                    won_ring = rr;
                }
                log(format!("  tidy seed {}: {} buildings moved, score {:.1}", r.seed, r.moved, r.score));
            }
            let from = pa.pick;
            if let Some((l2, a2, seed, moved)) = won {
                log(format!("tidy kept: seed {seed}, {moved} buildings moved: {} (was {})", a2.text(), pa.text()));
                best = l2;
                *pa = a2;
                pick_rank = Some(pa.rank());
                main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
                tidied = Some(json!({"kept": true, "seed": seed, "moved": moved, "from": from, "to": pa.pick, "stranded": crate::tidy::text(&gd, &best, &crate::tidy::stranded(&ctx, &best, &tiles, &launch_best)),
                                     "before": before, "runs": runs.len(), "searches": tried.searches, "moves": tried.moves,
                                     "seconds": (crate::search::now_ms() - tt) / 1000.0, "start": start_pos}));
            } else {
                tidied = Some(json!({"kept": false, "from": from, "before": before, "runs": runs.len(), "searches": tried.searches, "moves": tried.moves,
                                     "seconds": (crate::search::now_ms() - tt) / 1000.0}));
            }
        }
    }
    // THE LEFTOVER TIME of a timed search (tidy::polish; WALL_POLISH_MIN): local moves of every building from the pick at
    // its launch until only the judging, the huts' last choice and the reports are left; kept only as the tidy's results
    // are (strictly higher, every rule the pick keeps, no more stranded). Never with a fixed number of moves.
    let mut polished: Option<Value> = None;
    let stopped = opts.abort.as_ref().is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
    if tidy_on && !stopped && opts.iters.unwrap_or(0) == 0 {
        if let (Some(w), Some((ca, ba))) = (opts.wall_seconds, kept.as_mut()) {
            // kept free after it: the huts' last pass (as long as their first, and at least its way back: one check of
            // the layout and one for each hut the first pass turned, run whatever the time) and the check of its own
            // result, which may take longer than the pick's (WALL_CHECK_SLACK, as the search's best against the current)
            let turned = hut_held.iter().filter(|(id, d)| ctx.hut_aim.get(id).map(|x| x.to_bits()) != Some(d.to_bits())).count();
            let way_back = if turned > 0 { (1 + turned) as f64 * pick_check_s * WALL_CHECK_SLACK } else { 0.0 };
            let huts_s = if hut_choice.is_empty() || plan { 0.0 } else { huts_took.max(way_back) };
            let secs = w - elapsed_s() - end_s - pick_check_s * WALL_CHECK_SLACK - huts_s;
            if secs >= WALL_POLISH_MIN {
                let tt = crate::search::now_ms();
                let pa = if pick_cur { ca.clone() } else { ba.clone() };
                let mut tctx = ctx_for(gd.clone(), town.clone(), &ScoreOpts { launch: Some(launch_best.clone()), ..so.clone() });
                *tctx.staff.borrow_mut() = ctx.staff.borrow().clone();
                *tctx.values_cache.borrow_mut() = ctx.values_cache.borrow().clone(); // as the tidy pass: one scale
                tctx.hut_aim = ctx.hut_aim.clone();
                let (l2, moved, moves) = crate::tidy::polish(&gd, &tctx, &best, &tiles, &base, screen_of(&tctx, so.screen_z), POLISH_T0, secs, opts.abort.clone(), pick_lock.clone());
                let stranded_of = |l: &[Bld]| {
                    let s = crate::tidy::stranded(&ctx, l, &tiles, &launch_best);
                    s.harvesters.len() + s.idle.len()
                };
                let mut to = None;
                if moved > 0 {
                    let a = crate::keep::assess(&ctx, &l2, &tiles, &base, &launch_best);
                    let holds = pick_lock.as_ref().is_none_or(|k| wedge_holds(&ctx, &l2, &tiles, &launch_best, k));
                    if holds && a.ok() >= pa.ok() && a.pick > pa.pick + 1e-9 && (a.unreached, a.unlock_open) <= (pa.unreached, pa.unlock_open) && stranded_of(&l2) <= stranded_of(&best) {
                        log(format!("leftover time kept: {moved} buildings moved: {} (was {})", a.text(), pa.text()));
                        best = l2;
                        to = Some(a.pick);
                        pick_rank = Some(a.rank());
                        main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
                        *ba = a;
                        pick_cur = false;
                    }
                }
                polished = Some(json!({"kept": to.is_some(), "from": pa.pick, "to": to, "moves": moves, "seconds": (crate::search::now_ms() - tt) / 1000.0}));
            } else {
                // no time left for it after the end checks (the seconds it would have had)
                polished = Some(json!({"skipped": true, "left": secs}));
            }
        }
    }
    // the fault report of the pick (tidy.rs faults_json; layout.py fault_check (1) and (2)): what stays stranded and why
    let faults: Option<Value> = if tidy_on && kept.is_some() {
        let st = crate::tidy::stranded(&ctx, &best, &tiles, &launch_best);
        let why = match &tidied {
            Some(t) if t["moves"].as_u64().unwrap_or(0) > 0 => format!(
                "the tidy pass tried {} moves of them in {} searches and kept {}; no other layout it found scored higher",
                t["moves"], t["searches"], if t["kept"].as_bool().unwrap_or(false) { "the best" } else { "none" }),
            Some(_) => "the tidy pass had no time left for them".to_string(),
            None => "the tidy pass did not run".to_string(),
        };
        Some(crate::tidy::faults_json(&gd, &best, &st, &why))
    } else {
        None
    };
    if plan && !opts.check_only {
        let mut nid = 2100;
        for t in &late {
            // (ENCLOSED RULE: the first free spot that closes no resource tile in; place_planned)
            let b = place_planned(&gd, &best, &tiles, t, nid, ctx.enclosed, log);
            nid += 1;
            match b {
                Some(b) => best.push(b),
                None => log(format!("note: no room left for planned {}", gd.def(t).name.clone().unwrap_or_default())),
            }
        }
        staff_planned(&ctx, &best, &tiles, so, &launch_best, log);
        let ids: Vec<i64> = best.iter().filter(|b| b.planned).map(|b| b.id).collect();
        if !ids.is_empty() {
            let r2 = anneal(
                &gd,
                &best,
                &tiles,
                &base,
                &mut |l| make_scorer(&ctx, &tiles, &base, l),
                AnnealOpts {
                    seed: opts.seed.wrapping_add(99),
                    movable: Some(ids),
                    // EDGE RULE: a planned slab or tree is not moved onto a wall-side cell either
                    edge_hard: if ctx.edge_hard && ctx.det() { crate::seeds::edge_pierced(&ctx, &best, &launch_best) } else { vec![] },
                    edge_depth: ctx.edge_depth,
                    // ENCLOSED RULE: a planned building closes no resource tile in either
                    enclosed: ctx.enclosed,
                    // REACH RULE: nor strands a harvester
                    reach: if ctx.reach { crate::reach::marks(&ctx, &best, &launch_best, ctx.edge_hard && ctx.det()) } else { Default::default() },
                    iters: opts.plan_iters.filter(|x| *x > 0),
                    seconds: if opts.plan_iters.unwrap_or(0) > 0 {
                        None
                    } else if let Some(w) = opts.plan_wall_seconds {
                        Some(anneal_seconds(w - elapsed_s(), score_s))
                    } else {
                        Some(opts.plan_seconds.unwrap_or(30.0))
                    },
                    abort: opts.abort.clone(),
                    tune: tune_of(&ctx, &launch_best, false).map(|mut t| {
                        if pick_lock.as_ref().is_some_and(|k| !k.allows(&t.launch)) {
                            t.launch = full_launch(&town, &launch_best);
                        }
                        t
                    }),
                    // the wedge lock holds in this stage too (the pick's own lock: the launch stays one of its launches)
                    lock: pick_lock.clone(),
                    screen: screen_of(&ctx, so.screen_z),
                    repair: Some(repair_info(&ctx, &best)),
                    draw_every: crate::search::draw_every(&ctx),
                    launch_rule: if sim { Some(crate::rules::launch_rule(&ctx, &best, &tiles, Some(launch_best.clone()))) } else { None },
                    ..Default::default()
                },
                &mut |p: &AnnealProgress| {
                    on_progress(&SearchProgress {
                        iters: p.iters,
                        best: p.best,
                        current: p.current,
                        elapsed_ms: p.elapsed_ms,
                        phase: 2,
                        harvests: p.harvests,
                        changed: p.changed.clone(),
                        found: found_of(&ctx, &p.found, &launch_best, &tiles),
                        current_rank: None,
                        current_leaves: None,
                        start: None,
                    })
                },
            );
            best = r2.layout;
            launch_best = r2.launch.unwrap_or(launch_best);
            iters += r2.iters;
            ms += r2.elapsed_ms;
        }
    }
    // (hand aim, layout.py's request `huts`: the huts re-aimed by their own runs at the save's launch, gatherer::retune_aims;
    // in helper aim the direction was chosen on the pick above, choose_hut_dirs)
    // THE HUTS' DIRECTIONS AGAIN, ON THE FINAL LAYOUT: the staffing climb, the tidy pass and the planned buildings have
    // moved things since the choice. The direction held before the choice is judged again first (always: one exact
    // run), then the screen's best in the time left (all of them with fixed moves), each taken only when higher. So the
    // pick ends at least at its own score with the direction the search held (8 Dec, his save, fixed moves: with the
    // choice the staffing climb and the tidy ended 0.2 % lower on the current layout than without it; they tune for
    // the direction they are given).
    let stopped = opts.abort.as_ref().is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
    // (not with planned buildings placed: their search held the chosen direction, and the pick's rank is the main
    // layout's at it)
    if hut_on && !stopped && !hut_choice.is_empty() && !plan {
        // (each direction it scores is one check of the pick: none is started without the time for it)
        let secs = if opts.iters.unwrap_or(0) > 0 { None } else { opts.wall_seconds.map(|w| (w - elapsed_s() - end_s - pick_check_s).max(0.0)) };
        let (rows, better) = choose_hut_dirs(&mut ctx, &best, &tiles, &base, &launch_best, secs, opts.abort.as_ref(), Some(&hut_held), log);
        for r2 in rows {
            if let Some(r1) = hut_choice.iter_mut().find(|r| r["id"] == r2["id"]) {
                // one row a hut: from the direction the search held to the final one; `first` keeps the first pass
                r1["first"] = json!({"to": r1["to"], "toPick": r1["toPick"], "tried": r1["tried"]});
                r1["to"] = r2["to"].clone();
                // (toPick: the final layout's score when this pass judged anything, else the first pass's, taken before
                // the staffing climb and the tidy pass)
                if !r2["toPick"].is_null() {
                    r1["toPick"] = r2["toPick"].clone();
                }
                r1["finalFromPick"] = r2["fromPick"].clone();
                r1["tried"] = json!(r1["tried"].as_u64().unwrap_or(0) + r2["tried"].as_u64().unwrap_or(0));
            }
        }
        if let Some(a) = better {
            if let Some((ca, ba)) = kept.as_mut() {
                let pa = if pick_cur { ca } else { ba };
                *pa = a;
                pick_rank = Some(pa.rank());
            }
            main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
        }
    }
    let mut hut_aims: Vec<(i64, f64, f64)> = Vec::new();
    if huts && !hut_on {
        let sl = so.save_launch.clone().unwrap_or_else(|| ctx.launch.clone());
        hut_aims = crate::gatherer::retune_aims(&mut ctx, &best, &tiles, &sl);
        for (id, d, v) in &hut_aims {
            log(format!("Gatherer's Hut #{id}: aim {d:.1} degrees on the final layout ({v:.1} gold eq./h from its own runs)"));
        }
    }
    // THE LAUNCH GATE (8 Dec, bug report 20261208-202214-harvest-5ae21c): whatever step chose it (the anneal, the screen,
    // the staffing guard, the wedge lock, the current layout, the tidy pass, the planned buildings), the plan's launch is
    // one the game fires on the plan's layout whatever the resource tiles hold (rules::firing_launch); a layout with no
    // such launch is no plan at all (the error says why, for the helper and the page)
    // (the same gate ran on the pick before it was weighed; this one catches every step after it: the site swap, the
    // staffing climb, the tidy pass, the planned buildings)
    if sim {
        if let Some((near, why)) = crate::rules::firing_launch(&ctx, &best, &tiles, &full_launch(&town, &launch_best), pick_lock.as_ref())? {
            log(why);
            launch_best = near;
            main_score = total_score(&ctx, &best, &tiles, &base, &launch_best).0;
        }
    }
    let mut layout = Map::new();
    let mut planned = Vec::new();
    for b in &best {
        let rot = b.rot.rem_euclid(4);
        if b.planned {
            planned.push(json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y, "rot": rot}));
        } else {
            layout.insert(b.id.to_string(), json!({"x": b.x, "y": b.y, "rot": rot}));
        }
    }
    let sc = score_blds(&ctx, &best, &tiles, &base, &launch_best, true);
    // the next harvests after the coming one (sim::next_harvests, one exact run each): the page breaks a near tie between
    // its searches' bests on their mean, as layout.py's final pick does (keep::TIE_SHARE, keep::NEXT_HARVESTS)
    let next: Option<Vec<f64>> = (sim && ctx.det() && ctx.launch_stock.is_some()).then(|| {
        let mut c = ctx_for(gd.clone(), town.clone(), so);
        *c.staff.borrow_mut() = ctx.staff.borrow().clone();
        *c.values_cache.borrow_mut() = ctx.values_cache.borrow().clone(); // (the search's own values: as the tidy's context)
        c.hut_aim = ctx.hut_aim.clone();
        let (_, r, _) = total_score(&c, &best, &tiles, &base, &launch_best);
        match r.harvest.clone() {
            Some(h0) => crate::sim::next_harvests(&mut c, &best, &tiles, &base, &launch_best, &h0, crate::keep::NEXT_HARVESTS),
            None => Vec::new(),
        }
    });
    let mut out = Map::new();
    if let Some(nx) = next.filter(|v| !v.is_empty()) {
        out.insert("nextMean".into(), json!(nx.iter().sum::<f64>() / nx.len() as f64));
        out.insert("next".into(), json!(nx));
    }
    out.insert("layout".into(), Value::Object(layout));
    out.insert("planned".into(), Value::Array(planned));
    out.insert("iters".into(), json!(iters));
    out.insert("movesPerSec".into(), json!(iters as f64 / (ms / 1000.0).max(1e-9)));
    out.insert("main".into(), json!({"iters": main_iters, "elapsedMs": main_ms, "score": main_score}));
    if let Some(h) = harvest {
        out.insert("harvest".into(), json!({"runs": h.runs, "reused": h.reused, "evals": h.evals}));
    }
    if let Some(sc) = screened {
        out.insert("screened".into(), json!(sc));
    }
    if sim {
        let full = full_launch(&town, &launch_best);
        out.insert("launchExact".into(), launch_exact(&ctx, &tiles, &full));
        out.insert(
            "aim".into(),
            if opts.aim_report { aim_report(&ctx, &best, &tiles, &full, !sc["stage2"].is_null()).to_json() } else { Value::Null },
        );
        out.insert("staff".into(), json!(ctx.staff.borrow().iter().map(|(k, v)| (k.to_string(), Value::from(v.clone()))).collect::<Map<String, Value>>()));
        out.insert("launch".into(), serde_json::to_value(&full).unwrap());
        if ctx.det() {
            // WEDGE REPORT (8 Dec): the pick's own launch flown with its whole crew for WEDGE_REPORT_S seconds, so every
            // result says whether its launch is one of its wedge lock's and when the crew is at top speed (the page's and
            // the helper's log; -1: not within those seconds)
            let mut each = crew_t100(&ctx, &best, &tiles, &full, WEDGE_REPORT_S, usize::MAX);
            // the workers that never came out of the wedge (mark_wedge_lost), in launch order; in `each` they read -1
            let lost: Vec<usize> = each.iter().enumerate().filter(|(_, t)| **t == WEDGE_LOST).map(|(w, _)| w).collect();
            for w in &lost {
                each[*w] = -1.0;
            }
            let at = each.iter().filter(|t| **t >= 0.0).count();
            let all = if at == each.len() && at > 0 { each.iter().cloned().fold(0.0, f64::max) } else { -1.0 };
            let in_lock = pick_lock.as_ref().is_some_and(|k| k.allows(&full));
            let first = each.first().copied().unwrap_or(-1.0);
            log(format!(
                "wedge: lock {}, the pick's launch {} one of its launches; first worker at top speed in {first:.2} s, {at} of {} within {WEDGE_REPORT_S} s (the last at {all:.2} s); {} lost out of the wedge (at top speed, then out of the town without touching another building)",
                if pick_lock.is_some() { "on" } else { "off" },
                if in_lock { "is" } else { "is not" },
                each.len(),
                lost.len()
            ));
            out.insert(
                "wedge".into(),
                json!({"locked": pick_lock.is_some(), "launchLocked": in_lock, "limit": pick_lock.as_ref().map(|k| k.limit), "limitAll": pick_lock.as_ref().map(|k| k.limit_all), "first": first, "all": all, "crew": each.len(), "atTopSpeed": at, "each": each, "seconds": WEDGE_REPORT_S, "lost": lost}),
            );
        }
        if so.staff_moves || full.staff.is_some() {
            let bm = crate::sim::stage_mask(&best, false);
            let (jobs, changes, crew) = crate::staffing::plan_json(&ctx, &best, &bm, &full);
            out.insert("staffing".into(), jobs);
            out.insert("staffingChanges".into(), changes);
            out.insert("crew".into(), crew);
        }
    }
    out.insert("score".into(), sc);
    if let Some(h) = handover {
        out.insert("handover".into(), h);
    }
    if let Some(o) = seed_origin {
        out.insert("seedOrigin".into(), json!(o));
    }
    if let Some(p) = polished {
        out.insert("polish".into(), p);
    }
    if let Some(t) = tidied {
        out.insert("tidy".into(), t); // the tidy pass on the pick (tidy.rs)
    }
    if let Some(f) = faults {
        out.insert("faults".into(), f); // what the pick leaves stranded, and why (tidy.rs faults_json)
    }
    // EDGE RULE (seeds::EDGE_HARD): whether it was on, and the pick's pierced slabs and trees on wall-side cells (0 from an
    // edge-safe start; the helper's searches.jsonl keeps it)
    if ctx.det() {
        let n = crate::seeds::edge_count(&ctx, &best, &tiles, &launch_best);
        let near = crate::seeds::edge_count_within(&ctx, &best, &tiles, &launch_best, ctx.edge_depth);
        log(format!("edge rule: {}, {n} pierced slabs or trees on wall-side cells in the pick, {near} within {} cells of a wall", if ctx.edge_hard { "on" } else { "off" }, ctx.edge_depth));
        out.insert("edgeRule".into(), json!({"on": ctx.edge_hard, "onWall": n, "depth": ctx.edge_depth, "near": near}));
    }
    // ENCLOSED RULE (enclosed.rs): whether it was on, the pick's resource tiles inside the building cluster (0 from a
    // start the packer cleared; the helper's searches.jsonl keeps it) and what the start's clearing did
    {
        let n = crate::enclosed::count(&gd, &best, &tiles);
        log(format!("enclosed rule: {}, {n} resource tiles inside the building cluster in the pick", if ctx.enclosed { "on" } else { "off" }));
        let mut e = json!({"on": ctx.enclosed, "inside": n});
        if let Some(c) = &cleared {
            e["start"] = json!({"before": c.before, "left": c.left, "harvestersOut": c.out, "moved": c.moved, "turned": c.turned, "fillers": c.fillers, "evicted": c.evicted, "nodes": c.nodes});
        }
        out.insert("enclosedRule".into(), e);
    }
    // REACH RULE (reach.rs): whether it was on, the pick's harvesters with nothing of their resource in range, each
    // harvester's tiles in range, and what the start's fix did (the helper's searches.jsonl keeps the count)
    {
        let mk = crate::reach::marks(&ctx, &best, &launch_best, ctx.edge_hard && ctx.det());
        let mut e = crate::reach::report(&gd, &best, &tiles, &mk);
        log(format!("reach rule: {}, {}", if ctx.reach { "on" } else { "off" }, crate::reach::text(&e)));
        e["on"] = json!(ctx.reach);
        if let Some(f) = &reached {
            e["start"] = json!({"before": f.before, "left": f.left, "moved": f.moved.len()});
        }
        out.insert("reachRule".into(), e);
        // THE RING RULE (reach.rs): whether it was on, the pick's violations (should be 0) and each pair, what the start did
        let mut g = crate::reach::ring_report(&gd, &best, &mk);
        g["on"] = json!(ctx.reach && ctx.ring);
        log(format!("ring rule: {}, {} tiles of another resource in a harvester's range in the pick", if ctx.reach && ctx.ring { "on" } else { "off" }, g["violations"]));
        if let Some(f) = &reached {
            g["start"] = json!({"before": f.ring.before, "left": f.ring.left, "trades": f.ring.trades.len()});
        }
        if let Some(f) = &ring_after {
            g["after"] = json!({"before": f.before, "left": f.left, "trades": f.trades.len(), "found": f.found,
                                "refused": {"validOrReach": f.refused[0], "enclosed": f.refused[1], "wedgeOrLaunch": f.refused[2]}});
        }
        // the search's trial moves that would have lowered it, undone by another rule (search.rs AnnealResult.ring_blocked)
        if let Some(b) = ring_blocked {
            g["blocked"] = json!({"edge": b[0], "reach": b[1], "spacing": b[2], "enclosed": b[3], "wedge": b[4], "launch": b[5]});
        }
        // a pick that still has some: why (THE RING RULE FIRST ranks the count before the score, so nothing the search,
        // the trades or the pick found lowered it within the other rules)
        if ctx.reach && ctx.ring && g["violations"].as_u64().unwrap_or(0) > 0 {
            let mut why = crate::reach::ring_left_why(&gd, &best, &tiles, &mk, ctx.edge_depth);
            if let Some(f) = &ring_after {
                why += &format!("; the trades after the search found {} that would lower it, refused: {} by the layout or the reach rule, {} by the enclosed rule (the tile would stand inside the building cluster), {} by the wedge lock or the launch",
                                f.found, f.refused[0], f.refused[1], f.refused[2]);
            }
            if let Some(b) = ring_blocked {
                why += &format!("; the search's moves that would lower it were undone by the edge rule {}, the reach rule {}, the spacing {}, the enclosed rule {}, the wedge lock {}, the launch {} times",
                                b[0], b[1], b[2], b[3], b[4], b[5]);
            }
            g["left"] = json!(why);
            log(format!("ring rule: {}", g["left"].as_str().unwrap_or("")));
        }
        // THE SPACING: the pick's ring cells shared by two harvesters of one type (should be 0) and each pair
        let (sn, sp) = crate::reach::shared_report(&gd, &best, &tiles, &mk);
        g["space"] = json!(ctx.reach && ctx.ring && ctx.ring_space);
        g["shared"] = json!(sn);
        g["sharedPairs"] = sp;
        log(format!("ring spacing: {}, {sn} ring cells shared by harvesters of one type in the pick", if ctx.reach && ctx.ring && ctx.ring_space { "on" } else { "off" }));
        if let Some(f) = &reached {
            g["spaceStart"] = json!({"before": f.space.before, "left": f.space.left, "moved": f.space.moved.len()});
        }
        out.insert("ringRule".into(), g);
    }
    if let Some(r) = restaffed {
        out.insert("restaff".into(), r); // the staffing and order climb on the pick (staffing::restaff)
    }
    if huts || !hut_choice.is_empty() {
        // every hut's direction the plan writes (the save writer's LauncherAimDir: plan "hut_aim"), and how it was chosen
        out.insert("hutAim".into(), json!(ctx.hut_aim.iter().map(|(k, v)| (k.to_string(), json!(v))).collect::<Map<String, Value>>()));
        out.insert("hutRetune".into(), json!(hut_aims.iter().map(|(id, d, v)| json!({"id": id, "deg": d, "value": v})).collect::<Vec<_>>()));
        out.insert("hutChoice".into(), Value::Array(hut_choice));
    }
    if let Some(r) = pick_rank {
        out.insert("rank".into(), json!([r.0, r.1, r.2])); // keep.rs Assess::rank of the main search's layout
    }
    if let Some((ca, ba)) = &kept {
        let k = pick_cur;
        out.insert("keptCurrent".into(), json!(k));
        out.insert("assess".into(), json!({"current": ca.text(), "currentOk": ca.ok(), "best": ba.text(), "bestOk": ba.ok()}));
        // what the layout offered leaves unbuilt: build sites not reached, character unlocks not finished in one harvest
        let pick = if k { ca } else { ba };
        out.insert("leaves".into(), json!({"sites": pick.unreached_names, "unlocks": pick.unlock_names}));
    }
    Ok(SearchRun { result: Value::Object(out), buildings: best, main_iters, main_elapsed_ms: main_ms, main_score, harvest, screened })
}

/// THE SEARCH CHOOSES EACH GATHERER'S HUT'S DIRECTION ON ITS PICK (hutfloor, 8 Dec). The Python search chose it (#23); the
/// engine's search held the save's direction and nothing wrote one, while up to 7 % of a pick's score rode on the hut's
/// exact direction (v075faults). For every built, staffed hut of `l`, in layout order: its directions are screened by
/// the hut's own runs (gatherer::aim_screen), and the best gatherer::CHOOSE_TOP are judged by the pick's own score (the
/// one exact run at the pick's `launch`, keep::assess). A direction is taken only when it scores strictly higher than
/// the best so far, starting from the direction the search held, and keeps what the pick keeps (acceptable, no fewer
/// build sites reached or unlocks finished): the result is never lower. A hut never aimed has no direction to hold
/// (the search scored it at its own best on every layout): its bar is that direction on the pick, and the pick's score
/// becomes the written direction's. The crew's wedge is not touched: the lock's flights (crew_t100) fly the launch's
/// stock, not the tiles a hut drains, so they are the same at every hut direction. Writes ctx.hut_aim for every such
/// hut (the plan's hut_aim: the direction the pick is scored at, which every step after it holds). `secs`: the wall
/// time left for it (None: no limit). `back`: for a second pass on the final layout, the directions held before the
/// first, each judged first and whatever the time left.
/// Returns each hut's row for the result and the pick's assessment when a direction changed.
#[allow(clippy::too_many_arguments)]
pub fn choose_hut_dirs(
    ctx: &mut ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    launch: &Launch,
    secs: Option<f64>,
    abort: Option<&Arc<std::sync::atomic::AtomicBool>>,
    back: Option<&BTreeMap<i64, f64>>,
    log: &mut dyn FnMut(String),
) -> (Vec<Value>, Option<crate::keep::Assess>) {
    let huts = crate::gatherer::choosable(ctx, l);
    if huts.is_empty() {
        return (Vec::new(), None);
    }
    let t0 = crate::search::now_ms();
    let over = || secs.is_some_and(|s| (crate::search::now_ms() - t0) / 1000.0 >= s) || abort.is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed));
    let set = |ctx: &mut ScoreCtx, id: i64, d: Option<f64>| match d {
        Some(d) => ctx.hut_aim.insert(id, d),
        None => ctx.hut_aim.remove(&id),
    };
    let mut cur: Option<crate::keep::Assess> = None; // the pick at the directions taken so far (assessed when first needed)
    let mut changed = false;
    let mut rows = Vec::new();
    for (hi, id, ch) in huts {
        let held = ctx.hut_aim.get(&id).copied().or_else(|| crate::gatherer::saved_aim(&ctx.town, id));
        let (mut to, mut tried) = (held, 0usize);
        let mut from_pick = f64::NAN;
        // THE WAY BACK (the second pass, on the final layout): the direction held before the first pass is judged first,
        // whatever the time (one exact run), so the pick never ends below its own score at the direction the search held
        if let Some(d0) = back.and_then(|m| m.get(&id)).copied().filter(|d0| to.is_some_and(|t| t.to_bits() != d0.to_bits())) {
            if !abort.is_some_and(|a| a.load(std::sync::atomic::Ordering::Relaxed)) {
                let c = cur.take().unwrap_or_else(|| crate::keep::assess(ctx, l, tiles, base, launch));
                from_pick = c.pick;
                let prev = set(ctx, id, Some(d0));
                let a = crate::keep::assess(ctx, l, tiles, base, launch);
                tried += 1;
                if a.ok() >= c.ok() && (a.unreached, a.unlock_open) <= (c.unreached, c.unlock_open) && a.pick > c.pick + 1e-9 {
                    cur = Some(a);
                    to = Some(d0);
                    changed = true;
                } else {
                    set(ctx, id, prev);
                    cur = Some(c);
                }
            }
        }
        let screen = if over() { Vec::new() } else { crate::gatherer::aim_screen(ctx, l, tiles, launch, hi, &ch) };
        let screened = screen.len();
        if !screen.is_empty() && !over() {
            // the pick as the search scored it
            let mut c = cur.take().unwrap_or_else(|| crate::keep::assess(ctx, l, tiles, base, launch));
            if from_pick.is_nan() {
                from_pick = c.pick;
            }
            if to.is_none() {
                // NEVER AIMED (no LauncherAimDir, no hutAim): the search scored this hut at its own best direction on
                // every layout (gatherer::best_aim inside the score), which no save holds. The plan needs one direction
                // to write, so the bar here is that direction on the pick, not the search's figure: the pick's score
                // becomes the written direction's, whichever way it moves
                // (a direction that is not a number is never written: the hut then stays as the search scored it, unless
                // one of the screen's scores strictly higher below)
                if let Some(d) = Some(crate::gatherer::hut_aim_of(ctx, l, tiles, launch, hi, &ch).0).filter(|d| d.is_finite()) {
                    to = Some(d);
                    set(ctx, id, to);
                    c = crate::keep::assess(ctx, l, tiles, base, launch);
                    tried += 1;
                    changed = true;
                }
            }
            for &(d, _) in screen.iter().take(crate::gatherer::CHOOSE_TOP) {
                if to.is_some_and(|t| t.to_bits() == d.to_bits()) {
                    continue;
                }
                if over() {
                    break;
                }
                let prev = set(ctx, id, Some(d));
                let a = crate::keep::assess(ctx, l, tiles, base, launch);
                tried += 1;
                if a.ok() >= c.ok() && (a.unreached, a.unlock_open) <= (c.unreached, c.unlock_open) && a.pick > c.pick + 1e-9 {
                    c = a;
                    to = Some(d);
                    changed = true;
                } else {
                    set(ctx, id, prev);
                }
            }
            cur = Some(c);
        }
        set(ctx, id, to); // the plan writes the direction the pick is scored at, also when it is the one the search held
        let to_pick = cur.as_ref().map(|c| c.pick).unwrap_or(f64::NAN);
        let deg = |d: Option<f64>| d.map(|d| format!("{d:.2}")).unwrap_or_else(|| "none".into());
        log(if to.map(f64::to_bits) != held.map(f64::to_bits) {
            format!(
                "Gatherer's Hut #{id}: direction {} -> {} degrees, the pick's score {from_pick:.1} -> {to_pick:.1} ({screened} directions screened by the hut's own runs, {tried} scored)",
                deg(held), deg(to)
            )
        } else if from_pick.is_nan() {
            format!("Gatherer's Hut #{id}: direction kept at {} degrees (no time left to choose)", deg(held))
        } else {
            format!(
                "Gatherer's Hut #{id}: direction kept at {} degrees: none of the {tried} scored of {screened} screened is higher than {to_pick:.1}",
                deg(held)
            )
        });
        rows.push(json!({"id": id, "char": ch, "from": held, "to": to, "fromPick": from_pick, "toPick": to_pick, "screened": screened, "tried": tried}));
    }
    (rows, if changed { cur } else { None })
}

/// layout.selftest_fast's check: FastScore.total() == the full total score after each random valid move.
pub fn fastcheck(ctx: &ScoreCtx, l: &mut [Bld], tiles: &Tiles, base: &[Bld], moves: usize, seed: u32) -> Value {
    let gd = ctx.gd.clone();
    let mut fs = FastScore::new(ctx, l, tiles, base, ctx.launch.clone());
    if !fs.supported {
        return json!({"supported": false, "checked": 0, "compared": 0, "bad": 1, "maxAbsDiff": 0, "min": 0, "max": 0});
    }
    let mut rnd = Rng::new(seed);
    let mut tl: Vec<i64> = tiles.iter().copied().collect();
    tl.sort_by(|a, b| tx(*a).cmp(&tx(*b)).then(ty(*a).cmp(&ty(*b))));
    let (mut checked, mut compared, mut bad) = (0usize, 0usize, 0usize);
    let (mut max_abs, mut mn, mut mx) = (0.0f64, f64::INFINITY, f64::NEG_INFINITY);
    let launch = ctx.launch.clone();
    let mut cmp = |fs: &mut FastScore, l: &[Bld]| {
        let a = fs.total(l, None);
        let b = total_score(ctx, l, tiles, base, &launch).0;
        compared += 1;
        if a != b {
            bad += 1;
        }
        max_abs = max_abs.max((a - b).abs());
        mn = mn.min(b);
        mx = mx.max(b);
    };
    let n = l.len();
    let idxs: Vec<usize> = (0..n).collect();
    while checked < moves {
        let ai = *rnd.choice(&idxs);
        let grp: Vec<(usize, (i64, i64, i64))> = if rnd.random() < 0.6 {
            let k = *rnd.choice(&tl);
            vec![(ai, (tx(k), ty(k), rnd.randint(0, 3)))]
        } else {
            let bi = *rnd.choice(&idxs);
            if bi != ai {
                vec![(ai, (l[bi].x, l[bi].y, l[bi].rot)), (bi, (l[ai].x, l[ai].y, l[ai].rot))]
            } else {
                vec![(ai, (l[ai].x, l[ai].y, l[ai].rot))]
            }
        };
        let old: Vec<(usize, (i64, i64, i64))> = grp.iter().map(|&(i, _)| (i, (l[i].x, l[i].y, l[i].rot))).collect();
        for &(i, p) in &grp {
            l[i].x = p.0;
            l[i].y = p.1;
            l[i].rot = p.2;
        }
        if !is_valid(&gd, l, tiles) {
            for &(i, p) in &old {
                l[i].x = p.0;
                l[i].y = p.1;
                l[i].rot = p.2;
            }
            continue;
        }
        let ix: Vec<usize> = grp.iter().map(|g| g.0).collect();
        fs.update(l, &ix);
        cmp(&mut fs, l);
        checked += 1;
        if rnd.random() < 0.3 {
            for &(i, p) in &old {
                l[i].x = p.0;
                l[i].y = p.1;
                l[i].rot = p.2;
            }
            fs.update(l, &ix);
            cmp(&mut fs, l);
        }
    }
    json!({"supported": true, "checked": checked, "compared": compared, "bad": bad, "maxAbsDiff": max_abs, "min": mn, "max": mx})
}

#[cfg(test)]
mod mix_tests {
    use super::*;

    /// The website's harvest playback in helper aim is the helper's own exact run (5 Dec, harvest job 1c0dee): every
    /// worker of that launch goes through a pocket by the Log Cabin and the bottom wall at the start. The exact run (f32,
    /// the fixed frame time of 172 Hz, as the forecast and the game) keeps all 17 workers out past it, as the game did;
    /// the hand-aim model the playback used (64-bit, jittered frames) lost every one of them under the bottom wall in
    /// the first seconds (5 of them on the model's stock), which the playback showed as workers vanishing.
    #[test]
    fn helper_aim_playback_is_the_exact_run() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("data/fixtures/forecast/j1751-20261205-1751/before.json");
        assert!(gp.exists() && sp.exists(), "game data or the job's save is missing");
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap()).unwrap());
        let launch = Launch { x: 13.556249618530273, aim: [0.30901700258255005, 0.9510565400123596], order: None, staff: None };
        let layout: Layout = town.buildings.iter().map(|b| (b.id, (b.x, b.y, b.rotation))).collect();
        let lost_early = |aim: AimMode| -> usize {
            let o = ScoreOpts { launch: Some(launch.clone()), save_launch: Some(launch.clone()), aim: Some(aim), fps: Some(172.0), ..Default::default() };
            let v = harvest_view(gd.clone(), town.clone(), &layout, &o, false).unwrap();
            let paths = v["paths"].as_array().unwrap();
            assert_eq!(paths.len(), 17);
            paths.iter().filter(|w| w["end"] == "returned" && w["points"].as_array().unwrap().last().unwrap()[2].as_f64().unwrap() < 15.0).count()
        };
        assert_eq!(lost_early(AimMode::Scripted), 0, "the exact run loses workers in the pocket");
        // the hand-aim model on the model's stock: 5 of 17 lost in the first seconds (all 17 on the job's own stock)
        assert!(lost_early(AimMode::Human) > 0, "the hand-aim model no longer loses any: update this test's note");
    }

    /// The replay is the scored run (8 Dec): in helper aim at a fixed frame time, with the coming harvest's stock in the
    /// options (launchSecs), the harvest view asked for with the save's stock flies the score's own exact run: each
    /// building's bounces and takes are the score's (the score may add a Gatherer's Hut's own harvest on top), and it
    /// says so (stockFrom 'launch'). Without launchSecs it flies the save's stock as before.
    #[test]
    fn replay_flies_the_scored_run() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("data/fixtures/forecast/j1751-20261205-1751/before.json");
        assert!(gp.exists() && sp.exists(), "game data or the job's save is missing");
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap()).unwrap());
        let launch = Launch { x: 13.556249618530273, aim: [0.30901700258255005, 0.9510565400123596], order: None, staff: None };
        let layout: Layout = town.buildings.iter().map(|b| (b.id, (b.x, b.y, b.rotation))).collect();
        let view = |secs: Option<f64>| -> Value {
            let o = ScoreOpts { launch: Some(launch.clone()), save_launch: Some(launch.clone()), aim: Some(AimMode::Scripted),
                                fps: Some(172.0), launch_secs: secs, ..Default::default() };
            let ctx = ctx_for(gd.clone(), town.clone(), &o);
            assert!(ctx.det(), "helper aim at 172 fps is one exact run");
            let b = layout_blds(&ctx, Some(&layout), &o).unwrap();
            let ln = ctx.launch.clone();
            harvest_view_blds(&ctx, &b.l, &b.tiles, &b.base, &ln, false, Some(true))
        };
        let by_id = |v: &Value| -> std::collections::BTreeMap<i64, (f64, f64)> {
            v.as_array().unwrap().iter().map(|b| (b["id"].as_i64().unwrap(), (b["bounces"].as_f64().unwrap(), b["took"].as_f64().unwrap()))).collect()
        };
        let v = view(Some(7200.0));
        assert_eq!(v["traced"]["stockFrom"], "launch");
        let (traced, scored) = (by_id(&v["traced"]["buildings"]), by_id(&v["mean"]["stage1"]["buildings"]));
        assert!(traced.len() > 50, "the replay hit only {} buildings", traced.len());
        let mut same = 0;
        for (id, (tb, tt)) in &traced {
            let (sb, st) = scored.get(id).copied().unwrap_or((0.0, 0.0));
            assert!(*tb <= sb + 1e-9 && *tt <= st + 1e-9, "building {id}: the replay has {tb} bounces / {tt} taken, the score {sb} / {st}");
            same += (*tb == sb && *tt == st) as usize;
        }
        assert!(same * 10 >= traced.len() * 9, "only {same} of {} buildings have the score's own bounces and takes", traced.len());
        assert!(!v["traced"]["events"].as_array().unwrap().is_empty() && !v["traced"]["stock"].as_object().unwrap().is_empty());
        // the save's stock, as before, when the options name no launch time: another harvest than the one two hours on
        let w = view(None);
        assert_eq!(w["traced"]["stockFrom"], "save");
        assert_ne!(by_id(&w["traced"]["buildings"]), traced, "two hours of regrowth changed nothing (the test proves little)");
    }

    /// Every seed of the one search (4 base searches and the extra ones) searches from a valid start on the demo town, ends
    /// on a valid layout and says what it started from.
    #[test]
    fn every_kind_searches() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/data/demo-town.yankai");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let (town, launch) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "demo").unwrap();
        let town = Arc::new(Town::from_value(town).unwrap());
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let n = 23; // the one search's first 23 seeds (onesearch.rs seeds): every kind but random (no wins)
        for k in 0..n {
            let o = SearchOpts {
                score: ScoreOpts { launch: launch.clone(), save_launch: launch.clone(), ..Default::default() },
                seed: 1 + k as u32,
                iters: Some(40),
                tune_launch: true,
                mix: Some(k),
                mix_base: Some(n),
                ..Default::default()
            };
            let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |_| {}).unwrap();
            assert!(is_valid(&gd, &r.buildings, &tiles), "search {k} ended on an invalid layout ({:?})", r.result["seedOrigin"]);
            assert!(r.result["seedOrigin"].as_str().map(|s| !s.is_empty()).unwrap_or(false));
            assert!(r.result["rank"].as_array().map(|a| a.len() == 3).unwrap_or(false));
        }
    }

    /// A stored layout on another town's buildings (library_layout): same id and type first, the rest of a type by level.
    #[test]
    fn library_layout_maps_by_id_then_type_and_level() {
        let b = |id: i64, ty: &str, lvl: i64| Bld { id, ty: ty.into(), x: 0, y: 0, rot: 0, lvl, state: "kNormal".into(), planned: false };
        let st = |id: i64, ty: &str, lvl: i64, x: i64| StoredBld { id, ty: ty.into(), lvl, x, y: x + 1, rot: 5 };
        let town = vec![b(1, "kFarm", 2), b(2, "kFarm", 0), b(3, "kMine", 1)];
        // the same ids and types: their own places (rotation taken mod 4)
        let same = library_layout(&town, &[st(1, "kFarm", 2, 10), st(2, "kFarm", 0, 20), st(3, "kMine", 1, 30)]);
        assert_eq!(same, [(1, (10, 11, 1)), (2, (20, 21, 1)), (3, (30, 31, 1))].into_iter().collect());
        // another player's ids: by type, highest level to highest level; a type this town lacks is left out; id 1 is a mine
        // there, so it goes by type too
        let other = library_layout(&town, &[st(50, "kFarm", 0, 20), st(51, "kFarm", 3, 10), st(1, "kMine", 1, 30), st(60, "kWell", 0, 40)]);
        assert_eq!(other, [(1, (10, 11, 1)), (2, (20, 21, 1)), (3, (30, 31, 1))].into_iter().collect());
        // fewer of a type stored: the highest level gets it, the rest are left out
        assert_eq!(library_layout(&town, &[st(9, "kFarm", 0, 20)]), [(1, (20, 21, 1))].into_iter().collect());
        assert_eq!(last_zone(8, true), Some(3));
    }

    /// A shared-library start (LibraryStart): the town's own layout comes back as it is; a stored layout with one building
    /// on another's place puts it back on a free spot; one that fits less than half is refused; the zoned seed of a mixed
    /// run starts from it and says so.
    #[test]
    fn library_start_repairs_and_seeds() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/data/demo-town.yankai");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let (town, launch) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "demo").unwrap();
        let town = Arc::new(Town::from_value(town).unwrap());
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let l0: Vec<Bld> = town.buildings.iter().map(|b| Bld { id: b.id, ty: b.ty.clone(), x: b.x, y: b.y, rot: b.rotation, lvl: b.upgrade_lvl, state: b.state.clone(), planned: false }).collect();
        let ln = launch.clone().unwrap_or(Launch { x: 10.0, aim: [0.0, 1.0], order: None, staff: None });
        let stored_of = |m: &Layout| -> Vec<StoredBld> {
            l0.iter().filter_map(|b| m.get(&b.id).map(|&(x, y, rot)| StoredBld { id: b.id, ty: b.ty.clone(), lvl: b.lvl, x, y, rot })).collect()
        };
        let own: Layout = l0.iter().map(|b| (b.id, (b.x, b.y, b.rot))).collect();
        let s = LibraryStart { stored: stored_of(&own), launch: None, label: "test".into(), dist: 0.0 };
        let (l, _, what) = library_start(&gd, &l0, &tiles, &s, &ln).unwrap();
        assert_eq!(l, l0, "the town's own layout comes back unchanged");
        assert!(what.contains("moved to a free spot") && what.starts_with("test:"), "{what}");
        // the second building stored on the first's place: the first keeps it, the second goes to a free spot
        let mut clash = own.clone();
        let (a, b) = (l0[0].clone(), l0[1].clone());
        clash.insert(b.id, (a.x, a.y, a.rot));
        let (l, _, what) = library_start(&gd, &l0, &tiles, &LibraryStart { stored: stored_of(&clash), ..s.clone() }, &ln).unwrap();
        assert!(is_valid(&gd, &l, &tiles), "{what}");
        assert_eq!(l.len(), l0.len());
        // nothing of it fits (every building off the land): refused
        let off: Layout = l0.iter().map(|b| (b.id, (-500, -500, 0))).collect();
        assert!(library_start(&gd, &l0, &tiles, &LibraryStart { stored: stored_of(&off), ..s.clone() }, &ln).is_none());
        // which zoned seed takes which: the same town's from Zone(0) on; a similar town's only on the run's last zoned seed
        let far = LibraryStart { dist: 8.0, label: "far".into(), ..s.clone() };
        let lib = vec![far.clone(), s.clone()];
        assert_eq!(library_pick(&lib, 0, Some(3)).map(|x| x.label.as_str()), Some("test"));
        assert_eq!(library_pick(&lib, 1, Some(3)).map(|x| x.label.as_str()), None);
        assert_eq!(library_pick(&lib, 3, Some(3)).map(|x| x.label.as_str()), Some("far"));
        assert!(library_pick(&[far], 0, Some(3)).is_none());
        // the first zoned seed of a mixed run (mix 0: Zone(0)) starts from it
        let o = SearchOpts {
            score: ScoreOpts { launch: launch.clone(), save_launch: launch.clone(), ..Default::default() },
            seed: 1,
            iters: Some(20),
            tune_launch: true,
            mix: Some(0),
            mix_base: Some(8),
            library: vec![s],
            ..Default::default()
        };
        let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |_| {}).unwrap();
        assert!(r.result["seedOrigin"].as_str().unwrap_or("").starts_with("test:"), "{:?}", r.result["seedOrigin"]);
        assert!(is_valid(&gd, &r.buildings, &tiles));
    }

    /// The website's launchSecs (ScoreOpts) and `bxp anneal`'s opts launch_secs run one function
    /// (towntick::set_launch_secs): the same stock and timers for the same seconds; without it, the median stock.
    /// The decoded save carries its clock (decode::saved_of) for the page to count from (launchAt.ts).
    #[test]
    fn launch_secs_one_path() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/data/demo-town.yankai");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let (town, launch) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "demo").unwrap();
        assert!(town["saved"]["seconds_since_2040"].is_number(), "the decoded save carries its clock");
        let town = Arc::new(Town::from_value(town).unwrap());
        let opts = |secs: Option<f64>| {
            let mut v = json!({"aim": "scripted", "frameDt": 1.0 / 172.0});
            if let Some(s) = secs {
                v["launchSecs"] = json!(s);
            }
            let mut o = ScoreOpts::from_json(&v).unwrap();
            o.launch = launch.clone();
            o
        };
        assert!(ctx_for(gd.clone(), town.clone(), &opts(None)).launch_stock.is_none());
        let web = ctx_for(gd.clone(), town.clone(), &opts(Some(900.0)));
        let mut cli = ctx_for(gd.clone(), town.clone(), &opts(None));
        crate::towntick::set_launch_secs(&mut cli, 900.0, 0.0, true);
        assert_eq!(web.launch_stock, cli.launch_stock);
        assert_eq!(web.tick_timers, cli.tick_timers);
        assert!(web.launch_stock.as_ref().map(|m| !m.is_empty()).unwrap_or(false));
        // a later harvest finds other stock (the tiles regrow and the idle harvesters work in between)
        let later = ctx_for(gd.clone(), town.clone(), &opts(Some(7200.0)));
        assert_ne!(web.tick_timers, later.tick_timers);
    }

    /// LOST OUT OF THE WEDGE (mark_wedge_lost): a worker the run removes before it ever bounces outside the wedge is not
    /// "at top speed" for the lock. His 8 Dec town with the Wishing Well swapped into the bottom-right corner (39,0)
    /// rotation 1 and the launch the lock's scan kept there (x 44.26875 at 87.2 degrees, 1/172 s): every worker reaches
    /// top speed within a second of its launch, and the ones launched at the higher speed go out through the right board
    /// wall half a second later. The flight now says so, the scan's row and the lock's times fail, and nothing else changes.
    #[test]
    fn a_wedge_that_loses_workers_is_no_wedge() {
        let ev: Vec<RunEvent> = vec![
            (0.1, 0, 7, 0, 50.0), (0.5, 0, 7, 0, 100.0), (0.6, 0, -1, 0, 100.0), (0.7, 0, 7, 0, 100.0), // 0: the wedge only, gone
            (0.1, 1, 7, 0, 50.0), (0.5, 1, 7, 0, 100.0), (0.9, 1, 9, 1, 3.0),                           // 1: took from 9 after, gone
            (0.2, 2, 7, 0, 100.0),                                                                      // 2: stays
            (0.3, 3, 7, 0, 20.0), (0.4, 3, 8, 0, 30.0),                                                 // 3: never at top speed, gone
            (0.5, 4, 7, 0, 100.0),                                                                      // 4: gone after the flight's seconds
            (0.5, 5, 7, 0, 100.0), (0.8, 5, 9, 0, 100.0),                                               // 5: bounced on 9 after, gone
            (0.5, 6, 7, 0, 100.0), (0.6, 6, 12, 2, 1.0), (0.7, 6, 7, 0, 100.0),                         // 6: its bounce gave site 12 a point, gone
        ];
        let mut t = vec![0.5, 0.5, 0.2, -1.0, 0.5, 0.5, 0.5];
        mark_wedge_lost(&mut t, &ev, &[-1.0, -3.0, 80.0, -2.0, -9.0, -2.0, -2.0], 5.0);
        assert_eq!(t, vec![WEDGE_LOST, 0.5, 0.2, -1.0, 0.5, 0.5, WEDGE_LOST]);

        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("data/fixtures/harvests/n-20261208-0457/before.json");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_json_str(&std::fs::read_to_string(sp).unwrap()).unwrap());
        let mut so = ScoreOpts::from_json(&json!({"aim": "scripted", "frameDt": 0.005813952535390854, "goal": "build"})).unwrap();
        so.launch = town.last_harvest.clone();
        so.save_launch = town.last_harvest.clone();
        let ctx = ctx_for(gd.clone(), town.clone(), &so);
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let mut l = crate::geometry::town_from_save(&town, &[]);
        let one = |b: &Bld| crate::geometry::cells_of(&gd, b).len() == 1;
        let w = l.iter().position(|b| one(b) && crate::harvest::HULLS.iter().any(|(t, _)| *t == b.ty)).expect("the Wishing Well");
        let j = l.iter().position(|b| one(b) && (b.x, b.y) == (39, 0)).expect("a one-cell building in the corner");
        let (wx, wy) = (l[w].x, l[w].y);
        (l[w].x, l[w].y, l[w].rot) = (39, 0, 1);
        (l[j].x, l[j].y) = (wx, wy);
        assert!(is_valid(&gd, &l, &tiles));
        let (x, deg) = (39.0 * 1.125 + 7.0 * 0.05 * 1.125, 20.0 + 48.0 * 1.4);
        let ln = Launch { x, aim: [crate::fdlibm::cos(crate::fdlibm::radians(deg)), crate::fdlibm::sin(crate::fdlibm::radians(deg))], order: ctx.launch.order.clone(), staff: None };
        let each = crew_t100(&ctx, &l, &tiles, &ln, 20.0, usize::MAX);
        let lost: Vec<usize> = (0..each.len()).filter(|&k| each[k] == WEDGE_LOST).collect();
        eprintln!("corner wedge: {} workers, lost out of the wedge {lost:?}, times {each:?}", each.len());
        // (a knife edge: one f32 step landing exactly on the wall's face. If a later change to the physics or the frame
        // time moves it, find the launch again with `bxp pocketscan` rather than suspect this check)
        assert!(!lost.is_empty(), "the corner launch loses workers out of the wedge (a knife-edge repro: see the comment): {each:?}");
        assert!(each.iter().all(|t| *t == WEDGE_LOST || (0.0..=20.0).contains(t)), "everyone else is at top speed: {each:?}");
        // the lock's readings all fail on it: the crew's times, the whole-crew scan row, and a lone first worker that is lost
        assert_eq!(wedge_times(&ctx, &l, &tiles, &ln, 20.0).1, -1.0);
        let row = &pocket_rows(&ctx, &l, &tiles, &ln, &[x], &[deg], 20.0, usize::MAX)[0];
        assert!(row.all < 0.0 && row.each == each, "{:?}", row.each);
        assert_eq!(lost[0], 0, "the first worker is one of them, so the first-worker scan sees it: {lost:?}");
        assert_eq!(first_t100(&ctx, &l, &tiles, &ln, 6.0), WEDGE_LOST);
        assert_eq!(pocket_rows(&ctx, &l, &tiles, &ln, &[x], &[deg], 6.0, 1)[0].t100, WEDGE_LOST);
        // and the search's start on this town takes a wedge that keeps its whole crew
        let (l2, ln2, k, _) = crate::zones::lock_any(&ctx, &crate::geometry::town_from_save(&town, &[]), &tiles, &ctx.launch).expect("this town has a wedge to lock");
        let e2 = crew_t100(&ctx, &l2, &tiles, &ln2, 20.0, usize::MAX);
        eprintln!("the lock on this town: {}", k.what);
        assert!(e2.iter().all(|t| *t >= 0.0), "the lock {} loses nobody: {e2:?}", k.what);
    }

    /// THE HUT'S DIRECTION ON THE PICK (choose_hut_dirs): his 5 Dec town (hut #529, the Tactician, the save's direction
    /// 31.52 degrees) in helper aim. The choice is judged by the pick's own score and never ends lower than the direction
    /// held; the context then holds the direction the plan writes; with no time it keeps the held one; hutAim and
    /// hutChoose are read from the request.
    #[test]
    fn hut_direction_is_chosen_by_the_picks_score() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("data/fixtures/harvests/n-20261205-1934/before.json");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_json_str(&std::fs::read_to_string(sp).unwrap()).unwrap());
        let mut so = ScoreOpts::from_json(&json!({"aim": "scripted", "frameDt": 1.0 / 172.0, "goal": "build"})).unwrap();
        so.launch = town.last_harvest.clone();
        so.save_launch = town.last_harvest.clone();
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let l = crate::geometry::town_from_save(&town, &[]);
        let mut ctx = ctx_for(gd.clone(), town.clone(), &so);
        assert!(ctx.det(), "helper aim at a fixed frame time is one-run scoring");
        // (the save's values first, as a search has them before its first check: derived inside a check they come from
        // the check's own run of the save)
        let _ = crate::score::values(&ctx);
        let launch = ctx.launch.clone();
        let huts = crate::gatherer::choosable(&ctx, &l);
        assert_eq!(huts.iter().map(|h| (h.1, h.2.as_str())).collect::<Vec<_>>(), vec![(529, "kTactician")]);
        let held = crate::gatherer::saved_aim(&town, 529).unwrap();
        assert!((held - 31.5228).abs() < 1e-3, "{held}");
        let a0 = crate::keep::assess(&ctx, &l, &tiles, &l, &launch);
        // no time: nothing screened, the held direction is the plan's
        let (rows, better) = choose_hut_dirs(&mut ctx, &l, &tiles, &l, &launch, Some(0.0), None, None, &mut |_| {});
        assert!(better.is_none() && rows.len() == 1 && rows[0]["screened"] == 0 && rows[0]["tried"] == 0, "{rows:?}");
        assert_eq!(ctx.hut_aim.get(&529).copied().map(f64::to_bits), Some(held.to_bits()));
        assert_eq!(crate::keep::assess(&ctx, &l, &tiles, &l, &launch).pick, a0.pick, "the held direction written out scores the same");
        // the choice
        ctx.hut_aim.clear();
        let mut said = Vec::new();
        let (rows, better) = choose_hut_dirs(&mut ctx, &l, &tiles, &l, &launch, None, None, None, &mut |m| said.push(m));
        let r = &rows[0];
        assert_eq!((r["id"].as_i64(), r["from"].as_f64().map(f64::to_bits)), (Some(529), Some(held.to_bits())));
        assert_eq!(r["screened"], 141, "every degree from 20 to 160");
        assert!(r["tried"].as_u64().unwrap() <= crate::gatherer::CHOOSE_TOP as u64 && r["tried"].as_u64().unwrap() > 0);
        assert_eq!(r["fromPick"].as_f64(), Some(a0.pick));
        let to = r["to"].as_f64().unwrap();
        assert!((crate::gatherer::AIM_MIN..=crate::gatherer::AIM_MAX).contains(&to));
        assert_eq!(ctx.hut_aim.get(&529).copied().map(f64::to_bits), Some(to.to_bits()), "the context holds the direction the plan writes");
        let a1 = crate::keep::assess(&ctx, &l, &tiles, &l, &launch);
        assert_eq!(r["toPick"].as_f64(), Some(a1.pick), "the row's score is the pick's at the chosen direction");
        assert!(a1.pick >= a0.pick, "never lower than the direction held: {} < {}", a1.pick, a0.pick);
        assert!((a1.unreached, a1.unlock_open) <= (a0.unreached, a0.unlock_open) && a1.ok() >= a0.ok());
        if to.to_bits() == held.to_bits() {
            assert!(better.is_none() && a1.pick == a0.pick);
        } else {
            assert!(a1.pick > a0.pick && better.map(|b| b.pick) == Some(a1.pick));
        }
        assert!(said.len() == 1 && said[0].starts_with("Gatherer's Hut #529: direction "), "{said:?}");
        eprintln!("{} ({} -> {})", said[0], a0.pick, a1.pick);
        // the way back: from a worse direction (the save's own, on this town), with no time at all, the direction held
        // before is judged and taken
        assert!(to.to_bits() != held.to_bits() && a1.pick > a0.pick, "on this town the choice finds a higher direction than the save's");
        ctx.hut_aim.insert(529, held);
        let backm: BTreeMap<i64, f64> = [(529, to)].into_iter().collect();
        let (rb, bb) = choose_hut_dirs(&mut ctx, &l, &tiles, &l, &launch, Some(0.0), None, Some(&backm), &mut |_| {});
        assert_eq!(rb[0]["to"].as_f64().map(f64::to_bits), Some(to.to_bits()), "{rb:?}");
        assert_eq!((rb[0]["tried"].as_u64(), rb[0]["screened"].as_u64()), (Some(1), Some(0)), "one exact run, nothing screened: {rb:?}");
        assert_eq!(bb.map(|b| b.pick), Some(a1.pick));
        assert_eq!(ctx.hut_aim.get(&529).copied().map(f64::to_bits), Some(to.to_bits()));
        // ... and it is not taken when it is not higher: back at the chosen direction, the save's is judged and left
        let backh: BTreeMap<i64, f64> = [(529, held)].into_iter().collect();
        let (rb, bb) = choose_hut_dirs(&mut ctx, &l, &tiles, &l, &launch, Some(0.0), None, Some(&backh), &mut |_| {});
        assert!(bb.is_none() && rb[0]["tried"] == 1 && rb[0]["to"].as_f64().map(f64::to_bits) == Some(to.to_bits()), "{rb:?}");
        assert_eq!(ctx.hut_aim.get(&529).copied().map(f64::to_bits), Some(to.to_bits()));
        // a hut never aimed (LauncherAimDir (0, 0)): the plan gets a direction, and the pick's figures are that direction's
        let mut tv: Value = serde_json::from_str(&std::fs::read_to_string(root.join("data/fixtures/harvests/n-20261205-1934/before.json")).unwrap()).unwrap();
        let hb = tv["buildings"].as_array_mut().unwrap().iter_mut().find(|b| b["id"] == 529).unwrap();
        hb["launcher_aim"] = json!({"$items": [0.0, 0.0]});
        let town0 = Arc::new(Town::from_value(tv).unwrap());
        assert!(crate::gatherer::saved_aim(&town0, 529).is_none());
        let mut c0 = ctx_for(gd.clone(), town0.clone(), &so);
        let (rows0, better0) = choose_hut_dirs(&mut c0, &l, &tiles, &l, &launch, None, None, None, &mut |_| {});
        let to0 = rows0[0]["to"].as_f64().expect("a direction to write");
        assert!(rows0[0]["from"].is_null() && c0.hut_aim.get(&529).copied().map(f64::to_bits) == Some(to0.to_bits()));
        let a0n = crate::keep::assess(&c0, &l, &tiles, &l, &launch);
        assert_eq!(better0.map(|b| b.pick), Some(a0n.pick), "the pick's assessment is the written direction's");
        assert_eq!(rows0[0]["toPick"].as_f64(), Some(a0n.pick));
        // a planned hut, a scaffold and a hut nobody works are not the search's to aim
        let mut tn: Value = serde_json::from_str(&std::fs::read_to_string(root.join("data/fixtures/harvests/n-20261205-1934/before.json")).unwrap()).unwrap();
        tn["buildings"].as_array_mut().unwrap().iter_mut().find(|b| b["id"] == 529).unwrap()["worker_char"] = Value::Null;
        let cn = ctx_for(gd.clone(), Arc::new(Town::from_value(tn).unwrap()), &so);
        assert!(crate::gatherer::choosable(&cn, &l).is_empty(), "nobody works the hut");
        let mut l2 = l.clone();
        let hi = l2.iter().position(|b| b.id == 529).unwrap();
        l2[hi].planned = true;
        assert!(crate::gatherer::choosable(&ctx, &l2).is_empty());
        l2[hi].planned = false;
        l2[hi].state = "kScaffold".into();
        assert!(crate::gatherer::choosable(&ctx, &l2).is_empty());
        // the request: a pick's hutAim is scored instead of the save's direction; hutChoose false switches the choice off
        let o = ScoreOpts::from_json(&json!({"aim": "scripted", "frameDt": 1.0 / 172.0, "hutAim": {"529": 44.5}, "hutChoose": false})).unwrap();
        assert_eq!(o.hut_choose, Some(false));
        assert_eq!(ctx_for(gd.clone(), town.clone(), &o).hut_aim.get(&529), Some(&44.5));
        assert!(ScoreOpts::from_json(&json!({})).unwrap().hut_aim.is_none() && crate::gatherer::CHOOSE);
        // one value scale: a pick scored with its hutAim uses the values of the save at the save's own direction
        let plain = ctx_for(gd.clone(), town.clone(), &so);
        let with = ctx_for(gd.clone(), town.clone(), &ScoreOpts { hut_aim: Some([(529, to)].into_iter().collect()), ..so.clone() });
        assert_eq!(format!("{:?}", crate::score::values(&with).0), format!("{:?}", crate::score::values(&plain).0));
        assert_eq!(crate::keep::assess(&with, &l, &tiles, &l, &launch).pick, a1.pick, "the page's re-score of the pick is the search's number");
    }

    /// The current layout's re-tuned launch (layout.py known_plans' "current (save), re-tuned launch"): a launch the game
    /// fires, other than where a search starts, scoring at least as well there; and a short search of mix 0 never offers
    /// a layout ranked below it.
    #[test]
    fn retuned_current_is_a_candidate() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/data/demo-town.yankai");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let (town, launch) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "demo").unwrap();
        let town = Arc::new(Town::from_value(town).unwrap());
        let so = ScoreOpts { launch: launch.clone(), save_launch: launch.clone(), aim: Some(AimMode::Scripted), frame_dt: Some(1.0 / 172.0), ..Default::default() };
        let ctx = ctx_for(gd.clone(), town.clone(), &so);
        let st = build_start(&ctx, &so.start_opts()).unwrap();
        let cur = crate::sim::reachable_launch(&full_launch(&ctx.town, &ctx.launch), crate::sim::start_launch_range(&ctx, &st.tiles));
        if let Some((bl, a)) = retuned_current(&ctx, &st.start, &st.tiles, &st.base) {
            assert_ne!(bl, cur);
            let mut fb = crate::rules::FirstBounce::new(&ctx, &st.start, &st.tiles, None);
            assert!(fb.ok(&gd, &st.start, &bl));
            let s0 = total_score(&ctx, &st.start, &st.tiles, &st.base, &cur).0;
            let s1 = total_score(&ctx, &st.start, &st.tiles, &st.base, &bl).0;
            assert!(s1 >= s0 - 1e-6, "re-tuned {s1} below the start launch's {s0}");
            let o = SearchOpts { score: so.clone(), seed: 1, iters: Some(20), tune_launch: true, mix: Some(0), mix_base: Some(1), ..Default::default() };
            let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |_| {}).unwrap();
            let rk = r.result["rank"].as_array().unwrap();
            let got = (rk[0].as_u64().unwrap() as usize, rk[1].as_u64().unwrap() as usize, rk[2].as_f64().unwrap());
            if r.result["wedge"]["locked"] == json!(true) {
                // under the wedge lock the current layout is weighed at its own wedge's launch only, never at a re-tuned
                // one out of it (8 Dec): what the search offers is on a launch of its lock instead
                assert_eq!(r.result["wedge"]["launchLocked"], json!(true), "a locked search offered a launch out of its wedge");
            } else {
                assert!(got <= a.rank(), "the search offered {got:?}, below the re-tuned current layout {:?}", a.rank());
            }
        }
    }

    /// 8 Dec, bug report 20261208-202214-harvest-5ae21c (a player's plan kept the layout as it was at a launch the helper
    /// then refused as red): an entry checked as it is (one-search's elite entries and earlier plans: check_only, at their
    /// own stored launch, never annealed or screened) at a launch the game draws red on this town never comes out at a red
    /// launch: the launch gate on the pick (rules::firing_launch) re-aims it before it is weighed and ranked.
    #[test]
    fn a_checked_entry_at_a_red_launch_comes_out_firing() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(root.join("web/app/src/data/gamedata.json")).unwrap()).unwrap());
        let (town, launch) =
            crate::decode::read_save_with_launch(&std::fs::read(root.join("web/app/src/data/demo-town.yankai")).unwrap(), &gd, "demo").unwrap();
        let town = Arc::new(Town::from_value(town).unwrap());
        let so0 = ScoreOpts { launch: launch.clone(), save_launch: launch.clone(), aim: Some(AimMode::Scripted), frame_dt: Some(1.0 / 172.0), ..Default::default() };
        let ctx = ctx_for(gd.clone(), town.clone(), &so0);
        let st = build_start(&ctx, &so0.start_opts()).unwrap();
        let mut fb = crate::rules::FirstBounce::new(&ctx, &st.start, &st.tiles, None);
        let (xlo, xhi) = crate::sim::launch_range(&st.tiles);
        let own = full_launch(&town, launch.as_ref().unwrap());
        let red = (0..=100)
            .flat_map(|i| (0..=28).map(move |k| (xlo + (xhi - xlo) * i as f64 / 100.0, 20.0 + 5.0 * k as f64)))
            .map(|(x, d)| Launch { x, aim: [crate::fdlibm::cos(crate::fdlibm::radians(d)), crate::fdlibm::sin(crate::fdlibm::radians(d))], ..own.clone() })
            .find(|ln| !fb.ok(&gd, &st.start, ln))
            .expect("a red launch on the demo town");
        let so = ScoreOpts { launch: Some(red.clone()), ..so0.clone() };
        let o = SearchOpts { score: so, seed: 1, check_only: true, own_start: Some("earlier plan (test)".into()), ..Default::default() };
        let mut lines = Vec::new();
        let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |l| lines.push(l)).unwrap();
        // the gate on the pick re-aimed it before the keep weighed it (not the keep's own re-aim of the save's launch)
        assert!(lines.iter().any(|l| l.starts_with("launch gate:")), "no launch gate line in {lines:#?}");
        let got: Launch = serde_json::from_value(r.result["launch"].clone()).unwrap();
        assert!(fb.ok(&gd, &r.buildings, &got), "the plan's launch x {} {:?} is red", got.x, got.aim);
        // the rank the one-search pick compares is the plan's at the launch it goes out at, not at the red one
        let sctx = ctx_for(gd.clone(), town.clone(), &o.score);
        let a = crate::keep::assess(&sctx, &r.buildings, &st.tiles, &st.base, &full_launch(&town, &got)).rank();
        let ar = crate::keep::assess(&sctx, &r.buildings, &st.tiles, &st.base, &red).rank();
        let rank: Vec<f64> = serde_json::from_value(r.result["rank"].clone()).unwrap();
        // (re-scored here in a fresh context, without the search's own staffing of planned buildings and huts, so not to the
        // digit: on this town 495.7 in the search, 504.8 here, 290.1 here at the red launch)
        assert!(
            (rank[2] - a.2).abs() < (rank[2] - ar.2).abs() && (rank[2] - a.2).abs() <= 0.05 * a.2.abs(),
            "rank {rank:?} vs {a:?} at the plan's launch ({ar:?} at the red one); log {lines:#?}"
        );
        assert_ne!((got.x, got.aim), (red.x, red.aim));
        let pt = crate::preview::PreviewTown::new(&gd, &town);
        let deg = crate::fdlibm::degrees(crate::fdlibm::atan2(got.aim[1], got.aim[0]));
        assert!(!pt.preview(got.x, deg).red, "bxp preview draws the plan's launch red");
    }

    /// WEDGE LOCK through the pick (8 Dec: his v0.2.60 search picked a launch out of any wedge). On a town with a Wishing
    /// Well, searches of the helper's run (helper aim at a fixed frame time, staffing moves, as the page asks) of several
    /// kinds each end on a launch of their wedge lock whose first worker reaches top speed within the lock's limit with
    /// its crew flying, say so in their origin and report it ("wedge"); the run has no hand-aim seed.
    #[test]
    fn every_seed_ends_in_its_wedge() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("data/fixtures/pro/apo-zarcos.json");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(&sp).unwrap()).unwrap()).unwrap());
        let so = ScoreOpts {
            aim: Some(AimMode::Scripted),
            frame_dt: Some(0.03999999910593033),
            goal: Some(crate::economy::Goal::Build),
            site_min_bp: Some(8.0),
            staff_moves: true,
            ..Default::default()
        };
        let n = 16;
        let ctx = ctx_for(gd.clone(), town.clone(), &so);
        assert!(ctx.det());
        let st = build_start(&ctx, &so.start_opts()).unwrap();
        let seeds = crate::onesearch::seeds_for(n, true, crate::onesearch::facts(&ctx, &st.start, &st.tiles), None);
        assert!(seeds.iter().all(|x| !x.hand), "a hand-aim seed in a helper-aim run");
        // the win-rate list (onesearch::STRATEGY_SEEDS off): zoned, funnel, top block, pack, the save and the run's last seed;
        // with the strategy seeds: Fortress hub, compact stone, piece table, random, hub 1 and the last
        for k in [0usize, 2, 3, 5, 6, n - 1] {
            let o = SearchOpts { score: so.clone(), seed: 1 + k as u32, iters: Some(60), plan_iters: Some(20), tune_launch: true, mix: Some(k), mix_base: Some(n), ..Default::default() };
            let mut logs = Vec::new();
            let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |m| logs.push(m)).unwrap();
            let origin = r.result["seedOrigin"].as_str().unwrap_or("").to_string();
            let w = &r.result["wedge"];
            eprintln!("search {k}: {origin}\n  wedge {w}");
            assert!(origin.contains("wedge lock: on"), "search {k}: {origin}");
            assert_eq!(w["locked"], json!(true), "search {k}: no lock on the pick ({origin})");
            assert_eq!(w["launchLocked"], json!(true), "search {k}: the pick's launch is not one of its wedge's ({origin}; {logs:?})");
            let (first, limit) = (w["first"].as_f64().unwrap(), w["limit"].as_f64().unwrap());
            assert!(first >= 0.0 && first <= limit, "search {k}: first worker at top speed in {first} s (limit {limit}; {origin})");
            let (all, limit_all) = (w["all"].as_f64().unwrap(), w["limitAll"].as_f64().unwrap());
            assert_eq!(w["atTopSpeed"], w["crew"], "search {k}: not the whole crew at top speed ({w}; {origin})");
            assert!(all >= 0.0 && all <= limit_all, "search {k}: the last of the crew at top speed at {all} s (limit {limit_all}; {origin})");
        }
    }

    /// EDGE RULE (seeds::EDGE_HARD, on by default): on towns whose workers pierce, whole searches of the helper's run (helper
    /// aim at a fixed frame time; start, moves and tidy pass included) end with no more pierced one-cell slabs or trees on
    /// wall-side cells than their edge-safe start left there, and say the count in the result. His town of 8 Dec (175
    /// wheat fields: enough to line the walls): none, on a zoned seed (ruin and recreate) and on a pack seed. His town of
    /// 5 Dec (55 wheat fields, fewer than its wall cells): the start cannot clear them all, and the search adds none.
    /// With edgeHard false the option is read.
    #[test]
    fn no_pierced_slab_or_tree_ends_on_the_wall() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        if !gp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let so = ScoreOpts {
            aim: Some(AimMode::Scripted),
            frame_dt: Some(0.03999999910593033),
            goal: Some(crate::economy::Goal::Build),
            site_min_bp: Some(8.0),
            staff_moves: true,
            ..Default::default()
        };
        let n = 16;
        let mut clean_picks = 0;
        let mut left_cases = 0;
        for (save, kinds, enough) in [("data/fixtures/harvests/n-20261208-0457/before.json", vec![0usize, 5], true), ("data/fixtures/forecast/j1751-20261205-1751/before.json", vec![0usize], false)] {
            let sp = root.join(save);
            if !sp.exists() {
                return;
            }
            let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(&sp).unwrap()).unwrap()).unwrap());
            let ctx = ctx_for(gd.clone(), town.clone(), &so);
            assert!(ctx.det() && ctx.edge_hard, "the edge rule is not on by default in a one-run search");
            let st = build_start(&ctx, &so.start_opts()).unwrap();
            let n_marked = crate::seeds::edge_pierced(&ctx, &st.start, &ctx.launch).iter().filter(|m| **m).count();
            let in_save = crate::seeds::edge_count(&ctx, &st.start, &st.tiles, &ctx.launch);
            eprintln!("{save}: {n_marked} pierced one-cell slabs and trees, {in_save} on the wall in the save");
            assert!(n_marked > 100 && in_save > 0, "{save}: its crew does not pierce, or nothing is on the wall (the test proves nothing)");
            for &k in &kinds {
                let o = SearchOpts { score: so.clone(), seed: 1 + k as u32, iters: Some(300), plan_iters: Some(20), tune_launch: true, mix: Some(k), mix_base: Some(n), ..Default::default() };
                let mut logs = Vec::new();
                let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |m| logs.push(m)).unwrap();
                eprintln!("{save} search {k}: {} {:?}", r.result["edgeRule"], logs.iter().filter(|l| l.contains("edge")).collect::<Vec<_>>());
                assert!(is_valid(&gd, &r.buildings, &st.tiles), "{save} search {k} ended on an invalid layout");
                if r.buildings.iter().zip(st.start.iter()).all(|(a, b)| (a.x, a.y, a.rot) == (b.x, b.y, b.rot)) {
                    continue; // nothing ranked above the town as it stands: its tiles are where the player put them
                }
                // what the edge-safe start left on the wall ("..., N left on it"; no line: nothing was there)
                let left: usize = logs.iter().find(|l| l.starts_with("edge-safe start:")).and_then(|l| l.rsplit(", ").next()).and_then(|t| t.split(' ').next()).and_then(|t| t.parse().ok()).unwrap_or(0);
                let on_wall = crate::seeds::edge_count(&ctx, &r.buildings, &st.tiles, &ctx.launch);
                assert!(on_wall <= left, "{save} search {k} ({:?}): {on_wall} pierced slabs or trees on wall-side cells, the start left {left}; {logs:?}", r.result["seedOrigin"]);
                // Fast harvest's frame time: the rule is two cells deep, and the pick has no more within two cells of a wall
                // than its start left there
                let near_left: usize = logs.iter().find(|l| l.starts_with("edge-safe start, 2 cells deep:")).and_then(|l| l.split(": ").nth(1)).and_then(|t| t.split(' ').next()).and_then(|t| t.parse().ok()).expect("no line for the two-cell start");
                let near = crate::seeds::edge_count_within(&ctx, &r.buildings, &st.tiles, &ctx.launch, 2);
                assert!(near <= near_left, "{save} search {k}: {near} pierced slabs or trees within two cells of a wall, the start left {near_left}; {logs:?}");
                assert_eq!(r.result["edgeRule"], json!({"on": true, "onWall": on_wall, "depth": 2, "near": near}), "{save} search {k}");
                if enough {
                    assert_eq!(on_wall, 0, "{save} search {k} ({:?}): a town with wheat enough for its walls keeps {on_wall} on them; {logs:?}", r.result["seedOrigin"]);
                    clean_picks += 1;
                } else if left > 0 {
                    left_cases += 1;
                }
            }
        }
        assert!(clean_picks > 0, "no search on his 8 Dec town moved anything (the test proves nothing)");
        assert!(left_cases > 0, "the 5 Dec town's start left nothing on the wall (that case is not tested)");
        let sp = root.join("data/fixtures/harvests/n-20261208-0457/before.json");
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(&sp).unwrap()).unwrap()).unwrap());
        assert!(!ctx_for(gd.clone(), town.clone(), &ScoreOpts { edge_hard: Some(false), ..so.clone() }).edge_hard, "edgeHard false is not read");
        // the depth follows the frame time: two cells at Fast harvest's 1/25 s, one at 1/172 s; edgeDepth sets it
        assert_eq!(ctx_for(gd.clone(), town.clone(), &so).edge_depth, 2);
        assert_eq!(ctx_for(gd.clone(), town.clone(), &ScoreOpts { frame_dt: Some(0.005813952535390854), ..so.clone() }).edge_depth, 1);
        assert_eq!(ctx_for(gd.clone(), town, &ScoreOpts { edge_depth: Some(1), ..so.clone() }).edge_depth, 1);
    }

    /// ENCLOSED RULE (enclosed.rs, on by default, the maintainer 8 Dec): whole searches of the helper's run on his town of 8 Dec
    /// (start, moves, tidy pass and the keep included) end with no resource tile inside the building cluster, whatever
    /// the seed starts from (a zoned start, a funnel, a pack, the save), never keep the town as it stands (which has
    /// some), and say the count and what the start's clearing did in the result. By hand too. With enclosedRule false the
    /// option is read and the result says the count without the rule.
    #[test]
    fn no_resource_tile_ends_inside_the_cluster() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (gp, sp) = (root.join("web/app/src/data/gamedata.json"), root.join("data/fixtures/harvests/n-20261208-0457/before.json"));
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(&sp).unwrap()).unwrap()).unwrap());
        let so = ScoreOpts {
            aim: Some(AimMode::Scripted),
            frame_dt: Some(0.03999999910593033),
            goal: Some(crate::economy::Goal::Build),
            site_min_bp: Some(8.0),
            staff_moves: true,
            ..Default::default()
        };
        let ctx = ctx_for(gd.clone(), town.clone(), &so);
        assert!(ctx.enclosed, "the enclosed rule is not on by default");
        let st = build_start(&ctx, &so.start_opts()).unwrap();
        let in_save = crate::enclosed::count(&gd, &st.start, &st.tiles);
        eprintln!("the save: {in_save} resource tiles inside its building cluster");
        assert!(in_save > 0, "the town as it stands has no resource tile inside its cluster (the test proves little)");
        let n = 16;
        for (k, hand) in [(0usize, false), (2, false), (5, false), (6, false), (0, true)] {
            let score = if hand { ScoreOpts { aim: Some(AimMode::Human), frame_dt: None, ..so.clone() } } else { so.clone() };
            let o = SearchOpts { score, seed: 1 + k as u32, iters: Some(300), plan_iters: Some(20), tune_launch: true, mix: Some(k), mix_base: Some(n), ..Default::default() };
            let mut logs = Vec::new();
            let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |m| logs.push(m)).unwrap();
            let e = &r.result["enclosedRule"];
            eprintln!("search {k} (hand {hand}): {e} {:?}\n  {:?}", r.result["seedOrigin"], logs.iter().filter(|l| l.contains("cluster")).collect::<Vec<_>>());
            assert!(is_valid(&gd, &r.buildings, &st.tiles), "search {k} ended on an invalid layout");
            let inside = crate::enclosed::count(&gd, &r.buildings, &st.tiles);
            assert_eq!(e["on"], json!(true), "search {k}");
            assert_eq!(e["inside"], json!(inside), "search {k}: the count the result says");
            // (by hand there is no wedge lock: the zoned start keeps the wheat lane under its launcher, which the launch
            // needs, and the search adds none)
            let left = e["start"]["left"].as_u64().unwrap() as usize;
            if !hand {
                assert_eq!(left, 0, "search {k} ({:?}): the start was not cleared; {logs:?}", r.result["seedOrigin"]);
            }
            assert!(inside <= left, "search {k} ({:?}): {inside} resource tiles inside the building cluster, the start left {left}; {logs:?}", r.result["seedOrigin"]);
            assert_eq!(r.result["keptCurrent"], json!(false), "search {k}: the town as it stands ({in_save} inside) was kept");
        }
        // off: read, the start is not cleared and the result says the count
        let off = ScoreOpts { enclosed_rule: Some(false), ..so.clone() };
        assert!(!ctx_for(gd.clone(), town.clone(), &off).enclosed, "enclosedRule false is not read");
        let o = SearchOpts { score: off, seed: 1, iters: Some(60), plan_iters: Some(20), tune_launch: true, mix: Some(0), mix_base: Some(n), ..Default::default() };
        let r = search(gd.clone(), town, None, &o, &mut |_| {}, &mut |_| {}).unwrap();
        let e = &r.result["enclosedRule"];
        assert_eq!(e["on"], json!(false));
        assert!(e["start"].is_null(), "the start was cleared with the rule off");
        assert_eq!(e["inside"], json!(crate::enclosed::count(&gd, &r.buildings, &st.tiles)));
    }

    /// The screen of a search's bests (screen_bests, layout.py screen_seeds): in helper aim the search with it offers a
    /// layout that ranks no lower than the same search without it (its last best is among the screened ones), on a valid
    /// layout.
    #[test]
    fn screen_bests_never_lower() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/data/demo-town.yankai");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let (town, launch) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "demo").unwrap();
        let town = Arc::new(Town::from_value(town).unwrap());
        let so = ScoreOpts { launch: launch.clone(), save_launch: launch.clone(), aim: Some(AimMode::Scripted), frame_dt: Some(1.0 / 172.0), ..Default::default() };
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let rank = |r: &SearchRun| {
            let rk = r.result["rank"].as_array().unwrap();
            (rk[0].as_u64().unwrap() as usize, rk[1].as_u64().unwrap() as usize, rk[2].as_f64().unwrap())
        };
        for k in 0..2 {
            let o = SearchOpts { score: so.clone(), seed: 1 + k as u32, iters: Some(60), tune_launch: true, mix: Some(k), mix_base: Some(2), ..Default::default() };
            let plain = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |_| {}).unwrap();
            let o2 = SearchOpts { screen_bests: true, ..o };
            let scr = search(gd.clone(), town.clone(), None, &o2, &mut |_| {}, &mut |_| {}).unwrap();
            assert!(is_valid(&gd, &scr.buildings, &tiles));
            assert!(rank(&scr) <= rank(&plain), "seed {k}: screened {:?} below unscreened {:?}", rank(&scr), rank(&plain));
        }
    }

    /// The staffing and order climb (staffing::restaff, layout.py's restaff on its pick) runs at the end of each website
    /// search with staffing moves: it never ends below where it started, its score is the search's own score of the
    /// launch it returns, and the search reports the climb.
    #[test]
    fn restaff_at_search_end() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/data/demo-town.yankai");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let (town, launch) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "demo").unwrap();
        let town = Arc::new(Town::from_value(town).unwrap());
        let so = ScoreOpts {
            launch: launch.clone(),
            save_launch: launch.clone(),
            aim: Some(AimMode::Scripted),
            frame_dt: Some(1.0 / 172.0),
            staff_moves: true,
            ..Default::default()
        };
        let ctx = ctx_for(gd.clone(), town.clone(), &so);
        let st = build_start(&ctx, &so.start_opts()).unwrap();
        let full = full_launch(&ctx.town, &ctx.launch);
        let r = crate::staffing::restaff_serial(&ctx, &st.start, &st.tiles, &st.base, &full, true, crate::staffing::RESTAFF_SECONDS);
        assert!(r.from.is_finite() && r.check >= r.from, "the climb ended at {} below its start {}", r.check, r.from);
        assert_eq!(r.check, total_score(&ctx, &st.start, &st.tiles, &st.base, &r.launch).0);
        assert!(r.evals >= 1 && r.rounds >= 1);
        let o = SearchOpts { score: so.clone(), seed: 1, iters: Some(20), tune_launch: true, mix: Some(1), mix_base: Some(2), ..Default::default() };
        let mut logs = Vec::new();
        search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |m| logs.push(m)).unwrap();
        assert!(logs.iter().any(|m| m.starts_with("staffing and order: score ")), "no climb at the search's end: {logs:?}");
        let o = SearchOpts { score: ScoreOpts { staff_moves: false, ..so.clone() }, ..o };
        let mut logs = Vec::new();
        search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |m| logs.push(m)).unwrap();
        assert!(!logs.iter().any(|m| m.starts_with("staffing and order")), "a climb without staffing moves");
    }

    /// THE LEFTOVER TIME (tidy::polish): a timed search climbs from its pick until its end checks; the result says so,
    /// a kept climb is strictly higher, and the whole call still ends within its wall time. A fixed number of moves has none.
    #[test]
    fn leftover_time_is_searched_from_the_pick() {
        let root = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = root.join("web/app/src/data/gamedata.json");
        let sp = root.join("web/app/src/data/demo-town.yankai");
        if !gp.exists() || !sp.exists() {
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let (town, launch) = crate::decode::read_save_with_launch(&std::fs::read(sp).unwrap(), &gd, "demo").unwrap();
        let town = Arc::new(Town::from_value(town).unwrap());
        let so = ScoreOpts { launch: launch.clone(), save_launch: launch.clone(), aim: Some(AimMode::Scripted), frame_dt: Some(1.0 / 172.0), ..Default::default() };
        let wall = 12.0; // 8 s left the climb under 1 s on this town since the enclosed rule's stage 2 (#418)
        let o = SearchOpts { score: so.clone(), seed: 1, seconds: Some(wall), wall_seconds: Some(wall), ..Default::default() };
        let t = crate::search::now_ms();
        let r = search(gd.clone(), town.clone(), None, &o, &mut |_| {}, &mut |_| {}).unwrap();
        let took = (crate::search::now_ms() - t) / 1000.0;
        assert!(took <= wall + 0.5, "a {wall} s search took {took:.2} s");
        let p = r.result.get("polish").unwrap_or_else(|| panic!("no leftover-time climb: {}", r.result));
        if p["skipped"].as_bool() == Some(true) {
            // a loaded machine (the full suite beside other jobs) can spend the time before it: skipped only for want of time
            assert!(p["left"].as_f64().unwrap() < WALL_POLISH_MIN, "{p}");
            eprintln!("leftover-time climb skipped on this machine's load: {p}");
        } else {
            assert!(p["seconds"].as_f64().unwrap() >= WALL_POLISH_MIN * 0.5, "{p}");
            if p["kept"].as_bool().unwrap() {
                assert!(p["to"].as_f64().unwrap() > p["from"].as_f64().unwrap(), "{p}");
            }
        }
        let o = SearchOpts { score: so, seed: 1, iters: Some(20), ..Default::default() };
        let r = search(gd, town, None, &o, &mut |_| {}, &mut |_| {}).unwrap();
        assert!(r.result.get("polish").is_none(), "a climb with a fixed number of moves");
    }

}
