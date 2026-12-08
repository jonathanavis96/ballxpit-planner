//! The web app's layout search as JSON: its options, its progress reports and its result. One format for the browser's
//! WebAssembly search (wasm/src/lib.rs `search`) and the helper's native one (`bxp web-search`, run by helper/search.py
//! when the page is connected to a helper), so the same request gives the same result on both.

use crate::layout::{ScoreOpts, SearchOpts, SearchProgress, SearchRun};
use serde_json::{json, Value};
use std::sync::atomic::AtomicBool;
use std::sync::Arc;

/// The search options the page sends (web/app core.ts searchOptions, with searchOne's end times).
pub fn search_opts(ov: &Value, abort: Arc<AtomicBool>) -> Result<SearchOpts, String> {
    Ok(SearchOpts {
        score: ScoreOpts::from_json(ov)?,
        seed: ov.get("seed").and_then(|v| v.as_f64()).unwrap_or(1.0) as u32,
        iters: ov.get("iters").and_then(|v| v.as_u64()).filter(|v| *v > 0),
        seconds: ov.get("seconds").and_then(|v| v.as_f64()),
        plan_seconds: ov.get("planSeconds").and_then(|v| v.as_f64()),
        plan_iters: ov.get("planIters").and_then(|v| v.as_u64()),
        wall_seconds: ov.get("wallSeconds").and_then(|v| v.as_f64()),
        plan_wall_seconds: ov.get("planWallSeconds").and_then(|v| v.as_f64()),
        mix: ov.get("mix").and_then(|v| v.as_u64()).map(|k| k as usize),
        mix_base: ov.get("mixBase").and_then(|v| v.as_u64()).map(|k| k as usize),
        tune_launch: ov.get("tuneLaunch").and_then(|v| v.as_bool()).unwrap_or(true),
        aim_report: ov.get("aimReport").and_then(|v| v.as_bool()).unwrap_or(true),
        abort: Some(abort),
        screen_bests: ov.get("screenBests").and_then(|v| v.as_bool()).unwrap_or(false),
        own_start: ov.get("ownStart").and_then(|v| v.as_str()).map(String::from),
        check_only: ov.get("checkOnly").and_then(|v| v.as_bool()).unwrap_or(false),
        site_swap: ov.get("siteSwap").and_then(|v| v.as_bool()).unwrap_or(false),
        huts: ov.get("huts").and_then(|v| v.as_bool()).unwrap_or(false),
    })
}

/// One progress report as the page reads it (core.ts EngineProgress).
pub fn progress_json(p: &SearchProgress) -> Value {
    let mut msg = json!({"iters": p.iters, "best": p.best, "current": p.current, "elapsedMs": p.elapsed_ms, "phase": p.phase,
                         "harvests": p.harvests, "changed": p.changed});
    if let Some(r) = p.current_rank {
        msg["currentRank"] = json!([r.0, r.1, r.2]);
    }
    if let Some((sites, unlocks)) = &p.current_leaves {
        msg["currentLeaves"] = json!({"sites": sites, "unlocks": unlocks});
    }
    for (key, f) in [("found", &p.found), ("start", &p.start)] {
        let Some(f) = f else { continue };
        let pos = |b: &crate::geometry::Bld| json!({"x": b.x, "y": b.y, "rot": b.rot.rem_euclid(4)});
        msg[key] = json!({
            "layout": Value::Object(f.layout.iter().filter(|b| !b.planned).map(|b| (b.id.to_string(), pos(b))).collect()),
            "planned": f.layout.iter().filter(|b| b.planned).map(|b| json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y, "rot": b.rot.rem_euclid(4)})).collect::<Vec<_>>(),
            "launch": f.launch,
            "staff": Value::Object(f.staff.iter().map(|(k, v)| (k.to_string(), json!(v))).collect()),
        });
        if let Some((jobs, changes, crew)) = &f.staffing {
            msg[key]["staffing"] = jobs.clone();
            msg[key]["staffingChanges"] = changes.clone();
            msg[key]["crew"] = crew.clone();
        }
    }
    msg
}

/// The search's result as the page reads it (core.ts SearchRun).
pub fn result_json(r: SearchRun) -> Value {
    let mut out = r.result;
    out["main"] = json!({"iters": r.main_iters, "elapsedMs": r.main_elapsed_ms, "score": r.main_score});
    out["buildings"] = json!(r.buildings.iter().map(|b| json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": b.planned})).collect::<Vec<_>>());
    out
}

/// The k-th of `jobs` searches' options, as the page builds them from its one request (web/app/src/engine/local.ts argsOf):
/// seed + k, the one search's k-th seed (mix k of mixBase = jobs), one-run scoring in helper aim (every seed, the hand-aim
/// one too: the engine anneals it by hand and judges its best on the one exact run).
pub fn seed_opts(base: &Value, k: usize, jobs: usize) -> Value {
    let mut o = if base.is_object() { base.clone() } else { json!({}) };
    let seed = base.get("seed").and_then(|v| v.as_f64()).unwrap_or(1.0) as i64 + k as i64;
    o["seed"] = json!(seed);
    o["mix"] = json!(k);
    o["mixBase"] = json!(jobs);
    o["oneRun"] = json!(base.get("aim").and_then(|v| v.as_str()) == Some("scripted"));
    o
}

/// The final pick's row of one search's result (result_json): its rank (keep.rs Assess::rank), its total, its next
/// harvests' mean (keep::PickRow).
pub fn pick_row(r: &Value) -> Value {
    json!({"rank": r.get("rank").cloned().unwrap_or(Value::Null), "total": r.pointer("/score/total").cloned().unwrap_or(json!(0.0)),
           "nextMean": r.get("nextMean").cloned().unwrap_or(Value::Null)})
}

/// The pick between the searches' results (None: a search that gave none), as the page makes it: keep::pick_json over
/// their rows, by the total under build first and unlock first when the request has planned buildings. The index into
/// `results`, None when no search answered.
pub fn pick_results(results: &[Option<Value>], base: &Value) -> Option<usize> {
    let idx: Vec<usize> = (0..results.len()).filter(|&i| results[i].is_some()).collect();
    let rows: Vec<Value> = idx.iter().map(|&i| pick_row(results[i].as_ref().unwrap())).collect();
    let by_total = base.get("planned").and_then(|p| p.as_array()).is_some_and(|a| !a.is_empty());
    let got = crate::keep::pick_json(&json!({"rows": rows, "byTotal": by_total}));
    got.get("pick").and_then(|p| p.as_u64()).map(|k| idx[k as usize])
}
