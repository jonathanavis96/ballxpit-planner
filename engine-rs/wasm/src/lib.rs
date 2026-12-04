//! WebAssembly bindings of the Rust engine (wasm-bindgen). JSON in, JSON out: the shapes of web/engine's contract
//! API (docs/contracts.md section 1), so engine-rs/wasm/js/engine.mjs can offer the same functions to the web app.

use bxp_engine::decode::{read_save_with_launch, TILE};
use bxp_engine::gamedata::GameData;
use bxp_engine::geometry::{layout_of, validate};
use bxp_engine::layout::{self as lay, ScoreOpts, SearchOpts};
use bxp_engine::town::{Layout, Town};
use bxp_engine::writer::{build_save_with, load_plan, load_staffing, WriteError};
use serde_json::{json, Value};
use std::cell::RefCell;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use wasm_bindgen::prelude::*;

mod app;

fn err(e: impl std::fmt::Display) -> JsValue {
    JsValue::from_str(&e.to_string())
}

fn parse(s: &str) -> Result<Value, JsValue> {
    serde_json::from_str(s).map_err(err)
}

fn layout_from(v: &Value) -> Layout {
    let mut out = Layout::new();
    if let Some(o) = v.as_object() {
        for (k, p) in o {
            if let (Ok(id), Some(x), Some(y)) = (k.parse::<i64>(), p.get("x").and_then(|v| v.as_i64()), p.get("y").and_then(|v| v.as_i64())) {
                out.insert(id, (x, y, p.get("rot").and_then(|v| v.as_i64()).unwrap_or(0)));
            }
        }
    }
    out
}

fn bld_from(v: &Value) -> bxp_engine::geometry::Bld {
    bxp_engine::geometry::Bld {
        id: v["id"].as_i64().unwrap_or(0),
        ty: v["type"].as_str().unwrap_or("").to_string(),
        x: v["x"].as_i64().unwrap_or(0),
        y: v["y"].as_i64().unwrap_or(0),
        rot: v["rot"].as_i64().unwrap_or(0),
        lvl: v["lvl"].as_i64().unwrap_or(0),
        state: v["state"].as_str().unwrap_or("kNormal").to_string(),
        planned: v["planned"].as_bool().unwrap_or(false),
    }
}

fn layout_json(l: &Layout) -> Value {
    Value::Object(l.iter().map(|(id, (x, y, r))| (id.to_string(), json!({"x": x, "y": y, "rot": r}))).collect())
}

/// The frame length a fixed frame at `hz` frames a second runs at, exactly as the game reads it back (count
/// round(141120000 / hz) as a float): the frameDt to send with ScoreOpts / Buy next options for a measured refresh
/// rate. undefined for a rate under 1 or not a number.
#[wasm_bindgen(js_name = frameDtForRate)]
pub fn frame_dt_for_rate(hz: f64) -> Option<f64> {
    bxp_engine::harvest::fixed_frame_dt(hz)
}

/// The engine with one game-data bundle loaded (web/app/src/data/gamedata.json).
#[wasm_bindgen]
pub struct WasmEngine {
    gd: Arc<GameData>,
    /// The town setTown cached: a town argument of "" means this one (the web app's worker sends it once per save).
    town: RefCell<Option<Arc<Town>>>,
    /// Buy next in Web Workers (app.rs buyNextStart ...): the job (its coordinator) and a helper's batch.
    buy: RefCell<app::BuyWorker>,
}

impl WasmEngine {
    /// The town of a call: parsed from `town_json`, or the cached one when it is "".
    fn town_of(&self, town_json: &str) -> Result<Arc<Town>, JsValue> {
        if town_json.is_empty() {
            return self.town.borrow().clone().ok_or_else(|| JsValue::from_str("no town: call setTown first"));
        }
        Ok(Arc::new(Town::from_value(parse(town_json)?).map_err(err)?))
    }
}

fn blds_of(s: &str) -> Result<Vec<bxp_engine::geometry::Bld>, JsValue> {
    Ok(parse(s)?.as_array().cloned().unwrap_or_default().iter().map(bld_from).collect())
}

/// A stage's relations as web/app's core.ts reads them: its metrics and reach ([[source id, [reached ids]]]).
fn rel_json(r: &bxp_engine::score::Rel) -> Value {
    let reach: Vec<Value> = r.reach.iter().map(|(k, v)| json!([k, v])).collect();
    json!({"metrics": Value::Object(r.metrics.iter().map(|(k, v)| (k.clone(), v.clone())).collect()), "reach": reach})
}

#[wasm_bindgen]
impl WasmEngine {
    #[wasm_bindgen(constructor)]
    pub fn new(gamedata_json: &str) -> Result<WasmEngine, JsValue> {
        Ok(WasmEngine { gd: Arc::new(GameData::from_json_str(gamedata_json).map_err(err)?), town: RefCell::new(None), buy: RefCell::new(Default::default()) })
    }

    /// setTown(town): cache the town for the calls that take "" as their town.
    #[wasm_bindgen(js_name = setTown)]
    pub fn set_town(&self, town_json: &str) -> Result<(), JsValue> {
        let t = Arc::new(Town::from_value(parse(town_json)?).map_err(err)?);
        *self.town.borrow_mut() = Some(t);
        Ok(())
    }

    /// evaluateBlds(town, blds, base, opts, launch): the scores web/app's core.ts evaluate() needs, from the Bld lists it
    /// built: layout.total_score of the layout (s, r1, r2) and of the base (s0, b1) at `launch` (null: the opts'); with
    /// the simulated harvest also both under the other aim mode (so, so0) and score_blds' harvest summaries. Tiles: the
    /// town's own (ownedTiles(town), no extra chunks, as core.ts loadSave).
    #[wasm_bindgen(js_name = evaluateBlds)]
    pub fn evaluate_blds(&self, town_json: &str, blds_json: &str, base_json: &str, opts_json: &str, launch_json: &str) -> Result<String, JsValue> {
        use bxp_engine::harvest::AimMode;
        use bxp_engine::score::total_score;
        use bxp_engine::sim::{sim_mode, with_aim};
        let town = self.town_of(town_json)?;
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        let ctx = lay::ctx_for(self.gd.clone(), town.clone(), &o);
        let l = blds_of(blds_json)?;
        let base = blds_of(base_json)?;
        let tiles = bxp_engine::geometry::owned_tiles(&town, &[]);
        let lv = parse(launch_json)?;
        let launch: bxp_engine::Launch = if lv.is_null() { ctx.launch.clone() } else { serde_json::from_value(lv).map_err(err)? };
        let (s, r1, r2) = total_score(&ctx, &l, &tiles, &base, &launch);
        let (s0, b1, _) = total_score(&ctx, &base, &tiles, &base, &launch);
        let sim = sim_mode(&ctx);
        let mut out = json!({"s": s, "r1": rel_json(&r1), "r2": r2.as_ref().map(rel_json), "s0": s0,
                             "b1": rel_json(&b1), "sim": sim, "aim": ctx.aim.get().as_str()});
        if sim {
            let other = if ctx.aim.get() == AimMode::Human { AimMode::Scripted } else { AimMode::Human };
            let (so, so0) = with_aim(&ctx, other, None, || {
                (total_score(&ctx, &l, &tiles, &base, &launch).0, total_score(&ctx, &base, &tiles, &base, &launch).0)
            });
            let sc = lay::score_blds(&ctx, &l, &tiles, &base, &launch, false);
            out["so"] = json!(so);
            out["so0"] = json!(so0);
            out["harvest"] = sc.get("harvest").cloned().unwrap_or(Value::Null);
        }
        Ok(out.to_string())
    }

    /// readSaveWithLaunch(bytes): {town, launch} as JSON.
    #[wasm_bindgen(js_name = readSaveWithLaunch)]
    pub fn read_save_with_launch(&self, bytes: &[u8], source: &str) -> Result<String, JsValue> {
        let (town, launch) = read_save_with_launch(bytes, &self.gd, source).map_err(err)?;
        Ok(json!({"town": town, "launch": launch}).to_string())
    }

    /// writeSave(original, plan): the new bytes; the change list via `lastChanges`. Throws "PlanRefused: ..." on refusal.
    /// A plan with a staffing ({building id: CharType | null}) also writes who works where (writer::build_save_with, as
    /// save_layout.py --staff), so the download holds the workers the search scored; `staff` is then the list of
    /// buildings whose worker changed (save_layout.py report["staff"]), else null.
    #[wasm_bindgen(js_name = writeSave)]
    pub fn write_save(&self, original: &[u8], plan_json: &str) -> Result<WriteOut, JsValue> {
        let plan = parse(plan_json)?;
        let r = load_plan(&plan).and_then(|p| {
            let (staff, planned) = load_staffing(&plan)?;
            build_save_with(&self.gd, original, &p.target, &p.types, None, staff.as_ref(), &planned)
        });
        match r {
            Ok(r) => Ok(WriteOut {
                bytes: r.bytes,
                changes: json!(r.moved.iter().map(|m| json!({"id": m.id, "type": m.ty, "from": m.from, "to": m.to})).collect::<Vec<_>>()).to_string(),
                n_buildings: r.n_buildings,
                staff: json!({
                    "changes": r.staff.as_ref().map(|s| s.iter().map(|c| c.to_json()).collect::<Vec<_>>()),
                    "skipped": r.staff_skipped,
                })
                .to_string(),
            }),
            Err(WriteError::Refused(m)) => Err(JsValue::from_str(&format!("PlanRefused: {}", m))),
            Err(WriteError::Other(m)) => Err(JsValue::from_str(&m)),
        }
    }

    /// upgrades(town): the contract's UpgradeRow list.
    pub fn upgrades(&self, town_json: &str) -> Result<String, JsValue> {
        let town = Town::from_value(parse(town_json)?).map_err(err)?;
        Ok(bxp_engine::upgrades::upgrades(&self.gd, &town).to_string())
    }

    /// validate(town, layout, extraChunks): Problem[].
    pub fn validate(&self, town_json: &str, layout_json: &str, extra_json: &str) -> Result<String, JsValue> {
        let town = Town::from_value(parse(town_json)?).map_err(err)?;
        let extra: Vec<(i64, i64)> = serde_json::from_str(extra_json).unwrap_or_default();
        Ok(serde_json::to_string(&validate(&self.gd, &town, &layout_from(&parse(layout_json)?), &extra)).unwrap())
    }

    #[wasm_bindgen(js_name = layoutOf)]
    pub fn layout_of(&self, town_json: &str) -> Result<String, JsValue> {
        let town = Town::from_value(parse(town_json)?).map_err(err)?;
        Ok(layout_json(&layout_of(&town)).to_string())
    }

    pub fn score(&self, town_json: &str, layout_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let town = Arc::new(Town::from_value(parse(town_json)?).map_err(err)?);
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        Ok(lay::score(self.gd.clone(), town, &layout_from(&parse(layout_json)?), &o).map_err(err)?.to_string())
    }

    pub fn relations(&self, town_json: &str, layout_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let town = Arc::new(Town::from_value(parse(town_json)?).map_err(err)?);
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        Ok(lay::relations_view(self.gd.clone(), town, &layout_from(&parse(layout_json)?), &o).map_err(err)?.to_string())
    }

    #[wasm_bindgen(js_name = harvestView)]
    pub fn harvest_view(&self, town_json: &str, layout_json: &str, opts_json: &str, build_all: bool) -> Result<String, JsValue> {
        let town = Arc::new(Town::from_value(parse(town_json)?).map_err(err)?);
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        Ok(lay::harvest_view(self.gd.clone(), town, &layout_from(&parse(layout_json)?), &o, build_all).map_err(err)?.to_string())
    }

    /// harvestViewBlds with a replay (layout.ts harvestViewBlds(..., replay)): buildings as the contract's Bld list,
    /// replay "model" | "save" | null (no timeline).
    #[wasm_bindgen(js_name = harvestViewBlds)]
    #[allow(clippy::too_many_arguments)]
    pub fn harvest_view_blds(&self, town_json: &str, blds_json: &str, base_json: &str, opts_json: &str, launch_json: &str, build_all: bool, replay: &str) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        let ctx = lay::ctx_for(self.gd.clone(), town.clone(), &o);
        let l = blds_of(blds_json)?;
        let base = blds_of(base_json)?;
        let tiles = bxp_engine::geometry::owned_tiles(&town, &o.extra_chunks);
        let lv = parse(launch_json)?;
        let launch: bxp_engine::Launch = if lv.is_null() { ctx.launch.clone() } else { serde_json::from_value(lv).map_err(err)? };
        let rp = match replay {
            "save" => Some(true),
            "model" => Some(false),
            _ => None,
        };
        Ok(lay::harvest_view_blds(&ctx, &l, &tiles, &base, &launch, build_all, rp).to_string())
    }

    #[wasm_bindgen(js_name = aimView)]
    pub fn aim_view(&self, town_json: &str, layout_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let town = Arc::new(Town::from_value(parse(town_json)?).map_err(err)?);
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        Ok(lay::aim_view(self.gd.clone(), town, &layout_from(&parse(layout_json)?), &o).map_err(err)?.to_string())
    }

    #[wasm_bindgen(js_name = launchOnly)]
    pub fn launch_only(&self, town_json: &str, layout_json: &str, opts_json: &str, step_tiles: f64, step_deg: f64) -> Result<String, JsValue> {
        let town = Arc::new(Town::from_value(parse(town_json)?).map_err(err)?);
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        let lv = parse(layout_json)?;
        let l = if lv.is_null() { None } else { Some(layout_from(&lv)) };
        Ok(lay::launch_only(self.gd.clone(), town, l.as_ref(), &o, &mut |_| {}, step_tiles, step_deg).map_err(err)?.to_string())
    }

    /// search(town, start, opts, onProgress): layout.py's search (whole budget). onProgress(json) may return true to
    /// stop early (the best found so far is returned).
    pub fn search(&self, town_json: &str, start_json: &str, opts_json: &str, on_progress: &js_sys::Function) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let ov = parse(opts_json)?;
        let o = ScoreOpts::from_json(&ov).map_err(err)?;
        let sv = parse(start_json)?;
        let start = if sv.is_null() { None } else { Some(layout_from(&sv)) };
        let abort = Arc::new(AtomicBool::new(false));
        let so = SearchOpts {
            score: o,
            seed: ov.get("seed").and_then(|v| v.as_f64()).unwrap_or(1.0) as u32,
            iters: ov.get("iters").and_then(|v| v.as_u64()).filter(|v| *v > 0),
            seconds: ov.get("seconds").and_then(|v| v.as_f64()),
            plan_seconds: ov.get("planSeconds").and_then(|v| v.as_f64()),
            plan_iters: ov.get("planIters").and_then(|v| v.as_u64()),
            wall_seconds: ov.get("wallSeconds").and_then(|v| v.as_f64()),
            plan_wall_seconds: ov.get("planWallSeconds").and_then(|v| v.as_f64()),
            mix: ov.get("mix").and_then(|v| v.as_u64()).map(|k| k as usize),
            tune_launch: ov.get("tuneLaunch").and_then(|v| v.as_bool()).unwrap_or(true),
            aim_report: ov.get("aimReport").and_then(|v| v.as_bool()).unwrap_or(true),
            abort: Some(abort.clone()),
        };
        let this = JsValue::NULL;
        let r = lay::search(
            self.gd.clone(),
            town,
            start.as_ref(),
            &so,
            &mut |p| {
                let mut msg = json!({"iters": p.iters, "best": p.best, "current": p.current, "elapsedMs": p.elapsed_ms, "phase": p.phase,
                                     "harvests": p.harvests, "changed": p.changed});
                if let Some(r) = p.current_rank {
                    msg["currentRank"] = json!([r.0, r.1, r.2]);
                }
                for (key, f) in [("found", &p.found), ("start", &p.start)] {
                    let Some(f) = f else { continue };
                    let pos = |b: &bxp_engine::geometry::Bld| json!({"x": b.x, "y": b.y, "rot": b.rot.rem_euclid(4)});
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
                if let Ok(v) = on_progress.call1(&this, &JsValue::from_str(&msg.to_string())) {
                    if v.as_bool() == Some(true) {
                        abort.store(true, Ordering::Relaxed);
                    }
                }
            },
            &mut |_| {},
        )
        .map_err(err)?;
        let mut out = r.result;
        out["main"] = json!({"iters": r.main_iters, "elapsedMs": r.main_elapsed_ms, "score": r.main_score});
        out["buildings"] = json!(r.buildings.iter().map(|b| json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": b.planned})).collect::<Vec<_>>());
        Ok(out.to_string())
    }

    /// Speed test: `n` harvests of the town's own layout at its launch; returns {harvests, ms, gold}.
    #[wasm_bindgen(js_name = benchHarvests)]
    pub fn bench_harvests(&self, town_json: &str, launch_json: &str, n: u32) -> Result<String, JsValue> {
        use bxp_engine::harvest as hs;
        let town = Town::from_value(parse(town_json)?).map_err(err)?;
        let l = bxp_engine::geometry::town_from_save(&town, &[]);
        let tiles = bxp_engine::geometry::owned_tiles(&town, &[]);
        let field = hs::Field::new(&self.gd, &l, &tiles, &town, None, &hs::FieldOpts::default());
        let crew = hs::crew_from_save(&town, &[], None);
        let stock = hs::stock_from_save(&l, &town);
        let p = hs::pack(&field, &crew, Some(&stock), 0.0, 1.0);
        let ln: bxp_engine::Launch = serde_json::from_str(launch_json).map_err(err)?;
        let t0 = bxp_engine::search::now_ms();
        let (mut gold, mut took, mut bounces, mut walls, mut dur) = (0i64, 0i64, 0i64, 0i64, 0f64);
        for k in 0..n {
            let r = hs::run(&p, ln.x, ln.aim[0], ln.aim[1], k as u64, false, None);
            gold += r.gold;
            took += r.took.iter().map(|&v| v as i64).sum::<i64>();
            bounces += r.bounces.iter().map(|&v| v as i64).sum::<i64>();
            walls += r.wall_bounces;
            dur += r.duration;
        }
        let ms = bxp_engine::search::now_ms() - t0;
        // the checksum: what the run took, its bounces and its duration, summed in run order (bit-comparable)
        Ok(json!({"harvests": n, "ms": ms, "gold": gold, "check": [took, bounces, walls, dur], "tile": TILE}).to_string())
    }
}

/// writeSave's result: the bytes, the change list (JSON) and the number of buildings.
#[wasm_bindgen]
pub struct WriteOut {
    bytes: Vec<u8>,
    changes: String,
    n_buildings: usize,
    staff: String,
}

#[wasm_bindgen]
impl WriteOut {
    #[wasm_bindgen(getter)]
    pub fn bytes(&self) -> Vec<u8> {
        self.bytes.clone()
    }
    #[wasm_bindgen(getter)]
    pub fn changes(&self) -> String {
        self.changes.clone()
    }
    #[wasm_bindgen(getter, js_name = nBuildings)]
    pub fn n_buildings(&self) -> usize {
        self.n_buildings
    }
    /// {"changes": [{id, type, name, from, to}] | null (no staffing in the plan), "skipped": [planned ids]} as JSON.
    #[wasm_bindgen(getter)]
    pub fn staff(&self) -> String {
        self.staff.clone()
    }
}
