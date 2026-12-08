//! `bxp trace --request FILE [--out FILE]`: simulated harvests with their full event log, for tools/trace_check.py
//! (replaying real harvests against the game: its own frame times and Gold Mine rolls from a memory trace).
//!
//! Request: {"cases": [{"save": PATH or the decoded save, "buildings": [{id, type, x, y, rot, lvl, state, planned}],
//! "tiles": [[x, y], ...], "stage": [bool] (default: not planned), "staff": {id: char}, "exclude": [char],
//! "order": [char] | null, "stock": [[index, units]] | null, "launch": [x, [ax, ay]], "seeds": [u64],
//! "frames": [seconds] (optional), "rolls": [gold] (optional), "unity_rng": [x, y, z, w] (optional: UnityEngine.Random's
//! state at the launch, read from the game; the rolls after "rolls" are then the game's own draws, helper/rngread.py), "launch_frames": [frame index per worker] (optional),
//! "launch_sets": [launch_frames, ...] (optional: one run per set and seed, in parallel, instead of "launch_frames"),
//! "events": [kind] (optional: only these log entries),
//! "hut_frames": [[frame index, building id]] (optional: a memory trace's own Gatherer's Hut launches, each in that frame
//! as "launch_frames" for the crew; a hut's worker is worker crew + its place among "huts"),
//! "paths": bool (optional),
//! "fps": f, "frame_dt": f (every frame exactly this long: a fixed frame time), "frame_jitter": f, "frame_double": f, "frame_triple": f, "grid_walls": bool, "exact_f32": bool
//! (optional field options)}]}.
//! Result: {"cases": [{"crew": [char], "huts": [{"id", "char", "worker"}] (the Gatherer's Huts that can send a worker out),
//! "clock0", "held": [units per index], "runs": [{"seed", "log": [[kind, ...]],
//! "bounces", "took", "bp", "gold", "wall_bounces", "duration", "ends", "wb", "wt", "paths"}]}]}; log entries are
//! harvest_sim.run_py's tuples: ["launch", t, w, speed], ["hit", t, w, s], ["at", t, w, s, x, y], ["dir", t, w, s, dx, dy]
//! (the direction after the bounce), ["complete", t, s],
//! ["take", t, w, s, units, bounce], ["fort", t, w, fortress, target, points], ["gold", t, w, s, gold],
//! ["inside", t, w, s, x, y]; with "town": ["tick", t, n], ["htake", t, harvester, tile, units, left], ["regrow", t, tile, now].
//!
//! "town" (optional): {"secs": town seconds from the save to the launch, "offline": the reload's idle credit among them,
//! "phase": the world clock's progress at the first frame (null: drawn per seed), "prev_dt": the frame before's dt}:
//! the town ticks during the harvest (towntick.rs) from the save's timers projected to the launch; without "stock" the
//! projected stock is the launch stock. Each run then also gives "ttook" (per tile, harvester takes), "regrown", "ticks".

use bxp_engine::geometry::{tkey, Bld, Tiles};
use bxp_engine::harvest::{self as hs, TraceEv};
use bxp_engine::town::Town;
use rayon::prelude::*;
use serde_json::{json, Value};

/// Every log entry kind ev_json writes, and the one a TraceEv code gives.
const EV_KINDS: [&str; 12] =
    ["launch", "hit", "at", "complete", "take", "fort", "gold", "inside", "dir", "tick", "htake", "regrow"];

fn ev_name(kind: u8) -> &'static str {
    EV_KINDS.get(kind as usize).copied().unwrap_or("inside")
}

pub(crate) fn ev_json(e: &TraceEv) -> Value {
    match e.kind {
        0 => json!(["launch", e.t, e.w, e.a]),
        1 => json!(["hit", e.t, e.w, e.s]),
        2 => json!(["at", e.t, e.w, e.s, e.a, e.b]),
        3 => json!(["complete", e.t, e.s]),
        4 => json!(["take", e.t, e.w, e.s, e.a as i64, e.b as i64]),
        5 => json!(["fort", e.t, e.w, e.s, e.a as i64, e.b as i64]),
        6 => json!(["gold", e.t, e.w, e.s, e.a as i64]),
        8 => json!(["dir", e.t, e.w, e.s, e.a, e.b]),
        9 => json!(["tick", e.t, e.a as i64]),
        10 => json!(["htake", e.t, e.w, e.s, e.a as i64, e.b as i64]),
        11 => json!(["regrow", e.t, e.s, e.a as i64]),
        _ => json!(["inside", e.t, e.w, e.s, e.a, e.b]),
    }
}

fn strs(v: &Value) -> Vec<String> {
    v.as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default()
}

pub fn cmd_trace(args: &[String]) -> i32 {
    let gd = super::game_data();
    let req = super::read_json(super::opt(args, "--request").expect("--request FILE"));
    let mut out = Vec::new();
    for c in req["cases"].as_array().expect("cases") {
        let save = match &c["save"] {
            Value::String(p) => super::read_json(&super::repo().join(p).to_string_lossy()),
            v => v.clone(),
        };
        let town = Town::from_value(save).expect("save");
        let l: Vec<Bld> = c["buildings"].as_array().expect("buildings").iter().map(|b| super::bld_of(b, None)).collect();
        let mut tiles = Tiles::default();
        for t in c["tiles"].as_array().expect("tiles") {
            tiles.insert(tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap()));
        }
        let stage: Vec<bool> = match c["stage"].as_array() {
            Some(a) => a.iter().map(|x| x.as_bool().unwrap_or(false)).collect(),
            None => l.iter().map(|b| !b.planned).collect(),
        };
        let staff: std::collections::BTreeMap<i64, String> = c["staff"]
            .as_object()
            .map(|o| o.iter().map(|(k, v)| (k.parse().unwrap(), v.as_str().unwrap_or("").to_string())).collect())
            .unwrap_or_default();
        let fo = hs::FieldOpts {
            fly_huts: true,   // as bxp forecast: a hut's worker flies (by its timer, or by the trace's own hut_frames)
            staff: Some(staff),
            fps: c["fps"].as_f64(),
            frame_dt: c["frame_dt"].as_f64(),
            physics_t0: c["physics_t0"].as_f64(),
            frame_jitter: c["frame_jitter"].as_f64(),
            frame_double: c["frame_double"].as_f64(),
            frame_triple: c["frame_triple"].as_f64(),
            grid_walls: c["grid_walls"].as_bool().unwrap_or(false),
            exact_f32: c["exact_f32"].as_bool().unwrap_or(false),
            ..Default::default()
        };
        let field = hs::Field::new(&gd, &l, &tiles, &town, Some(stage.clone()), &fo);
        let order = c["order"].as_array().map(|_| strs(&c["order"]));
        let crew = hs::crew_from_save(&town, &strs(&c["exclude"]), order.as_deref());
        let (ce, sm) = hs::town_bonuses(&gd, &l, Some(&stage));
        let stock: Option<hs::Stock> =
            c["stock"].as_array().map(|a| a.iter().map(|p| (p[0].as_u64().unwrap() as usize, p[1].as_f64().unwrap())).collect());
        let mut stock = stock;
        // the town's takes still in flight to the tally at the launch (towntick::IN_FLIGHT_TICKS): logged as "htake" at
        // t = -1 (before the launch), (harvester, tile, units)
        let mut late: Vec<(usize, usize, i32)> = Vec::new();
        let town_tick = c.get("town").filter(|v| v.is_object()).map(|tv| {
            let plan = bxp_engine::towntick::idle_plan(&gd, &l, &town, Some(&stage), fo.staff.as_ref().unwrap());
            let mut st = bxp_engine::towntick::TownTimers::from_save(&plan, &l, &town);
            let secs = tv["secs"].as_f64().unwrap_or(0.0) as i64;
            let offline = tv["offline"].as_f64().unwrap_or(0.0) as i64;
            // a hut that goes out shortly before the launch is played by the run (pre_ticks), unless the stock is given:
            // that is the launch's own
            let mut pre = 0;
            if stock.is_none() {
                (_, late, pre) = bxp_engine::towntick::project_to_launch(&plan, &mut st, secs, offline.min(secs));
                stock = Some(plan.tiles.iter().map(|t| (t.i, st.held[t.i] as f64)).collect());
            } else {
                late = bxp_engine::towntick::project_in_flight(&plan, &mut st, secs, offline.min(secs)).1;
            }
            hs::TickPack { timer: st.timer, plan, phase: tv["phase"].as_f64(), prev_dt: tv["prev_dt"].as_f64().unwrap_or(1.0 / 240.0), pre_ticks: pre }
        });
        let mut p = hs::pack(&field, &crew, stock.as_ref(), ce, sm);
        p.tick = town_tick.map(std::sync::Arc::new);
        let (lx, [ax, ay]) = super::lxy(&c["launch"]);
        let want_paths = c["paths"].as_bool().unwrap_or(false);
        let frames: Vec<f64> = c["frames"].as_array().map(|a| a.iter().filter_map(|x| x.as_f64()).collect()).unwrap_or_default();
        let rolls: Vec<i64> = c["rolls"].as_array().map(|a| a.iter().filter_map(|x| x.as_i64()).collect()).unwrap_or_default();
        let unity_rng = super::unity_state(&c["unity_rng"]);
        // a bad entry would move every later worker onto another frame: refused, not skipped
        let frame_set = |v: &Value| -> Option<Vec<usize>> {
            v.as_array().map(|a| a.iter().map(|x| x.as_u64().expect("launch_frames: non-negative integers") as usize).collect())
        };
        let launch_sets: Vec<Vec<usize>> = match c["launch_sets"].as_array() {
            Some(a) => a.iter().map(|s| frame_set(s).expect("launch_sets: lists of frames")).collect(),
            None => vec![frame_set(&c["launch_frames"]).unwrap_or_default()],
        };
        // "events": the log entries wanted (a name that is none of them is refused: it would silently give nothing)
        let events: Option<Vec<String>> = c["events"].as_array().map(|_| strs(&c["events"]));
        for k in events.iter().flatten() {
            assert!(EV_KINDS.contains(&k.as_str()), "events: unknown kind {k}");
        }
        // a trace's hut launches: (frame, index into the pack's huts), a building that is none of them refused
        let mut hut_frames: Vec<(usize, usize)> = c["hut_frames"]
            .as_array()
            .map(|a| {
                a.iter()
                    .map(|e| {
                        let id = e[1].as_i64().expect("hut_frames: [frame, building id]");
                        let q = p.huts.iter().position(|h| l[h.i].id == id).unwrap_or_else(|| panic!("hut_frames: #{id} is no staffed Gatherer's Hut with a direction"));
                        (e[0].as_u64().expect("hut_frames: [frame, building id]") as usize, q)
                    })
                    .collect()
            })
            .unwrap_or_default();
        hut_frames.sort();
        // [frame, building index, units held, the units the K line itself rose by in a clean sample (optional, else 0)]
        let alive_force: Vec<(usize, usize, i32, i32)> = c["alive_force"]
            .as_array()
            .map(|a| {
                a.iter()
                    .map(|e| {
                        (e[0].as_u64().unwrap() as usize, e[1].as_u64().unwrap() as usize, e[2].as_i64().unwrap() as i32,
                         e.get(3).and_then(|v| v.as_i64()).unwrap_or(0).max(0) as i32)
                    })
                    .collect()
            })
            .unwrap_or_default();
        let seeds: Vec<u64> =
            c["seeds"].as_array().map(|a| a.iter().filter_map(|x| x.as_u64()).collect()).unwrap_or_else(|| vec![0]);
        let jobs: Vec<(u64, &Vec<usize>)> = seeds.iter().flat_map(|&s| launch_sets.iter().map(move |l| (s, l))).collect();
        let runs: Vec<Value> = jobs
            .par_iter()
            .map(|&(seed, set)| {
                let mut sc = hs::RunScratch::default();
                sc.frames = frames.clone();
                sc.rolls = rolls.clone();
                sc.unity_rng = unity_rng;
                sc.launch_frames = set.clone();
                sc.alive_force = alive_force.clone();
                sc.hut_frames = hut_frames.clone();
                sc.end_frame = c["end_frame"].as_u64().map(|e| e as usize);
                sc.log = Some(Vec::new());
                let r = hs::run_full(&p, lx, ax, ay, seed, want_paths, None, &mut sc, None, None);
                let pre = late.iter().map(|&(h, tile, units)| hs::TraceEv { kind: 10, t: -1.0, w: h as i32, s: tile as i32, a: units as f64, b: -1.0 });
                let log: Vec<Value> = pre
                    .chain(sc.log.as_ref().unwrap().iter().copied())
                    .filter(|e| events.as_ref().is_none_or(|k| k.iter().any(|n| n == ev_name(e.kind))))
                    .map(|e| ev_json(&e))
                    .collect();
                json!({"seed": seed, "log": log, "bounces": r.bounces, "took": r.took, "bp": r.bp, "gold": r.gold,
                       "wall_bounces": r.wall_bounces, "duration": r.duration, "ends": r.ends, "wb": r.wb, "wt": r.wt,
                       "paths": r.paths, "ttook": r.ttook, "regrown": r.regrown, "ticks": r.ticks,
                       "huts": r.huts.iter().map(|h| json!({"id": l[h.i].id, "t": h.t, "bounces": h.bounces, "took": h.took, "end": h.end})).collect::<Vec<_>>(),
                       "unity_draws": sc.unity_draws})
            })
            .collect();
        let huts: Vec<Value> =
            p.huts.iter().enumerate().map(|(q, h)| json!({"id": l[h.i].id, "char": h.ch, "worker": crew.len() + q})).collect();
        out.push(json!({"crew": crew.iter().map(|w| w.ch.clone()).collect::<Vec<_>>(), "huts": huts, "clock0": p.clock0, "held": p.held,
                        "need": p.need, "walls": field.walls, "runs": runs}));
    }
    super::out_or_print(args, &json!({"cases": out}).to_string());
    0
}
