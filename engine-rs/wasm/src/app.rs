//! What the web app's engine worker computes (web/app/src/engine/core.ts), in one call per view: the score of the
//! editor's layout with its ranges, rays, rule problems and launch, the values, the harvest and aim views, the best
//! launch, Buy next and the pocket check. Each takes the Bld lists core.ts builds (planner.build_layout) and the
//! options it sends (core.ts engineOpts), on the town setTown cached, and returns plain JSON that core.ts only
//! relabels (planner.state_payload / score_payload shapes). Everything numeric is computed here, bit-identical to
//! tools/ (tools/parity_check.py --engines rust).

use crate::{blds_of, err, parse, rel_json, WasmEngine};
use bxp_engine::decode::TILE;
use bxp_engine::cadence::harvest_cadence;
use bxp_engine::economy::Goal;
use bxp_engine::geometry::{centre, first_hit, occupancy, range_world, tkey, town_from_save, validate_blds, Bld, Hit, Tiles};
use bxp_engine::harvest::AimMode;
use bxp_engine::layout::{self as lay, ScoreOpts};
use bxp_engine::py::{py_hypot, py_round};
use bxp_engine::score::{moved, total_score, values, ScoreCtx, MOVE_COST, W_EMPTY_IN_FIELD, W_HAS_ENTRY, W_LAUNCH_FIRST, W_LAUNCH_REACH, W_LAUNCH_ROW0, W_WALL_EXPOSED};
use bxp_engine::helper::helper_launch;
use bxp_engine::sim::{aim_report, assign_staff, full_launch, launch_exact, launch_info, sim_mode, with_aim};
use bxp_engine::town::Launch;
use serde_json::{json, Value};
use wasm_bindgen::prelude::*;

fn bld_json(b: &Bld) -> Value {
    json!({"id": b.id, "type": b.ty, "x": b.x, "y": b.y, "rot": b.rot, "lvl": b.lvl, "state": b.state, "planned": b.planned})
}

/// The scoring context of a call: core.ts's options on the cached town, and its own tiles (no extra chunks: core.ts
/// scores on the save's tiles).
struct Call {
    ctx: ScoreCtx,
    o: ScoreOpts,
    tiles: Tiles,
}

impl WasmEngine {
    fn call(&self, town_json: &str, opts_json: &str) -> Result<Call, JsValue> {
        let town = self.town_of(town_json)?;
        let o = ScoreOpts::from_json(&parse(opts_json)?).map_err(err)?;
        let ctx = lay::ctx_for(self.gd.clone(), town.clone(), &o);
        let tiles = bxp_engine::geometry::owned_tiles(&town, &[]);
        Ok(Call { ctx, o, tiles })
    }
}

/// planner.ray: the launch line from below row 0 to the first bouncing building or the edge (world units).
fn ray(c: &Call, l: &[Bld], x0: f64, aim: [f64; 2]) -> Value {
    let gd = &*c.ctx.gd;
    let occ = occupancy(gd, l, false);
    let fh = first_hit(gd, l, &occ, &c.tiles, x0, aim);
    let n = py_hypot(aim[0], aim[1]);
    let dx = aim[0] / n;
    let dy = aim[1] / n;
    let (mut x, mut y) = (x0, -0.5 * TILE - 0.01);
    let hit_cells: Vec<i64> = match fh.hit {
        Hit::B(i) => bxp_engine::geometry::cells_of(gd, &l[i]).iter().map(|&(a, b)| tkey(a, b)).collect(),
        _ => vec![],
    };
    let mut end: Option<(f64, f64)> = None;
    for _ in 0..400 {
        x += dx * 0.1;
        y += dy * 0.1;
        let (cx, cy) = (py_round(x / TILE) as i64, py_round(y / TILE) as i64);
        if cy < 0 {
            continue;
        }
        let k = tkey(cx, cy);
        if hit_cells.contains(&k) || !c.tiles.contains(&k) {
            end = Some((x, y));
            break;
        }
    }
    let end = end.unwrap_or((x, y));
    let hit = match fh.hit {
        Hit::B(i) => json!(l[i].id),
        Hit::Edge => json!("edge"),
        Hit::None => Value::Null,
    };
    json!({"from": [x0, -0.5 * TILE], "to": [end.0, end.1], "hit": hit,
           "path": fh.path.iter().map(|&(a, b)| json!([a, b])).collect::<Vec<_>>()})
}

/// The ranges of every harvester, booster and aura (planner: what each reaches comes from the relations).
fn ranges(c: &Call, l: &[Bld]) -> Value {
    let gd = &*c.ctx.gd;
    let mut out = Vec::new();
    for b in l {
        let ro = gd.roles(&b.ty);
        let kind = if ro.harvest.is_some() {
            "harvest"
        } else if ro.has_regrow {
            "regrow"
        } else if ro.aura.is_some() {
            "aura"
        } else {
            continue;
        };
        let sub: Value = if let Some(a) = ro.aura {
            json!(a.as_str())
        } else if let Some((r, _)) = &ro.harvest {
            json!(r)
        } else {
            ro.regrow.clone().map(Value::from).unwrap_or(Value::Null)
        };
        let (sx, sy) = centre(gd, b);
        out.push(json!({"id": b.id, "kind": kind, "sub": sub, "centre": [sx, sy], "r": range_world(gd, b)}));
    }
    Value::Array(out)
}

/// assignStaff for a planned (or unstaffed) Gold Mine, as core.ts did before every score and view.
fn staff(c: &Call, l: &[Bld], only_sim: bool) {
    if (!only_sim || sim_mode(&c.ctx)) && l.iter().any(|b| b.planned && b.ty == "kGoldMine") {
        let launch = c.ctx.launch.clone();
        assign_staff(&c.ctx, l, &c.tiles, &launch, &c.o.staff_types, &mut |_| {});
    }
}

fn staff_json(c: &Call) -> Value {
    Value::Object(c.ctx.staff.borrow().iter().map(|(k, v)| (k.to_string(), Value::from(v.clone()))).collect())
}

#[wasm_bindgen]
impl WasmEngine {
    /// The constants core.ts labels with: the structure weights (layout.W), MOVE_COST, the goals' build-first minimum.
    pub fn constants(&self) -> String {
        let goals: serde_json::Map<String, Value> = ["build", "mixed", "resources", "balanced", "stone", "gold"]
            .iter()
            .map(|g| (g.to_string(), json!(Goal::parse(g).unwrap().site_min_bp())))
            .collect();
        json!({
            "W": {"has_entry": W_HAS_ENTRY, "launch_reach": W_LAUNCH_REACH, "launch_first": W_LAUNCH_FIRST,
                  "launch_row0": W_LAUNCH_ROW0, "wall_exposed": W_WALL_EXPOSED, "empty_in_field": W_EMPTY_IN_FIELD},
            "MOVE_COST": MOVE_COST, "GOAL_SITE_MIN_BP": goals, "TILE": TILE,
            "POCKET_SECS": bxp_engine::pocket::POCKET_SECS, "POCKET_BOX": bxp_engine::pocket::POCKET_BOX,
        })
        .to_string()
    }

    /// Every building type's roles (planner._roles) and footprint in each rotation (cells, w, h).
    #[wasm_bindgen(js_name = typeDefs)]
    pub fn type_defs(&self) -> String {
        let mut out = serde_json::Map::new();
        for t in self.gd.buildings.keys() {
            let fp: Vec<Value> = (0..4)
                .map(|r| {
                    let f = self.gd.footprint(t, r);
                    json!({"cells": f.cells.iter().map(|&(a, b)| json!([a, b])).collect::<Vec<_>>(), "w": f.w, "h": f.h})
                })
                .collect();
            out.insert(t.clone(), json!({"roles": self.gd.roles(t).to_json(), "fp": fp}));
        }
        Value::Object(out).to_string()
    }

    /// harvestCadence(town): harvests per hour of play estimated from the save (layout.harvest_cadence, no history).
    #[wasm_bindgen(js_name = harvestCadence)]
    pub fn harvest_cadence_js(&self, town_json: &str) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        Ok(serde_json::to_string(&harvest_cadence(&town, &[], 6.0, 1.0)).unwrap())
    }

    /// ownedTiles(town, extraChunks): the purchased tiles as [x, y].
    #[wasm_bindgen(js_name = ownedTiles)]
    pub fn owned_tiles_js(&self, town_json: &str, extra_json: &str) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let extra: Vec<(i64, i64)> = serde_json::from_str(extra_json).unwrap_or_default();
        let t = bxp_engine::geometry::owned_tiles(&town, &extra);
        Ok(json!(t.iter().map(|&k| json!([bxp_engine::geometry::tx(k), bxp_engine::geometry::ty(k)])).collect::<Vec<_>>()).to_string())
    }

    /// townFromSave(town, scaffold): the save's buildings as the layout's Bld list (scaffold ids as scaffolds).
    #[wasm_bindgen(js_name = townFromSave)]
    pub fn town_from_save_js(&self, town_json: &str, scaffold_json: &str) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let sc: Vec<i64> = serde_json::from_str(scaffold_json).unwrap_or_default();
        Ok(json!(town_from_save(&town, &sc).iter().map(bld_json).collect::<Vec<_>>()).to_string())
    }

    /// appEvaluate(town, blds, base, opts): core.ts evaluate's numbers for the editor's layout `blds` against the
    /// save's `base`: Gold Mine staff (simulated harvest), layout.total_score of both (s, r1, r2; s0, b1), with the
    /// simulated harvest the other aim mode's scores and score_blds' harvest summaries, the rule problems, the moved
    /// ids, the ranges, the launch rays, the values per unit and the launch (full, exact, rounded).
    #[wasm_bindgen(js_name = appEvaluate)]
    pub fn app_evaluate(&self, town_json: &str, blds_json: &str, base_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let c = self.call(town_json, opts_json)?;
        let ctx = &c.ctx;
        let l = blds_of(blds_json)?;
        let base = blds_of(base_json)?;
        let sim = sim_mode(ctx);
        staff(&c, &l, true);
        let launch = ctx.launch.clone();
        let tiles = &c.tiles;
        let (s, r1, r2) = total_score(ctx, &l, tiles, &base, &launch);
        let (s0, b1, _) = total_score(ctx, &base, tiles, &base, &launch);
        let problems: Vec<String> = validate_blds(&ctx.gd, &l, tiles).into_iter().map(|p| p.message).collect();
        let mv: Vec<i64> = moved(&ctx.gd, &l, &base).into_iter().map(|i| l[i].id).collect();
        let mut rays = vec![ray(&c, &l, launch.x, launch.aim)];
        if let Some(lx) = r1.metrics.get("launch_x").and_then(|v| v.as_f64()) {
            if (lx - launch.x).abs() > 1e-6 {
                let mut r = ray(&c, &l, lx, launch.aim);
                r["alt"] = json!(true);
                rays.push(r);
            }
        }
        let vv = values(ctx);
        let mut out = json!({
            "s": s, "r1": rel_json(&r1), "r2": r2.as_ref().map(rel_json), "s0": s0, "b1": rel_json(&b1), "sim": sim,
            "aim": ctx.aim.get().as_str(), "problems": problems, "moved": mv, "ranges": ranges(&c, &l), "rays": rays,
            "V": Value::Object(vv.0.iter().map(|(k, v)| (k.clone(), json!(v))).collect()),
        });
        if sim {
            let other = if ctx.aim.get() == AimMode::Human { AimMode::Scripted } else { AimMode::Human };
            let (so, so0) = with_aim(ctx, other, None, || {
                (total_score(ctx, &l, tiles, &base, &launch).0, total_score(ctx, &base, tiles, &base, &launch).0)
            });
            let sc = lay::score_blds(ctx, &l, tiles, &base, &launch, false);
            let full = full_launch(&ctx.town, &launch);
            out["so"] = json!(so);
            out["so0"] = json!(so0);
            out["harvest"] = sc.get("harvest").cloned().unwrap_or(Value::Null);
            out["launch"] = json!(full);
            out["launchExact"] = launch_exact(ctx, tiles, &full);
            out["launchInfo"] = launch_info(ctx, &full);
            out["staff"] = staff_json(&c);
        }
        Ok(out.to_string())
    }

    /// appEcon(town, opts): the values (economy.derive_values) and the table that explains them.
    #[wasm_bindgen(js_name = appEcon)]
    pub fn app_econ(&self, town_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let c = self.call(town_json, opts_json)?;
        let vv = values(&c.ctx);
        let rows: Vec<Value> = vv
            .1
            .rows
            .iter()
            .map(|r| json!({"res": r.res, "need": r.need, "have": r.have, "short": r.short, "share": r.share,
                            "income_h": r.income_h, "value": r.value}))
            .collect();
        Ok(json!({"values": Value::Object(vv.0.iter().map(|(k, v)| (k.clone(), json!(v))).collect()), "rows": rows}).to_string())
    }

    /// appHarvestView(town, blds, base, opts, buildAll, replay): the traced harvest at the exact launch, the score's
    /// means and the 64-harvest check of both aim modes (layout.ts harvestViewBlds), a planned Gold Mine staffed first.
    #[wasm_bindgen(js_name = appHarvestView)]
    pub fn app_harvest_view(&self, town_json: &str, blds_json: &str, base_json: &str, opts_json: &str, build_all: bool, replay: &str) -> Result<String, JsValue> {
        let c = self.call(town_json, opts_json)?;
        let l = blds_of(blds_json)?;
        let base = blds_of(base_json)?;
        staff(&c, &l, false);
        let rp = match replay {
            "save" => Some(true),
            "model" => Some(false),
            _ => None,
        };
        let launch = c.ctx.launch.clone();
        Ok(lay::harvest_view_blds(&c.ctx, &l, &c.tiles, &base, &launch, build_all, rp).to_string())
    }

    /// appAimView(town, blds, base, opts): both aim scores, the launch, the aim report and the helper's own launch.
    #[wasm_bindgen(js_name = appAimView)]
    pub fn app_aim_view(&self, town_json: &str, blds_json: &str, base_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let c = self.call(town_json, opts_json)?;
        let ctx = &c.ctx;
        let l = blds_of(blds_json)?;
        let base = blds_of(base_json)?;
        staff(&c, &l, false);
        let launch = ctx.launch.clone();
        let sc = lay::score_blds(ctx, &l, &c.tiles, &base, &launch, true);
        let full = full_launch(&ctx.town, &launch);
        let h = helper_launch(ctx, &l, &c.tiles, &base, &full, sc["scores"]["human"].as_f64());
        Ok(json!({
            "aimMode": ctx.aim.get().as_str(), "scores": sc["scores"], "launch": full,
            "launchExact": launch_exact(ctx, &c.tiles, &full), "launchInfo": launch_info(ctx, &full),
            "aim": aim_report(ctx, &l, &c.tiles, &full, !sc["stage2"].is_null()).to_json(),
            "helper": {"launch": h.launch, "launchExact": launch_exact(ctx, &c.tiles, &h.launch),
                       "launchInfo": launch_info(ctx, &h.launch), "score": h.score, "given": h.given},
        })
        .to_string())
    }

    /// validateBlds(town, blds): layout.validate_blds' problems (overlaps, off the purchased tiles ...) as messages.
    #[wasm_bindgen(js_name = validateBlds)]
    pub fn validate_blds_js(&self, town_json: &str, blds_json: &str) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let l = blds_of(blds_json)?;
        let tiles = bxp_engine::geometry::owned_tiles(&town, &[]);
        let p: Vec<String> = validate_blds(&self.gd, &l, &tiles).into_iter().map(|p| p.message).collect();
        Ok(json!(p).to_string())
    }

    /// buyNext(town, opts, onProgress): tools/buy_next.py (engine-rs buynext.rs) on the town: {out (the ranked rows,
    /// the order, ...), results (per row key: the town, launch, value, rates and the 64-harvest check), base (the
    /// town every row is scored on)}. opts: aim, harvestsPerHour, harvestsPerHourSource, goldPerRun, steps, goal, fps,
    /// frameJitter, frameDouble, frameTriple. onProgress(done, total, what) after each candidate.
    #[wasm_bindgen(js_name = buyNext)]
    pub fn buy_next_js(&self, town_json: &str, opts_json: &str, on_progress: &js_sys::Function) -> Result<String, JsValue> {
        use bxp_engine::buynext::{buy_next, BuyNextOpts};
        let town = self.town_of(town_json)?;
        let ov = parse(opts_json)?;
        let g = |k: &str| ov.get(k).filter(|v| !v.is_null());
        let d = BuyNextOpts::default();
        let opts = BuyNextOpts {
            aim: g("aim").and_then(|v| v.as_str()).and_then(AimMode::parse).unwrap_or(d.aim),
            harvests_per_hour: g("harvestsPerHour").and_then(|v| v.as_f64()).unwrap_or(d.harvests_per_hour),
            harvests_per_hour_source: g("harvestsPerHourSource").and_then(|v| v.as_str()).map(String::from),
            goal: g("goal").and_then(|v| v.as_str()).and_then(Goal::parse).unwrap_or(d.goal),
            gold_per_run: g("goldPerRun").and_then(|v| v.as_f64()),
            steps: g("steps").and_then(|v| v.as_u64()).map(|v| v as usize).unwrap_or(d.steps),
            fps: g("fps").and_then(|v| v.as_f64()).filter(|v| v.is_finite() && *v > 0.0),
            frame_jitter: g("frameJitter").and_then(|v| v.as_f64()).filter(|v| v.is_finite() && *v >= 0.0),
            frame_double: g("frameDouble").and_then(|v| v.as_f64()).filter(|v| (0.0..1.0).contains(v)),
            frame_triple: g("frameTriple").and_then(|v| v.as_f64()).filter(|v| (0.0..1.0).contains(v)),
            ..d
        };
        let this = JsValue::NULL;
        let out = buy_next(self.gd.clone(), &town, &opts, &mut |_| {}, &mut |done, total, what| {
            let _ = on_progress.call3(&this, &JsValue::from(done as u32), &JsValue::from(total as u32), &JsValue::from_str(what));
        });
        let mut results = out.results_json();
        let base = results.as_object_mut().and_then(|m| m.remove("base")).unwrap_or(Value::Null);
        Ok(json!({"out": out.to_json(), "results": results, "base": base}).to_string())
    }

    /// pocketCheck(town, blds, opts, launch, runs, mode, buildAll): layout.pocket_check on the Bld list.
    #[wasm_bindgen(js_name = pocketCheck)]
    #[allow(clippy::too_many_arguments)]
    pub fn pocket_check_js(&self, town_json: &str, blds_json: &str, opts_json: &str, launch_json: &str, runs: u32, mode: &str, build_all: bool) -> Result<String, JsValue> {
        let c = self.call(town_json, opts_json)?;
        let l = blds_of(blds_json)?;
        let lv = parse(launch_json)?;
        let launch: Launch = if lv.is_null() { c.ctx.launch.clone() } else { serde_json::from_value(lv).map_err(err)? };
        let r = bxp_engine::pocket::pocket_check(&c.ctx, &l, &c.tiles, &launch, runs as usize, AimMode::parse(mode),
                                                 bxp_engine::pocket::POCKET_SECS, build_all, None);
        Ok(r.to_json().to_string())
    }

    /// pocketSpans(paths, shapes, box): per worker [secs, t0, t1, shapes] of the longest stay inside a box x box
    /// square (traced paths [x, y, t]; the launch point and the last point are left out).
    #[wasm_bindgen(js_name = pocketSpans)]
    pub fn pocket_spans_js(&self, paths_json: &str, shapes_json: &str, box_: f64) -> Result<String, JsValue> {
        let paths: Vec<Vec<[f64; 3]>> = serde_json::from_str(paths_json).map_err(err)?;
        let shapes: Option<Vec<Vec<i32>>> = serde_json::from_str(shapes_json).map_err(err)?;
        let sp = bxp_engine::pocket::pocket_spans(&paths, shapes.as_deref(), box_);
        Ok(json!(sp.iter().map(|s| s.to_json()).collect::<Vec<_>>()).to_string())
    }
}
