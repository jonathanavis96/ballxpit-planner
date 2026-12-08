//! `bxp collect --request FILE`: what one exact harvest collects against what the town holds, tile by tile.
//!
//! Request: `bxp rescore`'s (save, opts, values, base, tiles, save_launch, items [{layout, launch}]); opts
//! `deterministic` is forced on (the one exact run). Each item is run twice from the same stock at the launch (the
//! score's: opts launch_secs / offline_secs projected on the save's layout, each tile's median otherwise):
//!   "score": the search's own run (the stock only changes by the workers), what the one-run score counts;
//!   "game": the same launch with the town ticking during the flight (towntick.rs: regrowth and the idle harvesters,
//!           the timers as projected to the launch), what the game plays (notes: 05:13 replayed 100 % with the tick).
//! Output {"rows": [{"score": RUN, "game": RUN}]}; RUN: {"by_res": {res: {held, regrown, available, workers, town,
//! left}}, "mines": [{id, hits}], "bp": {got, need, sites: [{id, ty, got, need}]}, "duration", "tiles": [{id, ty, x, y,
//! res, held, regrown, workers, town, left, takes, first_take, last_take, emptied, hits_empty, crossed, class}]}.
//! class (tiles holding stock after the harvest): "never reached" (no worker touched it; `crossed`: a ray passed its
//! cell), "reached when empty" (touched only while it held nothing, regrew after), "harvest ended first" (taken from
//! and still holding stock when the clock ended every worker), "regrew after its last take" (emptied, then regrew).
//! Each row also has "timeline" (the one-run score's own harvest, sim::harvest_fn's pack: the town ticking in flight
//! when the request's opts have launch_secs and tick_in_flight; traced): what the harvest has done by 5, 10, 20, 40 and 60 s and
//! by its end (units taken per resource, build points, tiles first taken from, distance the crew has travelled), and per
//! worker its launch, launch speed, when it reached top speed, and how it ended: "clock", or "left" (out of the town:
//! when, the last thing it bounced on, where it went out). `left` workers and their lost seconds are summed.

use crate::anneal::{blds_of, ctx_of, launch_of};
use crate::{game_data, opt, read_json};
use bxp_engine::geometry::{tkey, town_from_save, Bld, Tiles};
use bxp_engine::harvest::{self as hs, RunScratch, Seen};
use bxp_engine::sim::{field_for, score_launches, stage_crew, stage_mask, stage_of, stock_model};
use bxp_engine::town::Town;
use bxp_engine::towntick;
use rayon::prelude::*;
use serde_json::{json, Value};
use indexmap::IndexMap;
use std::collections::HashMap;
use std::sync::Arc;

struct Tile {
    takes: i32,
    first_take: f64,
    last_take: f64,
    emptied: bool,
    hits_empty: i32,
    last_regrow: f64,
}

fn run_json(l: &[Bld], field: &hs::Field, p: &hs::Pack, held: &[i32], r: &hs::RunResult, log: &[hs::TraceEv], seen: &Seen) -> Value {
    let n = field.n;
    let mut st: Vec<Tile> = (0..n).map(|_| Tile { takes: 0, first_take: -1.0, last_take: -1.0, emptied: false, hits_empty: 0, last_regrow: -1.0 }).collect();
    let mut cur: Vec<i32> = held.to_vec();
    for e in log {
        let s = e.s;
        if s < 0 || s as usize >= n {
            continue;
        }
        let j = s as usize;
        match e.kind {
            1 if field.res[j].is_some() && cur[j] <= 0 => st[j].hits_empty += 1,
            4 => {
                cur[j] -= e.a as i32;
                st[j].takes += 1;
                if st[j].first_take < 0.0 {
                    st[j].first_take = e.t;
                }
                st[j].last_take = e.t;
            }
            10 => cur[j] = e.b as i32,
            11 => {
                cur[j] = e.a as i32;
                st[j].last_regrow = e.t;
            }
            _ => {}
        }
        if field.res[j].is_some() && cur[j] <= 0 && matches!(e.kind, 4 | 10) {
            st[j].emptied = true;
        }
    }
    // cells of each building (the grid's owner), and whether a ray examined (or a pickup looked up) one of them
    let mut crossed = vec![false; n];
    for (c, &g) in p.grid.iter().enumerate() {
        if g >= 0 && (g as usize) < n && (seen.ray.get(c) == Some(&1) || seen.pick.get(c) == Some(&1)) {
            crossed[g as usize] = true;
        }
    }
    let regrown = |i: usize| r.regrown.get(i).copied().unwrap_or(0);
    let ttook = |i: usize| r.ttook.get(i).copied().unwrap_or(0);
    let mut by_res: serde_json::Map<String, Value> = serde_json::Map::new();
    let mut tiles = Vec::new();
    for i in 0..n {
        let Some(res) = field.res[i].as_ref() else { continue };
        if res == "kGold" {
            continue;
        }
        let left = held[i] + regrown(i) - r.took[i] - ttook(i);
        let e = by_res.entry(res.clone()).or_insert_with(|| json!({"held": 0, "regrown": 0, "available": 0, "workers": 0, "town": 0, "left": 0}));
        for (k, v) in [("held", held[i]), ("regrown", regrown(i)), ("available", held[i] + regrown(i)), ("workers", r.took[i]), ("town", ttook(i)), ("left", left)] {
            e[k] = json!(e[k].as_i64().unwrap_or(0) + v as i64);
        }
        let t = &st[i];
        let class = if left <= 0 {
            "empty"
        } else if t.takes == 0 && t.hits_empty == 0 {
            "never reached"
        } else if t.takes == 0 {
            "reached when empty"
        } else if t.emptied && t.last_regrow > t.last_take {
            "regrew after its last take"
        } else {
            "harvest ended first"
        };
        tiles.push(json!({"id": l[i].id, "ty": l[i].ty, "x": l[i].x, "y": l[i].y, "res": res, "held": held[i], "regrown": regrown(i),
            "workers": r.took[i], "town": ttook(i), "left": left, "takes": t.takes, "first_take": t.first_take, "last_take": t.last_take,
            "emptied": t.emptied, "hits_empty": t.hits_empty, "crossed": crossed[i], "class": class}));
    }
    let mines: Vec<Value> = (0..n).filter(|&i| l[i].ty == "kGoldMine").map(|i| json!({"id": l[i].id, "hits": r.bounces[i]})).collect();
    let sites: Vec<Value> = (0..n)
        .filter(|&i| p.need.get(i).copied().unwrap_or(0) > 0)
        .map(|i| json!({"id": l[i].id, "ty": l[i].ty, "state": l[i].state, "got": r.bp.get(i).copied().unwrap_or(0), "need": p.need[i]}))
        .collect();
    let got: i64 = sites.iter().map(|s| s["got"].as_i64().unwrap_or(0).min(s["need"].as_i64().unwrap_or(0))).sum();
    let need: i64 = sites.iter().map(|s| s["need"].as_i64().unwrap_or(0)).sum();
    // pace: each worker's flight (launch to its end), building hits (kind 1), every bounce walls included (kind 2)
    let nw = r.ends.len();
    let mut t_launch = vec![0.0f64; nw];
    let (mut hits, mut bounces, mut takes) = (0i64, 0i64, 0i64);
    // path crossings per building cell and per empty cell: each straight leg between two bounces, sampled every 0.05
    let mut last_at: Vec<Option<(f64, f64)>> = vec![None; nw];
    let mut cross: HashMap<(i64, i64), i64> = HashMap::new();
    let tile = bxp_engine::decode::TILE;
    for e in log {
        let w = e.w;
        match e.kind {
            0 if w >= 0 && (w as usize) < nw => t_launch[w as usize] = e.t,
            1 => hits += 1,
            4 => takes += 1,
            2 if w >= 0 && (w as usize) < nw => {
                bounces += 1;
                let w = w as usize;
                if let Some((x0, y0)) = last_at[w] {
                    let (dx, dy) = (e.a - x0, e.b - y0);
                    let len = (dx * dx + dy * dy).sqrt();
                    let steps = ((len / (tile * 0.25)).ceil() as i64).max(1);
                    let mut prev = (i64::MIN, i64::MIN);
                    for k in 0..=steps {
                        let f = k as f64 / steps as f64;
                        let c = (((x0 + dx * f) / tile + 0.5).floor() as i64, ((y0 + dy * f) / tile + 0.5).floor() as i64);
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
    let flight: f64 = (0..nw).map(|k| (r.ends[k].abs() - t_launch[k]).max(0.0)).sum();
    let mut cells: Vec<(i64, i64, i64)> = cross.into_iter().map(|((x, y), c)| (x, y, c)).collect();
    cells.sort_by(|a, b| b.2.cmp(&a.2));
    json!({"by_res": by_res, "mines": mines, "gold": r.gold, "bp": {"got": got, "need": need, "sites": sites}, "duration": r.duration,
           "ends": r.ends, "tiles": tiles,
           "pace": {"worker_secs": flight, "hits": hits, "bounces": bounces, "takes": takes,
                    "hits_per_s": hits as f64 / flight.max(1e-9), "secs_per_hit": flight / (hits.max(1) as f64),
                    "bounces_per_s": bounces as f64 / flight.max(1e-9), "returned": r.ends.iter().filter(|e| **e < 0.0).count()},
           "cross": cells.iter().take(400).map(|c| json!([c.0, c.1, c.2])).collect::<Vec<_>>()})
}

/// The marks of the timeline (seconds from the first launch); the harvest's end is added after them.
const MARKS: [f64; 5] = [5.0, 10.0, 20.0, 40.0, 60.0];

/// "timeline" of one traced run (run_full with trace and events): see the module's header.
fn timeline_json(gd: &bxp_engine::gamedata::GameData, l: &[Bld], field: &hs::Field, p: &hs::Pack, held: &[i32], r: &hs::RunResult, ev: &[hs::RunEvent]) -> Value {
    let n = field.n;
    let mut marks: Vec<f64> = MARKS.iter().copied().filter(|m| *m < r.duration).collect();
    marks.push(r.duration);
    let nm = marks.len();
    let slot = |t: f64| marks.iter().position(|m| t <= *m + 1e-9).unwrap_or(nm - 1);
    let mut taken: IndexMap<String, Vec<f64>> = IndexMap::new();
    let mut held_res: IndexMap<String, i64> = IndexMap::new();
    for i in 0..n {
        if let Some(res) = field.res[i].as_ref().filter(|x| x.as_str() != "kGold") {
            *held_res.entry(res.clone()).or_insert(0) += held[i].max(0) as i64;
            taken.entry(res.clone()).or_insert_with(|| vec![0.0; nm]);
        }
    }
    let (mut bp, mut tiles, mut path) = (vec![0.0f64; nm], vec![0.0f64; nm], vec![0.0f64; nm]);
    let mut bp_by = vec![0.0f64; n];
    let mut first = vec![false; n];
    let nw = r.ends.len();
    let mut t_top: Vec<Option<f64>> = vec![None; nw];
    let mut last_shape: Vec<i32> = vec![hs::EMPTY; nw];
    let mut nb = vec![0i64; nw];
    for &(t, w, s, kind, a) in ev {
        match kind {
            0 if w < nw => {
                nb[w] += 1;
                last_shape[w] = s;
                if t_top[w].is_none() && a >= hs::MAX_SPEED - 1e-6 {
                    t_top[w] = Some(t);
                }
            }
            1 if s >= 0 && (s as usize) < n => {
                let j = s as usize;
                if let Some(res) = field.res[j].as_ref() {
                    if let Some(v) = taken.get_mut(res) {
                        v[slot(t)] += a;
                    }
                }
                if !first[j] {
                    first[j] = true;
                    tiles[slot(t)] += 1.0;
                }
            }
            2 if s >= 0 && (s as usize) < n => {
                // a site takes no more than it still needs (the points past it are lost)
                let j = s as usize;
                let room = (p.need.get(j).copied().unwrap_or(0) as f64 - bp_by[j]).max(0.0);
                let add = a.min(room);
                bp_by[j] += add;
                bp[slot(t)] += add;
            }
            _ => {}
        }
    }
    // when the crew had taken 50, 90, 95 and 99 % of every unit the tiles held at the launch, and when the last build
    // point a site still needed was given (None: not in this harvest): "how much clock does this layout need"
    let held_all: f64 = held_res.values().map(|&v| v as f64).sum();
    let (mut acc, mut k_at) = (0.0f64, 0usize);
    const SHARES: [f64; 4] = [0.5, 0.9, 0.95, 0.99];
    let mut share_t: Vec<Option<f64>> = vec![None; SHARES.len()];
    let mut bp_room: Vec<f64> = (0..n).map(|j| p.need.get(j).copied().unwrap_or(0).max(0) as f64).collect();
    let mut bp_left: f64 = bp_room.iter().sum();
    let mut bp_done: Option<f64> = if bp_left > 0.0 { None } else { Some(0.0) };
    for &(t, _, sh, kind, a) in ev {
        if kind == 1 && sh >= 0 && (sh as usize) < n && field.res[sh as usize].as_ref().is_some_and(|x| x != "kGold") {
            acc += a;
            while k_at < SHARES.len() && held_all > 0.0 && acc >= SHARES[k_at] * held_all - 1e-9 {
                share_t[k_at] = Some(t);
                k_at += 1;
            }
        } else if kind == 2 && sh >= 0 && (sh as usize) < n && bp_done.is_none() {
            let j = sh as usize;
            let add = a.min(bp_room[j]);
            bp_room[j] -= add;
            bp_left -= add;
            if bp_left <= 1e-9 {
                bp_done = Some(t);
            }
        }
    }
    let empty: Vec<Vec<[f64; 3]>> = Vec::new();
    let paths = r.paths.as_ref().unwrap_or(&empty);
    let mut workers = Vec::new();
    let (mut left, mut lost) = (0usize, 0.0f64);
    let tile = bxp_engine::decode::TILE;
    for w in 0..nw {
        let pts = paths.get(w).map(|v| v.as_slice()).unwrap_or(&[]);
        for q in pts.windows(2) {
            let d = ((q[1][0] - q[0][0]).powi(2) + (q[1][1] - q[0][1]).powi(2)).sqrt();
            path[slot(q[1][2])] += d;
        }
        let t0 = pts.first().map(|q| q[2]).unwrap_or(0.0);
        let gone = r.ends[w] < 0.0;
        let t_end = r.ends[w].abs();
        let mut o = json!({"char": p.chars.get(w), "launch": t0, "speed0": p.w_speed.get(w), "top": t_top[w], "bounces": nb[w],
                           "end": if gone { "left" } else { "clock" }, "t_end": t_end});
        if gone {
            left += 1;
            lost += (r.duration - t_end).max(0.0);
            let s = last_shape[w];
            let name = if s >= 0 && (s as usize) < n {
                let b = &l[s as usize];
                format!("{} #{} at ({},{})", gd.name_of(&b.ty), b.id, b.x, b.y)
            } else if s == hs::BOTTOM {
                "the floor".to_string()
            } else {
                "the town wall".to_string()
            };
            o["last"] = json!(name);
            if let Some(q) = pts.last() {
                // where it went out (the bounds check that removed it, harvest.rs: below the launcher's line going down,
                // or past the top, left or right line; the run does not say which test fired, so past two at once a wall
                // is named): the last thing it bounced on can be elsewhere (8 Dec: four workers out through the right
                // board wall read "after the floor"). "the floor" here is that line below the launcher
                o["out"] = json!(if q[0] > p.right {
                    "the right wall"
                } else if q[0] < p.left {
                    "the left wall"
                } else if q[1] > p.top {
                    "the top wall"
                } else {
                    "the floor"
                });
                o["exit"] = json!([q[0], q[1]]);
                o["exit_tile"] = json!([(q[0] / tile).round(), (q[1] / tile).round()]);
            }
        }
        workers.push(o);
    }
    let forts = forts_json(gd, l, field, p, r, ev);
    // the workers held in one place with nothing to gain there (held.rs: what the search's held moves read)
    let held: Vec<Value> = bxp_engine::held::held_stretches(field, p, r, ev)
        .iter()
        .map(|h| {
            let walls: Vec<Value> = h.walls.iter().take(6).map(|&(i, k)| json!({"id": l[i].id, "name": gd.name_of(&l[i].ty), "x": l[i].x, "y": l[i].y, "hits": k})).collect();
            json!({"w": h.w, "char": p.chars.get(h.w), "from": h.from, "to": h.to, "secs": h.secs(), "bounces": h.bounces, "to_end": h.to_end,
                   "cells": h.cells.iter().take(6).collect::<Vec<_>>(), "walls": walls,
                   "entry": h.entry.map(|e| json!({"id": l[e].id, "name": gd.name_of(&l[e].ty), "x": l[e].x, "y": l[e].y}))})
        })
        .collect();
    let cum = |v: &[f64]| {
        let mut acc = 0.0;
        v.iter().map(|x| { acc += x; acc }).collect::<Vec<f64>>()
    };
    let taken_j: serde_json::Map<String, Value> = taken.iter().map(|(k, v)| (k.clone(), json!(cum(v)))).collect();
    let held_j: serde_json::Map<String, Value> = held_res.iter().map(|(k, v)| (k.clone(), json!(v))).collect();
    let need: i64 = p.need.iter().map(|&x| x.max(0) as i64).sum();
    let n_tiles = (0..n).filter(|&i| field.res[i].as_ref().is_some_and(|x| x != "kGold")).count();
    let mut tops: Vec<f64> = t_top.iter().flatten().copied().collect();
    tops.sort_by(|a, b| a.partial_cmp(b).unwrap());
    json!({"marks": marks, "taken": taken_j, "held": held_j, "bp": cum(&bp), "bp_need": need, "tiles": cum(&tiles), "n_tiles": n_tiles,
           "path": cum(&path), "workers": workers, "left": left, "lost_secs": lost, "worker_secs": nw as f64 * r.duration,
           "top_median": if tops.is_empty() { Value::Null } else { json!(tops[tops.len() / 2]) }, "top_never": nw - tops.len(),
           "took": r.took.iter().map(|&x| x as i64).sum::<i64>(), "duration": r.duration,
           "share_t": {"50": share_t[0], "90": share_t[1], "95": share_t[2], "99": share_t[3]}, "bp_done": bp_done,
           // each building's bounces in this run, in layout order: equal to `bxp rescore`'s one.bounces when this is the scored run
           "bounces": r.bounces, "forts": forts, "held_workers": held,
           "held_worker_secs": held.iter().map(|h| h["secs"].as_f64().unwrap_or(0.0)).sum::<f64>()})
}

/// A worker counts as "at" an Iron Fortress while its bounces stay within this many tiles of the Fortress's outline.
const FORT_NEAR_TILES: f64 = 1.5;
/// ... for at least this many bounces in a row (a pass through the area is not a stay).
const FORT_STAY_MIN: usize = 20;

/// "forts" of a timeline: per Iron Fortress with its ability on, the build sites in its range (points needed, got, when
/// each was complete), when the last of them was complete (`all_done`; null when one is not, 0 when it has none), its
/// bounces while a site still needed points (`hits_paying`) and after (`hits_wasted`: BuildingInst.AddUpgradePts gives a
/// complete site nothing and no next level starts in the harvest), and per worker that bounced on it: its hits (paying /
/// wasted), and its stays (FORT_STAY_MIN or more bounces in a row within FORT_NEAR_TILES of the Fortress, one of them on
/// it): from, to, bounces, and the seconds of the stay after `all_done` (`wasted_secs`: a worker gathering nothing
/// there). `wasted_secs` is their sum; `idle_rate` is what a worker elsewhere took per second after `all_done` (units of
/// every resource per worker-second outside these stays), for a guess at what the stayers missed.
fn forts_json(gd: &bxp_engine::gamedata::GameData, l: &[Bld], field: &hs::Field, p: &hs::Pack, r: &hs::RunResult, ev: &[hs::RunEvent]) -> Value {
    let n = field.n;
    let tile = bxp_engine::decode::TILE;
    let nw = r.ends.len();
    let is_fort = |i: usize| matches!(field.effect[i], Some(hs::Effect::Fort { .. })) || matches!(field.effect1[i], Some(hs::Effect::Fort { .. }));
    let empty: Vec<Vec<[f64; 3]>> = Vec::new();
    let paths = r.paths.as_ref().unwrap_or(&empty);
    // when each site was complete (the build-point events, capped at what it needed)
    let mut room: Vec<f64> = (0..n).map(|j| p.need.get(j).copied().unwrap_or(0).max(0) as f64).collect();
    let mut done_t: Vec<Option<f64>> = vec![None; n];
    for &(t, _, s, kind, a) in ev {
        if kind == 2 && s >= 0 && (s as usize) < n {
            let j = s as usize;
            if room[j] > 0.0 {
                room[j] -= a.min(room[j]);
                if room[j] <= 1e-9 {
                    done_t[j] = Some(t);
                }
            }
        }
    }
    let mut out = Vec::new();
    for i in (0..n).filter(|&i| is_fort(i)) {
        let b = &l[i];
        let cells = bxp_engine::geometry::cells_of(gd, b);
        let (x0, x1) = (cells.iter().map(|c| c.0).min().unwrap_or(b.x) as f64, cells.iter().map(|c| c.0).max().unwrap_or(b.x) as f64);
        let (y0, y1) = (cells.iter().map(|c| c.1).min().unwrap_or(b.y) as f64, cells.iter().map(|c| c.1).max().unwrap_or(b.y) as f64);
        let m = FORT_NEAR_TILES + 0.5;
        let near = |x: f64, y: f64| x >= (x0 - m) * tile && x <= (x1 + m) * tile && y >= (y0 - m) * tile && y <= (y1 + m) * tile;
        let tg: Vec<usize> = p.f_tg[p.f_off[i]..p.f_off[i + 1]].to_vec();
        let all_done: Option<f64> = tg.iter().map(|&j| done_t[j]).try_fold(0.0f64, |m, d| d.map(|d| m.max(d)));
        let wasted = |t: f64| all_done.is_some_and(|d| t > d);
        let targets: Vec<Value> = tg.iter().map(|&j| {
            let need = p.need.get(j).copied().unwrap_or(0).max(0) as f64;
            json!({"id": l[j].id, "name": gd.name_of(&l[j].ty), "x": l[j].x, "y": l[j].y, "need": need, "got": need - room[j], "done": done_t[j]})
        }).collect();
        // per worker: its bounces in order (time, on the Fortress?, near it?)
        let mut seq: Vec<Vec<(f64, bool, bool)>> = vec![Vec::new(); nw];
        let mut at = vec![0usize; nw];
        for &(t, w, s, kind, _) in ev {
            if kind != 0 || w >= nw {
                continue;
            }
            let pts = paths.get(w).map(|v| v.as_slice()).unwrap_or(&[]);
            while at[w] < pts.len() && pts[at[w]][2] < t - 1e-9 {
                at[w] += 1;
            }
            let on = s == i as i32;
            // the bounce's own point; without one (no path kept) a hit on the Fortress is near it, any other is not
            let nr = pts.get(at[w]).filter(|q| (q[2] - t).abs() <= 1e-9).map(|q| near(q[0], q[1])).unwrap_or(on);
            seq[w].push((t, on, nr || on));
        }
        let (mut hits_pay, mut hits_waste, mut waste_secs) = (0i64, 0i64, 0.0f64);
        let mut stay_secs_after = vec![0.0f64; nw];
        let mut workers = Vec::new();
        for w in 0..nw {
            let sq = &seq[w];
            let on_n = sq.iter().filter(|q| q.1).count();
            if on_n == 0 {
                continue;
            }
            let (pay, waste) = (sq.iter().filter(|q| q.1 && !wasted(q.0)).count() as i64, sq.iter().filter(|q| q.1 && wasted(q.0)).count() as i64);
            hits_pay += pay;
            hits_waste += waste;
            let t_end = r.ends[w].abs();
            let mut stays = Vec::new();
            let mut k = 0;
            while k < sq.len() {
                if !sq[k].2 {
                    k += 1;
                    continue;
                }
                let mut e = k;
                while e + 1 < sq.len() && sq[e + 1].2 {
                    e += 1;
                }
                let fh = sq[k..=e].iter().filter(|q| q.1).count();
                if e + 1 - k >= FORT_STAY_MIN && fh > 0 {
                    // the stay ends at the first bounce away from the Fortress, or with the worker
                    let (from, to, till_end) = (sq[k].0, if e + 1 < sq.len() { sq[e + 1].0 } else { t_end }, e + 1 == sq.len());
                    let ws = all_done.map(|d| (to - from.max(d)).max(0.0)).unwrap_or(0.0);
                    stay_secs_after[w] += ws;
                    stays.push(json!({"from": from, "to": to, "bounces": e + 1 - k, "fort_hits": fh, "to_end": till_end, "wasted_secs": ws}));
                }
                k = e + 1;
            }
            waste_secs += stay_secs_after[w];
            workers.push(json!({"w": w, "char": p.chars.get(w), "first": sq.iter().find(|q| q.1).map(|q| q.0), "last": sq.iter().rev().find(|q| q.1).map(|q| q.0),
                                "hits": on_n, "hits_paying": pay, "hits_wasted": waste, "stays": stays, "wasted_secs": stay_secs_after[w]}));
        }
        // what a worker elsewhere took per second after all_done: units taken then / the worker-seconds not spent in a stay
        let idle_rate = all_done.map(|d| {
            let units: f64 = ev.iter().filter(|e| e.3 == 1 && e.0 > d).map(|e| e.4).sum();
            let secs: f64 = (0..nw).map(|w| (r.ends[w].abs() - d).max(0.0) - stay_secs_after[w]).sum();
            json!({"units": units, "worker_secs": secs, "per_worker_sec": if secs > 0.0 { units / secs } else { 0.0 }})
        });
        out.push(json!({"id": b.id, "x": b.x, "y": b.y, "targets": targets, "all_done": all_done, "hits_paying": hits_pay, "hits_wasted": hits_waste,
                        "wasted_secs": waste_secs, "elsewhere_after": idle_rate, "workers": workers}));
    }
    json!(out)
}

/// A tighter variant of l: passes over the buildings (nearest the centre first), each moved one cell toward the
/// buildings' centre while every cell it would cover is an owned tile no other building covers; until nothing moves.
fn compacted(gd: &bxp_engine::gamedata::GameData, l: &[Bld], tiles: &Tiles) -> Vec<Bld> {
    let mut l = l.to_vec();
    let n = l.len() as f64;
    let (cx, cy) = (l.iter().map(|b| b.x as f64).sum::<f64>() / n, l.iter().map(|b| b.y as f64).sum::<f64>() / n);
    let mut occ: HashMap<(i64, i64), usize> = HashMap::new();
    for (i, b) in l.iter().enumerate() {
        for c in bxp_engine::geometry::cells_of(gd, b) {
            occ.insert(c, i);
        }
    }
    for _ in 0..200 {
        let mut order: Vec<usize> = (0..l.len()).collect();
        order.sort_by(|&a, &b| {
            let d = |i: usize| (l[i].x as f64 - cx).powi(2) + (l[i].y as f64 - cy).powi(2);
            d(a).partial_cmp(&d(b)).unwrap()
        });
        let mut moved = false;
        for i in order {
            let (sx, sy) = (((cx - l[i].x as f64).round() as i64).signum(), ((cy - l[i].y as f64).round() as i64).signum());
            for (dx, dy) in [(sx, sy), (sx, 0), (0, sy)] {
                if dx == 0 && dy == 0 {
                    continue;
                }
                let mut b = l[i].clone();
                b.x += dx;
                b.y += dy;
                let cells = bxp_engine::geometry::cells_of(gd, &b);
                if cells.iter().all(|c| tiles.contains(&tkey(c.0, c.1)) && occ.get(c).map(|&o| o == i).unwrap_or(true)) {
                    for c in bxp_engine::geometry::cells_of(gd, &l[i]) {
                        occ.remove(&c);
                    }
                    for c in &cells {
                        occ.insert(*c, i);
                    }
                    l[i] = b;
                    moved = true;
                    break;
                }
            }
        }
        if !moved {
            break;
        }
    }
    l
}

pub(crate) fn cmd_collect(args: &[String]) -> i32 {
    let gd = game_data();
    let rq = read_json(opt(args, "--request").expect("--request FILE"));
    let town = Arc::new(Town::from_value(read_json(rq["save"].as_str().unwrap())).unwrap());
    let tiles: Tiles = rq["tiles"].as_array().unwrap().iter().map(|t| tkey(t[0].as_i64().unwrap(), t[1].as_i64().unwrap())).collect();
    if let Some(out) = opt(args, "--compact-out") {
        // write the request's items compacted (same launch), for a second `bxp collect` / `bxp rescore`
        let items: Vec<Value> = rq["items"].as_array().cloned().unwrap_or_default().iter().map(|it| {
            let l = compacted(&gd, &blds_of(&it["layout"]), &tiles);
            let lj: Vec<Value> = l.iter().map(|b| json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": b.planned})).collect();
            json!({"layout": lj, "launch": it["launch"]})
        }).collect();
        std::fs::write(out, json!({"items": items}).to_string()).unwrap();
        return 0;
    }
    let mut o = rq["opts"].as_object().cloned().unwrap_or_default();
    o.insert("deterministic".into(), json!(true));
    let o = Value::Object(o);
    // the timers at the launch: projected on the save's layout (the plan is written at the launch), mapped by id
    let secs = o.get("launch_secs").and_then(|x| x.as_f64()).unwrap_or(0.0).max(0.0) as i64;
    let off = (o.get("offline_secs").and_then(|x| x.as_f64()).unwrap_or(0.0).max(0.0) as i64).min(secs);
    let l0 = town_from_save(&town, &[]);
    let stage0: Vec<bool> = l0.iter().map(|b| !b.planned).collect();
    let plan0 = towntick::idle_plan(&gd, &l0, &town, Some(&stage0), &std::collections::BTreeMap::new());
    let mut st0 = towntick::TownTimers::from_save(&plan0, &l0, &town);
    towntick::project(&plan0, &mut st0, secs, off);
    let timer_by_id: HashMap<i64, i32> = l0.iter().enumerate().map(|(i, b)| (b.id, st0.timer[i])).collect();
    let items = rq["items"].as_array().cloned().unwrap_or_default();
    let rows: Vec<Value> = items
        .par_iter()
        .map(|it| {
            let l = blds_of(&it["layout"]);
            let launch = launch_of(&it["launch"]);
            let ctx = ctx_of(&gd, &town, &rq, &o, &launch);
            let bmask = stage_mask(&l, false);
            let stage = stage_of(&l, &bmask);
            let field = field_for(&ctx, &l, &tiles, &stage, &launch);
            let crew = stage_crew(&ctx, &l, &bmask, &launch);
            let (ce, sm) = hs::town_bonuses(&gd, &l, Some(&stage));
            let model = stock_model(&ctx, &l, &tiles, false);
            let stock = hs::sample_stock(&model, None);
            let p = hs::pack(&field, &crew, None, ce, sm);
            let held: Vec<i32> = (0..field.n).map(|i| stock.get(&i).map(|v| v.trunc().max(0.0) as i32).unwrap_or(p.held[i])).collect();
            let (lx, [ax, ay]) = score_launches(&ctx, &launch, Some(1))[0];
            let run = |p: &hs::Pack| {
                let mut sc = RunScratch::default();
                sc.log = Some(Vec::new());
                let mut seen = Seen::new(p);
                let r = hs::run_full(p, lx, ax, ay, 0, false, Some(&held), &mut sc, Some(&mut seen), None);
                let log = sc.log.take().unwrap_or_default();
                run_json(&l, &field, p, &held, &r, &log, &seen)
            };
            let score = run(&p);
            // the score's run without the log and seen flags: the same harvest (a check that tracing changes nothing)
            let mut sc = RunScratch::default();
            let plain = hs::run_with(&p, lx, ax, ay, 0, false, Some(&held), &mut sc);
            let mut sc2 = RunScratch::default();
            sc2.log = Some(Vec::new());
            let plain_ok = plain.took == hs::run_full(&p, lx, ax, ay, 0, false, Some(&held), &mut sc2, None, None).took;
            // on the pack the one-run score itself runs (sim::harvest_fn): with the town ticking in flight when the
            // request has it (opts launch_secs with tick_in_flight), else the plain pack
            let ps = bxp_engine::sim::tick_pack(&ctx, &l, &stage, &field, &crew, ce, sm, false).unwrap_or_else(|| p.clone());
            // ... and on the stock it finds (sim::harvest_fn): a staffed Gatherer's Hut harvests first, so the main
            // harvest meets the tiles it drains drained (gatherer::proxies); a drained tile has no collider, so without
            // this the workers of a layout with a hut fly another path than the scored run's
            let (pxs, sp2) = if bxp_engine::gatherer::has_hut(&l) { bxp_engine::gatherer::proxies(&ctx, &field, &l, &bmask, &model, sm) } else { (Vec::new(), Vec::new()) };
            let stock_t = if pxs.is_empty() { stock.clone() } else { hs::sample_stock(&sp2, None) };
            let held_t: Vec<i32> = (0..field.n).map(|i| stock_t.get(&i).map(|v| v.trunc().max(0.0) as i32).unwrap_or(ps.held[i])).collect();
            let mut sc3 = RunScratch::default();
            let mut ev: Vec<hs::RunEvent> = Vec::new();
            let rt = hs::run_full(&ps, lx, ax, ay, 0, true, Some(&held_t), &mut sc3, None, Some(&mut ev));
            let timeline = timeline_json(&gd, &l, &field, &ps, &held_t, &rt, &ev);
            let staff = ctx.staff.borrow().clone();
            let plan = towntick::idle_plan(&gd, &l, &town, Some(&stage), &staff);
            let staff = &staff;
            let timer: Vec<i32> = l.iter().map(|b| timer_by_id.get(&b.id).copied().unwrap_or(0)).collect();
            let mut pt = p.clone();
            pt.tick = Some(Arc::new(hs::TickPack { plan, timer, phase: None, prev_dt: p.dt, pre_ticks: 0 }));
            let game = run(&pt);
            // "bench": N: the time of one run without and with the tick (no log), N runs each
            let bench = rq["bench"].as_u64().unwrap_or(0);
            let timing = (bench > 0).then(|| {
                let mut sc = RunScratch::default();
                let t0 = std::time::Instant::now();
                for _ in 0..bench {
                    std::hint::black_box(hs::run_with(&p, lx, ax, ay, 0, false, Some(&held), &mut sc));
                }
                let a = t0.elapsed().as_secs_f64() / bench as f64;
                let t1 = std::time::Instant::now();
                for _ in 0..bench {
                    std::hint::black_box(hs::run_with(&pt, lx, ax, ay, 0, false, Some(&held), &mut sc));
                }
                let tb = t1.elapsed().as_secs_f64() / bench as f64;
                let t2 = std::time::Instant::now();
                for _ in 0..bench {
                    std::hint::black_box(towntick::idle_plan(&gd, &l, &town, Some(&stage), &staff));
                }
                json!({"ms_score": a * 1e3, "ms_tick": tb * 1e3, "ms_idle_plan": t2.elapsed().as_secs_f64() / bench as f64 * 1e3})
            });
            let vv = bxp_engine::score::values(&ctx);
            let values: serde_json::Map<String, Value> = vv.0.iter().map(|(k, v)| (k.clone(), json!(v))).collect();
            json!({"score": score, "game": game, "timeline": timeline, "values": values, "timing": timing, "plain_took": plain.took.iter().map(|&x| x as i64).sum::<i64>(), "trace_same": plain_ok})
        })
        .collect();
    println!("{}", json!({"rows": rows}));
    0
}
