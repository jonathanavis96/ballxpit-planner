//! `bxp forecast --request FILE [--out FILE]`: what one harvest gives, split into the parts that do not depend on the
//! workers' path (the town's own ticks: harvester takes, regrowth; notes/harvest-model.md "Town tick") and the parts
//! that do, each with the source of its spread.
//!
//! Request: {"save": PATH or the decoded save (the save before the harvest), "launch": [x, [ax, ay]], "order": [char]
//! | null, "secs": town seconds from that save to the launch (LastHarvestWorldTime after - WorldTime before),
//! "offline": the reload's idle credit among them (Player.log "Earning N seconds", BuildingMgr.OnSaveLoaded's steps),
//! "offline_range": [lo, hi] when "offline" is only an estimate (two PCs' clocks: 3 Dec 15:34 said 13 where the
//! Farms' ticks gave 11), each run draws its offline split from it; omitted or equal: the split is known,
//! "save_after": PATH or the decoded save after the harvest: the harvesters' timers then give the offline split
//! exactly (offline_from_timers), in place of "offline" and "offline_range", unless "offline_known": true (the
//! split came from the game's Earning line: the fit is then only reported, as "offline_fit"),
//! "aim_deg": the launch's angle error (uniform ±, degrees; 0 at a recorded launch, the measured error of the scripted
//! aim before one), "runs": 64, "seed": 1, "fps", "frame_double", "frame_triple", "frame_jitter" (the measured frame
//! times; defaults harvest.rs DEFAULT_*), "frame_dt" (every frame exactly this long: a fixed frame time,
//! helper/fixeddt.py; with jitter, double and triple 0 the runs then differ only in the Gold Mine rolls and the clock;
//! with it the balls move in f32 as the game's do, "exact_f32": false for the 64-bit model), "town_tick": true (false: the stock frozen at the launch, as before 3 Dec),
//! "gold_game_spread": the band added to gold's p10/p90 (default 0.10, GOLD_GAME_SPREAD; 0 with "unity_rng"),
//! "unity_rng": [x, y, z, w] UnityEngine.Random's state at the launch (helper/rngread.py, read from the game): the Gold
//! Mine rolls are then the game's own draws (no roll spread), "phase": the world clock's progress before the launch's
//! frame (WorldTimeMgr._timeProgress, read from the game: helper/harvest.py world_phase; or fitted from a memory trace):
//! the town's ticks then fall where the game's do, in every run, and the clock's phase no longer spreads anything
//! (no "phase" ensemble), "raw": true adds every run's totals, "edge_check": the knife-edge runs (default: on with "frame_dt" and no
//! "aim_deg"): the launch also at its float neighbours (EDGE_NUDGES); where they differ the key is not exact}.
//!
//! Result: {"runs", "ticks_before_launch", "huts": [{"id", "t": seconds after the launch its worker went out (negative:
//! before), "bounces", "took"}] (the Gatherer's Huts whose timer ran out in or shortly before the harvest: their worker's
//! takes are in the totals), "pre_ticks": the town seconds before the launch the runs played for it,
//! "keys": {gold|wheat|wood|stone|completed: {"total": q, "harvesters": q,
//! "workers": q, "regrown": q, "exact": bool, "spread": {"rolls": q, "frames": q, "phase": q, "offline": q, "aim": q},
//! "why": [text]}}, "raw": {key: [total per run]}}; q is {median, p10, p90, mean, min, max}. "spread" holds the
//! ensembles with one source varying and the others fixed: Gold Mine rolls (Random.Range, never seeded from the
//! save), frame times (jitter and doubled frames: the workers' path), the world clock's phase at the launch (when the
//! town ticks fall), the offline split (only with "offline_range"), the aim (only with "aim_deg").
//!
//! The workers' path is chaotic in the game itself, not only in the model: 3 Dec 08:44 and 08:55 had the same layout
//! and launch to the bit, and Cohabitants' aim already differed by 1.2e-5 at its second bounce (0.43 s, same targets
//! before it): only the frame times differed. In the simulator a frame-time change of 0.1 % (or one doubled frame
//! more) gives another path after a few seconds, and with the frame times held constant every key is one number. So
//! the frames' range is the real spread of what the game can give at this launch, not a model error; everything the
//! path does not touch (regrowth, the town's harvesters before the workers reach their tiles) is exact.

use bxp_engine::geometry::{owned_tiles, town_from_save};
use bxp_engine::harvest::{self as hs, RunScratch};
use bxp_engine::town::Town;
use bxp_engine::towntick;
use serde_json::{json, Value};

/// Band added to gold's p10/p90 beyond the simulator's own spread ("gold_game_spread"). It is a model gap, not the
/// game's randomness: #99 read it off 3 Dec 08:44 / 08:55 (654 and 793 gold), but those two harvests had other stock on
/// 25 tiles, so they differ by path and rolls, which the ensemble already varies. Calibration on the 13 memory-traced
/// harvests of 3 Dec (notes/harvest-model.md "Ranges"): the simulator's gold p10-p90 holds 7 of 13, its positions
/// cluster at the ends (0.00-0.06, 0.98-1.00: too narrow, sometimes biased); with ±10 % 10 of 13.
const GOLD_GAME_SPREAD: f64 = 0.10;

fn splitmix(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9E3779B97F4A7C15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D049BB133111EB);
    z ^ (z >> 31)
}

fn unit(state: &mut u64) -> f64 {
    (splitmix(state) >> 11) as f64 * 1.1102230246251565e-16
}

const KEYS: [&str; 5] = ["gold", "wheat", "wood", "stone", "completed"];

/// The launch's float neighbours the knife-edge check runs, as (launch x, aim x, aim y) f32 steps (ulps): the aim's x
/// 1, 2, 3, 5 and 8 steps either side, its y 1 and 2, the launch x 1, 2 and 3 (20 runs, each as cheap as the exact one).
const EDGE_NUDGES: [(i32, i32, i32); 20] = [
    (0, 1, 0), (0, -1, 0), (0, 2, 0), (0, -2, 0), (0, 3, 0), (0, -3, 0), (0, 5, 0), (0, -5, 0), (0, 8, 0), (0, -8, 0),
    (0, 0, 1), (0, 0, -1), (0, 0, 2), (0, 0, -2),
    (1, 0, 0), (-1, 0, 0), (2, 0, 0), (-2, 0, 0), (3, 0, 0), (-3, 0, 0),
];

/// A key whose float neighbours stray more than this share of the exact run's value (or one of them loses half of it) is
/// a knife edge: the launch goes through a pocket (5 Dec, job 1c0dee: wood 827-1110, 25 %, every worker lost one step
/// off). Below it the path still turns on single bits, by a few per cent (cycle 78, an open lane: wood 54-58, stone
/// 213-227 where the game took 55 and 219). Information only: the forecast's median stays the exact run.
const EDGE_KNIFE: f64 = 0.15;
const EDGE_KNIFE_UNITS: f64 = 10.0;

/// v moved n f32 steps (ulps): the game holds the launch x and the aim in f32 (n = 0 gives v's f32).
fn f32_step(v: f64, n: i32) -> f64 {
    let f = v as f32;
    if n == 0 || !f.is_finite() {
        return f as f64;
    }
    // the floats in order as integers (-0 and +0 both 0), so a step crosses zero the right way
    let b = f.to_bits();
    let ord = if b & 0x8000_0000 != 0 { -((b & 0x7fff_ffff) as i64) } else { b as i64 } + n as i64;
    let g = if ord < 0 { f32::from_bits(0x8000_0000 | (-ord) as u32) } else { f32::from_bits(ord as u32) };
    if g.is_finite() { g as f64 } else { f as f64 }
}

fn quant(vals: &[f64]) -> Value {
    let mut v = vals.to_vec();
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let q = |p: f64| -> f64 {
        if v.is_empty() {
            return 0.0;
        }
        let h = (v.len() - 1) as f64 * p;
        let lo = h as usize;
        let hi = (lo + 1).min(v.len() - 1);
        v[lo] + (v[hi] - v[lo]) * (h - lo as f64)
    };
    let mean = if v.is_empty() { 0.0 } else { v.iter().sum::<f64>() / v.len() as f64 };
    json!({"median": q(0.5), "p10": q(0.1), "p90": q(0.9), "mean": mean,
           "min": v.first().copied().unwrap_or(0.0), "max": v.last().copied().unwrap_or(0.0)})
}

/// One run's totals per key: [total, harvesters, workers, regrown].
fn metrics(p: &hs::Pack, r: &hs::RunResult) -> [[f64; 4]; 5] {
    let mut out = [[0.0f64; 4]; 5];
    out[0][0] = r.gold as f64;
    out[0][2] = r.gold as f64;
    for i in 0..p.n {
        let k = match p.res[i] {
            1 => 1,
            2 => 2,
            3 => 3,
            _ => continue,
        };
        out[k][2] += r.took[i] as f64;
        if !r.ttook.is_empty() {
            out[k][1] += r.ttook[i] as f64;
            out[k][3] += r.regrown[i] as f64;
        }
    }
    for k in 1..4 {
        out[k][0] = out[k][1] + out[k][2];
    }
    let done = (0..p.n).filter(|&i| p.need[i] > 0 && p.bps[i] != 0 && r.bp[i] >= p.need[i]).count();
    out[4][0] = done as f64;
    out[4][2] = done as f64;
    out
}

fn spread(v: &Value) -> f64 {
    v["p90"].as_f64().unwrap_or(0.0) - v["p10"].as_f64().unwrap_or(0.0)
}

pub fn cmd_forecast(args: &[String]) -> i32 {
    let gd = super::game_data();
    let req = super::read_json(super::opt(args, "--request").expect("--request FILE"));
    let save = match &req["save"] {
        Value::String(p) => super::read_json(&super::repo().join(p).to_string_lossy()),
        v => v.clone(),
    };
    let town = Town::from_value(save).expect("save");
    let l = town_from_save(&town, &[]);
    let tiles = owned_tiles(&town, &[]);
    let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
    let staff = std::collections::BTreeMap::new();
    let fo = hs::FieldOpts {
        fly_huts: true,   // the forecast flies a Gatherer's Hut's worker when its timer comes round (the search does not)
        staff: Some(staff.clone()),
        fps: req["fps"].as_f64(),
        frame_dt: req["frame_dt"].as_f64(),
        physics_t0: req["physics_t0"].as_f64(),
        frame_jitter: req["frame_jitter"].as_f64(),
        frame_double: req["frame_double"].as_f64(),
        frame_triple: req["frame_triple"].as_f64(),
        // a fixed frame time is a helper harvest (written aim, captureDeltaTime): its one run is the game's own, so the
        // balls move in f32 as the game moves them (FieldOpts.exact_f32), as the search's one-run score does
        // (ScoreCtx.field_opts). The 64-bit model parts from the game within seconds: 4 Dec, 11 fixed-dt harvests,
        // wheat 59 / 38 / 34 / 40 where the game took 66 / 44 / 35 / 38, stone 159 for 143; in f32 all exact
        exact_f32: req["exact_f32"].as_bool().unwrap_or(req["frame_dt"].as_f64().is_some_and(|d| d.is_finite() && d > 0.0)),
        ..Default::default()
    };
    let field = hs::Field::new(&gd, &l, &tiles, &town, Some(stage.clone()), &fo);
    let order: Option<Vec<String>> =
        req["order"].as_array().map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect());
    let crew = hs::crew_from_save(&town, &[], order.as_deref());
    let (ce, sm) = hs::town_bonuses(&gd, &l, Some(&stage));
    let secs = req["secs"].as_f64().unwrap_or(0.0).max(0.0) as i64;
    let mut offline = (req["offline"].as_f64().unwrap_or(0.0).max(0.0) as i64).min(secs);
    let plan = towntick::idle_plan(&gd, &l, &town, Some(&stage), &staff);
    // the save after the harvest settles the offline split exactly: the town's harvesters stand still offline, so
    // their timers gained the online seconds only (offline_from_timers)
    let after = match &req["save_after"] {
        Value::String(p) => Some(super::read_json(&super::repo().join(p).to_string_lossy())),
        Value::Null => None,
        v => Some(v.clone()),
    };
    let mut off_from = "the request";
    let mut timer_fit: Option<Value> = None;
    // "offline_known": the request's split is the game's own (Player.log's Earning line): the fit is reported, not used
    let known = req["offline_known"].as_bool().unwrap_or(false);
    if let Some(a) = after.as_ref() {
        if let Some(fit) = towntick::offline_from_timers(&plan, &l, &town, a, secs) {
            timer_fit = Some(json!({"offline": fit.0, "online_ticks": fit.1, "harvesters_agreeing": fit.2, "total_secs": fit.3, "used": !known}));
            if !known {
                offline = fit.0;
                off_from = "the harvesters' timers in the saves before and after";
            }
        }
    }
    if known {
        off_from = "the game's Earning line";
    }
    // the offline split's range: [lo, hi] when it is an estimate, else the one value
    let (off_lo, off_hi) = match req["offline_range"].as_array() {
        Some(a) if a.len() == 2 && off_from == "the request" => {
            let lo = (a[0].as_f64().unwrap_or(offline as f64).max(0.0) as i64).min(secs);
            let hi = (a[1].as_f64().unwrap_or(offline as f64).max(0.0) as i64).min(secs);
            (lo.min(hi).min(offline), hi.max(lo).max(offline))
        }
        _ => (offline, offline),
    };
    let tick_on = req["town_tick"].as_bool().unwrap_or(true);
    // the splits a run may draw: only what the game can credit (towntick::creditable: under 125 s, or whole 125-call
    // steps), the given split always among them. 5 Dec 23:52 (n-20261205-2352): the two-clock range 4835-4888 holds one,
    // 4875 (125 x 39), the game's own; drawing every second of it moved the workers' path (wood 1098-1218 for 1180).
    // With a Worker's Guild a gap from 7,500 s is credited whole (towntick::creditable_in, the idle-harvest pass).
    let guild = plan.idle_scale > 0.0;
    let offs: Vec<i64> = (off_lo..=off_hi).filter(|&o| o == offline || towntick::creditable_in(o, guild)).collect();
    let given = offs.iter().position(|&o| o == offline).expect("the given offline split is in its range");
    // one Pack per offline split (the stock and timers at the launch differ); [given] is the given split
    let mut packs: Vec<hs::Pack> = Vec::new();
    let mut st_given = None;
    let mut took_given = Vec::new();
    // per offline split: the takes of the last ticks before the launch, still in flight to the tally then
    // (towntick::IN_FLIGHT_TICKS), per resource
    let mut late: Vec<[i32; 5]> = Vec::new();
    // a Gatherer's Hut that goes out shortly before the launch: the run plays those town seconds itself (pre_ticks)
    let mut pre_given = 0;
    for &off in &offs {
        let mut st = towntick::TownTimers::from_save(&plan, &l, &town);
        let (took_before, late_takes, pre) = if tick_on {
            towntick::project_to_launch(&plan, &mut st, secs, off)
        } else {
            let (a, b) = towntick::project_in_flight(&plan, &mut st, secs, off);
            (a, b, 0)
        };
        let mut late_off = [0i32; 5];
        for &(_, tile, units) in &late_takes {
            if let Ok(r) = usize::try_from(plan.res[tile]) {
                late_off[r.min(4)] += units;
            }
        }
        late.push(late_off);
        let stock: hs::Stock = plan.tiles.iter().map(|t| (t.i, st.held[t.i] as f64)).collect();
        let mut p = hs::pack(&field, &crew, Some(&stock), ce, sm);
        if tick_on {
            p.tick = Some(std::sync::Arc::new(hs::TickPack { plan: plan.clone(), timer: st.timer.clone(), phase: None, prev_dt: p.dt, pre_ticks: pre }));
        }
        packs.push(p);
        if off == offline {
            st_given = Some(st);
            took_given = took_before;
            pre_given = pre;
        }
    }
    let st = st_given.expect("the given offline split is in its range");
    let p0 = &packs[given];
    let (lx, [ax, ay]) = super::lxy(&req["launch"]);
    let aim_deg = req["aim_deg"].as_f64().unwrap_or(0.0).abs();
    let runs = req["runs"].as_u64().unwrap_or(64).max(1);
    let seed = req["seed"].as_u64().unwrap_or(1);
    // ensembles: 0 everything varies; 1 only the Gold Mine rolls; 2 only the frame times; 3 only the clock's phase;
    // 4 only the offline split (with a range); 5 only the aim (with aim_deg)
    let n_off = offs.len() as u64;
    let mut rows: Vec<Vec<[[f64; 4]; 5]>> = vec![Vec::new(); 6];
    // the Gatherer's Hut workers out in the first run with everything as given (RunResult.huts)
    let mut hut_runs: Option<Vec<hs::HutRun>> = None;
    let mut sc = RunScratch::default();
    // UnityEngine.Random's state at the launch (read from the game, helper/rngread.py): every run's Gold Mine rolls are
    // then the game's own draws, the same in each, so the rolls no longer spread the gold
    let unity_rng = super::unity_state(&req["unity_rng"]);
    sc.unity_rng = unity_rng;
    // the world clock's phase at the launch, when known (read from the game or fitted from a trace): every run's ticks
    // fall where the game's do (5 Dec, n-20261205-1934: a Granite Slab regrown ~0.2 s early sent a worker another way)
    let known_phase = req["phase"].as_f64().filter(|v| v.is_finite()).map(|v| v.rem_euclid(1.0));
    for e in 0..6usize {
        if (e == 4 && n_off == 1) || (e == 5 && aim_deg == 0.0) || (e == 3 && known_phase.is_some()) {
            continue;
        }
        for k in 0..runs {
            let s = seed.wrapping_mul(100003).wrapping_add(k);
            sc.frame_seed = if e == 0 || e == 2 { None } else { Some(seed) };
            sc.roll_seed = if e == 0 || e == 1 { None } else { Some(seed) };
            sc.tick_phase = known_phase.or(if e == 0 || e == 3 { None } else { Some(0.5) });
            let mut z = s ^ 0x6F66_666C_696E_6521;
            let pi = if (e == 0 || e == 4) && n_off > 1 { (splitmix(&mut z) % n_off) as usize } else { given };
            let p = &packs[pi];
            let (rax, ray) = if (e == 0 || e == 5) && aim_deg > 0.0 {
                let d = (unit(&mut z) * 2.0 - 1.0) * aim_deg.to_radians();
                let (c, sn) = (d.cos(), d.sin());
                (ax * c - ay * sn, ax * sn + ay * c)
            } else {
                (ax, ay)
            };
            let r = hs::run_full(p, lx, rax, ray, s, false, None, &mut sc, None, None);
            if hut_runs.is_none() && pi == given {
                hut_runs = Some(r.huts.clone());
            }
            let mut m = metrics(p, &r);
            // the harvesters' takes still in flight at the launch land in this harvest's tally
            for k in 1..4 {
                m[k][0] += late[pi][k] as f64;
                m[k][1] += late[pi][k] as f64;
            }
            rows[e].push(m);
        }
    }
    // ---- the knife edge (5 Dec, harvest job 1c0dee): with a fixed frame time the forecast is one exact path, but a
    // launch into a pocket can turn on single float bits. That job's launch (x 13.5562, 72 degrees) sent every worker
    // through a wedge between a Log Cabin, an Exorcist and the bottom wall: the aim's x one ulp off gave wood 827 for
    // 1110, the launch x one ulp off lost every worker, and the game (aim and x to the bit) took 1020. So the planned
    // launch is also run at its neighbours one and two float steps away (EDGE_NUDGES), as the exact run itself (the same
    // seed, frames and phase); where they differ the forecast is not exact and its range holds them.
    let edge_on = req["edge_check"].as_bool().unwrap_or(fo.frame_dt.is_some_and(|d| d.is_finite() && d > 0.0)) && aim_deg == 0.0;
    let mut edge: Vec<[[f64; 4]; 5]> = Vec::new();
    if edge_on {
        let pi = given;
        let s = seed.wrapping_mul(100003);
        sc.frame_seed = None;
        sc.roll_seed = None;
        sc.tick_phase = known_phase;
        for &(dx, dax, day) in EDGE_NUDGES.iter() {
            let r = hs::run_full(&packs[pi], f32_step(lx, dx), f32_step(ax, dax), f32_step(ay, day), s, false, None, &mut sc, None, None);
            let mut m = metrics(&packs[pi], &r);
            for k in 1..4 {
                m[k][0] += late[pi][k] as f64;
                m[k][1] += late[pi][k] as f64;
            }
            edge.push(m);
        }
    }
    let names = ["total", "harvesters", "workers", "regrown"];
    let mut keys = serde_json::Map::new();
    for (ki, key) in KEYS.iter().enumerate() {
        let mut o = serde_json::Map::new();
        for (c, name) in names.iter().enumerate() {
            if ki == 0 || ki == 4 {
                if c != 0 {
                    continue;
                }
            }
            let v: Vec<f64> = rows[0].iter().map(|m| m[ki][c]).collect();
            o.insert(name.to_string(), quant(&v));
        }
        let mut why: Vec<String> = Vec::new();
        if ki == 0 {
            // the game's own gold spread is wider than the simulator's: 3 Dec 08:44 and 08:55, the same layout and
            // launch to the bit, gave 654 and 793 (~±10 %). The total's p10/p90 carry that band; the simulator's
            // own are kept as sim_p10/sim_p90.
            let band = req["gold_game_spread"].as_f64().unwrap_or(if unity_rng.is_some() { 0.0 } else { GOLD_GAME_SPREAD }).max(0.0);
            if unity_rng.is_some() {
                why.push("Gold Mine rolls: the game's own generator, its state read at the launch".to_string());
            }
            if band > 0.0 {
                let t = o.get_mut("total").unwrap();
                let (lo, hi) = (t["p10"].as_f64().unwrap(), t["p90"].as_f64().unwrap());
                t["sim_p10"] = json!(lo);
                t["sim_p90"] = json!(hi);
                t["p10"] = json!(lo * (1.0 - band));
                t["p90"] = json!(hi * (1.0 + band));
                why.push(format!("±{:.0} % beyond the simulator's {:.0}-{:.0}: the simulator's gold spread alone held 7 of 13 traced harvests, ±10 % 10 of 13 (a model gap)", band * 100.0, lo, hi));
            }
        }
        let tot = o["total"].clone();
        // exact: the same in every run (not only between p10 and p90), and at the launch's float neighbours
        let mut exact = tot["max"].as_f64().unwrap_or(0.0) - tot["min"].as_f64().unwrap_or(0.0) < 0.5;
        let mut sp = serde_json::Map::new();
        let mut knife = false;
        if !edge.is_empty() {
            let v: Vec<f64> = rows[0].iter().chain(edge.iter()).map(|m| m[ki][0]).collect();
            let q = quant(&v);
            let (lo, hi) = (q["min"].as_f64().unwrap(), q["max"].as_f64().unwrap());
            if hi - lo >= 0.5 {
                exact = false;
                knife = true;
                let t = o.get_mut("total").unwrap();
                let base = t["median"].as_f64().unwrap();
                t["p10"] = json!(t["p10"].as_f64().unwrap().min(lo));
                t["p90"] = json!(t["p90"].as_f64().unwrap().max(hi));
                why.push(if hi - lo > (EDGE_KNIFE * base.abs()).max(EDGE_KNIFE_UNITS) || lo < 0.5 * base - EDGE_KNIFE_UNITS {
                    format!("a knife edge: the launch a few float steps (ulps) away gives {lo:.0}-{hi:.0}, so the game's run \
                             can land anywhere in that range (the launch goes through a pocket whose path turns on single bits)")
                } else {
                    format!("the path turns on single bits: the launch a few float steps (ulps) away gives {lo:.0}-{hi:.0}")
                });
            }
            sp.insert("edge".into(), q);
        }
        let why_before = why.len();
        for (e, src) in [(1usize, "rolls"), (2, "frames"), (3, "phase"), (4, "offline"), (5, "aim")] {
            if rows[e].is_empty() {
                continue;
            }
            let v: Vec<f64> = rows[e].iter().map(|m| m[ki][0]).collect();
            let q = quant(&v);
            let w = spread(&q);
            if w >= 0.5 {
                why.push(match src {
                    "rolls" => format!("Gold Mine rolls (Random.Range, not in the save): {:.0}-{:.0} with the path fixed", q["p10"].as_f64().unwrap(), q["p90"].as_f64().unwrap()),
                    "frames" => format!("the workers' path: {:.0}-{:.0} over the game's frame times, the rest fixed. Chaotic in the game too (3 Dec 08:44 / 08:55, one layout and launch: aims 1e-5 apart by the 2nd bounce), so this range is the game's own, not a model error", q["p10"].as_f64().unwrap(), q["p90"].as_f64().unwrap()),
                    "phase" => format!("the world clock's phase at the launch (when the town's ticks fall): {:.0}-{:.0} with the path and rolls fixed", q["p10"].as_f64().unwrap(), q["p90"].as_f64().unwrap()),
                    "offline" => format!("the offline split before the launch, an estimate ({off_lo}-{off_hi} s): {:.0}-{:.0}", q["p10"].as_f64().unwrap(), q["p90"].as_f64().unwrap()),
                    _ => format!("the aim (±{aim_deg} degrees): {:.0}-{:.0}", q["p10"].as_f64().unwrap(), q["p90"].as_f64().unwrap()),
                });
            }
            sp.insert(src.into(), q);
        }
        // a hut's worker that went out before the launch flew on the game's own frames then, which nothing recorded:
        // its path, and what it left the crew, is the model's single best one, so no resource key is called exact
        let hut_before = hut_runs.as_ref().is_some_and(|h| h.iter().any(|x| x.t < 0.0));
        if hut_before && (1..4).contains(&ki) {
            exact = false;
            why.push("a Gatherer's Hut sent its worker out before the launch: its path until the launch is not the game's own (the game's frames before a launch are not recorded), so this harvest is an estimate".into());
        }
        if exact {
            why.push("the same in every run: exact".into());
        } else if why.len() == why_before && !knife {
            why.push("only with the path, the rolls and the clock's phase varying together (e.g. a harvester's take \
                      after the workers drained some of its tiles)".into());
        }
        o.insert("exact".into(), json!(exact));
        o.insert("spread".into(), Value::Object(sp));
        o.insert("why".into(), json!(why));
        keys.insert(key.to_string(), Value::Object(o));
    }
    let harv: Vec<Value> = plan
        .harv
        .iter()
        .map(|h| {
            json!({"id": l[h.i].id, "type": l[h.i].ty, "res": hs::rname(h.res), "units": h.units, "every": h.tgt,
                   "tiles": h.reach[0].iter().map(|&j| l[j].id).collect::<Vec<_>>(), "tiles_after_upgrade": h.reach[1].iter().map(|&j| l[j].id).collect::<Vec<_>>(), "timer_at_launch": st.timer[h.i], "took_before_launch": took_given[h.i]})
        })
        .collect();
    let mut out = json!({"runs": runs, "secs": secs, "offline": offline, "offline_range": [off_lo, off_hi], "offline_splits": offs.len(),
                         "offline_from": off_from, "offline_fit": timer_fit,
                         "aim_deg": aim_deg, "phase": known_phase, "ticks_before_launch": secs - offline,
                         "in_flight_at_launch": {"wheat": late[given][1], "wood": late[given][2], "stone": late[given][3]}, "town_tick": p0.tick.is_some(),
                         "harvesters": harv, "keys": Value::Object(keys),
                         "pre_ticks": pre_given,
                         "huts": hut_runs.unwrap_or_default().iter().map(|h| json!({"id": l[h.i].id, "t": h.t, "bounces": h.bounces,
                             "took": {"wheat": h.took[1], "wood": h.took[2], "stone": h.took[3]}, "timer_at_launch_start": st.timer[h.i]})).collect::<Vec<_>>()});
    if req["raw"].as_bool().unwrap_or(false) {
        let raw: serde_json::Map<String, Value> =
            KEYS.iter().enumerate().map(|(ki, k)| (k.to_string(), json!(rows[0].iter().map(|m| m[ki][0]).collect::<Vec<f64>>()))).collect();
        out["raw"] = Value::Object(raw);
    }
    super::out_or_print(args, &out.to_string());
    0
}

#[cfg(test)]
mod tests {
    /// A float step crosses zero the right way and never gives NaN (review of #321).
    #[test]
    fn f32_steps_cross_zero() {
        let tiny = f32::from_bits(1) as f64;
        assert_eq!(super::f32_step(0.0, 1), tiny);
        assert_eq!(super::f32_step(0.0, -1), -tiny);
        assert_eq!(super::f32_step(-0.0, 1), tiny);
        assert_eq!(super::f32_step(tiny, -2), -tiny);
        assert_eq!(super::f32_step(1.0, 1), f32::from_bits(1.0f32.to_bits() + 1) as f64);
        assert_eq!(super::f32_step(-1.0, 1), f32::from_bits((-1.0f32).to_bits() - 1) as f64);
    }

    use serde_json::Value;

    /// The Fast harvest (1/25 s a frame, two 0.02 s passes) forecast against the game, from each harvest's own forecast
    /// request (5 Dec): c76 (the .exe, the game closed 17005 s before: the game took wheat 153, wood 130, stone 579 by the
    /// saves; before the box collider fix 101 / 125 / 552; with #289's box cover 153 / 130 / 578, one stone short, where
    /// the box as an overlay beside the circle under it gave 579, not explained yet) and cycle 78 (traced, n-20261205-0116: the harvest's counters
    /// 51 / 55 / 219; before the fix 51 / 57 / 230). A box collider is its whole tile_size box (harvest.rs Field::new):
    /// the Exorcist's empty corners, where a Boulder and an Idol stand in his town, were missing (#289). The test holds
    /// what the engine gives, so that any change shows.
    #[test]
    fn fast_harvest_forecasts_match_the_game() {
        let root = super::super::repo();
        for (req, want) in [
            ("data/fixtures/forecast/c76-20261205-0052/request.json", [153.0, 130.0, 578.0]),
            // 51 / 56 / 219 until #291 (Wishing Well hexagon, Crystal octagons: 18f4b1f2) moved it to 51 / 57 / 223; every
            // traced bounce of that harvest still replays bit for bit (trace_check exact --check, 5 Dec), and its float
            // neighbours give wood 54-58 (an_open_launch_moves_by_a_few_units): the one exact run's own single-bit spread
            ("data/fixtures/harvests/n-20261205-0116/forecast-request.json", [51.0, 57.0, 223.0]),
            // 8 Dec 01:20 (the .exe, Fast harvest, aim written, phase lock hit): the game's counter 2,294 / 1,417 / 3,622.
            // 2,340 / 1,493 / 3,702 until a ray inside one box stopped on another box reaching into its cell (the
            // Exorcist's box inside the Clinic's cell, harvest.rs; found on 8 Dec 04:57's trace): wood and stone to the
            // unit, wheat 2 over; 8 over (2,302) since a bounce re-arms every wheat field the pickup circle touches
            // (harvest.rs), the rule both memory traces of 8 Dec show field by field (this harvest has no trace)
            ("data/fixtures/forecast/j0120-20261208-0120/request.json", [2302.0, 1417.0, 3622.0]),
            // 7 Dec 13:51: Gatherer's Hut #529 sent its worker out 51 s into the harvest. The game's counter 2,056 /
            // 1,163 / 2,646, to the unit; without the hut's worker in the run 2,075 / 1,139 / 2,642 (exact3, 8 Dec)
            ("data/fixtures/forecast/j1351-20261207-1351/request.json", [2056.0, 1163.0, 2646.0]),
            // 7 Dec 14:44: the hut's worker went out 17 town ticks BEFORE the launch and stayed for the harvest (a
            // launch does not clear the balls). The game's counter 2,237 / 1,643 / 3,861; without it 2,270 / 1,615 /
            // 3,896. The frames before a launch are the game's own, so this is held, not exact (2,236 / 1,659 / 3,907
            // before a box stopped a ray that starts inside another box: the pre-launch part is the model's own path,
            // and one changed bounce on it moves all three, here away from the game's)
            ("data/fixtures/forecast/j1444-20261207-1444/request.json", [2227.0, 1682.0, 3929.0]),
            // 8 Dec 04:57 and 05:02 (traced, one save): the game's counters 2,458 / 1,600 / 3,940 and 2,447 / 1,682 /
            // 4,106 (of the 1,682 wood 38 are the Lumberyard's, landed after the workers' last unit). 04:57: the hut's
            // worker goes out 26.08 s in, in the game's frame, and the run follows every ball of the trace to 39.2 s
            // (without it to 27.3 s), where a ball inside the Clinic's box meets the Exorcist's box: with that
            // bounce every ball of the trace, the hut's 112 bounces included, is followed to the end (2,439 / 1,699 /
            // 4,047 before it), and with every touched wheat field harvested again after a bounce the forecast is the
            // game's counter to the unit: 2,458 / 1,600 / 3,940. 05:02: with the game's own 11,221 offline seconds
            // every ball follows the trace to the end and the forecast is 2,446 / 1,644 / 4,106; the request holds
            // the helper's estimate, 11,223
            ("data/fixtures/harvests/n-20261208-0457/forecast-request.json", [2458.0, 1600.0, 3940.0]),
            ("data/fixtures/harvests/n-20261208-0502/forecast-request.json", [2460.0, 1654.0, 4124.0]),
            // 05:02 with the game's own offline seconds (Player.log "Earning 11221 seconds"): wheat and stone are the
            // game's counter to the unit (2,447 / 1,682 / 4,106); the 38 wood are the Lumberyard's own units, which
            // landed in the counter after the harvest's end
            ("data/fixtures/harvests/n-20261208-0502/forecast-request-earning.json", [2447.0, 1644.0, 4106.0]),
        ] {
            assert!(root.join(req).exists(), "{req} is missing (repo {})", root.display());
            let out = std::env::temp_dir().join(format!("bxp-forecast-test-{}.json", std::process::id()));
            let args: Vec<String> =
                ["--request", &root.join(req).to_string_lossy(), "--out", &out.to_string_lossy()].iter().map(|s| s.to_string()).collect();
            assert_eq!(super::cmd_forecast(&args), 0, "{req}");
            let got: Value = serde_json::from_str(&std::fs::read_to_string(&out).unwrap()).unwrap();
            let _ = std::fs::remove_file(&out);
            let m = |k: &str| got["keys"][k]["total"]["median"].as_f64().unwrap();
            // cycle 78's wood 57 where the game took 55: inside its float neighbours' 54-58 (the forecast now says so,
            // not "exact"); the test holds what the engine gives so that any change shows
            assert_eq!([m("wheat"), m("wood"), m("stone")], want, "{req}");
        }
    }

    fn forecast_of(req: &str) -> Value {
        let root = super::super::repo();
        assert!(root.join(req).exists(), "{req} is missing (repo {})", root.display());
        let out = std::env::temp_dir().join(format!("bxp-forecast-edge-{}-{}.json", std::process::id(), req.len()));
        let args: Vec<String> =
            ["--request", &root.join(req).to_string_lossy(), "--out", &out.to_string_lossy()].iter().map(|s| s.to_string()).collect();
        assert_eq!(super::cmd_forecast(&args), 0, "{req}");
        let got: Value = serde_json::from_str(&std::fs::read_to_string(&out).unwrap()).unwrap();
        let _ = std::fs::remove_file(&out);
        got
    }

    /// Harvest job 1c0dee (5 Dec 17:51, helper aim written to the bit, 172 Hz fixed frame time): the forecast said wood
    /// 1110, stone 1244, wheat 379, "exact"; the game took 1020 / 1238 / 387. No engine change did it (every engine
    /// from 4 Dec gives 1110 / 1244): the launch sends every worker through a wedge between the new Log Cabin, the
    /// Exorcist and the bottom wall, where single float bits decide the path (the aim's x one ulp off: wood 827; the
    /// launch x one ulp off: every worker lost). The forecast keeps the exact run as its median and now says it is not
    /// exact, with the range its float neighbours give; the game's totals lie in it.
    #[test]
    fn a_knife_edge_launch_is_not_called_exact() {
        let got = forecast_of("data/fixtures/forecast/j1751-20261205-1751/request.json");
        for (k, g) in [("wheat", 387.0), ("wood", 1020.0), ("stone", 1238.0)] {
            let key = &got["keys"][k];
            let t = &key["total"];
            assert_eq!(key["exact"], Value::Bool(false), "{k} is called exact: {key}");
            let (lo, hi) = (t["p10"].as_f64().unwrap(), t["p90"].as_f64().unwrap());
            assert!(lo <= g && g <= hi, "{k}: the game's {g} is outside the forecast's {lo}-{hi}");
        }
        assert!(got["keys"]["wood"]["why"].to_string().contains("knife edge"), "{}", got["keys"]["wood"]["why"]);
        // the exact run itself stays the median (what the one exact run gives). 379 / 1110 / 1244 before 6 Dec: the
        // harvesters stood still through the reload's 11 s offline; with the town's Worker's Guild they run (towntick
        // idle_scale: n-20261205-2216's harvesters gained all 98 town seconds between its saves, 4 of them offline)
        let m = |k: &str| got["keys"][k]["total"]["median"].as_f64().unwrap();
        assert_eq!([m("wheat"), m("wood"), m("stone")], [375.0, 1109.0, 1244.0]);
    }

    /// A launch with an open lane (cycle 78, traced: the game's counters 51 / 55 / 219) is no knife edge, but its path
    /// still turns on single bits by a few units: the range its float neighbours give holds the game's totals.
    #[test]
    fn an_open_launch_moves_by_a_few_units() {
        let got = forecast_of("data/fixtures/harvests/n-20261205-0116/forecast-request.json");
        for (k, g) in [("wheat", 51.0), ("wood", 55.0), ("stone", 219.0)] {
            let key = &got["keys"][k];
            let t = &key["total"];
            let (lo, hi) = (t["p10"].as_f64().unwrap(), t["p90"].as_f64().unwrap());
            assert!(lo <= g && g <= hi, "{k}: the game's {g} is outside the forecast's {lo}-{hi}: {key}");
            assert!(!key["why"].to_string().contains("knife edge"), "{k}: {}", key["why"]);
        }
    }
}
