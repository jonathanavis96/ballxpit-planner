//! `bxp preview --save FILE`: the game's aim preview for many launches in one town, for the helper's harvest
//! (helper/engine.py). FILE: meta1.yankai as the game wrote it, or a decoded save (.json).
//!
//! Stays running: one JSON line when the town is built, {"ready": true, "cells": [[x, y], ...], "names": [type#id]},
//! then for each stdin line `X ANGLE` (world x, degrees) one JSON line {"pts", "shapes", "normals", "red"[,
//! "open_end"]}; a line it cannot read gives {"error": ...}. Ends when stdin closes. A town that cannot be built:
//! {"error": ...} and exit 1.

use bxp_engine::decode::read_save;
use bxp_engine::preview::PreviewTown;
use bxp_engine::town::Town;
use serde_json::{json, Value};
use std::io::{BufRead, Write};

fn town_of(path: &str, gd: &bxp_engine::GameData) -> Result<Town, String> {
    let bytes = std::fs::read(path).map_err(|e| format!("{path}: {e}"))?;
    let v: Value = if bytes.first() == Some(&b'{') {
        serde_json::from_slice(&bytes).map_err(|e| format!("{path}: {e}"))?
    } else {
        read_save(&bytes, gd, path).map_err(|e| format!("{path}: {e}"))?
    };
    Town::from_value(v).map_err(|e| format!("{path}: {e}"))
}

fn answer(t: &PreviewTown, line: &str) -> Value {
    let f: Vec<f64> = line.split_whitespace().filter_map(|w| w.parse().ok()).collect();
    if f.len() != 2 || line.split_whitespace().count() != 2 || !f.iter().all(|v| v.is_finite()) {
        return json!({"error": format!("want `X ANGLE`, got {line:?}")});
    }
    let p = t.preview(f[0], f[1]);
    let mut v = json!({"pts": p.pts, "shapes": p.shapes, "normals": p.normals, "red": p.red});
    if let Some(o) = p.open_end {
        v["open_end"] = json!(o);
    }
    v
}

pub fn cmd_preview(args: &[String]) -> i32 {
    let gd = super::game_data();
    let out = std::io::stdout();
    let say = |v: Value| -> bool {
        let mut o = out.lock();
        writeln!(o, "{v}").and_then(|_| o.flush()).is_ok()
    };
    let built = match super::opt(args, "--save") {
        Some(path) => town_of(path, &gd),
        None => Err("preview needs --save FILE".into()),
    };
    let t = match built {
        Ok(t) => PreviewTown::new(&gd, &t),
        Err(e) => {
            say(json!({"error": e}));
            return 1;
        }
    };
    if !say(json!({"ready": true, "cells": t.cells, "names": t.names})) {
        return 1;
    }
    for line in std::io::stdin().lock().lines() {
        let Ok(line) = line else { break };
        if !line.trim().is_empty() && !say(answer(&t, &line)) {
            break;
        }
    }
    0
}
