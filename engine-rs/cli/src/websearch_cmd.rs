//! `bxp web-search`: the web app's layout search, native, for the helper (helper/search.py) on the player's PC.
//!
//! stdin: one JSON line {"town": the town the page loaded (core.ts loadSave's EngineTown), "opts": the options the page's
//! WebAssembly search gets (core.ts searchOne)}; later lines: "stop" ends the search at its next report and returns the
//! best layout found so far, as the page's Stop does. stdin closing (the helper gone) stops it the same way.
//! stdout: one JSON line per report, {"progress": ...}, then {"result": ...} or {"error": TEXT}. The same JSON as the
//! wasm search (bxp_engine::websearch), so a request gives the same result here and in the browser.

use bxp_engine::layout as lay;
use bxp_engine::town::Town;
use bxp_engine::websearch;
use serde_json::{json, Value};
use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

pub fn cmd_web_search() -> i32 {
    let stdin = std::io::stdin();
    let mut first = String::new();
    if stdin.lock().read_line(&mut first).unwrap_or(0) == 0 {
        eprintln!("web-search: no request on stdin");
        return 2;
    }
    let out = std::io::stdout();
    let say = |v: Value| {
        let mut o = out.lock();
        let _ = writeln!(o, "{}", v);
        let _ = o.flush();
    };
    let run = || -> Result<Value, String> {
        let req: Value = serde_json::from_str(&first).map_err(|e| format!("web-search: the request is not JSON: {}", e))?;
        let town = Arc::new(Town::from_value(req.get("town").cloned().unwrap_or(Value::Null))?);
        let abort = Arc::new(AtomicBool::new(false));
        let so = websearch::search_opts(req.get("opts").unwrap_or(&Value::Null), abort.clone())?;
        {
            let abort = abort.clone();
            std::thread::spawn(move || {
                for line in std::io::stdin().lock().lines() {
                    match line {
                        Ok(l) if l.trim() == "stop" => break,
                        Ok(_) => continue,
                        Err(_) => break,
                    }
                }
                abort.store(true, Ordering::Relaxed);
            });
        }
        let start = req.get("opts").and_then(websearch::start_layout); // a round-2 search's own start (rounds.rs)
        let r = lay::search(super::game_data(), town, start.as_ref(), &so, &mut |p| say(json!({"progress": websearch::progress_json(p)})), &mut |_| {})?;
        Ok(websearch::result_json(r))
    };
    match run() {
        Ok(r) => say(json!({"result": r})),
        Err(e) => say(json!({"error": e})),
    }
    0
}

/// `bxp one-search [--request FILE]` (stdin without --request): the page's whole search in one call, for layout.py and
/// tools/websearch_repro.py: {"town", "opts" (the page's request, as `web-search` takes one seed's), "jobs"} -> `jobs`
/// searches side by side (websearch::seed_opts k: seed + k, the one search's k-th seed), each exactly a `web-search`
/// (lay::search), and the pick between them (websearch::pick_results, the page's rule). "only": [k] runs just those
/// searches of the jobs. "elite": {"entries", "seeds", "update", "saveTag", "now"}: the elite archive (elite.rs, layout.py
/// ELITE): its entries that fit the town are candidates of the pick (checked as they are) and the best ones start the
/// zoned seeds (elite::seed_plan); with "update" the archive after the search comes back as "elite". "known": [plan files'
/// JSON, each with its "label"]: earlier plans (layout.py --known), fitted to this town as an elite entry is (elite::repair,
/// launch_of) and candidates of the pick checked as they are, after the elite entries; they start no search. stdout: one JSON line
/// {"seeds": [each search's result, or {"error"}], "round2": [round 2's searches' results (rounds.rs; empty without
/// rounds)], "candidates": [the elite entries' results, then the earlier plans'], "pick": index into seeds, round2 and candidates in that order, or
/// null, "rounds": whether the rounds ran (its line in "notes" says why or why not), "result": the pick's result, "elite": [entries], "notes": [...]}. No progress lines.
pub fn cmd_one_search(args: &[String]) -> i32 {
    let text = match args.iter().position(|a| a == "--request").and_then(|i| args.get(i + 1)) {
        Some(p) => std::fs::read_to_string(p).unwrap_or_default(),
        None => {
            let mut s = String::new();
            let _ = std::io::Read::read_to_string(&mut std::io::stdin(), &mut s);
            s
        }
    };
    match one_search(&text) {
        Ok(v) => {
            println!("{}", v);
            0
        }
        Err(e) => {
            println!("{}", json!({"error": e}));
            1
        }
    }
}

fn one_search(text: &str) -> Result<Value, String> {
    use bxp_engine::{elite, keep, onesearch};
    let t_in = bxp_engine::search::now_ms();
    let req: Value = serde_json::from_str(text).map_err(|e| format!("one-search: the request is not JSON: {}", e))?;
    let town = Arc::new(Town::from_value(req.get("town").cloned().unwrap_or(Value::Null))?);
    let mut base = req.get("opts").cloned().unwrap_or(Value::Null);
    // the save's own launch, fixed for every search of the run (as the page sends saveLaunch): a search given its own
    // launch (an elite entry, a round-2 start) must not make that the save's (its workers and order are the save's)
    if base.is_object() && base.get("saveLaunch").is_none_or(|v| v.is_null()) {
        let so = bxp_engine::layout::ScoreOpts::from_json(&base)?;
        let sl = lay::ctx_for(super::game_data(), town.clone(), &so).save_launch.clone();
        base["saveLaunch"] = serde_json::to_value(&sl).map_err(|e| e.to_string())?;
    }
    let jobs = req.get("jobs").and_then(|v| v.as_u64()).unwrap_or(1).max(1) as usize;
    // "only": [k, ...]: just these of the jobs searches (layout.py --chain K: one chain of the whole search)
    let mut only: Vec<usize> = match req.get("only").and_then(|v| v.as_array()) {
        Some(a) => a.iter().filter_map(|k| k.as_u64()).map(|k| k as usize).filter(|&k| k < jobs).collect(),
        None => (0..jobs).collect(),
    };
    let mut seen = std::collections::HashSet::new();
    only.retain(|k| seen.insert(*k)); // each search once (the rounds find a search by its place)
    let gd = super::game_data();
    let mut notes: Vec<String> = Vec::new();
    // THE ELITE ARCHIVE: the entries that fit this town, best first by their value here, as (kind, layout, launch, origin)
    let el = req.get("elite").filter(|e| e.get("entries").and_then(|x| x.as_array()).is_some_and(|a| !a.is_empty()));
    let mut fit: Vec<(String, bxp_engine::town::Layout, Value, String)> = Vec::new();
    let mut seeded: std::collections::HashMap<usize, usize> = std::collections::HashMap::new();
    if let Some(el) = el {
        let so = bxp_engine::layout::ScoreOpts::from_json(&base)?;
        let ctx = lay::ctx_for(gd.clone(), town.clone(), &so);
        let st = lay::layout_blds(&ctx, None, &so)?;
        let mut v: Vec<(f64, String, bxp_engine::town::Layout, Value, String)> = Vec::new();
        for e in el["entries"].as_array().unwrap() {
            let kind = e.get("kind").and_then(|k| k.as_str()).unwrap_or("").to_string();
            let tag = format!("{} ({:.1} on {})", kind, e.get("value").and_then(|x| x.as_f64()).unwrap_or(0.0),
                              e.get("save_tag").and_then(|x| x.as_str()).unwrap_or("?"));
            match elite::repair(&gd, &st.l, e, &st.tiles) {
                Ok((l, note)) => {
                    let ln = elite::launch_of(&ctx, &st.tiles, e, &ctx.launch);
                    let a = keep::assess(&ctx, &l, &st.tiles, &st.base, &ln);
                    let origin = format!("elite {}{}", tag, note.map(|n| format!("; {n}")).unwrap_or_default());
                    let lay_: bxp_engine::town::Layout = l.iter().map(|b| (b.id, (b.x, b.y, b.rot))).collect();
                    v.push((a.pick, kind, lay_, serde_json::to_value(&ln).unwrap(), origin));
                }
                Err(why) => notes.push(format!("elite archive: {tag} left out: {why}")),
            }
        }
        v.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
        fit = v.into_iter().map(|(_, k, l, ln, o)| (k, l, ln, o)).collect();
        let scripted = ctx.aim.get() == bxp_engine::harvest::AimMode::Scripted;
        let seeds = onesearch::seeds_with(jobs, scripted, onesearch::facts(&ctx, &st.l, &st.tiles), None, so.strategy_seeds.unwrap_or(onesearch::STRATEGY_SEEDS));
        let n = el.get("seeds").and_then(|x| x.as_u64()).map(|x| x as usize);
        for (i, k) in elite::seed_plan(&seeds, n).into_iter().enumerate() {
            if i < fit.len() {
                seeded.insert(k, i);
            }
        }
        notes.push(format!("elite archive: {} entries, {} fit this town, {} seeds start from them", el["entries"].as_array().unwrap().len(), fit.len(), seeded.len()));
    }
    // EARLIER PLANS (layout.py --known): fitted as the archive's entries are, checked as they are, never a search's start
    if let Some(ks) = req.get("known").and_then(|k| k.as_array()).filter(|a| !a.is_empty()) {
        let so = bxp_engine::layout::ScoreOpts::from_json(&base)?;
        let ctx = lay::ctx_for(gd.clone(), town.clone(), &so);
        let st = lay::layout_blds(&ctx, None, &so)?;
        let n0 = fit.len();
        for e in ks {
            let label = e.get("label").and_then(|x| x.as_str()).unwrap_or("?");
            match elite::repair(&gd, &st.l, e, &st.tiles) {
                Ok((l, note)) => {
                    let ln = elite::launch_of(&ctx, &st.tiles, e, &ctx.launch);
                    let lay_: bxp_engine::town::Layout = l.iter().map(|b| (b.id, (b.x, b.y, b.rot))).collect();
                    let origin = format!("earlier plan: {label}{}", note.map(|n| format!("; {n}")).unwrap_or_default());
                    // no kind: the elite archive's update skips it (an earlier plan is a candidate, never an archive entry)
                    fit.push((String::new(), lay_, serde_json::to_value(&ln).unwrap(), origin));
                }
                Err(why) => notes.push(format!("earlier plan {label} left out: {why}")),
            }
        }
        notes.push(format!("earlier plans: {} given, {} fit this town", ks.len(), fit.len() - n0));
    }
    // the searches and the elite entries' checks, side by side
    let mut tasks: Vec<(Value, Option<bxp_engine::town::Layout>)> = Vec::new();
    for &k in &only {
        let mut o = websearch::seed_opts(&base, k, jobs);
        let mut start = None;
        if let Some(&i) = seeded.get(&k) {
            let (_, l, ln, origin) = &fit[i];
            o["ownStart"] = json!(origin);
            o["launch"] = ln.clone();
            start = Some(l.clone());
        }
        tasks.push((o, start));
    }
    for (_, l, ln, origin) in &fit {
        let mut o = base.clone();
        for k in ["iters", "seconds", "wallSeconds", "planWallSeconds", "mix", "mixBase"] {
            if let Some(m) = o.as_object_mut() {
                m.remove(k);
            }
        }
        o["checkOnly"] = json!(true);
        o["ownStart"] = json!(origin);
        o["launch"] = ln.clone();
        tasks.push((o, Some(l.clone())));
    }
    // THE ROUNDS (rounds.rs): with a budget of 20 minutes or more in helper aim, the seeds that rebuild the town relay through
    // two rounds while the others search the whole budget (never for a part of the run: "only")
    let rplan = if only.len() == jobs {
        let so = bxp_engine::layout::ScoreOpts::from_json(&base)?;
        let ctx = lay::ctx_for(gd.clone(), town.clone(), &so);
        let st = lay::layout_blds(&ctx, None, &so)?;
        let scripted = ctx.aim.get() == bxp_engine::harvest::AimMode::Scripted;
        let seeds = onesearch::seeds_with(jobs, scripted, onesearch::facts(&ctx, &st.l, &st.tiles), None, so.strategy_seeds.unwrap_or(onesearch::STRATEGY_SEEDS));
        let skip: Vec<usize> = seeded.keys().copied().collect();
        bxp_engine::rounds::plan_json(&base, &seeds, &skip)
    } else {
        json!({"on": false, "why": "rounds: off (a part of the run: only some of its searches)"})
    };
    notes.push(rplan["why"].as_str().unwrap_or("").to_string());
    // BXP_ONESEARCH_LOG=1: each search's log on stderr, with the seconds since this call began (where a search's time goes)
    let log_on = std::env::var("BXP_ONESEARCH_LOG").is_ok_and(|v| !v.is_empty() && v != "0");
    let run = |ov: &Value, start: &Option<bxp_engine::town::Layout>| -> Result<Value, String> {
        let so = websearch::search_opts(ov, Arc::new(AtomicBool::new(false)))?;
        // BXP_SEARCH_LOG=1 (diagnostics): every search's own log on stderr, each line led by its seed
        let say = std::env::var("BXP_SEARCH_LOG").is_ok_and(|v| v != "0");
        let seed = ov.get("seed").and_then(|v| v.as_i64()).unwrap_or(-1);
        let mix = ov.get("mix").and_then(|v| v.as_i64()).unwrap_or(-1);
        let mut log = |m: String| {
            if say {
                eprintln!("[seed {seed}] {m}");
            }
            if log_on {
                eprintln!("[{:7.2} s] mix {mix}: {m}", (bxp_engine::search::now_ms() - t_in) / 1000.0);
            }
        };
        let r = lay::search(gd.clone(), town.clone(), start.as_ref(), &so, &mut |_| {}, &mut log)?;
        if log_on {
            eprintln!("[{:7.2} s] mix {mix}: answered", (bxp_engine::search::now_ms() - t_in) / 1000.0);
        }
        Ok(websearch::result_json(r))
    };
    let run = &run;
    let t0 = bxp_engine::search::now_ms();
    let relay: Vec<usize> = if rplan["on"].as_bool() == Some(true) {
        rplan["relay"].as_array().map(|a| a.iter().filter_map(|k| k.as_u64()).map(|k| k as usize).collect()).unwrap_or_default()
    } else {
        vec![]
    };
    let pos = |k: usize| only.iter().position(|&q| q == k).unwrap();
    // what this call did before the searches start (the elite entries and earlier plans fitted, the rounds planned) comes
    // off each one's wall time: the request's time is the whole call's
    let spent = (t0 - t_in) / 1000.0;
    for (o, _) in tasks.iter_mut() {
        for key in ["wallSeconds", "planWallSeconds"] {
            if let Some(x) = o.get(key).and_then(|v| v.as_f64()) {
                o[key] = json!((x - spent).max(0.05));
            }
        }
    }
    // round 1's searches: their share of the budget, the rebuild seeds on part of the harvest clock, the hand-over row
    let share = rplan["share"].as_f64().unwrap_or(1.0);
    for &k in &relay {
        let o = &mut tasks[pos(k)].0;
        if let Some(m) = rplan["round1"][k.to_string()].as_object() {
            for (key, v) in m {
                o[key] = v.clone();
            }
        }
        if o.get("iters").and_then(|v| v.as_u64()).unwrap_or(0) == 0 {
            for key in ["seconds", "wallSeconds"] {
                if let Some(x) = o.get(key).and_then(|v| v.as_f64()) {
                    o[key] = json!(x * share);
                }
            }
        }
    }
    let tasks = &tasks;
    let (results, r2_results): (Vec<Result<Value, String>>, Vec<Result<Value, String>>) = std::thread::scope(|sc| {
        let hs: Vec<_> = tasks.iter().enumerate().filter(|(i, _)| !relay.iter().any(|&k| pos(k) == *i)).map(|(i, (ov, st))| (i, sc.spawn(move || run(ov, st)))).collect();
        let r1: Vec<(usize, Result<Value, String>)> = relay
            .iter()
            .map(|&k| (pos(k), &tasks[pos(k)]))
            .map(|(i, (ov, st))| (i, sc.spawn(move || run(ov, st))))
            .collect::<Vec<_>>()
            .into_iter()
            .map(|(i, h)| (i, h.join().unwrap_or_else(|_| Err("the search panicked".into()))))
            .collect();
        // the hand-over and round 2
        let mut r2: Vec<Result<Value, String>> = Vec::new();
        let mut r2_tasks: Vec<(Value, Option<bxp_engine::town::Layout>)> = Vec::new();
        if !relay.is_empty() {
            let rows: Vec<Value> = relay
                .iter()
                .zip(&r1)
                .map(|(&k, (i, r))| json!({"k": k, "seed": tasks[*i].0["seed"], "handover": r.as_ref().ok().and_then(|v| v.get("handover").cloned())}))
                .collect();
            let next = bxp_engine::rounds::next_json(&json!({"relay": rows, "opts": base}));
            let left = (base.get("wallSeconds").or(base.get("seconds")).and_then(|v| v.as_f64()).unwrap_or(0.0) - (bxp_engine::search::now_ms() - t_in) / 1000.0).max(5.0);
            for q in next["round2"].as_array().cloned().unwrap_or_default() {
                let mut o = base.clone();
                for key in ["mix", "mixBase"] {
                    if let Some(m) = o.as_object_mut() {
                        m.remove(key);
                    }
                }
                if let Some(m) = q["opts"].as_object() {
                    for (key, v) in m {
                        o[key] = v.clone();
                    }
                }
                o["oneRun"] = json!(base.get("aim").and_then(|v| v.as_str()) == Some("scripted"));
                if o.get("iters").and_then(|v| v.as_u64()).unwrap_or(0) == 0 {
                    for key in ["seconds", "wallSeconds"] {
                        if o.get(key).is_some() {
                            o[key] = json!(left);
                        }
                    }
                }
                let start: bxp_engine::town::Layout = q["start"]
                    .as_object()
                    .map(|m| m.iter().filter_map(|(id, p)| Some((id.parse().ok()?, (p["x"].as_i64()?, p["y"].as_i64()?, p["rot"].as_i64()?)))).collect())
                    .unwrap_or_default();
                r2_tasks.push((o, Some(start)));
            }
            notes.push(next["note"].as_str().unwrap_or("").to_string());
            r2 = r2_tasks.into_iter().map(|(ov, st)| sc.spawn(move || run(&ov, &st))).collect::<Vec<_>>().into_iter().map(|h| h.join().unwrap_or_else(|_| Err("the search panicked".into()))).collect();
        }
        let mut out: Vec<Option<Result<Value, String>>> = (0..tasks.len()).map(|_| None).collect();
        for (i, h) in hs {
            out[i] = Some(h.join().unwrap_or_else(|_| Err("the search panicked".into())));
        }
        for (i, r) in r1 {
            out[i] = Some(r);
        }
        (out.into_iter().map(|r| r.unwrap()).collect(), r2)
    });
    // seeds, then round 2's searches, then the elite entries' checks
    let n_seeds = only.len();
    let n_r2 = r2_results.len();
    let mut results = results;
    let cands: Vec<Result<Value, String>> = results.split_off(n_seeds);
    let results: Vec<Result<Value, String>> = results.into_iter().chain(r2_results).chain(cands).collect();
    let ok: Vec<Option<Value>> = results.iter().map(|r| r.as_ref().ok().cloned()).collect();
    let pick = websearch::pick_results(&ok, &base);
    let all: Vec<Value> = results.into_iter().map(|r| r.unwrap_or_else(|e| json!({"error": e}))).collect();
    let result = pick.map(|k| all[k].clone()).unwrap_or(Value::Null);
    let mut out = json!({"seeds": all[..n_seeds], "round2": all[n_seeds..n_seeds + n_r2], "candidates": all[n_seeds + n_r2..],
                         "pick": pick, "result": result, "notes": notes, "rounds": rplan["on"].as_bool() == Some(true)});
    // the archive after this search: every kind's best acceptable layout, the entries' own included (elite::update)
    if let Some(el) = el.filter(|e| e.get("update").and_then(|u| u.as_bool()).unwrap_or(false)) {
        let lin: Vec<String> = (0..all.len())
            .map(|i| {
                if i < n_seeds {
                    match seeded.get(&only[i]) {
                        Some(&e) => fit[e].0.clone(),
                        None => elite::lineage_of(all[i].get("seedOrigin").and_then(|o| o.as_str()).unwrap_or("the save")).to_string(),
                    }
                } else if i < n_seeds + n_r2 {
                    elite::lineage_of(all[i].get("seedOrigin").and_then(|o| o.as_str()).unwrap_or("round 2: ")).to_string()
                } else {
                    fit[i - n_seeds - n_r2].0.clone()
                }
            })
            .collect();
        let parsed: Vec<Option<(Vec<bxp_engine::geometry::Bld>, bxp_engine::town::Launch, f64, bool)>> = all
            .iter()
            .map(|r| {
                let rk = r.get("rank")?.as_array()?;
                let l: Vec<bxp_engine::geometry::Bld> = r.get("buildings")?.as_array()?.iter().map(|b| bxp_engine::geometry::Bld {
                    id: b["id"].as_i64().unwrap_or(0), ty: b["type"].as_str().unwrap_or("").into(), x: b["x"].as_i64().unwrap_or(0),
                    y: b["y"].as_i64().unwrap_or(0), rot: b["rot"].as_i64().unwrap_or(0), lvl: b["lvl"].as_i64().unwrap_or(0),
                    state: b["state"].as_str().unwrap_or("kNormal").into(), planned: b["planned"].as_bool().unwrap_or(false),
                }).collect();
                let ln: bxp_engine::town::Launch = serde_json::from_value(r.get("launch")?.clone()).ok()?;
                let ok = rk.first()?.as_u64()? == 0 && rk.get(1)?.as_u64()? == 0;
                Some((l, ln, -rk.get(2)?.as_f64()?, ok))
            })
            .collect();
        let rows: Vec<elite::Row> = parsed
            .iter()
            .zip(&lin)
            .zip(&all)
            .filter_map(|((p, k), r)| {
                let (l, ln, v, ok) = p.as_ref()?;
                Some(elite::Row { kind: k.clone(), value: *v, ok: *ok, label: r.get("seedOrigin").and_then(|o| o.as_str()).unwrap_or("").into(), layout: l, launch: ln })
            })
            .collect();
        let aim = base.get("aim").and_then(|a| a.as_str()).unwrap_or("human");
        let entries = elite::update(&town, &rows, el.get("saveTag").and_then(|t| t.as_str()).unwrap_or("?"), aim,
                                    base.get("frameDt").and_then(|f| f.as_f64()), el.get("now").and_then(|t| t.as_str()).unwrap_or(""));
        out["elite"] = json!(entries);
    }
    Ok(out)
}
