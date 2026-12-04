//! `bxp sim`: engine-rs harvests for the Python tools (tools/harvest_sim.py use_rust), so layout.py's check, pocket check,
//! Fortress check and launch report run on the engine the search runs on (they ran on the frozen Python simulator until
//! 4 Dec: 7,262 against 5,338 for one layout, and most of a run's wall time). One JSON object per line on stdin, one answer
//! per line on stdout, until stdin closes.
//!
//! Request: {"key": TEXT, "def": {...} (the first time a key is used), "runs": [{"x", "aim": [ax, ay], "seed", "held": [units
//! per building] | null, "log": bool}]}, or {"score": a `bxp anneal` request's scoring part ({save, opts, values, launch,
//! save_launch, base, tiles}) plus "layout"} -> {"score": engine-rs's score of that layout and launch}. def: {"save": PATH or the decoded save itself, "buildings", "tiles", "stage": [bool], "staff": {id: char},
//! "chars": [char] (the crew, in launch order), "clock_extra", "speed_mult", "fps", "frame_dt", "frame_jitter", "frame_double",
//! "frame_triple"} as `bxp trace`'s, and "mini": {"hut": index, "clock"} for a Gatherer's Hut's run (then "chars" is
//! its one worker; its request may carry "b0": the bounces each building already had). Answer: {"runs": [[bounces, took, bp, gold, wall_bounces, duration, ends, wb, wt, log]]},
//! log as `bxp trace`'s (null unless asked for), or {"error": TEXT}. The last KEEP definitions are kept.

use bxp_engine::geometry::{tkey, Bld, Tiles};
use bxp_engine::harvest as hs;
use bxp_engine::town::Town;
use rayon::prelude::*;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::sync::Arc;

const KEEP: usize = 16;

fn town_of(towns: &mut HashMap<String, Arc<Town>>, d: &Value) -> Arc<Town> {
    if d["save"].is_object() {
        return Arc::new(Town::from_value(d["save"].clone()).expect("save"));
    }
    let path = d["save"].as_str().expect("save").to_string();
    towns
        .entry(path.clone())
        .or_insert_with(|| {
            Arc::new(Town::from_value(super::read_json(&super::repo().join(&path).to_string_lossy())).expect("save"))
        })
        .clone()
}

fn pack_of(gd: &bxp_engine::gamedata::GameData, towns: &mut HashMap<String, Arc<Town>>, d: &Value) -> hs::Pack {
    let town = town_of(towns, d);
    let town = &*town;
    let l: Vec<Bld> = d["buildings"].as_array().expect("buildings").iter().map(|b| super::bld_of(b, None)).collect();
    let mut tiles = Tiles::default();
    for t in d["tiles"].as_array().expect("tiles") {
        tiles.insert(tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap()));
    }
    let stage: Vec<bool> = d["stage"].as_array().expect("stage").iter().map(|x| x.as_bool().unwrap_or(false)).collect();
    let staff: std::collections::BTreeMap<i64, String> = d["staff"]
        .as_object()
        .map(|o| o.iter().map(|(k, v)| (k.parse().unwrap(), v.as_str().unwrap_or("").to_string())).collect())
        .unwrap_or_default();
    let fo = hs::FieldOpts {
        staff: Some(staff),
        fps: d["fps"].as_f64(),
        frame_dt: d["frame_dt"].as_f64(),
        frame_jitter: d["frame_jitter"].as_f64(),
        frame_double: d["frame_double"].as_f64(),
        frame_triple: d["frame_triple"].as_f64(),
        ..Default::default()
    };
    let field = hs::Field::new(gd, &l, &tiles, town, Some(stage), &fo);
    let chars: Vec<String> = d["chars"].as_array().expect("chars").iter().filter_map(|x| x.as_str().map(String::from)).collect();
    let sm = d["speed_mult"].as_f64().unwrap_or(1.0);
    if d["mini"].is_object() {
        let m = &d["mini"];
        let w = bxp_engine::gatherer::worker_of(town, &chars[0]);
        let b0 = vec![0; l.len()];
        let mut p = bxp_engine::gatherer::mini_pack(gd, &field, &l, m["hut"].as_u64().expect("hut") as usize, &w, sm, &b0);
        p.clock0 = m["clock"].as_f64().expect("clock");
        return p;
    }
    let crew: Vec<hs::Worker> =
        hs::crew_from_save(town, &[], Some(&chars)).into_iter().filter(|w| chars.contains(&w.ch)).collect();
    assert_eq!(crew.len(), chars.len(), "the crew asked for is not the save's");
    hs::pack(&field, &crew, None, d["clock_extra"].as_f64().unwrap_or(0.0), sm)
}

pub fn cmd_sim(_args: &[String]) -> i32 {
    let gd = super::game_data();
    let mut towns: HashMap<String, Arc<Town>> = HashMap::new();
    let mut packs: Vec<(String, hs::Pack)> = Vec::new();
    let stdin = std::io::stdin();
    let mut out = std::io::stdout().lock();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { return 0 };
        if line.trim().is_empty() {
            continue;
        }
        let ans = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let rq: Value = serde_json::from_str(&line).expect("a JSON object per line");
            if rq["score"].is_object() {
                let q = &rq["score"];
                let town = town_of(&mut towns, q);
                let launch = super::anneal::launch_of(&q["launch"]);
                let ctx = super::anneal::ctx_of(&gd, &town, q, &q["opts"], &launch);
                let tiles: Tiles =
                    q["tiles"].as_array().expect("tiles").iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
                let (l, base) = (super::anneal::blds_of(&q["layout"]), super::anneal::blds_of(&q["base"]));
                return json!({"score": bxp_engine::score::total_score(&ctx, &l, &tiles, &base, &launch).0});
            }
            let key = rq["key"].as_str().expect("key").to_string();
            if rq["def"].is_object() && !packs.iter().any(|(k, _)| *k == key) {
                let p = pack_of(&gd, &mut towns, &rq["def"]);
                if packs.len() >= KEEP {
                    packs.remove(0);
                }
                packs.push((key.clone(), p));
            }
            let Some(p) = packs.iter_mut().find(|(k, _)| *k == key).map(|(_, p)| p) else { return json!({"error": "unknown key"}) };
            if let Some(b0) = rq["b0"].as_array() {
                p.b0 = b0.iter().map(|x| x.as_i64().unwrap_or(0) as i32).collect();
                assert_eq!(p.b0.len(), p.n, "b0: one count per building");
            }
            let p = &*p;
            let runs: Vec<Value> = rq["runs"]
                .as_array()
                .expect("runs")
                .par_iter()
                .map(|r| {
                    let (lx, ax, ay) = (r["x"].as_f64().unwrap(), r["aim"][0].as_f64().unwrap(), r["aim"][1].as_f64().unwrap());
                    let held: Option<Vec<i32>> =
                        r["held"].as_array().map(|a| a.iter().map(|x| x.as_i64().unwrap_or(0) as i32).collect());
                    let mut sc = hs::RunScratch::default();
                    let log = r["log"].as_bool().unwrap_or(false);
                    if log {
                        sc.log = Some(Vec::new());
                    }
                    let seed = r["seed"].as_u64().unwrap_or(0);
                    let o = hs::run_full(p, lx, ax, ay, seed, false, held.as_deref(), &mut sc, None, None);
                    let ev: Option<Vec<Value>> = sc.log.as_ref().map(|v| v.iter().map(super::trace::ev_json).collect());
                    json!([o.bounces, o.took, o.bp, o.gold, o.wall_bounces, o.duration, o.ends, o.wb, o.wt, ev])
                })
                .collect();
            json!({"runs": runs})
        }))
        .unwrap_or_else(|e| {
            json!({"error": e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default()})
        });
        if writeln!(out, "{ans}").is_err() || out.flush().is_err() {
            return 0;
        }
    }
    0
}
