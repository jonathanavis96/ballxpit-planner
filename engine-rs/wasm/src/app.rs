//! What the web app's engine worker computes (web/app/src/engine/core.ts), in one call per view: the score of the
//! editor's layout with its ranges, rays, rule problems and launch, the values, the harvest and aim views, the best
//! launch, Buy next and the pocket check. Each takes the Bld lists core.ts builds (planner.build_layout) and the
//! options it sends (core.ts engineOpts), on the town setTown cached, and returns plain JSON that core.ts only
//! relabels (planner.state_payload / score_payload shapes). Everything numeric is computed here.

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
            // what the built buildings with a worker make per hour between harvests (economy.rs evaluate: hourly)
            "hourly": Value::Object(bxp_engine::economy::RES.iter().zip(r1.economy.hourly.iter()).map(|(k, v)| (k.to_string(), json!(v))).collect()),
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
            if full.staff.is_some() {
                let (jobs, changes, crew) = bxp_engine::staffing::plan_json(ctx, &l, &bxp_engine::sim::stage_mask(&l, false), &full);
                out["staffing"] = jobs;
                out["staffingChanges"] = changes;
                out["crew"] = crew;
            }
        }
        Ok(out.to_string())
    }

    /// appAssess(town, blds, base, opts): how the final pick ranks a layout at the opts' launch and staff (keep.rs
    /// Assess::rank, lower is better): {"rank": [sites unreached, unlocks open, -check score], "ring", "text"}. For a search that
    /// was stopped before its own checks.
    #[wasm_bindgen(js_name = appAssess)]
    pub fn app_assess(&self, town_json: &str, blds_json: &str, base_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let c = self.call(town_json, opts_json)?;
        let l = blds_of(blds_json)?;
        let base = blds_of(base_json)?;
        let a = bxp_engine::keep::assess(&c.ctx, &l, &c.tiles, &base, &c.ctx.launch);
        let r = a.rank();
        // its ring rule count (0 with the rule off): a stopped search's pick ranks it under build first and unlock first,
        // above the score, as the full search's pick does (keep::PickRow ring; review of #424)
        let ring = if c.ctx.reach && c.ctx.ring {
            let mk = bxp_engine::reach::marks(&c.ctx, &l, &c.ctx.launch, c.ctx.edge_hard && c.ctx.det());
            bxp_engine::reach::ring_count(&c.ctx.gd, &l, &mk)
        } else {
            0
        };
        Ok(json!({"rank": [r.0, r.1, r.2], "ring": ring, "text": a.text(), "leaves": {"sites": a.unreached_names, "unlocks": a.unlock_names}}).to_string())
    }

    /// moveOrder(town, blds, base, budgetMs): the order of moves the game can follow from base to blds (order.rs), found
    /// within budgetMs: {ok, steps: [{step, id, from, to, turns, parking}], error, shortest}.
    #[wasm_bindgen(js_name = moveOrder)]
    pub fn move_order_js(&self, town_json: &str, blds_json: &str, base_json: &str, budget_ms: f64) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let tiles = bxp_engine::geometry::owned_tiles(&town, &[]);
        let target = blds_of(blds_json)?.iter().filter(|b| !b.planned).map(|b| (b.id, (b.x, b.y, b.rot))).collect();
        let o = bxp_engine::order::move_order(&self.gd, &blds_of(base_json)?, &tiles, &target, budget_ms);
        serde_json::to_string(&o).map_err(err)
    }

    /// stepOrder(before, after, budgetMs): one purchase's moves in the game's order (order.rs step_order): from the town
    /// before it to the town after it, what it removes gone first and the land it buys owned first; {ok, steps: [{step, id,
    /// from, to, turns, parking}], error, shortest}.
    #[wasm_bindgen(js_name = stepOrder)]
    pub fn step_order_js(&self, before_json: &str, after_json: &str, budget_ms: f64) -> Result<String, JsValue> {
        let (b, a) = (self.town_of(before_json)?, self.town_of(after_json)?);
        serde_json::to_string(&bxp_engine::order::step_order(&self.gd, &b, &a, budget_ms)).map_err(err)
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
        let (average, min, max, mines) = bxp_engine::economy::gold_range(&c.ctx.gd, &c.ctx.town);
        Ok(json!({"values": Value::Object(vv.0.iter().map(|(k, v)| (k.clone(), json!(v))).collect()), "rows": rows,
                  "gold_range": {"average": average, "min": min, "max": max, "mines": mines}}).to_string())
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

    /// buyNext(town, opts, onProgress): tools/buy_next.py (engine-rs buynext.rs) on the town, in this worker alone:
    /// {out (the ranked rows, the order, ...), results (per row key: the town, launch, value, rates and the 64-harvest
    /// check), base (the town every row is scored on)}. opts: aim, harvestsPerHour, harvestsPerHourSource, goldPerRun,
    /// steps, goal, fps, frameJitter, frameDouble, frameTriple, frameDt (a fixed frame time in seconds: frameDtForRate),
    /// group, relaid and levels (both on unless false), values ("plan" | "next"), replace, trapVeto, deadPenalty, swaps,
    /// trapBounces. onProgress(done, total, what) after each candidate.
    /// (The site runs the same job on several workers: buyNextStart.)
    #[wasm_bindgen(js_name = buyNext)]
    pub fn buy_next_js(&self, town_json: &str, opts_json: &str, on_progress: &js_sys::Function) -> Result<String, JsValue> {
        use bxp_engine::buynext::buy_next;
        let town = self.town_of(town_json)?;
        let opts = buy_opts(opts_json)?;
        let this = JsValue::NULL;
        let out = buy_next(self.gd.clone(), &town, &opts, &mut |_| {}, &mut |done, total, what| {
            let _ = on_progress.call3(&this, &JsValue::from(done as u32), &JsValue::from(total as u32), &JsValue::from_str(what));
        });
        Ok(buy_view(&out))
    }

    /// reroll(town, opts, onProgress): the Guild Hall re-rolls worth making per character (buynext::reroll): {unlocked,
    /// aim, base, rows: [{char, name, slots, now, best, value, gainH, gainPct, ratesDelta, cost, chance, expRerolls,
    /// expCost, paybackH, worth, need, needExact, outcomes, minGainPct, guide, tried, alts, top}], keep, pool, unvalued, ms}. opts: buyNext's, and chars (score these characters
    /// alone). onProgress(done, total, what) per character.
    #[wasm_bindgen(js_name = reroll)]
    pub fn reroll_js(&self, town_json: &str, opts_json: &str, on_progress: &js_sys::Function) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let opts = buy_opts(opts_json)?;
        // chars: these characters alone (the site splits them over its workers)
        let only: Option<Vec<String>> = parse(opts_json)?.get("chars").cloned().and_then(|v| serde_json::from_value(v).ok());
        let this = JsValue::NULL;
        let out = bxp_engine::buynext::reroll::reroll(self.gd.clone(), &town, &opts, only.as_deref(), &mut |done, total, what| {
            let _ = on_progress.call3(&this, &JsValue::from(done as u32), &JsValue::from(total as u32), &JsValue::from_str(what));
        });
        serde_json::to_string(&out).map_err(err)
    }

    /// playOrder(town, opts, onProgress): who to play next (buynext::play): {aim, base, rows: [{char, name, rank, tier
    /// ("value" | "later" | "done"), target: {shown, upgrades, houseTier, house, xpLeft, gainH, gainPct} | null, perKxp,
    /// scores}], ms}, ranked. opts: buyNext's, and chars (score these characters alone; rankPlay ranks merged rows).
    #[wasm_bindgen(js_name = playOrder)]
    pub fn play_order_js(&self, town_json: &str, opts_json: &str, on_progress: &js_sys::Function) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let opts = buy_opts(opts_json)?;
        let only: Option<Vec<String>> = parse(opts_json)?.get("chars").cloned().and_then(|v| serde_json::from_value(v).ok());
        let this = JsValue::NULL;
        let out = bxp_engine::buynext::play::play_order(self.gd.clone(), &town, &opts, only.as_deref(), &mut |done, total, what| {
            let _ = on_progress.call3(&this, &JsValue::from(done as u32), &JsValue::from(total as u32), &JsValue::from_str(what));
        });
        serde_json::to_string(&out).map_err(err)
    }

    /// pickRows({rows: [{rank, total, nextMean, red}], byTotal}): the final pick between the searches' bests, the one rule
    /// (keep::pick_json, also `bxp pick` for layout.py): {order, pick, tied}.
    #[wasm_bindgen(js_name = pickRows)]
    pub fn pick_rows_js(&self, req_json: &str) -> Result<String, JsValue> {
        let v: serde_json::Value = serde_json::from_str(req_json).map_err(err)?;
        Ok(bxp_engine::keep::pick_json(&v).to_string())
    }

    /// roundsPlan(town, opts, jobs): the rounds of a search run as `jobs` searches with these options (rounds.rs plan_json:
    /// {on, why, relay, cont, round1: {k: options patch}, share, iters2}).
    #[wasm_bindgen(js_name = roundsPlan)]
    pub fn rounds_plan_js(&self, town_json: &str, opts_json: &str, jobs: u32) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let v: serde_json::Value = serde_json::from_str(opts_json).map_err(err)?;
        Ok(bxp_engine::websearch::rounds_plan(self.gd.clone(), town, &v, jobs as usize).map_err(err)?.to_string())
    }

    /// roundsNext({relay: [{k, seed, handover}], opts}): round 2's searches from round 1's hand-over rows (rounds.rs
    /// next_json: {note, round2: [{k, seed, start, opts}]}).
    #[wasm_bindgen(js_name = roundsNext)]
    pub fn rounds_next_js(&self, req_json: &str) -> Result<String, JsValue> {
        let v: serde_json::Value = serde_json::from_str(req_json).map_err(err)?;
        Ok(bxp_engine::rounds::next_json(&v).to_string())
    }

    /// rankPlay(rows): playOrder's rows from several workers merged, ranked again (buynext::play::rank).
    #[wasm_bindgen(js_name = rankPlay)]
    pub fn rank_play_js(&self, rows_json: &str) -> Result<String, JsValue> {
        let mut rows: Vec<bxp_engine::buynext::play::PlayRow> = serde_json::from_str(rows_json).map_err(err)?;
        bxp_engine::buynext::play::rank(&mut rows);
        serde_json::to_string(&rows).map_err(err)
    }

    /// buyNextStart(town, opts): Buy next as a job of task batches (buynext.rs BuyJob), this worker its coordinator.
    /// Returns the step: {"batches": [{"id", "phase", "tasks": [{"w", "what", "buy"}]}], "ahead", "purchases", "log"},
    /// the batches newly out (none while the job still waits on batches out already; w: about the task's work, what:
    /// the purchase it is about, buy: it scores one; ahead: about the work still to be handed out; purchases: how many
    /// the first pass scores in all). Run each task on the helper workers (buyNextBatch(id), buyNextLoad, buyNextTask)
    /// and hand its result back with buyNextDone as soon as it is done (or buyNextSkip when it was stopped); or, at the
    /// end, {"done": the buyNext result, "log"}. opts: buyNext's, and fast (two passes).
    #[wasm_bindgen(js_name = buyNextStart)]
    pub fn buy_next_start(&self, town_json: &str, opts_json: &str) -> Result<String, JsValue> {
        let town = self.town_of(town_json)?;
        let opts = buy_opts(opts_json)?;
        let mut b = self.buy.borrow_mut();
        // each job its own range of batch ids (2^32 a job: exact in a JS number for 2^21 jobs)
        b.jobs += 1;
        let job = bxp_engine::buynext::BuyJob::with_ids_from(self.gd.clone(), &town, &opts, true, (b.jobs % (1 << 20)) << 32);
        b.job = Some(job);
        b.base = Some(town);
        b.out.clear();
        b.step(Vec::new())
    }

    /// buyNextDone(id, i, done): the result of task i of batch id (a buyNextTask string). {"row": whether the ranking
    /// so far has it (buyNextSoFar)} and, when it was the batch's last, the next step's fields (buyNextStart).
    #[wasm_bindgen(js_name = buyNextDone)]
    pub fn buy_next_done(&self, id: f64, i: u32, done_json: &str) -> Result<String, JsValue> {
        let mut b = self.buy.borrow_mut();
        let base = b.base.clone().ok_or_else(|| JsValue::from_str("buyNextDone: no job (buyNextStart first)"))?;
        let d = bxp_engine::buynext::wire::done_of(done_json, &base).map_err(err)?;
        b.task_done(id as u64, i as usize, d)
    }

    /// buyNextSkip(id, i): task i of batch id was stopped before its end (it took too long): its purchase is left out
    /// and the run goes on. As buyNextDone.
    #[wasm_bindgen(js_name = buyNextSkip)]
    pub fn buy_next_skip(&self, id: f64, i: u32) -> Result<String, JsValue> {
        let mut b = self.buy.borrow_mut();
        let d = match b.out.get(&(id as u64)) {
            Some(o) if (i as usize) < o.batch.tasks.len() => o.batch.tasks[i as usize].skipped(&o.batch, &self.gd),
            _ => return Err(JsValue::from_str("buyNextSkip: not a task this job has out")),
        };
        b.task_done(id as u64, i as usize, d)
    }

    /// buyNextSoFar(details): the ranking so far of a fast run, as buyNext's result (details: with the towns behind the
    /// rows; else {out} only), or null before its first base is known. What a stopped run keeps.
    #[wasm_bindgen(js_name = buyNextSoFar)]
    pub fn buy_next_so_far(&self, details: bool) -> Result<String, JsValue> {
        let b = self.buy.borrow();
        Ok(match b.job.as_ref().and_then(|j| j.so_far()) {
            None => "null".into(),
            Some(out) if details => buy_view(&out),
            Some(out) => json!({"out": out.to_json()}).to_string(),
        })
    }

    /// buyNextBatch(id): a batch the job has out, as the task wire's JSON (for buyNextLoad on the helpers).
    #[wasm_bindgen(js_name = buyNextBatch)]
    pub fn buy_next_batch(&self, id: f64) -> Result<String, JsValue> {
        self.buy.borrow().out.get(&(id as u64)).map(|o| o.json.clone()).ok_or_else(|| JsValue::from_str("buyNextBatch: no such batch"))
    }

    /// buyNextLoad(opts, id, batch): a helper takes batch id (on the town setTown cached: the coordinator's save).
    #[wasm_bindgen(js_name = buyNextLoad)]
    pub fn buy_next_load(&self, opts_json: &str, id: f64, batch_json: &str) -> Result<(), JsValue> {
        let town = self.town_of("")?;
        let mut b = self.buy.borrow_mut();
        if b.fixed.as_ref().map(|(k, _)| k != opts_json).unwrap_or(true) {
            let opts = buy_opts(opts_json)?;
            b.fixed = Some((opts_json.to_string(), bxp_engine::buynext::Fixed::new(self.gd.clone(), &town, &opts)));
        }
        let batch = bxp_engine::buynext::wire::batch_of(batch_json, &town).map_err(err)?;
        let f = b.fixed.as_ref().map(|(_, f)| f.with_pocket0(batch.pocket0)).unwrap();
        b.loaded.insert(id as u64, (f, batch));
        Ok(())
    }

    /// buyNextTask(id, i): runs task i of loaded batch id: its result for buyNextDone (a JSON string); its progress
    /// lines then in buyNextTicks().
    #[wasm_bindgen(js_name = buyNextTask)]
    pub fn buy_next_task(&self, id: f64, i: u32) -> Result<String, JsValue> {
        let mut b = self.buy.borrow_mut();
        let (f, batch) = match b.loaded.get(&(id as u64)) {
            Some((f, batch)) if (i as usize) < batch.tasks.len() => (f, batch),
            _ => return Err(JsValue::from_str("buyNextTask: no such task (buyNextLoad first)")),
        };
        let d = bxp_engine::buynext::run_task(f, batch, i as usize);
        let s = bxp_engine::buynext::wire::done_json(&d);
        b.ticks = d.ticks;
        Ok(s)
    }

    /// buyNextDrop(id): a helper lets batch id go (every task of it is done).
    #[wasm_bindgen(js_name = buyNextDrop)]
    pub fn buy_next_drop(&self, id: f64) {
        self.buy.borrow_mut().loaded.remove(&(id as u64));
    }

    /// buyNextTicks(): the progress lines of the last task buyNextTask ran (a JSON array of strings).
    #[wasm_bindgen(js_name = buyNextTicks)]
    pub fn buy_next_ticks(&self) -> String {
        json!(self.buy.borrow().ticks).to_string()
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

/// A batch the job has out: the wire's JSON, and its results as they come.
struct OutBatch {
    batch: bxp_engine::buynext::Batch,
    json: String,
    done: Vec<Option<bxp_engine::buynext::Done>>,
}

/// Buy next's state in one worker: a coordinator's job, or a helper's batches.
#[derive(Default)]
pub struct BuyWorker {
    job: Option<bxp_engine::buynext::BuyJob>,
    base: Option<std::sync::Arc<bxp_engine::town::Town>>,
    /// the coordinator's batches out
    out: std::collections::HashMap<u64, OutBatch>,
    fixed: Option<(String, bxp_engine::buynext::Fixed)>,
    loaded: std::collections::HashMap<u64, (bxp_engine::buynext::Fixed, bxp_engine::buynext::Batch)>,
    ticks: Vec<String>,
    /// jobs started (the batch id range of the current one)
    jobs: u64,
}

impl BuyWorker {
    fn task_done(&mut self, id: u64, i: usize, d: bxp_engine::buynext::Done) -> Result<String, JsValue> {
        let o = self.out.get_mut(&id).ok_or_else(|| JsValue::from_str("buyNextDone: not a batch this job has out"))?;
        match o.done.get_mut(i) {
            Some(x) if x.is_none() => {}
            _ => return Err(JsValue::from_str("buyNextDone: not a task still out")),
        }
        let row = self.job.as_ref().map(|j| j.note(&o.batch, i, &d)).unwrap_or(false);
        o.done[i] = Some(d);
        if o.done.iter().any(|x| x.is_none()) {
            return Ok(json!({"row": row, "log": []}).to_string());
        }
        let o = self.out.remove(&id).unwrap();
        let s = self.step(vec![(id, o.done.into_iter().flatten().collect())])?;
        Ok(format!("{{\"row\":{},{}", row, &s[1..]))
    }

    fn step(&mut self, done: Vec<(u64, Vec<bxp_engine::buynext::Done>)>) -> Result<String, JsValue> {
        let job = self.job.as_mut().ok_or_else(|| JsValue::from_str("buy next: no job"))?;
        let bs = job.next(done);
        let log = job.take_log();
        if job.ended() {
            let out = job.out().ok_or_else(|| JsValue::from_str("buy next: the job ended without a result"))?;
            self.job = None;
            self.out.clear();
            return Ok(format!("{{\"log\":{},\"done\":{}}}", json!(log), buy_view(&out)));
        }
        let (ahead, purchases) = (job.ahead(), job.purchases());
        if bs.is_empty() && self.out.is_empty() {
            // nothing out and nothing new: no result would ever come (a flow that waits on nothing)
            self.job = None;
            return Err(JsValue::from_str("buy next: the job waits on nothing"));
        }
        let gd = job.game_data();
        let mut list = Vec::new();
        for (id, b) in bs {
            let tasks: Vec<Value> = b.tasks.iter().map(|t| json!({"w": t.weight(b.fid), "what": t.label(&gd), "buy": t.is_purchase()})).collect();
            list.push(json!({"id": id, "phase": b.phase, "tasks": tasks}));
            let json = bxp_engine::buynext::wire::batch_json(&b);
            self.out.insert(id, OutBatch { done: (0..b.tasks.len()).map(|_| None).collect(), json, batch: b });
        }
        Ok(json!({"batches": list, "log": log, "ahead": ahead, "purchases": purchases}).to_string())
    }
}

/// The Buy next options of a call (core.ts buyNextView's).
fn buy_opts(opts_json: &str) -> Result<bxp_engine::buynext::BuyNextOpts, JsValue> {
    use bxp_engine::buynext::BuyNextOpts;
    let ov = parse(opts_json)?;
    let g = |k: &str| ov.get(k).filter(|v| !v.is_null());
    let d = BuyNextOpts::default();
    Ok(BuyNextOpts {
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
        frame_dt: g("frameDt").and_then(|v| v.as_f64()).filter(|v| v.is_finite() && *v > 0.0),
        group: g("group").and_then(|v| v.as_bool()).unwrap_or(d.group),
        relaid: g("relaid").and_then(|v| v.as_bool()).unwrap_or(true),
        layout: match g("layout") {
            Some(v) => Some(serde_json::from_value(v.clone()).map_err(err)?),
            None => None,
        },
        launch: match g("launch") {
            Some(v) => Some(serde_json::from_value(v.clone()).map_err(err)?),
            None => None,
        },
        fast: g("fast").and_then(|v| v.as_bool()).unwrap_or(false),
        levels: g("levels").and_then(|v| v.as_bool()).unwrap_or(true),
        values: g("values").and_then(|v| v.as_str()).filter(|v| *v == "plan" || *v == "next").map(String::from).unwrap_or_else(|| d.values.clone()),
        replace: g("replace").and_then(|v| v.as_bool()).unwrap_or(d.replace),
        stacks: g("stacks").and_then(|v| v.as_bool()).unwrap_or(d.stacks),
        trap_veto: g("trapVeto").and_then(|v| v.as_bool()).unwrap_or(d.trap_veto),
        dead_penalty: g("deadPenalty").and_then(|v| v.as_f64()).or(d.dead_penalty),
        swaps: g("swaps").and_then(|v| v.as_bool()).unwrap_or(d.swaps),
        trap_bounces: g("trapBounces").and_then(|v| v.as_f64()).unwrap_or(d.trap_bounces),
        harvests_per_day: g("harvestsPerDay").and_then(|v| v.as_f64()).filter(|v| v.is_finite() && *v > 0.0),
        harvests_per_day_source: g("harvestsPerDaySource").and_then(|v| v.as_str()).map(String::from),
        ..d
    })
}

/// buyNext's result: {out, results, base}.
fn buy_view(out: &bxp_engine::buynext::BuyNextOut) -> String {
    let mut results = out.results_json();
    let base = results.as_object_mut().and_then(|m| m.remove("base")).unwrap_or(Value::Null);
    json!({"out": out.to_json(), "results": results, "base": base}).to_string()
}
