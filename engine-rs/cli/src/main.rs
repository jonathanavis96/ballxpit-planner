//! `bxp`: the command line of the Rust engine, a twin of web/engine/cli.ts (same commands, same files, same text and
//! JSON), so tools/parity_check.py can run it as a third implementation. Run from the repo root.
//!
//!   decode [SAVE] [--out FILE] | write --save IN --plan PLAN --out OUT [--launch] | check --save IN --plan PLAN [--launch]
//!   upgrades [--save data/save.json] [--json | --classify] | roles | geom --fixture FILE [--out FILE]
//!   report [--json] | score [--layout PLAN] [--json] | score --fixture FILE [--out FILE]
//!   fastcheck [--moves 3000] [--seed 7] | reuse --fixture FILE [--out FILE]
//!   anneal --request FILE [--out FILE]   every seed's search for tools/layout.py --engine rust (anneal.rs)
//!   preview --save FILE                 the aim preview of launches read from stdin (the helper; preview_cmd.rs)
//!   caps                                 what `bxp anneal` scores (protocol, ported rules; layout.py asks first)
//!   search [--iters N | --seconds S] [--seed 1] [--jobs N] [--json] [--out FILE] [--strategy-seeds]
//!   trace --request FILE [--out FILE]   simulated harvests with their event log (tools/trace_check.py; trace.rs)
//!   harvest --fixture FILE [--out FILE] | aim [--layout PLAN] [--json] | launch-only [--json] | paths [--json]
//!   pocketscan --x0 T --x1 T [--xstep 0.02] [--d0 20 --d1 160 --dstep 0.1] [--secs 8] [--crew 1] [--layout PLAN]
//!                                       every launch's time to top speed (notes/wedge-pocket.md)
//!   bench [--harvests N] [--iters N] [--jobs N]       harvests/s and trial moves/s, one thread and all threads
//!   intro-search --save TOWN --start PLAN [--seconds S] [--seed N] [--out FILE] [--eval]   the start page's AFTER
//!                                       scene: every resource tile emptied and every site finished (intro_cmd.rs)
//! Scoring options as layout.py / cli.ts (--lookahead, --harvests-per-hour, --goal, --goal-weight, --site-min-bp,
//! --no-screen, --no-reuse, --screen-z, --px-per-tile, --value, --scaffold, --plan, --no-reserve,
//! --extra-chunk, --start-from, --harvest-model, --harvest-runs, --wheat-touch, --aim, --aim-deg, --aim-x-tiles,
//! --aim-dist, --staff, --launch-x, --launch-aim, --order, --staff-id, --fps, --frame-jitter, --frame-double, --frame-triple).

mod app_cmds;
mod collect;
mod intro_cmd;
use bxp_engine::decode::{default_launch, launch_of, read_save};
use bxp_engine::economy::{res_name, Goal, HarvestModel, RES};
use bxp_engine::gamedata::GameData;
use bxp_engine::geometry::{
    cells_of, exposed, first_hit, occupancy, place_free, playfield, tkey, tx, Bld, Hit, Tiles,
};
use bxp_engine::harvest::{self as hs, AimMode, Dist};
use bxp_engine::layout::{self as lay, ScoreOpts, SearchOpts};
use bxp_engine::odin::parse_odin;
use bxp_engine::py::{js_num, lpad, py_fmt_f, py_fmt_g, py_float_str, py_round_to, rpad};
use bxp_engine::score::{build_start, make_ctx, total_score, values, CtxOpts, ScoreCtx, StartOpts};
use bxp_engine::sim::{assign_staff, sim_mode};
use bxp_engine::town::{js_str, Launch, Layout, Plan, Town};
use bxp_engine::writer::{build_save, load_launch, load_plan, WriteError};
use indexmap::IndexMap;
use serde_json::{json, Map, Value};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Instant;

mod anneal;
mod enclosed_cmd;
mod reach_cmd;
mod forecast;
mod preview_cmd;
mod simserver;
mod trace;
mod wedge_cmd;
mod websearch_cmd;

fn repo() -> PathBuf {
    if let Ok(r) = std::env::var("BXP_REPO") {
        return PathBuf::from(r);
    }
    let mut d = std::env::current_dir().unwrap();
    loop {
        if d.join("web/app/src/data/gamedata.json").exists() {
            return d;
        }
        if !d.pop() {
            return std::env::current_dir().unwrap();
        }
    }
}

fn game_data() -> Arc<GameData> {
    let p = repo().join("web/app/src/data/gamedata.json");
    Arc::new(GameData::from_json_str(&std::fs::read_to_string(&p).expect("gamedata.json")).expect("game data"))
}

fn opt<'a>(args: &'a [String], name: &str) -> Option<&'a str> {
    let i = args.iter().position(|a| a == name)?;
    args.get(i + 1).map(|s| s.as_str())
}
fn opt_or<'a>(args: &'a [String], name: &str, d: &'a str) -> &'a str {
    opt(args, name).unwrap_or(d)
}
fn opt_all(args: &[String], name: &str) -> Vec<String> {
    let mut out = Vec::new();
    for i in 0..args.len().saturating_sub(1) {
        if args[i] == name {
            out.push(args[i + 1].clone());
        }
    }
    out
}
fn has(args: &[String], f: &str) -> bool {
    args.iter().any(|a| a == f)
}
const FLAGS: [&str; 9] = ["--clear", "--json", "--classify", "--bench", "--no-reserve", "--build-all", "--no-screen", "--no-reuse", "--strategy-seeds"];
pub(crate) fn positional(args: &[String]) -> Vec<String> {
    let mut out = Vec::new();
    let mut i = 0;
    while i < args.len() {
        if args[i].starts_with("--") {
            if !FLAGS.contains(&args[i].as_str()) {
                i += 1;
            }
            i += 1;
            continue;
        }
        out.push(args[i].clone());
        i += 1;
    }
    out
}

fn read_json(p: &str) -> Value {
    serde_json::from_str(&std::fs::read_to_string(p).unwrap_or_else(|e| panic!("{}: {}", p, e))).unwrap_or_else(|e| panic!("{}: {}", p, e))
}

fn pf(s: &str) -> f64 {
    s.trim().parse::<f64>().unwrap_or(f64::NAN)
}
fn pi(s: &str) -> i64 {
    let t = s.trim();
    let end = t.char_indices().find(|(i, c)| !(c.is_ascii_digit() || (*i == 0 && (*c == '-' || *c == '+')))).map(|(i, _)| i).unwrap_or(t.len());
    t[..end].parse::<i64>().unwrap_or(0)
}

/// layout.launch_params(): the save's last_harvest, else the raw save's LastHarvestX/Aim, else the 2026-12-02 one.
fn launch_for(town: &Town) -> Launch {
    if let Some(l) = &town.last_harvest {
        return l.clone();
    }
    let raw = repo().join("data/raw/save/meta1.yankai");
    if let Ok(b) = std::fs::read(&raw) {
        if let Ok(t) = parse_odin(&b, false) {
            if let Some(l) = launch_of(&t) {
                return l;
            }
        }
    }
    default_launch()
}

fn score_opts(args: &[String], town: &Town) -> ScoreOpts {
    let mut o = ScoreOpts { launch: Some(launch_for(town)), save_launch: Some(launch_for(town)), ..Default::default() };
    if let Some(v) = opt(args, "--lookahead") {
        o.lookahead_levels = Some(pi(v) as f64);
    }
    if let Some(v) = opt(args, "--harvests-per-hour") {
        o.harvests_per_hour = Some(pf(v));
    }
    // --harvest-cycle SECS: the scripted helper loop's measured cycle; harvests per hour = 3600 / max(600, SECS)
    if let Some(v) = opt(args, "--harvest-cycle").filter(|s| !s.is_empty()) {
        o.harvest_cycle_s = Some(pf(v));
    }
    if let Some(v) = opt(args, "--goal").filter(|s| !s.is_empty()) {
        o.goal = Goal::parse(v);
    }
    if let Some(v) = opt(args, "--goal-weight").filter(|s| !s.is_empty()) {
        o.goal_weight = Some(pf(v));
    }
    if let Some(v) = opt(args, "--site-min-bp") {
        o.site_min_bp = Some(pf(v));
    }
    let vals = opt_all(args, "--value");
    if !vals.is_empty() {
        let mut m = IndexMap::new();
        for v in vals {
            let mut it = v.splitn(2, '=');
            let k = it.next().unwrap().to_string();
            let x = pf(it.next().unwrap_or(""));
            m.insert(k, x);
        }
        o.values = Some(m);
    }
    if let Some(v) = opt(args, "--scaffold").filter(|s| !s.is_empty()) {
        o.scaffold = v.split(',').filter(|x| !x.is_empty()).map(pi).collect();
    }
    if let Some(v) = opt(args, "--plan").filter(|s| !s.is_empty()) {
        o.planned = v.split(',').filter(|x| !x.is_empty()).map(String::from).collect();
    }
    o.no_reserve = has(args, "--no-reserve");
    o.extra_chunks = opt_all(args, "--extra-chunk")
        .iter()
        .map(|c| {
            let p: Vec<i64> = c.split(',').map(pi).collect();
            (p[0], p[1])
        })
        .collect();
    if let Some(sf) = opt(args, "--start-from").filter(|s| !s.is_empty()) {
        o.start_from = Some(Plan::from_value(&read_json(sf)).unwrap());
    }
    if let Some(v) = opt(args, "--harvest-model").filter(|s| !s.is_empty()) {
        o.harvest_model = HarvestModel::parse(v);
    }
    if let Some(v) = opt(args, "--harvest-runs").filter(|s| !s.is_empty()) {
        o.harvest_runs = Some(pi(v) as usize);
    }
    if let Some(v) = opt(args, "--wheat-touch").filter(|s| !s.is_empty()) {
        o.wheat_touch = Some(pf(v));
    }
    if let Some(v) = opt(args, "--fps").filter(|s| !s.is_empty()) {
        o.fps = Some(pf(v));
    }
    if let Some(v) = opt(args, "--frame-jitter").filter(|s| !s.is_empty()) {
        o.frame_jitter = Some(pf(v));
    }
    if let Some(v) = opt(args, "--frame-dt").filter(|s| !s.is_empty()) {
        o.frame_dt = Some(pf(v)).filter(|d| d.is_finite() && *d > 0.0);
    }
    o.pocket_guard = has(args, "--pocket-guard"); // the search's pocket guard (layout.py's CONF opts pocket_guard)
    o.wedge = has(args, "--wedge"); // the wedge prototype (ScoreCtx.wedge, engine/src/wedge.rs)
    o.walk_to_launch = has(args, "--walk-to-launch"); // nothing writes the launch: hand aim within sim::WALK_X
    if let Some(v) = opt(args, "--frame-double").filter(|s| !s.is_empty()) {
        o.frame_double = Some(pf(v));
    }
    if let Some(v) = opt(args, "--frame-triple").filter(|s| !s.is_empty()) {
        o.frame_triple = Some(pf(v));
    }
    if let Some(v) = opt(args, "--aim").filter(|s| !s.is_empty()) {
        o.aim = AimMode::parse(v);
    }
    if let Some(v) = opt(args, "--aim-deg").filter(|s| !s.is_empty()) {
        o.aim_deg = Some(pf(v));
    }
    if let Some(v) = opt(args, "--aim-x-tiles").filter(|s| !s.is_empty()) {
        o.aim_x_tiles = Some(pf(v));
    }
    if let Some(v) = opt(args, "--aim-dist").filter(|s| !s.is_empty()) {
        o.aim_dist = Dist::parse(v);
    }
    if let Some(v) = opt(args, "--staff").filter(|s| !s.is_empty()) {
        for kv in v.split(',').filter(|x| !x.is_empty()) {
            let mut it = kv.splitn(2, '=');
            o.staff_types.insert(it.next().unwrap().into(), it.next().unwrap_or("").into());
        }
    }
    let sid = opt_all(args, "--staff-id");
    if !sid.is_empty() {
        o.staff = Some(
            sid.iter()
                .map(|kv| {
                    let mut it = kv.splitn(2, '=');
                    (pi(it.next().unwrap()), it.next().unwrap_or("").to_string())
                })
                .collect(),
        );
    }
    for k in bxp_engine::economy::RuleOpts::KEYS {
        // --dead-penalty, --fort-site-penalty, --market, ... (economy.DEFAULT_OPTS keys, dashes for underscores)
        if let Some(v) = opt(args, &format!("--{}", k.replace('_', "-"))).filter(|s| !s.is_empty()) {
            o.rules.set(k, v);
        }
    }
    o.no_screen = has(args, "--no-screen");
    o.no_reuse = has(args, "--no-reuse");
    // the seed list of a run's searches (onesearch::STRATEGY_SEEDS); a single search: the seed source's first start
    o.strategy_seeds = if has(args, "--strategy-seeds") { Some(true) } else if has(args, "--no-strategy-seeds") { Some(false) } else { None };
    if let Some(v) = opt(args, "--strategy-table-ms").filter(|s| !s.is_empty()) {
        o.strategy_table_ms = Some(pf(v));
    }
    if let Some(v) = opt(args, "--screen-z").filter(|s| !s.is_empty()) {
        o.screen_z = Some(pf(v));
    }
    if let Some(v) = opt(args, "--px-per-tile").filter(|s| !s.is_empty()) {
        o.px_per_tile = Some(pf(v));
    }
    let lx = opt(args, "--launch-x").filter(|s| !s.is_empty());
    let la = opt(args, "--launch-aim").filter(|s| !s.is_empty());
    let ord = opt(args, "--order").filter(|s| !s.is_empty());
    if lx.is_some() || la.is_some() || ord.is_some() {
        let mut l = o.launch.clone().unwrap();
        if let Some(x) = lx {
            l.x = pf(x);
        }
        if let Some(a) = la {
            let p: Vec<f64> = a.split(',').map(pf).collect();
            l.aim = [p[0], p[1]];
        }
        if let Some(o2) = ord {
            l.order = Some(o2.split(',').map(String::from).collect());
        }
        o.launch = Some(l);
    }
    o
}

fn load_town(args: &[String]) -> (Arc<Town>, String) {
    let path = opt(args, "--save").map(String::from).unwrap_or_else(|| repo().join("data/save.json").to_string_lossy().into());
    (Arc::new(Town::from_value(read_json(&path)).unwrap()), path)
}

fn out_or_print(args: &[String], txt: &str) {
    match opt(args, "--out") {
        Some(o) => std::fs::write(o, txt).unwrap(),
        None => println!("{}", txt),
    }
}

// ------------------------------------------------------------------ save files

fn cmd_decode(args: &[String]) -> i32 {
    let gd = game_data();
    let save = positional(args).first().cloned().unwrap_or_else(|| "data/raw/save/meta1.yankai".into());
    let bytes = std::fs::read(&save).unwrap();
    let name = Path::new(&save).file_name().unwrap().to_string_lossy().to_string();
    let town = read_save(&bytes, &gd, &name).unwrap_or_else(|e| panic!("{}", e));
    let txt = serde_json::to_string_pretty(&town).unwrap();
    if let Some(out) = opt(args, "--out") {
        std::fs::write(out, &txt).unwrap();
        let n = town["cell_overlaps"].as_object().map(|o| o.len()).unwrap_or(0);
        println!(
            "wrote {}: {} buildings, {} chars, {} blueprints, {} overlapping cells",
            out,
            town["buildings"].as_array().unwrap().len(),
            town["chars"].as_array().unwrap().len(),
            town["blueprints"].as_array().unwrap().len(),
            n
        );
    } else {
        println!("{}", txt);
    }
    0
}

fn tup(p: &[i64; 3]) -> String {
    format!("({}, {}, {})", p[0], p[1], p[2])
}

fn cmd_write(args: &[String], write: bool) -> i32 {
    let gd = game_data();
    let (save, plan, out) = (opt(args, "--save"), opt(args, "--plan"), opt(args, "--out"));
    if save.is_none() || plan.is_none() || (write && out.is_none()) {
        eprintln!("usage: {}", if write { "write --save IN --plan PLAN --out OUT [--launch]" } else { "check --save IN --plan PLAN [--launch]" });
        return 2;
    }
    let data = std::fs::read(save.unwrap()).unwrap();
    let plan_obj = read_json(plan.unwrap());
    let want_launch = args.iter().any(|a| a == "--launch");
    let r = load_plan(&plan_obj).and_then(|p| {
        let launch = if want_launch { Some(load_launch(&plan_obj)?) } else { None };
        build_save(&gd, &data, &p.target, &p.types, launch.as_ref())
    });
    let r = match r {
        Ok(r) => r,
        Err(WriteError::Refused(m)) => {
            eprintln!("REFUSED: {}", m);
            return 2;
        }
        Err(WriteError::Other(m)) => {
            eprintln!("{}", m);
            return 1;
        }
    };
    for m in &r.moved {
        println!("  {} {} {} -> {}", lpad(&m.id.to_string(), 3), rpad(&m.ty, 22), tup(&m.from), tup(&m.to));
    }
    if let Some((a, b)) = &r.launch {
        println!(
            "  launch: x {} -> {} world, angle {} -> {} degrees, aim ({}, {}) -> ({}, {})",
            py_fmt_f(a.x_world, 4),
            py_fmt_f(b.x_world, 4),
            py_fmt_f(a.angle_deg, 3),
            py_fmt_f(b.angle_deg, 3),
            py_fmt_f(a.aim[0], 6),
            py_fmt_f(a.aim[1], 6),
            py_fmt_f(b.aim[0], 6),
            py_fmt_f(b.aim[1], 6)
        );
    }
    println!(
        "{} of {} buildings move; verified (only X/Y/Rotation{}{} change)",
        r.moved.len(),
        r.n_buildings,
        if r.moved.is_empty() { "" } else { " + ShouldRecalculateLaunchers" },
        if r.launch.is_some() { " + LastHarvestX/LastHarvestAim" } else { "" }
    );
    if write {
        let out = out.unwrap();
        let same = std::fs::canonicalize(save.unwrap()).ok() == std::fs::canonicalize(out).ok()
            || Path::new(out) == Path::new(save.unwrap());
        if same {
            eprintln!("REFUSED: --out must differ from --save");
            return 2;
        }
        std::fs::write(out, &r.bytes).unwrap();
        println!("wrote {} sha1 {}", out, sha1_smol::Sha1::from(&r.bytes).digest());
    }
    0
}

fn cmd_upgrades(args: &[String]) -> i32 {
    let gd = game_data();
    let town = Town::from_value(read_json(opt_or(args, "--save", "data/save.json"))).unwrap();
    if has(args, "--classify") {
        println!("{}", bxp_engine::upgrades::classify_json(&bxp_engine::upgrades::classify(&town, &gd)));
    } else if has(args, "--json") {
        println!("{}", serde_json::to_string_pretty(&bxp_engine::upgrades::upgrades(&gd, &town)).unwrap());
    } else {
        print!("{}", bxp_engine::upgrades::upgrades_text(&town, &gd));
    }
    0
}

fn cmd_roles() -> i32 {
    let gd = game_data();
    let mut out = Map::new();
    for (t, d) in &gd.buildings {
        out.insert(
            t.clone(),
            json!({
                "roles": d.roles.to_json(),
                "fp": (0..4).map(|r| { let f = &d.fp[r]; json!({"cells": f.cells.iter().map(|c| json!([c.0, c.1])).collect::<Vec<_>>(), "w": f.w, "h": f.h}) }).collect::<Vec<_>>(),
                "distinct": d.distinct,
            }),
        );
    }
    println!("{}", Value::Object(out));
    0
}

fn tiles_of(list: &Value) -> Tiles {
    list.as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect()
}

fn bld_of(b: &Value, pos: Option<&Value>) -> Bld {
    let p = pos.or_else(|| b.get("pos"));
    let g = |k: &str| b.get(k).and_then(|v| v.as_i64()).unwrap_or(0);
    let (x, y, r) = match p {
        Some(p) => (p[0].as_i64().unwrap(), p[1].as_i64().unwrap(), p[2].as_i64().unwrap()),
        None => (g("x"), g("y"), g("rot")),
    };
    Bld {
        id: b["id"].as_i64().unwrap(),
        ty: js_str(&b["type"]),
        x,
        y,
        rot: r,
        lvl: b.get("lvl").and_then(|v| v.as_i64()).unwrap_or(0),
        state: b.get("state").map(js_str).unwrap_or_else(|| "kNormal".into()),
        planned: b.get("planned").and_then(|v| v.as_bool()).unwrap_or(false),
    }
}

fn launch_json(v: &Value) -> Launch {
    Launch { x: v["x"].as_f64().unwrap(), aim: [v["aim"][0].as_f64().unwrap(), v["aim"][1].as_f64().unwrap()], order: None, staff: None }
}

fn cmd_geom(args: &[String]) -> i32 {
    let gd = game_data();
    let fx = read_json(opt(args, "--fixture").unwrap());
    let launch = launch_json(&fx["launch"]);
    let mut res = Vec::new();
    for cfg in fx["configs"].as_array().unwrap() {
        let tiles = tiles_of(&cfg["tiles"]);
        let mut rows = Vec::new();
        for layv in cfg["layouts"].as_array().unwrap() {
            let l: Vec<Bld> = cfg["buildings"].as_array().unwrap().iter().enumerate().map(|(i, b)| bld_of(b, Some(&layv["pos"][i]))).collect();
            let n = l.len();
            let mut bits = String::new();
            for i in 0..n {
                if gd.def(&l[i].ty).range.is_none() {
                    continue;
                }
                for j in 0..n {
                    bits.push(if i != j && bxp_engine::geometry::in_range(&gd, &l[i], &l[j]) { '1' } else { '0' });
                }
            }
            let mut stages = Vec::new();
            for build_all in [false, true] {
                let occ = occupancy(&gd, &l, build_all);
                let fh = first_hit(&gd, &l, &occ, &tiles, launch.x, launch.aim);
                let (field, entry) = playfield(&gd, &l, &occ, &tiles);
                let mut cols: Vec<i64> = entry.iter().map(|&k| tx(k)).collect();
                cols.sort();
                let mut lane = Vec::new();
                for &c in &cols {
                    for f in [-0.3, 0.0, 0.3] {
                        let x = py_round_to((c as f64 + f) * 1.125, 3);
                        let h = first_hit(&gd, &l, &occ, &tiles, x, launch.aim).hit;
                        lane.push(format!(
                            "{}:{}",
                            js_num(x),
                            match h {
                                Hit::None => "None".to_string(),
                                Hit::Edge => "edge".to_string(),
                                Hit::B(i) => l[i].id.to_string(),
                            }
                        ));
                    }
                }
                stages.push(json!({
                    "first_hit": match fh.hit { Hit::None => Value::Null, Hit::Edge => json!("edge"), Hit::B(i) => json!(l[i].id) },
                    "path": fh.path.iter().map(|p| json!([p.0, p.1])).collect::<Vec<_>>(),
                    "field": field.len(), "entry_cols": cols,
                    "exposed": l.iter().map(|b| exposed(&gd, b, &field)).collect::<Vec<_>>(),
                    "lane": lane,
                }));
            }
            let cells: usize = l.iter().map(|b| cells_of(&gd, b).len()).sum();
            rows.push(json!({"in_range": bits, "stages": stages, "cells": cells}));
        }
        res.push(json!({"name": cfg["name"], "layouts": rows}));
    }
    out_or_print(args, &Value::Array(res).to_string());
    0
}

// ------------------------------------------------------------------ economy and layout scoring

fn ff(x: f64, nd: usize, w: usize) -> String {
    lpad(&py_fmt_f(x, nd), w)
}

fn py_str(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        other => js_str(other),
    }
}

fn cmd_report(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, path) = load_town(args);
    let o = score_opts(args, &town);
    let ctx = lay::ctx_for(gd.clone(), town.clone(), &o);
    let st = build_start(&ctx, &StartOpts { no_reserve: true, ..Default::default() }).unwrap();
    let l = st.base;
    let tiles = st.tiles;
    let launch = ctx.launch.clone();
    let (sc, r1, _) = total_score(&ctx, &l, &tiles, &l, &launch);
    let eco = &r1.economy;
    let vw = values(&ctx);
    let (v, why) = (&vw.0, &vw.1);
    let m = &r1.model;
    let hph = m.opts.harvests_per_hour;
    if has(args, "--json") {
        let out = json!({"score": sc, "metrics": Value::Object(r1.metrics.iter().map(|(k, v)| (k.clone(), v.clone())).collect()),
                         "values": v, "economy": eco.to_json()});
        println!("{}", serde_json::to_string_pretty(&out).unwrap());
        return 0;
    }
    let nm: Vec<String> = l.iter().map(|b| format!("{}#{}", gd.def(&b.ty).name.clone().unwrap_or_default(), b.id)).collect();
    let abs = std::fs::canonicalize(&path).unwrap_or(PathBuf::from(&path));
    let root = std::fs::canonicalize(repo()).unwrap();
    let rel = abs.strip_prefix(&root).map(|p| p.to_string_lossy().to_string()).unwrap_or(path.clone());
    let mut out: Vec<String> = vec![
        format!(
            "Town economy from {} (day {}); lookahead {} levels, {} harvests per hour",
            rel,
            py_str(&town.cur_day),
            js_num(m.opts.lookahead_levels),
            py_float_str(hph)
        ),
        String::new(),
    ];
    out.push("Resources per hour, by source (steady state; a tile gives at most what it regrows)".into());
    let mut ps: Vec<(usize, f64)> = eco.per_src.as_ref().unwrap().iter().map(|(k, v)| (*k, *v)).collect();
    ps.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
    for (k, y) in ps {
        let i = m.src[k].0;
        let (res, s, secs, w) = m.b[i].harv.unwrap();
        out.push(format!(
            "  {} {} {}/h   takes up to {} per tile every {} min{}",
            rpad(&nm[i], 26),
            ff(y, 1, 7),
            res_name(RES[res as usize]),
            js_num(s),
            py_fmt_g(secs.unwrap_or(f64::NAN) / 60.0, 6),
            if w != 1.0 { format!(" (weight {})", py_fmt_g(w, 6)) } else { String::new() }
        ));
    }
    for (ri, r) in RES.iter().enumerate() {
        if eco.hourly[ri] != 0.0 || eco.burst[ri] != 0.0 {
            out.push(format!(
                "  {} {}/h idle + {} per harvest = {}/h",
                rpad(&format!("total {}", res_name(r)), 26),
                ff(eco.hourly[ri], 1, 7),
                py_fmt_f(eco.burst[ri], 1),
                py_fmt_f(eco.hourly[ri] + eco.burst[ri] * hph, 1)
            ));
        }
    }
    out.push(String::new());
    out.push("Resource tiles (regrowth ceiling, draw of the harvesters reaching it, yield, stock a harvest finds)".into());
    for p in eco.per_tile.as_ref().unwrap() {
        out.push(format!(
            "  {} lvl {} {} regrows {}/h{}, draw {}/h, yield {}/h, cap {}, {}{}",
            rpad(&nm[p.i], 26),
            l[p.i].lvl + 1,
            rpad(if p.res >= 0 { res_name(RES[p.res as usize]) } else { "undefined" }, 6),
            ff(p.regrow_h, 1, 5),
            if p.boost != 0.0 { format!(" (+{}% booster)", py_fmt_f(p.boost * 100.0, 0)) } else { String::new() },
            ff(p.draw_h, 1, 5),
            ff(p.yield_h, 1, 5),
            p.cap.map(js_num).unwrap_or("None".into()),
            if p.reached { format!("harvest finds {}", py_fmt_f(p.stock, 1)) } else { "workers do not reach it".into() },
            if p.takers.is_empty() { "  [no harvester]" } else { "" }
        ));
    }
    out.push(String::new());
    out.push(format!(
        "XP aura: {} XP/h; Mansion gold {}/h; build points on exposed scaffolds {}/h; stat points {}",
        py_fmt_f(eco.xp_h, 1),
        py_fmt_f(eco.gold_h, 1),
        py_fmt_f(eco.bp_h, 1),
        py_fmt_g(eco.stat, 6)
    ));
    out.push(String::new());
    out.push("House abilities (tier 1 at shown level 4, tier 2 at 7, tier 3 at 9)".into());
    let mut seen = std::collections::HashSet::new();
    for (i, b) in l.iter().enumerate() {
        let info = match &m.b[i].house {
            Some(h) => h,
            None => continue,
        };
        if !seen.insert(b.ty.clone()) {
            continue;
        }
        let ab: String = gd.def(&b.ty).upgrade_desc.clone().unwrap_or_default().replace('\n', " ").chars().take(70).collect();
        let lv = match info.lvl {
            None => "locked".to_string(),
            Some(x) => format!("shown {}", js_num(x + 1.0)),
        };
        let state = if info.tier != 0 {
            format!("ACTIVE tier {}", info.tier)
        } else if info.unlocked {
            format!("inactive ({} level{} to go)", js_num(info.away), if info.away != 1.0 { "s" } else { "" })
        } else {
            "inactive (resident locked)".into()
        };
        out.push(format!(
            "  {} {} {} {} {}",
            rpad(&gd.def(&b.ty).name.clone().unwrap_or_default(), 20),
            rpad(&info.ch, 14),
            rpad(&lv, 9),
            rpad(&state, 28),
            ab
        ));
    }
    out.push(String::new());
    out.push("Values (gold equivalents per unit; resources derived from the save, see derive_values)".into());
    for row in &why.rows {
        out.push(format!(
            "  {} shopping list {}, in hand {}, short {} -> need {}; income {}/h -> {}{}",
            rpad(res_name(&row.res), 6),
            lpad(&js_num(row.need), 6),
            lpad(&js_num(row.have), 5),
            lpad(&js_num(row.short), 5),
            py_fmt_f(row.share, 2),
            ff(row.income_h, 1, 7),
            py_fmt_g(v[&row.res], 3),
            if why.raised.contains(&row.res) {
                " (Market floor)"
            } else if row.res == "kGold" && why.gold_by.is_some() {
                " (buys what is short at the Market)"
            } else {
                ""
            }
        ));
    }
    // economy.py's Market floor (market_sell from the game's code, 3 Dec)
    out.push(match why.market_lvl {
        Some(lv) => format!(
            "  Market: level {}, sells {} gold per unit (floor on their values), buys {} (ceiling: gold is worth what it buys)",
            lv,
            why.market_sell.iter().map(|(r, p)| format!("{} {}", res_name(r), py_fmt_g(*p, 6))).collect::<Vec<_>>().join(", "),
            bxp_engine::economy::MARKET_SELLABLE
                .iter()
                .map(|r| format!("{} {}", res_name(r), bxp_engine::economy::market_buy_price(r, lv)))
                .collect::<Vec<_>>()
                .join(", ")
        ),
        None => "  Market: none (no floor on resource values)".to_string(),
    });
    out.push(format!("  (gold income counts runs: {} gold/h = gold ever / battles x runs per hour)", py_fmt_f(why.run_gold_h, 0)));
    out.push(format!(
        "  xp {}, build point {}, stat point {} per hour (judgement defaults)",
        py_fmt_g(v["xp"], 6),
        py_fmt_g(v["bp"], 6),
        py_fmt_g(v["stat"], 6)
    ));
    out.push(format!("  shopping list: {}", why.items.join("; ")));
    out.push(String::new());
    out.push(format!("Layout value (gold-equivalent per hour, incl. structural terms) {}", py_fmt_f(sc, 1)));
    for k in ["v_production", "v_xp", "v_bp", "v_structure"] {
        out.push(format!("  {} {}", rpad(k, 14), py_fmt_f(r1.metrics[k].as_f64().unwrap_or(f64::NAN), 2)));
    }
    println!("{}", out.join("\n"));
    0
}

struct FixStart {
    base: Vec<Bld>,
    l: Vec<Bld>,
    tiles: Tiles,
}

/// The start layout of a fixture / command-line configuration: build_start (planned first) + late ones (2100+).
fn fixture_start(ctx: &ScoreCtx, so: StartOpts) -> FixStart {
    let st = build_start(ctx, &so).unwrap();
    let mut l = st.start;
    for (k, t) in st.late.iter().enumerate() {
        if let Some(b) = place_free(&ctx.gd, &l, &st.tiles, t, 2100 + k as i64) {
            l.push(b);
        }
    }
    FixStart { base: st.base, l, tiles: st.tiles }
}

fn plan_layout(args: &[String]) -> Option<Layout> {
    let lp = opt(args, "--layout")?;
    let plan = Plan::from_value(&read_json(lp)).unwrap();
    Some(plan.final_.iter().map(|f| (f.id, (f.pos[0], f.pos[1], f.pos[2]))).collect())
}

fn cmd_score(args: &[String]) -> i32 {
    let gd = game_data();
    let fx_path = match opt(args, "--fixture") {
        Some(p) => p,
        None => {
            let (town, _) = load_town(args);
            let o = score_opts(args, &town);
            let ctx = lay::ctx_for(gd.clone(), town.clone(), &o);
            let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
            let launch = ctx.launch.clone();
            if sim_mode(&ctx) && b.l.iter().any(|x| x.planned && x.ty == "kGoldMine") {
                assign_staff(&ctx, &b.l, &b.tiles, &launch, &o.staff_types, &mut |_| {});
            }
            let r = lay::score_blds(&ctx, &b.l, &b.tiles, &b.base, &launch, true);
            if has(args, "--json") {
                println!("{}", serde_json::to_string_pretty(&r).unwrap());
            } else {
                for m in r["metrics"].as_array().unwrap() {
                    let k = m["key"].as_str().unwrap();
                    println!(
                        "  {} {} {}",
                        rpad(k, 18),
                        rpad(&m["value"].to_string(), 30),
                        if r["stage2"].is_null() { String::new() } else { r["stage2"][k].to_string() }
                    );
                }
                println!("  moved buildings    {}", r["moved"].as_array().unwrap().len());
                println!("  score              {}", py_fmt_f(r["total"].as_f64().unwrap_or(f64::NAN), 1));
                if let Some(s) = r.get("scores") {
                    println!(
                        "  scores             human {}, scripted {} ({} aim searched)",
                        py_fmt_f(s["human"].as_f64().unwrap(), 1),
                        py_fmt_f(s["scripted"].as_f64().unwrap(), 1),
                        r["aimMode"].as_str().unwrap()
                    );
                }
            }
            return 0;
        }
    };
    let fx = read_json(fx_path);
    let town = Arc::new(Town::from_value(read_json(&repo().join(fx["save"].as_str().unwrap()).to_string_lossy())).unwrap());
    let launch = launch_json(&fx["launch"]);
    let configs = fx["configs"].as_array().unwrap().clone();
    let run_cfg = |cfg: &Value| -> Value {
        let c = &cfg["opts"];
        let staff = c.get("staff").and_then(|s| s.as_object()).map(|m| {
            m.iter().map(|(k, v)| (k.parse::<i64>().unwrap(), v.as_str().unwrap().to_string())).collect::<std::collections::BTreeMap<_, _>>()
        });
        let ctx = make_ctx(
            gd.clone(),
            town.clone(),
            &CtxOpts {
                launch: Some(launch.clone()),
                lookahead_levels: c["lookahead"].as_f64(),
                harvests_per_hour: c["hph"].as_f64(),
                values: c["values"].as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.as_f64().unwrap())).collect()),
                aim: c.get("aim").and_then(|x| x.as_str()).and_then(AimMode::parse),
                wheat_touch: c.get("wheat_touch").and_then(|x| x.as_f64()),
                harvest_model: c.get("harvest_model").and_then(|x| x.as_str()).and_then(HarvestModel::parse),
                harvest_runs: c.get("harvest_runs").and_then(|x| x.as_u64()).map(|x| x as usize),
                goal: c.get("goal").and_then(|x| x.as_str()).and_then(Goal::parse),
                site_min_bp: c.get("site_min_bp").and_then(|x| x.as_f64()),
                rules: bxp_engine::economy::RuleOpts::from_json(c),
                staff: Some(staff.unwrap_or_default()),
                fps: c.get("fps").and_then(|x| x.as_f64()),
                frame_jitter: c.get("frame_jitter").and_then(|x| x.as_f64()),
                frame_double: c.get("frame_double").and_then(|x| x.as_f64()),
                frame_triple: c.get("frame_triple").and_then(|x| x.as_f64()),
                frame_dt: c.get("frame_dt").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v > 0.0),
                ..Default::default()
            },
        );
        let mut ctx = ctx;
        bxp_engine::gatherer::set_opts(&mut ctx, c); // a config's Gatherer's Hut direction and aim mode
        let ctx = ctx;
        let so = StartOpts {
            scaffold: c["scaffold"].as_array().unwrap().iter().map(|x| x.as_i64().unwrap()).collect(),
            extra_chunks: c["extra_chunks"].as_array().unwrap().iter().map(|x| (x[0].as_i64().unwrap(), x[1].as_i64().unwrap())).collect(),
            no_reserve: c["no_reserve"].as_bool().unwrap_or(false),
            planned: c["plan"].as_array().unwrap().iter().map(|x| x.as_str().unwrap().to_string()).collect(),
            start_from: None,
        };
        let fs = fixture_start(&ctx, so);
        let mut l = fs.l;
        let start: Vec<Value> = l
            .iter()
            .map(|b| json!({"id": b.id, "type": b.ty, "lvl": b.lvl, "state": b.state, "planned": b.planned, "pos": [b.x, b.y, b.rot]}))
            .collect();
        let mut rows = Vec::new();
        for layv in cfg["layouts"].as_array().unwrap() {
            for (i, b) in l.iter_mut().enumerate() {
                let p = &layv["pos"][i];
                b.x = p[0].as_i64().unwrap();
                b.y = p[1].as_i64().unwrap();
                b.rot = p[2].as_i64().unwrap();
            }
            let (s, r1, r2) = total_score(&ctx, &l, &fs.tiles, &fs.base, &launch);
            let mut row = Map::new();
            row.insert("score".into(), json!(s));
            row.insert("m1".into(), Value::Object(r1.metrics.iter().map(|(k, v)| (k.clone(), v.clone())).collect()));
            row.insert(
                "m2".into(),
                r2.as_ref().map(|r| Value::Object(r.metrics.iter().map(|(k, v)| (k.clone(), v.clone())).collect())).unwrap_or(Value::Null),
            );
            row.insert("reach".into(), Value::Array(r1.reach.iter().map(|(k, v)| json!([k, v])).collect()));
            if let Some(h) = &r1.harvest {
                row.insert("h1".into(), h.to_json());
            }
            if let Some(h) = r2.as_ref().and_then(|r| r.harvest.as_ref()) {
                row.insert("h2".into(), h.to_json());
            }
            rows.push(Value::Object(row));
        }
        json!({"name": cfg["name"], "start": start, "values": values(&ctx).0, "layouts": rows})
    };
    let jobs: usize = opt(args, "--jobs").map(|j| pi(j) as usize).unwrap_or(1);
    let res: Vec<Value> = if jobs > 1 {
        use rayon::prelude::*;
        rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap().install(|| configs.par_iter().map(run_cfg).collect())
    } else {
        configs.iter().map(run_cfg).collect()
    };
    out_or_print(args, &Value::Array(res).to_string());
    0
}

fn cmd_fastcheck(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let ctx = lay::ctx_for(gd, town, &o);
    let fs = fixture_start(
        &ctx,
        StartOpts { scaffold: o.scaffold.clone(), planned: o.planned.clone(), extra_chunks: o.extra_chunks.clone(), no_reserve: o.no_reserve, start_from: None },
    );
    let mut l = fs.l;
    let res = lay::fastcheck(&ctx, &mut l, &fs.tiles, &fs.base, pi(opt_or(args, "--moves", "3000")) as usize, pi(opt_or(args, "--seed", "7")) as u32);
    println!("{}", res);
    if res["bad"].as_i64().unwrap_or(1) != 0 {
        1
    } else {
        0
    }
}

fn search_opts(args: &[String], o: ScoreOpts, seed: u32) -> SearchOpts {
    let iters = pi(opt_or(args, "--iters", "0"));
    SearchOpts {
        score: o,
        seed,
        iters: if iters > 0 { Some(iters as u64) } else { None },
        seconds: Some(pf(opt_or(args, "--seconds", "100"))),
        plan_seconds: Some(pf(opt_or(args, "--plan-seconds", "30"))),
        plan_iters: opt(args, "--plan-iters").map(|v| pi(v) as u64),
        wall_seconds: None,
        plan_wall_seconds: None,
        // --mix: the one search's seeds as the website runs them (onesearch.rs), --jobs base searches and the extra seeds
        mix: if has(args, "--mix") { Some((seed - pi(opt_or(args, "--seed", "1")) as u32) as usize) } else { None },
        mix_base: opt(args, "--jobs").map(|j| pi(j).max(1) as usize),
        tune_launch: true,
        aim_report: true,
        abort: None,
        screen_bests: false,
        own_start: None,
        check_only: false,
        site_swap: false,
        huts: false,
        clock_scale: None,
        t0: None,
        t1: None,
        pocket: false,
        handover: false,
        library: Vec::new(),
    }
}

fn cmd_search(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let seed = pi(opt_or(args, "--seed", "1")) as u32;
    let jobs: usize = opt(args, "--jobs").map(|j| pi(j) as usize).unwrap_or(1);
    let json_out = has(args, "--json");
    let t0 = Instant::now();
    let run = |s: u32| {
        let mut last = 0.0;
        lay::search(
            gd.clone(),
            town.clone(),
            None,
            &search_opts(args, o.clone(), s),
            &mut |p| {
                if !json_out && jobs == 1 && p.elapsed_ms - last >= 10000.0 {
                    last = p.elapsed_ms;
                    println!(
                        "  {}s iter {} current={} best={}",
                        lpad(&py_fmt_f(p.elapsed_ms / 1000.0, 0), 5),
                        lpad(&p.iters.to_string(), 6),
                        ff(p.current, 1, 9),
                        ff(p.best, 1, 9)
                    );
                }
            },
            &mut |m| {
                if !json_out {
                    println!("{}", m)
                }
            },
        )
        // (a search with no plan says why, e.g. the launch gate's "no launch the game fires", never a panic)
        .unwrap_or_else(|e| {
            eprintln!("search failed: {e}");
            std::process::exit(1)
        })
    };
    // --jobs N: N searches (seeds seed..seed+N-1) on N threads, like layout.py --jobs; the best one is reported. With --mix
    // the one search's first N seeds (onesearch.rs), a thread each
    let n = jobs;
    let runs: Vec<lay::SearchRun> = if n > 1 {
        use rayon::prelude::*;
        rayon::ThreadPoolBuilder::new()
            .num_threads(n)
            .build()
            .unwrap()
            .install(|| (0..n as u32).into_par_iter().map(|k| run(seed + k)).collect())
    } else {
        vec![run(seed)]
    };
    let wall = t0.elapsed().as_secs_f64();
    let total_iters: u64 = runs.iter().map(|r| r.main_iters).sum();
    // with --mix every search's start and how the check ranks its layout, and the best by that rank (the website's pick)
    let seeds_out: Vec<Value> = runs
        .iter()
        .map(|r| json!({"start": r.result.get("seedOrigin"), "rank": r.result.get("rank"), "score": r.result["score"]["total"], "kept": r.result.get("keptCurrent"), "iters": r.main_iters}))
        .collect();
    let rank_of = |r: &lay::SearchRun| -> [f64; 3] {
        let g = |i: usize| r.result["rank"].get(i).and_then(|v| v.as_f64()).unwrap_or(f64::INFINITY);
        [g(0), g(1), g(2)]
    };
    let mut runs = runs;
    if has(args, "--mix") {
        runs.sort_by(|a, b| rank_of(a).partial_cmp(&rank_of(b)).unwrap_or(std::cmp::Ordering::Equal));
        runs.truncate(1);
    }
    let r = runs
        .into_iter()
        .max_by(|a, b| a.result["score"]["total"].as_f64().unwrap_or(f64::NAN).partial_cmp(&b.result["score"]["total"].as_f64().unwrap_or(f64::NAN)).unwrap_or(std::cmp::Ordering::Equal))
        .unwrap();
    let per_search = r.main_iters as f64 / (r.main_elapsed_ms / 1000.0).max(1e-9);
    let res = &r.result;
    if json_out {
        println!(
            "{}",
            json!({"best": r.main_score, "final": res["score"]["total"], "iters": r.main_iters, "seconds": r.main_elapsed_ms / 1000.0,
                   "movesPerSec": per_search, "wall": wall, "jobs": jobs, "totalIters": total_iters,
                   "movesPerSecAll": total_iters as f64 / wall.max(1e-9),
                   "scores": res["score"]["scores"], "launch": res["launch"], "launchExact": res["launchExact"], "staff": res["staff"],
                   "harvest": res.get("harvest"), "screened": res.get("screened"),
                   "keptCurrent": res.get("keptCurrent"), "assess": res.get("assess"), "rank": res.get("rank"), "searches": seeds_out})
        );
    } else {
        let h = &res["harvest"];
        let hr = h["runs"].as_f64().unwrap_or(0.0);
        println!(
            "bench: {} search(es) in 1 process, {}s wall: {} trial moves = {}/s per search; best {}{}{}{}",
            jobs,
            py_fmt_f(wall, 1),
            r.main_iters,
            py_fmt_f(per_search, 0),
            py_fmt_f(r.main_score, 1),
            if res["planned"].as_array().map(|a| !a.is_empty()).unwrap_or(false) {
                format!("; with planned buildings placed {}", py_fmt_f(res["score"]["total"].as_f64().unwrap(), 1))
            } else {
                String::new()
            },
            if hr > 0.0 { format!("; harvest runs {}, {}% reused", hr, py_fmt_f((100.0 * h["reused"].as_f64().unwrap_or(0.0)) / hr, 0)) } else { String::new() },
            match res.get("screened").and_then(|x| x.as_u64()) {
                Some(n) => format!("; screen rejected {}", n),
                None => String::new(),
            }
        );
    }
    if let Some(out) = opt(args, "--out") {
        if !has(args, "--bench") {
            let fin: Vec<Value> = r
                .buildings
                .iter()
                .map(|b| json!({"id": b.id, "name": gd.def(&b.ty).name, "type": b.ty, "pos": [b.x, b.y, b.rot], "planned": b.planned}))
                .collect();
            let doc = json!({"save": "data/save.json", "score": res["score"]["total"], "aim_mode": res["score"]["aimMode"],
                             "scores": res["score"]["scores"], "launch_exact": res["launchExact"], "aim": res["aim"], "staff": res["staff"],
                             "final": fin, "metrics": res["score"]["stage1"]});
            std::fs::write(out, serde_json::to_string_pretty(&doc).unwrap()).unwrap();
            println!("wrote {}", out);
        }
    }
    0
}

/// UnityEngine.Random's state from a request: [x, y, z, w] as numbers or hex strings (helper/rngread.py); None when
/// absent. A malformed one is refused: a wrong state would give wrong "exact" gold.
fn unity_state(v: &Value) -> Option<[u32; 4]> {
    let a = v.as_array()?;
    assert!(a.len() == 4, "unity_rng: four words [x, y, z, w]");
    let mut s = [0u32; 4];
    for (i, x) in a.iter().enumerate() {
        s[i] = match x {
            Value::String(h) => u32::from_str_radix(h.trim_start_matches("0x"), 16).expect("unity_rng: hex words"),
            _ => u32::try_from(x.as_u64().expect("unity_rng: unsigned words")).expect("unity_rng: 32-bit words"),
        };
    }
    assert!(s != [0; 4], "unity_rng: an all-zero state is no generator");
    Some(s)
}

fn lxy(v: &Value) -> hs::LaunchXY {
    (v[0].as_f64().unwrap(), [v[1][0].as_f64().unwrap(), v[1][1].as_f64().unwrap()])
}

fn cmd_harvest(args: &[String]) -> i32 {
    let gd = game_data();
    let fx = read_json(opt(args, "--fixture").unwrap());
    let mut towns: IndexMap<String, Arc<Town>> = IndexMap::new();
    let mut out = Vec::new();
    let mut secs = 0.0;
    let mut n = 0usize;
    for c in fx["cases"].as_array().unwrap() {
        let sv = c["save"].as_str().unwrap().to_string();
        let town = towns
            .entry(sv.clone())
            .or_insert_with(|| Arc::new(Town::from_value(read_json(&repo().join(&sv).to_string_lossy())).unwrap()))
            .clone();
        let l: Vec<Bld> = c["buildings"].as_array().unwrap().iter().map(|b| bld_of(b, None)).collect();
        let mut tiles = Tiles::default();
        let mut chunks: Vec<(i64, i64)> = town.chunks.iter().filter(|q| q.purchased).map(|q| (q.cx, q.cy)).collect();
        for e in c["extra_chunks"].as_array().unwrap() {
            chunks.push((e[0].as_i64().unwrap(), e[1].as_i64().unwrap()));
        }
        for (cx, cy) in chunks {
            for x in cx * 8..cx * 8 + 8 {
                for y in cy * 6..cy * 6 + 6 {
                    tiles.insert(tkey(x, y));
                }
            }
        }
        let staff: std::collections::BTreeMap<i64, String> =
            c["staff"].as_object().unwrap().iter().map(|(k, v)| (k.parse().unwrap(), v.as_str().unwrap().to_string())).collect();
        let stage: Vec<bool> = c["stage"].as_array().unwrap().iter().map(|x| x.as_bool().unwrap()).collect();
        let field = hs::Field::new(
            &gd,
            &l,
            &tiles,
            &town,
            Some(stage.clone()),
            &hs::FieldOpts {
                staff: Some(staff),
                fps: c.get("fps").and_then(|x| x.as_f64()),
                frame_jitter: c.get("frame_jitter").and_then(|x| x.as_f64()),
                frame_double: c.get("frame_double").and_then(|x| x.as_f64()),
                frame_triple: c.get("frame_triple").and_then(|x| x.as_f64()),
                frame_dt: c.get("frame_dt").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v > 0.0),
                ..Default::default()
            },
        );
        let excl: Vec<String> = c["exclude"].as_array().unwrap().iter().map(|x| x.as_str().unwrap().to_string()).collect();
        let order: Option<Vec<String>> = c["order"].as_array().map(|a| a.iter().map(|x| x.as_str().unwrap().to_string()).collect());
        let crew = hs::crew_from_save(&town, &excl, order.as_deref());
        let (ce, sm) = hs::town_bonuses(&gd, &l, Some(&stage));
        let stock: Option<hs::Stock> =
            c["stock"].as_array().map(|a| a.iter().map(|p| (p[0].as_u64().unwrap() as usize, p[1].as_f64().unwrap())).collect());
        let p = hs::pack(&field, &crew, stock.as_ref(), ce, sm);
        let seeds: Vec<u64> = c["seeds"].as_array().unwrap().iter().map(|x| x.as_u64().unwrap()).collect();
        let mut runs = Vec::new();
        for (k, lv) in c["launches"].as_array().unwrap().iter().enumerate() {
            let (lx, [ax, ay]) = lxy(lv);
            let t0 = Instant::now();
            let r = hs::run(&p, lx, ax, ay, seeds[k], false, None);
            secs += t0.elapsed().as_secs_f64();
            n += 1;
            let mut seen = hs::Seen::new(&p);
            // the run that casts a ray every frame reads exactly what Python's does; it must equal the flying run above
            let mut sc = hs::RunScratch::default();
            sc.no_fly = true;
            let r2 = hs::run_full(&p, lx, ax, ay, seeds[k], false, None, &mut sc, Some(&mut seen), None);
            assert_eq!(format!("{r:?}"), format!("{r2:?}"), "the flight cast changed a harvest");
            let idx = |f: &[u8]| f.iter().enumerate().filter(|(_, v)| **v != 0).map(|(i, _)| i).collect::<Vec<_>>();
            runs.push(json!({"b": r.bounces, "t": r.took, "p": r.bp, "g": r.gold, "w": r.wall_bounces, "d": r.duration, "e": r.ends,
                             "wb": r.wb, "wt": r.wt, "seen": [idx(&seen.ray), idx(&seen.pick), idx(&seen.shape)]}));
        }
        let sp: Vec<(usize, f64, f64, f64)> = c["stock_params"]
            .as_array()
            .unwrap()
            .iter()
            .map(|q| (q[0].as_u64().unwrap() as usize, q[1].as_f64().unwrap(), q[2].as_f64().unwrap(), q[3].as_f64().unwrap()))
            .collect();
        let ens = hs::ensemble_stock(&field, &crew, lxy(&c["ens_launch"]), &sp, c["ens_runs"].as_u64().unwrap() as usize, 0, ce, sm, None, None);
        let aim: Vec<Value> = c["aim"]
            .as_array()
            .unwrap()
            .iter()
            .map(|a| {
                let mode = AimMode::parse(a["mode"].as_str().unwrap()).unwrap();
                let ls = hs::aim_launches(lxy(&a["launch"]), a["runs"].as_u64().unwrap() as usize, mode.spec(), a["seed"].as_i64().unwrap(), a["stratified"].as_bool().unwrap());
                Value::Array(ls.iter().map(|(x, a)| json!([x, a])).collect())
            })
            .collect();
        let fh = hs::first_hits(&field, &crew, lxy(&c["launches"][0]), stock.as_ref(), 5);
        out.push(json!({"clock_extra": ce, "speed_mult": sm, "clock0": p.clock0, "crew": crew.iter().map(|w| w.ch.clone()).collect::<Vec<_>>(),
                        "runs": runs, "ens": ens.to_json(), "aim": aim, "first_hits": fh}));
    }
    let txt = json!({"cases": out, "ms_per_harvest": secs * 1000.0 / (n.max(1) as f64), "harvests": n}).to_string();
    out_or_print(args, &txt);
    0
}

/// tools/parity_check.py's reuse fixture: replay Python's search-like steps on FastScore; totals and reused runs per step.
fn cmd_reuse(args: &[String]) -> i32 {
    use bxp_engine::search::Scorer;
    let gd = game_data();
    let fx = read_json(opt(args, "--fixture").unwrap());
    let town = Arc::new(Town::from_value(read_json(&repo().join(fx["save"].as_str().unwrap()).to_string_lossy())).unwrap());
    let mut res = Vec::new();
    for cfg in fx["configs"].as_array().unwrap() {
        let c = &cfg["opts"];
        let launch0 = Launch { x: cfg["launch"][0].as_f64().unwrap(), aim: [cfg["launch"][1][0].as_f64().unwrap(), cfg["launch"][1][1].as_f64().unwrap()], order: None, staff: None };
        let staff = c.get("staff").and_then(|s| s.as_object()).map(|m| {
            m.iter().map(|(k, v)| (k.parse::<i64>().unwrap(), v.as_str().unwrap().to_string())).collect::<std::collections::BTreeMap<_, _>>()
        });
        let ctx = make_ctx(
            gd.clone(),
            town.clone(),
            &CtxOpts {
                launch: Some(launch0.clone()),
                lookahead_levels: c["lookahead"].as_f64(),
                harvests_per_hour: c["hph"].as_f64(),
                values: c["values"].as_object().map(|m| m.iter().map(|(k, v)| (k.clone(), v.as_f64().unwrap())).collect()),
                aim: c.get("aim").and_then(|x| x.as_str()).and_then(AimMode::parse),
                wheat_touch: c.get("wheat_touch").and_then(|x| x.as_f64()),
                harvest_model: c.get("harvest_model").and_then(|x| x.as_str()).and_then(HarvestModel::parse),
                harvest_runs: c.get("harvest_runs").and_then(|x| x.as_u64()).map(|x| x as usize),
                goal: c.get("goal").and_then(|x| x.as_str()).and_then(Goal::parse),
                site_min_bp: c.get("site_min_bp").and_then(|x| x.as_f64()),
                rules: bxp_engine::economy::RuleOpts::from_json(c),
                staff: Some(staff.unwrap_or_default()),
                fps: c.get("fps").and_then(|x| x.as_f64()),
                frame_jitter: c.get("frame_jitter").and_then(|x| x.as_f64()),
                frame_double: c.get("frame_double").and_then(|x| x.as_f64()),
                frame_triple: c.get("frame_triple").and_then(|x| x.as_f64()),
                frame_dt: c.get("frame_dt").and_then(|x| x.as_f64()).filter(|v| v.is_finite() && *v > 0.0),
                ..Default::default()
            },
        );
        let mut ctx = ctx;
        bxp_engine::gatherer::set_opts(&mut ctx, c); // a config's Gatherer's Hut direction and aim mode
        let ctx = ctx;
        let so = StartOpts {
            scaffold: c["scaffold"].as_array().unwrap().iter().map(|x| x.as_i64().unwrap()).collect(),
            extra_chunks: c["extra_chunks"].as_array().unwrap().iter().map(|x| (x[0].as_i64().unwrap(), x[1].as_i64().unwrap())).collect(),
            no_reserve: c["no_reserve"].as_bool().unwrap_or(false),
            planned: c["plan"].as_array().unwrap().iter().map(|x| x.as_str().unwrap().to_string()).collect(),
            start_from: None,
        };
        let fs0 = fixture_start(&ctx, so);
        let mut l = fs0.l;
        let full = bxp_engine::sim::full_launch(&town, &launch0);
        let mut fs = bxp_engine::fastscore::FastScore::new(&ctx, &l, &fs0.tiles, &fs0.base, full.clone());
        fs.no_fly(); // the reused-run counts compare with Python's
        fs.set_launch(&full);
        let start = fs.total(&l, None);
        fs.accept();
        let mut scores = Vec::new();
        let mut counts = Vec::new();
        for st in cfg["steps"].as_array().unwrap() {
            let mut idxs = Vec::new();
            for (i, b) in l.iter_mut().enumerate() {
                let p = &st["pos"][i];
                let (x, y, r) = (p[0].as_i64().unwrap(), p[1].as_i64().unwrap(), p[2].as_i64().unwrap());
                if b.x != x || b.y != y || b.rot != r {
                    b.x = x;
                    b.y = y;
                    b.rot = r;
                    idxs.push(i);
                }
            }
            fs.update(&l, &idxs);
            let ln = &st["launch"];
            fs.set_launch(&Launch {
                x: ln[0].as_f64().unwrap(),
                aim: [ln[1][0].as_f64().unwrap(), ln[1][1].as_f64().unwrap()],
                order: Some(ln[2].as_array().unwrap().iter().map(|x| x.as_str().unwrap().to_string()).collect()),
                staff: None,
            });
            let subset: Option<Vec<usize>> = st["subset"].as_array().map(|a| a.iter().map(|x| x.as_u64().unwrap() as usize).collect());
            let before = fs.stats();
            scores.push(fs.total(&l, subset.as_deref()));
            let after = fs.stats();
            counts.push(json!([after.runs - before.runs, after.reused - before.reused]));
            if st["accept"].as_bool().unwrap_or(false) {
                fs.accept();
            }
        }
        res.push(json!({"name": cfg["name"], "start_score": start, "scores": scores, "counts": counts}));
    }
    out_or_print(args, &Value::Array(res).to_string());
    0
}

fn cmd_aim(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let r = lay::aim_view(gd, town, &plan_layout(args).unwrap_or_default(), &o).unwrap();
    if has(args, "--json") {
        println!("{}", r);
    } else {
        println!(
            "scores: human {}, scripted {} ({} aim)",
            py_fmt_f(r["scores"]["human"].as_f64().unwrap(), 1),
            py_fmt_f(r["scores"]["scripted"].as_f64().unwrap(), 1),
            r["aimMode"].as_str().unwrap()
        );
        let h = &r["helper"];
        println!(
            "helper's own launch: x {}, angle {} degrees: {} ({} at this launch)",
            py_fmt_f(h["launch"]["x"].as_f64().unwrap(), 4),
            py_fmt_f(h["launchExact"]["angle_deg"].as_f64().unwrap(), 3),
            py_fmt_f(h["score"].as_f64().unwrap(), 1),
            py_fmt_f(h["given"].as_f64().unwrap(), 1)
        );
        println!("{}", r["aim"]["markdown"].as_str().unwrap());
    }
    0
}

/// layout.pocket_check on the save's layout (or --layout PLAN's, the planned buildings built) at its launch, in the
/// --aim mode: the runs that trap a worker, the worst stay and the text. --runs N (default 12).
fn cmd_pocket(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let ctx = lay::ctx_for(gd, town, &o);
    let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
    let launch = ctx.launch.clone();
    let build_all = b.l.iter().any(|x| x.planned);
    let r = bxp_engine::pocket::pocket_check(&ctx, &b.l, &b.tiles, &launch, pi(opt_or(args, "--runs", "12")) as usize, None,
                                             bxp_engine::pocket::POCKET_SECS, build_all, None);
    if has(args, "--json") {
        println!("{}", r.to_json());
    } else {
        println!("{}", r.text);
    }
    0
}

fn cmd_launch_only(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let json_out = has(args, "--json");
    let r = lay::launch_only(
        gd,
        town,
        plan_layout(args).as_ref(),
        &o,
        &mut |m| {
            if !json_out {
                println!("{}", m)
            }
        },
        pf(opt_or(args, "--step-tiles", "0.25")),
        pf(opt_or(args, "--step-deg", "5")),
    )
    .unwrap();
    if json_out {
        println!("{}", r);
    } else {
        // a launch the game disables (red aim preview) is valued -inf, which JSON writes as null
        let v = |k: &str| r["valuePerHarvest"][k].as_f64().map(|x| py_fmt_f(x, 1)).unwrap_or_else(|| "-inf".into());
        println!("launch as saved: {}: {} gold equivalents per harvest", r["asSaved"], v("asSaved"));
        println!("best launch:     {}: {}", r["best"], v("best"));
        println!("{}", r["aim"]["markdown"].as_str().unwrap());
    }
    0
}

/// `bxp pocketscan --save S [--layout PLAN] --x0 A --x1 B [--xstep T] [--d0 20 --d1 160 --dstep 0.1] [--secs 8] [--crew 1]
/// [--launch-secs S]` (`--lock`: the save's wedge lock and its launch flown; `--at-launch`: the given launch flown):
/// layout::pocket_scan over launch x from tile A to tile B (tiles, as the plan's x_tile; step T tiles) and the aims; one
/// JSON line: {"rows": [[x world, deg, legal, t100, t100 all, bounces, speed, build points, top hits, each worker's
/// t100 (crew > 1), units taken], ...]} (layout::pocket_scan). notes/wedge-pocket.md.
fn cmd_pocketscan(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let mut ctx = lay::ctx_for(gd, town, &o);
    // --launch-secs S: fly at the stock of the harvest S seconds after the save (the search's launchSecs), not the save's
    if let Some(s) = opt(args, "--launch-secs").and_then(|v| v.parse::<f64>().ok()) {
        bxp_engine::towntick::set_launch_secs(&mut ctx, s, 0.0, true);
    }
    let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
    let launch = ctx.launch.clone();
    let f = |k: &str, d: f64| opt(args, k).and_then(|v| v.parse::<f64>().ok()).unwrap_or(d);
    let tile = bxp_engine::decode::TILE;
    let (x0, x1, xs) = (f("--x0", 0.0), f("--x1", 0.0), f("--xstep", 0.02).max(1e-4));
    let (d0, d1, ds) = (f("--d0", 20.0), f("--d1", 160.0), f("--dstep", 0.1).max(1e-4));
    // a tile x (the plan's x_tile, the map's column) to world x
    let xw = |t: f64| t * tile;
    let xv: Vec<f64> = (0..=(((x1 - x0) / xs).round().max(0.0) as usize)).map(|k| xw(x0 + k as f64 * xs)).collect();
    let dv: Vec<f64> = (0..=(((d1 - d0) / ds).round().max(0.0) as usize)).map(|k| d0 + k as f64 * ds).collect();
    if has(args, "--gaps") {
        // what the gap wedge's lock sees: every slot column, its cells and its launches (zones::gap_report)
        println!("{}", bxp_engine::zones::gap_report(&ctx, &b.l, &b.tiles, &launch, f("--top", 8.0) as usize));
        return 0;
    }
    if has(args, "--lock") {
        // the wedge lock (zones::lock_any) on this layout as the search makes it, and its launch flown exactly with the
        // whole crew: each worker's time to top speed (layout::crew_t100)
        match bxp_engine::zones::lock_any(&ctx, &b.l, &b.tiles, &launch) {
            Some((l2, ln, k, changed)) => {
                let each = lay::crew_t100(&ctx, &l2, &b.tiles, &ln, f("--secs", 20.0), usize::MAX);
                let deg = bxp_engine::fdlibm::atan2(ln.aim[1], ln.aim[0]).to_degrees();
                println!("{}", serde_json::json!({"lock": k.what, "start": changed, "fixed": k.fixed.len(), "limit": k.limit, "limit_all": k.limit_all,
                    "launches": k.count(), "launch": {"x": ln.x, "aim": ln.aim, "deg": deg}, "each": each}));
            }
            None => println!("{}", serde_json::json!({"lock": null})),
        }
        return 0;
    }
    if has(args, "--at-launch") {
        // the launch exactly as given (--launch-x / --launch-aim / --order bits; no degrees round trip): each worker's time
        // to top speed (layout::crew_t100)
        let each = lay::crew_t100(&ctx, &b.l, &b.tiles, &launch, f("--secs", 20.0), f("--crew", 100.0) as usize);
        println!("{}", serde_json::json!({"each": each, "launch": {"x": launch.x, "aim": launch.aim}}));
        return 0;
    }
    let rows = lay::pocket_scan(&ctx, &b.l, &b.tiles, &launch, &xv, &dv, f("--secs", 8.0), f("--crew", 1.0) as usize);
    println!("{}", serde_json::json!({"rows": rows, "launch": {"x": launch.x, "aim": launch.aim}}));
    0
}

fn cmd_paths(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let ctx = lay::ctx_for(gd, town, &o);
    let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
    let launch = ctx.launch.clone();
    if b.l.iter().any(|x| x.planned && x.ty == "kGoldMine") {
        assign_staff(&ctx, &b.l, &b.tiles, &launch, &o.staff_types, &mut |_| {});
    }
    let v = lay::harvest_view_blds(&ctx, &b.l, &b.tiles, &b.base, &launch, has(args, "--build-all"), has(args, "--replay").then_some(true));
    if has(args, "--json") {
        println!("{}", v);
    } else {
        for p in v["paths"].as_array().unwrap() {
            println!(
                "{} {} bounces, {} points, end {}",
                rpad(p["char"].as_str().unwrap(), 14),
                lpad(&p["bounces"].to_string(), 4),
                p["points"].as_array().unwrap().len(),
                p["end"].as_str().unwrap()
            );
        }
        println!("gold {}, collected {}, available {}", v["traced"]["gold"], v["traced"]["collected"], v["traced"]["available"]);
    }
    0
}

/// bxp traps --save S [--layout PLAN] [--runs N] [--aim scripted|human] [--limit 1500] [--tail 2]
/// [--launch-x X --launch-aim AX,AY]: N simulated harvests over the aim spread (pocket::trap_scan); prints every worker
/// that passed --limit bounces, where it sat in its last --tail seconds and what it bounced on (cells, building names).
fn cmd_traps(args: &[String]) -> i32 {
    let gd = game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let ctx = lay::ctx_for(gd, town, &o);
    let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
    let mut launch = ctx.launch.clone();
    if let (Some(x), Some(a)) = (opt(args, "--launch-x"), opt(args, "--launch-aim")) {
        let v: Vec<f64> = a.split(',').map(pf).collect();
        launch.x = pf(x);
        launch.aim = [v[0], v[1]];
    }
    let runs = opt(args, "--runs").map(|v| pi(v) as usize).unwrap_or(400);
    let limit = opt(args, "--limit").map(|v| pi(v) as i32).unwrap_or(1500);
    let tail = opt(args, "--tail").map(pf).unwrap_or(2.0);
    let hits = bxp_engine::pocket::trap_scan(&ctx, &b.l, &b.tiles, &launch, runs, None, limit, tail);
    let name = |s: i32| -> String {
        if s >= 0 {
            let x = &b.l[s as usize];
            format!("{} #{} at ({},{})", x.ty, x.id, x.x, x.y)
        } else if s == hs::WALL {
            "wall".into()
        } else {
            "bottom".into()
        }
    };
    let mut rows = Vec::new();
    for h in &hits {
        println!(
            "run {} {}: {} bounces; last {}s in cells x {}..{} y {}..{} (world x {:.3}..{:.3} y {:.3}..{:.3}); on {}",
            h.run, h.ch, h.bounces, tail, h.cells[0], h.cells[2], h.cells[1], h.cells[3], h.world[0], h.world[2], h.world[1], h.world[3],
            h.shapes.iter().take(4).map(|(s, n)| format!("{} x{}", name(*s), n)).collect::<Vec<_>>().join(", ")
        );
        rows.push(json!({"run": h.run, "char": h.ch, "bounces": h.bounces, "cells": h.cells, "world": h.world,
                         "shapes": h.shapes.iter().map(|(s, n)| json!([name(*s), n])).collect::<Vec<_>>()}));
    }
    let runs_trapped: std::collections::BTreeSet<usize> = hits.iter().map(|h| h.run).collect();
    println!("{} of {} runs trapped a worker (over {} bounces)", runs_trapped.len(), runs, limit);
    if let Some(p) = opt(args, "--json") {
        std::fs::write(p, serde_json::to_string(&json!({"runs": runs, "trapped": runs_trapped.len(), "hits": rows})).unwrap()).unwrap();
    }
    0
}

/// Speed: harvests per second (one thread and all threads) and trial moves per second of the search.
fn cmd_bench(args: &[String]) -> i32 {
    use rayon::prelude::*;
    let gd = game_data();
    let save = opt_or(args, "--save", "data/save-reference.json").to_string();
    let town = Arc::new(Town::from_value(read_json(&repo().join(&save).to_string_lossy())).unwrap());
    let ctx = make_ctx(gd.clone(), town.clone(), &CtxOpts { launch: Some(launch_for(&town)), ..Default::default() });
    let l = bxp_engine::geometry::town_from_save(&town, &[]);
    let tiles = bxp_engine::geometry::owned_tiles(&town, &[]);
    let field = hs::Field::new(&gd, &l, &tiles, &town, None, &hs::FieldOpts::default());
    let crew = hs::crew_from_save(&town, &[], None);
    let stock = hs::stock_from_save(&l, &town);
    let p = hs::pack(&field, &crew, Some(&stock), 0.0, 1.0);
    let ln = ctx.launch.clone();
    let nh: usize = pi(opt_or(args, "--harvests", "2000")) as usize;
    let t0 = Instant::now();
    let mut chk = 0i64;
    for k in 0..nh {
        chk += hs::run(&p, ln.x, ln.aim[0], ln.aim[1], k as u64, false, None).gold;
    }
    let one = nh as f64 / t0.elapsed().as_secs_f64();
    let threads = rayon::current_num_threads();
    let t0 = Instant::now();
    let chk2: i64 = (0..nh * threads).into_par_iter().map(|k| hs::run(&p, ln.x, ln.aim[0], ln.aim[1], (k % nh) as u64, false, None).gold).sum();
    let all = (nh * threads) as f64 / t0.elapsed().as_secs_f64();
    let iters: u64 = pi(opt_or(args, "--iters", "3000")) as u64;
    let jobs: usize = opt(args, "--jobs").map(|j| pi(j) as usize).unwrap_or(threads);
    let so = |seed: u32| SearchOpts {
        score: ScoreOpts { launch: Some(launch_for(&town)), save_launch: Some(launch_for(&town)), ..Default::default() },
        seed,
        iters: Some(iters),
        seconds: None,
        plan_seconds: Some(0.0),
        plan_iters: None,
        wall_seconds: None,
        plan_wall_seconds: None,
        mix: None,
        mix_base: None,
        tune_launch: true,
        aim_report: false,
        abort: None,
        screen_bests: false,
        own_start: None,
        check_only: false,
        site_swap: false,
        huts: false,
        clock_scale: None,
        t0: None,
        t1: None,
        pocket: false,
        handover: false,
        library: Vec::new(),
    };
    let t0 = Instant::now();
    let r1 = lay::search(gd.clone(), town.clone(), None, &so(1), &mut |_| {}, &mut |_| {}).unwrap();
    let w1 = t0.elapsed().as_secs_f64();
    let m1 = r1.main_iters as f64 / (r1.main_elapsed_ms / 1000.0);
    let t0 = Instant::now();
    let rs: Vec<lay::SearchRun> = rayon::ThreadPoolBuilder::new()
        .num_threads(jobs)
        .build()
        .unwrap()
        .install(|| (0..jobs as u32).into_par_iter().map(|k| lay::search(gd.clone(), town.clone(), None, &so(1 + k), &mut |_| {}, &mut |_| {}).unwrap()).collect());
    let wall = t0.elapsed().as_secs_f64();
    let tot: u64 = rs.iter().map(|r| r.main_iters).sum();
    let best = rs.iter().map(|r| r.main_score).fold(f64::NEG_INFINITY, f64::max);
    println!(
        "{}",
        json!({"save": save, "threads": threads, "harvests": nh, "harvests_per_s_1": one, "harvests_per_s_all": all,
               "ms_per_harvest": 1000.0 / one, "gold_check": [chk, chk2],
               "search_iters": iters, "moves_per_s_1": m1, "search_wall_1": w1, "best_1": r1.main_score,
               "jobs": jobs, "moves_per_s_all": tot as f64 / wall, "search_wall_all": wall, "best_all": best})
    );
    0
}

/// Size rayon's global pool from the command's own thread count so code outside a sized pool (par_iter in trace,
/// wedge, buy-next, bench) honours `--jobs`: RAYON_NUM_THREADS wins, then `--jobs N` / `--jobs=N` / `-j N`, then the
/// `jobs` of a `--request FILE` JSON; with none of these rayon keeps its default (every thread).
fn size_global_pool(args: &[String]) {
    if std::env::var("RAYON_NUM_THREADS").map_or(false, |v| v.trim().parse::<usize>().map_or(false, |n| n > 0)) {
        return;
    }
    let mut jobs: Option<usize> = None;
    let mut i = 0;
    while i < args.len() {
        let a = args[i].as_str();
        if let Some(v) = a.strip_prefix("--jobs=") {
            jobs = v.parse().ok();
        } else if a == "--jobs" || a == "-j" {
            jobs = args.get(i + 1).and_then(|v| v.parse().ok());
        } else if a == "--request" {
            if jobs.is_none() {
                jobs = args.get(i + 1).and_then(|f| std::fs::read_to_string(f).ok())
                    .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
                    .and_then(|v| v["jobs"].as_u64()).map(|n| n as usize);
            }
        }
        i += 1;
    }
    if let Some(n) = jobs.filter(|&n| n > 0) {
        let _ = rayon::ThreadPoolBuilder::new().num_threads(n).build_global();
    }
}

/// `bxp pick [--request FILE]` (stdin without --request): the final pick between several layouts' rows, the one rule
/// (keep::pick_json): {"rows": [{"rank": [u, o, v], "total", "nextMean", "red", "ring"}], "byTotal"} -> {"order", "pick", "tied"}.
fn cmd_pick(args: &[String]) -> i32 {
    let text = match opt(args, "--request") {
        Some(p) => std::fs::read_to_string(p).unwrap_or_default(),
        None => {
            let mut s = String::new();
            let _ = std::io::Read::read_to_string(&mut std::io::stdin(), &mut s);
            s
        }
    };
    match serde_json::from_str::<serde_json::Value>(&text) {
        Ok(v) => {
            println!("{}", bxp_engine::keep::pick_json(&v));
            0
        }
        Err(e) => {
            eprintln!("pick: the request is not JSON: {e}");
            2
        }
    }
}

fn main() {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    if argv.is_empty() {
        eprintln!("usage: bxp decode|write|check|upgrades|roles|geom|report|score|fastcheck|search|harvest|aim|launch-only|paths|bench|anneal|caps ...");
        std::process::exit(2);
    }
    let (cmd, args) = (argv[0].as_str(), &argv[1..]);
    size_global_pool(args);
    let code = match cmd {
        "decode" => cmd_decode(args),
        "write" => cmd_write(args, true),
        "check" => cmd_write(args, false),
        "upgrades" => cmd_upgrades(args),
        "roles" => cmd_roles(),
        "geom" => cmd_geom(args),
        "report" => cmd_report(args),
        "score" => cmd_score(args),
        "fastcheck" => cmd_fastcheck(args),
        "search" => cmd_search(args),
        "web-search" => websearch_cmd::cmd_web_search(),
        "one-search" => websearch_cmd::cmd_one_search(args),
        "harvest" => cmd_harvest(args),
        "trace" => trace::cmd_trace(args),
        "sim" => simserver::cmd_sim(args),
        "forecast" => forecast::cmd_forecast(args),
        "preview" => preview_cmd::cmd_preview(args),
        "wedge" => wedge_cmd::cmd_wedge(args),
        "intro-search" => intro_cmd::cmd_intro_search(args),
        "reuse" => cmd_reuse(args),
        "anneal" => anneal::cmd_anneal(args),
        "rescore" => anneal::cmd_rescore(args),
        "pick" => cmd_pick(args),
        "place" => anneal::cmd_place(args),
        "collect" => collect::cmd_collect(args),
        "caps" => anneal::cmd_caps(),
        "enclosed" => enclosed_cmd::cmd_enclosed(args),
        "reach" => reach_cmd::cmd_reach(args),
        "aim" => cmd_aim(args),
        "launch-only" => cmd_launch_only(args),
        "paths" => cmd_paths(args),
        "pocketscan" => cmd_pocketscan(args),
        "traps" => cmd_traps(args),
        "pocket" => cmd_pocket(args),
        "buy-next" => app_cmds::cmd_buy_next(args),
        "reroll" => app_cmds::cmd_reroll(args),
        "play" => app_cmds::cmd_play(args),
        "harvests-a-day" => app_cmds::cmd_harvests_a_day(args),
        "bench" => cmd_bench(args),
        _ => {
            eprintln!("usage: bxp decode|write|check|upgrades|roles|geom|report|score|fastcheck|search|harvest|aim|launch-only|paths|bench|anneal|caps ...");
            2
        }
    };
    std::process::exit(code);
}
