//! `bxp sim`: engine-rs for the Python tools (tools/harvest_sim.py run_many, layout.py _score_ask): harvests of one town, and the
//! score, relations, values, staffing, launches and hut aims of one layout. It is the only simulator and scorer they have (Python's
//! own was deleted on 4 Dec). One JSON object per line on stdin, one answer per line on stdout, until stdin closes.
//!
//! Request: {"key": TEXT, "def": {...} (the first time a key is used), "runs": [{"x", "aim": [ax, ay], "seed", "held": [units
//! per building] | null, "log": bool}]}, or {"score": a `bxp anneal` request's scoring part ({save, opts, values, launch,
//! save_launch, base, tiles}) plus "layout" and "what" (score_call;
//! default "score" -> {"score": engine-rs's score of that layout and launch})}. def: {"save": PATH or the decoded save itself, "buildings", "tiles", "stage": [bool], "staff": {id: char},
//! "chars": [char] (the crew, in launch order), "clock_extra", "speed_mult", "fps", "frame_dt", "frame_jitter", "frame_double",
//! "frame_triple"} as `bxp trace`'s. Answer: {"runs": [[bounces, took, bp, gold, wall_bounces, duration, ends, wb, wt, log]]},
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
/// Scoring contexts (opts, values, launch) kept between score requests.
const CTXS: usize = 16;

/// The file's stamp (modified time and size): a save rewritten in place is read again, not served from the cache.
fn stamp(path: &str) -> String {
    std::fs::metadata(super::repo().join(path))
        .map(|m| format!("{:?}:{}", m.modified().ok(), m.len()))
        .unwrap_or_default()
}

fn town_of(towns: &mut HashMap<String, Arc<Town>>, d: &Value) -> Arc<Town> {
    if d["save"].is_object() {
        return Arc::new(Town::from_value(d["save"].clone()).expect("save"));
    }
    let path = d["save"].as_str().expect("save").to_string();
    let key = format!("{path}@{}", stamp(&path));
    if towns.len() > KEEP {
        towns.clear();
    }
    towns
        .entry(key)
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
    let crew: Vec<hs::Worker> =
        hs::crew_from_save(town, &[], Some(&chars)).into_iter().filter(|w| chars.contains(&w.ch)).collect();
    assert_eq!(crew.len(), chars.len(), "the crew asked for is not the save's");
    hs::pack(&field, &crew, None, d["clock_extra"].as_f64().unwrap_or(0.0), sm)
}

fn mask_of(m: &[u32]) -> Vec<usize> {
    bxp_engine::bits::bits_of(m)
}

/// layout.py's relations() of one stage, all of it engine-rs's: metrics, reach, economy, the mean harvest.
fn rel_json(r: &bxp_engine::score::Rel) -> Value {
    let mut eco = r.economy.to_json();
    eco["tile_gd"] = json!(r.economy.tile_gd.iter().map(|(g, d)| if g.is_nan() { Value::Null } else { json!([g, d]) }).collect::<Vec<_>>());
    eco["per_src"] = json!(r.economy.per_src.as_ref().map(|m| m.iter().map(|(k, v)| json!([k, v])).collect::<Vec<_>>()));
    eco["per_tile"] = json!(r.economy.per_tile.as_ref().map(|v| v
        .iter()
        .map(|p| json!({"i": p.i, "res": p.res, "regrow_h": p.regrow_h, "draw_h": p.draw_h, "freq_h": p.freq_h, "yield_h": p.yield_h,
            "cap": p.cap, "stock_cap": p.stock_cap, "boost": p.boost, "reached": p.reached, "stock": p.stock, "takers": p.takers}))
        .collect::<Vec<_>>()));
    json!({"metrics": r.metrics, "reach": r.reach.iter().map(|(k, v)| json!([k, v])).collect::<Vec<_>>(), "economy": eco,
           "active": r.active.iter().map(|(k, h)| json!([k, mask_of(h)])).collect::<Vec<_>>(),
           "harvest": r.harvest.as_ref().map(|h| h.to_json()), "dead_n": r.dead_n})
}

/// A score request's answer, by its "what" (default: the score alone).
fn score_call(ctx: &bxp_engine::score::ScoreCtx, q: &Value, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &bxp_engine::town::Launch) -> Value {
    use bxp_engine::{score, sim};
    let ln = |x: &bxp_engine::town::Launch| json!([x.x, x.aim, x.order]);
    match q["what"].as_str().unwrap_or("score") {
        "score" => json!({"score": score::total_score(ctx, l, tiles, base, launch).0}),
        "total" => {
            let (s, r1, r2) = score::total_score(ctx, l, tiles, base, launch);
            json!({"score": s, "r1": rel_json(&r1), "r2": r2.as_ref().map(rel_json)})
        }
        "relations" => {
            let all = q["build_all"].as_bool().unwrap_or(false);
            let no_h = q["no_harvest"].as_bool().unwrap_or(false);
            let v = if q["no_value"].as_bool().unwrap_or(false) { score::VArg::None } else { score::VArg::Derived };
            json!({"r1": rel_json(&score::relations(ctx, l, tiles, all, v, launch, no_h))})
        }
        "values" => {
            let v = score::values(ctx);
            let rows: Vec<Value> = v.1.rows.iter().map(|r| json!({"res": r.res, "need": r.need, "have": r.have, "short": r.short,
                "share": r.share, "income_h": r.income_h, "value": r.value})).collect();
            let (average, min, max, mines) = bxp_engine::economy::gold_range(&ctx.gd, &ctx.town);
            json!({"values": v.0, "why": {"rows": rows, "items": v.1.items, "run_gold_h": v.1.run_gold_h,
                   "gold_range": {"average": average, "min": min, "max": max, "mines": mines}}})
        }
        "pick_staff" => {
            let taken: Vec<String> =
                q["taken"].as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default();
            let (ch, rows) = sim::pick_staff(ctx, l, tiles, launch, &taken);
            json!({"char": ch, "rows": rows})
        }
        "best_launch" => {
            let mut lines: Vec<String> = Vec::new();
            let (b, v, v0) = sim::best_launch(
                ctx,
                l,
                tiles,
                launch,
                q["step_tiles"].as_f64().unwrap_or(0.25),
                q["step_deg"].as_f64().unwrap_or(5.0),
                q["runs"].as_u64().map(|x| x as usize),
                &mut |m| lines.push(m),
            );
            json!({"launch": ln(&b), "value": v, "given": v0, "log": lines})
        }
        "helper_launch" => {
            let h = bxp_engine::helper::helper_launch(ctx, l, tiles, base, launch, q["human"].as_f64());
            json!({"launch": ln(&h.launch), "score": h.score, "given": h.given})
        }
        // the best direction (degrees) and its value per hour for the Gatherer's Hut at layout index "hut" worked by "char"
        "hut_aim" => {
            let gd = &*ctx.gd;
            let hi = q["hut"].as_u64().expect("hut") as usize;
            let stage: Vec<bool> = l.iter().enumerate().map(|(j, b)| !b.planned || j == hi).collect();
            let field = sim::field_for(ctx, l, tiles, &stage, launch);
            let sm = hs::town_bonuses(gd, l, Some(&stage)).1;
            // the stock the hut's runs start from: a planned hut's with every planned building built, kept to its stage (the
            // deleted gatherer_hut.py's stock_model(L, tiles, stage)); a built hut's with the planned ones left out
            let sp: Vec<_> = if l[hi].planned {
                sim::stock_model(ctx, l, tiles, true).into_iter().filter(|p| stage[p.0]).collect()
            } else {
                sim::stock_model(ctx, l, tiles, false)
            };
            let w = bxp_engine::gatherer::worker_of(&ctx.town, q["char"].as_str().expect("char"));
            let (d, v) = bxp_engine::gatherer::best_aim(ctx, &field, l, hi, &w, &sp, sm, &score::values(ctx).0);
            json!({"deg": d, "value": v})
        }
        // layout.py mixed_starts' "pack" seeds (clusters.rs PackSeq: harvester packs on Iron Fortress clusters, a cluster
        // as their fallback): "n" starts in turn, each {"pos": [[x, y, rot] per building of the layout], "launch", "origin"}
        // or null (the seed starts from the save), with the log lines
        "pack_starts" => {
            let mut lines: Vec<String> = Vec::new();
            let mut seq = bxp_engine::clusters::PackSeq::new(ctx, l, tiles, base, launch);
            if q["no_fort"].as_bool().unwrap_or(false) {
                seq.fort_ok = false;
            }
            let n = q["n"].as_u64().unwrap_or(0) as usize;
            let starts: Vec<Value> = (0..n)
                .map(|_| match seq.next(&mut |m| lines.push(m)) {
                    Some((sl, sln, origin)) => json!({"pos": sl.iter().map(|b| json!([b.x, b.y, b.rot])).collect::<Vec<_>>(), "launch": ln(&sln), "origin": origin}),
                    None => Value::Null,
                })
                .collect();
            json!({"starts": starts, "log": lines})
        }
        // layout.pack_layout (clusters.rs): {"pos", "moved", "left"}, pos null when nothing fits
        "pack_layout" => {
            let fixed: Vec<usize> = q["fixed"].as_array().map(|a| a.iter().filter_map(|x| x.as_u64().map(|v| v as usize)).collect()).unwrap_or_default();
            match bxp_engine::clusters::pack_layout(ctx, l, tiles, q["mode"].as_str().unwrap_or("all"), q["order"].as_str().unwrap_or("near"), &fixed) {
                Some((pl, moved, left)) => json!({"pos": pl.iter().map(|b| json!([b.x, b.y, b.rot])).collect::<Vec<_>>(), "moved": moved, "left": left}),
                None => json!({"pos": null}),
            }
        }
        // the one search's seeds (onesearch.rs): {"seeds": [{"kind", "variant", "hand"}]} for "n" searches
        "one_search_seeds" => {
            // with the request's layout (layout.py sends the save's), the starts only some towns can use are in the list
            // where they fit (onesearch::facts); "force": a kind's name put first (layout.py --force-start)
            let n = q["n"].as_u64().unwrap_or(1) as usize;
            let scripted = q["scripted"].as_bool().unwrap_or(true);
            let facts = if l.is_empty() { bxp_engine::onesearch::Facts::default() } else { bxp_engine::onesearch::facts(ctx, l, tiles) };
            let force = q["force"].as_str().and_then(bxp_engine::onesearch::Kind::named);
            // "strategy": the strategy seeds (true) or the win-rate list (false); absent: onesearch::STRATEGY_SEEDS
            let strategy = q["strategy"].as_bool().unwrap_or(bxp_engine::onesearch::STRATEGY_SEEDS);
            let seeds: Vec<Value> = bxp_engine::onesearch::seeds_with(n, scripted, facts, force, strategy)
                .iter()
                .map(|s| {
                    let (k, v) = s.kind.name();
                    json!({"kind": k, "variant": v, "hand": s.hand, "pocket": s.pocket})
                })
                .collect();
            json!({"seeds": seeds, "strategy": strategy, "facts": {"wellfort": facts.wellfort, "gap": facts.gap}})
        }
        // one harvester-pack recipe (clusters.rs PackSeq::pack): {"start": {"pos", "launch", "origin"} or null}
        "pack_start" => {
            let mut lines: Vec<String> = Vec::new();
            let v = q["variant"].as_u64().unwrap_or(0) as usize;
            let r = bxp_engine::clusters::PackSeq::new(ctx, l, tiles, base, launch).pack(v, &mut |m| lines.push(m));
            json!({"start": r.map(|(sl, sln, origin)| json!({"pos": sl.iter().map(|b| json!([b.x, b.y, b.rot])).collect::<Vec<_>>(), "launch": ln(&sln), "origin": origin})), "log": lines})
        }
        // layout.mixed_starts' "random" seed (clusters.rs random_start): {"pos", "origin"}
        "random_start" => {
            let (rl, origin) = bxp_engine::clusters::random_start(&ctx.gd, l, tiles, q["seed"].as_u64().unwrap_or(1));
            json!({"pos": rl.iter().map(|b| json!([b.x, b.y, b.rot])).collect::<Vec<_>>(), "origin": origin})
        }
        // layout.fortress_start (clusters.rs): {"pos", "launch", "origin"} or null
        "fortress_start" => {
            let mut lines: Vec<String> = Vec::new();
            let v = q["variant"].as_u64().unwrap_or(0) as usize;
            let r = bxp_engine::clusters::fortress_start(ctx, l, tiles, base, launch, v, &mut |m| lines.push(m));
            json!({"start": r.map(|(sl, sln, origin)| json!({"pos": sl.iter().map(|b| json!([b.x, b.y, b.rot])).collect::<Vec<_>>(), "launch": ln(&sln), "origin": origin})), "log": lines})
        }
        w => json!({"error": format!("unknown score request {w}")}),
    }
}

pub fn cmd_sim(_args: &[String]) -> i32 {
    let gd = super::game_data();
    let mut towns: HashMap<String, Arc<Town>> = HashMap::new();
    let mut packs: Vec<(String, hs::Pack)> = Vec::new();
    let mut ctxs: Vec<(String, std::rc::Rc<bxp_engine::score::ScoreCtx>)> = Vec::new();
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
                let launch = super::anneal::launch_of(&q["launch"]);
                // (every call takes its launch; the context itself is the save launch's, so one context serves a grid of launches)
                let ck = json!([q["save"], q["save"].as_str().map(stamp), q["opts"], q["values"], q["save_launch"]]).to_string();
                let ctx = match ctxs.iter().find(|(k, _)| *k == ck) {
                    Some((_, c)) => c.clone(),
                    None => {
                        let town = town_of(&mut towns, q);
                        let c = std::rc::Rc::new(super::anneal::ctx_of(&gd, &town, q, &q["opts"], &super::anneal::launch_of(&q["save_launch"])));
                        if ctxs.len() >= CTXS {
                            ctxs.remove(0);
                        }
                        ctxs.push((ck, c.clone()));
                        c
                    }
                };
                let tiles: Tiles =
                    q["tiles"].as_array().expect("tiles").iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
                let (l, base) = (super::anneal::blds_of(&q["layout"]), super::anneal::blds_of(&q["base"]));
                return score_call(&ctx, q, &l, &tiles, &base, &launch);
            }
            let key = rq["key"].as_str().expect("key").to_string();
            if rq["def"].is_object() && !packs.iter().any(|(k, _)| *k == key) {
                let p = pack_of(&gd, &mut towns, &rq["def"]);
                if packs.len() >= KEEP {
                    packs.remove(0);
                }
                packs.push((key.clone(), p));
            }
            let Some(p) = packs.iter().find(|(k, _)| *k == key).map(|(_, p)| p) else { return json!({"error": "unknown key"}) };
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
            ctxs.clear(); // (a panic can leave a context half changed)
            json!({"error": e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_default()})
        });
        if writeln!(out, "{ans}").is_err() || out.flush().is_err() {
            return 0;
        }
    }
    0
}
