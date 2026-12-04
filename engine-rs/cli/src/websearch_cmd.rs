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
