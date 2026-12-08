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
        let r = lay::search(super::game_data(), town, None, &so, &mut |p| say(json!({"progress": websearch::progress_json(p)})), &mut |_| {})?;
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
/// zoned seeds (elite::seed_plan); with "update" the archive after the search comes back as "elite". stdout: one JSON line
/// {"seeds": [each search's result, or {"error"}], "candidates": [the elite entries' results], "pick": index into seeds
/// followed by candidates, or null, "result": the pick's result, "elite": [entries], "notes": [...]}. No progress lines.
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
    let req: Value = serde_json::from_str(text).map_err(|e| format!("one-search: the request is not JSON: {}", e))?;
    let town = Arc::new(Town::from_value(req.get("town").cloned().unwrap_or(Value::Null))?);
    let base = req.get("opts").cloned().unwrap_or(Value::Null);
    let jobs = req.get("jobs").and_then(|v| v.as_u64()).unwrap_or(1).max(1) as usize;
    // "only": [k, ...]: just these of the jobs searches (layout.py --chain K: one chain of the whole search)
    let only: Vec<usize> = match req.get("only").and_then(|v| v.as_array()) {
        Some(a) => a.iter().filter_map(|k| k.as_u64()).map(|k| k as usize).filter(|&k| k < jobs).collect(),
        None => (0..jobs).collect(),
    };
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
        let seeds = onesearch::seeds_for(jobs, scripted, onesearch::facts(&ctx, &st.l, &st.tiles), None);
        let n = el.get("seeds").and_then(|x| x.as_u64()).map(|x| x as usize);
        for (i, k) in elite::seed_plan(&seeds, n).into_iter().enumerate() {
            if i < fit.len() {
                seeded.insert(k, i);
            }
        }
        notes.push(format!("elite archive: {} entries, {} fit this town, {} seeds start from them", el["entries"].as_array().unwrap().len(), fit.len(), seeded.len()));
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
    let results: Vec<Result<Value, String>> = std::thread::scope(|sc| {
        let hs: Vec<_> = tasks
            .iter()
            .map(|(ov, start)| {
                let (gd, town) = (gd.clone(), town.clone());
                sc.spawn(move || -> Result<Value, String> {
                    let so = websearch::search_opts(ov, Arc::new(AtomicBool::new(false)))?;
                    let r = lay::search(gd, town, start.as_ref(), &so, &mut |_| {}, &mut |_| {})?;
                    Ok(websearch::result_json(r))
                })
            })
            .collect();
        hs.into_iter().map(|h| h.join().unwrap_or_else(|_| Err("the search panicked".into()))).collect()
    });
    let ok: Vec<Option<Value>> = results.iter().map(|r| r.as_ref().ok().cloned()).collect();
    let pick = websearch::pick_results(&ok, &base);
    let all: Vec<Value> = results.into_iter().map(|r| r.unwrap_or_else(|e| json!({"error": e}))).collect();
    let result = pick.map(|k| all[k].clone()).unwrap_or(Value::Null);
    let mut out = json!({"seeds": all[..only.len()], "candidates": all[only.len()..], "pick": pick, "result": result, "notes": notes});
    // the archive after this search: every kind's best acceptable layout, the entries' own included (elite::update)
    if let Some(el) = el.filter(|e| e.get("update").and_then(|u| u.as_bool()).unwrap_or(false)) {
        let lin: Vec<String> = (0..all.len())
            .map(|i| {
                if i < only.len() {
                    match seeded.get(&only[i]) {
                        Some(&e) => fit[e].0.clone(),
                        None => elite::lineage_of(all[i].get("seedOrigin").and_then(|o| o.as_str()).unwrap_or("the save")).to_string(),
                    }
                } else {
                    fit[i - only.len()].0.clone()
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
