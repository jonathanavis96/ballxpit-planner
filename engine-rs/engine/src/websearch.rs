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
        clock_scale: ov.get("clockScale").and_then(|v| v.as_f64()),
        t0: ov.get("t0").and_then(|v| v.as_f64()),
        t1: ov.get("t1").and_then(|v| v.as_f64()),
        pocket: ov.get("pocket").and_then(|v| v.as_bool()).unwrap_or(false),
        handover: ov.get("handover").and_then(|v| v.as_bool()).unwrap_or(false),
        library: library_starts(ov.get("library")),
    })
}

/// The layout a search starts from when its options carry one ("startLayout": {id: {x, y, rot}}; a round-2 search,
/// rounds.rs), for `bxp web-search` and the WebAssembly search alike.
pub fn start_layout(ov: &Value) -> Option<crate::town::Layout> {
    let m = ov.get("startLayout")?.as_object()?;
    Some(m.iter().filter_map(|(id, p)| Some((id.parse().ok()?, (p["x"].as_i64()?, p["y"].as_i64()?, p.get("rot").and_then(|r| r.as_i64()).unwrap_or(0))))).collect())
}

/// The rounds of a search the page runs as `jobs` searches (rounds.rs plan_json, on this town's seed list).
pub fn rounds_plan(gd: Arc<crate::GameData>, town: Arc<crate::town::Town>, base: &Value, jobs: usize) -> Result<Value, String> {
    let so = ScoreOpts::from_json(base)?;
    let ctx = crate::layout::ctx_for(gd, town, &so);
    let st = crate::score::build_start(&ctx, &so.start_opts())?;
    let scripted = ctx.aim.get() == crate::harvest::AimMode::Scripted;
    let seeds = crate::onesearch::seeds_with(jobs.max(1), scripted, crate::onesearch::facts(&ctx, &st.start, &st.tiles), None, so.strategy_seeds.unwrap_or(crate::onesearch::STRATEGY_SEEDS));
    Ok(crate::rounds::plan_json(base, &seeds, &[]))
}

/// The shared library's layouts the helper (helper/search.py) and layout.py (--library) add to a search's request:
/// [{layout: [{id, type, lvl, x, y, rot}] as the town that stored it had it, launch: Launch JSON or null, label, dist}].
/// The engine maps each onto this town (layout.rs library_layout), picks which zoned seed starts from which
/// (library_pick) and repairs it (library_start). Anything malformed in it is left out, never an error: a search without
/// them is today's search.
pub fn library_starts(v: Option<&Value>) -> Vec<crate::layout::LibraryStart> {
    let mut out = Vec::new();
    for e in v.and_then(|v| v.as_array()).map(|a| a.as_slice()).unwrap_or(&[]) {
        let Some(list) = e.get("layout").and_then(|m| m.as_array()) else { continue };
        let mut stored = Vec::new();
        for b in list.iter().take(5000) {
            let i = |k: &str| b.get(k).and_then(|x| x.as_i64());
            let (Some(id), Some(ty), Some(x), Some(y)) = (i("id"), b.get("type").and_then(|t| t.as_str()), i("x"), i("y")) else { continue };
            // (a position far off the grid would alias another tile in geometry::tkey: such a building is left out)
            if x.abs() > 1000 || y.abs() > 1000 || b.get("planned").and_then(|p| p.as_bool()).unwrap_or(false) {
                continue;
            }
            stored.push(crate::layout::StoredBld { id, ty: ty.chars().take(48).collect(), lvl: i("lvl").unwrap_or(0), x, y, rot: i("rot").unwrap_or(0).rem_euclid(4) });
        }
        if stored.is_empty() {
            continue;
        }
        // its launch only within the game's limits (x on the bottom row, aim 20-160 degrees, a unit vector); else the town's
        let launch = e.get("launch").and_then(|l| serde_json::from_value::<crate::town::Launch>(l.clone()).ok()).filter(|l| {
            let deg = l.aim[1].atan2(l.aim[0]).to_degrees();
            l.x.is_finite() && (-10.0..=100.0).contains(&l.x) && (l.aim[0].hypot(l.aim[1]) - 1.0).abs() <= 0.01 && (19.99..=160.01).contains(&deg)
        });
        let label = e.get("label").and_then(|l| l.as_str()).unwrap_or("").chars().take(120).collect();
        let dist = e.get("dist").and_then(|d| d.as_f64()).filter(|d| d.is_finite() && *d >= 0.0).unwrap_or(f64::INFINITY);
        out.push(crate::layout::LibraryStart { stored, launch, label, dist });
    }
    out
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
/// harvests' mean, its resource tiles inside the cluster and its ring rule count (keep::PickRow).
pub fn pick_row(r: &Value) -> Value {
    json!({"rank": r.get("rank").cloned().unwrap_or(Value::Null), "total": r.pointer("/score/total").cloned().unwrap_or(json!(0.0)),
           "nextMean": r.get("nextMean").cloned().unwrap_or(Value::Null), "inside": inside_of(r), "ring": crate::keep::ring_of_result(r)})
}

/// A result's resource tiles inside the cluster as the pick counts them: `enclosedRule.inside` while the rule was on, 0 when
/// it was off (measurements) or the result does not say.
pub fn inside_of(r: &Value) -> u64 {
    if r.pointer("/enclosedRule/on").and_then(|v| v.as_bool()) == Some(true) {
        r.pointer("/enclosedRule/inside").and_then(|v| v.as_u64()).unwrap_or(0)
    } else {
        0
    }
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

#[cfg(test)]
mod tests {
    use super::*;

    /// ENCLOSED RULE in the pick between searches (enclosed2, 9 Dec): a search whose pick has fewer resource tiles inside
    /// the cluster wins over a higher-scoring one; a count from a search with the rule off (measurements) is not ranked.
    #[test]
    fn pick_results_ranks_fewer_inside_first() {
        let r = |total: f64, on: bool, inside: u64| Some(json!({"rank": [0, 0, -total], "score": {"total": total}, "enclosedRule": {"on": on, "inside": inside}}));
        assert_eq!(pick_results(&[r(2000.0, true, 3), r(1000.0, true, 0)], &json!({})), Some(1));
        assert_eq!(pick_results(&[r(2000.0, true, 0), r(1000.0, true, 0)], &json!({})), Some(0));
        assert_eq!(pick_results(&[r(2000.0, false, 3), r(1000.0, false, 0)], &json!({})), Some(0));
        assert_eq!(pick_results(&[None, r(900.0, true, 1), r(800.0, true, 0)], &json!({"planned": ["kFarm"]})), Some(2));
        assert_eq!(inside_of(&json!({})), 0);
    }
}
