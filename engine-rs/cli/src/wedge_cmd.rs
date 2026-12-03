//! `bxp wedge`: the slots of a town, the wedges its launch makes, and a launch scan for wedges on a chosen building
//! (engine/src/wedge.rs, notes/wedge.md). The balls move in f32 as the game moves them (exact_f32) unless --f64.
//!
//!   bxp wedge [--save S] [--layout PLAN]                  slots, and the save's launch over the scripted spread
//!   bxp wedge --x X --deg D [--runs N] [--half-deg H]     one launch over the spread (N runs, default 32, +-0.05 deg)
//!   bxp wedge --scan [--target ID] [--step-tiles 0.05] [--step-deg 0.1] [--top 10]
//!                                                        every launch on the grid, one exact run each; the launches
//!                                                        whose wedges hit the target (default: any building that
//!                                                        pays per hit) most, each checked over the spread
//!   --order A,B,...  the worker order (default the save's); --json for the numbers.

use super::{has, load_town, opt, opt_or, pf, plan_layout, score_opts};
use bxp_engine::harvest::RunScratch;
use bxp_engine::layout as lay;
use bxp_engine::sim::{launch_range, AIM_MAX_DEG, AIM_MIN_DEG};
use bxp_engine::town::Launch;
use bxp_engine::wedge::{probe, setup, spread_aim, Setup, Side, Wedge};
use rayon::prelude::*;
use serde_json::{json, Value};
use std::time::Instant;

struct Spread {
    runs: usize,
    wedged: usize,
    hits: Vec<f64>,
    value: f64,
    value_wedged: f64,
    value_clear: f64,
    wedge_secs: f64,
    gold: f64,
    bp: f64,
    /// mean hits per building over the runs (wedged or not)
    all_hits: Vec<f64>,
    examples: Vec<Wedge>,
}

fn spread(s: &Setup, lx: f64, deg: f64, n: usize, half: f64, target: &[usize]) -> Spread {
    let res: Vec<(f64, Vec<Wedge>, f64, f64, Vec<i32>)> = (0..n)
        .into_par_iter()
        .map(|k| {
            let mut sc = RunScratch::default();
            let (r, w) = probe(&s.pack, lx, spread_aim(deg, k, n, half), k as u64, &s.stock, k as i64 + 1, &mut sc);
            (s.value(&r), w, r.gold as f64, r.bp.iter().map(|v| *v as f64).sum::<f64>(), r.bounces.clone())
        })
        .collect();
    let nb = s.field.n;
    let mut out = Spread { runs: n, wedged: 0, hits: vec![0.0; nb], value: 0.0, value_wedged: 0.0, value_clear: 0.0, wedge_secs: 0.0, gold: 0.0, bp: 0.0, all_hits: vec![0.0; nb], examples: vec![] };
    let mut nw = 0usize;
    for (v, ws, g, bp, bo) in &res {
        for i in 0..nb {
            out.all_hits[i] += bo[i] as f64 / n as f64;
        }
        out.value += v / n as f64;
        out.gold += g / n as f64;
        out.bp += bp / n as f64;
        let on: Vec<&Wedge> = ws.iter().filter(|w| target.is_empty() || target.iter().any(|t| w.hits_on(*t) > 0)).collect();
        if on.is_empty() {
            out.value_clear += v;
        } else {
            out.wedged += 1;
            out.value_wedged += v;
            nw += 1;
            if out.examples.len() < 2 {
                out.examples.push(on[0].clone());
            }
        }
        for w in ws {
            out.wedge_secs += (w.t1 - w.t0) / n as f64;
            for &(i, h) in &w.hits {
                out.hits[i] += h as f64 / n as f64;
            }
        }
    }
    if nw > 0 {
        out.value_wedged /= nw as f64;
    }
    if n > nw {
        out.value_clear /= (n - nw) as f64;
    }
    out
}

fn name(s: &Setup, i: usize) -> String {
    format!("{} (#{})", s.field.name[i], i)
}

fn spread_json(s: &Setup, sp: &Spread) -> Value {
    let hits: Vec<Value> = (0..s.field.n)
        .filter(|&i| sp.hits[i] > 0.0)
        .map(|i| json!({"i": i, "name": s.field.name[i], "payer": s.payer(i), "hits": sp.hits[i]}))
        .collect();
    json!({"runs": sp.runs, "wedged": sp.wedged, "share": sp.wedged as f64 / sp.runs as f64, "value": sp.value,
           "valueWedged": sp.value_wedged, "gold": sp.gold, "bp": sp.bp, "valueClear": sp.value_clear, "wedgeSecs": sp.wedge_secs, "wedgeHits": hits, "hits": sp.all_hits,
           "examples": sp.examples.iter().map(|w| json!({"worker": w.worker, "t0": w.t0, "t1": w.t1, "legs": w.legs,
               "hits": w.hits.iter().map(|h| json!([s.field.name[h.0], h.1])).collect::<Vec<_>>()})).collect::<Vec<_>>()})
}

fn print_spread(s: &Setup, label: &str, sp: &Spread) {
    println!(
        "{label}: wedged in {} of {} runs ({:.0} %); value {:.1} per harvest (gold {:.1}, build points {:.1}; wedged runs {:.1}, others {:.1}); {:.2} s in wedges per run",
        sp.wedged,
        sp.runs,
        100.0 * sp.wedged as f64 / sp.runs as f64,
        sp.value,
        sp.gold,
        sp.bp,
        sp.value_wedged,
        sp.value_clear,
        sp.wedge_secs
    );
    for i in 0..s.field.n {
        if sp.hits[i] > 0.0 {
            let p = s.payer(i);
            println!("    {}: {:.1} wedge hits per run, {:.1} in all{}", name(s, i), sp.hits[i], sp.all_hits[i], if p.is_empty() { String::new() } else { format!(" ({p})") });
        }
    }
    let pay: Vec<String> = (0..s.field.n)
        .filter(|&i| sp.hits[i] == 0.0 && sp.all_hits[i] > 0.0 && !s.payer(i).is_empty() && s.payer(i) != "resource")
        .map(|i| format!("{} {:.1}", s.field.name[i], sp.all_hits[i]))
        .collect();
    if !pay.is_empty() {
        println!("    other per-hit payers, hits per run: {}", pay.join(", "));
    }
    for w in &sp.examples {
        let h: Vec<String> = w.hits.iter().map(|h| format!("{} {}", s.field.name[h.0], h.1)).collect();
        println!("    e.g. worker {} at {:.2}-{:.2} s, {} legs: {}", w.worker, w.t0, w.t1, w.legs, h.join(", "));
    }
}

pub fn cmd_wedge(args: &[String]) -> i32 {
    let gd = super::game_data();
    let (town, _) = load_town(args);
    let mut o = score_opts(args, &town);
    if let Some(ord) = opt(args, "--order") {
        let mut l = o.launch.clone().unwrap();
        l.order = Some(ord.split(',').map(String::from).collect());
        o.launch = Some(l);
    }
    let ctx = lay::ctx_for(gd, town, &o);
    let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
    let build_all = b.l.iter().any(|x| x.planned);
    let launch: Launch = ctx.launch.clone();
    let s = setup(&ctx, &b.l, &b.tiles, &launch, build_all, !has(args, "--f64"));
    let json_out = has(args, "--json");
    let runs = pf(opt_or(args, "--runs", "32")) as usize;
    let half = pf(opt_or(args, "--half-deg", "0.05"));
    let target: Vec<usize> = match opt(args, "--target") {
        Some(t) => {
            let id: i64 = t.parse().unwrap();
            b.l.iter().position(|x| x.id == id).into_iter().collect()
        }
        None => vec![],
    };
    let mut out = json!({});
    // ---- the slots
    let mut slots_j = Vec::new();
    for sl in &s.slots {
        let cells: Vec<Value> = sl.cells.iter().map(|((x, y), f)| json!({"cell": [x, y], "face": f.map(|i| s.field.name[i].clone()),
            "payer": f.map(|i| s.payer(i)).unwrap_or("")})).collect();
        slots_j.push(json!({"side": if sl.side == Side::Left { "left" } else { "bottom" }, "chunk": [sl.chunk.0, sl.chunk.1],
                            "gap": [sl.gap.0, sl.gap.1], "cells": cells}));
        if !json_out {
            let along: Vec<String> = sl
                .cells
                .iter()
                .map(|((x, y), f)| {
                    let c = if sl.side == Side::Left { y } else { x };
                    match f {
                        Some(i) => {
                            let p = s.payer(*i);
                            format!("{c} {}{}", s.field.name[*i], if p.is_empty() { String::new() } else { format!(" [{p}]") })
                        }
                        None => format!("{c} -"),
                    }
                })
                .collect();
            println!(
                "slot {} of chunk ({}, {}), {} {:.4}-{:.4}: {}",
                if sl.side == Side::Left { "left" } else { "under" },
                sl.chunk.0,
                sl.chunk.1,
                if sl.side == Side::Left { "x" } else { "y" },
                sl.gap.0,
                sl.gap.1,
                along.join(", ")
            );
        }
    }
    out["slots"] = Value::Array(slots_j);
    let deg0 = launch.aim[1].atan2(launch.aim[0]).to_degrees();
    let (lx, deg) = match (opt(args, "--x"), opt(args, "--deg")) {
        (Some(x), Some(d)) => (pf(x), pf(d)),
        _ => (launch.x, deg0),
    };
    if has(args, "--best") {
        // the best launch by value over the scripted spread (grid-runs aims each), wedge or not; the top ones checked
        // with --runs
        let step_t = pf(opt_or(args, "--step-tiles", "0.25"));
        let step_d = pf(opt_or(args, "--step-deg", "0.5"));
        let gr = pf(opt_or(args, "--grid-runs", "8")) as usize;
        let top = pf(opt_or(args, "--top", "5")) as usize;
        let xr = launch_range(&b.tiles);
        let mut grid = Vec::new();
        let mut x = xr.0;
        while x <= xr.1 + 1e-9 {
            let mut d = AIM_MIN_DEG;
            while d <= AIM_MAX_DEG + 1e-9 {
                grid.push((x, d));
                d += step_d;
            }
            x += step_t * bxp_engine::harvest::TILE;
        }
        let t0 = Instant::now();
        let all: Vec<(f64, f64, f64, bool)> = grid
            .par_iter()
            .map_init(RunScratch::default, |sc, &(x, d)| {
                let mut v = 0.0;
                let mut wedged = false;
                for k in 0..gr {
                    let (r, w) = probe(&s.pack, x, spread_aim(d, k, gr, half), k as u64, &s.stock, k as i64 + 1, sc);
                    v += s.value(&r) / gr as f64;
                    wedged |= !w.is_empty();
                }
                (x, d, v, wedged)
            })
            .collect();
        // --no-wedge: only launches none of whose grid runs wedges a worker
        let nw = has(args, "--no-wedge");
        let mut vals: Vec<(f64, f64, f64)> = all.iter().filter(|q| !nw || !q.3).map(|q| (q.0, q.1, q.2)).collect();
        vals.sort_by(|a, b| b.2.partial_cmp(&a.2).unwrap());
        let wedging = all.iter().filter(|q| q.3).count();
        let secs = t0.elapsed().as_secs_f64();
        if !json_out {
            println!("best{}: {} launches x {} runs in {:.1} s; {} of them wedge a worker in a run", if nw { " (no wedge)" } else { "" }, grid.len(), gr, secs, wedging);
        }
        let mut checks = Vec::new();
        for &(x, d, v) in vals.iter().take(top) {
            let sp = spread(&s, x, d, runs, half, &target);
            if json_out {
                checks.push(json!({"x": x, "deg": d, "gridValue": v, "spread": spread_json(&s, &sp)}));
            } else {
                print_spread(&s, &format!("x {x:.4}, {d:.2} deg (grid value {v:.1})"), &sp);
            }
        }
        out["best"] = json!({"launches": grid.len(), "gridRuns": gr, "secs": secs, "checks": checks});
    } else if !has(args, "--scan") {
        let t0 = Instant::now();
        let sp = spread(&s, lx, deg, runs, half, &target);
        if json_out {
            out["launch"] = json!({"x": lx, "deg": deg, "spread": spread_json(&s, &sp)});
        } else {
            print_spread(&s, &format!("launch x {lx:.4}, {deg:.3} deg, +-{half} deg"), &sp);
            println!("({:.1} s)", t0.elapsed().as_secs_f64());
        }
    } else {
        let step_t = pf(opt_or(args, "--step-tiles", "0.05"));
        let step_d = pf(opt_or(args, "--step-deg", "0.1"));
        let top = pf(opt_or(args, "--top", "10")) as usize;
        let xr = launch_range(&b.tiles);
        let tg: Vec<usize> = if target.is_empty() { s.on_slots().into_iter().filter(|&i| !s.payer(i).is_empty()).collect() } else { target.clone() };
        let mut grid = Vec::new();
        let mut x = xr.0;
        while x <= xr.1 + 1e-9 {
            let mut d = AIM_MIN_DEG;
            while d <= AIM_MAX_DEG + 1e-9 {
                grid.push((x, d));
                d += step_d;
            }
            x += step_t * bxp_engine::harvest::TILE;
        }
        let t0 = Instant::now();
        let found: Vec<(f64, f64, i32, f64, f64)> = grid
            .par_iter()
            .map_init(RunScratch::default, |sc, &(x, d)| {
                let (r, ws) = probe(&s.pack, x, spread_aim(d, 0, 1, 0.0), 0, &s.stock, 1, sc);
                let h: i32 = ws.iter().map(|w| tg.iter().map(|t| w.hits_on(*t)).sum::<i32>()).sum();
                let secs: f64 = ws.iter().map(|w| w.t1 - w.t0).sum();
                (x, d, h, secs, if h > 0 { s.value(&r) } else { 0.0 })
            })
            .filter(|f| f.2 > 0)
            .collect();
        let secs = t0.elapsed().as_secs_f64();
        let mut f = found.clone();
        f.sort_by(|a, b| b.2.cmp(&a.2).then(a.0.partial_cmp(&b.0).unwrap()));
        if !json_out {
            println!(
                "scan: {} launches ({} x {} deg steps) in {:.1} s: {} wedge a worker on {}",
                grid.len(),
                step_t,
                step_d,
                secs,
                found.len(),
                tg.iter().map(|&i| name(&s, i)).collect::<Vec<_>>().join(", ")
            );
        }
        let mut checks = Vec::new();
        // the best by hits, and the best by value, each checked over the scripted spread
        let mut by_v = found.clone();
        by_v.sort_by(|a, b| b.4.partial_cmp(&a.4).unwrap());
        let mut picks: Vec<(f64, f64, i32, f64, f64)> = f.iter().take(top).cloned().collect();
        for c in by_v.iter().take(top) {
            if !picks.iter().any(|p| p.0 == c.0 && p.1 == c.1) {
                picks.push(*c);
            }
        }
        for (x, d, h, ws, v) in picks {
            let sp = spread(&s, x, d, runs, half, &tg);
            if json_out {
                checks.push(json!({"x": x, "deg": d, "exactHits": h, "exactWedgeSecs": ws, "exactValue": v, "spread": spread_json(&s, &sp)}));
            } else {
                print_spread(&s, &format!("x {x:.4}, {d:.2} deg (exact: {h} hits, {ws:.2} s, value {v:.1})"), &sp);
            }
        }
        out["scan"] = json!({"launches": grid.len(), "secs": secs, "found": found.len(), "targets": tg, "checks": checks,
                             "hitsHistogram": f.iter().map(|q| q.2).collect::<Vec<_>>()});
    }
    if json_out {
        super::out_or_print(args, &out.to_string());
    }
    0
}
