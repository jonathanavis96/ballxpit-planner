//! `bxp anneal` and `bxp caps`: the search loop of tools/layout.py --engine rust.
//!
//! layout.py keeps the orchestration (seeds, starts, the final pick, reports, the save writer) and hands the searches
//! to one `bxp anneal` process: every seed's whole annealing loop runs here, `jobs` seeds at a time on rayon threads,
//! each with its own scoring context, so a seed's search is the same on 1 thread or 16 (same seed, same `iters`, same
//! plan). Each seed runs as layout.search would (same moves, PRNG stream, temperature rule, screen, run reuse, launch
//! tuning, last bests).
//!
//! Request (JSON, --request FILE): the common part `save`, `opts` (layout.py's CONF opts), `values`, `launch`,
//! `save_launch`, `base`, `tiles`, `seconds`, `iters` (0: run on `seconds`), `movable`, `tune_launch`, `keep_bests`,
//! `progress_s` (default 10), `jobs`, `keep_clean` (default 20); opts `fps` / `frame_jitter` / `frame_double` /
//! `frame_triple`: the player's frame rate (ScoreCtx.fps), `harvest_cycle_s`, `pocket_guard`, `wedge` (wedge.rs prototype) and the rules' settings
//! (economy::RuleOpts keys); `deterministic` (notes/deterministic-mode.md), `scripted_runs` (simulated runs per score) and `check_runs`
//! (every score is the check's, with that many runs; measurements only, with `reuse` false); and `seeds`: [{`seed`, `start` (default the common `start`), `launch` (default
//! the common one), `opts` (merged over the common opts, e.g. {"aim": "human"} for a seed searched in another aim
//! mode)}]; `strategy_seeds` true: the seed source (seed_hook.rs) gives each seed without a `start` its start, launch
//! and `origin` (`strategy_table_ms`, default seed_hook::TABLE_MS; `strategy_table_trials` N > 0: exactly N trial moves instead, the
//! same starts on any machine, which layout.py sends with --iters); without it a seed with `strategy` ("hub", "pocket",
//! "stone", "table") and no `start` gets that strategy's start (seeds::named_starts; caps `named_seeds`). Without `seeds` it is the protocol-1 request of one search (`seed`, `start`): text progress on stdout and
//! the result to --out, as before.
//!
//! Output with `seeds`: one JSON object per line on stdout, flushed as it happens, in completion order:
//!   {"ev": "log", "text"}               a line to show (the seed source's notes)
//!   {"ev": "start", "seed", "thread"}
//!   {"ev": "progress", "seed", "elapsed_s", "iters", "temperature", "current", "best"}   every progress_s
//!   {"ev": "done", "seed", "text"}       layout.search's last log line ("done: N iterations, best ...")
//!   {"ev": "result", "seed", "result"}   the seed's result (below); a killed run keeps the seeds already done
//!   {"ev": "error", "seed", "error"}     the seed's search failed (layout.py falls back for that seed)
//!   {"ev": "end", "seeds", "jobs", "seconds", "iters"}                                  every seed finished
//! A result: `ids` and `layout` ([[x, y, rot]] in the start's order), `origin` (the seed source's, or null), `score`, `launch`, `iters`, `seconds`, `harvest` {runs,
//! reused, evals}, `screened`, `full_evals`, `clean`, `bests` [{pos, score, launch}] (the last keep_bests best states),
//! `staff`. With --out the results also go to FILE as {"results": [...]} in the request's seed order.

use crate::{ff, game_data, opt, read_json};
use bxp_engine::caps::{PROTOCOL, RULES};
use bxp_engine::economy::{Goal, HarvestModel};
use bxp_engine::gamedata::GameData;
use bxp_engine::geometry::{tkey, Bld, Tiles};
use bxp_engine::harvest::{AimMode, Dist};
use bxp_engine::layout as lay;
use bxp_engine::py::{lpad, py_fmt_f};
use bxp_engine::score::{make_ctx, CtxOpts, ScoreCtx};
use bxp_engine::search::{anneal, AnnealOpts, Tune};
use bxp_engine::seed_hook;
use bxp_engine::sim::sim_mode;
use bxp_engine::town::{Launch, Town};
use rayon::prelude::*;
use serde_json::{json, Map, Value};
use std::io::Write;
use std::sync::{Arc, Mutex};
use std::time::Instant;

/// `bxp caps`: {"protocol", "rules", "multi_seed", "strategy_seeds", "frame_rate"} (layout.rust_engine_problem asks
/// before choosing Rust). frame_rate: the request's opts fps / frame_jitter are scored with (ScoreCtx.fps); frame_dt:
/// opts frame_dt, a fixed frame time (ScoreCtx.frame_dt). one_run: opts deterministic in the game's f32, and `bxp rescore`.
pub(crate) fn cmd_caps() -> i32 {
    println!("{}", json!({"protocol": PROTOCOL, "rules": RULES, "multi_seed": true, "strategy_seeds": seed_hook::AVAILABLE, "named_seeds": seed_hook::AVAILABLE, "named_variant": seed_hook::AVAILABLE,
        "frame_rate": true, "frame_dt": true, "one_run": true, "sim": 2, "zone_seeds": seed_hook::AVAILABLE, "funnel_seeds": seed_hook::AVAILABLE, "topfree_seeds": seed_hook::AVAILABLE, "launch_stock": true, "ruin": true, "path_moves": true, "compact_moves": true, "trade_moves": true, "exit_moves": true, "held_moves": true, "clock_scale": true, "clock_until": true, "bp_until": true,"rescore_red": true, "pocket": true, "lock_wedge": true, "ruin_kinds": bxp_engine::onesearch::ruin_kind_names(), "edge_safe": true, "tick_in_flight": true, "seed_temp": true, "tidy": 1, "preview": 1, "fort_move": true, "web_search": 1, "pick": 1, "place": 1, "one_search": 1, "rounds": 1,
        "plan_tick_phase": bxp_engine::harvest::plan_tick_phase()}));
    0
}

/// `bxp place [--request FILE]` (stdin without --request): layout.py's stage 2, the planned buildings that found no room
/// at the start placed after its search (layout::place_planned: the first free spot that closes no resource tile inside
/// the building cluster while the enclosed rule is on). {"layout": [buildings], "tiles": [[x, y]], "types": [type],
/// "idFrom": 2100, "enclosed": bool (default the engine's rule)} -> {"placed": [building or null per type, each placed
/// one standing when the next is placed], "notes": [lines], "inside": the count after}.
pub(crate) fn cmd_place(args: &[String]) -> i32 {
    let text = match super::opt(args, "--request") {
        Some(p) => std::fs::read_to_string(p).unwrap_or_default(),
        None => {
            let mut s = String::new();
            let _ = std::io::Read::read_to_string(&mut std::io::stdin(), &mut s);
            s
        }
    };
    let rq: Value = match serde_json::from_str(&text) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("place: the request is not JSON: {e}");
            return 2;
        }
    };
    let gd = super::game_data();
    let mut l = blds_of(&rq["layout"]);
    let tiles: Tiles = rq["tiles"].as_array().map(|a| a.iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect()).unwrap_or_default();
    let enclosed = rq.get("enclosed").and_then(|v| v.as_bool()).unwrap_or(bxp_engine::enclosed::RULE);
    let mut nid = rq.get("idFrom").and_then(|v| v.as_i64()).unwrap_or(2100);
    let mut notes: Vec<String> = Vec::new();
    let mut placed: Vec<Value> = Vec::new();
    for t in rq["types"].as_array().map(|a| a.iter().filter_map(|x| x.as_str()).collect::<Vec<_>>()).unwrap_or_default() {
        if !gd.buildings.contains_key(t) {
            eprintln!("place: unknown building type {t}");
            return 2;
        }
        match bxp_engine::layout::place_planned(&gd, &l, &tiles, t, nid, enclosed, &mut |m| notes.push(m)) {
            Some(b) => {
                placed.push(json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": true}));
                l.push(b);
            }
            None => placed.push(Value::Null),
        }
        nid += 1;
    }
    println!("{}", json!({"placed": placed, "notes": notes, "inside": bxp_engine::enclosed::count(&gd, &l, &tiles)}));
    0
}

pub(crate) fn launch_of(v: &Value) -> Launch {
    Launch {
        x: v[0].as_f64().unwrap(),
        aim: [v[1][0].as_f64().unwrap(), v[1][1].as_f64().unwrap()],
        order: v.get(2).and_then(|o| o.as_array()).map(|a| a.iter().map(|x| x.as_str().unwrap().to_string()).collect()),
        staff: v.get(3).and_then(bxp_engine::staffing::from_json),
    }
}

pub(crate) fn blds_of(v: &Value) -> Vec<Bld> {
    v.as_array()
        .expect("a building list")
        .iter()
        .map(|b| Bld {
            id: b["id"].as_i64().unwrap(),
            ty: b["type"].as_str().unwrap().to_string(),
            x: b["x"].as_i64().unwrap(),
            y: b["y"].as_i64().unwrap(),
            rot: b["rot"].as_i64().unwrap(),
            lvl: b["lvl"].as_i64().unwrap_or(0),
            state: b["state"].as_str().unwrap_or("kNormal").to_string(),
            planned: b["planned"].as_bool().unwrap_or(false),
        })
        .collect()
}

fn pos_json(l: &[Bld]) -> Value {
    Value::Array(l.iter().map(|b| json!([b.x, b.y, b.rot])).collect())
}

fn launch_json(l: &Option<Launch>) -> Value {
    match l {
        // a 4th item only when the launch carries a staffing: {building id: character or null}
        Some(l) if l.staff.is_some() => json!([l.x, l.aim, l.order, l.staff]),
        Some(l) => json!([l.x, l.aim, l.order]),
        None => Value::Null,
    }
}

/// Progress of one seed as it happens.
enum Prog<'a> {
    /// protocol 1: layout.search's own text line every 10 s
    Text,
    /// protocol 2: a JSON event every progress_s
    Json(&'a (dyn Fn(Value) + Sync), f64),
}

/// The scoring context of a request's opts `o` (layout.py's CONF opts) at `launch`.
pub(crate) fn ctx_of(gd: &Arc<GameData>, town: &Arc<Town>, rq: &Value, o: &Value, launch: &Launch) -> ScoreCtx {
    let save_launch = launch_of(&rq["save_launch"]);
    let f = |k: &str| o.get(k).and_then(|x| x.as_f64());
    let staff = o.get("staff").and_then(|s| s.as_object()).map(|m| {
        m.iter().map(|(k, v)| (k.parse::<i64>().unwrap(), v.as_str().unwrap().to_string())).collect::<std::collections::BTreeMap<_, _>>()
    });
    let ctx = make_ctx(
        gd.clone(),
        town.clone(),
        &CtxOpts {
            launch: Some(launch.clone()),
            save_launch: Some(save_launch),
            lookahead_levels: f("lookahead_levels"),
            harvests_per_hour: f("harvests_per_hour"),
            harvest_cycle_s: f("harvest_cycle_s"),
            values: rq["values"].as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.as_f64().unwrap())).collect()),
            harvest_model: o.get("harvest_model").and_then(|x| x.as_str()).and_then(HarvestModel::parse),
            harvest_runs: o.get("harvest_runs").and_then(|x| x.as_u64()).map(|x| x as usize),
            aim: o.get("aim").and_then(|x| x.as_str()).and_then(AimMode::parse),
            aim_deg: f("aim_deg"),
            aim_dist: o.get("aim_dist").and_then(|x| x.as_str()).and_then(Dist::parse),
            staff: Some(staff.unwrap_or_default()),
            wheat_touch: f("wheat_touch"),
            fps: f("fps"), // the player's frame rate (layout.py FRAME); engine-rs's default only when unknown
            frame_dt: f("frame_dt"), // a fixed frame time (helper/fixeddt.py): every frame exactly this long
            frame_jitter: f("frame_jitter"),
            frame_double: f("frame_double"),
            frame_triple: f("frame_triple"),
            goal: o.get("goal").and_then(|x| x.as_str()).and_then(Goal::parse),
            goal_weight: f("goal_weight"),
            site_min_bp: f("site_min_bp"),
            rules: bxp_engine::economy::RuleOpts::from_json(o), // the 3 Dec rules' settings (economy.DEFAULT_OPTS keys)
            ..Default::default()
        },
    );
    if let Some(x) = f("aim_x") {
        ctx.aim_x.set(Some(x)); // world units, as layout.py's CONF
    }
    let mut ctx = ctx;
    ctx.reuse = o.get("reuse").and_then(|x| x.as_bool()).unwrap_or(true);
    ctx.screen = o.get("screen").and_then(|x| x.as_bool()).unwrap_or(true);
    // the search's pocket guard (layout.py's CONF opts pocket_guard): search.rs Scorer::traps -> pocket::guard_traps
    ctx.pocket_guard = o.get("pocket_guard").and_then(|x| x.as_bool()).unwrap_or(false);
    // the search's harvests on a share of the harvest clock (ScoreCtx.clock_scale; layout.py --short-clock seeds)
    ctx.clock_scale.set(o.get("clock_scale").and_then(|x| x.as_f64()).filter(|k| k.is_finite() && *k > 0.0).unwrap_or(1.0).clamp(0.2, 1.0));
    // the player walks to the launch (nothing writes it): hand aim keeps x within sim::WALK_X (layout.py --walk-to-launch)
    ctx.walk_to_launch = o.get("walk_to_launch").and_then(|x| x.as_bool()).unwrap_or(false);
    // Gatherer's Huts (gatherer.rs): layout.py's CONF opts hut_aim {building id: degrees} and hut_aim_mode
    bxp_engine::gatherer::set_opts(&mut ctx, o);
    if let Some(n) = o.get("check_runs").and_then(|x| x.as_u64()) {
        ctx.check_runs.set(Some(n as usize)); // score every layout by the independent check (no run reuse: opts reuse false)
    }
    if let Some(n) = o.get("scripted_runs").and_then(|x| x.as_u64()) {
        ctx.runs_override.set(Some((n as usize, n as usize))); // simulated runs per score
    }
    if let Some(d) = o.get("deterministic").and_then(|x| x.as_bool()) {
        ctx.deterministic = d; // one exact harvest, or (false) the spread; unsaid: make_ctx's (helper aim = one run)
        if !d {
            ctx.frame_dt = f("frame_dt").filter(|v| v.is_finite() && *v > 0.0); // the spread: a fixed frame time only when given
        }
    }
    if let Some(m) = o.get("launch_stock").and_then(|x| x.as_object()) {
        // {building id: units}: the coming harvest's stock for one-run scoring (ScoreCtx.launch_stock)
        let ls: std::collections::HashMap<i64, i32> =
            m.iter().filter_map(|(k, v)| Some((k.parse().ok()?, v.as_f64()?.trunc() as i32))).collect();
        ctx.launch_stock = Some(std::sync::Arc::new(ls.into_iter().collect()));
    }
    if let Some(secs) = o.get("launch_secs").and_then(|x| x.as_f64()) {
        // the stock projected for the coming harvest (harvest_sim.project_stock in Rust: equal to the game's on 122 of 122
        // tiles): `launch_secs` town seconds after the save, `offline_secs` of them with the game closed; a request's own
        // launch_stock is kept; the town ticks during the one exact run (opts tick_in_flight, default on). The website's
        // ScoreOpts launchSecs runs the same function (towntick::set_launch_secs).
        let off = o.get("offline_secs").and_then(|x| x.as_f64()).unwrap_or(0.0);
        let tif = o.get("tick_in_flight").and_then(|x| x.as_bool()).unwrap_or(true);
        bxp_engine::towntick::set_launch_secs(&mut ctx, secs, off, tif);
    }
    ctx.wedge = o.get("wedge").and_then(|x| x.as_bool()).unwrap_or(false); // the wedge prototype (wedge.rs)
    ctx
}

/// One seed's search: `rq` the common request, `spec` the seed's own part ({seed, start?, launch?, opts?}).
/// Returns (result JSON, layout.search's "done" line).
fn run_seed(gd: &Arc<GameData>, town: &Arc<Town>, rq: &Value, spec: &Value, prog: &Prog) -> (Value, String) {
    let mut opts = rq["opts"].as_object().cloned().unwrap_or_default();
    if let Some(o) = spec.get("opts").and_then(|o| o.as_object()) {
        for (k, v) in o {
            opts.insert(k.clone(), v.clone());
        }
    }
    let o = Value::Object(opts);
    let mut launch = launch_of(spec.get("launch").filter(|v| !v.is_null()).unwrap_or(&rq["launch"]));
    let mut ctx = ctx_of(gd, town, rq, &o, &launch);
    let f = |k: &str| o.get(k).and_then(|x| x.as_f64());
    let mut start = blds_of(spec.get("start").filter(|v| !v.is_null()).unwrap_or(&rq["start"]));
    let base = blds_of(&rq["base"]);
    let tiles: Tiles = rq["tiles"].as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
    // opts pocket (zones::pocket_start, one-run scoring; layout.py --pocket-seeds all): the wedge pocket on this seed's
    // own start, whatever it starts from: the Wishing Well into the bottom row and the launch into the wedge under it
    let mut pocket_what: Option<String> = None;
    if ctx.det() && o.get("pocket").and_then(|x| x.as_bool()).unwrap_or(false) {
        if let Some((l2, ln2, what)) = bxp_engine::zones::pocket_start(&ctx, &start, &tiles, &launch, 0) {
            start = l2;
            launch = ln2;
            ctx = ctx_of(gd, town, rq, &o, &launch);
            pocket_what = Some(what);
        }
    }
    // opts lock_wedge (zones::wedge_lock, one-run scoring; default onesearch::LOCK_WEDGE): the Wishing Well stays in its
    // wedge and the launch in it for the whole search. A start without the Well in a wedge gets the wedge pocket first.
    let mut lock: Option<bxp_engine::zones::WedgeLock> = None;
    if ctx.det() && o.get("lock_wedge").and_then(|x| x.as_bool()).unwrap_or(bxp_engine::onesearch::LOCK_WEDGE) {
        if let Some((l2, ln2, k, changed)) = bxp_engine::zones::lock_any(&ctx, &start, &tiles, &launch) {
            start = l2;
            if ln2 != launch {
                launch = ln2;
                ctx = ctx_of(gd, town, rq, &o, &launch);
            }
            if let Some(w) = changed {
                pocket_what = Some(match pocket_what.take() {
                    Some(p) => format!("{p} + {w}"),
                    None => w,
                });
            }
            lock = Some(k);
        }
    }
    // opts bp_until (ScoreCtx.bp_until, layout.py --bp-until seeds): this seed's search counts only the build points given
    // in the first bp_until of the harvest clock. Read here and not in ctx_of, so only the seed's own search scores this
    // way: the pocket start above, `bxp rescore` (the final pick and every report) and the other commands keep every point.
    ctx.bp_until = f("bp_until").filter(|k| k.is_finite() && *k > 0.0).unwrap_or(1.0).min(1.0);
    // opts enclosed (enclosed.rs RULE when not given): no resource tile inside the building cluster
    if let Some(e) = o.get("enclosed").and_then(|x| x.as_bool()) {
        ctx.enclosed = e;
    }
    // ENCLOSED RULE (enclosed.rs; opts enclosed): the start with its harvesters out in the field and its block packed
    // with no hole (the wedge lock's buildings stay, the lock must still hold and the launch stay one the game allows).
    // Not with a `movable` list (layout.py's planned-building stage: only those buildings may move; the loop's own rule
    // still keeps every move from closing a tile in).
    let cleared = (ctx.enclosed && rq["movable"].is_null()).then(|| bxp_engine::layout::clear_start_checked(&ctx, &mut start, &tiles, &launch, lock.as_ref()));
    // opts reach (reach.rs RULE when not given): every harvester next to its resource
    if let Some(e) = o.get("reach").and_then(|x| x.as_bool()) {
        ctx.reach = e;
    }
    // opts ring (reach.rs RING when not given): no tile of another resource in a harvester's range (with the reach rule)
    if let Some(e) = o.get("ring").and_then(|x| x.as_bool()) {
        ctx.ring = e;
    }
    // opts ring_space (reach.rs SPACE when not given): no ring cell shared by two harvesters of one type (with the ring rule)
    if let Some(e) = o.get("ring_space").and_then(|x| x.as_bool()) {
        ctx.ring_space = e;
    }
    // opts edge_safe (seeds::edge_safe, one-run scoring; seeds::EDGE_SAFE when not given): the start's pierced tiles off the
    // town's edge
    let edge_moved = if ctx.det() && o.get("edge_safe").and_then(|x| x.as_bool()).unwrap_or(bxp_engine::seeds::EDGE_SAFE) {
        // the wedge lock's buildings stay where it put them
        bxp_engine::seeds::edge_safe(&ctx, &mut start, &tiles, &launch, lock.as_ref().map(|k| k.fixed.as_slice()).unwrap_or(&[]))
    } else {
        0
    };
    // REACH RULE (reach.rs; opts reach): the start's stranded harvesters next to their resource (not with a `movable` list,
    // as the enclosed rule's start), keeping the edge rule as this search keeps it
    let edge_on = ctx.det() && o.get("edge_hard").and_then(|x| x.as_bool()).unwrap_or(ctx.edge_hard);
    let reached = (ctx.reach && rq["movable"].is_null()).then(|| bxp_engine::layout::fix_start_checked(&ctx, &mut start, &tiles, &launch, lock.as_ref(), edge_on));
    let sim = sim_mode(&ctx);
    let tune = if sim && rq["tune_launch"].as_bool().unwrap_or(true) {
        let xr = bxp_engine::sim::aim_launch_range(&ctx, &tiles);
        Some(Tune {
            launch: bxp_engine::sim::reachable_launch(
                &bxp_engine::sim::full_launch(town, &launch),
                bxp_engine::sim::start_launch_range(&ctx, &tiles),
            ),
            xr,
            mv: bxp_engine::sim::launch_move,
            // the staffing moves (opts staffing, on unless the request says false)
            staff: if o.get("staffing").and_then(|x| x.as_bool()).unwrap_or(false) { bxp_engine::staffing::StaffMoves::new(&ctx, &start) } else { None },
        })
        .map(|mut t| {
            // the locked launch is the search's start, whatever start_launch_range would make of it
            if lock.as_ref().is_some_and(|k| !k.allows(&t.launch)) {
                t.launch = bxp_engine::sim::full_launch(town, &launch);
            }
            t
        })
    } else {
        None
    };
    let iters = rq["iters"].as_u64().filter(|x| *x > 0);
    let seed = spec["seed"].as_i64().unwrap_or(1);
    let every_ms = match prog {
        Prog::Text => 10000.0,
        Prog::Json(_, s) => s * 1000.0,
    };
    let mut last = 0.0;
    let r = anneal(
        gd,
        &start,
        &tiles,
        &base,
        &mut |l| lay::make_scorer(&ctx, &tiles, &base, l),
        AnnealOpts {
            seed: seed as u32,
            iters,
            seconds: if iters.is_some() { None } else { Some(rq["seconds"].as_f64().unwrap_or(100.0)) },
            movable: rq["movable"].as_array().map(|a| a.iter().map(|x| x.as_i64().unwrap()).collect()),
            tune,
            screen: lay::screen_of(&ctx, f("screen_z")),
            keep_bests: rq["keep_bests"].as_u64().unwrap_or(40) as usize,
            keep_clean: rq["keep_clean"].as_u64().unwrap_or(20) as usize,
            repair: Some(bxp_engine::score::repair_info(&ctx, &start)),
            // a seed's own temperatures (opts t0 / t1, caps seed_temp): layout.py's polish seeds anneal the save's own
            // layout at a low temperature (local moves only); the others keep the defaults
            t0: f("t0").filter(|t| *t > 0.0).unwrap_or(AnnealOpts::default().t0),
            t1: f("t1").filter(|t| *t > 0.0).unwrap_or(AnnealOpts::default().t1),
            // the noise study (3 Dec): re-check the best state on the 64-run check every N iterations (opts check_every)
            check_every: o.get("check_every").and_then(|x| x.as_u64()).unwrap_or(0),
            // FORTRESS TO THE SITES (search.rs FortMove; opts fort_p / fort_start, 0 and 0: off)
            fort: {
                let p = f("fort_p").unwrap_or(bxp_engine::search::FORT_P);
                let st = o.get("fort_start").and_then(|x| x.as_u64()).map(|x| x as usize).unwrap_or(bxp_engine::search::FORT_START_SPOTS);
                bxp_engine::search::FortMove::new(&ctx, &start, p, st)
            },
            draw_every: if ctx.det() { o.get("draw_every").and_then(|x| x.as_u64()).unwrap_or(0) } else { 0 },
            draw_runs: o.get("draw_runs").and_then(|x| x.as_u64()).unwrap_or(16) as u32,
            // path-aware moves (one-run scoring only): opts path_p, the share of building moves
            path_p: if ctx.det() { o.get("path_p").and_then(|x| x.as_f64()).unwrap_or(0.0) } else { 0.0 },
            // compacting moves: opts compact_p, the share of building moves
            compact_p: o.get("compact_p").and_then(|x| x.as_f64()).unwrap_or(0.0),
            // trade moves (search.rs TRADE_P): opts trade_p, the share of trial moves (0: off)
            trade_p: f("trade_p").unwrap_or(bxp_engine::search::TRADE_P),
            exit_p: if ctx.det() { f("exit_p").unwrap_or(bxp_engine::search::EXIT_P) } else { 0.0 },
            // held moves (search.rs HELD_P): opts held_p, the share of trial moves (one-run scoring only)
            held_p: if ctx.det() { f("held_p").unwrap_or(bxp_engine::search::HELD_P) } else { 0.0 },
            // a short-clock seed (opts clock_scale < 1) goes on on the game's clock once this share of its budget is spent
            clock_until: if ctx.clock_scale.get() < 1.0 { f("clock_until").unwrap_or(0.0).clamp(0.0, 1.0) } else { 0.0 },
            // the game's launch rule inside the search (no red aim preview), the same check as the final pick's
            launch_rule: if sim { Some(bxp_engine::rules::launch_rule(&ctx, &start, &tiles, Some(launch.clone()))) } else { None },
            lock: lock.clone(),
            // ENCLOSED RULE (enclosed.rs; opts enclosed): no move closes a resource tile in
            enclosed: ctx.enclosed,
            // REACH RULE (reach.rs; opts reach): no move leaves one more harvester with nothing of its resource in range
            reach: if ctx.reach { bxp_engine::reach::marks(&ctx, &start, &launch, edge_on) } else { Default::default() },
            // EDGE RULE (seeds::EDGE_HARD; opts edge_hard): no move puts a pierced slab or tree on a wall-side cell
            edge_depth: ctx.edge_depth,
            edge_hard: if ctx.det() && o.get("edge_hard").and_then(|x| x.as_bool()).unwrap_or(ctx.edge_hard) {
                bxp_engine::seeds::edge_pierced(&ctx, &start, &launch)
            } else {
                vec![]
            },
            ruin: {
                // ruin-and-recreate moves (zones.rs): the request's ruin_p / block_p (a seed's own opts override)
                let p = |k: &str| o.get(k).or_else(|| rq.get(k)).and_then(|x| x.as_f64()).unwrap_or(0.0);
                let (pr, pb) = (p("ruin_p"), p("block_p"));
                if pr > 0.0 || pb > 0.0 {
                    Some(bxp_engine::zones::RuinOpts::new(&ctx, &start, &tiles, pr, pb))
                } else {
                    None
                }
            },
            ..Default::default()
        },
        &mut |p| {
            if p.elapsed_ms - last >= every_ms {
                last = p.elapsed_ms;
                match prog {
                    Prog::Text => println!(
                        "  {}s iter {} T={} current={} best={}",
                        lpad(&py_fmt_f(p.elapsed_ms / 1000.0, 0), 5),
                        lpad(&p.iters.to_string(), 6),
                        ff(p.temperature, 2, 6),
                        ff(p.current, 1, 9),
                        ff(p.best, 1, 9)
                    ),
                    Prog::Json(emit, _) => emit(json!({"ev": "progress", "seed": seed, "elapsed_s": p.elapsed_ms / 1000.0,
                        "iters": p.iters, "temperature": p.temperature, "current": p.current, "best": p.best})),
                }
            }
        },
    );
    let hs = r.harvest.unwrap_or_default();
    let secs = r.elapsed_ms / 1000.0;
    let mut extra = String::new();
    if hs.runs > 0 {
        extra = format!("; harvest runs {}, {}% reused", hs.runs, py_fmt_f(100.0 * hs.reused as f64 / hs.runs as f64, 0));
        if lay::screen_of(&ctx, None).is_some() {
            extra += &format!("; screen rejected {} of {} scored trials", r.screened, r.screened + r.full_evals);
        }
    }
    if r.fort.iter().any(|&n| n > 0) {
        extra += &format!("; Fortress to the sites: {}{} tried, {} accepted{}", if r.fort[0] > 0 { "moved at the start, " } else { "" },
                          r.fort[1], r.fort[2], if r.fort[3] > 0 { format!(", {} draws found no spot covering more sites than it does", r.fort[3]) } else { String::new() });
    }
    if r.checks.0 > 0 {
        extra += &format!("; {} checks on {} harvests, check-best {}", r.checks.0, bxp_engine::sim::CHECK_RUNS,
                          r.checks.1.map(|c| py_fmt_f(c, 1)).unwrap_or_default());
    }
    if r.path[0] > 0 {
        extra += &format!("; path moves {} tried, {} accepted ({} traced runs)", r.path[0], r.path[1], r.path[2]);
    }
    if r.trade[0] + r.trade[2] > 0 {
        extra += &format!("; trade moves {} tried, {} accepted ({} draws found no trade)", r.trade[0], r.trade[1], r.trade[2]);
    }
    if r.start_reaimed || r.red_rejected > 0 {
        extra += &format!("; red-preview launch rule: {} trials met a red launch (re-aimed or rejected){}", r.red_rejected, if r.start_reaimed { ", start launch re-aimed" } else { "" });
    }
    if r.launch_rule_off {
        extra += "; red-preview launch rule OFF (the start's launch is red and no legal launch was found)";
    }
    if r.staff_moves[0] > 0 {
        extra += &format!("; staffing moves {} tried, {} accepted", r.staff_moves[0], r.staff_moves[1]);
    }
    if r.ruin[0] + r.ruin[2] > 0 {
        extra += &format!("; ruin-and-recreate {} tried, {} accepted; block moves {} tried, {} accepted", r.ruin[0], r.ruin[1], r.ruin[2], r.ruin[3]);
    }
    if r.held.iter().sum::<u64>() > 0 {
        extra += &format!("; held moves {} tried, {} accepted, {} draws with no held worker", r.held[0], r.held[1], r.held[2]);
    }
    let done = format!(
        "  done: {} iterations, best {} ({} trial moves/s{}) [rust]",
        r.iters,
        py_fmt_f(r.score, 1),
        py_fmt_f(r.iters as f64 / secs.max(1e-9), 0),
        extra
    );
    let out = json!({
        "seed": seed,
        "ids": r.layout.iter().map(|b| b.id).collect::<Vec<_>>(),
        "origin": match (&pocket_what, spec.get("origin").and_then(|v| v.as_str())) {
            (Some(w), Some(og)) => json!(format!("{og} + {w}")),
            (Some(w), None) => json!(format!("the save + {w}")),
            (None, _) => spec.get("origin").cloned().unwrap_or(Value::Null),
        },
        "layout": pos_json(&r.layout), "score": r.score, "launch": launch_json(&r.launch), "iters": r.iters, "seconds": secs,
        "harvest": {"runs": hs.runs, "reused": hs.reused, "evals": hs.evals}, "screened": r.screened, "full_evals": r.full_evals,
        "clean": r.clean,
        "red_rejected": r.red_rejected, "start_reaimed": r.start_reaimed, "launch_rule_off": r.launch_rule_off,
        "ruin": r.ruin,
        "lock": lock.as_ref().map(|k| k.what.clone()), "wedge_rejected": r.wedge_rejected,
        "fort": r.fort,
        "path": r.path,
        "trade": r.trade,
        "exit": r.exit,
        "held": r.held,
        "edge_safe": edge_moved,
        "enclosed": {"on": ctx.enclosed, "inside": bxp_engine::enclosed::count(&ctx.gd, &r.layout, &tiles), "rejected": r.enclosed_rejected,
                     "start": cleared.as_ref().map(|c| json!({"before": c.before, "left": c.left, "harvestersOut": c.out, "moved": c.moved, "turned": c.turned, "fillers": c.fillers, "evicted": c.evicted, "nodes": c.nodes}))},
        "reach": {"on": ctx.reach, "bad": bxp_engine::reach::count(&ctx.gd, &r.layout, &tiles, &bxp_engine::reach::marks(&ctx, &r.layout, r.launch.as_ref().unwrap_or(&launch), edge_on)), "rejected": r.reach_rejected,
                   "start": reached.as_ref().map(|f| json!({"before": f.before, "left": f.left, "moved": f.moved.len()}))},
        "ring": {"on": ctx.reach && ctx.ring, "violations": bxp_engine::reach::ring_count(&ctx.gd, &r.layout, &bxp_engine::reach::Marks { ring: true, ..bxp_engine::reach::marks(&ctx, &r.layout, r.launch.as_ref().unwrap_or(&launch), edge_on) }),
                  "rejected": r.ring_rejected, "start": reached.as_ref().map(|f| json!({"before": f.ring.before, "left": f.ring.left, "trades": f.ring.trades.len()})),
                  "space": ctx.reach && ctx.ring && ctx.ring_space,
                  "shared": bxp_engine::reach::shared_count(&ctx.gd, &r.layout, &tiles, &bxp_engine::reach::Marks { space: true, ..bxp_engine::reach::marks(&ctx, &r.layout, r.launch.as_ref().unwrap_or(&launch), edge_on) }),
                  "spaceRejected": r.space_rejected,
                  "spaceStart": reached.as_ref().map(|f| json!({"before": f.space.before, "left": f.space.left, "moved": f.space.moved.len()}))},
        "clock_at": r.clock_at,
        "bests": r.bests.iter().map(|(l, s, ln)| json!({"pos": pos_json(l), "score": s, "launch": launch_json(ln)})).collect::<Vec<_>>(),
        "staff": ctx.staff.borrow().iter().map(|(k, v)| (k.to_string(), Value::from(v.clone()))).collect::<Map<String, Value>>(),
    });
    (out, done)
}

/// The seed source (seed_hook.rs, seeds.rs) gives each seed without its own `start` a start layout, launch and origin;
/// when it cannot (a build without the feature, an error) the seeds keep the request's start, and a log line says so.
fn strategy_specs(gd: &Arc<GameData>, town: &Arc<Town>, rq: &Value, specs: &mut [Value]) {
    let todo: Vec<usize> = (0..specs.len()).filter(|&k| specs[k].get("start").is_none_or(|v| v.is_null())).collect();
    if todo.is_empty() {
        return;
    }
    let launch = launch_of(&rq["launch"]);
    let ctx = ctx_of(gd, town, rq, &rq["opts"], &launch);
    let start = blds_of(&rq["start"]);
    let base = blds_of(&rq["base"]);
    let tiles: Tiles = rq["tiles"].as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
    let seeds: Vec<u32> = todo.iter().map(|&k| specs[k]["seed"].as_i64().unwrap_or(1) as u32).collect();
    let tms = rq["strategy_table_ms"].as_f64().unwrap_or(seed_hook::TABLE_MS);
    let ttr = rq["strategy_table_trials"].as_u64().unwrap_or(0) as usize;
    let say = |m: String| println!("{}", json!({"ev": "log", "text": m}));
    match seed_hook::strategy_starts(&ctx, &start, &tiles, &base, &launch, &seeds, tms, ttr, &mut |m| say(m)) {
        Ok(ss) => {
            for (&k, s) in todo.iter().zip(ss) {
                let sp = specs[k].as_object_mut().unwrap();
                sp.insert("start".into(), Value::Array(s.layout.iter().map(|b| json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y,
                    "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": b.planned})).collect()));
                sp.insert("launch".into(), launch_json(&Some(s.launch)));
                sp.insert("origin".into(), json!(s.origin));
            }
        }
        Err(e) => say(format!("note: strategy seeds off: {e}; the seeds start from the request's start")),
    }
}

/// Seeds that name their strategy (`"strategy": "hub"`, no `start`; layout.py's default path asks for Fortress hubs
/// this way): the seed source gives each its start, launch and origin (seeds::named_starts); a seed whose strategy
/// does not fit keeps the request's start, and a log line says so.
fn named_specs(gd: &Arc<GameData>, town: &Arc<Town>, rq: &Value, specs: &mut [Value]) {
    let open = |specs: &[Value]| -> Vec<usize> {
        (0..specs.len())
            .filter(|&k| specs[k].get("strategy").and_then(|v| v.as_str()).is_some() && specs[k].get("start").is_none_or(|v| v.is_null()))
            .collect()
    };
    if open(specs).is_empty() {
        return;
    }
    let launch = launch_of(&rq["launch"]);
    let ctx = ctx_of(gd, town, rq, &rq["opts"], &launch);
    let start = blds_of(&rq["start"]);
    let base = blds_of(&rq["base"]);
    let tiles: Tiles = rq["tiles"].as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
    library_specs(gd, &ctx, rq, specs, &start, &tiles, &launch);
    let todo = open(specs);
    if todo.is_empty() {
        return;
    }
    // a seed's own "variant" (layout.py --chain: one seed of a longer list) wins over its place among the seeds naming
    // the same strategy (caps named_variant)
    let named: Vec<(u32, String, Option<usize>)> = todo
        .iter()
        .map(|&k| {
            (specs[k]["seed"].as_i64().unwrap_or(1) as u32, specs[k]["strategy"].as_str().unwrap().to_string(),
             specs[k]["variant"].as_u64().map(|v| v as usize))
        })
        .collect();
    let tms = rq["strategy_table_ms"].as_f64().unwrap_or(seed_hook::TABLE_MS);
    let ttr = rq["strategy_table_trials"].as_u64().unwrap_or(0) as usize;
    let say = |m: String| println!("{}", json!({"ev": "log", "text": m}));
    // the seed the piece table is measured with (layout.py --chain: the full list's first seed needing it)
    let tseed = rq["strategy_table_seed"].as_u64().map(|v| v as u32);
    match seed_hook::named_starts(&ctx, &start, &tiles, &base, &launch, &named, tseed, tms, ttr, &mut |m| say(m)) {
        Ok(ss) => {
            for (&k, s) in todo.iter().zip(ss) {
                let Some(s) = s else { continue };
                let sp = specs[k].as_object_mut().unwrap();
                sp.insert("start".into(), Value::Array(s.layout.iter().map(|b| json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y,
                    "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": b.planned})).collect()));
                sp.insert("launch".into(), launch_json(&Some(s.launch)));
                sp.insert("origin".into(), json!(s.origin));
            }
        }
        Err(e) => say(format!("note: named strategy seeds off: {e}; those seeds start from the request's start")),
    }
}

/// The shared library's layouts in the request (`library`, layout.py --library; the same list the website's search gets,
/// websearch.rs library_starts): the zoned seeds start from them as the website's do (layout.rs library_pick: the same
/// town's on the first zoned seeds, a similar town's on the run's last one; library_start maps and repairs). A seed's
/// variant is its own `variant` (layout.py --chain) or its place among the zoned seeds; `library_runs` is the full
/// search's seed count (default: this request's).
fn library_specs(gd: &Arc<GameData>, ctx: &bxp_engine::score::ScoreCtx, rq: &Value, specs: &mut [Value], start: &[Bld], tiles: &Tiles, launch: &Launch) {
    let lib = bxp_engine::websearch::library_starts(rq.get("library"));
    if lib.is_empty() {
        return;
    }
    let say = |m: String| println!("{}", json!({"ev": "log", "text": m}));
    let scripted = ctx.aim.get() == bxp_engine::harvest::AimMode::Scripted;
    let runs = rq["library_runs"].as_u64().map(|n| n as usize).unwrap_or(specs.len());
    let last = bxp_engine::layout::last_zone(runs, scripted);
    let mut place = 0usize;
    for sp in specs.iter_mut() {
        if sp.get("strategy").and_then(|v| v.as_str()) != Some("zone") {
            continue;
        }
        let v = sp["variant"].as_u64().map(|v| v as usize).unwrap_or(place);
        place += 1;
        // its variant written down, so the zoned seeds left to named_specs keep their own (not 0, 1, ... among the rest)
        sp.as_object_mut().unwrap().insert("variant".into(), json!(v));
        if !sp.get("start").is_none_or(|v| v.is_null()) {
            continue; // (it has a start of its own: the elite archive's)
        }
        let Some(ls) = bxp_engine::layout::library_pick(&lib, v, last) else { continue };
        match bxp_engine::layout::library_start(gd, start, tiles, ls, launch) {
            Some((l, ln, what)) if bxp_engine::geometry::is_valid(gd, &l, tiles) => {
                say(format!("seed {} (zoned {}) starts from {}", sp["seed"], v, what));
                let o = sp.as_object_mut().unwrap();
                o.insert("start".into(), Value::Array(l.iter().map(|b| json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y,
                    "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": b.planned})).collect()));
                o.insert("launch".into(), launch_json(&Some(ln)));
                o.insert("origin".into(), json!(what));
                o.insert("library".into(), json!(true));
            }
            _ => say(format!("seed {} (zoned {}): the shared library's layout does not fit this town; its zoned start instead", sp["seed"], v)),
        }
    }
}

/// `bxp rescore --request FILE`: layouts scored the two ways (layout.py's one-run final pick and its 64-run check). The
/// request is `bxp anneal`'s ({save, opts, values, launch, save_launch, base, tiles}) plus "items": [{"layout": [building],
/// "launch"}], "aim_err_deg": [degree] and "jobs". Prints {"rows": [{"one_run": the one-run score (opts deterministic) at the
/// launch, "aim": [the one-run score at the launch turned by each aim_err_deg], "check":
/// the several-run score on the request's check_runs harvests over the aim spread (null: none asked)}]}.
pub(crate) fn cmd_rescore(args: &[String]) -> i32 {
    let gd = game_data();
    let rq = read_json(opt(args, "--request").expect("--request FILE"));
    let town = Arc::new(Town::from_value(read_json(rq["save"].as_str().unwrap())).unwrap());
    let base = blds_of(&rq["base"]);
    let tiles: Tiles = rq["tiles"].as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
    let errs: Vec<f64> = rq["aim_err_deg"].as_array().map(|a| a.iter().filter_map(|x| x.as_f64()).collect()).unwrap_or_default();
    let ctx = |launch: &Launch, set: &[(&str, Value)]| -> ScoreCtx {
        let mut o = rq["opts"].as_object().cloned().unwrap_or_default();
        for (k, v) in set {
            o.insert((*k).into(), v.clone());
        }
        ctx_of(&gd, &town, &rq, &Value::Object(o), launch)
    };
    let value = |c: &ScoreCtx, l: &[Bld], launch: &Launch| bxp_engine::score::total_score(c, l, &tiles, &base, launch).0;
    let check_runs = rq["check_runs"].as_u64().unwrap_or(0); // 0: no check (the caller has its own)
    let items = rq["items"].as_array().cloned().unwrap_or_default();
    let jobs = (rq["jobs"].as_u64().unwrap_or(1) as usize).clamp(1, items.len().max(1));
    let pool = rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap();
    let rows: Vec<Value> = pool.install(|| {
        items
            .par_iter()
            .with_max_len(1)
            .map(|it| {
                let l = blds_of(&it["layout"]);
                let launch = launch_of(&it["launch"]);
                let t0 = launch.aim[1].atan2(launch.aim[0]);
                let one = ctx(&launch, &[("deterministic", json!(true))]);
                let aim: Vec<f64> = errs
                    .iter()
                    .map(|e| {
                        let t = t0 + e.to_radians();
                        value(&one, &l, &Launch { aim: [t.cos(), t.sin()], ..launch.clone() })
                    })
                    .collect();
                let check = (check_runs > 0).then(|| {
                    let set = [("deterministic", json!(false)), ("check_runs", json!(check_runs)), ("reuse", json!(false))];
                    value(&ctx(&launch, &set), &l, &launch)
                });
                let hc = (check_runs > 0).then(|| {
                    let c = ctx(&launch, &[("deterministic", json!(false))]);
                    bxp_engine::sim::harvest_check(&c, &l, &tiles, &launch, false, check_runs as usize, bxp_engine::sim::CHECK_SEED, None).to_json()
                });
                let metrics = (check_runs > 0).then(|| {
                    let set = [("deterministic", json!(false)), ("check_runs", json!(check_runs)), ("reuse", json!(false))];
                    let r1 = bxp_engine::score::total_score(&ctx(&launch, &set), &l, &tiles, &base, &launch).1;
                    Value::Object(r1.metrics.iter().map(|(k, v)| (k.clone(), v.clone())).collect())
                });
                // the one exact run itself: its score, bounces per building (Gold Mines' paying hits) and income metrics
                let (one_run, r_one, _) = bxp_engine::score::total_score(&one, &l, &tiles, &base, &launch);
                let one_detail = json!({
                    "bounces": r_one.harvest.as_ref().map(|h| h.bounces.clone()),
                    "bp_by": r_one.harvest.as_ref().map(|h| h.bp_by.clone()),
                    "bp_own": r_one.harvest.as_ref().map(|h| h.bp_own().to_vec()),
                    "gold": r_one.harvest.as_ref().map(|h| h.gold),
                    "collected": r_one.harvest.as_ref().map(|h| h.collected.clone()),
                    "metrics": Value::Object(r_one.metrics.iter().map(|(k, v)| (k.clone(), v.clone())).collect()),
                });
                let mut runs: Vec<Value> = Vec::new();
                let stock: Vec<f64> = (0..rq["stock_draws"].as_u64().unwrap_or(0) as u32)
                    .map(|k| {
                        one.draw.set(1_000_000 + k);
                        let (v, r1, _) = bxp_engine::score::total_score(&one, &l, &tiles, &base, &launch);
                        one.draw.set(0);
                        if let Some(h) = &r1.harvest {
                            runs.push(json!({"bounces": h.bounces, "gold": h.gold, "collected": h.collected, "bp": h.bp}));
                        }
                        v
                    })
                    .collect();
                // the next harvests (request "next_harvests": n; one-run scoring with a launch stock only): each one exact run at
                // the stock the one before leaves, projected 600 world s on (the harvest refresh), the town's idle tick included;
                // the final pick breaks a near tie on them (Director, 4 Dec: the pick that stays best, not a 0.1 % winner)
                let nh = rq["next_harvests"].as_u64().unwrap_or(0) as usize;
                let next: Vec<f64> = match (nh > 0 && one.det() && one.launch_stock.is_some(), r_one.harvest.clone()) {
                    (true, Some(h0)) => {
                        let mut c = ctx(&launch, &[("deterministic", json!(true))]);
                        bxp_engine::sim::next_harvests(&mut c, &l, &tiles, &base, &launch, &h0, nh)
                    }
                    _ => Vec::new(),
                };
                // whether the game disables this launch (a red aim preview: rules::FirstBounce on the engine's own
                // colliders, the Wishing Well's hexagon included; layout.py's pick asks here, its Python ray has squares only)
                let red = !bxp_engine::rules::FirstBounce::new(&one, &l, &tiles, None).ok(&gd, &l, &launch);
                json!({"one_run": one_run, "one": one_detail, "red": red, "next": next, "stock": stock, "stock_runs": runs, "aim": aim, "check": check, "harvest_check": hc, "metrics": metrics})
            })
            .collect()
    });
    println!("{}", json!({"rows": rows}));
    0
}

fn panic_text(e: &(dyn std::any::Any + Send)) -> String {
    e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_else(|| "panic".into())
}

/// The request's `restaff`: the layout `start` stays; who works the Gold Mines and the worker order are climbed
/// (staffing::restaff, the same function the website's search runs at its end) on the search's own score, inside
/// `seconds`, the candidates of a round scored on `jobs` threads. The result: {"launch", "check" (that score), "from",
/// "rounds", "evals", "seconds"}.
fn run_restaff(gd: &Arc<GameData>, town: &Arc<Town>, rq: &Value) -> Value {
    use bxp_engine::sim::full_launch;
    let t0 = bxp_engine::search::now_ms();
    let seconds = rq["seconds"].as_f64().filter(|s| *s > 0.0).unwrap_or(bxp_engine::staffing::RESTAFF_SECONDS);
    let launch = full_launch(town, &launch_of(&rq["launch"]));
    let start = blds_of(&rq["start"]);
    let base = blds_of(&rq["base"]);
    let tiles: Tiles = rq["tiles"].as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
    let jobs = (rq["jobs"].as_u64().unwrap_or(1) as usize).max(1);
    let pool = rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap();
    // the scores of the candidates in order; NaN for one the deadline left out
    let mut eval = |cands: &[Launch]| -> Vec<f64> {
        let n = cands.len().div_ceil(jobs).max(1);
        pool.install(|| {
            cands
                .par_chunks(n)
                .flat_map_iter(|ch| {
                    let ctx = ctx_of(gd, town, rq, &rq["opts"], &launch);
                    ch.iter()
                        .map(|ln| {
                            if (bxp_engine::search::now_ms() - t0) / 1000.0 > seconds {
                                return f64::NAN;
                            }
                            bxp_engine::score::total_score(&ctx, &start, &tiles, &base, ln).0
                        })
                        .collect::<Vec<_>>()
                })
                .collect()
        })
    };
    let ctx = ctx_of(gd, town, rq, &rq["opts"], &launch);
    let staffing = rq["opts"]["staffing"].as_bool().unwrap_or(false);
    let r = bxp_engine::staffing::restaff(&ctx, &start, &launch, staffing, t0, seconds, &mut eval);
    json!({"launch": launch_json(&Some(r.launch)), "check": r.check, "from": r.from, "rounds": r.rounds, "evals": r.evals, "seconds": r.seconds})
}

/// The request's `tidy` (tidy.rs, the same code layout::search runs after its pick): from `start` at `launch` (kept: no
/// launch moves), the tidy searches of `tidy_seeds` (default tidy::SEED0..+SEEDS), `iters` moves each (default
/// tidy::ITERS), `jobs` at a time. The result: {"stranded" (the start's report), "results": [{seed, layout ([[x, y, rot]]
/// in the start's order), score, moved}] of the searches that changed the layout, best score first}.
fn run_tidy(gd: &Arc<GameData>, town: &Arc<Town>, rq: &Value) -> Value {
    use bxp_engine::sim::full_launch;
    use bxp_engine::tidy;
    let launch = full_launch(town, &launch_of(&rq["launch"]));
    let start = blds_of(&rq["start"]);
    let base = blds_of(&rq["base"]);
    let tiles: Tiles = rq["tiles"].as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
    let iters = rq["iters"].as_u64().filter(|x| *x > 0).unwrap_or(tidy::ITERS);
    let seeds: Vec<u32> = match rq.get("tidy_seeds").and_then(|v| v.as_array()) {
        Some(a) => a.iter().map(|x| x.as_u64().unwrap() as u32).collect(),
        None => (0..tidy::SEEDS).map(|i| tidy::SEED0 + i).collect(),
    };
    let jobs = (rq["jobs"].as_u64().unwrap_or(1) as usize).clamp(1, seeds.len().max(1));
    let screen_z = rq["opts"].get("screen_z").and_then(|x| x.as_f64());
    let pool = rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap();
    // one search per task, each on its own scoring context: the same result on 1 thread or many
    let mut runs: Vec<tidy::TidyRun> = pool.install(|| {
        seeds
            .par_iter()
            .with_max_len(1)
            .flat_map_iter(|&sd| {
                let ctx = ctx_of(gd, town, rq, &rq["opts"], &launch);
                tidy::run(gd, &ctx, &start, &tiles, &base, lay::screen_of(&ctx, screen_z), iters, &[sd], None, None, None).1
            })
            .collect()
    });
    runs.sort_by(|a, b| b.score.partial_cmp(&a.score).unwrap_or(std::cmp::Ordering::Equal).then(a.seed.cmp(&b.seed)));
    let ctx = ctx_of(gd, town, rq, &rq["opts"], &launch);
    let st = tidy::stranded(&ctx, &start, &tiles, &launch);
    let ran = !seeds.is_empty();
    json!({"stranded": tidy::text(gd, &start, &st),
           "movable": tidy::movable(gd, &start, &st),
           "faults": tidy::faults_json(gd, &start, &st, if ran { "before the tidy pass" } else { "the tidy pass did not run" }),
           "results": runs.iter().map(|r| {
               let s2 = tidy::stranded(&ctx, &r.layout, &tiles, &launch);
               json!({"seed": r.seed, "layout": pos_json(&r.layout), "score": r.score, "moved": r.moved,
                      "stranded": tidy::text(gd, &r.layout, &s2),
                      "faults": tidy::faults_json(gd, &r.layout, &s2, "after this tidy search")})
           }).collect::<Vec<_>>()})
}

/// `bxp anneal --request FILE [--out FILE]` (see the module comment).
pub(crate) fn cmd_anneal(args: &[String]) -> i32 {
    let gd = game_data();
    let rq = read_json(opt(args, "--request").expect("--request FILE"));
    let town = Arc::new(Town::from_value(read_json(rq["save"].as_str().unwrap())).unwrap());
    if rq["tidy"].as_bool().unwrap_or(false) {
        println!("{}", json!({"ev": "tidy", "result": run_tidy(&gd, &town, &rq)}));
        return 0;
    }
    if rq["restaff"].as_bool().unwrap_or(false) {
        println!("{}", json!({"ev": "restaff", "result": run_restaff(&gd, &town, &rq)}));
        return 0;
    }
    let Some(mut specs) = rq.get("seeds").and_then(|s| s.as_array()).cloned() else {
        // protocol 1: one search, text progress, the result to --out (or stdout)
        let (out, done) = run_seed(&gd, &town, &rq, &json!({"seed": rq["seed"]}), &Prog::Text);
        println!("{done}");
        match opt(args, "--out") {
            Some(p) => std::fs::write(p, out.to_string()).unwrap(),
            None => println!("{}", out),
        }
        return 0;
    };
    let jobs = (rq["jobs"].as_u64().unwrap_or(1) as usize).clamp(1, specs.len().max(1));
    if rq["strategy_seeds"].as_bool().unwrap_or(false) {
        strategy_specs(&gd, &town, &rq, &mut specs);
    } else {
        named_specs(&gd, &town, &rq, &mut specs);
    }
    let progress_s = rq["progress_s"].as_f64().unwrap_or(10.0);
    let stdout = Mutex::new(std::io::stdout());
    let emit = |v: Value| {
        let mut o = stdout.lock().unwrap();
        let _ = writeln!(o, "{v}");
        let _ = o.flush();
    };
    let t0 = Instant::now();
    let pool = rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap();
    let results: Vec<Option<Value>> = pool.install(|| {
        specs
            .par_iter()
            .with_max_len(1) // one seed per task: seeds start in request order as threads free up
            .map(|spec| {
                let seed = spec["seed"].as_i64().unwrap_or(1);
                emit(json!({"ev": "start", "seed": seed, "thread": rayon::current_thread_index()}));
                let prog = Prog::Json(&emit, progress_s);
                match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| run_seed(&gd, &town, &rq, spec, &prog))) {
                    Ok((out, done)) => {
                        emit(json!({"ev": "done", "seed": seed, "text": done}));
                        emit(json!({"ev": "result", "seed": seed, "result": out}));
                        Some(out)
                    }
                    Err(e) => {
                        emit(json!({"ev": "error", "seed": seed, "error": panic_text(&*e)}));
                        None
                    }
                }
            })
            .collect()
    });
    let iters: u64 = results.iter().flatten().map(|r| r["iters"].as_u64().unwrap_or(0)).sum();
    emit(json!({"ev": "end", "seeds": specs.len(), "jobs": jobs, "seconds": t0.elapsed().as_secs_f64(), "iters": iters}));
    if let Some(p) = opt(args, "--out") {
        std::fs::write(p, json!({"results": results}).to_string()).unwrap();
    }
    if results.iter().all(|r| r.is_some()) {
        0
    } else {
        1
    }
}
