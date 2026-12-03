//! Buy next: one ranked list of what to buy for the town (new buildings, upgrades, land) and in what order. A port of
//! tools/buy_next.py (the docstring there explains every rule) by way of the former TypeScript port (web/engine/src/buynext.ts, removed 3 Dec);
//! tools/parity_check.py buynext checks it equal to Python (the JSON and the printed table).
//!
//! Every candidate is scored on a copy of the save with the purchase made (built, staffed, levelled, land bought), by
//! the layout score (score::relations: the economy model plus the simulated harvest in the chosen aim mode), at values
//! derived from the real save and held fixed. New buildings are tried at every spot, making room by moving up to
//! MAX_DISPLACE one-tile buildings aside; the best spots get a small launch re-tune and a pocket check.

use crate::decode::{default_launch, TILE};
use crate::economy::{rates_per_hour, Goal, Values, ValuesWhy};
use crate::fdlibm::{atan2, cos, radians, sin};
use crate::gamedata::{GameData, NumOrList, ResourceMap};
use crate::geometry::{in_range, tkey, Bld, Tiles};
use crate::harvest::{aim_launches, pack, run_full, sample_stock, town_bonuses, AimMode, Field, RunScratch, EXCLUDED_WORKSTATIONS};
use crate::layout::{make_scorer, screen_of};
use crate::py::{js_num, py_fmt_f};
use crate::score::{make_ctx, relations, values, CtxOpts, Rel, ScoreCtx, VArg};
use crate::search::{anneal, now_ms, AnnealOpts, Tune};
use crate::sim::{
    available_char, full_launch, launch_move, launch_range, pick_staff, stage_crew, stock_model, with_runs, AIM_MAX_DEG, AIM_MIN_DEG,
    CHECK_RUNS,
};
use crate::town::{truthy, Launch, Town, TownBuilding, TownChar};
use crate::upgrades::{can_upgrade, next_cost};
use indexmap::IndexMap;
use rustc_hash::{FxHashMap, FxHashSet};
use serde_json::{json, Map, Value};
use std::cell::{Cell, OnceCell, RefCell};
use std::collections::BTreeMap;
use std::rc::Rc;
use std::sync::Arc;

pub const CHUNK_W: i64 = 8;
pub const CHUNK_H: i64 = 6;
pub const GRID_CHUNKS: i64 = 5;
pub const NEW_ID: i64 = 5000;
pub const MAX_DISPLACE: usize = 3;
pub const SCREEN_RUNS: usize = 3;
pub const SCREEN_KEEP: usize = 6;
pub const TOP_TUNE: usize = 2;
pub const TUNE_DX: [f64; 3] = [-0.25, 0.0, 0.25];
pub const TUNE_DA: [f64; 3] = [-2.0, 0.0, 2.0];
pub const MIN_GAIN: f64 = 0.5;
pub const BUNDLE_TYPES: usize = 3;
pub const POOL: usize = 6;
pub const RES4: [&str; 4] = ["kGold", "kWheat", "kWood", "kStone"];
pub const POCKET_BOX: f64 = 2.0 * TILE;
pub const POCKET_SECS: f64 = 4.0;
pub const RELAYOUT_ITERS: u64 = 2000;
pub const RELAYOUT_SEEDS: [u32; 4] = [1, 2, 3, 4];
pub const TILE_BUNDLE: i64 = 3;
pub const CLIMB_ROUNDS: usize = 6;

/// The JS `RES_NAME[r] ?? r`.
fn rname(r: &str) -> String {
    match r {
        "kGold" => "gold".into(),
        "kWheat" => "wheat".into(),
        "kWood" => "wood".into(),
        "kStone" => "stone".into(),
        "kGem" => "crystal".into(),
        _ => r.into(),
    }
}

fn fmt1(v: f64) -> String {
    py_fmt_f(v, 1)
}
/// "+1.0" / "-1.0" (no "+" on -0.0, as the TS / Python `f"{v:+.1f}"` the table was written against).
fn fmt_s1(v: f64) -> String {
    let plus = v >= 0.0 && !(v == 0.0 && v.is_sign_negative());
    format!("{}{}", if plus { "+" } else { "" }, py_fmt_f(v, 1))
}
fn fmt_h(h: Option<f64>) -> String {
    match h {
        None => "never".into(),
        Some(h) if h < 100.0 => format!("{} h", py_fmt_f(h, 1)),
        Some(h) => format!("{} h", py_fmt_f(h, 0)),
    }
}
fn res_order(k: &str) -> usize {
    RES4.iter().position(|r| *r == k).unwrap_or(9)
}

/// buy_next.fmt_cost: "120 gold, 30 wood" in resource order, or "free".
pub fn fmt_cost(cost: &ResourceMap) -> String {
    let mut e: Vec<(&String, &f64)> = cost.iter().collect();
    e.sort_by_key(|(k, _)| res_order(k));
    let s: Vec<String> = e.iter().map(|(r, a)| format!("{} {}", js_num(**a), rname(r))).collect();
    if s.is_empty() {
        "free".into()
    } else {
        s.join(", ")
    }
}

// ---------------------------------------------------------------- the rows

/// A building moved aside to make room: from / to (x, y, rotation).
#[derive(Clone, Debug)]
pub struct Move {
    pub id: i64,
    pub ty: String,
    pub name: String,
    pub from: [i64; 3],
    pub to: [i64; 3],
}

impl Move {
    pub fn to_json(&self) -> Value {
        json!({"id": self.id, "type": self.ty, "name": self.name, "from": self.from, "to": self.to})
    }
}

fn moves_json(m: &[Move]) -> Value {
    Value::Array(m.iter().map(|x| x.to_json()).collect())
}

fn resmap_json(m: &IndexMap<String, f64>) -> Value {
    Value::Object(m.iter().map(|(k, v)| (k.clone(), json!(v))).collect())
}

fn launch_pair(l: &Launch) -> Value {
    json!([l.x, [l.aim[0], l.aim[1]]])
}

/// One candidate purchase (buy_next's row dict). A field that is None is absent from the JSON; Option<Option<_>>
/// fields are present-and-null when Some(None).
#[derive(Clone, Debug, Default)]
pub struct BuyRow {
    pub key: String,
    pub kind: String,
    pub ty: Option<String>,
    pub name: String,
    pub label: Option<String>,
    pub id: Option<i64>,
    pub level: Option<i64>,
    pub at: Option<(i64, i64)>,
    pub chunk: Option<Option<(i64, i64)>>,
    pub cost: ResourceMap,
    pub cost_ge: Option<f64>,
    pub unlock: Option<bool>,
    pub build_points: Option<Value>,
    pub staff: Option<Option<String>>,
    pub staff_loss_h: Option<f64>,
    pub staff_table: Option<Vec<(String, f64)>>,
    pub place: Option<[i64; 3]>,
    pub moves: Option<Vec<Move>>,
    pub dismantled: Option<Option<(i64, String)>>,
    pub spots: Option<usize>,
    pub bounces: Option<Option<f64>>,
    pub value: Option<f64>,
    pub gain_h: Option<f64>,
    pub screen_gain_h: Option<f64>,
    pub rates_delta: Option<IndexMap<String, f64>>,
    pub payback_h: Option<Option<f64>>,
    pub launch: Option<Launch>,
    pub trapped: Option<Option<i64>>,
    pub afford_now: Option<bool>,
    pub afford_harvests: Option<Option<i64>>,
    pub wait_h: Option<Option<f64>>,
    pub short: Option<IndexMap<String, f64>>,
    pub why: Option<String>,
    pub skip: Option<String>,
    pub unvalued: Option<bool>,
    pub text: Option<Vec<String>>,
    pub tiles_added: Option<i64>,
    pub places: Option<Vec<[i64; 4]>>,
    pub parts: Option<Vec<String>>,
    pub upgraded: Option<Vec<i64>>,
    pub tile_type: Option<String>,
}

fn opt_f(v: Option<f64>) -> Value {
    v.map(|x| json!(x)).unwrap_or(Value::Null)
}

impl BuyRow {
    fn unlocks(&self) -> bool {
        self.unlock == Some(true)
    }
    fn payback(&self) -> Option<f64> {
        self.payback_h.flatten()
    }
    fn dismantles(&self) -> bool {
        matches!(self.dismantled, Some(Some(_)))
    }

    /// The row as buy_next's JSON (the cleaned copy: staff_table always present, [] when none).
    pub fn to_json(&self) -> Value {
        let mut m = Map::new();
        let mut put = |k: &str, v: Value| {
            m.insert(k.to_string(), v);
        };
        put("key", json!(self.key));
        put("kind", json!(self.kind));
        put("type", self.ty.clone().map(Value::from).unwrap_or(Value::Null));
        put("name", json!(self.name));
        if let Some(v) = &self.label {
            put("label", json!(v));
        }
        if let Some(v) = self.id {
            put("id", json!(v));
        }
        if let Some(v) = self.level {
            put("level", json!(v));
        }
        if let Some(v) = self.at {
            put("at", json!([v.0, v.1]));
        }
        if let Some(v) = &self.chunk {
            put("chunk", v.map(|c| json!([c.0, c.1])).unwrap_or(Value::Null));
        }
        put("cost", resmap_json(&self.cost));
        if let Some(v) = self.cost_ge {
            put("cost_ge", json!(v));
        }
        if let Some(v) = self.unlock {
            put("unlock", json!(v));
        }
        if let Some(v) = &self.build_points {
            put("build_points", v.clone());
        }
        if let Some(v) = &self.staff {
            put("staff", v.clone().map(Value::from).unwrap_or(Value::Null));
        }
        if let Some(v) = self.staff_loss_h {
            put("staff_loss_h", json!(v));
        }
        put("staff_table", Value::Array(self.staff_table.iter().flatten().map(|(c, l)| json!([c, l])).collect()));
        if let Some(v) = self.place {
            put("place", json!(v));
        }
        if let Some(v) = &self.moves {
            put("moves", moves_json(v));
        }
        if let Some(v) = &self.dismantled {
            put("dismantled", v.as_ref().map(|(id, t)| json!({"id": id, "type": t})).unwrap_or(Value::Null));
        }
        if let Some(v) = self.spots {
            put("spots", json!(v));
        }
        if let Some(v) = self.bounces {
            put("bounces", opt_f(v));
        }
        if let Some(v) = self.value {
            put("value", json!(v));
        }
        if let Some(v) = self.gain_h {
            put("gain_h", json!(v));
        }
        if let Some(v) = self.screen_gain_h {
            put("screen_gain_h", json!(v));
        }
        if let Some(v) = &self.rates_delta {
            put("rates_delta", resmap_json(v));
        }
        if let Some(v) = self.payback_h {
            put("payback_h", opt_f(v));
        }
        if let Some(v) = &self.launch {
            put("launch", launch_pair(v));
        }
        if let Some(v) = self.trapped {
            put("trapped", v.map(Value::from).unwrap_or(Value::Null));
        }
        if let Some(v) = self.afford_now {
            put("afford_now", json!(v));
        }
        if let Some(v) = self.afford_harvests {
            put("afford_harvests", v.map(Value::from).unwrap_or(Value::Null));
        }
        if let Some(v) = self.wait_h {
            put("wait_h", opt_f(v));
        }
        if let Some(v) = &self.short {
            put("short", resmap_json(v));
        }
        if let Some(v) = &self.why {
            put("why", json!(v));
        }
        if let Some(v) = &self.skip {
            put("skip", json!(v));
        }
        if let Some(v) = self.unvalued {
            put("unvalued", json!(v));
        }
        if let Some(v) = &self.text {
            put("text", json!(v));
        }
        if let Some(v) = self.tiles_added {
            put("tiles_added", json!(v));
        }
        if let Some(v) = &self.places {
            put("places", json!(v));
        }
        if let Some(v) = &self.parts {
            put("parts", json!(v));
        }
        if let Some(v) = &self.upgraded {
            put("upgraded", json!(v));
        }
        if let Some(v) = &self.tile_type {
            put("tile_type", json!(v));
        }
        Value::Object(m)
    }
}

/// Another candidate scored at a step of the order.
#[derive(Clone, Debug)]
pub struct Also {
    pub key: String,
    pub label: String,
    pub gain_h: f64,
    pub payback_h: Option<f64>,
    pub wait_h: Option<f64>,
}

/// One step of the order (buy_next.order).
#[derive(Clone, Debug)]
pub struct BuyStep {
    pub step: usize,
    pub key: String,
    pub label: String,
    pub cost: ResourceMap,
    pub gain_h: f64,
    pub payback_h: Option<f64>,
    pub wait_h: f64,
    pub harvests: Option<i64>,
    pub at_h: f64,
    pub why: String,
    pub stock_after: IndexMap<String, f64>,
    pub value_after: f64,
    pub place: Option<[i64; 3]>,
    pub places: Option<Vec<[i64; 4]>>,
    pub moves: Option<Vec<Move>>,
    pub staff: Option<String>,
    pub chunk: Option<(i64, i64)>,
    pub also: Vec<Also>,
}

impl BuyStep {
    pub fn to_json(&self) -> Value {
        json!({
            "step": self.step, "key": self.key, "label": self.label, "cost": resmap_json(&self.cost), "gain_h": self.gain_h,
            "payback_h": opt_f(self.payback_h), "wait_h": self.wait_h, "harvests": self.harvests, "at_h": self.at_h, "why": self.why,
            "stock_after": resmap_json(&self.stock_after), "value_after": self.value_after, "place": self.place, "places": self.places,
            "moves": self.moves.as_ref().map(|m| moves_json(m)), "staff": self.staff, "chunk": self.chunk.map(|c| json!([c.0, c.1])),
            "also": self.also.iter().map(|a| json!({"key": a.key, "label": a.label, "gain_h": a.gain_h, "payback_h": opt_f(a.payback_h),
                                                   "wait_h": opt_f(a.wait_h)})).collect::<Vec<_>>(),
        })
    }
}

/// Per harvester of the town: its tiles in range, their regrowth and draw, saturated or not.
#[derive(Clone, Debug)]
pub struct Harvester {
    pub id: i64,
    pub name: String,
    pub level: i64,
    pub res: String,
    pub tiles: usize,
    pub regrow_h: f64,
    pub draw_h: f64,
    pub saturated: bool,
    pub text: String,
    /// Saturated: the bundle that pays back soonest (Some(None): none gains), when any was scored.
    pub bundle: Option<Option<(String, String, f64, Option<f64>)>>,
}

impl Harvester {
    pub fn to_json(&self) -> Value {
        let mut v = json!({"id": self.id, "name": self.name, "level": self.level, "res": self.res, "tiles": self.tiles,
                           "regrow_h": self.regrow_h, "draw_h": self.draw_h, "saturated": self.saturated, "text": self.text});
        if let Some(b) = &self.bundle {
            v["bundle"] = match b {
                Some((k, l, g, p)) => json!({"key": k, "label": l, "gain_h": g, "payback_h": opt_f(*p)}),
                None => Value::Null,
            };
        }
        v
    }
}

/// tools/buy_next.py search_relayout's result (its --relayout-out file).
#[derive(Clone, Debug)]
pub struct RelayoutFound {
    pub iters: u64,
    /// (seed, [id, x, y, rot] per building, launch)
    pub seeds: Vec<(u32, Vec<[i64; 4]>, Launch)>,
}

impl RelayoutFound {
    pub fn from_json(v: &Value) -> Result<RelayoutFound, String> {
        let iters = v.get("iters").and_then(|x| x.as_u64()).ok_or("relayout: no iters")?;
        let mut seeds = Vec::new();
        for s in v.get("seeds").and_then(|x| x.as_array()).ok_or("relayout: no seeds")? {
            let seed = s.get("seed").and_then(|x| x.as_u64()).ok_or("relayout: seed")? as u32;
            let layout = s
                .get("layout")
                .and_then(|x| x.as_array())
                .ok_or("relayout: layout")?
                .iter()
                .map(|p| {
                    let g = |i: usize| p.get(i).and_then(|x| x.as_i64()).unwrap_or(0);
                    [g(0), g(1), g(2), g(3)]
                })
                .collect();
            let l = s.get("launch").ok_or("relayout: launch")?;
            let aim = l.get("aim").and_then(|a| a.as_array()).ok_or("relayout: aim")?;
            let launch = Launch {
                x: l.get("x").and_then(|x| x.as_f64()).unwrap_or(0.0),
                aim: [aim[0].as_f64().unwrap_or(0.0), aim[1].as_f64().unwrap_or(0.0)],
                order: Some(l.get("order").and_then(|o| o.as_array()).map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default()),
            };
            seeds.push((seed, layout, launch));
        }
        Ok(RelayoutFound { iters, seeds })
    }
    pub fn to_json(&self) -> Value {
        json!({"iters": self.iters, "seeds": self.seeds.iter().map(|(s, l, ln)| json!({"seed": s, "layout": l,
            "launch": {"x": ln.x, "aim": ln.aim, "order": ln.order.clone().unwrap_or_default()}})).collect::<Vec<_>>()})
    }
}

/// What the re-layout did (or why it was not used).
#[derive(Clone, Debug)]
pub struct RelayoutInfo {
    pub iters: u64,
    pub now_value: f64,
    pub now_trapped: i64,
    pub now_dead: f64,
    /// (seed, value, trapped, dead, why)
    pub tried: Vec<(u32, f64, i64, f64, Option<String>)>,
    pub used: bool,
    pub gain_h: f64,
    pub why: Option<String>,
    pub seed: Option<u32>,
    pub value: Option<f64>,
    pub trapped: Option<i64>,
    pub dead: Option<f64>,
    pub moves: Option<Vec<Move>>,
    pub launch: Option<Launch>,
    pub rates_delta: Option<IndexMap<String, f64>>,
}

impl RelayoutInfo {
    pub fn to_json(&self) -> Value {
        let mut v = json!({"iters": self.iters, "now_value": self.now_value, "now_trapped": self.now_trapped, "now_dead": self.now_dead,
            "tried": self.tried.iter().map(|(s, v, t, d, w)| json!({"seed": s, "value": v, "trapped": t, "dead": d, "why": w})).collect::<Vec<_>>(),
            "used": self.used, "gain_h": self.gain_h});
        if let Some(w) = &self.why {
            v["why"] = json!(w);
        }
        if self.used {
            v["seed"] = json!(self.seed);
            v["value"] = json!(self.value);
            v["trapped"] = json!(self.trapped);
            v["dead"] = json!(self.dead);
            v["moves"] = moves_json(self.moves.as_deref().unwrap_or(&[]));
            v["launch"] = self.launch.as_ref().map(launch_pair).unwrap_or(Value::Null);
            v["rates_delta"] = self.rates_delta.as_ref().map(resmap_json).unwrap_or(Value::Null);
        }
        v
    }
}

// ---------------------------------------------------------------- the virtual save

/// A copy of the save with purchases made, and the scoring context on it (made on first use: buynext.ts ctxOf).
pub struct Vs {
    pub town: Arc<Town>,
    ctx: OnceCell<ScoreCtx>,
}

impl Vs {
    pub fn new(town: Town) -> Rc<Vs> {
        Rc::new(Vs { town: Arc::new(town), ctx: OnceCell::new() })
    }
}

/// Before / after of one candidate, for the app's detail view.
#[derive(Clone)]
pub struct BuyResult {
    pub vs: Rc<Vs>,
    pub launch: Launch,
    pub value: f64,
    pub rates: IndexMap<String, f64>,
    pub rel: Rc<Rel>,
    pub trapped: Option<i64>,
    /// The independent check (64 harvests, seed 7) of the same town and launch: what gains are measured with.
    pub check: Option<f64>,
    pub check_rates: Option<IndexMap<String, f64>>,
    pub check_rel: Option<Rc<Rel>>,
}

#[derive(Clone)]
struct State {
    vs: Rc<Vs>,
    launch: Launch,
    value: f64,
    rates: IndexMap<String, f64>,
    rel: Rc<Rel>,
    trapped: i64,
    check: f64,
    check_rates: IndexMap<String, f64>,
    check_rel: Rc<Rel>,
}

impl State {
    fn result(&self) -> BuyResult {
        BuyResult {
            vs: self.vs.clone(),
            launch: self.launch.clone(),
            value: self.value,
            rates: self.rates.clone(),
            rel: self.rel.clone(),
            trapped: Some(self.trapped),
            check: Some(self.check),
            check_rates: Some(self.check_rates.clone()),
            check_rel: Some(self.check_rel.clone()),
        }
    }
}

/// How Buy next weighs the purchases.
#[derive(Clone, Debug)]
pub enum Relayout {
    /// Re-lay the town out first (the layout search, RELAYOUT_SEEDS x RELAYOUT_ITERS trial moves).
    Search,
    /// A found re-layout (tools/buy_next.py --relayout-out).
    Found(RelayoutFound),
    /// The town as it stands.
    None,
}

#[derive(Clone, Debug)]
pub struct BuyNextOpts {
    pub aim: AimMode,
    pub harvests_per_hour: f64,
    pub harvests_per_hour_source: Option<String>,
    pub goal: Goal,
    /// The gold a run pays, for the income instead of total gold ever / battles (tools/buy_next.py --gold-per-run).
    pub gold_per_run: Option<f64>,
    pub relayout: Relayout,
    pub steps: usize,
    /// The player's game frame rate and frame-time jitter for every simulated harvest (None: the simulator's defaults).
    pub fps: Option<f64>,
    pub frame_jitter: Option<f64>,
    /// The share of frames lasting 2x / 3x the frame time (a missed VSync; None: the simulator's defaults).
    pub frame_double: Option<f64>,
    pub frame_triple: Option<f64>,
}

impl Default for BuyNextOpts {
    fn default() -> Self {
        BuyNextOpts {
            aim: AimMode::Human,
            harvests_per_hour: 0.5,
            harvests_per_hour_source: None,
            goal: Goal::Mixed,
            gold_per_run: None,
            relayout: Relayout::Search,
            steps: 5,
            fps: None,
            frame_jitter: None,
            frame_double: None,
            frame_triple: None,
        }
    }
}

/// The fixed context (tools/buy_next.py G).
struct G<'p> {
    gd: Arc<GameData>,
    vw: Rc<(Values, ValuesWhy)>,
    hph: f64,
    aim: AimMode,
    goal: Goal,
    run_gold_h: f64,
    pocket0: Cell<i64>,
    opts: CtxOpts,
    results: RefCell<IndexMap<String, BuyResult>>,
    progress: RefCell<&'p mut dyn FnMut(usize, usize, &str)>,
    done: Cell<usize>,
}

impl G<'_> {
    fn v(&self, r: &str) -> f64 {
        self.vw.0.get(r).copied().unwrap_or(0.0)
    }
}

pub fn clone_town(t: &Town) -> Town {
    t.clone()
}

fn set_pos(gd: &GameData, sb: &mut TownBuilding, x: i64, y: i64, rot: i64) {
    let fp = gd.footprint(&sb.ty, rot);
    sb.x = x;
    sb.y = y;
    sb.rotation = rot;
    sb.cells = fp.cells.iter().map(|(a, b)| (x + a, y + b)).collect();
}

fn add_building(gd: &GameData, vs: &mut Town, t: &str, bid: i64, x: i64, y: i64, rot: i64, staff: Option<&str>) -> usize {
    let d = gd.def(t);
    let mut sb = TownBuilding {
        id: bid,
        ty: t.to_string(),
        type_is_str: true,
        name: Some(d.name.clone().unwrap_or_else(|| t.to_string())),
        x,
        y,
        rotation: rot,
        upgrade_lvl: 0,
        upgrade_pts: Some(0.0),
        state: "kNormal".into(),
        state_val: Value::from("kNormal"),
        scaffold_bounces_needed: None,
        held_resources: Some(IndexMap::new()),
        worker_char: staff.map(Value::from).unwrap_or(Value::Null),
        cells: Vec::new(),
    };
    set_pos(gd, &mut sb, x, y, rot);
    vs.buildings.push(sb);
    if let Some(s) = staff {
        if let Some(c) = vs.chars.iter_mut().find(|c| c.ty == s) {
            c.state = Value::from("kWorking");
            c.worker_building_id = Some(bid);
        }
    }
    if d.cat.as_deref() == Some("kHousing") {
        if let Some(hc) = d.houses_char.as_deref().filter(|h| !h.is_empty()) {
            if !vs.chars.iter().any(|c| c.ty == hc) {
                vs.chars.push(TownChar {
                    ty: hc.to_string(),
                    unlocked: Value::Bool(false),
                    lvl: Some(0.0),
                    num_battles: Some(0.0),
                    state: Value::from("kIdle"),
                    worker_building_id: None,
                    harvest_upgrades: IndexMap::new(),
                });
            }
            let c = vs.chars.iter_mut().find(|c| c.ty == hc).unwrap();
            if !truthy(&c.unlocked) {
                c.unlocked = Value::Bool(true);
                c.lvl = Some(0.0);
                c.state = Value::from("kIdle");
                if !vs.char_worker_order.iter().any(|o| o == hc) {
                    vs.char_worker_order.push(hc.to_string());
                }
            }
        }
    }
    vs.buildings.len() - 1
}

fn owned_chunks(vs: &Town) -> FxHashSet<(i64, i64)> {
    vs.chunks.iter().filter(|c| c.purchased).map(|c| (c.cx, c.cy)).collect()
}

/// BaseGridMgr.IsValidExpansionTgt: inside the 5 x 5 grid, not owned, next to an owned chunk; in (cy, cx) order.
pub fn buyable_chunks(vs: &Town) -> Vec<(i64, i64)> {
    let own = owned_chunks(vs);
    let mut out: IndexMap<(i64, i64), ()> = IndexMap::new();
    for c in &vs.chunks {
        if !c.purchased {
            continue;
        }
        for n in [(c.cx + 1, c.cy), (c.cx - 1, c.cy), (c.cx, c.cy + 1), (c.cx, c.cy - 1)] {
            if n.0 >= 0 && n.0 < GRID_CHUNKS && n.1 >= 0 && n.1 < GRID_CHUNKS && !own.contains(&n) {
                out.insert(n, ());
            }
        }
    }
    let mut v: Vec<(i64, i64)> = out.into_keys().collect();
    v.sort_by(|a, b| a.1.cmp(&b.1).then(a.0.cmp(&b.0)));
    v
}

/// BaseGridMgr.GetExpansionCost: (MetaSaveData.GetNumPurchasedChunks() + 1) x 100 gold, from the save in hand.
pub fn chunk_price(vs: &Town) -> f64 {
    ((vs.chunks.iter().filter(|c| c.purchased).count() + 1) * 100) as f64
}

fn chunk_cells(c: (i64, i64)) -> Vec<i64> {
    let mut out = Vec::new();
    for y in c.1 * CHUNK_H..c.1 * CHUNK_H + CHUNK_H {
        for x in c.0 * CHUNK_W..c.0 * CHUNK_W + CHUNK_W {
            out.push(tkey(x, y));
        }
    }
    out
}

fn buy_chunk(vs: &mut Town, c: (i64, i64)) {
    for ch in vs.chunks.iter_mut() {
        if ch.cx == c.0 && ch.cy == c.1 {
            ch.purchased = true;
        }
    }
}

// ---------------------------------------------------------------- scoring

fn ctx_of<'v>(g: &G, vs: &'v Vs) -> &'v ScoreCtx {
    let ctx = vs.ctx.get_or_init(|| make_ctx(g.gd.clone(), vs.town.clone(), &g.opts));
    if ctx.values_cache.borrow().is_none() {
        *ctx.values_cache.borrow_mut() = Some(g.vw.clone());
    }
    ctx
}

fn layout_of(vs: &Town) -> Vec<Bld> {
    vs.buildings
        .iter()
        .map(|b| Bld { id: b.id, ty: b.ty.clone(), x: b.x, y: b.y, rot: b.rotation, lvl: b.upgrade_lvl, state: b.state.clone(), planned: false })
        .collect()
}

fn tiles_of(vs: &Town) -> Tiles {
    let mut out = Tiles::default();
    for c in &vs.chunks {
        if c.purchased {
            for k in chunk_cells((c.cx, c.cy)) {
                out.insert(k);
            }
        }
    }
    out
}

fn fit_launch(vs: &Town, launch: &Launch) -> Launch {
    let order = &vs.char_worker_order;
    let cur: Vec<String> = launch.order.iter().flatten().filter(|c| order.contains(c)).cloned().collect();
    let mut o = cur.clone();
    o.extend(order.iter().filter(|c| !cur.contains(c)).cloned());
    Launch { x: launch.x, aim: launch.aim, order: Some(o) }
}

struct Ev {
    v: f64,
    rates: IndexMap<String, f64>,
    rel: Rc<Rel>,
}

fn evaluate(g: &G, vs: &Vs, launch: &Launch) -> Ev {
    let ctx = ctx_of(g, vs);
    let r = relations(ctx, &layout_of(&vs.town), &tiles_of(&vs.town), false, VArg::Derived, &fit_launch(&vs.town, launch), false);
    let v = r.metrics.get("value").and_then(|x| x.as_f64()).unwrap_or(r.value);
    let rates = rates_per_hour(&r.economy, g.hph);
    Ev { v, rates, rel: Rc::new(r) }
}

/// buy_next.check: the independent check's value, rates and relations (64 harvests, seed 7).
fn check(g: &G, vs: &Vs, launch: &Launch) -> Ev {
    with_runs(ctx_of(g, vs), Some(CHECK_RUNS), None, || evaluate(g, vs, launch))
}

struct Tuned {
    launch: Launch,
    v: f64,
    rates: IndexMap<String, f64>,
    rel: Rc<Rel>,
}

fn tune(g: &G, vs: &Vs, launch0: &Launch, by_check: bool) -> Tuned {
    let ev = |l: &Launch| if by_check { check(g, vs, l) } else { evaluate(g, vs, l) };
    let tiles = tiles_of(&vs.town);
    let xr = launch_range(&tiles);
    let launch = fit_launch(&vs.town, launch0);
    let e0 = ev(&launch);
    let mut best = Tuned { launch: launch.clone(), v: e0.v, rates: e0.rates, rel: e0.rel };
    let a0 = atan2(launch.aim[1], launch.aim[0]);
    let (lo, hi) = (radians(AIM_MIN_DEG), radians(AIM_MAX_DEG));
    for dx in TUNE_DX {
        for da in TUNE_DA {
            if dx == 0.0 && da == 0.0 {
                continue;
            }
            let a = (a0 + radians(da)).max(lo).min(hi);
            let x = (launch.x + dx * TILE).max(xr.0).min(xr.1);
            let ln = Launch { x, aim: [cos(a), sin(a)], order: launch.order.clone() };
            let e = ev(&ln);
            if e.v > best.v {
                best = Tuned { launch: ln, v: e.v, rates: e.rates, rel: e.rel };
            }
        }
    }
    best
}

/// harvest_sim.pocket_spans over run_py's "at" log ((t, worker, shape, x, y) per bounce): per worker (secs, t0, t1,
/// shapes) of the longest stretch whose bounces all stay inside a box x box square.
pub fn pocket_spans(at: &[(f64, usize, i32, f64, f64)], nw: usize, bx: f64) -> Vec<(f64, f64, f64, Vec<i32>)> {
    let mut pts: Vec<Vec<(f64, f64, f64, i32)>> = vec![Vec::new(); nw];
    for &(t, w, s, x, y) in at {
        pts[w].push((t, x, y, s));
    }
    let key = |p: &(f64, f64, f64, i32), k: usize| if k == 1 { p.1 } else { p.2 };
    let mut out = Vec::new();
    for p in &pts {
        let mut best: (f64, f64, f64, Vec<i32>) = (0.0, 0.0, 0.0, Vec::new());
        // monotonic deques (a vector with a head index): min x, max x, min y, max y
        let spec: [(usize, bool); 4] = [(1, true), (1, false), (2, true), (2, false)];
        let mut qs: Vec<(Vec<usize>, usize)> = vec![(Vec::new(), 0); 4];
        let mut i = 0usize;
        for j in 0..p.len() {
            for (d, &(k, low)) in qs.iter_mut().zip(spec.iter()) {
                while d.0.len() > d.1 && {
                    let last = key(&p[*d.0.last().unwrap()], k);
                    let cur = key(&p[j], k);
                    if low {
                        last >= cur
                    } else {
                        last <= cur
                    }
                } {
                    d.0.pop();
                }
                d.0.push(j);
            }
            while p[qs[1].0[qs[1].1]].1 - p[qs[0].0[qs[0].1]].1 > bx || p[qs[3].0[qs[3].1]].2 - p[qs[2].0[qs[2].1]].2 > bx {
                i += 1;
                for d in qs.iter_mut() {
                    while d.0.len() > d.1 && d.0[d.1] < i {
                        d.1 += 1;
                    }
                }
            }
            if p[j].0 - p[i].0 > best.0 {
                let mut sh: Vec<i32> = p[i..=j].iter().map(|e| e.3).collect();
                sh.sort();
                sh.dedup();
                best = (p[j].0 - p[i].0, p[i].0, p[j].0, sh);
            }
        }
        out.push(best);
    }
    out
}

/// layout.pocket_check's count: of `runs` simulated harvests (the aim mode's spread, seed 11, the tiles' mean stock),
/// how many trap a worker inside a 2 x 2 tile box for more than POCKET_SECS.
pub fn pocket_trapped(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch0: &Launch, runs: usize) -> i64 {
    let stage = vec![true; l.len()];
    let mut bmask = vec![0u32; ((l.len() + 31) >> 5).max(1)];
    for i in 0..l.len() {
        bmask[i >> 5] |= 1 << (i & 31);
    }
    let f = Field::new(&ctx.gd, l, tiles, &ctx.town, Some(stage.clone()), &ctx.field_opts());
    let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
    let launch = full_launch(&ctx.town, launch0);
    let crew = stage_crew(ctx, l, &bmask, &launch);
    let stock = sample_stock(&stock_model(ctx, l, tiles, false), None);
    let p = pack(&f, &crew, Some(&stock), ce, sm);
    let mut trapped = 0;
    let mut sc = RunScratch::default();
    for (k, (lx, [ax, ay])) in aim_launches((launch.x, launch.aim), runs, ctx.aim.get().spec(), 11, true).into_iter().enumerate() {
        sc.at_log = Some(Vec::new());
        run_full(&p, lx, ax, ay, k as u64, false, None, &mut sc, None, None);
        let at = sc.at_log.take().unwrap_or_default();
        if pocket_spans(&at, p.nw, POCKET_BOX).iter().any(|v| v.0 > POCKET_SECS) {
            trapped += 1;
        }
    }
    trapped
}

fn pocket(g: &G, vs: &Vs, launch: &Launch) -> i64 {
    let ctx = ctx_of(g, vs);
    pocket_trapped(ctx, &layout_of(&vs.town), &tiles_of(&vs.town), &fit_launch(&vs.town, launch), 12)
}

// ---------------------------------------------------------------- costs

fn build_cost(gd: &GameData, t: &str) -> ResourceMap {
    gd.bdef(t).map(|d| d.build_cost.iter().filter(|(_, v)| **v != 0.0).map(|(k, v)| (k.clone(), *v)).collect()).unwrap_or_default()
}

fn cost_ge(g: &G, cost: &ResourceMap) -> f64 {
    let mut s = 0.0;
    for (r, a) in cost {
        s += g.v(r) * a;
    }
    s
}

fn is_mine_like(t: &str) -> bool {
    EXCLUDED_WORKSTATIONS.contains(&t)
}

fn is_idle_harvester(gd: &GameData, t: &str) -> bool {
    let d = gd.def(t);
    d.flags.iter().any(|f| f == "IsIdleHarvester") && d.workstation.as_deref().map(|w| !w.is_empty()).unwrap_or(false)
}

fn count(vs: &Town, t: &str) -> usize {
    vs.buildings.iter().filter(|b| b.ty == t).count()
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Kind {
    Econ,
    House,
    Other,
}

fn build_kind(g: &G, vs: &Town, t: &str) -> Option<Kind> {
    let d = g.gd.bdef(t)?;
    if d.fp[0].cells.is_empty() {
        return None;
    }
    let n = count(vs, t);
    let maxn = d.max_per_town.filter(|m| *m != 0).unwrap_or(999);
    if n as i64 >= maxn {
        return None;
    }
    if d.flags.iter().any(|f| f == "IsResource") {
        return Some(if g.v(d.resource.as_deref().unwrap_or("")) > 0.0 { Kind::Econ } else { Kind::Other });
    }
    if is_mine_like(t) || is_idle_harvester(&g.gd, t) {
        return Some(Kind::Econ);
    }
    if d.cat.as_deref() == Some("kHousing") {
        if let Some(hc) = d.houses_char.as_deref().filter(|h| !h.is_empty()) {
            if n > 0 {
                return None;
            }
            let c = vs.chars.iter().find(|c| c.ty == hc);
            return Some(if !c.map(|c| truthy(&c.unlocked)).unwrap_or(false) { Kind::House } else { Kind::Other });
        }
    }
    if n == 0 {
        Some(Kind::Other)
    } else {
        None
    }
}

struct Worker {
    ch: Option<String>,
    loss: f64,
    tab: Vec<(String, f64)>,
}

fn pick_worker(g: &G, vs: &Vs, t: &str, launch: &Launch) -> Worker {
    if is_mine_like(t) {
        let ctx = ctx_of(g, vs);
        let (ch, rows) = pick_staff(ctx, &layout_of(&vs.town), &tiles_of(&vs.town), &fit_launch(&vs.town, launch), &[]);
        let tab: Vec<(String, f64)> = rows.iter().map(|(loss, _, c)| (c.clone(), loss * g.hph)).collect();
        let loss = ch.as_ref().and_then(|c| tab.iter().rev().find(|(x, _)| x == c).map(|x| x.1)).unwrap_or(0.0);
        return Worker { ch, loss, tab };
    }
    let town = &vs.town;
    let order = &town.char_worker_order;
    let oi = |c: &str| order.iter().position(|o| o == c).unwrap_or(99);
    let mut idle: Vec<&TownChar> = town.chars.iter().filter(|c| available_char(town, c) && c.state_is("kIdle")).collect();
    idle.sort_by(|a, b| {
        a.lvl
            .unwrap_or(0.0)
            .partial_cmp(&b.lvl.unwrap_or(0.0))
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(oi(&a.ty).cmp(&oi(&b.ty)))
            .then(a.ty.cmp(&b.ty))
    });
    Worker { ch: idle.first().map(|c| c.ty.clone()), loss: 0.0, tab: Vec::new() }
}

// ---------------------------------------------------------------- placement

fn movable_one_tile(gd: &GameData, sb: &TownBuilding) -> bool {
    sb.state == "kNormal" && gd.footprint(&sb.ty, sb.rotation).cells.len() == 1
}

/// cards.card_text(t, lvl): the card text with the level's numbers (game data levels[lvl].text).
fn card_text(gd: &GameData, t: &str, lvl: i64) -> Vec<String> {
    gd.def(t).levels.get(lvl.max(0) as usize).map(|l| l.text.clone()).unwrap_or_default()
}

fn no_positional_role(gd: &GameData, t: &str) -> bool {
    let r = gd.roles(t);
    r.cat.as_deref() != Some("kHousing") && !(r.has_resource || r.harvest.is_some() || r.has_regrow || r.aura.is_some() || r.launch)
}

/// buy_next.unvalued: no positional role, not a house, not a Gold Mine, harvester or resource tile: its effect is not
/// in the economy model.
fn unvalued(gd: &GameData, t: &str) -> bool {
    no_positional_role(gd, t) && !is_mine_like(t) && !is_idle_harvester(gd, t) && !gd.def(t).flags.iter().any(|f| f == "IsResource")
}

/// (x, y, rot, displaced one-tile ids, dismantled id)
type Spot = (i64, i64, i64, Vec<i64>, Option<i64>);

fn spots(g: &G, vs: &Town, t: &str, region: Option<&FxHashSet<i64>>, dismantle: bool, near: Option<&Bld>) -> Vec<Spot> {
    let gd = &*g.gd;
    let tiles = tiles_of(vs);
    let mut occ: FxHashMap<i64, usize> = FxHashMap::default();
    for (bi, sb) in vs.buildings.iter().enumerate() {
        for &(x, y) in &sb.cells {
            occ.insert(tkey(x, y), bi);
        }
    }
    let (mut x0, mut x1, mut y0, mut y1) = (i64::MAX, i64::MIN, i64::MAX, i64::MIN);
    for &k in &tiles {
        let (x, y) = (k.div_euclid(4096) - 1024, k.rem_euclid(4096) - 1024);
        x0 = x0.min(x);
        x1 = x1.max(x);
        y0 = y0.min(y);
        y1 = y1.max(y);
    }
    let mut out = Vec::new();
    let rots = gd.def(t).distinct.clone();
    for y in y0..=y1 {
        for x in x0..=x1 {
            for &rot in &rots {
                let cells: Vec<i64> = gd.footprint(t, rot).cells.iter().map(|(a, b)| tkey(x + a, y + b)).collect();
                if cells.iter().any(|c| !tiles.contains(c) || region.map(|r| !r.contains(c)).unwrap_or(false)) {
                    continue;
                }
                if let Some(nb) = near {
                    let b = Bld { id: 0, ty: t.to_string(), x, y, rot, lvl: 0, state: "kNormal".into(), planned: false };
                    if !in_range(gd, nb, &b) {
                        continue;
                    }
                }
                let mut over: IndexMap<i64, usize> = IndexMap::new();
                for c in &cells {
                    if let Some(&bi) = occ.get(c) {
                        over.insert(vs.buildings[bi].id, bi);
                    }
                }
                if over.is_empty() {
                    if !dismantle {
                        out.push((x, y, rot, Vec::new(), None));
                    }
                    continue;
                }
                let mut singles: Vec<i64> = over.iter().filter(|(_, &bi)| movable_one_tile(gd, &vs.buildings[bi])).map(|(i, _)| *i).collect();
                singles.sort();
                let rest: Vec<usize> = over.iter().filter(|(i, _)| !singles.contains(i)).map(|(_, &bi)| bi).collect();
                if dismantle {
                    if rest.len() != 1 || vs.buildings[rest[0]].state != "kNormal" || !no_positional_role(gd, &vs.buildings[rest[0]].ty) {
                        continue;
                    }
                    if singles.len() > MAX_DISPLACE {
                        continue;
                    }
                    out.push((x, y, rot, singles, Some(vs.buildings[rest[0]].id)));
                } else if rest.is_empty() && singles.len() <= MAX_DISPLACE {
                    out.push((x, y, rot, singles, None));
                }
            }
        }
    }
    out
}

#[derive(Clone)]
struct PlaceInfo {
    /// the new building: id, x, y, rotation
    new: (i64, i64, i64, i64),
    moves: Vec<Move>,
    dismantled: Option<(i64, String)>,
}

fn place(g: &G, vs: &Town, t: &str, bid: i64, spot: &Spot, staff: Option<&str>) -> Option<(Town, PlaceInfo)> {
    let gd = &*g.gd;
    let (x, y, rot, disp, gone) = spot;
    let mut out = vs.clone();
    let gone_type = gone.map(|g| vs.buildings.iter().find(|b| b.id == g).unwrap().ty.clone());
    if let Some(gid) = gone {
        out.buildings.retain(|sb| sb.id != *gid);
    }
    let nb = add_building(gd, &mut out, t, bid, *x, *y, *rot, staff);
    let nbv = (out.buildings[nb].id, out.buildings[nb].x, out.buildings[nb].y, out.buildings[nb].rotation);
    let tiles = tiles_of(&out);
    let mut occ: FxHashSet<i64> = FxHashSet::default();
    for sb in &out.buildings {
        if !disp.contains(&sb.id) {
            for &(cx, cy) in &sb.cells {
                occ.insert(tkey(cx, cy));
            }
        }
    }
    let mut free: Vec<(i64, i64)> =
        tiles.iter().filter(|c| !occ.contains(c)).map(|&k| (k.div_euclid(4096) - 1024, k.rem_euclid(4096) - 1024)).collect();
    free.sort_by(|a, b| a.1.cmp(&b.1).then(a.0.cmp(&b.0)));
    let mut moves = Vec::new();
    for i in disp {
        let bi = out.buildings.iter().position(|b| b.id == *i).unwrap();
        let (ox, oy) = (out.buildings[bi].x, out.buildings[bi].y);
        let mut best: Option<(i64, (i64, i64))> = None;
        for c in &free {
            if occ.contains(&tkey(c.0, c.1)) {
                continue;
            }
            let d = (c.0 - ox).abs() + (c.1 - oy).abs();
            if best.is_none() || d < best.unwrap().0 {
                best = Some((d, *c));
            }
        }
        let (_, bc) = best?;
        occ.insert(tkey(bc.0, bc.1));
        let sb = &mut out.buildings[bi];
        let r = sb.rotation;
        moves.push(Move { id: *i, ty: sb.ty.clone(), name: sb.name.clone().unwrap_or_else(|| "undefined".into()), from: [ox, oy, r], to: [bc.0, bc.1, r] });
        set_pos(gd, sb, bc.0, bc.1, r);
    }
    Some((out, PlaceInfo { new: nbv, moves, dismantled: gone.map(|g| (g, gone_type.unwrap())) }))
}

#[derive(Clone)]
struct Placed {
    vs: Rc<Vs>,
    launch: Launch,
    value: f64,
    rates: IndexMap<String, f64>,
    rel: Rc<Rel>,
    info: PlaceInfo,
    trapped: Option<i64>,
}

enum Placement {
    /// No spot at all.
    NoRoom,
    /// Every spot traps a worker.
    Trapped,
    /// The best (and, without the pocket check, the other tuned spots after it), and the spots tried.
    Found(Box<Placed>, Vec<Placed>, usize),
}

#[allow(clippy::too_many_arguments)]
fn best_placement(
    g: &G,
    vs: &Town,
    t: &str,
    bid: i64,
    staff: Option<&str>,
    launch: &Launch,
    region: Option<&FxHashSet<i64>>,
    dismantle: bool,
    check_pocket: bool,
    near: Option<&Bld>,
) -> Placement {
    let mut scored: Vec<(f64, usize, Rc<Vs>, PlaceInfo)> = Vec::new();
    for (k, sp) in spots(g, vs, t, region, dismantle, near).iter().enumerate() {
        let p = match place(g, vs, t, bid, sp, staff) {
            Some(p) => p,
            None => continue,
        };
        let v2 = Vs::new(p.0);
        let v = with_runs(ctx_of(g, &v2), None, Some((SCREEN_RUNS, SCREEN_RUNS)), || evaluate(g, &v2, launch)).v;
        scored.push((-v, k, v2, p.1));
    }
    if scored.is_empty() {
        return Placement::NoRoom;
    }
    let n = scored.len();
    let cmp = |a: &(f64, usize), b: &(f64, usize)| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1));
    scored.sort_by(|a, b| cmp(&(a.0, a.1), &(b.0, b.1)));
    let mut full: Vec<(f64, usize, Rc<Vs>, PlaceInfo)> =
        scored.into_iter().take(SCREEN_KEEP).map(|(_, k, v2, info)| (-evaluate(g, &v2, launch).v, k, v2, info)).collect();
    full.sort_by(|a, b| cmp(&(a.0, a.1), &(b.0, b.1)));
    let mut tuned: Vec<(f64, usize, Tuned, Rc<Vs>, PlaceInfo)> = full
        .into_iter()
        .take(TOP_TUNE)
        .map(|(_, k, v2, info)| {
            let tn = tune(g, &v2, launch, false);
            (-tn.v, k, tn, v2, info)
        })
        .collect();
    tuned.sort_by(|a, b| cmp(&(a.0, a.1), &(b.0, b.1)));
    let mk = |x: &(f64, usize, Tuned, Rc<Vs>, PlaceInfo), tr: Option<i64>| Placed {
        vs: x.3.clone(),
        launch: x.2.launch.clone(),
        value: x.2.v,
        rates: x.2.rates.clone(),
        rel: x.2.rel.clone(),
        info: x.4.clone(),
        trapped: tr,
    };
    if !check_pocket {
        let all: Vec<Placed> = tuned.iter().map(|x| mk(x, None)).collect();
        let mut it = all.into_iter();
        let first = it.next().unwrap();
        return Placement::Found(Box::new(first), it.collect(), n);
    }
    for x in &tuned {
        let tr = pocket(g, &x.3, &x.2.launch);
        if tr <= g.pocket0.get() {
            return Placement::Found(Box::new(mk(x, Some(tr))), Vec::new(), n);
        }
    }
    Placement::Trapped
}

// ---------------------------------------------------------------- the re-layout (buy_next.search_relayout, choose_relayout)

fn apply_layout(gd: &GameData, vs: &Town, pos: &[[i64; 4]]) -> Town {
    let mut out = vs.clone();
    let at: FxHashMap<i64, [i64; 4]> = pos.iter().map(|p| (p[0], *p)).collect();
    for sb in out.buildings.iter_mut() {
        if let Some(p) = at.get(&sb.id) {
            if sb.x != p[1] || sb.y != p[2] || sb.rotation != p[3] {
                set_pos(gd, sb, p[1], p[2], p[3]);
            }
        }
    }
    out
}

/// buy_next.search_relayout: the layout search from the town as it stands, per seed (this engine's own search).
fn search_relayout(g: &G, vs: &Vs, launch: &Launch, log: &mut dyn FnMut(&str)) -> RelayoutFound {
    let ctx = ctx_of(g, vs);
    let l = layout_of(&vs.town);
    let tiles = tiles_of(&vs.town);
    let mut seeds = Vec::new();
    for seed in RELAYOUT_SEEDS {
        let t0 = now_ms();
        let ln = fit_launch(&vs.town, launch);
        let r = anneal(
            &g.gd,
            &l,
            &tiles,
            &l,
            &mut |x| make_scorer(ctx, &tiles, &l, x),
            AnnealOpts {
                seed,
                iters: Some(RELAYOUT_ITERS),
                tune: Some(Tune { launch: ln.clone(), xr: launch_range(&tiles), mv: launch_move }),
                screen: screen_of(ctx, None),
                ..Default::default()
            },
            &mut |_| {},
        );
        let rl = r.launch.clone().unwrap_or(ln);
        seeds.push((seed, r.layout.iter().map(|b| [b.id, b.x, b.y, b.rot.rem_euclid(4)]).collect(), rl));
        log(&format!("  re-layout seed {}: {} trial moves ({:.1} s)", seed, RELAYOUT_ITERS, (now_ms() - t0) / 1000.0));
    }
    RelayoutFound { iters: RELAYOUT_ITERS, seeds }
}

fn dead_count(rel: &Rel) -> f64 {
    rel.metrics.get("dead_tiles").and_then(|x| x.as_f64()).unwrap_or(0.0)
}

fn rates4_delta(a: &IndexMap<String, f64>, b: &IndexMap<String, f64>) -> IndexMap<String, f64> {
    RES4.iter().map(|r| (r.to_string(), a.get(*r).copied().unwrap_or(0.0) - b.get(*r).copied().unwrap_or(0.0))).collect()
}

/// buy_next.choose_relayout: of the valid re-layouts (fewer harvests trapping a worker than now, or none; no more dead
/// tiles than now; better than the town as it stands) one that traps no worker if any, then the best by the check;
/// else the town as it stands.
fn choose_relayout(g: &G, now: &State, found: &RelayoutFound) -> (State, RelayoutInfo) {
    let dead0 = dead_count(&now.check_rel);
    let mut best: Option<(usize, State)> = None;
    let mut tried = Vec::new();
    for (fi, (seed, layout, launch)) in found.seeds.iter().enumerate() {
        let v2 = Vs::new(apply_layout(&g.gd, &now.vs.town, layout));
        let st2 = base_state(g, v2, launch);
        let dead = dead_count(&st2.check_rel);
        let why = if st2.trapped != 0 && st2.trapped >= now.trapped {
            Some(format!("it traps a worker in a pocket in {} of 12 harvests ({} now)", st2.trapped, now.trapped))
        } else if dead > dead0 {
            Some(format!("it leaves {} resource tile{} dead (the tile rule; {} now)", js_num(dead), if dead != 1.0 { "s" } else { "" }, js_num(dead0)))
        } else if st2.check <= now.check {
            Some("it does not beat the town as it stands".to_string())
        } else {
            None
        };
        tried.push((*seed, st2.check, st2.trapped, dead, why.clone()));
        if why.is_none() {
            let better = match &best {
                None => true,
                Some((_, b)) => {
                    let (t2, tb) = ((st2.trapped > 0) as i32, (b.trapped > 0) as i32);
                    t2 < tb || (t2 == tb && st2.check > b.check)
                }
            };
            if better {
                best = Some((fi, st2));
            }
        }
    }
    let mut info = RelayoutInfo {
        iters: found.iters,
        now_value: now.check,
        now_trapped: now.trapped,
        now_dead: dead0,
        tried: tried.clone(),
        used: best.is_some(),
        gain_h: 0.0,
        why: None,
        seed: None,
        value: None,
        trapped: None,
        dead: None,
        moves: None,
        launch: None,
        rates_delta: None,
    };
    let (fi, st2) = match best {
        None => {
            let w: Vec<String> = tried.iter().map(|t| format!("seed {}: {}", t.0, t.4.clone().unwrap_or_else(|| "null".into()))).collect();
            info.why = Some(if w.is_empty() { "no search".into() } else { w.join("; ") });
            return (now.clone(), info);
        }
        Some(b) => b,
    };
    let old: FxHashMap<i64, &TownBuilding> = now.vs.town.buildings.iter().map(|b| (b.id, b)).collect();
    let mut moves = Vec::new();
    for b in &st2.vs.town.buildings {
        let o = old[&b.id];
        if o.x != b.x || o.y != b.y || o.rotation != b.rotation {
            moves.push(Move {
                id: b.id,
                ty: b.ty.clone(),
                name: b.name.clone().unwrap_or_else(|| "undefined".into()),
                from: [o.x, o.y, o.rotation],
                to: [b.x, b.y, b.rotation],
            });
        }
    }
    info.seed = Some(found.seeds[fi].0);
    info.gain_h = st2.check - now.check;
    info.value = Some(st2.check);
    info.trapped = Some(st2.trapped);
    info.dead = Some(dead_count(&st2.check_rel));
    info.moves = Some(moves);
    info.launch = Some(st2.launch.clone());
    info.rates_delta = Some(rates4_delta(&st2.check_rates, &now.check_rates));
    (st2, info)
}

// ---------------------------------------------------------------- candidates

fn income(g: &G, rates: &IndexMap<String, f64>) -> IndexMap<String, f64> {
    let mut out: IndexMap<String, f64> = RES4.iter().map(|r| (r.to_string(), rates.get(*r).copied().unwrap_or(0.0))).collect();
    *out.get_mut("kGold").unwrap() += g.run_gold_h;
    out
}

fn bounces_of(rel: &Rel, bid: i64, l: &[Bld]) -> Option<f64> {
    let hv = rel.harvest.as_ref()?;
    let i = l.iter().position(|b| b.id == bid)?;
    Some(hv.bounces[i])
}

/// buy_next.row_common: gain, deltas and payback by the independent check. A candidate whose launch was pocket-checked
/// (res.trapped set) takes the town's launch instead only if that launch traps a worker in no more than `limit` harvests.
fn row_common(g: &G, mut row: BuyRow, st: &State, res: &mut BuyResult, limit: Option<i64>) -> BuyRow {
    if res.check.is_none() {
        let mut c = check(g, &res.vs, &res.launch);
        let sl = fit_launch(&res.vs.town, &st.launch);
        if res.launch.x != sl.x || res.launch.aim[0] != sl.aim[0] || res.launch.aim[1] != sl.aim[1] {
            // the town's own launch too: never judged on a worse launch than the town it is compared with
            let c2 = check(g, &res.vs, &sl);
            if c2.v > c.v {
                let tr = if res.trapped.is_some() { Some(pocket(g, &res.vs, &sl)) } else { None };
                if tr.is_none() || tr.unwrap() <= limit.unwrap_or(i64::MIN) {
                    c = c2;
                    res.launch = sl.clone();
                    let e = evaluate(g, &res.vs, &sl);
                    res.value = e.v;
                    res.rates = e.rates;
                    res.rel = e.rel;
                    if tr.is_some() {
                        res.trapped = tr;
                    }
                }
            }
        }
        res.check = Some(c.v);
        res.check_rates = Some(c.rates);
        res.check_rel = Some(c.rel);
    }
    let chk = res.check.unwrap();
    row.value = Some(chk);
    let gain = chk - st.check;
    row.gain_h = Some(gain);
    row.screen_gain_h = Some(res.value - st.value);
    row.rates_delta = Some(rates4_delta(res.check_rates.as_ref().unwrap(), &st.check_rates));
    let cg = cost_ge(g, &row.cost);
    row.cost_ge = Some(cg);
    row.payback_h = Some(if gain > 0.0 { Some(cg / gain) } else { None });
    row.launch = Some(res.launch.clone());
    row.trapped = Some(res.trapped);
    row
}

fn tick(g: &G, what: &str) {
    g.done.set(g.done.get() + 1);
    (g.progress.borrow_mut())(g.done.get(), 0, what);
}

type Scored = (BuyRow, Option<BuyResult>);

fn bname(gd: &GameData, t: &str) -> String {
    gd.bdef(t).and_then(|d| d.name.clone()).unwrap_or_else(|| "undefined".into())
}

fn score_upgrade(g: &G, st: &State, bid: i64) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = &st.vs.town;
    let sb = vs.buildings.iter().find(|b| b.id == bid).unwrap();
    let t = sb.ty.clone();
    let lvl = sb.upgrade_lvl;
    let d = gd.bdef(&t);
    if sb.state != "kNormal" || can_upgrade(d, lvl) != Some(true) {
        return None;
    }
    let d = d.unwrap();
    let cost = next_cost(Some(d), lvl);
    let name = d.name.clone().unwrap_or_else(|| t.clone());
    let label = format!("Upgrade {} #{} at ({},{}) to level {}", bname(gd, &t), bid, sb.x, sb.y, lvl + 2);
    if unvalued(gd, &t) {
        // what it does is not in the economy model: listed with its card, not scored
        tick(g, &format!("{} #{}", bname(gd, &t), bid));
        let row = BuyRow {
            key: format!("upgrade:{}", bid),
            kind: "upgrade".into(),
            ty: Some(t.clone()),
            name,
            id: Some(bid),
            level: Some(lvl + 2),
            at: Some((sb.x, sb.y)),
            cost,
            unlock: Some(false),
            unvalued: Some(true),
            text: Some(card_text(gd, &t, lvl + 1)),
            label: Some(label),
            ..Default::default()
        };
        return Some((row, None));
    }
    let mut v2t = vs.as_ref().clone();
    v2t.buildings.iter_mut().find(|b| b.id == bid).unwrap().upgrade_lvl = lvl + 1;
    let v2 = Vs::new(v2t);
    let mut res = if evaluate(g, &v2, &st.launch).v == st.value {
        // the next level changes nothing the model scores: no re-tune, no check
        BuyResult {
            vs: v2,
            launch: st.launch.clone(),
            value: st.value,
            rates: st.rates.clone(),
            rel: st.rel.clone(),
            trapped: None,
            check: Some(st.check),
            check_rates: Some(st.check_rates.clone()),
            check_rel: Some(st.check_rel.clone()),
        }
    } else {
        let tn = tune(g, &v2, &st.launch, false);
        BuyResult { vs: v2, launch: tn.launch, value: tn.v, rates: tn.rates, rel: tn.rel, trapped: None, check: None, check_rates: None, check_rel: None }
    };
    let bp = match &d.upgrade_pts {
        None => Value::Null,
        Some(NumOrList::Num(x)) => json!(x),
        Some(NumOrList::List(l)) => {
            if (lvl as usize) < l.len() && lvl >= 0 {
                json!(l[lvl as usize])
            } else {
                json!(l)
            }
        }
    };
    let row = BuyRow {
        key: format!("upgrade:{}", bid),
        kind: "upgrade".into(),
        ty: Some(t.clone()),
        name,
        id: Some(bid),
        level: Some(lvl + 2),
        at: Some((sb.x, sb.y)),
        cost,
        unlock: Some(false),
        build_points: Some(bp),
        label: Some(label.clone()),
        ..Default::default()
    };
    tick(g, &label);
    let row = row_common(g, row, st, &mut res, None);
    Some((row, Some(res)))
}

fn next_id(vs: &Town) -> i64 {
    vs.buildings.iter().map(|b| b.id).fold(NEW_ID - 1, i64::max) + 1
}

/// A scored build and, when its pocket check was left to the caller, the other tuned spots after its best.
type ScoredBuild = (BuyRow, Option<BuyResult>, Vec<Placed>, Option<PlaceInfo>);

fn score_build(
    g: &G,
    st: &State,
    t: &str,
    region: Option<&FxHashSet<i64>>,
    dismantle: bool,
    chunk: Option<(i64, i64)>,
    check_pocket: bool,
) -> Option<ScoredBuild> {
    let gd = &*g.gd;
    let d = gd.def(t);
    let kind = build_kind(g, &st.vs.town, t);
    if kind != Some(Kind::Econ) && kind != Some(Kind::House) {
        return None;
    }
    let vs: Town = match chunk {
        Some(c) => {
            let mut v = st.vs.town.as_ref().clone();
            buy_chunk(&mut v, c);
            v
        }
        None => st.vs.town.as_ref().clone(),
    };
    let name = d.name.clone().unwrap_or_else(|| t.to_string());
    let (mut staff, mut loss, mut tab) = (None, 0.0, Vec::new());
    if is_mine_like(t) || is_idle_harvester(gd, t) {
        let w = pick_worker(g, &st.vs, t, &st.launch);
        staff = w.ch;
        loss = w.loss;
        tab = w.tab;
        if staff.is_none() {
            let row = BuyRow {
                key: format!("build:{}", t),
                kind: "build".into(),
                ty: Some(t.to_string()),
                name,
                cost: build_cost(gd, t),
                skip: Some("no idle character to work it".into()),
                ..Default::default()
            };
            return Some((row, None, Vec::new(), None));
        }
    }
    let bid = next_id(&vs);
    let res = best_placement(g, &vs, t, bid, staff.as_deref(), &st.launch, region, dismantle, check_pocket, None);
    let mut cost = build_cost(gd, t);
    if chunk.is_some() {
        *cost.entry("kGold".into()).or_insert(0.0) += chunk_price(&st.vs.town);
    }
    let mut key = format!("build:{}", t);
    if let Some(c) = chunk {
        key += &format!(":land{},{}", c.0, c.1);
    }
    if dismantle {
        key += ":dismantle";
    }
    let mut row = BuyRow {
        key,
        kind: if chunk.is_some() { "land" } else { "build" }.into(),
        ty: Some(t.to_string()),
        name,
        cost,
        unlock: Some(kind == Some(Kind::House)),
        staff: Some(staff.clone()),
        staff_loss_h: Some(loss),
        staff_table: Some(tab),
        build_points: Some(json!(d.scaffold_bounces.filter(|x| *x != 0.0 && !x.is_nan()).unwrap_or(5.0))),
        chunk: Some(chunk),
        ..Default::default()
    };
    let cs = chunk.map(|c| format!(" on land ({},{})", c.0, c.1)).unwrap_or_default();
    tick(g, &format!("{}{}", bname(gd, t), cs));
    let (p, alts) = match res {
        Placement::Found(p, alts, n) => {
            row.spots = Some(n);
            (p, alts)
        }
        other => {
            let base = if matches!(other, Placement::NoRoom) { "no room" } else { "every spot traps a worker in a pocket" };
            row.skip = Some(base.to_string() + if chunk.is_some() { " on that land" } else { " (even moving one-tile buildings aside)" });
            return Some((row, None, Vec::new(), None));
        }
    };
    let (nid, nx, ny, nrot) = p.info.new;
    row.id = Some(nid);
    row.place = Some([nx, ny, nrot]);
    row.moves = Some(p.info.moves.clone());
    row.dismantled = Some(p.info.dismantled.clone());
    row.bounces = Some(None);
    let what = format!("{} at ({},{})", bname(gd, t), nx, ny);
    row.label = Some(match chunk {
        Some(c) => format!("Buy land ({},{}) + {}", c.0, c.1, what),
        None => {
            format!("Build {}", what)
                + &p.info.dismantled.as_ref().map(|(id, dt)| format!(", dismantling {} #{}", bname(gd, dt), id)).unwrap_or_default()
        }
    });
    let mut br = BuyResult {
        vs: p.vs.clone(),
        launch: p.launch.clone(),
        value: p.value,
        rates: p.rates.clone(),
        rel: p.rel.clone(),
        trapped: p.trapped,
        check: None,
        check_rates: None,
        check_rel: None,
    };
    let mut row = row_common(g, row, st, &mut br, Some(g.pocket0.get()));
    row.bounces = Some(bounces_of(br.check_rel.as_ref().unwrap(), nid, &layout_of(&p.vs.town)));
    let info = p.info.clone();
    Some((row, Some(br), if check_pocket { Vec::new() } else { alts }, Some(info)))
}

fn score_land_bare(g: &G, st: &State, chunk: (i64, i64), check_pocket: bool) -> Scored {
    let mut v2t = st.vs.town.as_ref().clone();
    buy_chunk(&mut v2t, chunk);
    let v2 = Vs::new(v2t);
    let tn = tune(g, &v2, &st.launch, false);
    let trapped = if check_pocket { Some(pocket(g, &v2, &tn.launch)) } else { None };
    let mut res = BuyResult { vs: v2, launch: tn.launch, value: tn.v, rates: tn.rates, rel: tn.rel, trapped, check: None, check_rates: None, check_rel: None };
    let mut cost = ResourceMap::new();
    cost.insert("kGold".into(), chunk_price(&st.vs.town));
    let label = format!("Buy land ({},{}) (nothing built on it)", chunk.0, chunk.1);
    let mut row = BuyRow {
        key: format!("land:{},{}", chunk.0, chunk.1),
        kind: "land".into(),
        ty: None,
        name: "Land".into(),
        chunk: Some(Some(chunk)),
        cost,
        unlock: Some(false),
        label: Some(label.clone()),
        ..Default::default()
    };
    tick(g, &label);
    if check_pocket && res.trapped.unwrap_or(0) > st.trapped {
        row.skip = Some("the bigger harvest area traps a worker in a pocket".into());
        return (row, None);
    }
    let row = row_common(g, row, st, &mut res, Some(st.trapped));
    (row, Some(res))
}

/// tools/buy_next.score_land: bare and every bundle type scored first, then pocket-checked in order of gain.
fn score_land(g: &G, st: &State, chunk: (i64, i64), bundle: &[String]) -> Scored {
    let cells: FxHashSet<i64> = chunk_cells(chunk).into_iter().collect();
    let mut opts: Vec<(BuyRow, BuyResult, Vec<Placed>)> = Vec::new();
    let bare = score_land_bare(g, st, chunk, false);
    opts.push((bare.0.clone(), bare.1.clone().unwrap(), Vec::new()));
    for t in bundle {
        if let Some((row, Some(res), alts, _)) = score_build(g, st, t, Some(&cells), false, Some(chunk), false) {
            opts.push((row, res, alts));
        }
    }
    let mut ord: Vec<usize> = (0..opts.len()).collect();
    ord.sort_by(|&a, &b| {
        let d = opts[b].0.gain_h.unwrap() - opts[a].0.gain_h.unwrap();
        if d != 0.0 && !d.is_nan() {
            d.partial_cmp(&0.0).unwrap()
        } else {
            a.cmp(&b)
        }
    });
    for i in ord {
        let (row, res, alts) = &opts[i];
        let mut tries: Vec<(BuyResult, Option<PlaceInfo>)> = vec![(res.clone(), None)];
        for p in alts {
            tries.push((
                BuyResult {
                    vs: p.vs.clone(),
                    launch: p.launch.clone(),
                    value: p.value,
                    rates: p.rates.clone(),
                    rel: p.rel.clone(),
                    trapped: None,
                    check: None,
                    check_rates: None,
                    check_rel: None,
                },
                Some(p.info.clone()),
            ));
        }
        for (k, (rr, info)) in tries.iter_mut().enumerate() {
            let tr = pocket(g, &rr.vs, &rr.launch);
            if tr <= st.trapped {
                rr.trapped = Some(tr);
                let mut row = row_common(g, row.clone(), st, rr, Some(st.trapped));
                if k > 0 {
                    let info = info.as_ref().unwrap();
                    let (nid, nx, ny, nrot) = info.new;
                    row.place = Some([nx, ny, nrot]);
                    row.moves = Some(info.moves.clone());
                    row.bounces = Some(bounces_of(rr.check_rel.as_ref().unwrap(), nid, &layout_of(&rr.vs.town)));
                    row.label = Some(format!("Buy land ({},{}) + {} at ({},{})", chunk.0, chunk.1, bname(&g.gd, row.ty.as_deref().unwrap()), nx, ny));
                }
                return (row, Some(rr.clone()));
            }
        }
    }
    let mut row = bare.0;
    row.skip = Some("every option on that land traps a worker in a pocket".into());
    (row, None)
}

/// buy_next.bundle_tile_type: the resource tile of `res` that can be built now (owned, valued), first by type name.
fn bundle_tile_type(g: &G, vs: &Town, res: &str) -> Option<String> {
    for t in owned_blueprints(vs) {
        if let Some(d) = g.gd.bdef(&t) {
            if d.flags.iter().any(|f| f == "IsResource") && d.resource.as_deref() == Some(res) && build_kind(g, vs, &t) == Some(Kind::Econ) {
                return Some(t);
            }
        }
    }
    None
}

fn owned_blueprints(vs: &Town) -> Vec<String> {
    let mut v: Vec<String> = vs.blueprints.iter().filter(|bp| truthy(&bp.has)).map(|bp| bp.ty.clone()).collect();
    v.sort();
    v.dedup();
    v
}

fn add_cost(cost: &mut ResourceMap, c: &ResourceMap) {
    for (r, a) in c {
        *cost.entry(r.clone()).or_insert(0.0) += a;
    }
}

/// buy_next.score_bundle: a saturated harvester's upgrade with k new tiles in its range (k = 0: its tiles upgraded).
fn score_bundle(g: &G, st: &State, hid: i64, k: i64) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = &st.vs.town;
    let hb = vs.buildings.iter().find(|b| b.id == hid)?;
    if hb.state != "kNormal" || can_upgrade(gd.bdef(&hb.ty), hb.upgrade_lvl) != Some(true) {
        return None;
    }
    let t = hb.ty.clone();
    let lvl = hb.upgrade_lvl;
    let d = gd.def(&t);
    let res_t = gd.roles(&t).harvest.as_ref().unwrap().0.clone();
    let mut cost = next_cost(Some(d), lvl);
    let mut v2 = vs.as_ref().clone();
    v2.buildings.iter_mut().find(|b| b.id == hid).unwrap().upgrade_lvl = lvl + 1;
    let near = Bld { id: hid, ty: t.clone(), x: hb.x, y: hb.y, rot: hb.rotation, lvl: lvl + 1, state: "kNormal".into(), planned: false };
    let head = format!("Upgrade {} #{} to level {}", bname(gd, &t), hid, lvl + 2);
    let mut row = BuyRow {
        key: format!("bundle:{}:{}", hid, k),
        kind: "bundle".into(),
        ty: Some(t.clone()),
        name: d.name.clone().unwrap_or_else(|| t.clone()),
        id: Some(hid),
        level: Some(lvl + 2),
        at: Some((hb.x, hb.y)),
        unlock: Some(false),
        tiles_added: Some(k),
        moves: Some(Vec::new()),
        places: Some(Vec::new()),
        parts: Some(vec![head.clone()]),
        ..Default::default()
    };
    let mut launch = st.launch.clone();
    let mut res: BuyResult;
    if k == 0 {
        let mut up = Vec::new();
        for b in v2.buildings.iter_mut() {
            let r = gd.roles(&b.ty);
            if b.state == "kNormal" && r.has_resource && r.resource.as_deref() == Some(res_t.as_str()) && can_upgrade(gd.bdef(&b.ty), b.upgrade_lvl) == Some(true) {
                let tb = Bld { id: b.id, ty: b.ty.clone(), x: b.x, y: b.y, rot: b.rotation, lvl: b.upgrade_lvl, state: b.state.clone(), planned: false };
                if in_range(gd, &near, &tb) {
                    add_cost(&mut cost, &next_cost(gd.bdef(&b.ty), b.upgrade_lvl));
                    b.upgrade_lvl += 1;
                    up.push(b.id);
                }
            }
        }
        if up.is_empty() {
            return None;
        }
        row.parts.as_mut().unwrap().push(format!("its {} {} tile{} in range upgraded one level", up.len(), rname(&res_t), if up.len() != 1 { "s" } else { "" }));
        row.upgraded = Some(up);
        let v2 = Vs::new(v2);
        let tn = tune(g, &v2, &launch, false);
        res = BuyResult { vs: v2, launch: tn.launch, value: tn.v, rates: tn.rates, rel: tn.rel, trapped: None, check: None, check_rates: None, check_rel: None };
    } else {
        let tt = bundle_tile_type(g, vs, &res_t)?;
        let mut cur = v2;
        let mut last: Option<Placed> = None;
        for _ in 0..k {
            let bid = next_id(&cur);
            let p = match best_placement(g, &cur, &tt, bid, None, &launch, None, false, false, Some(&near)) {
                Placement::Found(p, _, _) => p,
                _ => return None,
            };
            add_cost(&mut cost, &build_cost(gd, &tt));
            cur = p.vs.town.as_ref().clone();
            launch = p.launch.clone();
            let (nid, nx, ny, nrot) = p.info.new;
            row.places.as_mut().unwrap().push([nid, nx, ny, nrot]);
            row.moves.as_mut().unwrap().extend(p.info.moves.iter().cloned());
            last = Some(*p);
        }
        let last = last.unwrap();
        res = BuyResult {
            vs: last.vs.clone(),
            launch: last.launch.clone(),
            value: last.value,
            rates: last.rates.clone(),
            rel: last.rel.clone(),
            trapped: None,
            check: None,
            check_rates: None,
            check_rel: None,
        };
        let at: Vec<String> = row.places.as_ref().unwrap().iter().map(|p| format!("({},{})", p[1], p[2])).collect();
        row.parts.as_mut().unwrap().push(format!("{} {}{} in its range at {}", k, bname(gd, &tt), if k != 1 { "s" } else { "" }, at.join(", ")));
        row.tile_type = Some(tt);
    }
    tick(g, &head);
    res.trapped = Some(pocket(g, &res.vs, &res.launch));
    row.cost = cost;
    row.label = Some(
        head + " + "
            + &if k != 0 {
                format!("{} {}{} in range", k, bname(gd, row.tile_type.as_deref().unwrap()), if k != 1 { "s" } else { "" })
            } else {
                format!("its {} tiles in range upgraded", row.upgraded.as_ref().unwrap().len())
            },
    );
    if res.trapped.unwrap() > g.pocket0.get() {
        row.skip = Some("every spot traps a worker in a pocket".into());
        return Some((row, None));
    }
    let row = row_common(g, row, st, &mut res, Some(g.pocket0.get()));
    Some((row, Some(res)))
}

/// buy_next.bundles: every saturated harvester that can be upgraded, k = 1 .. TILE_BUNDLE, then its tiles upgraded.
fn bundles(g: &G, st: &State) -> Vec<Scored> {
    let mut out = Vec::new();
    for h in harvesters(g, st) {
        if !h.saturated {
            continue;
        }
        for k in (1..=TILE_BUNDLE).chain(std::iter::once(0)) {
            if let Some(x) = score_bundle(g, st, h.id, k) {
                out.push(x);
            }
        }
    }
    out
}

fn why(g: &G, row: &BuyRow) -> String {
    let mut parts: Vec<String> = Vec::new();
    if let Some(d) = &row.rates_delta {
        let ch: Vec<String> = d.iter().filter(|(_, v)| v.abs() >= 0.05).map(|(r, v)| format!("{} {}/h", fmt_s1(*v), rname(r))).collect();
        if !ch.is_empty() {
            parts.push(ch.join(", "));
        }
    }
    if let Some(Some(b)) = row.bounces {
        parts.push(format!("{} bounces a harvest on it", py_fmt_f(b, 0)));
    }
    if row.kind == "bundle" {
        parts.push(format!("together: {}", row.parts.as_ref().unwrap().join("; ")));
    }
    if let Some(Some(s)) = &row.staff {
        parts.push(format!(
            "worked by {}{}",
            s,
            if is_mine_like(row.ty.as_deref().unwrap()) {
                format!(" (out of the harvest: {}/h)", fmt_s1(-row.staff_loss_h.unwrap_or(0.0)))
            } else {
                " (still harvests)".into()
            }
        ));
    }
    if let Some(m) = &row.moves {
        if !m.is_empty() {
            parts.push(format!("moves {}", m.iter().map(|m| format!("{} #{} to ({},{})", m.name, m.id, m.to[0], m.to[1])).collect::<Vec<_>>().join(", ")));
        }
    }
    if let Some(Some((id, t))) = &row.dismantled {
        parts.push(format!("DISMANTLES {} #{}: its effect is not in the model", bname(&g.gd, t), id));
    }
    if row.unlocks() {
        parts.push(format!("unlocks {} (unlock first)", g.gd.def(row.ty.as_deref().unwrap()).houses_char.clone().unwrap_or_else(|| "undefined".into())));
    }
    if parts.is_empty() {
        "no change in the model".into()
    } else {
        parts.join("; ")
    }
}

/// buy_next.harvesters: per harvester, the tiles in range, their regrowth and draw, and whether it is saturated.
fn harvesters(g: &G, st: &State) -> Vec<Harvester> {
    let rel = &st.check_rel;
    let l = layout_of(&st.vs.town);
    let idx: FxHashMap<i64, usize> = l.iter().enumerate().map(|(i, b)| (b.id, i)).collect();
    let pt: FxHashMap<usize, &crate::economy::TileDetail> = rel.economy.per_tile.iter().flatten().map(|p| (p.i, p)).collect();
    let mut out = Vec::new();
    for b in &l {
        let h = match &g.gd.roles(&b.ty).harvest {
            Some(h) => h.0.clone(),
            None => continue,
        };
        let tiles: Vec<&crate::economy::TileDetail> = rel
            .reach
            .get(&b.id)
            .map(|v| v.iter().filter_map(|t| idx.get(t).and_then(|i| pt.get(i).copied())).collect())
            .unwrap_or_default();
        let (mut reg, mut dr) = (0.0, 0.0);
        for p in &tiles {
            reg += p.regrow_h;
        }
        for p in &tiles {
            dr += p.draw_h;
        }
        let sat = !tiles.is_empty() && tiles.iter().all(|p| p.draw_h >= p.regrow_h - 1e-9);
        let res = rname(&h);
        let name = g.gd.bdef(&b.ty).and_then(|d| d.name.clone()).unwrap_or_else(|| b.ty.clone());
        let n = tiles.len();
        let text = format!("{} #{} (level {}): ", name, b.id, b.lvl + 1)
            + &if n > 0 {
                format!("{} {} tile{} in range regrow {}/h, drawn {}/h: ", n, res, if n != 1 { "s" } else { "" }, fmt1(reg), fmt1(dr))
                    + if sat { "saturated (a higher level adds nothing; faster regrowth, tile upgrades or more tiles in range do)" } else { "not saturated" }
            } else {
                format!("no {} tiles in range", res)
            };
        out.push(Harvester { id: b.id, name, level: b.lvl + 1, res: h, tiles: n, regrow_h: reg, draw_h: dr, saturated: sat, text, bundle: None });
    }
    out
}

/// (now, harvests, hours, short)
fn afford(g: &G, cost: &ResourceMap, stock: &IndexMap<String, f64>, inc: &IndexMap<String, f64>) -> (bool, Option<i64>, Option<f64>, IndexMap<String, f64>) {
    let mut short = IndexMap::new();
    for (r, a) in cost {
        let s = stock.get(r).copied().unwrap_or(0.0);
        if *a > s {
            short.insert(r.clone(), a - s);
        }
    }
    if short.is_empty() {
        return (true, Some(0), Some(0.0), short);
    }
    let mut hrs: f64 = 0.0;
    for (r, s) in &short {
        let i = inc.get(r).copied().unwrap_or(0.0);
        if i <= 0.0 || i.is_nan() {
            return (false, None, None, short);
        }
        hrs = hrs.max(s / i);
    }
    (false, Some(((hrs * g.hph - 1e-9).ceil() as i64).max(1)), Some(hrs), short)
}

// ---------------------------------------------------------------- the ranking and the order

/// buy_next.base_state: the town's launch climbed by the check until no grid neighbour is better.
fn base_state(g: &G, vs: Rc<Vs>, launch: &Launch) -> State {
    let mut tn = tune(g, &vs, launch, true);
    for _ in 0..CLIMB_ROUNDS - 1 {
        let nxt = tune(g, &vs, &tn.launch, true);
        if nxt.v <= tn.v {
            break;
        }
        tn = nxt;
    }
    let e = evaluate(g, &vs, &tn.launch);
    let trapped = pocket(g, &vs, &tn.launch);
    State { vs, launch: tn.launch, value: e.v, rates: e.rates, rel: e.rel, trapped, check: tn.v, check_rates: tn.rates, check_rel: tn.rel }
}

fn candidates(g: &G, st: &State, log: &mut dyn FnMut(&str)) -> (Vec<BuyRow>, IndexMap<String, BuyResult>) {
    let vs = &st.vs.town;
    let mut rows: Vec<BuyRow> = Vec::new();
    let mut results: IndexMap<String, BuyResult> = IndexMap::new();
    let mut add = |rows: &mut Vec<BuyRow>, x: Option<Scored>| {
        if let Some((r, res)) = x {
            if let Some(res) = res {
                results.insert(r.key.clone(), res);
            }
            rows.push(r);
        }
    };
    let t0 = now_ms();
    let mut ids: Vec<&TownBuilding> = vs.buildings.iter().collect();
    ids.sort_by_key(|b| b.id);
    for sb in ids {
        if sb.state == "kNormal" && can_upgrade(g.gd.bdef(&sb.ty), sb.upgrade_lvl) == Some(true) {
            add(&mut rows, score_upgrade(g, st, sb.id));
        }
    }
    log(&format!("  upgrades scored ({:.1} s)", (now_ms() - t0) / 1000.0));
    let mut builds: Vec<BuyRow> = Vec::new();
    for t in owned_blueprints(vs) {
        let k = if g.gd.bdef(&t).is_some() { build_kind(g, vs, &t) } else { None };
        match k {
            Some(Kind::Econ) | Some(Kind::House) => {
                let x = score_build(g, st, &t, None, false, None, true).unwrap();
                let no_room = x.0.skip.as_deref().map(|s| s.starts_with("no room")).unwrap_or(false);
                builds.push(x.0.clone());
                add(&mut rows, Some((x.0, x.1)));
                if no_room {
                    add(&mut rows, score_build(g, st, &t, None, true, None, true).map(|x| (x.0, x.1)));
                }
            }
            Some(Kind::Other) => {
                rows.push(BuyRow {
                    key: format!("build:{}", t),
                    kind: "build".into(),
                    ty: Some(t.clone()),
                    name: g.gd.name_of(&t),
                    cost: build_cost(&g.gd, &t),
                    unlock: Some(false),
                    unvalued: Some(true),
                    text: Some(card_text(&g.gd, &t, 0)),
                    label: Some(format!("Build {}", bname(&g.gd, &t))),
                    ..Default::default()
                });
            }
            None => {}
        }
    }
    log(&format!("  new buildings scored ({:.1} s)", (now_ms() - t0) / 1000.0));
    let mut ranked_b: Vec<(usize, &BuyRow)> = builds.iter().filter(|r| r.gain_h.is_some()).enumerate().collect();
    ranked_b.sort_by(|a, b| {
        let d = b.1.gain_h.unwrap() - a.1.gain_h.unwrap();
        if d != 0.0 && !d.is_nan() {
            d.partial_cmp(&0.0).unwrap()
        } else {
            a.0.cmp(&b.0)
        }
    });
    let mut bundle: Vec<String> = ranked_b.iter().take(BUNDLE_TYPES).map(|(_, r)| r.ty.clone().unwrap()).collect();
    for r in &builds {
        if r.skip.as_deref().map(|s| s.starts_with("no room")).unwrap_or(false) && !bundle.contains(r.ty.as_ref().unwrap()) {
            bundle.push(r.ty.clone().unwrap());
        }
    }
    for c in buyable_chunks(vs) {
        add(&mut rows, Some(score_land(g, st, c, &bundle)));
    }
    log(&format!("  land scored ({:.1} s)", (now_ms() - t0) / 1000.0));
    for x in bundles(g, st) {
        add(&mut rows, Some(x));
    }
    log(&format!("  harvester bundles scored ({:.1} s)", (now_ms() - t0) / 1000.0));
    let stock: IndexMap<String, f64> = vs.resources.clone();
    let inc = income(g, &st.check_rates);
    let hv: FxHashMap<i64, Harvester> = harvesters(g, st).into_iter().map(|h| (h.id, h)).collect();
    for r in rows.iter_mut() {
        if r.unvalued == Some(true) {
            let (ok, n, hrs, short) = afford(g, &r.cost, &stock, &inc);
            r.afford_now = Some(ok);
            r.afford_harvests = Some(n);
            r.wait_h = Some(hrs);
            r.short = Some(short);
            r.cost_ge = Some(cost_ge(g, &r.cost));
            continue;
        }
        if r.gain_h.is_none() {
            continue;
        }
        let (ok, n, hrs, short) = afford(g, &r.cost, &stock, &inc);
        r.afford_now = Some(ok);
        r.afford_harvests = Some(n);
        r.wait_h = Some(hrs);
        r.short = Some(short);
        let mut w = why(g, r);
        if r.kind == "upgrade" {
            if let Some(h) = r.id.and_then(|i| hv.get(&i)) {
                if h.tiles > 0 {
                    w += "; ";
                    w += if h.saturated {
                        "saturated now: its tiles are drawn as fast as they regrow"
                    } else {
                        "not saturated: its tiles regrow faster than it draws"
                    };
                }
            }
        }
        r.why = Some(w);
    }
    (rows, results)
}

fn rank_cmp(a: &BuyRow, b: &BuyRow) -> std::cmp::Ordering {
    let (ua, ub) = (if a.unlocks() { 0 } else { 1 }, if b.unlocks() { 0 } else { 1 });
    if ua != ub {
        return ua.cmp(&ub);
    }
    let (pa, pb) = (a.payback().unwrap_or(f64::INFINITY), b.payback().unwrap_or(f64::INFINITY));
    if pa != pb {
        return if pa < pb { std::cmp::Ordering::Less } else { std::cmp::Ordering::Greater };
    }
    a.key.cmp(&b.key)
}

/// buy_next.ranked: scored, gaining (or unlocking), not dismantling, not skipped (a chunk whose every option traps a
/// worker comes back as its bare row, scored, with skip set: never recommended).
pub fn ranked(rows: &[BuyRow]) -> Vec<BuyRow> {
    let mut v: Vec<BuyRow> = rows
        .iter()
        .filter(|r| r.gain_h.is_some() && (r.gain_h.unwrap() >= MIN_GAIN || r.unlocks()) && !r.dismantles() && r.skip.is_none())
        .cloned()
        .collect();
    v.sort_by(rank_cmp);
    v
}

fn ranked_idx(rows: &[BuyRow]) -> Vec<usize> {
    let mut v: Vec<usize> = (0..rows.len())
        .filter(|&i| {
            let r = &rows[i];
            r.gain_h.is_some() && (r.gain_h.unwrap() >= MIN_GAIN || r.unlocks()) && !r.dismantles() && r.skip.is_none()
        })
        .collect();
    v.sort_by(|&a, &b| rank_cmp(&rows[a], &rows[b]));
    v
}

fn rescore(g: &G, st: &State, row: &BuyRow) -> Option<Scored> {
    let strip = |x: Option<ScoredBuild>| x.map(|x| (x.0, x.1));
    if row.kind == "upgrade" {
        if !st.vs.town.buildings.iter().any(|b| Some(b.id) == row.id) {
            return None;
        }
        return score_upgrade(g, st, row.id.unwrap());
    }
    if row.kind == "bundle" {
        return score_bundle(g, st, row.id.unwrap(), row.tiles_added.unwrap());
    }
    let own = owned_chunks(&st.vs.town);
    if row.kind == "land" {
        let c = row.chunk.flatten().unwrap();
        let buyable = buyable_chunks(&st.vs.town).contains(&c);
        if row.ty.is_none() {
            return if own.contains(&c) || !buyable { None } else { Some(score_land_bare(g, st, c, true)) };
        }
        let cells: FxHashSet<i64> = chunk_cells(c).into_iter().collect();
        if own.contains(&c) {
            return strip(score_build(g, st, row.ty.as_deref().unwrap(), Some(&cells), false, None, true));
        }
        if !buyable {
            return None;
        }
        return strip(score_build(g, st, row.ty.as_deref().unwrap(), Some(&cells), false, Some(c), true));
    }
    strip(score_build(g, st, row.ty.as_deref().unwrap(), None, false, None, true))
}

/// JS Math.round(v * 1000) / 1000.
fn round3(v: f64) -> f64 {
    (v * 1000.0 + 0.5).floor() / 1000.0
}

fn order(g: &G, st0: &State, rows: &[BuyRow], steps: usize, log: &mut dyn FnMut(&str)) -> Vec<BuyStep> {
    let pool: Vec<BuyRow> = ranked(rows).into_iter().take(POOL).collect();
    let mut st = st0.clone();
    let mut stock: IndexMap<String, f64> = IndexMap::new();
    // crystals in hand count too (no income: a crystal cost waits on the stock alone), or a crystal price is never met
    for r in RES4.iter().chain(["kGem"].iter()) {
        stock.insert(r.to_string(), st.vs.town.resources.get(*r).copied().unwrap_or(0.0));
    }
    let mut t_h = 0.0;
    let mut out = Vec::new();
    let mut cur: Vec<(BuyRow, BuyResult)> = Vec::new();
    {
        let res = g.results.borrow();
        for r in pool {
            if let Some(x) = res.get(&r.key) {
                cur.push((r, x.clone()));
            }
        }
    }
    for k in 0..steps {
        let inc = income(g, &st.check_rates);
        let mut best: Option<((i32, f64, String), usize, f64, Option<i64>)> = None;
        let fl: IndexMap<String, f64> = stock.iter().map(|(x, v)| (x.clone(), (v + 1e-9).floor())).collect();
        let mut seen: Vec<Also> = Vec::new();
        for (ci, (r, _)) in cur.iter().enumerate() {
            let gain = match r.gain_h {
                Some(x) => x,
                None => continue,
            };
            let (_, n, hrs, _) = afford(g, &r.cost, &fl, &inc);
            seen.push(Also { key: r.key.clone(), label: r.label.clone().unwrap_or_default(), gain_h: gain, payback_h: r.payback(), wait_h: hrs });
            if gain < MIN_GAIN && !r.unlocks() {
                continue;
            }
            let hrs = match hrs {
                Some(h) => h,
                None => continue,
            };
            let key = (if r.unlocks() { 0 } else { 1 }, hrs + r.payback().unwrap_or(f64::INFINITY), r.key.clone());
            let better = match &best {
                None => true,
                Some((bk, ..)) => key.0 < bk.0 || (key.0 == bk.0 && (key.1 < bk.1 || (key.1 == bk.1 && key.2 < bk.2))),
            };
            if better {
                best = Some((key, ci, hrs, n));
            }
        }
        let (_, ci, hrs, n) = match best {
            Some(b) => b,
            None => break,
        };
        let (r, res) = cur[ci].clone();
        for x in RES4 {
            *stock.get_mut(x).unwrap() += inc[x] * hrs;
        }
        for (x, a) in &r.cost {
            *stock.entry(x.clone()).or_insert(0.0) -= a;
        }
        t_h += hrs;
        let sa: IndexMap<String, f64> = RES4.iter().map(|x| (x.to_string(), round3(stock[*x]))).collect();
        out.push(BuyStep {
            step: k + 1,
            key: r.key.clone(),
            label: r.label.clone().unwrap_or_default(),
            cost: r.cost.clone(),
            gain_h: r.gain_h.unwrap(),
            payback_h: r.payback(),
            wait_h: hrs,
            harvests: n,
            at_h: t_h,
            why: r.why.clone().unwrap_or_default(),
            stock_after: sa,
            value_after: res.check.unwrap(),
            place: r.place,
            places: r.places.clone(),
            moves: r.moves.clone(),
            staff: r.staff.clone().flatten(),
            chunk: r.chunk.flatten(),
            also: seen.into_iter().filter(|x| x.key != r.key).collect(),
        });
        log(&format!("  step {}: {} (+{}/h)", k + 1, r.label.clone().unwrap_or_default(), fmt1(r.gain_h.unwrap())));
        let nst = base_state(g, res.vs.clone(), &res.launch); // the town after this step, its launch re-tuned by the check
        let mut nxt = Vec::new();
        for (p, _) in &cur {
            let x = match rescore(g, &nst, p) {
                Some((row, Some(res))) => (row, res),
                _ => continue,
            };
            let (mut row, res) = x;
            if row.gain_h.is_some() {
                row.why = Some(why(g, &row));
            }
            nxt.push((row, res));
        }
        st = nst;
        cur = nxt;
    }
    out
}

fn make_g<'p>(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts, progress: &'p mut dyn FnMut(usize, usize, &str)) -> (G<'p>, Rc<Vs>) {
    let ctx_opts = CtxOpts {
        aim: Some(opts.aim),
        harvests_per_hour: Some(opts.harvests_per_hour),
        goal: Some(opts.goal),
        site_min_bp: Some(opts.goal.site_min_bp()),
        staff: Some(BTreeMap::new()),
        fps: opts.fps,
        frame_jitter: opts.frame_jitter,
        frame_double: opts.frame_double,
        frame_triple: opts.frame_triple,
        ..Default::default()
    };
    let town = Arc::new(town.clone());
    let ctx0 = make_ctx(gd.clone(), town.clone(), &ctx_opts);
    let vw = values(&ctx0);
    let run_gold_h = match opts.gold_per_run {
        Some(g) => g * opts.harvests_per_hour,
        None => vw.1.run_gold_h,
    };
    let vs = Rc::new(Vs { town, ctx: OnceCell::new() });
    let _ = vs.ctx.set(ctx0);
    let g = G {
        gd,
        vw,
        hph: opts.harvests_per_hour,
        aim: opts.aim,
        goal: opts.goal,
        run_gold_h,
        pocket0: Cell::new(0),
        opts: ctx_opts,
        results: RefCell::new(IndexMap::new()),
        progress: RefCell::new(progress),
        done: Cell::new(0),
    };
    (g, vs)
}

/// Of 12 simulated harvests, how many trap a worker in a pocket: `town` (a result's) at `launch`, scored the way
/// buy_next(gd, base, opts) scores it. For checks: a row's `trapped` must be this for its result's town and launch.
pub fn trapped_at(gd: Arc<GameData>, base: &Town, opts: &BuyNextOpts, town: &Town, launch: &Launch) -> i64 {
    let mut nop = |_: usize, _: usize, _: &str| {};
    let (g, _) = make_g(gd, base, opts, &mut nop);
    pocket(&g, &Vs::new(town.clone()), launch)
}

/// buy_next.harvester_notes: per saturated harvester, the bundle that would make its upgrade pay.
fn harvester_notes(g: &G, mut hs: Vec<Harvester>, rows: &[BuyRow], st: &State) -> Vec<Harvester> {
    for h in hs.iter_mut() {
        if !h.saturated {
            continue;
        }
        let mut bs: Vec<&BuyRow> = rows.iter().filter(|r| r.kind == "bundle" && r.id == Some(h.id) && r.gain_h.is_some()).collect();
        bs.sort_by(|a, b| rank_cmp(a, b));
        let good: Vec<&&BuyRow> = bs.iter().filter(|r| r.gain_h.unwrap() >= MIN_GAIN).collect();
        if let Some(r) = good.first() {
            h.bundle = Some(Some((r.key.clone(), r.label.clone().unwrap_or_default(), r.gain_h.unwrap(), r.payback())));
            h.text += &format!("; what makes the upgrade pay: {} ({}/h, pays back in {})", r.label.clone().unwrap_or_default(), fmt_s1(r.gain_h.unwrap()), fmt_h(r.payback()));
        } else if !bs.is_empty() {
            h.bundle = Some(None);
            let m = bs.iter().map(|r| r.gain_h.unwrap()).fold(f64::NEG_INFINITY, f64::max);
            h.text += &format!("; no upgrade + tiles bundle pays (best {}/h)", fmt_s1(m));
        } else if rows.iter().any(|r| r.kind == "bundle" && r.id == Some(h.id)) {
            h.bundle = Some(None);
            h.text += "; every upgrade + tiles bundle traps a worker in a pocket";
        } else if st.vs.town.buildings.iter().any(|b| b.id == h.id && b.state == "kNormal" && can_upgrade(g.gd.bdef(&b.ty), b.upgrade_lvl) == Some(true)) {
            h.bundle = Some(None);
            h.text += "; no upgrade + tiles bundle fits (no room for another tile in its range, no tile in range to upgrade)";
        }
    }
    hs
}

/// score_bundle on `town` as it stands (no re-layout), for checks: the harvester `hid`'s upgrade with k tiles.
pub fn bundle_for(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts, hid: i64, k: i64) -> Option<(BuyRow, Option<BuyResult>)> {
    let mut nop = |_: usize, _: usize, _: &str| {};
    let (g, vs) = make_g(gd, town, opts, &mut nop);
    let l0 = full_launch(town, &town.last_harvest.clone().unwrap_or_else(default_launch));
    let st = base_state(&g, vs, &l0);
    g.pocket0.set(st.trapped);
    score_bundle(&g, &st, hid, k)
}

/// The base or the town now: value, rates, launch, trapped.
#[derive(Clone, Debug)]
pub struct Side {
    pub value: f64,
    pub rates: IndexMap<String, f64>,
    pub launch: Launch,
    pub trapped: i64,
}

impl Side {
    fn of(st: &State) -> Side {
        Side {
            value: st.check,
            rates: RES4.iter().map(|r| (r.to_string(), st.check_rates.get(*r).copied().unwrap_or(0.0))).collect(),
            launch: st.launch.clone(),
            trapped: st.trapped,
        }
    }
    fn to_json(&self) -> Value {
        json!({"value": self.value, "rates": resmap_json(&self.rates), "launch": launch_pair(&self.launch), "trapped": self.trapped})
    }
}

/// Buy next's result: the JSON of tools/buy_next.py (to_json) plus the towns behind the rows (results) for the app's
/// before / after views.
pub struct BuyNextOut {
    pub aim: AimMode,
    pub goal: Goal,
    pub harvests_per_hour: f64,
    pub harvests_per_hour_source: String,
    pub values: IndexMap<String, f64>,
    pub market: bool,
    pub stock: IndexMap<String, f64>,
    pub income_h: IndexMap<String, f64>,
    pub run_gold_h: f64,
    pub base: Side,
    /// The town as it stands (the base is its re-layout when one is used).
    pub now: Side,
    pub relayout: Option<RelayoutInfo>,
    pub rows: Vec<BuyRow>,
    pub dismantle: Vec<BuyRow>,
    pub unvalued: Vec<BuyRow>,
    pub unranked: Vec<BuyRow>,
    pub order: Vec<BuyStep>,
    pub harvesters: Vec<Harvester>,
    pub seconds: f64,
    /// The towns behind the rows, by key.
    pub results: IndexMap<String, BuyResult>,
    /// The base every row is scored on (its re-layout when one is used).
    pub base_result: BuyResult,
    /// The town as it stands.
    pub now_town: Arc<Town>,
}

impl BuyNextOut {
    /// tools/buy_next.py's JSON (without the towns).
    pub fn to_json(&self) -> Value {
        let rows = |v: &[BuyRow]| Value::Array(v.iter().map(|r| r.to_json()).collect());
        json!({
            "aim": self.aim.as_str(), "goal": self.goal.as_str(), "harvests_per_hour": self.harvests_per_hour,
            "harvests_per_hour_source": self.harvests_per_hour_source, "values": resmap_json(&self.values), "market": self.market,
            "stock": resmap_json(&self.stock), "income_h": resmap_json(&self.income_h), "run_gold_h": self.run_gold_h,
            "base": self.base.to_json(), "now": self.now.to_json(), "relayout": self.relayout.as_ref().map(|r| r.to_json()),
            "rows": rows(&self.rows), "dismantle": rows(&self.dismantle), "unvalued": rows(&self.unvalued), "unranked": rows(&self.unranked),
            "order": self.order.iter().map(|s| s.to_json()).collect::<Vec<_>>(),
            "harvesters": self.harvesters.iter().map(|h| h.to_json()).collect::<Vec<_>>(), "seconds": self.seconds,
        })
    }

    /// What the web app's before / after views read, per row key and for "base": the town's buildings (id, type, name,
    /// cells, upgrade_lvl), the launch, value, rates, check, checkRates and the harvest (collected, gold, bp) of the
    /// check's relations (else the score's), or null.
    pub fn results_json(&self) -> Value {
        let mut m = Map::new();
        m.insert("base".into(), result_json(&self.base_result));
        for (k, r) in &self.results {
            m.insert(k.clone(), result_json(r));
        }
        Value::Object(m)
    }

    /// buy_next.table: the text layout-now prints.
    pub fn text(&self, top: usize) -> String {
        buy_next_text(self, top)
    }
}

fn result_json(r: &BuyResult) -> Value {
    let rel = r.check_rel.as_ref().unwrap_or(&r.rel);
    let hv = rel.harvest.as_ref().map(|h| json!({"collected": resmap_json(&h.collected), "gold": h.gold, "bp": h.bp})).unwrap_or(Value::Null);
    json!({
        "town": {"buildings": r.vs.town.buildings.iter().map(|b| json!({"id": b.id, "type": b.ty, "name": b.name, "upgrade_lvl": b.upgrade_lvl,
            "cells": b.cells.iter().map(|c| json!([c.0, c.1])).collect::<Vec<_>>()})).collect::<Vec<_>>()},
        "launch": {"x": r.launch.x, "aim": r.launch.aim, "order": r.launch.order.clone().unwrap_or_default()},
        "value": r.value, "rates": resmap_json(&r.rates), "check": r.check, "checkRates": r.check_rates.as_ref().map(resmap_json),
        "harvest": hv, "trapped": r.trapped,
    })
}

/// tools/buy_next.run: the ranked candidates, the ones that could not be ranked, and the order of the next purchases.
pub fn buy_next(
    gd: Arc<GameData>,
    town: &Town,
    opts: &BuyNextOpts,
    log: &mut dyn FnMut(&str),
    progress: &mut dyn FnMut(usize, usize, &str),
) -> BuyNextOut {
    let t0 = now_ms();
    let (g, vs0) = make_g(gd, town, opts, progress);
    let market = town.buildings.iter().any(|b| b.ty == "kMarket" && b.state == "kNormal");
    let launch = full_launch(town, &town.last_harvest.clone().unwrap_or_else(default_launch));
    let now = base_state(&g, vs0, &launch);
    let mut st = now.clone();
    let mut rl = None;
    let found = match &opts.relayout {
        Relayout::None => None,
        Relayout::Found(f) => Some(f.clone()),
        Relayout::Search => {
            (g.progress.borrow_mut())(0, 0, "re-laying out the town first (layout search)");
            Some(search_relayout(&g, &now.vs, &now.launch, log))
        }
    };
    if let Some(f) = found {
        let (s, i) = choose_relayout(&g, &now, &f);
        st = s;
        rl = Some(i);
    }
    g.pocket0.set(st.trapped);
    log(&format!("base: {} gold eq./h ({} aim, {} harvests/h)", py_fmt_f(st.value, 1), g.aim.as_str(), py_fmt_f(g.hph, 2)));
    let (rows, results) = candidates(&g, &st, log);
    *g.results.borrow_mut() = results;
    let ords = order(&g, &st, &rows, opts.steps, log);
    let rk = ranked_idx(&rows);
    let is_dis = |r: &BuyRow| r.dismantles() && r.gain_h.is_some();
    let mut unval: Vec<&BuyRow> = rows.iter().filter(|r| r.unvalued == Some(true)).collect();
    unval.sort_by(|a, b| {
        let (fa, fb) = (if a.afford_now == Some(true) { 0 } else { 1 }, if b.afford_now == Some(true) { 0 } else { 1 });
        fa.cmp(&fb)
            .then_with(|| {
                let (ca, cb) = (a.cost_ge.unwrap_or(0.0), b.cost_ge.unwrap_or(0.0));
                if ca != cb {
                    if ca < cb {
                        std::cmp::Ordering::Less
                    } else {
                        std::cmp::Ordering::Greater
                    }
                } else {
                    std::cmp::Ordering::Equal
                }
            })
            .then(a.key.cmp(&b.key))
    });
    let mut hph_src = opts.harvests_per_hour_source.clone().unwrap_or_else(|| "given".into());
    if hph_src.is_empty() {
        hph_src = "given".into();
    }
    let vw = g.vw.clone();
    let hs = harvester_notes(&g, harvesters(&g, &st), &rows, &st);
    let results = g.results.borrow().clone();
    BuyNextOut {
        aim: g.aim,
        goal: g.goal,
        harvests_per_hour: g.hph,
        harvests_per_hour_source: hph_src,
        values: ["kGold", "kWheat", "kWood", "kStone", "bp", "xp"].iter().map(|k| (k.to_string(), vw.0.get(*k).copied().unwrap_or(f64::NAN))).collect(),
        market,
        stock: RES4.iter().map(|r| (r.to_string(), town.resources.get(*r).copied().unwrap_or(0.0))).collect(),
        income_h: income(&g, &st.check_rates),
        run_gold_h: g.run_gold_h,
        base: Side::of(&st),
        now: Side::of(&now),
        relayout: rl,
        rows: rk.iter().map(|&i| rows[i].clone()).collect(),
        dismantle: rows.iter().filter(|r| is_dis(r)).cloned().collect(),
        unvalued: unval.into_iter().cloned().collect(),
        unranked: rows.iter().enumerate().filter(|(i, r)| !rk.contains(i) && r.unvalued != Some(true) && !is_dis(r)).map(|(_, r)| r.clone()).collect(),
        order: ords,
        harvesters: hs,
        seconds: (now_ms() - t0) / 1000.0,
        results,
        base_result: st.result(),
        now_town: now.vs.town.clone(),
    }
}

fn pad(s: &str, n: usize) -> String {
    let l = s.chars().count();
    if l >= n {
        s.to_string()
    } else {
        format!("{}{}", s, " ".repeat(n - l))
    }
}
fn padl(s: &str, n: usize) -> String {
    let l = s.chars().count();
    if l >= n {
        s.to_string()
    } else {
        format!("{}{}", " ".repeat(n - l), s)
    }
}
fn cut(s: &str, n: usize) -> String {
    // JS String.slice counts UTF-16 units; the labels are ASCII apart from building names
    let u: Vec<u16> = s.encode_utf16().collect();
    if u.len() <= n {
        s.to_string()
    } else {
        String::from_utf16_lossy(&u[..n])
    }
}

/// tools/buy_next.relayout_lines: the re-layout every purchase is weighed on, or why the town as it stands is the base.
pub fn trap_lines(out: &BuyNextOut) -> Vec<String> {
    let now = &out.now;
    let mut lines = Vec::new();
    match &out.relayout {
        None => lines.push("Base: the town as it stands (no re-layout).".to_string()),
        Some(rl) if rl.used => {
            let n = rl.moves.as_ref().map(|m| m.len()).unwrap_or(0);
            lines.push(format!(
                "Re-layout alone (no purchase): {}/h, moving {} building{} (layout search, seed {}, {} trial moves; town now {}/h, re-laid {}/h); \
                 a worker trapped in a pocket in {} of 12 harvests ({} now). Every gain below is beyond it, on the re-laid town: make the \
                 re-layout first (scripts/layout-now.sh).",
                fmt_s1(rl.gain_h),
                n,
                if n != 1 { "s" } else { "" },
                rl.seed.unwrap(),
                rl.iters,
                py_fmt_f(now.value, 0),
                py_fmt_f(rl.value.unwrap(), 0),
                rl.trapped.unwrap(),
                now.trapped
            ));
            if rl.trapped.unwrap() != 0 {
                lines.push(format!(
                    "Note: the re-laid town still traps a worker in a pocket in {} of 12 simulated harvests ({} aim); a purchase that frees him gains that too.",
                    rl.trapped.unwrap(),
                    out.aim.as_str()
                ));
            }
        }
        Some(rl) => lines.push(format!("Re-layout alone: not used, the base is the town as it stands ({}).", rl.why.clone().unwrap_or_default())),
    }
    let used = out.relayout.as_ref().map(|r| r.used).unwrap_or(false);
    if now.trapped != 0 && !used {
        lines.push(format!(
            "Note: the town as it stands traps a worker in a pocket in {} of 12 simulated harvests ({} aim); a purchase that frees him gains that too.",
            now.trapped,
            out.aim.as_str()
        ));
    }
    lines
}

/// tools/buy_next.table: the text layout-now prints.
pub fn buy_next_text(out: &BuyNextOut, top: usize) -> String {
    let hph = out.harvests_per_hour;
    let mut lines = vec![
        format!(
            "BUY NEXT ({} aim, values in balanced gold equivalents; {} harvests/h; base {}/h)",
            out.aim.as_str(),
            py_fmt_f(hph, 2),
            py_fmt_f(out.base.value, 0)
        ),
        format!(
            "Stock: {}; income per harvest: {}",
            RES4.iter().map(|r| format!("{} {}", js_num(out.stock[*r]), rname(r))).collect::<Vec<_>>().join(", "),
            RES4.iter().map(|r| format!("{} {}", py_fmt_f(out.income_h[*r] / hph, 0), rname(r))).collect::<Vec<_>>().join(", ")
        ),
        format!(
            "Costs valued at the model's values ({}).",
            if out.market { "a Market is built, but its prices are not extracted yet" } else { "no Market: nothing can be bought for gold" }
        ),
    ];
    lines.extend(trap_lines(out));
    lines.push(String::new());
    lines.push(format!("{} {} {} {} {} {}", padl("#", 2), pad("buy", 52), pad("cost", 26), padl("gain/h", 7), padl("payback", 8), padl("afford", 12)));
    for (i, r) in out.rows.iter().take(top).enumerate() {
        let af = if r.afford_now == Some(true) {
            "now".to_string()
        } else {
            match r.afford_harvests.flatten() {
                None => "never".to_string(),
                Some(n) => format!("{} harvest{}", n, if n != 1 { "s" } else { "" }),
            }
        };
        lines.push(format!(
            "{} {} {} {} {} {}",
            padl(&(i + 1).to_string(), 2),
            pad(&cut(r.label.as_deref().unwrap_or(""), 52), 52),
            pad(&cut(&fmt_cost(&r.cost), 26), 26),
            padl(&fmt_s1(r.gain_h.unwrap()), 7),
            padl(&fmt_h(r.payback()), 8),
            padl(&af, 12)
        ));
        lines.push(format!("   {}why: {}", pad("", 2), r.why.clone().unwrap_or_else(|| "undefined".into())));
    }
    if !out.order.is_empty() {
        lines.push(String::new());
        lines.push("Order (each step scored again on the town after the steps before it):".into());
        for s in &out.order {
            lines.push(format!(
                "  {}. after {} of play{}: {} for {}, +{}/h, pays back in {}",
                s.step,
                fmt_h(Some(s.at_h)),
                match s.harvests {
                    Some(n) if n != 0 => format!(" ({} harvests)", n),
                    _ => " (now)".into(),
                },
                s.label,
                fmt_cost(&s.cost),
                fmt1(s.gain_h),
                fmt_h(s.payback_h)
            ));
            if !s.also.is_empty() {
                lines.push(format!("     also scored: {}", s.also.iter().map(|a| format!("{} {}/h", a.label, fmt_s1(a.gain_h))).collect::<Vec<_>>().join("; ")));
            }
        }
    }
    if !out.dismantle.is_empty() {
        lines.push(String::new());
        lines.push("Only by dismantling (its own effect is not in the model, so this is your call):".into());
        let mut ds: Vec<(usize, &BuyRow)> = out.dismantle.iter().enumerate().collect();
        ds.sort_by(|a, b| {
            let d = b.1.gain_h.unwrap() - a.1.gain_h.unwrap();
            if d != 0.0 && !d.is_nan() {
                d.partial_cmp(&0.0).unwrap()
            } else {
                a.0.cmp(&b.0)
            }
        });
        for (_, r) in ds.iter().take(3) {
            lines.push(format!("  {}: {}/h for {}", r.label.clone().unwrap_or_default(), fmt_s1(r.gain_h.unwrap()), fmt_cost(&r.cost)));
        }
    }
    if !out.harvesters.is_empty() {
        lines.push(String::new());
        lines.push("Harvesters now:".into());
        for h in &out.harvesters {
            lines.push(format!("  {}", h.text));
        }
    }
    if !out.unvalued.is_empty() {
        lines.push(String::new());
        lines.push("Not valued by the economy model (combat and stat buildings; what each does):".into());
        for r in &out.unvalued {
            let af = if r.afford_now == Some(true) {
                "now".to_string()
            } else {
                match r.afford_harvests.flatten() {
                    None => "never at this income".to_string(),
                    Some(n) => format!("in {} harvest{}", n, if n != 1 { "s" } else { "" }),
                }
            };
            let tx = r.text.clone().unwrap_or_default();
            lines.push(format!(
                "  {}: {}, affordable {}: {}",
                r.label.clone().unwrap_or_default(),
                fmt_cost(&r.cost),
                af,
                if tx.is_empty() { "no card text".to_string() } else { tx.join(" / ") }
            ));
        }
    }
    let sk: Vec<&BuyRow> = out.unranked.iter().filter(|r| r.skip.is_some() || r.gain_h.map(|g| g < MIN_GAIN).unwrap_or(false)).collect();
    if !sk.is_empty() {
        lines.push(String::new());
        let items: Vec<String> = sk
            .iter()
            .take(12)
            .map(|r| {
                format!(
                    "{}: {}",
                    r.label.clone().unwrap_or_else(|| r.name.clone()),
                    match &r.skip {
                        Some(s) => s.clone(),
                        None => format!("{}/h", fmt_s1(r.gain_h.unwrap())),
                    }
                )
            })
            .collect();
        lines.push(format!("Not ranked: {}{}", items.join("; "), if sk.len() > 12 { "; ..." } else { "" }));
    }
    lines.join("\n")
}

#[cfg(test)]
mod tests {
    // web/engine/test/buynext.test.ts: tools/buy_next.py's rules that do not need a simulation, and the engine's
    // own invariants on the fixture save (the full result is checked against Python by tools/parity_check.py buynext).
    use super::*;
    use crate::town::Chunk;

    fn repo(p: &str) -> String {
        std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap()
    }
    fn gd() -> Arc<GameData> {
        Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap())
    }
    fn fixture() -> Town {
        Town::from_json_str(&repo("data/fixtures/save-2dec-1531.json")).unwrap()
    }
    fn grid(t: &mut Town, owned: usize) {
        t.chunks = (0..25).map(|i| Chunk { cx: i % 5, cy: i / 5, purchased: (i as usize) < owned }).collect();
    }

    #[test]
    fn land_costs_purchased_chunks_plus_one_times_100() {
        let mut t = fixture();
        for (n, want) in [(4, 500.0), (5, 600.0), (6, 700.0)] {
            grid(&mut t, n);
            assert_eq!(chunk_price(&t), want);
        }
    }

    #[test]
    fn land_is_sold_next_to_owned_land_inside_the_grid() {
        let mut t = fixture();
        t.chunks = vec![Chunk { cx: 0, cy: 0, purchased: true }, Chunk { cx: 1, cy: 0, purchased: false }];
        assert_eq!(buyable_chunks(&t), vec![(1, 0), (0, 1)]);
        let fx = fixture();
        for c in buyable_chunks(&fx) {
            assert!(!fx.chunks.iter().any(|x| x.cx == c.0 && x.cy == c.1 && x.purchased));
        }
    }

    #[test]
    fn pocket_spans_finds_the_longest_stretch_inside_the_box() {
        let at = [
            (0.0, 0, 1, 0.0, 0.0),
            (1.0, 0, 2, 10.0, 0.0),
            (2.0, 0, 3, 20.0, 5.0),
            (3.0, 0, 4, 20.5, 5.5),
            (5.0, 0, 3, 20.2, 5.1),
            (9.0, 0, 4, 20.9, 5.9),
            (10.0, 0, 5, 30.0, 30.0),
        ];
        let sp = pocket_spans(&at, 2, POCKET_BOX);
        assert_eq!(sp[0].0, 7.0);
        assert_eq!(sp[0].1, 2.0);
        assert_eq!(sp[0].3, vec![3, 4]);
        assert_eq!(sp[1], (0.0, 0.0, 0.0, vec![]));
    }

    #[test]
    fn never_ranks_land_whose_every_option_traps_a_worker() {
        let row = |key: &str, skip: Option<&str>| BuyRow {
            key: key.into(),
            kind: "land".into(),
            name: "Land".into(),
            cost: [("kGold".to_string(), 600.0)].into_iter().collect(),
            unlock: Some(false),
            gain_h: Some(10.0),
            payback_h: Some(Some(60.0)),
            skip: skip.map(String::from),
            ..Default::default()
        };
        let r = ranked(&[row("land:3,0", Some("every option on that land traps a worker in a pocket")), row("land:0,1", None)]);
        assert_eq!(r.iter().map(|r| r.key.as_str()).collect::<Vec<_>>(), vec!["land:0,1"]);
    }

    #[test]
    fn buy_next_on_the_fixture_save() {
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, steps: 0, gold_per_run: Some(500.0), ..Default::default() };
        let out = buy_next(g.clone(), &town, &opts, &mut |_| {}, &mut |_, _, _| {});

        // a row's trapped harvests are counted at the launch it is scored at, even when that is the town's (PR #13);
        // ranked or not (under the rules of 3 Dec the pocket-checked rows of this save, Wheat Field builds and land,
        // gain nothing and are unranked)
        let checked: Vec<&BuyRow> =
            out.rows.iter().chain(out.unranked.iter()).filter(|r| matches!(r.trapped, Some(Some(_)))).collect();
        assert!(!checked.is_empty());
        for r in checked {
            let res = &out.results[&r.key];
            let l = r.launch.as_ref().unwrap();
            assert_eq!((l.x, l.aim), (res.launch.x, res.launch.aim));
            let tr = trapped_at(g.clone(), &town, &opts, &res.vs.town, &res.launch);
            assert_eq!((r.key.as_str(), r.trapped.flatten()), (r.key.as_str(), Some(tr)));
            assert!(tr <= out.base.trapped);
        }

        // every gain is measured against the town re-laid out with no purchase, reported once (PR #13 round 2)
        let rl = out.relayout.as_ref().unwrap();
        assert_eq!(rl.iters, RELAYOUT_ITERS);
        assert!(rl.used);
        assert_eq!(Some(out.base.value), rl.value);
        assert!(rl.value.unwrap() > out.now.value);
        assert!(rl.trapped == Some(0) || rl.trapped.unwrap() < rl.now_trapped);
        assert!(rl.dead.unwrap() <= rl.now_dead);
        for r in &out.rows {
            assert!((r.value.unwrap() - out.base.value - r.gain_h.unwrap()).abs() < 1e-9);
        }

        // the base result is the re-laid town, so a row's before / after shows only its purchase
        let base = &out.base_result;
        let at: FxHashMap<i64, [i64; 3]> = base.vs.town.buildings.iter().map(|b| (b.id, [b.x, b.y, b.rotation])).collect();
        let moves = rl.moves.as_ref().unwrap();
        assert!(!moves.is_empty());
        for m in moves {
            assert_eq!(at[&m.id], m.to);
        }
        assert!(!Arc::ptr_eq(&out.now_town, &base.vs.town));
        let ups: Vec<&BuyRow> = out.rows.iter().filter(|r| r.kind == "upgrade" && out.results.contains_key(&r.key)).collect();
        assert!(!ups.is_empty());
        for r in ups {
            let moved: Vec<i64> =
                out.results[&r.key].vs.town.buildings.iter().filter(|b| at.get(&b.id) != Some(&[b.x, b.y, b.rotation])).map(|b| b.id).collect();
            assert_eq!((r.key.as_str(), moved), (r.key.as_str(), vec![]));
        }

        // what the model cannot value is listed apart, with cost, affordability and card text; unlocks stay first
        assert!(!out.unvalued.is_empty());
        for r in &out.unvalued {
            assert!(r.text.is_some());
            assert!(r.afford_now.is_some());
            assert!(!["kGoldMine", "kIdleFarm", "kIdleLumberyard"].contains(&r.ty.as_deref().unwrap_or("")));
        }
        assert!(!out.rows.iter().chain(out.unranked.iter()).any(|r| r.unvalued == Some(true)));
        let nu = out.rows.iter().filter(|r| r.unlocks()).count();
        assert!(out.rows[..nu].iter().all(|r| r.unlocks()));

        // the gold a run pays comes from the Gold per run setting (PR #13)
        assert_eq!(out.run_gold_h, 500.0);
        assert_eq!(out.income_h["kGold"], out.base.rates["kGold"] + 500.0);
    }

    #[test]
    fn harvester_bundle_costs_and_places_a_tile_in_range() {
        let g = gd();
        let mut town = fixture();
        let lum = town.buildings.iter().find(|b| b.ty == "kIdleLumberyard").unwrap().clone();
        // the fixture's Lumberyard has no room in range: clear the stat buildings and idols near it
        let near = |b: &TownBuilding| b.cells.iter().map(|(x, y)| (x - lum.x).abs().max((y - lum.y).abs())).min().unwrap_or(i64::MAX) <= 4;
        let stat_like = ["kGraveyardIdol", "kConsulate", "kBattlefieldIdol", "kWheelwright", "kDesertIdol", "kMatchMaker", "kJeweler"];
        town.buildings.retain(|b| !(b.state == "kNormal" && stat_like.contains(&b.ty.as_str()) && near(b)));
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, ..Default::default() };
        let (row, _) = bundle_for(g.clone(), &town, &opts, lum.id, 1).unwrap();
        let mut want = next_cost(g.bdef("kIdleLumberyard"), lum.upgrade_lvl);
        for (r, a) in &g.def("kForest").build_cost {
            if *a != 0.0 {
                *want.entry(r.clone()).or_insert(0.0) += a;
            }
        }
        let sorted = |m: &ResourceMap| {
            let mut v: Vec<(String, f64)> = m.iter().map(|(k, v)| (k.clone(), *v)).collect();
            v.sort_by(|a, b| a.0.cmp(&b.0));
            v
        };
        assert_eq!(sorted(&row.cost), sorted(&want));
        let places = row.places.unwrap();
        assert_eq!(places.len(), 1);
        let [id, fx, fy, rot] = places[0];
        let src = Bld { id: lum.id, ty: "kIdleLumberyard".into(), x: lum.x, y: lum.y, rot: lum.rotation, lvl: lum.upgrade_lvl + 1, state: "kNormal".into(), planned: false };
        let tgt = Bld { id, ty: "kForest".into(), x: fx, y: fy, rot, lvl: 0, state: "kNormal".into(), planned: false };
        assert!(in_range(&g, &src, &tgt));
    }
}
