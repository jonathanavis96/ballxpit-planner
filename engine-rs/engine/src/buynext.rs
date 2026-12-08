//! Buy next: one ranked list of what to buy for the town (new buildings, upgrades, land) and in what order. A port of
//! tools/buy_next.py (the docstring there explains every rule) by way of the former TypeScript port (web/engine/src/buynext.ts, removed 3 Dec);
//! tools/parity_check.py buynext checks it equal to Python (the JSON and the printed table).
//!
//! Every candidate is scored on a copy of the save with the purchase made (built, staffed, levelled, land bought), by
//! the layout score (score::relations: the economy model plus the simulated harvest in the chosen aim mode), at values
//! derived from the real save and held fixed. New buildings are tried at every spot, making room by moving up to
//! MAX_DISPLACE one-tile buildings aside; the best spots get a small launch re-tune and a pocket check.

use crate::decode::{default_launch, TILE};
use crate::economy::{plan_hours_buy, plan_sell_surplus, rates_per_hour, PLAN_RES, tier_of, Goal, PlanInfo, Values, ValuesWhy, HOUSE_TIER_LVLS};
use crate::fdlibm::{atan2, cos, radians, sin};
use crate::gamedata::{at, GameData, NumOrList, ResourceMap};
use crate::geometry::{in_range, tkey, tx, ty, Bld, Tiles};
use crate::harvest::{aim_launches, pack, run_full, sample_stock, town_bonuses, AimMode, Field, RunScratch, EXCLUDED_WORKSTATIONS};
use crate::layout::{make_scorer, screen_of};
use crate::py::{js_num, py_fmt_f, py_fmt_g};
use crate::score::{make_ctx, relations, values, CtxOpts, Rel, ScoreCtx, VArg};
use crate::search::{anneal, now_ms, AnnealOpts, Tune};
use serde::{Deserialize, Serialize};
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
use std::future::Future;
use std::pin::Pin;
use std::rc::Rc;
use std::sync::Arc;
use std::task::{Context, Poll};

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
/// The pocket check's harvests in hand aim (layout.pocket_check's 12); helper aim at a fixed frame time: 1 (Fixed::pocket_n).
pub const POCKET_RUNS: usize = 12;
pub const RELAYOUT_ITERS: u64 = 2000;
pub const RELAYOUT_SEEDS: [u32; 4] = [1, 2, 3, 4];
/// Re-laid with the purchase (BuyNextOpts::relaid): around each chosen purchase (the buildings within RELAID_RADIUS
/// tiles of what it adds or upgrades) the town is searched again, the launch kept, and so is the base over the same
/// buildings: the same seeds and trial moves for each (a fair comparison), on every core.
pub const RELAID_SEEDS: [u32; 4] = [101, 102, 103, 104];
pub const RELAID_ITERS: u64 = 600;
pub const RELAID_RADIUS: i64 = 6;
/// The candidates re-laid: the best RELAID_TOP ranked rows, and every new building or land plot whose gain on today's
/// layout is above -RELAID_MARGIN of the base's value (one that pays only once the town moves around it), RELAID_MAX
/// in all.
pub const RELAID_TOP: usize = 8;
pub const RELAID_MARGIN: f64 = 0.03;
pub const RELAID_MAX: usize = 24;
/// The re-laid search's size: RELAID_*, or the fast run's (FAST_RELAID_*).
#[derive(Clone, Copy)]
struct Relaid {
    top: usize,
    max: usize,
    seeds: usize,
    iters: u64,
}
const RELAID_FULL: Relaid = Relaid { top: RELAID_TOP, max: RELAID_MAX, seeds: RELAID_SEEDS.len(), iters: RELAID_ITERS };
const RELAID_FAST: Relaid = Relaid { top: FAST_RELAID_TOP, max: FAST_RELAID_MAX, seeds: FAST_RELAID_SEEDS, iters: FAST_RELAID_ITERS };
pub const TILE_BUNDLE: i64 = 3;
pub const CLIMB_ROUNDS: usize = 6;

/// How closely a candidate is simulated: how many spots are tried, on how many harvests, how many are re-tuned.
#[derive(Clone, Copy, Debug)]
pub struct Fid {
    /// The check's harvests (what every gain is measured with).
    check_runs: usize,
    /// A spot's screen, and how many of the best spots go on to the score's own runs, and then to the launch re-tune.
    screen_runs: usize,
    keep: usize,
    tune_top: usize,
    /// Spots screened at most (more: every n-th of them, evenly over the town).
    spots: usize,
    /// The launch is re-tuned, pockets are checked and plots are filled.
    tune: bool,
    /// The score's own runs are the check's (no second set of harvests).
    one_set: bool,
    /// The fidelity's number across the task wire (Batch::fid; 0: the job's own).
    id: u8,
    /// Land fill: buildings at most, and the harvests each step's choices are scored on (None: the score's own).
    fill_max: usize,
    fill_spots: usize,
    fill_runs: Option<usize>,
    /// Rounds of a base state's launch climb at most.
    climb: usize,
}
/// Every spot, every run: bxp buy-next and tools/buy_next.py.
pub const FULL: Fid = Fid {
    check_runs: CHECK_RUNS,
    screen_runs: SCREEN_RUNS,
    keep: SCREEN_KEEP,
    tune_top: TOP_TUNE,
    spots: usize::MAX,
    tune: true,
    one_set: false,
    id: 0,
    fill_max: FILL_MAX,
    fill_spots: usize::MAX,
    fill_runs: None,
    climb: CLIMB_ROUNDS,
};
/// BuyNextOpts::fast, the first pass over every purchase: a rough gain each, seconds in all.
pub const QUICK: Fid = Fid {
    check_runs: 32,
    screen_runs: 2,
    keep: 1,
    tune_top: 1,
    spots: 16,
    tune: false,
    one_set: true,
    id: 1,
    fill_max: 1,
    fill_spots: 1,
    fill_runs: None,
    climb: 1,
};
/// BuyNextOpts::fast, the order's steps after the first: the rough pass on the check's full harvests (on 16 one town's
/// step read +6872/h on 4 Dec).
pub const STEP: Fid = Fid { check_runs: CHECK_RUNS, id: 2, ..QUICK };
/// BuyNextOpts::fast, the second pass over the best of the first.
pub const DEEP: Fid =
    Fid { check_runs: CHECK_RUNS, screen_runs: SCREEN_RUNS, keep: 4, tune_top: 1, spots: 32, tune: true, one_set: false, id: 0, fill_max: 4, fill_spots: 10, fill_runs: Some(6), climb: 2 };
/// BuyNextOpts::fast: the rows the second pass takes (the best of the first by rank, then new buildings and land near
/// break-even), and its re-laid-with-the-purchase search.
pub const FAST_TOP: usize = 10;
pub const FAST_MAX: usize = 12;
pub const FAST_RELAID_TOP: usize = 3;
pub const FAST_RELAID_MAX: usize = 4;
pub const FAST_RELAID_SEEDS: usize = 1;
pub const FAST_RELAID_ITERS: u64 = 180;

/// Every n-th of the items, so that at most `max` are left (all of them when there are fewer).
fn thin<T>(v: Vec<T>, max: usize) -> Vec<T> {
    if v.len() <= max {
        return v;
    }
    let n = v.len();
    let mut take: Vec<bool> = vec![false; n];
    for k in 0..max {
        take[k * n / max] = true;
    }
    v.into_iter().zip(take).filter(|x| x.1).map(|x| x.0).collect()
}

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
#[derive(Clone, Debug, Serialize, Deserialize)]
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

/// Option<Option<T>> across the task wire (serde writes None and Some(None) both as null): [] / [null] / [v].
mod dopt {
    use serde::{Deserialize, Deserializer, Serialize, Serializer};
    pub fn serialize<T: Serialize, S: Serializer>(v: &Option<Option<T>>, s: S) -> Result<S::Ok, S::Error> {
        let l: Vec<&Option<T>> = v.iter().collect();
        l.serialize(s)
    }
    pub fn deserialize<'de, T: Deserialize<'de>, D: Deserializer<'de>>(d: D) -> Result<Option<Option<T>>, D::Error> {
        let l: Vec<Option<T>> = Vec::deserialize(d)?;
        Ok(l.into_iter().next())
    }
}

/// Option<Value> across the task wire (serde reads a null Value back as None): [] / [v].
mod vopt {
    use serde::{Deserialize, Deserializer, Serialize, Serializer};
    use serde_json::Value;
    pub fn serialize<S: Serializer>(v: &Option<Value>, s: S) -> Result<S::Ok, S::Error> {
        let l: Vec<&Value> = v.iter().collect();
        l.serialize(s)
    }
    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Option<Value>, D::Error> {
        let l: Vec<Value> = Vec::deserialize(d)?;
        Ok(l.into_iter().next())
    }
}

/// One candidate purchase (buy_next's row dict). A field that is None is absent from the JSON; Option<Option<_>>
/// fields are present-and-null when Some(None).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct BuyRow {
    pub key: String,
    pub kind: String,
    pub ty: Option<String>,
    pub name: String,
    pub label: Option<String>,
    pub id: Option<i64>,
    pub level: Option<i64>,
    pub at: Option<(i64, i64)>,
    #[serde(with = "dopt")]
    pub chunk: Option<Option<(i64, i64)>>,
    pub cost: ResourceMap,
    pub cost_ge: Option<f64>,
    pub unlock: Option<bool>,
    #[serde(with = "vopt")]
    pub build_points: Option<Value>,
    #[serde(with = "dopt")]
    pub staff: Option<Option<String>>,
    pub staff_loss_h: Option<f64>,
    pub staff_table: Option<Vec<(String, f64)>>,
    pub place: Option<[i64; 3]>,
    pub moves: Option<Vec<Move>>,
    #[serde(with = "dopt")]
    pub dismantled: Option<Option<(i64, String)>>,
    pub spots: Option<usize>,
    #[serde(with = "dopt")]
    pub bounces: Option<Option<f64>>,
    pub value: Option<f64>,
    pub gain_h: Option<f64>,
    pub screen_gain_h: Option<f64>,
    pub rates_delta: Option<IndexMap<String, f64>>,
    #[serde(with = "dopt")]
    pub payback_h: Option<Option<f64>>,
    pub launch: Option<Launch>,
    #[serde(with = "dopt")]
    pub trapped: Option<Option<i64>>,
    pub afford_now: Option<bool>,
    #[serde(with = "dopt")]
    pub afford_harvests: Option<Option<i64>>,
    #[serde(with = "dopt")]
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
    /// An upgrade row of several buildings of one type and level (tools/buy_next.py upgrade_groups): their ids (the
    /// one scored first), how many, and where each stands (the click hints).
    pub ids: Option<Vec<i64>>,
    pub count: Option<usize>,
    /// An "upgrade all" row (key "upgrade-all:<type>:<level>", score_upgrade_all) the stock does not pay for whole: how
    /// many of its `count` upgrades the stock pays for now ("28 of 42 now"; 0: none).
    pub afford_count: Option<usize>,
    /// "Buy N" of one resource tile kind (key "stack:<type>", score_stack): N's choices, each a town of its own scored
    /// by the check (cost, gain, payback, affordability for that N); the row's own cost and gain are its default N's
    /// (`count` of them; `places`: every spot in order, the first N are bought; `afford_count`: how many the stock
    /// pays for).
    pub series: Option<Vec<StackStep>>,
    /// Re-laid with the purchase: the gain on today's layout (gain_h is then the gain after the re-layout with it),
    /// and the buildings that re-layout moves (the new one not counted).
    pub gain_now_h: Option<f64>,
    pub relaid_moves: Option<usize>,
    /// Re-laid with the purchase: what moving those buildings brings WITHOUT the purchase (the base's best re-layout
    /// over the same buildings, against today's town). Never part of gain_h (audit 4 Dec, msg 138: "Build Farm +220 an
    /// hour" was mostly the re-layout); shown beside it.
    pub relayout_alone_h: Option<f64>,
    pub ats: Option<Vec<[i64; 2]>>,
    /// Values by need (economy.plan_values): the full plan's hours after this purchase, its cost paid from the stock,
    /// and the hours it saves (None when either is infinite). Absent when the save has nothing left to plan.
    pub plan_h: Option<f64>,
    #[serde(with = "dopt")]
    pub plan_saved_h: Option<Option<f64>>,
    /// A replacement (kind "replace"): the tiles it dismantles, what the game refunds for them, their type and level
    /// (1-based), and where the new tiles go ("its cells", "its best spot", "the cells of #a, #b").
    pub dismantles: Option<Vec<i64>>,
    /// A swap (a replacement grouped by a harvester's reach): the harvester's id; its group is the tiles of that
    /// type and level in its reach.
    pub reach: Option<i64>,
    pub refund: Option<ResourceMap>,
    pub from_type: Option<String>,
    pub from_level: Option<i64>,
    pub where_: Option<String>,
    /// A replacement (the fast run): what upgrading the same tiles one level would bring instead.
    pub upgrade_gain_h: Option<f64>,
    /// The fast run's first pass only (QUICK): a rough gain, ranked after the rows checked closely.
    pub rough: Option<bool>,
    /// A plot bought and filled (key "landfill:cx,cy"): what is built on it, in order, the types it was filled from,
    /// and the bare plot's gain.
    pub fill: Option<Vec<FillItem>>,
    pub fill_types: Option<Vec<String>>,
    #[serde(with = "dopt")]
    pub bare_gain_h: Option<Option<f64>>,
}

/// One choice of a "Buy N" row: N, its cost (N builds), its gain an hour by the check (the town with the first N of the
/// row's spots built, at the town's launch), payback, and whether the stock pays for it now (else in how many harvests).
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct StackStep {
    pub n: usize,
    pub cost: ResourceMap,
    pub gain_h: f64,
    pub payback_h: Option<f64>,
    #[serde(default)]
    pub afford_now: bool,
    #[serde(default)]
    pub afford_harvests: Option<i64>,
}

/// One building of a land fill: type, name, where (x, y, rotation), what it adds (the first: the plot with it alone,
/// by the check; the others: by the score's own runs) and its cost (the first's with the land).
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct FillItem {
    pub ty: String,
    pub name: String,
    pub at: [i64; 3],
    pub gain_h: f64,
    pub cost: ResourceMap,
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
        if let Some(v) = &self.ids {
            put("ids", json!(v));
        }
        if let Some(v) = self.count {
            put("count", json!(v));
        }
        if let Some(v) = self.afford_count {
            put("afford_count", json!(v));
        }
        if let Some(v) = &self.series {
            put("series", serde_json::to_value(v).unwrap_or(Value::Null));
        }
        if let Some(v) = &self.ats {
            put("ats", json!(v));
        }
        if let Some(v) = self.gain_now_h {
            put("gain_now_h", json!(v));
        }
        if let Some(v) = self.relaid_moves {
            put("relaid_moves", json!(v));
        }
        if let Some(v) = self.relayout_alone_h {
            put("relayout_alone_h", json!(v));
        }
        if let Some(v) = self.plan_h {
            put("plan_h", json!(v));
        }
        if let Some(v) = self.plan_saved_h {
            put("plan_saved_h", opt_f(v));
        }
        if let Some(v) = &self.dismantles {
            put("dismantles", json!(v));
        }
        if let Some(v) = self.reach {
            put("reach", json!(v));
        }
        if let Some(v) = &self.refund {
            put("refund", resmap_json(v));
        }
        if let Some(v) = &self.from_type {
            put("from_type", json!(v));
        }
        if let Some(v) = self.from_level {
            put("from_level", json!(v));
        }
        if let Some(v) = &self.where_ {
            put("where", json!(v));
        }
        if let Some(v) = &self.fill {
            put(
                "fill",
                Value::Array(
                    v.iter()
                        .map(|f| json!({"type": f.ty, "name": f.name, "at": f.at, "gain_h": f.gain_h, "cost": resmap_json(&f.cost)}))
                        .collect(),
                ),
            );
        }
        if self.rough == Some(true) {
            put("rough", json!(true));
        }
        if let Some(v) = self.upgrade_gain_h {
            put("upgrade_gain_h", json!(v));
        }
        if let Some(v) = &self.fill_types {
            put("fill_types", json!(v));
        }
        if let Some(v) = self.bare_gain_h {
            put("bare_gain_h", opt_f(v));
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
    /// A replacement step: the tiles it takes down on the town after the steps before it (its own, re-scored row's).
    pub dismantles: Option<Vec<i64>>,
    /// A land step: its fill re-scored on the town after the steps before it (the plot's price rises with each plot bought).
    pub fill: Option<Vec<FillItem>>,
    /// The row as the order re-scored it on the town after the steps before it: what this step buys (its targets, spots,
    /// moves, take-downs and fill), so a buyer never takes them from the ranked row.
    pub row: Option<BuyRow>,
    pub also: Vec<Also>,
    /// the step in the game, in order: its moves ordered and replay-checked on the town before it (order::step_order:
    /// what it removes gone, the land it buys owned), parking a blocker when two want each other's cells
    pub order: Option<Value>,
}

impl BuyStep {
    pub fn to_json(&self) -> Value {
        json!({
            "step": self.step, "key": self.key, "label": self.label, "cost": resmap_json(&self.cost), "gain_h": self.gain_h,
            "payback_h": opt_f(self.payback_h), "wait_h": self.wait_h, "harvests": self.harvests, "at_h": self.at_h, "why": self.why,
            "stock_after": resmap_json(&self.stock_after), "value_after": self.value_after, "place": self.place, "places": self.places,
            "moves": self.moves.as_ref().map(|m| moves_json(m)), "staff": self.staff, "chunk": self.chunk.map(|c| json!([c.0, c.1])),
            "dismantles": self.dismantles,
            "row": self.row.as_ref().map(|r| r.to_json()),
            "fill": self.fill.as_ref().map(|v| v.iter().map(|f| json!({"type": f.ty, "name": f.name, "at": f.at, "gain_h": f.gain_h, "cost": resmap_json(&f.cost)})).collect::<Vec<_>>()),
            "order": self.order,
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
            let aim = l.get("aim").and_then(|a| a.as_array()).filter(|a| a.len() == 2).ok_or("relayout: aim (two numbers)")?;
            let launch = Launch {
                x: l.get("x").and_then(|x| x.as_f64()).unwrap_or(0.0),
                aim: [aim[0].as_f64().unwrap_or(0.0), aim[1].as_f64().unwrap_or(0.0)],
                order: Some(l.get("order").and_then(|o| o.as_array()).map(|a| a.iter().filter_map(|x| x.as_str().map(String::from)).collect()).unwrap_or_default()),
                staff: None,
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

/// A copy of the save with purchases made, and the scoring context on it (made on first use: buynext.ts ctxOf). A
/// context belongs to one thread: towns (Arc<Town>) cross between tasks, each task makes its own Vs from them.
pub struct Vs {
    pub town: Arc<Town>,
    ctx: OnceCell<ScoreCtx>,
}

impl Vs {
    pub fn new(town: Town) -> Rc<Vs> {
        Vs::of(Arc::new(town))
    }
    pub fn of(town: Arc<Town>) -> Rc<Vs> {
        Rc::new(Vs { town, ctx: OnceCell::new() })
    }
}

/// What a scored town's relations (score::Rel) are read for once its task is done: the harvest (before / after
/// views, bounces per building), the tiles each harvester reaches with their regrowth and draw (harvesters) and the
/// dead resource tiles (the re-layout's check).
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct RelSum {
    pub dead: f64,
    pub reach: IndexMap<i64, Vec<i64>>,
    /// per tile of the economy: (layout index, regrowth per hour, draw per hour)
    pub per_tile: Vec<(usize, f64, f64)>,
    pub harvest: Option<HarvestSum>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct HarvestSum {
    pub collected: IndexMap<String, f64>,
    pub gold: f64,
    pub bp: f64,
    pub bounces: Vec<f64>,
}

impl RelSum {
    fn of(r: &Rel) -> Arc<RelSum> {
        Arc::new(RelSum {
            dead: dead_count(r),
            reach: r.reach.clone(),
            per_tile: r.economy.per_tile.iter().flatten().map(|p| (p.i, p.regrow_h, p.draw_h)).collect(),
            harvest: r.harvest.as_ref().map(|h| HarvestSum { collected: h.collected.clone(), gold: h.gold, bp: h.bp, bounces: h.bounces.clone() }),
        })
    }
}

/// Before / after of one candidate, for the app's detail view and the order: plain data, so it leaves its task.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct BuyResult {
    #[serde(with = "wire::town")]
    pub town: Arc<Town>,
    pub launch: Launch,
    pub value: f64,
    pub rates: IndexMap<String, f64>,
    pub trapped: Option<i64>,
    /// The independent check (64 harvests, seed 7) of the same town and launch: what gains are measured with.
    pub check: Option<f64>,
    pub check_rates: Option<IndexMap<String, f64>>,
    /// The check's relations, summed up.
    pub sum: Option<Arc<RelSum>>,
}

/// A candidate's result inside its task: BuyResult with the town's context.
#[derive(Clone)]
struct Res {
    vs: Rc<Vs>,
    launch: Launch,
    value: f64,
    rates: IndexMap<String, f64>,
    trapped: Option<i64>,
    check: Option<f64>,
    check_rates: Option<IndexMap<String, f64>>,
    sum: Option<Arc<RelSum>>,
}

impl Res {
    fn of(vs: Rc<Vs>, launch: Launch, value: f64, rates: IndexMap<String, f64>) -> Res {
        Res { vs, launch, value, rates, trapped: None, check: None, check_rates: None, sum: None }
    }
    fn done(self) -> BuyResult {
        BuyResult {
            town: self.vs.town.clone(),
            launch: self.launch,
            value: self.value,
            rates: self.rates,
            trapped: self.trapped,
            check: self.check,
            check_rates: self.check_rates,
            sum: self.sum,
        }
    }
}

impl BuyResult {
    fn res(&self) -> Res {
        Res {
            vs: Vs::of(self.town.clone()),
            launch: self.launch.clone(),
            value: self.value,
            rates: self.rates.clone(),
            trapped: self.trapped,
            check: self.check,
            check_rates: self.check_rates.clone(),
            sum: self.sum.clone(),
        }
    }
}

/// A town as it stands (buy_next.base_state): its launch climbed by the check, value, rates, pockets. Plain data.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct State {
    #[serde(with = "wire::town")]
    town: Arc<Town>,
    launch: Launch,
    value: f64,
    rates: IndexMap<String, f64>,
    trapped: i64,
    check: f64,
    check_rates: IndexMap<String, f64>,
    sum: Arc<RelSum>,
}

impl State {
    fn result(&self) -> BuyResult {
        BuyResult {
            town: self.town.clone(),
            launch: self.launch.clone(),
            value: self.value,
            rates: self.rates.clone(),
            trapped: Some(self.trapped),
            check: Some(self.check),
            check_rates: Some(self.check_rates.clone()),
            sum: Some(self.sum.clone()),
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
    /// A fixed frame time in seconds for every simulated harvest (FieldOpts.frame_dt: no jitter, no missed vsyncs;
    /// the website's frameDt from its measured refresh rate, harvest::fixed_frame_dt). None: fps and the shares.
    pub frame_dt: Option<f64>,
    /// Upgrades of one building type and level are one row (tools/buy_next.py upgrade_groups; false: --no-group).
    pub group: bool,
    /// Score the chosen candidates again after a short re-layout with the purchase in it (RELAID_*; false:
    /// --no-relayout-with, as tools/buy_next.py scores them: on today's layout only).
    pub relaid: bool,
    /// Also score each house's next ability tier (its resident's level; not bought: BuyNextOut::levels; false:
    /// --no-levels, as tools/buy_next.py).
    pub levels: bool,
    /// Resource values: "plan" (by need: the full plan's bottleneck, economy.plan_values) or "next" (the shopping
    /// list's, before 3 Dec). tools/buy_next.py --values.
    pub values: String,
    /// Score replacements: dismantle a resource tile, build another (false: --no-replace).
    pub replace: bool,
    /// Score "Buy N" of each resource tile kind owned (score_stack; false: --no-stacks).
    pub stacks: bool,
    /// The trap veto of before 3 Dec (--trap-veto): a candidate or re-layout may trap a worker in no more of the 12
    /// pocket harvests than the base. Off by default (the maintainer's rule: rank purely by the check score; the score's trap
    /// rule, trap_bounces, takes a wedged worker's lift out of it); the trapped harvests are still reported per row.
    pub trap_veto: bool,
    /// The score's trap rule (EconOpts trap_bounces, layout.TRAP_BOUNCES): a simulated harvest whose worker passes this
    /// many bounces is left out when it lifts the score, in the screen and the check alike. 0: off.
    pub trap_bounces: f64,
    /// The tile rule's penalty per dead tile and share (EconOpts dead_penalty; None: the economy's default, 400): a
    /// search-steering weight, not an hourly cost (--dead-penalty 0 ranks by what a purchase makes alone).
    pub dead_penalty: Option<f64>,
    /// Score swaps (a harvester's reach group to another tile type of its resource; false: --no-swap).
    pub swaps: bool,
    /// Two passes (the site): every purchase roughly first (QUICK), then the best of them closely (DEEP, with a short
    /// re-layout each); no re-layout of the whole town first. false: every purchase closely (FULL), minutes of CPU.
    pub fast: bool,
    /// The town's layout and launch as the page has them, when they are not the save's (a layout accepted, or sent to
    /// the game: the save keeps its old launch): [id, x, y, rotation] each. The resource values stay the save's.
    pub layout: Option<Vec<[i64; 4]>>,
    pub launch: Option<Launch>,
    /// Harvests a game day for the Market's sustained price, measured from the player's recent saves
    /// (economy::recent_harvests_per_day; None: the save's lifetime NumHarvests / CurDay), and where it comes from.
    pub harvests_per_day: Option<f64>,
    pub harvests_per_day_source: Option<String>,
}

/// layout.TRAP_BOUNCES: Buy next's default trap rule.
pub const TRAP_BOUNCES: f64 = 1500.0;
/// No trap limit (the veto off): more than any count of the 12 pocket harvests, small enough for a JSON number.
pub const NO_TRAP_LIMIT: i64 = 1_000_000;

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
            frame_dt: None,
            group: true,
            // off here (the reference scoring, as tools/buy_next.py --python); bxp and the site turn it on
            relaid: false,
            levels: false,
            values: "plan".into(),
            replace: true,
            stacks: true,
            trap_veto: false,
            trap_bounces: TRAP_BOUNCES,
            dead_penalty: None,
            swaps: true,
            fast: false,
            layout: None,
            launch: None,
            harvests_per_day: None,
            harvests_per_day_source: None,
        }
    }
}

/// The fixed context (tools/buy_next.py G): plain data, shared by every task on every thread.
#[derive(Clone)]
pub struct Fixed {
    gd: Arc<GameData>,
    vw: Arc<(Values, ValuesWhy)>,
    hph: f64,
    aim: AimMode,
    goal: Goal,
    run_gold_h: f64,
    /// The save's run statistics, for the gold houses pay during runs (runs::run_house_gold; held fixed as the values).
    run_stats: crate::runs::RunStats,
    /// BuyNextOpts::harvests_per_day_source (the Market's harvests a day, said on the page).
    hpd_source: Option<String>,
    /// Harvests (of 12) that trap a worker on the base: a candidate may trap no more (set once the base is chosen).
    pocket0: i64,
    /// The base's own trapped harvests (whatever the veto): a row's why names its traps only when it has more.
    trapped0: i64,
    /// The pocket check's harvests: POCKET_RUNS, or 1 when every score is the one exact run (helper aim, fixed frame time).
    pocket_n: usize,
    opts: CtxOpts,
    group: bool,
    levels: bool,
    replace: bool,
    stacks: bool,
    values_basis: String,
    trap_veto: bool,
    swaps: bool,
    /// BuyNextOpts::fast.
    fast: bool,
    /// How closely a candidate is simulated, and whether it is the fast two-pass run (BuyNextOpts::fast).
    fid: Fid,
}

impl Fixed {
    /// The values derived from the save (held fixed: one scale for every candidate) and the options.
    pub fn new(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts) -> Fixed {
        let mut ctx_opts = CtxOpts {
            aim: Some(opts.aim),
            harvests_per_hour: Some(opts.harvests_per_hour),
            goal: Some(opts.goal),
            // (the fast run's gains are income: the build-first penalty, 500 a site hit too little, steers the layout
            // search and is no income, as the tile rule's)
            site_min_bp: Some(if opts.fast { 0.0 } else { opts.goal.site_min_bp() }),
            staff: Some(BTreeMap::new()),
            fps: opts.fps,
            frame_jitter: opts.frame_jitter,
            frame_double: opts.frame_double,
            frame_triple: opts.frame_triple,
            frame_dt: opts.frame_dt,
            ..Default::default()
        };
        ctx_opts.rules.value_basis = Some(opts.values.clone());
        // a surplus unit is worth what it brings stockpiled and sold in one big order whenever the price is back
        // (economy::market_cycle; 5 Dec, director: "stone is worth far more than 3.8-8.1"), not the next unit's price
        // (one order of 10,000 stone drops it from 40 to 1) nor day-by-day sales at the depressed price
        ctx_opts.rules.market_basis = Some("cycle".into());
        ctx_opts.rules.trap_bounces = Some(opts.trap_bounces);
        ctx_opts.rules.harvests_per_day = opts.harvests_per_day;
        if opts.dead_penalty.is_some() {
            ctx_opts.rules.dead_penalty = opts.dead_penalty;
        }
        let ctx0 = make_ctx(gd.clone(), Arc::new(town.clone()), &ctx_opts);
        let vw = values(&ctx0);
        let run_gold_h = match opts.gold_per_run {
            Some(g) => g * opts.harvests_per_hour,
            None => vw.1.run_gold_h,
        };
        Fixed {
            gd,
            vw,
            hph: opts.harvests_per_hour,
            aim: opts.aim,
            goal: opts.goal,
            run_gold_h,
            run_stats: crate::runs::run_stats(town),
            hpd_source: opts.harvests_per_day.and(opts.harvests_per_day_source.clone()),
            pocket0: 0,
            trapped0: 0,
            pocket_n: if crate::score::one_run_default(&ctx_opts) { 1 } else { POCKET_RUNS },
            opts: ctx_opts,
            group: opts.group,
            levels: opts.levels,
            replace: opts.replace,
            stacks: opts.stacks,
            values_basis: opts.values.clone(),
            trap_veto: opts.trap_veto,
            swaps: opts.swaps,
            fast: opts.fast,
            fid: if opts.fast { DEEP } else { FULL },
        }
    }
}

impl Fixed {
    /// What `town`'s houses pay during runs (the Laboratory's gold a completed level, the Sheriff's Office's a N kills,
    /// the Mausoleum's a death: runs::run_house_gold), in gold equivalents an hour of play at the save's value of gold.
    /// The harvest never sees it, so it is added to every check value: a level row or a house's purchase gains it.
    pub fn run_value(&self, town: &Town) -> f64 {
        let g = crate::runs::run_house_gold_h(&self.gd, town, &self.run_stats);
        if g == 0.0 {
            0.0
        } else {
            g * self.vw.0.get("kGold").copied().unwrap_or(0.0)
        }
    }
}

/// One task's view of the fixed context, and the progress lines it ticked (sent on when the task is done).
struct G<'f> {
    f: &'f Fixed,
    ticks: RefCell<Vec<String>>,
}

impl<'f> std::ops::Deref for G<'f> {
    type Target = Fixed;
    fn deref(&self) -> &Fixed {
        self.f
    }
}

impl<'f> G<'f> {
    fn new(f: &'f Fixed) -> G<'f> {
        G { f, ticks: RefCell::new(Vec::new()) }
    }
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
        launcher_aim: None,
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
        cur_task_secs: None,
        worker_char: staff.map(Value::from).unwrap_or(Value::Null),
        resources_spent: None,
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
                    name: None,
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
    let ctx = vs.ctx.get_or_init(|| {
        let c = make_ctx(g.gd.clone(), vs.town.clone(), &g.opts);
        // the check's harvests without a wedged worker's lift (keep::assess's pick score)
        c.check_trap.set(true);
        c
    });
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
    Launch { x: launch.x, aim: launch.aim, order: Some(o), staff: launch.staff.clone() }
}

struct Ev {
    v: f64,
    rates: IndexMap<String, f64>,
    rel: Rc<Rel>,
}

fn evaluate(g: &G, vs: &Vs, launch: &Launch) -> Ev {
    let ctx = ctx_of(g, vs);
    if g.fid.one_set && ctx.check_runs.get().is_none() && ctx.runs_override.get().is_none() {
        return check(g, vs, launch);
    }
    let r = relations(ctx, &layout_of(&vs.town), &tiles_of(&vs.town), false, VArg::Derived, &fit_launch(&vs.town, launch), false);
    let v = r.metrics.get("value").and_then(|x| x.as_f64()).unwrap_or(r.value) + g.run_value(&vs.town);
    let rates = rates_per_hour(&r.economy, g.hph);
    Ev { v, rates, rel: Rc::new(r) }
}

/// buy_next.check: the independent check's value, rates and relations (64 harvests, seed 7).
fn check(g: &G, vs: &Vs, launch: &Launch) -> Ev {
    with_runs(ctx_of(g, vs), Some(g.fid.check_runs), None, || evaluate(g, vs, launch))
}

struct Tuned {
    launch: Launch,
    v: f64,
    rates: IndexMap<String, f64>,
}

/// f over the items on rayon's threads, results in item order (serially without the parallel feature, or on one
/// thread). Each call builds its own scoring context (a Vs: its caches are not shared between threads), so a result is
/// the one a serial run gives, bit for bit.
fn par_map<T: Send, R: Send>(items: Vec<T>, f: impl Fn(T) -> R + Sync + Send) -> Vec<R> {
    #[cfg(feature = "parallel")]
    {
        use rayon::prelude::*;
        if items.len() > 1 && rayon::current_num_threads() > 1 {
            return items.into_par_iter().with_max_len(1).map(f).collect();
        }
    }
    items.into_iter().map(f).collect()
}

thread_local! {
    /// A Warm task running (k, n): the spot screen takes only its k-th slice of n and the task stops right after it
    /// (its hut directions are all it is for).
    static WARM: Cell<Option<(usize, usize)>> = const { Cell::new(None) };
}

/// The Warm task's slice, if one runs.
fn warm_slice() -> Option<(usize, usize)> {
    WARM.with(|w| w.get())
}

/// Items k, k+n, k+2n, ... of v (a Warm task's slice), else all of them.
fn slice_of<T>(v: Vec<T>) -> Vec<T> {
    match warm_slice() {
        Some((k, n)) => v.into_iter().enumerate().filter(|(i, _)| i % n == k).map(|x| x.1).collect(),
        None => v,
    }
}

/// Slices of a hut-heavy task worked ahead (Task::Warm), and whether this job does that: where each task runs on one
/// thread (the site's Web Workers; BXP_BUY_WARM=1 for a check elsewhere). A thread pool shares the hut directions as
/// it goes, so there it would only add work.
const WARM_N: u32 = 8;
fn warm_on() -> bool {
    #[cfg(target_arch = "wasm32")]
    {
        true
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        std::env::var("BXP_BUY_WARM").map(|v| !v.is_empty() && v != "0").unwrap_or(false)
    }
}

/// A row whose scoring screens spots for a new building (best_placement: a build or a plot with a type, the only path
/// that honours a Warm slice) and works out Gatherer's Hut directions there (a hut it adds, or one the town has without
/// a direction): the long tasks Warm splits. (An upgrade, a bundle or bare land places nothing: a Warm task of it would
/// score it all again for nothing; Codex on #213.)
fn hut_heavy(gd: &GameData, town: &Town, row: &BuyRow) -> bool {
    matches!(row.kind.as_str(), "build" | "land")
        && row.ty.is_some()
        && (row.ty.as_deref() == Some(crate::gatherer::HUT)
            || town.buildings.iter().any(|b| b.ty == crate::gatherer::HUT && crate::gatherer::saved_aim(town, b.id).is_none())
                && gd.bdef(crate::gatherer::HUT).is_some())
}

/// Whether par_map runs on several threads here.
fn par_on() -> bool {
    #[cfg(feature = "parallel")]
    {
        rayon::current_num_threads() > 1
    }
    #[cfg(not(feature = "parallel"))]
    {
        false
    }
}

/// The re-tune grid: the town's fitted launch first, then x +-TUNE_DX tiles and aim +-TUNE_DA degrees around it (aim
/// clamped to the game's 20-160 degrees, x to the bottom row).
fn grid_of(g: &G, vs: &Town, launch0: &Launch) -> Vec<Launch> {
    if g.fid.tune {
        grid(vs, launch0)
    } else {
        vec![fit_launch(vs, launch0)]
    }
}
fn grid(vs: &Town, launch0: &Launch) -> Vec<Launch> {
    let tiles = tiles_of(vs);
    let xr = launch_range(&tiles);
    let launch = fit_launch(vs, launch0);
    let a0 = atan2(launch.aim[1], launch.aim[0]);
    let (lo, hi) = (radians(AIM_MIN_DEG), radians(AIM_MAX_DEG));
    let mut out = vec![launch.clone()];
    for dx in TUNE_DX {
        for da in TUNE_DA {
            if dx == 0.0 && da == 0.0 {
                continue;
            }
            let a = (a0 + radians(da)).max(lo).min(hi);
            let x = (launch.x + dx * TILE).max(xr.0).min(xr.1);
            out.push(Launch { x, aim: [cos(a), sin(a)], order: launch.order.clone(), staff: launch.staff.clone() });
        }
    }
    out
}

/// grid_of without the launches the game would not fire on this town (a red aim preview: rules::FirstBounce), the given
/// launch first when it fires; all of them when none does (nothing better to offer: the harvest job refuses it).
fn firing(g: &G, vs: &Vs, launch0: &Launch) -> Vec<Launch> {
    let pts = grid_of(g, &vs.town, launch0);
    let ctx = ctx_of(g, vs);
    let l = layout_of(&vs.town);
    let tiles = tiles_of(&vs.town);
    let mut fb = crate::rules::FirstBounce::new(ctx, &l, &tiles, None);
    let ok: Vec<Launch> = pts.iter().filter(|p| fb.ok(&g.gd, &l, p)).cloned().collect();
    if ok.is_empty() { pts } else { ok }
}

/// The launches a re-plan would choose among (tune's grid around `launch0`, without the ones the game would not fire),
/// for scores that compare towns after a launch fit (buynext::play in helper aim) rather than on one launch: in helper
/// aim one exact harvest is chaotic, a small change shifts its paths, so the best of the grid is what a re-plan makes of
/// it. Upgrades and levels leave the layout as it is, so one grid serves every candidate.
pub(super) fn fit_grid(f: &Fixed, town: &Arc<Town>, launch0: &Launch) -> Vec<Launch> {
    let g = G::new(f);
    let vs = Vs::of(town.clone());
    let pts = grid(&vs.town, launch0);
    let ctx = ctx_of(&g, &vs);
    let l = layout_of(&vs.town);
    let tiles = tiles_of(&vs.town);
    let mut fb = crate::rules::FirstBounce::new(ctx, &l, &tiles, None);
    let ok: Vec<Launch> = pts.iter().filter(|p| fb.ok(&g.gd, &l, p)).cloned().collect();
    if ok.is_empty() { pts } else { ok }
}

/// The best launch on the grid (ties keep the earlier point, so the given launch unless something beats it), never one the
/// game would not fire (firing). Its points on several threads when there are (par_map).
fn tune(g: &G, vs: &Vs, launch0: &Launch, by_check: bool) -> Tuned {
    if !par_on() {
        let (t, _) = tune_rel(g, vs, launch0, by_check);
        return t;
    }
    let pts = firing(g, vs, launch0);
    let (fx, town) = (g.f, &vs.town);
    let mut evs = par_map(pts.iter().collect(), |l| {
        let g = G::new(fx);
        let v2 = Vs::of(town.clone());
        let e = if by_check { check(&g, &v2, l) } else { evaluate(&g, &v2, l) };
        Some((e.v, e.rates))
    });
    let mut bi = 0;
    for i in 1..evs.len() {
        if evs[i].as_ref().unwrap().0 > evs[bi].as_ref().unwrap().0 {
            bi = i;
        }
    }
    let (v, rates) = evs[bi].take().unwrap();
    Tuned { launch: pts[bi].clone(), v, rates }
}

/// tune, serially, with the best point's relations.
fn tune_rel(g: &G, vs: &Vs, launch0: &Launch, by_check: bool) -> (Tuned, Rc<Rel>) {
    let ev = |l: &Launch| if by_check { check(g, vs, l) } else { evaluate(g, vs, l) };
    let pts = firing(g, vs, launch0);
    let e0 = ev(&pts[0]);
    let mut best = (Tuned { launch: pts[0].clone(), v: e0.v, rates: e0.rates }, e0.rel);
    for ln in &pts[1..] {
        let e = ev(ln);
        if e.v > best.0.v {
            best = (Tuned { launch: ln.clone(), v: e.v, rates: e.rates }, e.rel);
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
    pocket_trapped_info(ctx, l, tiles, launch0, runs).0
}

/// The longest stuck stretch of the pocket check (pocket_trapped): which worker (character type), from when (seconds
/// of harvest clock) and for how long, what it bounced on (building ids; walls apart), and in which of the runs.
#[derive(Clone, Debug, PartialEq)]
pub struct TrapInfo {
    pub ch: String,
    pub t0: f64,
    pub secs: f64,
    pub ids: Vec<i64>,
    pub walls: bool,
    pub run: usize,
    pub runs: usize,
}

impl TrapInfo {
    pub fn to_json(&self) -> Value {
        json!({"ch": self.ch, "t0": self.t0, "secs": self.secs, "ids": self.ids, "walls": self.walls, "run": self.run, "runs": self.runs})
    }
}

/// pocket_trapped and its longest stuck stretch (None when no run traps a worker). In helper aim (one exact run) the
/// count is 0 or 1 and the stretch is the exact harvest's.
pub fn pocket_trapped_info(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch0: &Launch, runs: usize) -> (i64, Option<TrapInfo>) {
    let stage = vec![true; l.len()];
    let mut bmask = vec![0u32; ((l.len() + 31) >> 5).max(1)];
    for i in 0..l.len() {
        bmask[i >> 5] |= 1 << (i & 31);
    }
    let f = Field::new(&ctx.gd, l, tiles, &ctx.town_of(launch0), Some(stage.clone()), &ctx.field_opts_of(launch0));
    let (ce, sm) = town_bonuses(&ctx.gd, l, Some(&stage));
    let launch = full_launch(&ctx.town, launch0);
    let crew = stage_crew(ctx, l, &bmask, &launch);
    let stock = sample_stock(&stock_model(ctx, l, tiles, false), None);
    let p = pack(&f, &crew, Some(&stock), ce, sm);
    let mut trapped = 0;
    let mut worst: Option<TrapInfo> = None;
    let mut sc = RunScratch::default();
    // helper aim at a fixed frame time: the one exact harvest at the planned aim (pocket::pocket_runs), as the score
    let runs = crate::pocket::pocket_runs(ctx, runs, None);
    let spec = if ctx.det() { crate::sim::aim_spec_of(ctx, None) } else { ctx.aim.get().spec() };
    for (k, (lx, [ax, ay])) in aim_launches((launch.x, launch.aim), runs, spec, 11, true).into_iter().enumerate() {
        sc.at_log = Some(Vec::new());
        run_full(&p, lx, ax, ay, k as u64, false, None, &mut sc, None, None);
        let at = sc.at_log.take().unwrap_or_default();
        let sp = pocket_spans(&at, p.nw, POCKET_BOX);
        if sp.iter().any(|v| v.0 > POCKET_SECS) {
            trapped += 1;
        }
        for (w, v) in sp.iter().enumerate() {
            if v.0 > POCKET_SECS && worst.as_ref().is_none_or(|x| v.0 > x.secs) {
                worst = Some(TrapInfo {
                    ch: crew.get(w).map(|c| c.ch.clone()).unwrap_or_default(),
                    t0: v.1,
                    secs: v.0,
                    ids: v.3.iter().filter(|&&s| s >= 0 && (s as usize) < l.len()).map(|&s| l[s as usize].id).collect(),
                    walls: v.3.iter().any(|&s| s < 0),
                    run: k,
                    runs,
                });
            }
        }
    }
    (trapped, worst)
}

/// The town now's longest stuck stretch (its pocket check again, at the launch it was scored at), for the warning.
fn trap_info(g: &G, st: &State) -> Option<TrapInfo> {
    if st.trapped <= 0 || !g.fid.tune {
        return None;
    }
    let vs = Vs::of(st.town.clone());
    let ctx = ctx_of(g, &vs);
    pocket_trapped_info(ctx, &layout_of(&vs.town), &tiles_of(&vs.town), &fit_launch(&vs.town, &st.launch), POCKET_RUNS).1
}

fn pocket(g: &G, vs: &Vs, launch: &Launch) -> i64 {
    if !g.fid.tune {
        return g.trapped0; // the rough pass: no pocket check, nothing said about it
    }
    let ctx = ctx_of(g, vs);
    pocket_trapped(ctx, &layout_of(&vs.town), &tiles_of(&vs.town), &fit_launch(&vs.town, launch), POCKET_RUNS)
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

#[derive(Clone, Debug, Serialize, Deserialize)]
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
    info: PlaceInfo,
    trapped: Option<i64>,
}

/// Another tuned spot of a new building (land: tried in turn until one passes the pocket check), as plain data.
#[derive(Clone, Debug, Serialize, Deserialize)]
struct Alt {
    #[serde(with = "wire::town")]
    town: Arc<Town>,
    launch: Launch,
    value: f64,
    rates: IndexMap<String, f64>,
    info: PlaceInfo,
}

impl Placed {
    fn res(&self) -> Res {
        Res { trapped: self.trapped, ..Res::of(self.vs.clone(), self.launch.clone(), self.value, self.rates.clone()) }
    }
    fn alt(&self) -> Alt {
        Alt { town: self.vs.town.clone(), launch: self.launch.clone(), value: self.value, rates: self.rates.clone(), info: self.info.clone() }
    }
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
    // the spots, their full scores and their tuning on several threads when there are (par_map: the same result)
    let fx = g.f;
    let mut sps: Vec<(usize, Spot)> = spots(g, vs, t, region, dismantle, near).into_iter().enumerate().collect();
    if sps.len() > fx.fid.spots {
        // an even share of the spots it really fits on
        sps.retain(|(_, sp)| place(g, vs, t, bid, sp, staff).is_some());
        sps = thin(sps, fx.fid.spots);
    }
    let sr = fx.fid.screen_runs;
    let warm1 = warm_slice().is_some();
    let sps = slice_of(sps);
    let mut scored: Vec<(f64, usize, Arc<Town>, PlaceInfo)> = par_map(sps, |(k, sp)| {
        let g = G::new(fx);
        let p = place(&g, vs, t, bid, &sp, staff)?;
        let v2 = Vs::new(p.0);
        let v = with_runs(ctx_of(&g, &v2), None, Some((sr, sr)), || evaluate(&g, &v2, launch)).v;
        Some((-v, k, v2.town.clone(), p.1))
    })
    .into_iter()
    .flatten()
    .collect();
    if scored.is_empty() || warm1 {
        return Placement::NoRoom;
    }
    let n = scored.len();
    let cmp = |a: &(f64, usize), b: &(f64, usize)| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1));
    scored.sort_by(|a, b| cmp(&(a.0, a.1), &(b.0, b.1)));
    scored.truncate(fx.fid.keep);
    let mut full: Vec<(f64, usize, Arc<Town>, PlaceInfo)> = par_map(scored, |(_, k, t2, info)| {
        let g = G::new(fx);
        let v = evaluate(&g, &Vs::of(t2.clone()), launch).v;
        (-v, k, t2, info)
    });
    full.sort_by(|a, b| cmp(&(a.0, a.1), &(b.0, b.1)));
    full.truncate(fx.fid.tune_top);
    let mut tuned: Vec<(f64, usize, Tuned, Arc<Town>, PlaceInfo)> = par_map(full, |(_, k, t2, info)| {
        let g = G::new(fx);
        let tn = tune(&g, &Vs::of(t2.clone()), launch, false);
        (-tn.v, k, tn, t2, info)
    });
    tuned.sort_by(|a, b| cmp(&(a.0, a.1), &(b.0, b.1)));
    let mk = |x: &(f64, usize, Tuned, Arc<Town>, PlaceInfo), tr: Option<i64>| Placed {
        vs: Vs::of(x.3.clone()),
        launch: x.2.launch.clone(),
        value: x.2.v,
        rates: x.2.rates.clone(),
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
        let p = mk(x, None);
        let tr = pocket(g, &p.vs, &p.launch);
        if tr <= g.pocket0 {
            return Placement::Found(Box::new(Placed { trapped: Some(tr), ..p }), Vec::new(), n);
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

/// One seed of buy_next.search_relayout: the layout search (this engine's own) from the town as it stands.
/// `movable`: only these buildings move and the launch stays (Re-laid with the purchase); None: all, the launch tuned.
fn relayout_seed(g: &G, town: &Arc<Town>, launch: &Launch, seed: u32, iters: u64, movable: Option<&[i64]>) -> (Vec<[i64; 4]>, Launch) {
    let vs = Vs::of(town.clone());
    let ctx = ctx_of(g, &vs);
    let l = layout_of(&vs.town);
    let tiles = tiles_of(&vs.town);
    let ln = fit_launch(&vs.town, launch);
    if movable.map(|m| m.len() < 2).unwrap_or(false) {
        // nothing to move around (a purchase alone in its corner): the town as it is
        return (l.iter().map(|b| [b.id, b.x, b.y, b.rot.rem_euclid(4)]).collect(), ln);
    }
    let r = anneal(
        &g.gd,
        &l,
        &tiles,
        &l,
        &mut |x| make_scorer(ctx, &tiles, &l, x),
        AnnealOpts {
            seed,
            iters: Some(iters),
            tune: if movable.is_some() { None } else { Some(Tune { launch: ln.clone(), xr: launch_range(&tiles), mv: launch_move, staff: None }) },
            movable: movable.map(|m| m.to_vec()),
            screen: screen_of(ctx, None),
            launch_rule: Some(crate::rules::launch_rule(ctx, &l, &tiles, Some(ln.clone()))), // fixed: the launch when not tuned (movable)
            ..Default::default()
        },
        &mut |_| {},
    );
    let rl = r.launch.clone().unwrap_or(ln);
    (r.layout.iter().map(|b| [b.id, b.x, b.y, b.rot.rem_euclid(4)]).collect(), rl)
}

/// The buildings of `old` that stand elsewhere in `new` (buildings only in `new`, a purchase, are not moves).
fn moves_between(old: &Town, new: &Town) -> Vec<Move> {
    let at: FxHashMap<i64, &TownBuilding> = old.buildings.iter().map(|b| (b.id, b)).collect();
    let mut moves = Vec::new();
    for b in &new.buildings {
        if let Some(o) = at.get(&b.id) {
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
    }
    moves
}

fn dead_count(rel: &Rel) -> f64 {
    rel.metrics.get("dead_tiles").and_then(|x| x.as_f64()).unwrap_or(0.0)
}

fn rates4_delta(a: &IndexMap<String, f64>, b: &IndexMap<String, f64>) -> IndexMap<String, f64> {
    RES4.iter().map(|r| (r.to_string(), a.get(*r).copied().unwrap_or(0.0) - b.get(*r).copied().unwrap_or(0.0))).collect()
}

/// buy_next.choose_relayout: of the valid re-layouts (fewer harvests trapping a worker than now, or none; no more dead
/// tiles than now; better than the town as it stands) one that traps no worker if any, then the best by the check;
/// else the town as it stands. `states`: each seed's town, its base state.
/// Without the trap veto (`veto` false, the default) a re-layout's trapped harvests do not rule it out or rank it: the
/// check (with the score's trap rule) decides.
fn choose_relayout(now: &State, found: &RelayoutFound, states: Vec<State>, veto: bool, pocket_n: usize) -> (State, RelayoutInfo) {
    let dead0 = now.sum.dead;
    let mut best: Option<(usize, State)> = None;
    let mut tried = Vec::new();
    for (fi, ((seed, _, _), st2)) in found.seeds.iter().zip(states).enumerate() {
        let dead = st2.sum.dead;
        let why = if veto && st2.trapped != 0 && st2.trapped >= now.trapped {
            Some(format!("it traps a worker in a pocket in {} ({} now)", of_harvests(st2.trapped, pocket_n, false), now.trapped))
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
                    let (t2, tb) = if veto { ((st2.trapped > 0) as i32, (b.trapped > 0) as i32) } else { (0, 0) };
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
    let moves = moves_between(&now.town, &st2.town);
    info.seed = Some(found.seeds[fi].0);
    info.gain_h = st2.check - now.check;
    info.value = Some(st2.check);
    info.trapped = Some(st2.trapped);
    info.dead = Some(st2.sum.dead);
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

fn bounces_of(sum: &RelSum, bid: i64, l: &[Bld]) -> Option<f64> {
    let hv = sum.harvest.as_ref()?;
    let i = l.iter().position(|b| b.id == bid)?;
    Some(hv.bounces[i])
}

/// buy_next.row_common: gain, deltas and payback by the independent check. A candidate whose launch was pocket-checked
/// (res.trapped set) takes the town's launch instead only if that launch traps a worker in no more than `limit` harvests.
fn row_common(g: &G, mut row: BuyRow, st: &State, res: &mut Res, limit: Option<i64>) -> BuyRow {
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
                    if tr.is_some() {
                        res.trapped = tr;
                    }
                }
            }
        }
        res.check = Some(c.v);
        res.check_rates = Some(c.rates);
        res.sum = Some(RelSum::of(&c.rel));
    }
    let chk = res.check.unwrap();
    row.value = Some(chk);
    let gain = chk - st.check;
    row.gain_h = Some(gain);
    row.screen_gain_h = Some(res.value - st.value);
    row.rates_delta = Some(rates4_delta(res.check_rates.as_ref().unwrap(), &st.check_rates));
    let cg = cost_ge(g, &row.cost);
    row.cost_ge = Some(cg);
    // a replacement's refund can make the net cost negative: it pays back at once
    row.payback_h = Some(if gain > 0.0 { Some(cg.max(0.0) / gain) } else { None });
    row.launch = Some(res.launch.clone());
    row.trapped = Some(res.trapped);
    if let Some(p) = plan_of(g) {
        // buy_next.plan_cols
        let t0 = plan_h_of(g, p, &st.check_rates, None);
        // an upgrade of an owned building is part of the plan: its cost is in the demand already (paying it takes as
        // much from the stock as from what is still needed), so only the income it brings counts
        let in_plan = row.kind == "upgrade" || (row.kind == "bundle" && row.places.as_ref().map(|p| p.is_empty()).unwrap_or(true));
        let t1 = plan_h_of(g, p, res.check_rates.as_ref().unwrap(), if in_plan { None } else { Some(&row.cost) });
        row.plan_h = Some(t1).filter(|x| x.is_finite());
        row.plan_saved_h = Some(if t0.is_finite() && t1.is_finite() { Some(t0 - t1) } else { None });
    }
    row
}

/// The full plan the values were weighed on (buy_next G["plan"]): None with values "next" or nothing left to plan.
fn plan_of<'a>(g: &'a G) -> Option<&'a PlanInfo> {
    g.vw.1.plan.as_ref().filter(|p| p.used)
}

/// buy_next.plan_h_of: hours until the full plan at these rates (plus run gold), a cost paid from the stock first, gold
/// buying at the save's Market what the plan is short of (economy::plan_hours_buy, as the values were weighed).
fn plan_h_of(g: &G, p: &PlanInfo, rates: &IndexMap<String, f64>, cost: Option<&ResourceMap>) -> f64 {
    plan_hours_buy(&p.demand, &p.stock, &income(g, rates), cost, &p.buy).0
}

fn tick(g: &G, what: &str) {
    g.ticks.borrow_mut().push(what.to_string());
}

/// A scored candidate inside its task.
type Scored = (BuyRow, Option<Res>);
/// ... and once its task is done.
type ScoredD = (BuyRow, Option<BuyResult>);

fn done(x: Scored) -> ScoredD {
    (x.0, x.1.map(Res::done))
}

fn bname(gd: &GameData, t: &str) -> String {
    gd.bdef(t).and_then(|d| d.name.clone()).unwrap_or_else(|| "undefined".into())
}

/// buy_next.plural: "Boulders", "Dense Wheats", "Bakeries".
fn plural(name: &str) -> String {
    let c: Vec<char> = name.chars().collect();
    if name.ends_with('s') {
        name.to_string()
    } else if name.ends_with('y') && c.len() >= 2 && !"aeiou".contains(c[c.len() - 2]) {
        format!("{}ies", c[..c.len() - 1].iter().collect::<String>())
    } else {
        format!("{}s", name)
    }
}

fn upgradable(gd: &GameData, sb: &TownBuilding) -> bool {
    sb.state == "kNormal" && can_upgrade(gd.bdef(&sb.ty), sb.upgrade_lvl) == Some(true)
}

/// buy_next.upgrade_groups: the upgrades to score, one list of ids per building type and level (the same purchase
/// whichever of them is upgraded: the re-layout moves them anyway), ids ascending, in order of the first id; with
/// grouping off (--no-group) one list per building.
/// A group's members in the order its one scored member is taken from: first the tiles a harvester draws from (in
/// a harvester's reach on the base's check, State.sum.reach, harvesters only), then the one the town's harvest bounces on most, then
/// the lowest id; no simulation. (Granite Slabs, 3 Dec: 22 slabs round the Theater and one out of every reach, none
/// bounced: by bounces and id alone the group was scored on the dead one, +0.0/h.)
fn order_group(g: &G, st: &State, vs: &Town, ids: &mut [i64]) {
    let l = layout_of(vs);
    // the reach of harvesters only (State.sum.reach also holds regrow and aura sources)
    let harv: FxHashSet<i64> = vs.buildings.iter().filter(|b| g.gd.roles(&b.ty).harvest.is_some()).map(|b| b.id).collect();
    let drawn: FxHashSet<i64> = st.sum.reach.iter().filter(|(h, _)| harv.contains(h)).flat_map(|(_, v)| v.iter().copied()).collect();
    let bo: FxHashMap<i64, f64> = ids.iter().map(|&i| (i, bounces_of(&st.sum, i, &l).unwrap_or(0.0))).collect();
    ids.sort_by(|a, b| {
        drawn
            .contains(b)
            .cmp(&drawn.contains(a))
            .then(bo[b].partial_cmp(&bo[a]).unwrap_or(std::cmp::Ordering::Equal))
            .then(a.cmp(b))
    });
}

/// A replacement by t, a tile of another resource than the group's: the group's tiles a harvester of t's resource draws
/// from go first (order_group's order kept among them). Dense Wheat -> Granite Slab is scored on a Dense Wheat in a
/// Stone Mine's reach (the Boulder it replaced was there), not one among the Farms, where a Granite Slab earns nothing
/// (5 Dec, director: once the plan has its wheat, the swap back to stone must rank).
fn first_in_reach_of(g: &G, st: &State, ids: &mut [i64], t: &str) {
    let Some(res) = g.gd.roles(t).resource.clone() else { return };
    let ty_of: FxHashMap<i64, &str> = st.town.buildings.iter().map(|b| (b.id, b.ty.as_str())).collect();
    if ids.first().and_then(|i| ty_of.get(i)).and_then(|x| g.gd.bdef(x)).is_some_and(|d| d.roles.resource.as_deref() == Some(res.as_str())) {
        return;
    }
    let drawn: FxHashSet<i64> = st
        .sum
        .reach
        .iter()
        .filter(|(h, _)| ty_of.get(h).and_then(|ht| g.gd.bdef(ht)).and_then(|d| d.roles.harvest.as_ref()).is_some_and(|(hr, _)| *hr == res))
        .flat_map(|(_, v)| v.iter().copied())
        .collect();
    // a stable sort: in t's harvesters' reach first
    ids.sort_by_key(|i| !drawn.contains(i));
}

fn upgrade_groups(g: &G, vs: &Town) -> Vec<Vec<i64>> {
    let mut bs: Vec<&TownBuilding> = vs.buildings.iter().collect();
    bs.sort_by_key(|b| b.id);
    let mut out: IndexMap<String, Vec<i64>> = IndexMap::new();
    for sb in bs {
        if upgradable(&g.gd, sb) {
            let k = if g.group { format!("{}\u{0}{}", sb.ty, sb.upgrade_lvl) } else { sb.id.to_string() };
            out.entry(k).or_default().push(sb.id);
        }
    }
    out.into_values().collect()
}

/// buy_next.score_upgrade: the next level of a building, or of one of the buildings `ids` (one type and level), scored
/// ONCE, on the first by order_group (a harvester's tile, then the most bounced, then the lowest id): one row "Upgrade N
/// <type>s level a -> b (each)" whose cost, gain and payback are one upgrade's, with every member's position.
/// The groups an "upgrade all" row is scored for: every upgradable building of one type and level, two or more of them
/// (whatever --no-group says: that splits the single upgrades only), ids ascending, in order of the first id.
fn upgrade_all_groups(g: &G, vs: &Town) -> Vec<Vec<i64>> {
    let mut bs: Vec<&TownBuilding> = vs.buildings.iter().collect();
    bs.sort_by_key(|b| b.id);
    let mut out: IndexMap<(String, i64), Vec<i64>> = IndexMap::new();
    for sb in bs {
        if upgradable(&g.gd, sb) {
            out.entry((sb.ty.clone(), sb.upgrade_lvl)).or_default().push(sb.id);
        }
    }
    out.into_values().filter(|v| v.len() > 1).collect()
}

/// Every building of one type and level upgraded one level together, as one purchase (5 Dec: "x42 Level 1
/// Granite Slab to Lvl2"): "Upgrade all 42 Granite Slabs level 1 -> 2". Its cost is the sum of their upgrades at the
/// game's prices, its gain the town with all of them upgraded scored once by the check (not 42 times one upgrade's),
/// its payback that cost over that gain. A group of one is its single upgrade's row: None.
fn score_upgrade_all(g: &G, st: &State, ids: &[i64]) -> Option<Scored> {
    if ids.len() < 2 {
        return None;
    }
    let gd = &*g.gd;
    let (mut row, res) = score_upgrade_these(g, st, ids)?;
    let t = row.ty.clone()?;
    let lvl = row.level? - 2;
    let n = ids.len();
    let at: FxHashMap<i64, [i64; 2]> = st.town.buildings.iter().map(|b| (b.id, [b.x, b.y])).collect();
    // the order a partial buy takes them in (the stock pays for some): the single upgrade's (order_group: the tiles a
    // harvester draws from, then the most bounced, then the lowest id), never a dead tile before a productive one
    let mut ids = ids.to_vec();
    order_group(g, st, &st.town, &mut ids);
    row.key = format!("upgrade-all:{}:{}", t, lvl + 2);
    row.label = Some(format!("Upgrade all {} {} level {} -> {}", n, plural(&bname(gd, &t)), lvl + 1, lvl + 2));
    row.id = ids.first().copied();
    row.at = ids.first().and_then(|i| at.get(i)).map(|a| (a[0], a[1]));
    row.ids = Some(ids.clone());
    row.count = Some(n);
    row.ats = Some(ids.iter().filter_map(|i| at.get(i).copied()).collect());
    row.why = None;
    Some((row, res))
}

/// The ids of an "upgrade all" row on st: every upgradable building of its type still at its level (None: fewer than two).
fn upgrade_all_ids(g: &G, st: &State, row: &BuyRow) -> Option<Vec<i64>> {
    let (t, lvl) = (row.ty.as_deref()?, row.level? - 2);
    let mut ids: Vec<i64> = st.town.buildings.iter().filter(|b| b.ty == t && b.upgrade_lvl == lvl && upgradable(&g.gd, b)).map(|b| b.id).collect();
    ids.sort();
    (ids.len() > 1).then_some(ids)
}

/// How many of an "upgrade all" row's upgrades the stock pays for (they all cost the same: one type and level).
fn afford_count(row: &BuyRow, stock: &IndexMap<String, f64>) -> Option<usize> {
    let n = row.count.filter(|&n| n > 0)?;
    let mut k = n;
    for (r, a) in &row.cost {
        let each = a / n as f64;
        if each > 0.0 {
            let s = (stock.get(r).copied().unwrap_or(0.0) + 1e-9).floor();
            k = k.min(((s + 1e-6) / each).floor().max(0.0) as usize);
        }
    }
    Some(k)
}

/// The N a "Buy N" row is scored at (each a town checked): every N up to 10, then 12, 15, 20, 25, 30, 40, 50, 60, 80,
/// 100, ... (x10), and the most that fit.
fn stack_ns(max: usize) -> Vec<usize> {
    let mut v: Vec<usize> = (1..=max.min(10)).collect();
    let mut k = 1;
    'outer: loop {
        for m in [12, 15, 20, 25, 30, 40, 50, 60, 80] {
            let n = m * k;
            if n >= max {
                break 'outer;
            }
            v.push(n);
        }
        k *= 10;
    }
    if max > 0 && v.last() != Some(&max) {
        v.push(max);
    }
    v
}

/// A "Buy N" town's check on the launch a re-plan would fire, as every other row's (best_placement's tune, then
/// row_common): the grid around the town's launch tuned by the screen, then the better of that launch and the town's own
/// by the check.
fn stack_check(g: &G, v: &Vs, launch: &Launch) -> (Ev, Launch) {
    let tn = tune(g, v, launch, false);
    let c = check(g, v, &tn.launch);
    let sl = fit_launch(&v.town, launch);
    if tn.launch.x != sl.x || tn.launch.aim[0] != sl.aim[0] || tn.launch.aim[1] != sl.aim[1] {
        let c2 = check(g, v, &sl);
        if c2.v > c.v {
            return (c2, sl);
        }
    }
    (c, tn.launch)
}

/// "Buy N" of one resource tile kind (5 Dec: "buy X number of Granite / Stone / Wheat / Dense Wheat / Forest /
/// Grand Tree (available space is the max number)"): every free spot on owned land (no building moved) screened alone
/// on today's town, best first, taken while they do not overlap: that order is where the N go. Each N of stack_ns is a
/// town of its own scored by the check on the launch a re-plan would fire (stack_check); the row stands for the N that
/// gains the most (the smallest N of a plateau).
fn score_stack(g: &G, st: &State, t: &str) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = st.town.as_ref();
    if !is_resource_tile(gd, t) || gd.bdef(t).is_none() {
        return None;
    }
    let bid = next_id(vs);
    let free: Vec<Spot> = spots(g, vs, t, None, false, None).into_iter().filter(|s| s.3.is_empty() && s.4.is_none()).collect();
    if free.is_empty() {
        return None;
    }
    let sr = g.fid.screen_runs;
    let mut scr: Vec<(f64, usize)> = free
        .iter()
        .enumerate()
        .map(|(i, s)| {
            let mut v = vs.clone();
            add_building(gd, &mut v, t, bid, s.0, s.1, s.2, None);
            let v = Vs::new(v);
            (with_runs(ctx_of(g, &v), None, Some((sr, sr)), || evaluate(g, &v, &st.launch)).v, i)
        })
        .collect();
    scr.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1)));
    let mut used: FxHashSet<i64> = FxHashSet::default();
    let mut picks: Vec<[i64; 4]> = Vec::new();
    for (_, i) in scr {
        let s = &free[i];
        let cells: Vec<i64> = gd.footprint(t, s.2).cells.iter().map(|(a, b)| tkey(s.0 + a, s.1 + b)).collect();
        if cells.iter().any(|c| used.contains(c)) {
            continue;
        }
        used.extend(cells);
        picks.push([bid + picks.len() as i64, s.0, s.1, s.2]);
    }
    let one = build_cost(gd, t);
    let mut best: Option<(usize, Option<f64>, f64, Rc<Vs>, Ev, Launch)> = None;
    let mut steps: Vec<StackStep> = Vec::new();
    for n in stack_ns(picks.len()) {
        let mut v = vs.clone();
        for p in &picks[..n] {
            add_building(gd, &mut v, t, p[0], p[1], p[2], p[3], None);
        }
        let v = Vs::new(v);
        // the trap veto (--trap-veto, off by default) as a build's placement has it: an N that traps a worker in more of
        // the pocket check's harvests than the base is not offered
        if g.trap_veto && pocket(g, &v, &st.launch) > g.pocket0 {
            continue;
        }
        // re-aimed as every other row's town is (best_placement, then row_common): the launch tuned on the grid around
        // the town's, then the better of it and the town's own launch by the check. New tiles change the harvest's paths;
        // before 5 Dec only this row was scored on the old launch alone (on his save: 4 Granite Slabs +1,920/h there,
        // +2,160/h re-aimed)
        let (c, ln) = stack_check(g, &v, &st.launch);
        let gain = c.v - st.check;
        let mut cost = ResourceMap::new();
        for _ in 0..n {
            add_cost(&mut cost, &one);
        }
        let cg = cost_ge(g, &cost);
        let pb = if gain > 0.0 { Some(cg.max(0.0) / gain) } else { None };
        // the N that gains the most (director, 5 Dec: "the count that scores best", not the most that fit; by payback it
        // was 1 Granite Slab at +960/h beside 8 at +3,782/h on his save): a bigger N only when it gains over 1 % more
        // (the smallest N of a plateau: the tiles past it are never reached by the harvest), else the smallest loss
        let better = match &best {
            None => true,
            Some((_, _, bg, _, _, _)) => gain > *bg + 0.01 * bg.abs(),
        };
        steps.push(StackStep { n, cost, gain_h: gain, payback_h: pb, afford_now: false, afford_harvests: None });
        if better {
            best = Some((n, pb, gain, v, c, ln));
        }
    }
    let (n, _, _, v, c, ln) = best?;
    let name = bname(gd, t);
    let mut cost = ResourceMap::new();
    for _ in 0..n {
        add_cost(&mut cost, &one);
    }
    let row = BuyRow {
        key: format!("stack:{}", t),
        kind: "stack".into(),
        ty: Some(t.to_string()),
        name: gd.name_of(t),
        label: Some(format!("Buy {} {} (up to {} fit)", n, if n == 1 { name.clone() } else { plural(&name) }, picks.len())),
        cost,
        count: Some(n),
        places: Some(picks.clone()),
        unlock: Some(false),
        build_points: Some(json!(0)),
        series: Some(steps),
        ..Default::default()
    };
    let e = evaluate(g, &v, &ln);
    let mut res = Res::of(v, ln, e.v, e.rates);
    res.check = Some(c.v);
    res.check_rates = Some(c.rates);
    res.sum = Some(RelSum::of(&c.rel));
    tick(g, row.label.as_deref().unwrap_or(""));
    let row = row_common(g, row, st, &mut res, None);
    Some((row, Some(res)))
}

fn score_upgrade(g: &G, st: &State, ids: &[i64]) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = &st.town;
    let by_id: FxHashMap<i64, &TownBuilding> = vs.buildings.iter().map(|b| (b.id, b)).collect();
    let mut ids: Vec<i64> = ids.iter().copied().filter(|i| by_id.contains_key(i)).collect();
    let sb0 = by_id[ids.first()?];
    let (t, lvl) = (sb0.ty.clone(), sb0.upgrade_lvl);
    if !upgradable(gd, sb0) {
        return None;
    }
    ids.retain(|i| {
        let b = by_id[i];
        b.ty == t && b.upgrade_lvl == lvl && upgradable(gd, b)
    });
    if ids.len() > 1 {
        order_group(g, st, vs, &mut ids);
    }
    let bid = ids[0];
    let sb = by_id[&bid];
    let d = gd.bdef(&t).unwrap();
    let cost = next_cost(Some(d), lvl);
    let name = d.name.clone().unwrap_or_else(|| t.clone());
    let mut row = BuyRow {
        key: format!("upgrade:{}", bid),
        kind: "upgrade".into(),
        ty: Some(t.clone()),
        name,
        id: Some(bid),
        level: Some(lvl + 2),
        at: Some((sb.x, sb.y)),
        cost,
        unlock: Some(false),
        label: Some(format!("Upgrade {} #{} at ({},{}) to level {}", bname(gd, &t), bid, sb.x, sb.y, lvl + 2)),
        ..Default::default()
    };
    if ids.len() > 1 {
        row.key = format!("upgrades:{}:{}", t, lvl + 2);
        row.label = Some(format!("Upgrade {} {} level {} -> {} (each)", ids.len(), plural(&bname(gd, &t)), lvl + 1, lvl + 2));
        row.ats = Some(ids.iter().map(|i| [by_id[i].x, by_id[i].y]).collect());
        row.count = Some(ids.len());
        row.ids = Some(ids.clone());
    }
    if unvalued(gd, &t) {
        // what it does is not in the economy model: listed with its card, not scored
        tick(g, &format!("{} #{}", bname(gd, &t), bid));
        row.unvalued = Some(true);
        row.text = Some(card_text(gd, &t, lvl + 1));
        return Some((row, None));
    }
    let mut v2t = vs.as_ref().clone();
    {
        let b = v2t.buildings.iter_mut().find(|b| b.id == bid).unwrap();
        b.upgrade_lvl = lvl + 1;
        b.resources_spent = None; // its spend record is stale: a refund counts its build and upgrades
    }
    let v2 = Vs::new(v2t);
    let mut res = if evaluate(g, &v2, &st.launch).v == st.value {
        // the next level changes nothing the model scores: no re-tune, no check
        Res {
            check: Some(st.check),
            check_rates: Some(st.check_rates.clone()),
            sum: Some(st.sum.clone()),
            ..Res::of(v2, st.launch.clone(), st.value, st.rates.clone())
        }
    } else {
        let tn = tune(g, &v2, &st.launch, false);
        Res::of(v2, tn.launch, tn.v, tn.rates)
    };
    row.build_points = Some(match &d.upgrade_pts {
        None => Value::Null,
        Some(NumOrList::Num(x)) => json!(x),
        // GetUpgradeTgt is constant from level 10 (the table's last entry)
        Some(l @ NumOrList::List(_)) => l.at(lvl).map(|x| json!(x)).unwrap_or(Value::Null),
    });
    tick(g, row.label.as_deref().unwrap_or(""));
    let row = row_common(g, row, st, &mut res, None);
    Some((row, Some(res)))
}

/// A house's next ability tier, as if its resident had the level (economy.HOUSE_TIER_LVLS: shown 4, 7, 9): not bought
/// (the resident's experience) but worth knowing: an Iron Fortress at +4 instead of +3 build points per hit to every
/// site in range (its worth is the build points the sites in range still need, at the goal's value of a build
/// point: the simulated harvest caps them), a Villa's faster regrowth, ... The resident's level and the house's own
/// UpgradeLvl (its tier - 1) both rise. Scored on today's layout as an upgrade is.
fn score_level(g: &G, st: &State, house: i64) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = &st.town;
    let sb = vs.buildings.iter().find(|b| b.id == house)?;
    let d = gd.bdef(&sb.ty)?;
    let ch = d.houses_char.clone().filter(|c| !c.is_empty())?;
    let c = vs.chars.iter().find(|c| c.ty == ch && crate::town::truthy(&c.unlocked))?;
    let lv = c.lvl?;
    let tier = tier_of(Some(lv));
    if tier as usize >= HOUSE_TIER_LVLS.len() || sb.state != "kNormal" {
        return None;
    }
    let next = HOUSE_TIER_LVLS[tier as usize];
    let bonus = |t: i64| if t == 0 { "off".to_string() } else { at(&d.bonus_amt, t - 1).map(js_num).unwrap_or_else(|| "?".into()) };
    let who = c.name.clone().unwrap_or_else(|| ch.trim_start_matches('k').to_string());
    let mut row = BuyRow {
        key: format!("level:{}:{}:{}", sb.ty, sb.id, tier + 1),
        kind: "level".into(),
        ty: Some(sb.ty.clone()),
        name: d.name.clone().unwrap_or_else(|| sb.ty.clone()),
        id: Some(sb.id),
        level: Some(tier + 1),
        at: Some((sb.x, sb.y)),
        unlock: Some(false),
        label: Some(format!(
            "{} #{} ability {} -> {}: {} to level {} (now {})",
            bname(gd, &sb.ty),
            sb.id,
            bonus(tier),
            bonus(tier + 1),
            who,
            js_num(next + 1.0),
            js_num(lv + 1.0)
        )),
        text: Some(card_text(gd, &sb.ty, tier + 1)),
        ..Default::default()
    };
    let mut v2t = vs.as_ref().clone();
    for c2 in v2t.chars.iter_mut().filter(|c2| c2.ty == ch) {
        c2.lvl = Some(next);
    }
    // and the house's own level, which its effects read (GetStatBonusAmt: the Fortress's points per hit, ...):
    // UpgradeLvl = the resident's tier - 1 (BaseGridMgr.OnHousingBuilt; notes/economy-model.md)
    if let Some(hb) = v2t.buildings.iter_mut().find(|b| b.id == house) {
        hb.upgrade_lvl = hb.upgrade_lvl.max(tier);
    }
    let v2 = Vs::new(v2t);
    // always its own check: a house's harvest effects (the Fortress's points per hit, the Haunted House's speed) show
    // in the simulated harvest, not in the model's value, so an unchanged value is no unchanged town
    let tn = tune(g, &v2, &st.launch, false);
    let mut res = Res::of(v2, tn.launch, tn.v, tn.rates);
    tick(g, row.label.as_deref().unwrap_or(""));
    row = row_common(g, row, st, &mut res, None);
    row.payback_h = Some(None);
    Some((row, Some(res)))
}

fn next_id(vs: &Town) -> i64 {
    vs.buildings.iter().map(|b| b.id).fold(NEW_ID - 1, i64::max) + 1
}

/// A scored build and, when its pocket check was left to the caller, the other tuned spots after its best.
type ScoredBuild = (BuyRow, Option<Res>, Vec<Placed>, Option<PlaceInfo>);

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
    let kind = build_kind(g, &st.town, t);
    if kind != Some(Kind::Econ) && kind != Some(Kind::House) {
        return None;
    }
    let vs: Town = match chunk {
        Some(c) => {
            let mut v = st.town.as_ref().clone();
            buy_chunk(&mut v, c);
            v
        }
        None => st.town.as_ref().clone(),
    };
    let name = d.name.clone().unwrap_or_else(|| t.to_string());
    let (mut staff, mut loss, mut tab) = (None, 0.0, Vec::new());
    if is_mine_like(t) || is_idle_harvester(gd, t) {
        let w = pick_worker(g, &Vs::of(st.town.clone()), t, &st.launch);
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
        *cost.entry("kGold".into()).or_insert(0.0) += chunk_price(&st.town);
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
    let mut br = p.res();
    let mut row = row_common(g, row, st, &mut br, Some(g.pocket0));
    row.bounces = Some(bounces_of(br.sum.as_ref().unwrap(), nid, &layout_of(&p.vs.town)));
    let info = p.info.clone();
    Some((row, Some(br), if check_pocket { Vec::new() } else { alts }, Some(info)))
}

fn score_land_bare(g: &G, st: &State, chunk: (i64, i64), check_pocket: bool) -> Scored {
    let mut v2t = st.town.as_ref().clone();
    buy_chunk(&mut v2t, chunk);
    let v2 = Vs::new(v2t);
    let tn = tune(g, &v2, &st.launch, false);
    let trapped = if check_pocket { Some(pocket(g, &v2, &tn.launch)) } else { None };
    let mut res = Res { trapped, ..Res::of(v2, tn.launch, tn.v, tn.rates) };
    let mut cost = ResourceMap::new();
    cost.insert("kGold".into(), chunk_price(&st.town));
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
    if check_pocket && res.trapped.unwrap_or(0) > g.pocket0 {
        row.skip = Some("the bigger harvest area traps a worker in a pocket".into());
        return (row, None);
    }
    let row = row_common(g, row, st, &mut res, Some(g.pocket0));
    (row, Some(res))
}

/// One option of a chunk of land (bare, or a bundle type built on it), scored but not pocket-checked yet, with the
/// other tuned spots of its building.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct LandOpt {
    row: BuyRow,
    res: BuyResult,
    alts: Vec<Alt>,
}

/// buy_next.land_build: t on that land, unchecked for pockets (None if it does not fit).
fn land_build(g: &G, st: &State, chunk: (i64, i64), t: &str) -> Option<LandOpt> {
    let cells: FxHashSet<i64> = chunk_cells(chunk).into_iter().collect();
    match score_build(g, st, t, Some(&cells), false, Some(chunk), false) {
        Some((row, Some(res), alts, _)) => Some(LandOpt { row, res: res.done(), alts: alts.iter().map(Placed::alt).collect() }),
        _ => None,
    }
}

/// buy_next.land_pick: of a chunk's options (bare first, then each bundle type that fits) in order of gain, the first
/// whose harvests trap no more workers than the town now (each type's tuned spots in turn); else the bare row, skipped.
fn land_pick(g: &G, st: &State, chunk: (i64, i64), opts: &[LandOpt]) -> Scored {
    let mut ord: Vec<usize> = (0..opts.len()).collect();
    ord.sort_by(|&a, &b| {
        let d = opts[b].row.gain_h.unwrap() - opts[a].row.gain_h.unwrap();
        if d != 0.0 && !d.is_nan() {
            d.partial_cmp(&0.0).unwrap()
        } else {
            a.cmp(&b)
        }
    });
    for i in ord {
        let o = &opts[i];
        let mut tries: Vec<(Res, Option<&PlaceInfo>)> = vec![(o.res.res(), None)];
        for a in &o.alts {
            tries.push((Res::of(Vs::of(a.town.clone()), a.launch.clone(), a.value, a.rates.clone()), Some(&a.info)));
        }
        for (k, (rr, info)) in tries.iter_mut().enumerate() {
            let tr = pocket(g, &rr.vs, &rr.launch);
            if tr <= g.pocket0 {
                rr.trapped = Some(tr);
                let mut row = row_common(g, o.row.clone(), st, rr, Some(g.pocket0));
                if k > 0 {
                    let info = info.unwrap();
                    let (nid, nx, ny, nrot) = info.new;
                    row.place = Some([nx, ny, nrot]);
                    row.moves = Some(info.moves.clone());
                    row.bounces = Some(bounces_of(rr.sum.as_ref().unwrap(), nid, &layout_of(&rr.vs.town)));
                    row.label = Some(format!("Buy land ({},{}) + {} at ({},{})", chunk.0, chunk.1, bname(&g.gd, row.ty.as_deref().unwrap()), nx, ny));
                }
                return (row, Some(rr.clone()));
            }
        }
    }
    let mut row = opts[0].row.clone();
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

// ---------------------------------------------------------------- replacements (dismantle a resource tile, build another)

fn is_resource_tile(gd: &GameData, t: &str) -> bool {
    gd.bdef(t).map(|d| d.flags.iter().any(|f| f == "IsResource")).unwrap_or(false)
}

/// buy_next.resource_tile_types: owned resource-tile blueprints of a valued resource (Econ), by type name.
fn resource_tile_types(g: &G, vs: &Town) -> Vec<String> {
    owned_blueprints(vs)
        .into_iter()
        .filter(|t| g.gd.bdef(t).is_some() && is_resource_tile(&g.gd, t) && build_kind(g, vs, t) == Some(Kind::Econ))
        .collect()
}

/// buy_next.replace_groups: the resource tiles a replacement may dismantle, one list of ids per type and level
/// (kNormal), ids ascending, in order of the first id.
fn replace_groups(g: &G, vs: &Town) -> Vec<Vec<i64>> {
    let mut bs: Vec<&TownBuilding> = vs.buildings.iter().collect();
    bs.sort_by_key(|b| b.id);
    let mut out: IndexMap<(String, i64), Vec<i64>> = IndexMap::new();
    for sb in bs {
        if sb.state == "kNormal" && is_resource_tile(&g.gd, &sb.ty) {
            out.entry((sb.ty.clone(), sb.upgrade_lvl)).or_default().push(sb.id);
        }
    }
    out.into_values().collect()
}

/// buy_next.refund_of: what dismantling a building gives back: everything spent on it (BuildingInst.GetRefundAmt
/// returns ResourcesSpent; Cost::Refund adds each amount unscaled).
/// A building without the record (one built earlier in the order) gives back its build and upgrades.
fn refund_of(gd: &GameData, sb: &TownBuilding) -> ResourceMap {
    let spent = match &sb.resources_spent {
        Some(s) => s.clone(),
        None => levels_cost(gd, &sb.ty, sb.upgrade_lvl),
    };
    spent.into_iter().filter(|(r, a)| *a != 0.0 && RES4.contains(&r.as_str())).collect()
}

/// buy_next.fill_cells: vs with as many new t as fit inside `cells` ((y, x, rotation) order, first fit), each at
/// upgrade_lvl lvl: (town, [[id, x, y, rotation]]).
fn fill_cells(gd: &GameData, vs: &Town, t: &str, cells: &[(i64, i64)], bid: i64, lvl: i64) -> (Town, Vec<[i64; 4]>) {
    let mut v2 = vs.clone();
    let mut free: FxHashSet<(i64, i64)> = cells.iter().copied().collect();
    let mut ys: Vec<i64> = cells.iter().map(|c| c.1).collect();
    ys.sort();
    ys.dedup();
    let mut xs: Vec<i64> = cells.iter().map(|c| c.0).collect();
    xs.sort();
    xs.dedup();
    let rots = gd.def(t).distinct.clone();
    let mut placed: Vec<[i64; 4]> = Vec::new();
    for &y in &ys {
        for &x in &xs {
            for &rot in &rots {
                let fp: Vec<(i64, i64)> = gd.footprint(t, rot).cells.iter().map(|(a, b)| (x + a, y + b)).collect();
                if fp.iter().all(|c| free.contains(c)) {
                    let k = add_building(gd, &mut v2, t, bid + placed.len() as i64, x, y, rot, None);
                    v2.buildings[k].upgrade_lvl = lvl;
                    for c in &fp {
                        free.remove(c);
                    }
                    placed.push([v2.buildings[k].id, x, y, rot]);
                    break;
                }
            }
        }
    }
    (v2, placed)
}

/// buy_next.levels_cost: t's build cost plus its upgrades up to upgrade_lvl lvl.
fn levels_cost(gd: &GameData, t: &str, lvl: i64) -> ResourceMap {
    let mut c = build_cost(gd, t);
    for lv in 0..lvl {
        add_cost(&mut c, &next_cost(gd.bdef(t), lv));
    }
    c
}

fn max_lvl(gd: &GameData, t: &str, cap: i64) -> i64 {
    let mut lv = 0;
    while lv < cap && can_upgrade(gd.bdef(t), lv) == Some(true) {
        lv += 1;
    }
    lv
}

/// buy_next.windows_of: every spot of a new t (x, y, rotation, ids) whose cells are owned and each free or a kNormal
/// tile of type xt at upgrade_lvl xl (the group's own tiles), with at least one such tile (ids: those tiles,
/// ascending), in (y, x, rotation) order.
fn windows_of(gd: &GameData, vs: &Town, t: &str, xt: &str, xl: i64) -> Vec<(i64, i64, i64, Vec<i64>)> {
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
    let rots = gd.def(t).distinct.clone();
    let mut out = Vec::new();
    for y in y0..=y1 {
        for x in x0..=x1 {
            for &rot in &rots {
                let fp: Vec<i64> = gd.footprint(t, rot).cells.iter().map(|(a, b)| tkey(x + a, y + b)).collect();
                if fp.iter().any(|c| !tiles.contains(c)) {
                    continue;
                }
                let mut gone: Vec<i64> = Vec::new();
                let mut ok = true;
                for c in &fp {
                    if let Some(&bi) = occ.get(c) {
                        let sb = &vs.buildings[bi];
                        if sb.ty != xt || sb.state != "kNormal" || sb.upgrade_lvl != xl {
                            ok = false;
                            break;
                        }
                        if !gone.contains(&sb.id) {
                            gone.push(sb.id);
                        }
                    }
                }
                if ok && !gone.is_empty() {
                    gone.sort();
                    out.push((x, y, rot, gone));
                }
            }
        }
    }
    out
}

/// buy_next.score_replace: dismantle one resource tile of the group `ids` (one type and level; the one the town's
/// harvest bounces on most) and build t instead (None: nothing): as many t as fit on its cells, new (like false) or at
/// the dismantled tile's level (like true, capped at t's max); when one t fits there, also its best spot anywhere,
/// the better kept; when none fits, the best spot of t whose cells are free or tiles of this type (all dismantled).
/// Cost: the new tiles' build and upgrades minus the refund of everything spent on what it dismantles.
fn score_replace(g: &G, st: &State, ids: &[i64], t: Option<&str>, like: bool, reach: Option<i64>) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = st.town.as_ref();
    let by_id: FxHashMap<i64, &TownBuilding> = vs.buildings.iter().map(|b| (b.id, b)).collect();
    let mut ids: Vec<i64> = ids.iter().copied().filter(|i| by_id.contains_key(i)).collect();
    if ids.is_empty() {
        return None;
    }
    if ids.len() > 1 {
        order_group(g, st, vs, &mut ids);
        if let Some(t) = t {
            first_in_reach_of(g, st, &mut ids, t);
        }
    }
    let x = by_id[&ids[0]].clone();
    let (xt, xl) = (x.ty.clone(), x.upgrade_lvl);
    let lvl = match t {
        Some(t) if like => xl.min(max_lvl(gd, t, xl)),
        _ => 0,
    };
    if t.is_some() && like && lvl == 0 {
        return None; // the same as the new-tile row
    }
    let mut bare = vs.clone();
    bare.buildings.retain(|b| b.id != x.id);
    let bid = next_id(vs);
    let mut refund = refund_of(gd, &x);
    let mut cost = ResourceMap::new();
    let mut moves: Vec<Move> = Vec::new();
    let mut where_ = "its cells".to_string();
    let mut gone: Vec<i64> = vec![x.id];
    let mut window = false;
    let (v2, placed) = match t {
        None => (bare.clone(), Vec::new()),
        Some(t) => {
            let (mut v2, mut placed) = fill_cells(gd, &bare, t, &x.cells, bid, lvl);
            if placed.is_empty() && reach.is_some() {
                return None; // a swap stays on the tile's own cells (in its harvester's reach)
            }
            if placed.is_empty() {
                // t is bigger than the tile: the best spot whose cells are free or tiles of this type, screened as
                // best_placement screens spots
                let mut best: Option<(f64, Town, [i64; 4], Vec<i64>)> = None;
                let sr = g.fid.screen_runs;
                for (wx, wy, wr, gn) in thin(windows_of(gd, vs, t, &xt, xl), g.fid.spots) {
                    let mut v3 = vs.clone();
                    v3.buildings.retain(|b| !gn.contains(&b.id));
                    let k = add_building(gd, &mut v3, t, bid, wx, wy, wr, None);
                    v3.buildings[k].upgrade_lvl = lvl;
                    let v3s = Vs::new(v3);
                    let v = with_runs(ctx_of(g, &v3s), None, Some((sr, sr)), || evaluate(g, &v3s, &st.launch)).v;
                    if best.as_ref().map(|b| v > b.0).unwrap_or(true) {
                        best = Some((v, v3s.town.as_ref().clone(), [bid, wx, wy, wr], gn));
                    }
                }
                let (_, v3, p, gn) = best?;
                v2 = v3;
                placed = vec![p];
                refund = ResourceMap::new();
                for i in &gn {
                    add_cost(&mut refund, &refund_of(gd, by_id[i]));
                }
                where_ = format!("the cells of {}", gn.iter().map(|i| format!("#{}", i)).collect::<Vec<_>>().join(", "));
                gone = gn;
                window = true;
            }
            if placed.len() == 1 && !window && reach.is_none() && g.fid.tune {
                if let Placement::Found(p, _, _) = best_placement(g, &bare, t, bid, None, &st.launch, None, false, false, None) {
                    let nb = p.vs.town.buildings.iter().find(|b| b.id == bid).unwrap().clone();
                    if (nb.x, nb.y) != (placed[0][1], placed[0][2]) {
                        let mut v3 = p.vs.town.as_ref().clone();
                        v3.buildings.iter_mut().find(|b| b.id == bid).unwrap().upgrade_lvl = lvl;
                        let a = evaluate(g, &Vs::new(v2.clone()), &st.launch).v;
                        let b = evaluate(g, &Vs::new(v3.clone()), &st.launch).v;
                        if b > a {
                            v2 = v3;
                            placed = vec![[bid, nb.x, nb.y, nb.rotation]];
                            where_ = "its best spot".into();
                            moves = p.info.moves.clone();
                        }
                    }
                }
            }
            for (r, a) in &levels_cost(gd, t, lvl) {
                *cost.entry(r.clone()).or_insert(0.0) += a * placed.len() as f64;
            }
            (v2, placed)
        }
    };
    for (r, a) in &refund {
        *cost.entry(r.clone()).or_insert(0.0) -= a;
    }
    cost.retain(|_, a| *a != 0.0);
    let v2s = Vs::new(v2);
    let tn = tune(g, &v2s, &st.launch, false);
    let mut res = Res::of(v2s.clone(), tn.launch.clone(), tn.v, tn.rates.clone());
    res.trapped = Some(pocket(g, &v2s, &tn.launch));
    let xn = bname(gd, &xt);
    let tname = t.map(|t| bname(gd, t));
    let n = placed.len();
    let what = match &tname {
        None => "nothing".to_string(),
        Some(tn) => {
            format!("{} {}", n, if n != 1 { plural(tn) } else { tn.clone() })
                + &if lvl > 0 { format!(" at level {}", lvl + 1) } else { String::new() }
        }
    };
    let mut row = BuyRow {
        key: match reach {
            Some(h) => format!("swap:{}:{}:{}:{}:{}", h, xt, xl + 1, t.unwrap_or("none"), lvl + 1),
            None => format!("replace:{}:{}:{}:{}", xt, xl + 1, t.unwrap_or("none"), lvl + 1),
        },
        kind: "replace".into(),
        ty: t.map(String::from),
        name: tname.clone().unwrap_or_else(|| xn.clone()),
        dismantles: Some(gone.clone()),
        reach,
        id: Some(x.id),
        at: Some((x.x, x.y)),
        from_type: Some(xt.clone()),
        from_level: Some(xl + 1),
        level: Some(lvl + 1),
        count: Some(n),
        places: Some(placed),
        where_: Some(where_),
        refund: Some(refund),
        cost,
        unlock: Some(false),
        moves: Some(moves),
        build_points: Some(json!(0)),
        ..Default::default()
    };
    // a swap's group: "in Theater #86's reach"
    let in_reach = reach
        .and_then(|h| vs.buildings.iter().find(|b| b.id == h))
        .map(|hb| format!(" in {} #{}'s reach", gd.bdef(&hb.ty).and_then(|d| d.name.clone()).unwrap_or_else(|| hb.ty.clone()), hb.id))
        .unwrap_or_default();
    if window {
        // the tiles it dismantles are its own, whichever tile the group was scored on
        let g0 = by_id[&gone[0]];
        row.id = Some(g0.id);
        row.at = Some((g0.x, g0.y));
        row.label = Some(if gone.len() > 1 {
            format!("Replace {} {} (level {}) at ({},{}) with {} on their cells", gone.len(), plural(&xn), xl + 1, g0.x, g0.y, what)
        } else {
            format!("Replace {} #{} at ({},{}) with {} on its cell and free cells", xn, g0.id, g0.x, g0.y, what)
        });
    } else if ids.len() > 1 {
        row.ats = Some(ids.iter().map(|i| [by_id[i].x, by_id[i].y]).collect());
        row.label = Some(if t.is_some() && reach.is_some() {
            format!("Swap one of {} {} (level {}){} for {}", ids.len(), plural(&xn), xl + 1, in_reach, what)
        } else if t.is_some() {
            format!("Replace one of {} {} (level {}) with {}", ids.len(), plural(&xn), xl + 1, what)
        } else {
            format!("Dismantle one of {} {} (level {})", ids.len(), plural(&xn), xl + 1)
        });
        row.ids = Some(ids);
    } else {
        row.label = Some(if t.is_some() && reach.is_some() {
            format!("Swap {} #{} at ({},{}){} for {}", xn, x.id, x.x, x.y, in_reach, what)
        } else if t.is_some() {
            format!("Replace {} #{} at ({},{}) with {}", xn, x.id, x.x, x.y, what)
        } else {
            format!("Dismantle {} #{} at ({},{})", xn, x.id, x.x, x.y)
        });
    }
    tick(g, row.label.as_deref().unwrap());
    if res.trapped.unwrap() > g.pocket0 {
        row.skip = Some("it traps a worker in a pocket".into());
        return Some((row, None));
    }
    let row = row_common(g, row, st, &mut res, Some(g.pocket0));
    Some((row, Some(res)))
}

/// The three "replace all" rows the maintainer asked for every time (5 Dec): every tile of the first kind taken down and
/// the second built on their cells. In each pair the second is better at every level (gamedata.json: Grand Tree 1x1
/// holds 3/7/11 wood and regrows in 225/180/135 s against a 2x2 Forest's 1/3/5 in 450/360/270 s; Granite Slab 3/7/11
/// stone in 300/240/180 s against a Boulder's 1/3/5 in 600/480/360 s; Dense Wheat 1x1 4/9/14 in 150/120/90 s against a
/// 2x2 Wheat Field's 1/4/7 in 300/240/180 s).
pub const REPLACE_ALL: [(&str, &str); 3] = [("kForest", "kGrandTree"), ("kBoulder", "kGraniteSlab"), ("kWheatField", "kDenseWheat")];

/// "Replace all <from> with <to>" as one purchase: every kNormal tile of `from` taken down (the game refunds everything
/// spent on each: BuildingInst.GetRefundAmt = ResourcesSpent) and as many `to` as fit built on their cells, new at stored
/// level `lvl` (the level does not carry over: a take-down and a new build; a resource tile's upgrades are instant, so
/// they can be bought straight to a level). Cost: the new tiles' build and upgrades less the refund. None when the town
/// has no `from`; a row with its skip when `to` is no blueprint of the town's.
fn score_replace_all(g: &G, st: &State, from: &str, to: &str, lvl: i64) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = st.town.as_ref();
    let mut gone: Vec<&TownBuilding> = vs.buildings.iter().filter(|b| b.ty == from && b.state == "kNormal").collect();
    if gone.is_empty() || gd.bdef(to).is_none() {
        return None;
    }
    gone.sort_by_key(|b| b.id);
    let (fname, tname) = (bname(gd, from), bname(gd, to));
    let lvl = lvl.min(max_lvl(gd, to, lvl));
    let key = format!("replace-all:{}:1:{}:{}", from, to, lvl + 1);
    let n0 = gone.len();
    let at_lvl = if lvl > 0 { format!(" at level {}", lvl + 1) } else { String::new() };
    let mut row = BuyRow {
        key,
        kind: "replace".into(),
        ty: Some(to.to_string()),
        name: tname.clone(),
        from_type: Some(from.to_string()),
        level: Some(lvl + 1),
        dismantles: Some(gone.iter().map(|b| b.id).collect()),
        unlock: Some(false),
        build_points: Some(json!(0)),
        label: Some(format!("Replace all {} {} with {}{}", n0, if n0 == 1 { fname.clone() } else { plural(&fname) }, plural(&tname), at_lvl)),
        ..Default::default()
    };
    if !owned_blueprints(vs).iter().any(|t| t == to) {
        row.skip = Some(format!("you have no {} blueprint yet", tname));
        return Some((row, None));
    }
    let mut v2 = vs.clone();
    v2.buildings.retain(|b| !(b.ty == from && b.state == "kNormal"));
    let mut refund = ResourceMap::new();
    let mut placed: Vec<[i64; 4]> = Vec::new();
    let mut bid = next_id(vs);
    for x in &gone {
        add_cost(&mut refund, &refund_of(gd, x));
        let (v3, p) = fill_cells(gd, &v2, to, &x.cells, bid, lvl);
        bid += p.len() as i64;
        v2 = v3;
        placed.extend(p);
    }
    let mut cost = ResourceMap::new();
    for (r, a) in &levels_cost(gd, to, lvl) {
        *cost.entry(r.clone()).or_insert(0.0) += a * placed.len() as f64;
    }
    for (r, a) in &refund {
        *cost.entry(r.clone()).or_insert(0.0) -= a;
    }
    cost.retain(|_, a| *a != 0.0);
    let n = placed.len();
    row.label = Some(format!("Replace all {} {} with {} {}{}", n0, if n0 == 1 { fname } else { plural(&fname) }, n, if n == 1 { tname } else { plural(&tname) }, at_lvl));
    row.count = Some(n);
    row.places = Some(placed);
    row.refund = Some(refund);
    row.from_level = gone.iter().map(|b| b.upgrade_lvl + 1).min();
    row.where_ = Some("their cells".into());
    row.cost = cost;
    let v2s = Vs::new(v2);
    let tn = tune(g, &v2s, &st.launch, false);
    let mut res = Res::of(v2s.clone(), tn.launch.clone(), tn.v, tn.rates.clone());
    res.trapped = Some(pocket(g, &v2s, &tn.launch));
    tick(g, row.label.as_deref().unwrap_or(""));
    // the trap veto (--trap-veto, off by default: pocket0 is then no limit) as a single replacement has it
    if res.trapped.unwrap() > g.pocket0 {
        row.skip = Some("it traps a worker in a pocket".into());
        return Some((row, None));
    }
    let row = row_common(g, row, st, &mut res, Some(g.pocket0));
    Some((row, Some(res)))
}

/// buy_next.replace_tasks: (ids, t, like) per replacement to score: every resource-tile group (nothing, and every
/// other owned valued resource-tile type, new and at the group's level).
/// Then the swaps: per harvester, the tiles of its resource in its reach by type and level, each to every other
/// owned tile type of that resource, new and at the group's level (Boulders in the Theater's reach to Granite Slabs).
fn replace_tasks(g: &G, st: &State) -> Vec<(Vec<i64>, Option<String>, bool, Option<i64>)> {
    let vs = st.town.as_ref();
    let types = resource_tile_types(g, vs);
    let mut out = Vec::new();
    for ids in replace_groups(g, vs) {
        let xt = vs.buildings.iter().find(|b| b.id == ids[0]).unwrap().ty.clone();
        out.push((ids.clone(), None, false, None));
        for t in &types {
            if *t != xt {
                out.push((ids.clone(), Some(t.clone()), false, None));
                out.push((ids.clone(), Some(t.clone()), true, None));
            }
        }
    }
    let plain: FxHashSet<Vec<i64>> = replace_groups(g, vs).into_iter().collect();
    let sw = if g.swaps { swap_groups(g, st) } else { Vec::new() };
    for (hid, xt, ids) in sw {
        if plain.contains(&ids) {
            continue; // every tile of its type and level is in this reach: the replacement rows are the same purchase
        }
        let res = g.gd.roles(&xt).resource.clone();
        for t in &types {
            if *t != xt && g.gd.roles(t).resource == res {
                out.push((ids.clone(), Some(t.clone()), false, Some(hid)));
                out.push((ids.clone(), Some(t.clone()), true, Some(hid)));
            }
        }
    }
    out
}

/// The swap groups: (harvester id, tile type, ids ascending) per harvester and (type, level) of the kNormal resource
/// tiles of its resource in its reach (the town's check: State.sum.reach), harvesters by id.
fn swap_groups(g: &G, st: &State) -> Vec<(i64, String, Vec<i64>)> {
    let vs = st.town.as_ref();
    let by_id: FxHashMap<i64, &TownBuilding> = vs.buildings.iter().map(|b| (b.id, b)).collect();
    let mut hs: Vec<(&i64, &Vec<i64>)> = st.sum.reach.iter().collect();
    hs.sort_by_key(|h| *h.0);
    let mut out = Vec::new();
    for (hid, tiles) in hs {
        let Some(hb) = by_id.get(hid) else { continue };
        let Some((hres, _)) = g.gd.roles(&hb.ty).harvest.as_ref() else { continue };
        let mut grp: IndexMap<(String, i64), Vec<i64>> = IndexMap::new();
        let mut ts: Vec<i64> = tiles.clone();
        ts.sort();
        for t in ts {
            let Some(b) = by_id.get(&t) else { continue };
            if b.state == "kNormal" && is_resource_tile(&g.gd, &b.ty) && g.gd.roles(&b.ty).resource.as_deref() == Some(hres.as_str()) {
                grp.entry((b.ty.clone(), b.upgrade_lvl)).or_default().push(b.id);
            }
        }
        for ((xt, _), ids) in grp {
            out.push((*hid, xt, ids));
        }
    }
    out
}

// ---------------------------------------------------------------- land fill

/// Land fill: buildings placed on a plot at most (the first included) ...
pub const FILL_MAX: usize = 8;
/// ... each paying back its own cost within this many hours of play.
pub const FILL_PAYBACK_H: f64 = 24.0;
/// The runs a fill's spots are ranked on (the order only: each step's candidates are judged on the score's own runs).
pub const FILL_SCREEN_RUNS: usize = 1;

/// buy_next.score_land_fill: a plot bought and FILLED: from land_pick's choice (row, res: the plot with its best
/// building), more buildings of `types` on the plot's free cells, one at a time, each the best next one by the
/// score's own runs, from each type's free spots ranked once by the screen; each must add MIN_GAIN, pay back its cost
/// within FILL_PAYBACK_H, add no dead tiles and keep the whole fill affordable from the stock; at most FILL_MAX. The
/// fill is tuned and pocket-checked (the last buildings taken off until it traps no more workers than the town); the
/// fill row when it beats its first building by the check, else (row, res) with the bare plot's gain added.
fn score_land_fill(g: &G, st: &State, chunk: (i64, i64), mut row: BuyRow, res: Option<Res>, types: &[String], bare_gain: Option<f64>) -> Scored {
    let res = match res {
        Some(r) if row.ty.is_some() && g.fid.fill_max > 1 => r,
        other => return (row, other),
    };
    let gd = &*g.gd;
    let fx = g.f;
    // a step's choices on the score's own runs, or the fewer of the fidelity
    let fr = fx.fid.fill_runs.map(|n| (n, n));
    let ev_fill = |g: &G, v: &Vs, l: &Launch| match fr {
        Some(_) => with_runs(ctx_of(g, v), None, fr, || evaluate(g, v, l)),
        None => evaluate(g, v, l),
    };
    let region: FxHashSet<i64> = chunk_cells(chunk).into_iter().collect();
    let stock: IndexMap<String, f64> = RES4.iter().map(|r| (r.to_string(), st.town.resources.get(*r).copied().unwrap_or(0.0))).collect();
    let launch = res.launch.clone();
    let e0 = ev_fill(g, &res.vs, &launch);
    let mut cur: Arc<Town> = res.vs.town.clone();
    let mut cur_v = e0.v;
    let cur_dead = dead_count(&e0.rel);
    let mut ranked_: Vec<(String, Vec<Spot>)> = Vec::new();
    for t in types {
        if build_kind(g, &cur, t) != Some(Kind::Econ) || is_mine_like(t) || is_idle_harvester(gd, t) {
            continue;
        }
        // only free cells: the plot's own room
        let free: Vec<(usize, Spot)> = spots(g, &cur, t, Some(&region), false, None).into_iter().enumerate().filter(|(_, sp)| sp.3.is_empty()).collect();
        let sps = slice_of(thin(free, fx.fid.fill_spots));
        let (c2, l2) = (cur.clone(), launch.clone());
        let mut sc: Vec<(f64, usize, Spot)> = par_map(sps, |(k, sp)| {
            let g = G::new(fx);
            let (v2, _) = place(&g, &c2, t, NEW_ID + 900, &sp, None)?;
            let v2 = Vs::new(v2);
            let v = with_runs(ctx_of(&g, &v2), None, Some((FILL_SCREEN_RUNS, FILL_SCREEN_RUNS)), || evaluate(&g, &v2, &l2)).v;
            Some((-v, k, sp))
        })
        .into_iter()
        .flatten()
        .collect();
        sc.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1)));
        ranked_.push((t.clone(), sc.into_iter().map(|x| x.2).collect()));
    }
    if warm_slice().is_some() {
        return (row, Some(res)); // a WarmFill: its slice of the screens is all it is for
    }
    let t0 = row.ty.clone().unwrap();
    let mut items = vec![FillItem { name: bname(gd, &t0), ty: t0, at: row.place.unwrap(), gain_h: row.gain_h.unwrap(), cost: row.cost.clone() }];
    let mut total = row.cost.clone();
    let mut towns: Vec<Arc<Town>> = vec![cur.clone()];
    while items.len() < fx.fid.fill_max {
        let occ: FxHashSet<(i64, i64)> = cur.buildings.iter().flat_map(|b| b.cells.iter().copied()).collect();
        let mut cands: Vec<(String, Spot, ResourceMap)> = Vec::new();
        for (t, sps) in &ranked_ {
            let Some(sp) = sps.iter().find(|p| gd.footprint(t, p.2).cells.iter().all(|(a, b)| !occ.contains(&(p.0 + a, p.1 + b)))) else {
                continue;
            };
            let c = build_cost(gd, t);
            if c.iter().any(|(r, a)| total.get(r).copied().unwrap_or(0.0) + a > stock.get(r).copied().unwrap_or(0.0)) {
                continue;
            }
            cands.push((t.clone(), sp.clone(), c));
        }
        // each candidate on the score's own runs (the screen's 3 miss the tile rule), in parallel: the same result
        let (c2, l2) = (cur.clone(), launch.clone());
        let evs: Vec<Option<(f64, f64, Town)>> = par_map(cands.clone(), |(t, sp, _)| {
            let g = G::new(fx);
            let (v2, _) = place(&g, &c2, &t, next_id(&c2), &sp, None)?;
            let v2s = Vs::new(v2);
            let e = ev_fill(&g, &v2s, &l2);
            Some((e.v, dead_count(&e.rel), v2s.town.as_ref().clone()))
        });
        let mut best: Option<(f64, usize)> = None;
        for (i, e) in evs.iter().enumerate() {
            let Some((v, dead, _)) = e else { continue };
            let gn = v - cur_v;
            let pb = if gn > 0.0 { cost_ge(g, &cands[i].2) / gn } else { f64::INFINITY };
            if gn >= MIN_GAIN && pb <= FILL_PAYBACK_H && *dead <= cur_dead && best.map(|b| gn > b.0).unwrap_or(true) {
                best = Some((gn, i));
            }
        }
        let Some((gn, i)) = best else { break };
        let (t, sp, c) = cands.swap_remove(i);
        let (v, _, town) = evs.into_iter().nth(i).unwrap().unwrap();
        items.push(FillItem { name: bname(gd, &t), ty: t, at: [sp.0, sp.1, sp.2], gain_h: gn, cost: c.clone() });
        add_cost(&mut total, &c);
        cur = Arc::new(town);
        cur_v = v;
        towns.push(cur.clone());
    }
    if bare_gain.is_some() {
        row.bare_gain_h = Some(bare_gain);
    }
    if items.len() == 1 {
        return (row, Some(res));
    }
    let mut fin: Option<(Tuned, i64)> = None;
    while items.len() > 1 {
        let cv = Vs::of(cur.clone());
        let tn = tune(g, &cv, &launch, false);
        let tr = pocket(g, &cv, &tn.launch);
        if tr <= g.pocket0 {
            fin = Some((tn, tr));
            break;
        }
        items.pop();
        towns.pop();
        cur = towns.last().unwrap().clone();
    }
    let Some((tn, tr)) = fin else { return (row, Some(res)) };
    let mut total = ResourceMap::new();
    for it in &items {
        add_cost(&mut total, &it.cost);
    }
    total.entry("kGold".into()).or_insert(0.0);
    let mut counts: IndexMap<String, usize> = IndexMap::new();
    for it in &items {
        *counts.entry(it.ty.clone()).or_insert(0) += 1;
    }
    let what = counts
        .iter()
        .map(|(t, n)| format!("{} {}", n, if *n != 1 { plural(&bname(gd, t)) } else { bname(gd, t) }))
        .collect::<Vec<_>>()
        .join(" + ");
    let r2 = BuyRow {
        key: format!("landfill:{},{}", chunk.0, chunk.1),
        kind: row.kind.clone(),
        chunk: row.chunk,
        unlock: row.unlock,
        staff: row.staff.clone(),
        staff_loss_h: row.staff_loss_h,
        staff_table: row.staff_table.clone(),
        ty: row.ty.clone(),
        name: row.name.clone(),
        cost: total,
        fill: Some(items),
        place: row.place,
        moves: Some(row.moves.clone().unwrap_or_default()),
        build_points: row.build_points.clone(),
        fill_types: Some(types.to_vec()),
        label: Some(format!("Buy land ({},{}) and fill it with {}", chunk.0, chunk.1, what)),
        ..Default::default()
    };
    let mut rr = Res { trapped: Some(tr), ..Res::of(Vs::of(cur.clone()), tn.launch.clone(), tn.v, tn.rates.clone()) };
    let mut r2 = row_common(g, r2, st, &mut rr, Some(g.pocket0));
    r2.bare_gain_h = Some(bare_gain);
    if r2.gain_h.unwrap() <= row.gain_h.unwrap() {
        // by the check the fill is no better than its first building: that row
        return (row, Some(res));
    }
    (r2, Some(rr))
}

fn add_cost(cost: &mut ResourceMap, c: &ResourceMap) {
    for (r, a) in c {
        *cost.entry(r.clone()).or_insert(0.0) += a;
    }
}

/// buy_next.score_bundle: a saturated harvester's upgrade with k new tiles in its range (k = 0: its tiles upgraded).
fn score_bundle(g: &G, st: &State, hid: i64, k: i64) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = &st.town;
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
    {
        let b = v2.buildings.iter_mut().find(|b| b.id == hid).unwrap();
        b.upgrade_lvl = lvl + 1;
        b.resources_spent = None; // its spend record is stale: a refund counts its build and upgrades
    }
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
    let mut res: Res;
    if k == 0 {
        let mut up = Vec::new();
        for b in v2.buildings.iter_mut() {
            let r = gd.roles(&b.ty);
            if b.state == "kNormal" && r.has_resource && r.resource.as_deref() == Some(res_t.as_str()) && can_upgrade(gd.bdef(&b.ty), b.upgrade_lvl) == Some(true) {
                let tb = Bld { id: b.id, ty: b.ty.clone(), x: b.x, y: b.y, rot: b.rotation, lvl: b.upgrade_lvl, state: b.state.clone(), planned: false };
                if in_range(gd, &near, &tb) {
                    add_cost(&mut cost, &next_cost(gd.bdef(&b.ty), b.upgrade_lvl));
                    b.upgrade_lvl += 1;
                    b.resources_spent = None;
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
        res = Res::of(v2, tn.launch, tn.v, tn.rates);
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
        res = Res { trapped: None, ..last.res() };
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
    if res.trapped.unwrap() > g.pocket0 {
        row.skip = Some("every spot traps a worker in a pocket".into());
        return Some((row, None));
    }
    let row = row_common(g, row, st, &mut res, Some(g.pocket0));
    Some((row, Some(res)))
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
    if let Some(Some(s)) = row.plan_saved_h {
        parts.push(format!("the full plan {} h ({} h)", fmt_s1(-s), py_fmt_f(row.plan_h.unwrap(), 0)));
    }
    if let Some(Some(t)) = row.trapped {
        // no veto (3 Dec): reported; the check's trap rule already takes a wedged worker's lift out
        if t > g.trapped0 && !g.trap_veto {
            parts.push(format!("traps a worker in a pocket in {}, {} now (ranked by the check all the same)", of_harvests(t, g.pocket_n, false), g.trapped0));
        }
    }
    if row.kind == "bundle" {
        parts.push(format!("together: {}", row.parts.as_ref().unwrap().join("; ")));
    }
    if let Some(f) = row.fill.as_ref().filter(|f| !f.is_empty()) {
        let s0 = |v: f64| {
            let plus = v >= 0.0 && !(v == 0.0 && v.is_sign_negative());
            format!("{}{}", if plus { "+" } else { "" }, py_fmt_f(v, 0))
        };
        parts.push(format!(
            "build {} at ({},{}) (the plot with it alone {}/h), then {}",
            f[0].name,
            f[0].at[0],
            f[0].at[1],
            s0(f[0].gain_h),
            f[1..].iter().map(|x| format!("{} at ({},{}) {}/h", x.name, x.at[0], x.at[1], s0(x.gain_h))).collect::<Vec<_>>().join(", ")
        ));
    }
    if row.kind == "land" {
        if let Some(Some(b)) = row.bare_gain_h {
            parts.push(format!("the plot alone (more room, a bigger harvest area): {}/h", fmt_s1(b)));
        }
    }
    if row.kind == "replace" {
        let gone = row.dismantles.clone().unwrap_or_default();
        let mut s = format!(
            "dismantle {} {} (the game refunds everything spent on it: {})",
            bname(&g.gd, row.from_type.as_deref().unwrap()),
            gone.iter().map(|i| format!("#{}", i)).collect::<Vec<_>>().join(", "),
            fmt_cost(row.refund.as_ref().unwrap())
        );
        if row.ty.is_some() {
            s += &format!(
                ", then build on {}: {}",
                row.where_.as_deref().unwrap_or(""),
                row.places.iter().flatten().map(|p| format!("({},{})", p[1], p[2])).collect::<Vec<_>>().join(", ")
            );
        }
        parts.push(s);
    }
    if let (true, Some(ids)) = (row.kind == "replace", row.ids.as_ref().filter(|v| !v.is_empty())) {
        let ats = row.ats.clone().unwrap_or_default();
        parts.push(format!(
            "scored once on #{} (a harvester's tile first, then the one the town's harvest bounces on most); the others: {}",
            row.id.unwrap_or(0),
            ids.iter().zip(ats.iter()).skip(1).map(|(i, a)| format!("#{} ({},{})", i, a[0], a[1])).collect::<Vec<_>>().join(", ")
        ));
    } else if let (true, Some(ids)) = (row.key.starts_with("upgrade-all:"), row.ids.as_ref()) {
        parts.push(format!(
            "all {} upgraded together: the cost is all of their upgrades, the gain the town with every one of them upgraded (one check)",
            ids.len()
        ));
    } else if let Some(ids) = row.ids.as_ref().filter(|v| !v.is_empty()) {
        let ats = row.ats.clone().unwrap_or_default();
        parts.push(format!(
            "cost, gain and payback are one upgrade's, scored once on #{} (a harvester's tile first, then the one the town's harvest bounces on most; which one is \
             re-layout noise: the re-layout moves them anyway); click any of {}",
            row.id.unwrap_or(0),
            ids.iter().zip(ats.iter()).map(|(i, a)| format!("#{} ({},{})", i, a[0], a[1])).collect::<Vec<_>>().join(", ")
        ));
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
    let sum = &st.sum;
    let l = layout_of(&st.town);
    let idx: FxHashMap<i64, usize> = l.iter().enumerate().map(|(i, b)| (b.id, i)).collect();
    let pt: FxHashMap<usize, (f64, f64)> = sum.per_tile.iter().map(|&(i, r, d)| (i, (r, d))).collect();
    let mut out = Vec::new();
    for b in &l {
        let h = match &g.gd.roles(&b.ty).harvest {
            Some(h) => h.0.clone(),
            None => continue,
        };
        let tiles: Vec<(f64, f64)> = sum
            .reach
            .get(&b.id)
            .map(|v| v.iter().filter_map(|t| idx.get(t).and_then(|i| pt.get(i).copied())).collect())
            .unwrap_or_default();
        let (mut reg, mut dr) = (0.0, 0.0);
        for p in &tiles {
            reg += p.0;
        }
        for p in &tiles {
            dr += p.1;
        }
        let sat = !tiles.is_empty() && tiles.iter().all(|p| p.1 >= p.0 - 1e-9);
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

/// buy_next.base_state, in one thread: the town's launch climbed by the check until no grid neighbour is better.
/// (The job climbs every town in batches, base_states; this is the same climb, for the checks.)
fn base_state(g: &G, vs: Rc<Vs>, launch: &Launch) -> State {
    let (mut tn, mut rel) = tune_rel(g, &vs, launch, true);
    for _ in 0..CLIMB_ROUNDS - 1 {
        let nxt = tune_rel(g, &vs, &tn.launch, true);
        if nxt.0.v <= tn.v {
            break;
        }
        (tn, rel) = nxt;
    }
    let e = evaluate(g, &vs, &tn.launch);
    let trapped = pocket(g, &vs, &tn.launch);
    State { town: vs.town.clone(), launch: tn.launch, value: e.v, rates: e.rates, trapped, check: tn.v, check_rates: tn.rates, sum: RelSum::of(&rel) }
}

fn rank_cmp(a: &BuyRow, b: &BuyRow, by_gain: bool) -> std::cmp::Ordering {
    let (ua, ub) = (if a.unlocks() { 0 } else { 1 }, if b.unlocks() { 0 } else { 1 });
    if ua != ub {
        return ua.cmp(&ub);
    }
    let rough = |r: &BuyRow| r.rough == Some(true);
    if rough(a) != rough(b) {
        return rough(a).cmp(&rough(b));
    }
    if by_gain {
        let (x, y) = (a.gain_h.unwrap_or(f64::NEG_INFINITY), b.gain_h.unwrap_or(f64::NEG_INFINITY));
        if x != y {
            return if x > y { std::cmp::Ordering::Less } else { std::cmp::Ordering::Greater };
        }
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
    ranked_idx(rows, false).into_iter().map(|i| rows[i].clone()).collect()
}

/// ranked's indices; by_gain: the biggest gain an hour first, else the soonest payback.
fn ranked_idx(rows: &[BuyRow], by_gain: bool) -> Vec<usize> {
    let mut v: Vec<usize> = (0..rows.len())
        .filter(|&i| {
            let r = &rows[i];
            r.gain_h.is_some() && (r.gain_h.unwrap() >= MIN_GAIN || r.unlocks()) && !r.dismantles() && r.skip.is_none() && r.kind != "level"
        })
        .collect();
    v.sort_by(|&a, &b| rank_cmp(&rows[a], &rows[b], by_gain));
    v
}

/// buy_next.rescore: the same candidate scored again against state st (another of a building type, the next level of
/// an upgrade or of a group, the same land), or None if it no longer applies.
fn rescore(g: &G, st: &State, row: &BuyRow) -> Option<Scored> {
    let strip = |x: Option<ScoredBuild>| x.map(|x| (x.0, x.1));
    if let (Some(ids), true) = (&row.upgraded, row.key.starts_with("upgrade-these:")) {
        // only while they are still as they were (bought, or replaced since: no longer)
        let want = row.level? - 2;
        return if ids.iter().all(|i| st.town.buildings.iter().any(|b| b.id == *i && b.upgrade_lvl == want)) { score_upgrade_these(g, st, ids) } else { None };
    }
    if row.kind == "stack" {
        return None; // a "Buy N" row is no step of the order: its N is the player's
    }
    if row.key.starts_with("replace-all:") {
        // every tile of its kind on this town (none left: no row)
        return score_replace_all(g, st, row.from_type.as_deref()?, row.ty.as_deref()?, row.level? - 1).filter(|x| x.1.is_some());
    }
    if row.key.starts_with("upgrade-all:") {
        // every one of its type still at its level (two or more)
        return upgrade_all_ids(g, st, row).and_then(|ids| score_upgrade_all(g, st, &ids));
    }
    if row.kind == "upgrade" && row.ids.as_ref().map(|v| !v.is_empty()).unwrap_or(false) {
        // a group: the next of its type still at that level; once every one is upgraded, the group at the next level
        let t = row.ty.as_deref().unwrap();
        let lvl = row.level.unwrap() - 2;
        for lv in [lvl, lvl + 1] {
            let mut ids: Vec<i64> = st.town.buildings.iter().filter(|b| b.ty == t && b.upgrade_lvl == lv && upgradable(&g.gd, b)).map(|b| b.id).collect();
            ids.sort();
            if !ids.is_empty() {
                return score_upgrade(g, st, &ids);
            }
        }
        return None;
    }
    if row.kind == "upgrade" {
        if !st.town.buildings.iter().any(|b| Some(b.id) == row.id) {
            return None;
        }
        return score_upgrade(g, st, &[row.id.unwrap()]);
    }
    if row.kind == "bundle" {
        return score_bundle(g, st, row.id.unwrap(), row.tiles_added.unwrap());
    }
    if row.kind == "replace" {
        // another of the same type and level, if the town still has one
        let (ft, fl) = (row.from_type.as_deref().unwrap(), row.from_level.unwrap() - 1);
        // a swap: only those in its harvester's reach on this town
        let inr: Option<FxHashSet<i64>> = row.reach.map(|h| st.sum.reach.get(&h).map(|v| v.iter().copied().collect()).unwrap_or_default());
        let mut ids: Vec<i64> = st
            .town
            .buildings
            .iter()
            .filter(|b| b.ty == ft && b.upgrade_lvl == fl && b.state == "kNormal" && inr.as_ref().map(|s| s.contains(&b.id)).unwrap_or(true))
            .map(|b| b.id)
            .collect();
        ids.sort();
        return if ids.is_empty() { None } else { or_upgrade(g, st, score_replace(g, st, &ids, row.ty.as_deref(), row.level.unwrap() > 1, row.reach)) };
    }
    let own = owned_chunks(&st.town);
    if row.kind == "land" {
        let c = row.chunk.flatten().unwrap();
        let buyable = buyable_chunks(&st.town).contains(&c);
        if row.ty.is_none() {
            return if own.contains(&c) || !buyable { None } else { Some(score_land_bare(g, st, c, true)) };
        }
        let cells: FxHashSet<i64> = chunk_cells(c).into_iter().collect();
        if own.contains(&c) {
            if row.fill.is_some() {
                return None;
            }
            return strip(score_build(g, st, row.ty.as_deref().unwrap(), Some(&cells), false, None, true));
        }
        if !buyable {
            return None;
        }
        return match score_build(g, st, row.ty.as_deref().unwrap(), Some(&cells), false, Some(c), true) {
            Some((r, Some(res), _, _)) if row.fill.is_some() => {
                Some(score_land_fill(g, st, c, r, Some(res), row.fill_types.as_deref().unwrap_or(&[]), row.bare_gain_h.flatten()))
            }
            other => strip(other),
        };
    }
    strip(score_build(g, st, row.ty.as_deref().unwrap(), None, false, None, true))
}

/// The fast run's second pass (Task::Deep): a row of the first scored closely, on st.
fn score_deep(g: &G, st: &State, row: &BuyRow, types: &[String]) -> Option<Scored> {
    let (t, chunk) = (row.ty.as_deref(), row.chunk.flatten());
    match (row.kind.as_str(), t, chunk) {
        ("land", Some(t), Some(c)) => {
            let cells: FxHashSet<i64> = chunk_cells(c).into_iter().collect();
            match score_build(g, st, t, Some(&cells), false, Some(c), true) {
                Some((r, Some(res), _, _)) => Some(score_land_fill(g, st, c, r, Some(res), types, row.bare_gain_h.flatten())),
                other => other.map(|x| (x.0, x.1)),
            }
        }
        ("build", Some(t), _) => score_build(g, st, t, None, row.dismantles(), None, true).map(|x| (x.0, x.1)),
        ("stack", Some(t), _) => score_stack(g, st, t),
        ("replace", _, _) if row.key.starts_with("replace-all:") => rescore(g, st, row),
        ("replace", _, _) => {
            // the group it was scored for, the same tile first
            let ids = row.ids.clone().filter(|v| !v.is_empty()).or_else(|| row.id.map(|i| vec![i]))?;
            let ids = if row.ids.is_some() { ids } else { same_tiles(st, row).unwrap_or(ids) };
            or_upgrade(g, st, score_replace(g, st, &ids, t, row.level.unwrap_or(1) > 1, row.reach))
        }
        _ => rescore(g, st, row),
    }
}

/// score_deep of a plot of land up to its placement: what score_deep fills (a Fill of it gives score_deep's result).
fn score_deep_place(g: &G, st: &State, row: &BuyRow) -> Option<Scored> {
    let (t, c) = (row.ty.as_deref()?, row.chunk.flatten()?);
    let cells: FxHashSet<i64> = chunk_cells(c).into_iter().collect();
    score_build(g, st, t, Some(&cells), false, Some(c), true).map(|x| (x.0, x.1))
}

/// A replacement against simply upgrading the same tiles one level (the fast run): the better of the two. The
/// replacement row keeps what the upgrade would have brought (upgrade_gain_h); when the upgrade is as good, that is
/// the row ("Upgrade these", not "swap them").
fn or_upgrade(g: &G, st: &State, x: Option<Scored>) -> Option<Scored> {
    let (mut row, res) = x?;
    let gain = row.gain_h.unwrap_or(f64::NEG_INFINITY);
    if !g.fast || row.ty.is_none() || gain < MIN_GAIN {
        return Some((row, res));
    }
    let Some(up) = row.dismantles.clone().and_then(|ids| score_upgrade_these(g, st, &ids)) else { return Some((row, res)) };
    let ug = up.0.gain_h.unwrap_or(f64::NEG_INFINITY);
    row.upgrade_gain_h = up.0.gain_h;
    if ug >= gain {
        // several tiles: their upgrade together is a purchase of its own; one tile's has its row already (the upgrades)
        if row.dismantles.as_ref().is_some_and(|d| d.len() > 1) {
            return Some(up);
        }
        row.skip = Some(format!("upgrading the same tile brings more ({}/h)", fmt_s1(ug)));
    }
    Some((row, res))
}

/// These tiles (one type and level) upgraded one level, all of them: one purchase.
fn score_upgrade_these(g: &G, st: &State, ids: &[i64]) -> Option<Scored> {
    let gd = &*g.gd;
    let vs = st.town.as_ref();
    let first = *ids.first()?;
    let t = vs.buildings.iter().find(|b| b.id == first)?.clone();
    if ids.iter().any(|i| !vs.buildings.iter().any(|b| b.id == *i && upgradable(gd, b))) || unvalued(gd, &t.ty) {
        return None;
    }
    let mut v2 = vs.clone();
    let mut cost = ResourceMap::new();
    for b in v2.buildings.iter_mut().filter(|b| ids.contains(&b.id)) {
        add_cost(&mut cost, &next_cost(gd.bdef(&b.ty), b.upgrade_lvl));
        b.upgrade_lvl += 1;
        b.resources_spent = None;
    }
    let n = ids.len();
    let at: Vec<String> = ids.iter().filter_map(|i| vs.buildings.iter().find(|b| b.id == *i)).map(|b| format!("({},{})", b.x, b.y)).collect();
    let row = BuyRow {
        key: format!("upgrade-these:{}", ids.iter().map(|i| i.to_string()).collect::<Vec<_>>().join("+")),
        kind: "upgrade".into(),
        ty: Some(t.ty.clone()),
        name: gd.name_of(&t.ty),
        id: Some(t.id),
        level: Some(t.upgrade_lvl + 2),
        at: Some((t.x, t.y)),
        cost,
        unlock: Some(false),
        label: Some(format!(
            "Upgrade {} at {} to level {}",
            if n == 1 { bname(gd, &t.ty) } else { format!("{} {}", n, plural(&bname(gd, &t.ty))) },
            at.join(", "),
            t.upgrade_lvl + 2
        )),
        upgraded: Some(ids.to_vec()),
        ..Default::default()
    };
    let v2 = Vs::new(v2);
    let tn = tune(g, &v2, &st.launch, false);
    let mut res = Res::of(v2, tn.launch, tn.v, tn.rates);
    tick(g, row.label.as_deref().unwrap_or(""));
    let row = row_common(g, row, st, &mut res, None);
    Some((row, Some(res)))
}

/// The tiles a replacement row stands for: those of its type and level (in its harvester's reach, for a swap).
fn same_tiles(st: &State, row: &BuyRow) -> Option<Vec<i64>> {
    let (ft, fl) = (row.from_type.as_deref()?, row.from_level? - 1);
    let inr: Option<FxHashSet<i64>> = row.reach.map(|h| st.sum.reach.get(&h).map(|v| v.iter().copied().collect()).unwrap_or_default());
    let mut ids: Vec<i64> = st
        .town
        .buildings
        .iter()
        .filter(|b| b.ty == ft && b.upgrade_lvl == fl && b.state == "kNormal" && inr.as_ref().map(|s| s.contains(&b.id)).unwrap_or(true))
        .map(|b| b.id)
        .collect();
    ids.sort();
    (!ids.is_empty()).then_some(ids)
}

/// JS Math.round(v * 1000) / 1000.
fn round3(v: f64) -> f64 {
    (v * 1000.0 + 0.5).floor() / 1000.0
}

/// Of 12 simulated harvests, how many trap a worker in a pocket: `town` (a result's) at `launch`, scored the way
/// buy_next(gd, base, opts) scores it. For checks: a row's `trapped` must be this for its result's town and launch.
pub fn trapped_at(gd: Arc<GameData>, base: &Town, opts: &BuyNextOpts, town: &Town, launch: &Launch) -> i64 {
    let f = Fixed::new(gd, base, opts);
    pocket(&G::new(&f), &Vs::new(town.clone()), launch)
}

/// buy_next.harvester_notes: per saturated harvester, the bundle that would make its upgrade pay.
fn harvester_notes(g: &G, mut hs: Vec<Harvester>, rows: &[BuyRow], st: &State) -> Vec<Harvester> {
    for h in hs.iter_mut() {
        if !h.saturated {
            continue;
        }
        let mut bs: Vec<&BuyRow> = rows.iter().filter(|r| r.kind == "bundle" && r.id == Some(h.id) && r.gain_h.is_some()).collect();
        bs.sort_by(|a, b| rank_cmp(a, b, false));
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
        } else if st.town.buildings.iter().any(|b| b.id == h.id && b.state == "kNormal" && can_upgrade(g.gd.bdef(&b.ty), b.upgrade_lvl) == Some(true)) {
            h.bundle = Some(None);
            h.text += "; no upgrade + tiles bundle fits (no room for another tile in its range, no tile in range to upgrade)";
        }
    }
    hs
}

/// score_bundle on `town` as it stands (no re-layout), for checks: the harvester `hid`'s upgrade with k tiles.
pub fn bundle_for(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts, hid: i64, k: i64) -> Option<(BuyRow, Option<BuyResult>)> {
    let mut f = Fixed::new(gd, town, opts);
    let l0 = full_launch(town, &town.last_harvest.clone().unwrap_or_else(default_launch));
    let st = base_state(&G::new(&f), Vs::new(town.clone()), &l0);
    f.pocket0 = f.limit_of(st.trapped);
    f.trapped0 = st.trapped;
    score_bundle(&G::new(&f), &st, hid, k).map(done)
}

/// The base or the town now: value, rates, launch, trapped.
#[derive(Clone, Debug)]
pub struct Side {
    pub value: f64,
    pub rates: IndexMap<String, f64>,
    pub launch: Launch,
    pub trapped: i64,
    /// The longest stuck stretch behind `trapped` (the town now's only; None when nothing traps).
    pub trap: Option<TrapInfo>,
}

impl Side {
    fn of(st: &State) -> Side {
        Side {
            value: st.check,
            rates: RES4.iter().map(|r| (r.to_string(), st.check_rates.get(*r).copied().unwrap_or(0.0))).collect(),
            launch: st.launch.clone(),
            trapped: st.trapped,
            trap: None,
        }
    }
    fn to_json(&self) -> Value {
        let mut j = json!({"value": self.value, "rates": resmap_json(&self.rates), "launch": launch_pair(&self.launch), "trapped": self.trapped});
        if let Some(t) = &self.trap {
            j["trap"] = t.to_json();
        }
        j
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
    /// The re-layout's seeds as searched or given (tools/buy_next.py --relayout-out).
    pub relayout_found: Option<RelayoutFound>,
    pub rows: Vec<BuyRow>,
    pub dismantle: Vec<BuyRow>,
    pub unvalued: Vec<BuyRow>,
    pub unranked: Vec<BuyRow>,
    /// Each house's next ability tier, by gain (not bought: its resident's level; BuyNextOpts::levels).
    pub levels: Vec<BuyRow>,
    pub order: Vec<BuyStep>,
    pub harvesters: Vec<Harvester>,
    pub seconds: f64,
    /// The towns behind the rows, by key.
    pub results: IndexMap<String, BuyResult>,
    /// The base of the rough rows (BuyRow::rough), in a fast run.
    pub rough_base: Option<BuyResult>,
    /// The base every row is scored on (its re-layout when one is used).
    pub base_result: BuyResult,
    /// The town as it stands.
    pub now_town: Arc<Town>,
    /// The resource values' basis ("plan" or "next") and, for "plan", the full plan they were weighed on (tools/
    /// buy_next.py plan_out: demand, stock, income, hours each resource holds it up, weights, p, the plan's hours for
    /// the town now and re-laid).
    pub values_basis: String,
    pub plan: Option<Value>,
    /// The pocket check's harvests (Fixed::pocket_n), for the trap lines.
    pub pocket_runs: usize,
    /// What a unit is worth in gold by the values (values / values[gold]), and the Market: its upgrades to the max
    /// level and the sales that pay (market_advice). Shown, never pressed.
    pub values_gold: IndexMap<String, f64>,
    pub market_advice: Option<Value>,
    /// Hand aim, the ranking so far once the first answer is in: (rows checked closely since, rows to check) of the
    /// rest (fast_flow); None otherwise.
    pub rest: Option<(usize, usize)>,
    /// With `rest`: {a checked row's key: the rough row's it stands for} where the check changed the key (a plot's
    /// fill, a replacement that is an upgrade), so the page keeps the row in its place.
    pub rest_was: Vec<(String, String)>,
}

impl BuyNextOut {
    /// tools/buy_next.py's JSON (without the towns).
    pub fn to_json(&self) -> Value {
        let rows = |v: &[BuyRow]| Value::Array(v.iter().map(|r| r.to_json()).collect());
        let mut j = json!({
            "aim": self.aim.as_str(), "goal": self.goal.as_str(), "harvests_per_hour": self.harvests_per_hour,
            "harvests_per_hour_source": self.harvests_per_hour_source, "values": resmap_json(&self.values), "market": self.market,
            "stock": resmap_json(&self.stock), "income_h": resmap_json(&self.income_h), "run_gold_h": self.run_gold_h,
            "base": self.base.to_json(), "now": self.now.to_json(), "relayout": self.relayout.as_ref().map(|r| r.to_json()),
            "rows": rows(&self.rows), "dismantle": rows(&self.dismantle), "unvalued": rows(&self.unvalued), "unranked": rows(&self.unranked),
            "order": self.order.iter().map(|s| s.to_json()).collect::<Vec<_>>(),
            "harvesters": self.harvesters.iter().map(|h| h.to_json()).collect::<Vec<_>>(), "seconds": self.seconds,
            "values_basis": self.values_basis, "plan": self.plan.clone().unwrap_or(Value::Null),
            "values_gold": resmap_json(&self.values_gold), "market_advice": self.market_advice.clone().unwrap_or(Value::Null),
            "pocket_runs": self.pocket_runs,
        });
        // only when scored (BuyNextOpts::levels): tools/buy_next.py's JSON has none
        if !self.levels.is_empty() {
            j.as_object_mut().unwrap().insert("levels".into(), rows(&self.levels));
        }
        if let Some((done, total)) = self.rest {
            let was: Map<String, Value> = self.rest_was.iter().map(|(k, o)| (k.clone(), json!(o))).collect();
            j.as_object_mut().unwrap().insert("rest".into(), json!({"done": done, "total": total, "was": was}));
        }
        j
    }

    /// What the web app's before / after views read, per row key and for "base": the town's buildings (id, type, name,
    /// cells, upgrade_lvl), the launch, value, rates, check, checkRates and the harvest (collected, gold, bp) of the
    /// check, or null.
    pub fn results_json(&self) -> Value {
        let mut m = Map::new();
        m.insert("base".into(), result_json(&self.base_result));
        if let Some(r) = &self.rough_base {
            m.insert("base:rough".into(), result_json(r));
        }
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
    let hv = r
        .sum
        .as_ref()
        .and_then(|s| s.harvest.as_ref())
        .map(|h| json!({"collected": resmap_json(&h.collected), "gold": h.gold, "bp": h.bp}))
        .unwrap_or(Value::Null);
    json!({
        "town": {"buildings": r.town.buildings.iter().map(|b| json!({"id": b.id, "type": b.ty, "name": b.name, "upgrade_lvl": b.upgrade_lvl,
            "cells": b.cells.iter().map(|c| json!([c.0, c.1])).collect::<Vec<_>>()})).collect::<Vec<_>>()},
        "launch": {"x": r.launch.x, "aim": r.launch.aim, "order": r.launch.order.clone().unwrap_or_default()},
        "value": r.value, "rates": resmap_json(&r.rates), "check": r.check, "checkRates": r.check_rates.as_ref().map(resmap_json),
        "harvest": hv, "trapped": r.trapped,
    })
}

// ---------------------------------------------------------------- the job: batches of independent tasks

/// One independent piece of Buy next's work. A batch's tasks share nothing but the batch's towns and states (plain
/// data), so they run on any threads (natively) or Web Workers (the site), and their results come back in task order:
/// whatever runs them, the result is the serial one.
// a task is built once and sent once: the size of its largest variant (a row to rescore) costs nothing that matters
#[allow(clippy::large_enum_variant)]
#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum Task {
    /// The independent check (64 harvests) of a town at a launch: a point of a base state's climb.
    Check { town: usize, launch: Launch },
    /// The score's own runs at the launch a climb ended on.
    Eval { town: usize, launch: Launch },
    /// The pocket check (12 harvests) there.
    Pocket { town: usize, launch: Launch },
    /// One seed of the re-layout.
    Seed { town: usize, launch: Launch, seed: u32, iters: u64, movable: Option<Vec<i64>> },
    Upgrade { st: usize, ids: Vec<i64> },
    /// Every building of one type and level upgraded together (score_upgrade_all).
    UpgradeAll { st: usize, ids: Vec<i64> },
    /// "Buy N" of one resource tile kind (score_stack).
    Stack { st: usize, ty: String },
    /// Every tile of one kind replaced by another (score_replace_all), new at stored level `lvl`.
    ReplaceAll { st: usize, from: String, to: String, lvl: i64 },
    Build { st: usize, ty: String, dismantle: bool },
    Bare { st: usize, chunk: (i64, i64) },
    Bundle { st: usize, hid: i64, k: i64 },
    LandBuild { st: usize, chunk: (i64, i64), ty: String },
    Pick { st: usize, chunk: (i64, i64), opts: Vec<LandOpt> },
    Rescore { st: usize, row: BuyRow },
    Replace { st: usize, ids: Vec<i64>, ty: Option<String>, like: bool, reach: Option<i64> },
    /// A chunk's choice (Pick's result) filled with more buildings.
    Fill { st: usize, chunk: (i64, i64), row: BuyRow, res: Option<BuyResult>, types: Vec<String>, bare: Option<f64> },
    /// A house's next ability tier (score_level).
    Level { st: usize, house: i64 },
    /// The fast run's second pass: a row of the first scored closely (a plot of land filled with `types` too).
    Deep { st: usize, row: BuyRow, types: Vec<String> },
    /// Work ahead for a Deep (or, `rescore`, a Rescore) of the same row on another Web Worker: one slice (k of n) of its
    /// spots' screen, only for the Gatherer's Hut directions it works out (Done::aims), which the next batches carry to
    /// the task itself. Its own result is nothing.
    Warm { st: usize, row: BuyRow, types: Vec<String>, rescore: bool, k: u32, n: u32 },
    /// A Deep of a hut plot split in three where warm_on (fast_flow): its placement alone (then a Fill of it), and,
    /// between them, slice k of n of the fill's screens worked ahead (as Warm: only for the hut directions).
    DeepPlace { st: usize, row: BuyRow },
    WarmFill { st: usize, chunk: (i64, i64), row: BuyRow, res: Option<BuyResult>, types: Vec<String>, bare: Option<f64>, k: u32, n: u32 },
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub enum Out {
    Ev { v: f64, rates: IndexMap<String, f64>, sum: Arc<RelSum> },
    Trapped(i64),
    Seed { layout: Vec<[i64; 4]>, launch: Launch, secs: f64 },
    Scored(Option<ScoredD>),
    Land(Option<LandOpt>),
}

/// A task's result, the progress lines it ticked and its wall time.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Done {
    pub out: Out,
    pub ticks: Vec<String>,
    pub ms: f64,
    /// The Gatherer's Hut directions the task worked out (gatherer::aims_recorded): the job hands them on with its
    /// next batches, so the site's other Web Workers need not work them out again (a thread pool shares them anyway).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub aims: Vec<crate::gatherer::AimEntry>,
}

/// The tasks to run next, with the towns and states they refer to by index.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Batch {
    #[serde(with = "wire::towns")]
    pub towns: Vec<Arc<Town>>,
    pub states: Vec<Arc<State>>,
    pub tasks: Vec<Task>,
    /// The base's trapped harvests for these tasks (Fixed::with_pocket0 makes the trap limit of it: the same under
    /// the veto, none without).
    pub pocket0: i64,
    /// The fidelity (Fid::id; 0: the job's own), and the part of the run it belongs to (PHASES), for the progress shown.
    #[serde(default)]
    pub fid: u8,
    /// The hut directions the job's tasks have worked out so far (Done::aims), loaded before the tasks run.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub aims: Vec<crate::gatherer::AimEntry>,
    #[serde(default)]
    pub phase: String,
}

impl Batch {
    fn town(&mut self, t: &Arc<Town>) -> usize {
        match self.towns.iter().position(|x| Arc::ptr_eq(x, t)) {
            Some(i) => i,
            None => {
                self.towns.push(t.clone());
                self.towns.len() - 1
            }
        }
    }
    fn state(&mut self, s: &Arc<State>) -> usize {
        match self.states.iter().position(|x| Arc::ptr_eq(x, s)) {
            Some(i) => i,
            None => {
                self.states.push(s.clone());
                self.states.len() - 1
            }
        }
    }
}

/// Runs task `i` of a batch (`f`: the job's fixed context, Fixed::with_pocket0 of the batch).
impl Task {
    /// The task's kind and what it is about, for the profile (BXP_BUY_PROFILE).
    pub fn what(&self) -> String {
        match self {
            Task::Check { .. } => "check".into(),
            Task::Eval { .. } => "eval".into(),
            Task::Pocket { .. } => "pocket".into(),
            Task::Seed { seed, .. } => format!("seed {}", seed),
            Task::Upgrade { ids, .. } => format!("upgrade #{}", ids[0]),
            Task::UpgradeAll { ids, .. } => format!("upgrade all #{} ({})", ids[0], ids.len()),
            Task::Stack { ty, .. } => format!("stack {}", ty),
            Task::ReplaceAll { from, to, lvl, .. } => format!("replace all {} {} {}", from, to, lvl),
            Task::Build { ty, dismantle, .. } => format!("build {}{}", ty, if *dismantle { " (dismantle)" } else { "" }),
            Task::Bare { chunk, .. } => format!("bare {:?}", chunk),
            Task::Bundle { hid, k, .. } => format!("bundle #{} {}", hid, k),
            Task::LandBuild { chunk, ty, .. } => format!("land {:?} {}", chunk, ty),
            Task::Pick { chunk, .. } => format!("pick {:?}", chunk),
            Task::Rescore { row, .. } => format!("rescore {}", row.key),
            Task::Replace { ids, ty, like, reach, .. } => format!(
                "{} #{} {}{}",
                if reach.is_some() { "swap" } else { "replace" },
                ids[0],
                ty.as_deref().unwrap_or("none"),
                if *like { " (like)" } else { "" }
            ),
            Task::Fill { chunk, .. } => format!("fill {:?}", chunk),
            Task::Level { house, .. } => format!("level #{}", house),
            Task::Deep { row, .. } => format!("deep {}", row.key),
            Task::Warm { row, k, n, .. } => format!("warm {} {}/{}", row.key, k + 1, n),
            Task::DeepPlace { row, .. } => format!("deep-place {}", row.key),
            Task::WarmFill { chunk, k, n, .. } => format!("warm-fill {:?} {}/{}", chunk, k + 1, n),
        }
    }

    /// What the task is about, in the page's words (a purchase's name; "" for the rest).
    pub fn label(&self, gd: &GameData) -> String {
        match self {
            Task::Deep { row, .. } | Task::Rescore { row, .. } | Task::DeepPlace { row, .. } => row.label.clone().unwrap_or_default(),
            Task::Build { ty, .. } => format!("Build {}", bname(gd, ty)),
            Task::Bare { chunk, .. } | Task::Pick { chunk, .. } | Task::Fill { chunk, .. } => format!("Land ({},{})", chunk.0, chunk.1),
            Task::LandBuild { chunk, ty, .. } => format!("{} on land ({},{})", bname(gd, ty), chunk.0, chunk.1),
            Task::Replace { ids, ty, .. } => {
                format!("Replace #{}{}", ids[0], ty.as_deref().map(|t| format!(" with {}", bname(gd, t))).unwrap_or_default())
            }
            Task::Upgrade { ids, .. } => format!("Upgrade #{}", ids[0]),
            Task::UpgradeAll { ids, .. } => format!("Upgrade all {} like #{}", ids.len(), ids[0]),
            Task::Stack { ty, .. } => format!("Buy several {}", plural(&bname(gd, ty))),
            Task::ReplaceAll { from, to, .. } => format!("Replace all {} with {}", plural(&bname(gd, from)), plural(&bname(gd, to))),
            Task::Bundle { hid, .. } => format!("Upgrade #{} and its tiles", hid),
            Task::Level { house, .. } => format!("House #{}'s next ability tier", house),
            _ => String::new(),
        }
    }

    /// Whether the task scores one purchase (the page counts these).
    pub fn is_purchase(&self) -> bool {
        matches!(
            self,
            Task::Upgrade { .. } | Task::UpgradeAll { .. } | Task::Stack { .. } | Task::ReplaceAll { .. } | Task::Build { .. } | Task::Bare { .. } | Task::Bundle { .. } | Task::LandBuild { .. }
                | Task::Replace { .. } | Task::Level { .. } | Task::Deep { .. } | Task::DeepPlace { .. }
        )
    }

    /// About how much simulating the task is, in harvests (for the time left shown; the measured speed scales it).
    pub fn weight(&self, fid: u8) -> f64 {
        let q = |a: f64, b: f64| match fid {
            1 => a,
            2 => a + (CHECK_RUNS - QUICK.check_runs) as f64,
            _ => b,
        };
        match self {
            Task::Check { .. } => q(32.0, 64.0),
            Task::Eval { .. } => 12.0,
            Task::Pocket { .. } => 16.0,
            Task::Seed { iters, .. } => *iters as f64 * 0.8,
            Task::Upgrade { .. } | Task::UpgradeAll { .. } | Task::Level { .. } | Task::Bare { .. } => q(32.0, 240.0),
            Task::Build { .. } | Task::LandBuild { .. } => q(64.0, 900.0),
            Task::Stack { .. } => q(64.0, 1200.0),
            Task::ReplaceAll { .. } => q(32.0, 500.0),
            Task::Bundle { k, .. } => q(64.0, 900.0) * (*k).max(1) as f64,
            Task::Replace { .. } => q(32.0, 500.0),
            Task::Pick { .. } => q(1.0, 40.0),
            Task::Fill { .. } => q(1.0, 900.0),
            Task::Rescore { row, .. } | Task::Deep { row, .. } | Task::DeepPlace { row, .. } => {
                let w = match row.kind.as_str() {
                    "upgrade" | "level" => (32.0, 240.0),
                    "replace" => (32.0, 400.0),
                    "land" => (64.0, 900.0),
                    _ => (64.0, 520.0),
                };
                q(w.0, w.1)
            }
            Task::Warm { n, .. } | Task::WarmFill { n, .. } => q(64.0, 900.0) / (*n).max(1) as f64,
        }
    }

    /// The result of a task that was stopped for taking too long (the page's watchdog): its purchase is left out, or
    /// nothing is found; the run goes on.
    pub fn skipped(&self, b: &Batch, gd: &GameData) -> Done {
        let low = || Out::Ev { v: SKIPPED_V, rates: IndexMap::new(), sum: Arc::new(RelSum::default()) };
        let out = match self {
            Task::Check { .. } | Task::Eval { .. } => low(),
            Task::Pocket { .. } => Out::Trapped(NO_TRAP_LIMIT),
            Task::Seed { town, launch, .. } => Out::Seed {
                layout: layout_of(&b.towns[*town]).iter().map(|x| [x.id, x.x, x.y, x.rot.rem_euclid(4)]).collect(),
                launch: launch.clone(),
                secs: 0.0,
            },
            Task::Build { ty, dismantle, .. } => {
                let row = BuyRow {
                    key: format!("build:{}{}", ty, if *dismantle { ":dismantle" } else { "" }),
                    kind: "build".into(),
                    ty: Some(ty.clone()),
                    name: gd.name_of(ty),
                    label: Some(self.label(gd)),
                    skip: Some(TOO_LONG.into()),
                    ..Default::default()
                };
                Out::Scored(Some((row, None)))
            }
            Task::Bare { .. } | Task::LandBuild { .. } => Out::Land(None),
            Task::Pick { opts, .. } => Out::Scored(opts.first().map(|o| (BuyRow { skip: Some(TOO_LONG.into()), ..o.row.clone() }, None))),
            Task::Fill { row, res, .. } => Out::Scored(Some((row.clone(), res.clone()))),
            Task::Upgrade { .. } | Task::UpgradeAll { .. } | Task::Stack { .. } | Task::ReplaceAll { .. } | Task::Bundle { .. } | Task::Replace { .. } | Task::Level { .. } | Task::Rescore { .. }
            | Task::Deep { .. } | Task::Warm { .. } | Task::DeepPlace { .. } | Task::WarmFill { .. } => Out::Scored(None),
        };
        Done { out, ticks: Vec::new(), ms: 0.0, aims: Vec::new() }
    }
}

/// The value of a check that was stopped (Task::skipped): below any town's, so it is never chosen.
const SKIPPED_V: f64 = -1e18;
/// A row's skip when its simulation was stopped (Task::skipped).
pub const TOO_LONG: &str = "its simulation took too long and was stopped";


pub fn run_task(f: &Fixed, b: &Batch, i: usize) -> Done {
    let fq = match b.fid {
        1 => Some(f.with_fid(QUICK)),
        2 => Some(f.with_fid(STEP)),
        _ => None,
    };
    let g = G::new(fq.as_ref().unwrap_or(f));
    let t0 = now_ms();
    crate::gatherer::aims_preload(&b.aims);
    let ev = |e: Ev| Out::Ev { v: e.v, rates: e.rates, sum: RelSum::of(&e.rel) };
    let (out, aims) = crate::gatherer::aims_recorded(|| match &b.tasks[i] {
        Task::Check { town, launch } => ev(check(&g, &Vs::of(b.towns[*town].clone()), launch)),
        Task::Eval { town, launch } => ev(evaluate(&g, &Vs::of(b.towns[*town].clone()), launch)),
        Task::Pocket { town, launch } => Out::Trapped(pocket(&g, &Vs::of(b.towns[*town].clone()), launch)),
        Task::Seed { town, launch, seed, iters, movable } => {
            let (layout, launch) = relayout_seed(&g, &b.towns[*town], launch, *seed, *iters, movable.as_deref());
            Out::Seed { layout, launch, secs: (now_ms() - t0) / 1000.0 }
        }
        Task::Upgrade { st, ids } => Out::Scored(score_upgrade(&g, &b.states[*st], ids).map(done)),
        Task::UpgradeAll { st, ids } => Out::Scored(score_upgrade_all(&g, &b.states[*st], ids).map(done)),
        Task::Stack { st, ty } => Out::Scored(score_stack(&g, &b.states[*st], ty).map(done)),
        Task::ReplaceAll { st, from, to, lvl } => Out::Scored(score_replace_all(&g, &b.states[*st], from, to, *lvl).map(done)),
        Task::Build { st, ty, dismantle } => Out::Scored(score_build(&g, &b.states[*st], ty, None, *dismantle, None, true).map(|x| done((x.0, x.1)))),
        Task::Bare { st, chunk } => {
            let (row, res) = score_land_bare(&g, &b.states[*st], *chunk, false);
            Out::Land(res.map(|r| LandOpt { row, res: r.done(), alts: Vec::new() }))
        }
        Task::Bundle { st, hid, k } => Out::Scored(score_bundle(&g, &b.states[*st], *hid, *k).map(done)),
        Task::LandBuild { st, chunk, ty } => Out::Land(land_build(&g, &b.states[*st], *chunk, ty)),
        Task::Pick { st, chunk, opts } => Out::Scored(Some(done(land_pick(&g, &b.states[*st], *chunk, opts)))),
        Task::Rescore { st, row } => Out::Scored(rescore(&g, &b.states[*st], row).map(done)),
        Task::Replace { st, ids, ty, like, reach } => Out::Scored(or_upgrade(&g, &b.states[*st], score_replace(&g, &b.states[*st], ids, ty.as_deref(), *like, *reach)).map(done)),
        Task::Fill { st, chunk, row, res, types, bare } => {
            Out::Scored(Some(done(score_land_fill(&g, &b.states[*st], *chunk, row.clone(), res.as_ref().map(|r| r.res()), types, *bare))))
        }
        Task::Level { st, house } => Out::Scored(score_level(&g, &b.states[*st], *house).map(done)),
        Task::Deep { st, row, types } => Out::Scored(score_deep(&g, &b.states[*st], row, types).map(done)),
        Task::Warm { st, row, types, rescore: rs, k, n } => {
            WARM.with(|w| w.set(Some((*k as usize, (*n).max(1) as usize))));
            let st = &b.states[*st];
            let _ = if *rs { rescore(&g, st, row) } else { score_deep(&g, st, row, types) };
            WARM.with(|w| w.set(None));
            Out::Scored(None)
        }
        Task::DeepPlace { st, row } => Out::Scored(score_deep_place(&g, &b.states[*st], row).map(done)),
        Task::WarmFill { st, chunk, row, res, types, bare, k, n } => {
            WARM.with(|w| w.set(Some((*k as usize, (*n).max(1) as usize))));
            let _ = score_land_fill(&g, &b.states[*st], *chunk, row.clone(), res.as_ref().map(|r| r.res()), types, *bare);
            WARM.with(|w| w.set(None));
            Out::Scored(None)
        }
    });
    let ticks = g.ticks.take();
    Done { out, ticks, ms: now_ms() - t0, aims }
}

impl Fixed {
    /// The trap limit for candidates: the base's trapped harvests under the veto, else none.
    pub fn with_pocket0(&self, pocket0: i64) -> Fixed {
        Fixed { pocket0: self.limit_of(pocket0), trapped0: pocket0, ..self.clone() }
    }
    fn with_fid(&self, fid: Fid) -> Fixed {
        Fixed { fid, ..self.clone() }
    }
    fn limit_of(&self, trapped: i64) -> i64 {
        if self.trap_veto {
            trapped
        } else {
            NO_TRAP_LIMIT
        }
    }
}

/// Whether run_batch may give the re-layout's seeds OS threads of their own (false: a caller that caps the threads,
/// bxp buy-next --jobs: the seeds' own threads would come on top of its pool's).
pub static SEED_THREADS: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(true);

/// Runs a batch: every task on rayon's threads with the `parallel` feature (each task alone on one thread, results in
/// task order), else one after the other.
pub fn run_batch(f: &Fixed, b: &Batch) -> Vec<Done> {
    let f = f.with_pocket0(b.pocket0);
    #[cfg(feature = "parallel")]
    {
        use rayon::prelude::*;
        // the re-layout's seeds (long, one thread each) on threads of their own, out of rayon's pool: a pool thread
        // that waits on a nested join (a placement's spots) runs other queued work meanwhile, and a seed taken up that
        // way would hold its own task back for the seed's whole length
        // (only when the pool has a thread for each, and not under --jobs, which caps the threads: SEED_THREADS)
        if b.tasks.len() > 1
            && SEED_THREADS.load(std::sync::atomic::Ordering::Relaxed)
            && rayon::current_num_threads() >= b.tasks.len()
            && b.tasks.iter().all(|t| matches!(t, Task::Seed { .. }))
        {
            let f = &f;
            return std::thread::scope(|ts| {
                let hs: Vec<_> = (0..b.tasks.len()).map(|i| ts.spawn(move || run_task(f, b, i))).collect();
                hs.into_iter().map(|h| h.join().expect("buy next: a re-layout seed thread failed")).collect()
            });
        }
        (0..b.tasks.len()).into_par_iter().with_max_len(1).map(|i| run_task(&f, b, i)).collect()
    }
    #[cfg(not(feature = "parallel"))]
    {
        (0..b.tasks.len()).map(|i| run_task(&f, b, i)).collect()
    }
}

/// Between the flow and whoever runs its batches.
#[derive(Default)]
struct Chan {
    /// Batches handed out and not yet taken by the driver (several when parts of the flow wait at once: join2).
    pending: RefCell<Vec<(u64, Batch)>>,
    /// Results back from the driver, by batch.
    done: RefCell<FxHashMap<u64, Vec<Done>>>,
    next: Cell<u64>,
    log: RefCell<Vec<String>>,
    /// The fast run's estimate of the work still to be handed out after the batches out now (in Task::weight's harvests).
    ahead: Cell<f64>,
    /// Purchases the fast run's first pass will score in all, as far as it is known.
    purchases: Cell<usize>,
    /// The ranking so far (BuyJob::so_far).
    so: RefCell<SoFar>,
    /// The hut directions the tasks have worked out (Done::aims; each once), for the batches handed out after.
    aims: RefCell<(Vec<crate::gatherer::AimEntry>, FxHashSet<String>)>,
}

/// The fast run's rows as they are scored: the base each is measured against and, once the second pass is done, the
/// whole final list.
#[derive(Default)]
struct SoFar {
    rough_base: Option<Arc<State>>,
    base: Option<Arc<State>>,
    rows: IndexMap<String, ScoredD>,
    whole: Option<(Vec<BuyRow>, IndexMap<String, BuyResult>)>,
    /// Hand aim's first answer while the rest are checked closely (fast_flow).
    first: Option<First>,
}

/// The first answer of a hand-aim fast run (the best FAST_MAX checked closely, its order) and the other rows' close
/// checks as they end, by the rough row's key.
struct First {
    rows: Vec<BuyRow>,
    results: IndexMap<String, BuyResult>,
    order: Vec<BuyStep>,
    total: usize,
    checked: IndexMap<String, ScoredD>,
    /// A close check's row key -> the rough row's it stands for (a placed plot's key, for its fill).
    alias: FxHashMap<String, String>,
}

impl Chan {
    fn log(&self, m: String) {
        self.log.borrow_mut().push(m);
    }
}

struct Wait<'a>(&'a Chan, u64);

impl Future for Wait<'_> {
    type Output = Vec<Done>;
    fn poll(self: Pin<&mut Self>, _: &mut Context<'_>) -> Poll<Vec<Done>> {
        match self.0.done.borrow_mut().remove(&self.1) {
            Some(d) => Poll::Ready(d),
            None => Poll::Pending,
        }
    }
}

/// run with g's pocket0 (the base's trapped harvests: under the trap veto candidates may trap no more) and fidelity.
async fn run_p(ch: &Chan, mut b: Batch, g: &G<'_>, phase: &str) -> Vec<Out> {
    b.pocket0 = g.trapped0;
    b.fid = g.fid.id;
    b.phase = phase.into();
    run(ch, b).await
}

/// Hands the batch to the driver and waits for its results (in task order).
async fn run(ch: &Chan, b: Batch) -> Vec<Out> {
    if b.tasks.is_empty() {
        return Vec::new();
    }
    let n = b.tasks.len();
    let id = ch.next.get();
    ch.next.set(id + 1);
    let mut b = b;
    b.aims = ch.aims.borrow().0.clone();
    ch.pending.borrow_mut().push((id, b));
    let d = Wait(ch, id).await;
    assert_eq!(d.len(), n, "buy next: a batch came back with {} results for {} tasks", d.len(), n);
    {
        let mut a = ch.aims.borrow_mut();
        for e in d.iter().flat_map(|d| d.aims.iter()) {
            if a.0.len() < AIMS_MAX && a.1.insert(e.0.clone()) {
                a.0.push(e.clone());
            }
        }
    }
    d.into_iter().map(|d| d.out).collect()
}

/// The most hut directions a batch carries (Batch::aims; about 60 bytes each).
const AIMS_MAX: usize = 20_000;

/// Both futures, polled in turn until both are done (so both can have a batch out at once).
async fn join2<A, B>(a: impl Future<Output = A>, b: impl Future<Output = B>) -> (A, B) {
    let (mut a, mut b) = (Box::pin(a), Box::pin(b));
    let (mut ra, mut rb) = (None, None);
    std::future::poll_fn(move |cx| {
        if ra.is_none() {
            if let Poll::Ready(v) = a.as_mut().poll(cx) {
                ra = Some(v);
            }
        }
        if rb.is_none() {
            if let Poll::Ready(v) = b.as_mut().poll(cx) {
                rb = Some(v);
            }
        }
        if ra.is_some() && rb.is_some() {
            Poll::Ready((ra.take().unwrap(), rb.take().unwrap()))
        } else {
            Poll::Pending
        }
    })
    .await
}

type EvD = (f64, IndexMap<String, f64>, Arc<RelSum>);

fn ev_of(o: Out) -> EvD {
    match o {
        Out::Ev { v, rates, sum } => (v, rates, sum),
        _ => panic!("buy next: a check task gave another kind of result"),
    }
}

fn scored_of(o: Out) -> Option<ScoredD> {
    match o {
        Out::Scored(x) => x,
        _ => panic!("buy next: a candidate task gave another kind of result"),
    }
}

fn land_of(o: Out) -> Option<LandOpt> {
    match o {
        Out::Land(x) => x,
        _ => panic!("buy next: a land task gave another kind of result"),
    }
}

/// buy_next.base_state of every town at once: each launch climbed by the check on the tune grid (CLIMB_ROUNDS at
/// most, until no grid neighbour is better), the climbs' grid points in one batch per round; then the score's own runs
/// and the pocket check at the launch each climb ended on. The same as base_state in one thread (a climb's centre after
/// its first round is the launch it already checked, so it is not checked again).
async fn base_states(ch: &Chan, starts: Vec<(Arc<Town>, Launch)>, rounds: usize, phase: &str) -> Vec<State> {
    struct Climb {
        town: Arc<Town>,
        pts: Vec<Launch>,
        best: Option<(Launch, EvD)>,
        rounds: usize,
        done: bool,
    }
    let mut cl: Vec<Climb> = starts.into_iter().map(|(t, l)| Climb { pts: grid(&t, &l), town: t, best: None, rounds: 0, done: false }).collect();
    loop {
        let mut b = Batch::default();
        let mut idx = Vec::new();
        for (ci, c) in cl.iter().enumerate() {
            if c.done {
                continue;
            }
            let ti = b.town(&c.town);
            let from = if c.best.is_some() { 1 } else { 0 };
            for ln in &c.pts[from..] {
                b.tasks.push(Task::Check { town: ti, launch: ln.clone() });
            }
            idx.push(ci);
        }
        if idx.is_empty() {
            break;
        }
        b.phase = phase.into();
        let mut outs = run(ch, b).await.into_iter();
        for ci in idx {
            let c = &mut cl[ci];
            let mut best = match c.best.clone() {
                Some(b) => b,
                None => (c.pts[0].clone(), ev_of(outs.next().unwrap())),
            };
            let first = c.best.is_none();
            for ln in &c.pts[1..] {
                let e = ev_of(outs.next().unwrap());
                if e.0 > best.1 .0 {
                    best = (ln.clone(), e);
                }
            }
            c.rounds += 1;
            let improved = first || best.1 .0 > c.best.as_ref().unwrap().1 .0;
            if improved {
                c.pts = grid(&c.town, &best.0);
                c.best = Some(best);
            }
            if !improved || c.rounds >= rounds {
                c.done = true;
            }
        }
    }
    let mut b = Batch::default();
    for c in &cl {
        let ti = b.town(&c.town);
        let ln = c.best.as_ref().unwrap().0.clone();
        b.tasks.push(Task::Eval { town: ti, launch: ln.clone() });
        b.tasks.push(Task::Pocket { town: ti, launch: ln });
    }
    b.phase = phase.into();
    let mut outs = run(ch, b).await.into_iter();
    cl.into_iter()
        .map(|c| {
            let (launch, (check, check_rates, sum)) = c.best.unwrap();
            let (value, rates, _) = ev_of(outs.next().unwrap());
            let trapped = match outs.next().unwrap() {
                Out::Trapped(t) => t,
                _ => panic!("buy next: a pocket task gave another kind of result"),
            };
            State { town: c.town, launch, value, rates, trapped, check, check_rates, sum }
        })
        .collect()
}

/// buy_next.candidates: every candidate scored against st, in three batches (as tools/buy_next.py's three rounds):
/// upgrades, new buildings, bare land and harvester bundles; then what needs their results (a new building by
/// dismantling when it found no room, the best new buildings on each chunk of land); then each chunk's choice among
/// its options (its pocket checks). The rows come out in the serial order.
async fn candidates(ch: &Chan, g: &G<'_>, st: &Arc<State>, log: &dyn Fn(String)) -> (Vec<BuyRow>, IndexMap<String, BuyResult>) {
    let vs = &st.town;
    let t0 = now_ms();
    let owned = owned_blueprints(vs);
    let kinds: Vec<Option<Kind>> = owned.iter().map(|t| if g.gd.bdef(t).is_some() { build_kind(g, vs, t) } else { None }).collect();
    let econ: Vec<String> =
        owned.iter().zip(&kinds).filter(|(_, k)| matches!(k, Some(Kind::Econ) | Some(Kind::House))).map(|(t, _)| t.clone()).collect();
    let chunks = buyable_chunks(vs);
    let bund: Vec<(i64, i64)> =
        harvesters(g, st).iter().filter(|h| h.saturated).flat_map(|h| (1..=TILE_BUNDLE).chain(std::iter::once(0)).map(move |k| (h.id, k))).collect();
    let ups = upgrade_groups(g, vs);
    let alls = upgrade_all_groups(g, vs);
    let reps = if g.replace { replace_tasks(g, st) } else { Vec::new() };
    // the slowest kinds first
    let mut b = Batch::default();
    let si = b.state(st);
    for t in &econ {
        b.tasks.push(Task::Build { st: si, ty: t.clone(), dismantle: false });
    }
    for c in &chunks {
        b.tasks.push(Task::Bare { st: si, chunk: *c });
    }
    // the rest, at once with them (land waits on the new buildings only)
    let mut b2 = Batch::default();
    let si2 = b2.state(st);
    for (hid, k) in &bund {
        b2.tasks.push(Task::Bundle { st: si2, hid: *hid, k: *k });
    }
    for (ids, t, like, reach) in &reps {
        b2.tasks.push(Task::Replace { st: si2, ids: ids.clone(), ty: t.clone(), like: *like, reach: *reach });
    }
    for ids in &ups {
        b2.tasks.push(Task::Upgrade { st: si2, ids: ids.clone() });
    }
    for ids in &alls {
        b2.tasks.push(Task::UpgradeAll { st: si2, ids: ids.clone() });
    }
    // "Buy N" of each resource tile kind owned
    let stacks: Vec<String> = if g.stacks { resource_tile_types(g, vs) } else { Vec::new() };
    for t in &stacks {
        b2.tasks.push(Task::Stack { st: si2, ty: t.clone() });
    }
    // "Replace all" of the three pairs, new and at the top level (resource tiles' upgrades are instant)
    let rall: Vec<(String, String, i64)> = if g.replace {
        REPLACE_ALL
            .iter()
            .filter(|(f, _)| vs.buildings.iter().any(|b| b.ty == *f && b.state == "kNormal"))
            .flat_map(|(f, t)| {
                let top = max_lvl(&g.gd, t, 99);
                std::iter::once(0).chain((top > 0).then_some(top)).map(move |l| (f.to_string(), t.to_string(), l))
            })
            .collect()
    } else {
        Vec::new()
    };
    for (f, t, l) in &rall {
        b2.tasks.push(Task::ReplaceAll { st: si2, from: f.clone(), to: t.clone(), lvl: *l });
    }
    // each built house whose resident is below its top ability tier (score_level)
    let houses: Vec<i64> = if g.levels {
        let mut v: Vec<&TownBuilding> = vs
            .buildings
            .iter()
            .filter(|sb| {
                sb.state == "kNormal"
                    && g.gd.bdef(&sb.ty).and_then(|d| d.houses_char.as_deref()).map(|ch| {
                        vs.chars.iter().any(|c| c.ty == ch && crate::town::truthy(&c.unlocked) && c.lvl.map(|l| (tier_of(Some(l)) as usize) < HOUSE_TIER_LVLS.len()).unwrap_or(false))
                    }) == Some(true)
            })
            .collect();
        v.sort_by_key(|sb| sb.id);
        v.into_iter().map(|sb| sb.id).collect()
    } else {
        Vec::new()
    };
    for h in &houses {
        b2.tasks.push(Task::Level { st: si2, house: *h });
    }
    let n1 = b.tasks.len() + b2.tasks.len();
    let land_n = |n: usize| ch.purchases.set(n1 + n);
    land_n(chunks.len() * BUNDLE_TYPES.min(econ.len()));
    let no_room = |r: &BuyRow| r.skip.as_deref().map(|s| s.starts_with("no room")).unwrap_or(false);
    let ((builds, dismantled, picked), outs2) = join2(
        async {
            let mut outs = run_p(ch, b, g, "score").await.into_iter();
            let builds: Vec<ScoredD> = econ.iter().map(|_| scored_of(outs.next().unwrap()).unwrap()).collect();
            // a plot whose bare score was stopped (Task::skipped) is left out
            let plots: Vec<((i64, i64), LandOpt)> = chunks.iter().filter_map(|c| land_of(outs.next().unwrap()).map(|o| (*c, o))).collect();
            let mut ranked_b: Vec<(usize, &BuyRow)> = builds.iter().map(|x| &x.0).filter(|r| r.gain_h.is_some()).enumerate().collect();
            ranked_b.sort_by(|a, b| {
                let d = b.1.gain_h.unwrap() - a.1.gain_h.unwrap();
                if d != 0.0 && !d.is_nan() {
                    d.partial_cmp(&0.0).unwrap()
                } else {
                    a.0.cmp(&b.0)
                }
            });
            let mut bundle: Vec<String> = ranked_b.iter().take(BUNDLE_TYPES).map(|(_, r)| r.ty.clone().unwrap()).collect();
            for (r, _) in &builds {
                if no_room(r) && !bundle.contains(r.ty.as_ref().unwrap()) {
                    bundle.push(r.ty.clone().unwrap());
                }
            }
            let dis: Vec<String> = builds.iter().filter(|x| no_room(&x.0)).map(|x| x.0.ty.clone().unwrap()).collect();
            land_n(dis.len() + plots.len() * bundle.len());
            let mut b = Batch::default();
            let si = b.state(st);
            for t in &dis {
                b.tasks.push(Task::Build { st: si, ty: t.clone(), dismantle: true });
            }
            for (c, _) in &plots {
                for t in &bundle {
                    b.tasks.push(Task::LandBuild { st: si, chunk: *c, ty: t.clone() });
                }
            }
            let mut outs = run_p(ch, b, g, "score").await.into_iter();
            let dismantled: FxHashMap<String, Option<ScoredD>> = dis.iter().map(|t| (t.clone(), scored_of(outs.next().unwrap()))).collect();
            let mut b = Batch::default();
            let si = b.state(st);
            for (c, bare) in &plots {
                let mut opts = vec![bare.clone()];
                for _ in &bundle {
                    if let Some(o) = land_of(outs.next().unwrap()) {
                        opts.push(o);
                    }
                }
                b.tasks.push(Task::Pick { st: si, chunk: *c, opts });
            }
            let picked: Vec<ScoredD> = run_p(ch, b, g, "score").await.into_iter().map(|o| scored_of(o).unwrap()).collect();
            if g.fid.fill_max <= 1 {
                return (builds, dismantled, picked);
            }
            // each plot filled, from its best single building on (buy_next.score_land_fill)
            let ftypes = fill_types(g, vs, &bundle);
            let mut b = Batch::default();
            let si = b.state(st);
            for ((c, bare), (row, res)) in plots.iter().zip(picked) {
                b.tasks.push(Task::Fill { st: si, chunk: *c, row, res, types: ftypes.clone(), bare: bare.row.gain_h });
            }
            let picked: Vec<ScoredD> = run_p(ch, b, g, "score").await.into_iter().map(|o| scored_of(o).unwrap()).collect();
            (builds, dismantled, picked)
        },
        async { run_p(ch, b2, g, "score").await },
    )
    .await;
    let mut outs = outs2.into_iter();
    let bundled: Vec<Option<ScoredD>> = bund.iter().map(|_| scored_of(outs.next().unwrap())).collect();
    let replaced: Vec<Option<ScoredD>> = reps.iter().map(|_| scored_of(outs.next().unwrap())).collect();
    let upgraded: Vec<Option<ScoredD>> = ups.iter().map(|_| scored_of(outs.next().unwrap())).collect();
    let upgraded_all: Vec<Option<ScoredD>> = alls.iter().map(|_| scored_of(outs.next().unwrap())).collect();
    let stacked: Vec<Option<ScoredD>> = stacks.iter().map(|_| scored_of(outs.next().unwrap())).collect();
    let replaced_all: Vec<Option<ScoredD>> = rall.iter().map(|_| scored_of(outs.next().unwrap())).collect();
    let leveled: Vec<Option<ScoredD>> = houses.iter().map(|_| scored_of(outs.next().unwrap())).collect();
    log(format!(
        "  upgrades ({} lines), new buildings, land, harvester bundles, replacements scored ({:.1} s, {} tasks and land)",
        ups.len(),
        (now_ms() - t0) / 1000.0,
        n1
    ));

    let mut rows: Vec<BuyRow> = Vec::new();
    let mut results: IndexMap<String, BuyResult> = IndexMap::new();
    let mut add = |rows: &mut Vec<BuyRow>, x: Option<ScoredD>| {
        if let Some((r, res)) = x {
            if let Some(res) = res {
                results.insert(r.key.clone(), res);
            }
            rows.push(r);
        }
    };
    // then the "upgrade all" rows (score_upgrade_all)
    for x in upgraded.into_iter().chain(upgraded_all).chain(stacked) {
        add(&mut rows, x);
    }
    let mut bi = builds.into_iter();
    for (t, k) in owned.iter().zip(&kinds) {
        match k {
            Some(Kind::Econ) | Some(Kind::House) => {
                let x = bi.next().unwrap();
                let nr = no_room(&x.0);
                add(&mut rows, Some(x));
                if nr {
                    add(&mut rows, dismantled[t].clone());
                }
            }
            Some(Kind::Other) => {
                rows.push(BuyRow {
                    key: format!("build:{}", t),
                    kind: "build".into(),
                    ty: Some(t.clone()),
                    name: g.gd.name_of(t),
                    cost: build_cost(&g.gd, t),
                    unlock: Some(false),
                    unvalued: Some(true),
                    text: Some(card_text(&g.gd, t, 0)),
                    label: Some(format!("Build {}", bname(&g.gd, t))),
                    ..Default::default()
                });
            }
            None => {}
        }
    }
    for x in picked {
        add(&mut rows, Some(x));
    }
    for x in bundled {
        add(&mut rows, x);
    }
    // a swap scored on the same tile with the same result as a replacement row (or an earlier swap, of another
    // harvester's reach) is that row: kept once (the replacement, else the first swap)
    let same = |r: &BuyRow| (r.dismantles.clone(), r.places.clone(), r.ty.clone(), r.level);
    let mut seen: Vec<_> = replaced.iter().flatten().filter(|x| x.0.reach.is_none()).map(|x| same(&x.0)).collect();
    for x in replaced {
        if let Some(y) = x.as_ref().filter(|y| y.0.reach.is_some()) {
            let k = same(&y.0);
            if seen.contains(&k) {
                continue;
            }
            seen.push(k);
        }
        // the same tiles' upgrade, better than several replacements of them (or all of their type and level: that
        // group's "upgrade all" row)
        let same_up = |y: &ScoredD, r: &BuyRow| {
            r.key == y.0.key || (r.key.starts_with("upgrade-all:") && y.0.upgraded.as_ref().is_some_and(|u| {
                let (mut a, mut b) = (u.clone(), r.ids.clone().unwrap_or_default());
                a.sort();
                b.sort();
                a == b
            }))
        };
        if x.as_ref().is_some_and(|y| rows.iter().any(|r| same_up(y, r))) {
            continue;
        }
        add(&mut rows, x);
    }
    for x in replaced_all {
        add(&mut rows, x);
    }
    for x in leveled {
        add(&mut rows, x);
    }
    finish_rows(g, st, rows.iter_mut());
    (rows, results)
}

/// What fills a plot: the best new buildings and every resource tile type.
fn fill_types(g: &G, vs: &Town, bundle: &[String]) -> Vec<String> {
    let mut v: Vec<String> = Vec::new();
    for t in bundle.iter().cloned().chain(resource_tile_types(g, vs)) {
        if !v.contains(&t) {
            v.push(t);
        }
    }
    v
}

/// Each row's affordability (from st's stock and income) and its why.
fn finish_rows<'r>(g: &G, st: &State, rows: impl Iterator<Item = &'r mut BuyRow>) {
    let stock: IndexMap<String, f64> = st.town.resources.clone();
    let inc = income(g, &st.check_rates);
    let hv: FxHashMap<i64, Harvester> = harvesters(g, st).into_iter().map(|h| (h.id, h)).collect();
    for r in rows {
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
        if r.key.starts_with("upgrade-all:") {
            r.afford_count = if ok { None } else { afford_count(r, &stock) };
        }
        if let (Some(t), Some(series)) = (r.ty.clone(), r.series.as_mut()) {
            for s in series.iter_mut() {
                let (ok, n, _, _) = afford(g, &s.cost, &stock, &inc);
                s.afford_now = ok;
                s.afford_harvests = n;
            }
            let fit = r.places.as_ref().map(|p| p.len()).unwrap_or(0);
            // how many builds the stock pays for (whole units, as the game counts them), at most the spots
            let one = build_cost(&g.gd, &t);
            let k = one
                .iter()
                .filter(|(_, a)| **a > 0.0)
                .map(|(r, a)| (((stock.get(r).copied().unwrap_or(0.0) + 1e-9).floor() + 1e-6) / a).floor().max(0.0) as usize)
                .min()
                .unwrap_or(fit);
            r.afford_count = Some(k.min(fit));
        }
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
}

/// Re-laid with the purchase: a purchase that pays only once the town is arranged around it (a Forest a wood harvester
/// is moved next to, a Farm among wheat, a land plot filled) is scored on today's layout as if nothing else moved. The
/// chosen candidates (RELAID_TOP ranked, and every new building or land plot within RELAID_MARGIN of the base value
/// below zero, RELAID_MAX in all) are searched again around what they add or upgrade: the buildings within
/// RELAID_RADIUS tiles move, the rest and the launch stay (RELAID_SEEDS x RELAID_ITERS trial moves, on every core), and
/// so is the base over the same buildings with the same seeds. Each re-laid town is checked (64 harvests) and its
/// pockets (12) at its start's launch; it counts when it traps a worker in no more harvests and leaves no more dead
/// tiles than where it started, and beats it. The gain after re-layout = the best of the purchase's town and its
/// re-layouts - the best layout the base reaches without it that moves only buildings the purchase's search may move:
/// the base, its re-layouts over each candidate's region, and each purchase's re-layout with the purchase taken away
/// again (the control; not for land, whose cells the base does not own). A re-layout the base would gain anyway is no
/// purchase's gain, and one region's lucky seed counts for every purchase whose region holds it. On a land plot its
/// cells are searched too (the buildings near it may move onto it). Rows get gain_now_h (today's layout), gain_h and the payback from the re-laid gain; a
/// purchase whose re-layout wins takes that town (the order goes on from it), its moves and its new building's place.
async fn relaid(ch: &Chan, g: &G<'_>, st: &Arc<State>, rows: &mut [BuyRow], results: &mut IndexMap<String, BuyResult>, o: Relaid) {
    let t0 = now_ms();
    let seeds = &RELAID_SEEDS[..o.seeds];
    let margin = RELAID_MARGIN * st.check.abs();
    let has = |r: &BuyRow| r.rough != Some(true) && results.get(&r.key).map(|x| x.check.is_some() && x.sum.is_some()).unwrap_or(false);
    // a row that dismantles (a replacement or a swap, #101) keeps today's gain: its control (the purchase taken out) would
    // keep the dismantle, a town the base cannot reach without buying
    // nor a "Buy N" row: its N is the player's, each N a town of its own
    let dis = |r: &BuyRow| r.dismantles() || r.dismantles.as_ref().is_some_and(|d| !d.is_empty()) || r.kind == "stack";
    let mut sel: Vec<usize> = ranked_idx(rows, false).into_iter().filter(|&i| has(&rows[i]) && !dis(&rows[i])).take(o.top).collect();
    let mut more: Vec<usize> = (0..rows.len())
        .filter(|&i| {
            let r = &rows[i];
            matches!(r.kind.as_str(), "build" | "land")
                && !sel.contains(&i)
                && !dis(r)
                && r.skip.is_none()
                && r.gain_h.map(|x| x >= -margin).unwrap_or(false)
                && has(r)
        })
        .collect();
    more.sort_by(|&a, &b| rows[b].gain_h.unwrap().partial_cmp(&rows[a].gain_h.unwrap()).unwrap_or(std::cmp::Ordering::Equal).then(a.cmp(&b)));
    sel.extend(more);
    sel.truncate(o.max);
    if sel.is_empty() {
        return;
    }
    // per purchase: the buildings near what it adds (in its town, not the base's) or upgrades; they move, the rest stay
    let near = |t: &Town, focus: &[(i64, i64)]| -> Vec<i64> {
        let mut v: Vec<i64> = t
            .buildings
            .iter()
            .filter(|b| focus.iter().any(|f| (b.x - f.0).abs().max((b.y - f.1).abs()) <= RELAID_RADIUS))
            .map(|b| b.id)
            .collect();
        v.sort_unstable();
        v
    };
    struct Start {
        town: Arc<Town>,
        launch: Launch,
        check: f64,
        trapped: i64,
        dead: f64,
        movable: Vec<i64>,
        /// a purchase's: its re-laid town without it is the control (ids to take away, (id, level) to restore)
        strip: Option<(Vec<i64>, Vec<(i64, i64)>)>,
    }
    let old_ids: FxHashSet<i64> = st.town.buildings.iter().map(|b| b.id).collect();
    let mut starts: Vec<Start> = Vec::new();
    // each candidate's start, and the base's start over the same buildings (shared when two have the same)
    let mut pair: Vec<(usize, usize)> = Vec::new();
    let mut base_of: FxHashMap<Vec<i64>, usize> = FxHashMap::default();
    let mut is_base: FxHashSet<usize> = FxHashSet::default();
    for &i in &sel {
        let r = &rows[i];
        let res = &results[&r.key];
        let up: FxHashSet<i64> = r.ids.iter().flatten().chain(r.upgraded.iter().flatten()).copied().chain(if r.kind == "upgrade" { r.id } else { None }).collect();
        let mut focus: Vec<(i64, i64)> =
            res.town.buildings.iter().filter(|b| !old_ids.contains(&b.id) || up.contains(&b.id)).map(|b| (b.x, b.y)).collect();
        // land: its cells too (the buildings near it may move onto it)
        let land = r.chunk.flatten();
        if let Some(c) = land {
            focus.extend(chunk_cells(c).into_iter().map(|k| (tx(k), ty(k))));
        }
        // the control: no land (its cells are not the base's), and something to take away or restore
        let lv0: FxHashMap<i64, i64> = st.town.buildings.iter().map(|b| (b.id, b.upgrade_lvl)).collect();
        let strip = if land.is_some() {
            None
        } else {
            let rm: Vec<i64> = res.town.buildings.iter().filter(|b| !old_ids.contains(&b.id)).map(|b| b.id).collect();
            let lv: Vec<(i64, i64)> =
                res.town.buildings.iter().filter_map(|b| lv0.get(&b.id).filter(|l| **l != b.upgrade_lvl).map(|l| (b.id, *l))).collect();
            if rm.is_empty() && lv.is_empty() {
                None
            } else {
                Some((rm, lv))
            }
        };
        let mv = near(&res.town, &focus);
        let bmv: Vec<i64> = mv.iter().copied().filter(|id| old_ids.contains(id)).collect();
        let bi = *base_of.entry(bmv.clone()).or_insert_with(|| {
            starts.push(Start {
                town: st.town.clone(),
                launch: st.launch.clone(),
                check: st.check,
                trapped: st.trapped,
                dead: st.sum.dead,
                movable: bmv,
                strip: None,
            });
            is_base.insert(starts.len() - 1);
            starts.len() - 1
        });
        starts.push(Start {
            town: res.town.clone(),
            launch: res.launch.clone(),
            check: res.check.unwrap(),
            trapped: res.trapped.unwrap_or(st.trapped),
            dead: res.sum.as_ref().unwrap().dead,
            movable: mv,
            strip,
        });
        pair.push((starts.len() - 1, bi));
    }
    let mut b = Batch::default();
    for s0 in &starts {
        let ti = b.town(&s0.town);
        for &seed in seeds {
            b.tasks.push(Task::Seed { town: ti, launch: s0.launch.clone(), seed, iters: o.iters, movable: Some(s0.movable.clone()) });
        }
    }
    b.phase = "relaid".into();
    let checks = b.tasks.len() as f64 * 1.8 * (CHECK_RUNS as f64 + 16.0);
    ch.ahead.set(ch.ahead.get() + checks);
    let found: Vec<(Vec<[i64; 4]>, Launch)> = run(ch, b)
        .await
        .into_iter()
        .map(|o| match o {
            Out::Seed { layout, launch, .. } => (layout, launch),
            _ => panic!("buy next: a seed task gave another kind of result"),
        })
        .collect();
    let t1 = now_ms();
    let towns: Vec<Arc<Town>> =
        found.iter().enumerate().map(|(k, (l, _))| Arc::new(apply_layout(&g.gd, &starts[k / seeds.len()].town, l))).collect();
    // each re-laid town checked (64 harvests) and its pockets (12) at its start's launch, the start's own measure
    let mut b = Batch::default();
    for (k, t) in towns.iter().enumerate() {
        let ti = b.town(t);
        let ln = starts[k / seeds.len()].launch.clone();
        b.tasks.push(Task::Check { town: ti, launch: ln.clone() });
        b.tasks.push(Task::Pocket { town: ti, launch: ln });
    }
    // the controls: each purchase's re-laid town without the purchase, at the base's launch
    let mut ctl: Vec<(usize, usize)> = Vec::new();
    for (k, t) in towns.iter().enumerate() {
        if let Some((rm, lv)) = &starts[k / seeds.len()].strip {
            let mut c = t.as_ref().clone();
            c.buildings.retain(|b| !rm.contains(&b.id));
            for (id, l) in lv {
                if let Some(b) = c.buildings.iter_mut().find(|b| b.id == *id) {
                    b.upgrade_lvl = *l;
                }
            }
            let ti = b.town(&Arc::new(c));
            ctl.push((k, b.tasks.len()));
            b.tasks.push(Task::Check { town: ti, launch: st.launch.clone() });
            b.tasks.push(Task::Pocket { town: ti, launch: st.launch.clone() });
        }
    }
    b.phase = "relaid".into();
    ch.ahead.set((ch.ahead.get() - checks).max(0.0));
    let all: Vec<Out> = run(ch, b).await;
    // the layouts the base reaches without any purchase (its regions' re-layouts, the controls): (value, the buildings
    // it moved). A purchase is measured against the best of them that moves only buildings its own search may move.
    let pos0: FxHashMap<i64, (i64, i64, i64)> = st.town.buildings.iter().map(|b| (b.id, (b.x, b.y, b.rotation))).collect();
    let moved_of = |t: &Town| -> FxHashSet<i64> {
        t.buildings.iter().filter(|b| pos0.get(&b.id).map(|p| *p != (b.x, b.y, b.rotation)).unwrap_or(false)).map(|b| b.id).collect()
    };
    let pocket_of = |o: &Out| match o {
        Out::Trapped(t) => *t,
        _ => panic!("buy next: a pocket task gave another kind of result"),
    };
    let mut equiv: Vec<(f64, FxHashSet<i64>, IndexMap<String, f64>)> = Vec::new();
    let mut controls = 0;
    for (k, ti) in &ctl {
        let e = ev_of(all[*ti].clone());
        if pocket_of(&all[ti + 1]) <= st.trapped && e.2.dead <= st.sum.dead && e.0 > st.check {
            controls += 1;
            equiv.push((e.0, moved_of(&towns[*k]), e.1));
        }
    }
    for k in 0..towns.len() {
        if is_base.contains(&(k / seeds.len())) {
            let e = ev_of(all[2 * k].clone());
            if pocket_of(&all[2 * k + 1]) <= st.trapped && e.2.dead <= st.sum.dead && e.0 > st.check {
                equiv.push((e.0, moved_of(&towns[k]), e.1));
            }
        }
    }
    let base_for = |si: usize| -> (f64, &IndexMap<String, f64>) {
        let mv: FxHashSet<i64> = starts[si].movable.iter().copied().collect();
        equiv.iter().filter(|(_, m, _)| m.is_subset(&mv)).map(|(v, _, r)| (*v, r)).fold((st.check, &st.check_rates), |a, b| if b.0 > a.0 { b } else { a })
    };
    let mut outs = all.into_iter();
    // per start: the best valid town (None: where it started)
    let mut best: Vec<Option<(usize, EvD, i64, Launch)>> = (0..starts.len()).map(|_| None).collect();
    let prof = profile_on();
    for k in 0..towns.len() {
        let e = ev_of(outs.next().unwrap());
        let tr = match outs.next().unwrap() {
            Out::Trapped(t) => t,
            _ => panic!("buy next: a pocket task gave another kind of result"),
        };
        let si = k / seeds.len();
        let s0 = &starts[si];
        let ok = tr <= s0.trapped && e.2.dead <= s0.dead && e.0 > best[si].as_ref().map(|x| x.1 .0).unwrap_or(s0.check);
        if prof {
            ch.log(format!(
                "  [profile] re-laid start {} ({} movable) seed {}: {:.1} (start {:.1}), trapped {} ({}), dead {} ({}){}",
                si,
                s0.movable.len(),
                seeds[k % seeds.len()],
                e.0,
                s0.check,
                tr,
                s0.trapped,
                e.2.dead,
                s0.dead,
                if ok { " counts" } else { "" }
            ));
        }
        if ok {
            best[si] = Some((k, e, tr, s0.launch.clone()));
        }
    }
    let val = |si: usize| best[si].as_ref().map(|x| x.1 .0).unwrap_or(starts[si].check);
    let mut moved = 0;
    for (n, &i) in sel.iter().enumerate() {
        let (si, _) = pair[n];
        let r = &mut rows[i];
        // the purchase re-laid around it, against the best layout the base reaches without it over those buildings
        let (base_v, base_rates) = base_for(si);
        let gain = val(si) - base_v;
        r.relayout_alone_h = Some(base_v - st.check);
        r.gain_now_h = r.gain_h;
        r.gain_h = Some(gain);
        r.value = Some(val(si));
        let cg = r.cost_ge.unwrap_or_else(|| cost_ge(g, &r.cost));
        r.payback_h = Some(if gain > 0.0 { Some(cg.max(0.0) / gain) } else { None }); // a refund can make it negative
        r.relaid_moves = Some(0);
        if let Some((k, (v, rates, sum), tr, ln)) = best[si].clone() {
            moved += 1;
            let t = towns[k].clone();
            let mv = moves_between(&st.town, &t);
            r.relaid_moves = Some(mv.len());
            // the new buildings' places on the re-laid town (and in the label)
            let at: FxHashMap<i64, &TownBuilding> = t.buildings.iter().map(|b| (b.id, b)).collect();
            if let (Some(id), Some(p)) = (r.id, r.place) {
                if let Some(nb) = at.get(&id).filter(|_| !st.town.buildings.iter().any(|b| b.id == id)) {
                    if let Some(l) = &r.label {
                        r.label = Some(l.replacen(&format!(" at ({},{})", p[0], p[1]), &format!(" at ({},{})", nb.x, nb.y), 1));
                    }
                    r.place = Some([nb.x, nb.y, nb.rotation]);
                }
            }
            if let Some(ps) = r.places.as_mut() {
                for p in ps.iter_mut() {
                    if let Some(nb) = at.get(&p[0]) {
                        if let Some(l) = &r.label {
                            r.label = Some(l.replacen(&format!("({},{})", p[1], p[2]), &format!("({},{})", nb.x, nb.y), 1));
                        }
                        *p = [p[0], nb.x, nb.y, nb.rotation];
                    }
                }
            }
            r.moves = Some(mv);
            r.trapped = Some(Some(tr));
            r.launch = Some(ln.clone());
            let res = results.get_mut(&r.key).unwrap();
            res.town = t;
            res.launch = ln;
            res.value = v;
            res.rates = rates.clone();
            res.trapped = Some(tr);
            res.check = Some(v);
            res.check_rates = Some(rates);
            res.sum = Some(sum);
        }
        if g.fast {
            // the row's resources against the town its gain is against
            if let Some(cr) = results.get(&r.key).and_then(|x| x.check_rates.as_ref()) {
                r.rates_delta = Some(rates4_delta(cr, base_rates));
            }
        }
        let w = r.why.clone().unwrap_or_default();
        r.why = Some(format!(
            "{}{}on today's layout {}/h, with the buildings around it moved {}/h{}",
            w,
            if w.is_empty() { "" } else { "; " },
            fmt_s1(r.gain_now_h.unwrap()),
            fmt_s1(gain),
            match r.relaid_moves {
                Some(0) | None => " (no better layout found)".to_string(),
                Some(n) => format!(" ({} building{} moved)", n, if n != 1 { "s" } else { "" }),
            }
        ));
    }
    let bases: Vec<usize> = base_of.values().copied().collect();
    ch.log(format!(
        "  re-laid with the purchase: {} candidates and {} base regions (within {} tiles), {} seeds x {} trial moves each ({:.1} s search, {:.1} s in all); {} gain by it, {} base regions by their own, {} controls count",
        sel.len(),
        bases.len(),
        RELAID_RADIUS,
        seeds.len(),
        o.iters,
        (t1 - t0) / 1000.0,
        (now_ms() - t0) / 1000.0,
        moved,
        bases.iter().filter(|&&b| best[b].is_some()).count(),
        controls
    ));
}

/// buy_next.order: the next purchases: at each step the candidate that has paid for itself soonest from now (wait +
/// payback), unlock-first rows before all others; the town, stock and income then move on and the pool is scored
/// again (one batch per step).
/// The time one step's moves may take to order (order::step_order; a few moves order at once).
const STEP_ORDER_MS: f64 = 300.0;

async fn order(ch: &Chan, g: &G<'_>, st0: &Arc<State>, rows: &[BuyRow], results: &IndexMap<String, BuyResult>, steps: usize) -> Vec<BuyStep> {
    // never a "Buy N" row (its N is the player's: no step of the order, the first included)
    let pool: Vec<BuyRow> = ranked_idx(rows, false).into_iter().filter(|&i| rows[i].kind != "stack").take(POOL).map(|i| rows[i].clone()).collect();
    let mut st = st0.clone();
    let mut stock: IndexMap<String, f64> = IndexMap::new();
    // crystals in hand count too (no income: a crystal cost waits on the stock alone), or a crystal price is never met
    for r in RES4.iter().chain(["kGem"].iter()) {
        stock.insert(r.to_string(), st.town.resources.get(*r).copied().unwrap_or(0.0));
    }
    let mut t_h = 0.0;
    let mut out = Vec::new();
    let mut cur: Vec<(BuyRow, BuyResult)> = pool.into_iter().filter_map(|r| results.get(&r.key).cloned().map(|x| (r, x))).collect();
    for k in 0..steps {
        let inc = income(g, &st.check_rates);
        let mut best: Option<((i32, f64, f64, String), usize, f64, Option<i64>)> = None;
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
            // a rough row (the fast run) is only the first step when no closely checked one is left
            let key = (if r.unlocks() { 0 } else if r.rough == Some(true) { 2 } else { 1 }, hrs + r.payback().unwrap_or(f64::INFINITY), if g.fast { -gain } else { 0.0 }, r.key.clone());
            // (the fast run: of what pays for itself at once the biggest gain first, as the page's list has it)
            let better = match &best {
                None => true,
                Some((bk, ..)) => (key.0, key.1, key.2, key.3.as_str()) < (bk.0, bk.1, bk.2, bk.3.as_str()),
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
            dismantles: r.dismantles.clone(),
            fill: r.fill.clone(),
            row: Some(r.clone()),
            also: seen.into_iter().filter(|x| x.key != r.key).collect(),
            order: serde_json::to_value(crate::order::step_order(&g.gd, &st.town, &res.town, STEP_ORDER_MS)).ok(),
        });
        ch.ahead.set((steps.saturating_sub(k + 2)) as f64 * ORDER_W);
        ch.log(format!("  step {}: {} (+{}/h)", k + 1, r.label.clone().unwrap_or_default(), fmt1(r.gain_h.unwrap())));
        if k + 1 == steps {
            break; // the last step: the pool scored again on its town would never be read (tools/buy_next.py order)
        }
        let ts = now_ms();
        // the town after this step, its launch re-tuned by the check
        let nst = Arc::new(if g.fid.one_set {
            match rough_state(ch, g.fid, &res.town, &res.launch, "order").await {
                Some(s) => s,
                None => break, // stopped for taking too long: the steps until here
            }
        } else {
            base_states(ch, vec![(res.town.clone(), res.launch.clone())], g.fid.climb, "order").await.pop().unwrap()
        });
        let tb = now_ms();
        warm_ahead(ch, g, &nst, &cur.iter().map(|(p, _)| (p.clone(), Vec::new())).collect::<Vec<_>>(), true, "order").await;
        let mut b = Batch::default();
        let si = b.state(&nst);
        for (p, _) in &cur {
            b.tasks.push(Task::Rescore { st: si, row: p.clone() });
        }
        let n = cur.len();
        let mut nxt = Vec::new();
        for o in run_p(ch, b, g, "order").await {
            if let Some((mut row, Some(res))) = scored_of(o) {
                if row.gain_h.is_some() {
                    row.why = Some(why(g, &row));
                }
                // (a replacement the same tiles' upgrade beats is no step)
                if g.fast && (row.skip.is_some() || nxt.iter().any(|(r, _): &(BuyRow, BuyResult)| r.key == row.key)) {
                    continue;
                }
                nxt.push((row, res));
            }
        }
        ch.log(format!("    (its town {:.1} s, the pool of {} scored again {:.1} s)", (tb - ts) / 1000.0, n, (now_ms() - tb) / 1000.0));
        st = nst;
        cur = nxt;
    }
    out
}

/// The hut-heavy rows' Warm tasks (hut_heavy; WARM_N slices of each one's spot screen), before their own tasks run on
/// st with g. Nothing where warm_on is off. The rows' results do not change: only the hut directions travel
/// (Batch::aims). (Slicing a plot's fill screens too was tried: each slice had to place the row again, which cost more
/// than it saved.)
async fn warm_ahead(ch: &Chan, g: &G<'_>, st: &Arc<State>, rows: &[(BuyRow, Vec<String>)], rescore: bool, phase: &str) {
    if !warm_on() {
        return;
    }
    let mut b = Batch::default();
    let si = b.state(st);
    for (r, types) in rows.iter().filter(|(r, _)| hut_heavy(&g.gd, &st.town, r)) {
        for k in 0..WARM_N {
            b.tasks.push(Task::Warm { st: si, row: r.clone(), types: types.clone(), rescore, k, n: WARM_N });
        }
    }
    if !b.tasks.is_empty() {
        run_p(ch, b, g, phase).await;
    }
}

/// A town as it stands for the rough pass: one check, at the launch given (no climb, no pockets).
async fn rough_state(ch: &Chan, fid: Fid, town: &Arc<Town>, launch: &Launch, phase: &str) -> Option<State> {
    let mut b = Batch { fid: fid.id, phase: phase.into(), ..Default::default() };
    let ti = b.town(town);
    let ln = fit_launch(town, launch);
    b.tasks.push(Task::Check { town: ti, launch: ln.clone() });
    let (v, rates, sum) = ev_of(run(ch, b).await.pop().unwrap());
    // (Task::skipped: the check was stopped, nothing is known of the town)
    (v > SKIPPED_V).then(|| State { town: town.clone(), launch: ln, value: v, rates: rates.clone(), trapped: 0, check: v, check_rates: rates, sum })
}

/// The fast run's close check (Task::Deep, a hut plot placed then filled) of `sel`, on state st: one result per row,
/// in its order. `after`: the work still ahead once it is done (Chan::ahead).
async fn deep_check(ch: &Chan, g: &G<'_>, st: &Arc<State>, sel: Vec<BuyRow>, types: &[String], after: f64) -> Vec<Out> {
    warm_ahead(ch, g, st, &sel.iter().map(|r| (r.clone(), types.to_vec())).collect::<Vec<_>>(), false, "deep").await;
    // a hut plot (warm_on): placed, its fill's screens worked ahead in slices, then filled (score_deep's result)
    let split = |r: &BuyRow| {
        warm_on() && g.fid.fill_max > 1 && r.kind == "land" && r.ty.is_some() && r.chunk.flatten().is_some() && hut_heavy(&g.gd, &st.town, r)
    };
    let mut b = Batch::default();
    let si = b.state(st);
    for r in &sel {
        b.tasks.push(if split(r) { Task::DeepPlace { st: si, row: r.clone() } } else { Task::Deep { st: si, row: r.clone(), types: types.to_vec() } });
    }
    ch.ahead.set(after);
    let mut outs = run_p(ch, b, g, "deep").await;
    let fills: Vec<(usize, (i64, i64), BuyRow, BuyResult, Option<f64>)> = sel
        .iter()
        .enumerate()
        .filter(|(_, r)| split(r))
        .filter_map(|(p, r0)| match &outs[p] {
            Out::Scored(Some((r, Some(res)))) => Some((p, r0.chunk.flatten().unwrap(), r.clone(), res.clone(), r0.bare_gain_h.flatten())),
            _ => None,
        })
        .collect();
    if !fills.is_empty() {
        let mut b = Batch::default();
        let si = b.state(st);
        for (_, c, r, res, bare) in &fills {
            for k in 0..WARM_N {
                b.tasks.push(Task::WarmFill { st: si, chunk: *c, row: r.clone(), res: Some(res.clone()), types: types.to_vec(), bare: *bare, k, n: WARM_N });
            }
        }
        run_p(ch, b, g, "deep").await;
        let mut b = Batch::default();
        let si = b.state(st);
        for (_, c, r, res, bare) in &fills {
            b.tasks.push(Task::Fill { st: si, chunk: *c, row: r.clone(), res: Some(res.clone()), types: types.to_vec(), bare: *bare });
        }
        for ((p, ..), o) in fills.iter().zip(run_p(ch, b, g, "deep").await) {
            outs[*p] = o;
        }
    }
    outs
}

/// About the work of a step of the order (Task::weight's harvests; its few tasks do not fill the cores: counted up).
const ORDER_W: f64 = 900.0;

/// The fast run (BuyNextOpts::fast): every purchase roughly (QUICK) on the town as it stands, ranked in seconds; then
/// the best of them closely (Task::Deep), each with a short re-layout around it, and the order of the next purchases.
/// The ranking so far is there all along (BuyJob::so_far). No re-layout of the whole town (the layout search's job).
/// A replacement by a tile of another resource (Dense Wheat -> Granite Slab, the swap back once the plan has its wheat:
/// 5 Dec, director). The first pass puts the new tile on the old one's cells only, out of every harvester of its
/// resource there (a Dense Wheat among Farms: 0 stone); its best spot anywhere is tried only in the close check, so it
/// goes there near break-even, as a new building does.
fn other_resource(g: &G, r: &BuyRow) -> bool {
    match (r.kind.as_str(), r.from_type.as_deref(), r.ty.as_deref()) {
        ("replace", Some(x), Some(t)) => r.reach.is_none() && g.gd.roles(x).resource != g.gd.roles(t).resource,
        _ => false,
    }
}

async fn fast_flow(ch: Rc<Chan>, f0: Arc<Fixed>, town: Arc<Town>, opts: BuyNextOpts) -> BuyNextOut {
    let ch = &*ch;
    let t0 = now_ms();
    let fq = f0.with_fid(QUICK);
    let gq = G::new(&fq);
    let launch = full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch));
    let deep_w = FAST_MAX as f64 * 900.0 + if opts.relaid { RELAID_FAST.max as f64 * 2.0 * FAST_RELAID_SEEDS as f64 * (FAST_RELAID_ITERS as f64 * 0.8 + 150.0) } else { 0.0 };
    let order_w = opts.steps.saturating_sub(1) as f64 * ORDER_W;
    ch.ahead.set(6000.0 + deep_w + order_w);
    // the launch is tuned on the town as it is first: a purchase is never given a launch the town could have had anyway
    let now = base_states(ch, vec![(town.clone(), launch.clone())], f0.fid.climb, "base").await.pop().unwrap();
    let launch = now.launch.clone();
    let rough = Arc::new(rough_state(ch, QUICK, &town, &launch, "base").await.expect("buy next: the base check was stopped"));
    ch.so.borrow_mut().rough_base = Some(rough.clone());
    ch.ahead.set(1200.0 + deep_w + order_w);
    let (mut rows_q, results_q) = candidates(ch, &gq, &rough, &|m| ch.log(m)).await;
    ch.ahead.set(deep_w + order_w);
    ch.log(format!("  every purchase scored roughly ({:.1} s)", (now_ms() - t0) / 1000.0));
    let st = Arc::new(now.clone());
    let f = f0.with_pocket0(st.trapped);
    let g = G::new(&f);
    ch.so.borrow_mut().base = Some(st.clone());
    // the second pass: the best by rank, then new buildings and land near break-even (they may pay re-laid)
    let margin = RELAID_MARGIN * rough.check.abs();
    // (the page ranks by either: the best by payback and by gain in turn)
    // helper aim (one exact run each): every purchase is checked closely at once (4 Dec: "score ALL rows"; +0.6 s on
    // his 16:33 save, 1.46 -> 2.07 s). Hand aim's close check is 64 harvests a row (+11.7 s there, 8.8 -> 20.5 s): the
    // best FAST_MAX first, for a first answer as fast as before (its order with it, the ranking so far), then the rest,
    // each row filled in as its check ends (BuyJob::so_far), the order again when its pool changed (4 Dec, director)
    let all = f0.pocket_n == 1;
    let pick = |top: usize, max: usize| -> Vec<usize> {
        let mut sel: Vec<usize> = Vec::new();
        for (x, y) in ranked_idx(&rows_q, false).into_iter().zip(ranked_idx(&rows_q, true)) {
            for i in [x, y] {
                if sel.len() < top && !sel.contains(&i) {
                    sel.push(i);
                }
            }
        }
        let mut more: Vec<usize> = (0..rows_q.len())
            .filter(|i| {
                let r = &rows_q[*i];
                // the "replace all" rows always (shown whatever their rank, 5 Dec)
                (r.key.starts_with("replace-all:") && !sel.contains(i) && r.skip.is_none() && r.gain_h.is_some())
                    || ((matches!(r.kind.as_str(), "build" | "land") && (r.kind == "build" || r.ty.is_some()) || other_resource(&gq, r))
                        && !sel.contains(i) && r.skip.is_none() && r.gain_h.map(|x| x >= -margin).unwrap_or(false))
            })
            .collect();
        more.sort_by(|&a, &b| rows_q[b].gain_h.unwrap().partial_cmp(&rows_q[a].gain_h.unwrap()).unwrap_or(std::cmp::Ordering::Equal).then(a.cmp(&b)));
        sel.extend(more);
        sel.truncate(max);
        sel
    };
    let every = pick(usize::MAX, usize::MAX);
    let sel = if all { every.clone() } else { pick(FAST_TOP, FAST_MAX) };
    let rest: Vec<usize> = every.iter().copied().filter(|i| !sel.contains(i)).collect();
    let bundle: Vec<String> = {
        let mut v: Vec<&BuyRow> = rows_q.iter().filter(|r| r.kind == "build" && r.gain_h.is_some()).collect();
        v.sort_by(|a, b| b.gain_h.unwrap().partial_cmp(&a.gain_h.unwrap()).unwrap_or(std::cmp::Ordering::Equal).then(a.key.cmp(&b.key)));
        v.iter().take(BUNDLE_TYPES).filter_map(|r| r.ty.clone()).collect()
    };
    let types = fill_types(&g, &st.town, &bundle);
    let rest_w = rest.len() as f64 * 900.0;
    ch.ahead.set(ch.ahead.get() + rest_w);
    let pick_rows = |ix: &[usize]| ix.iter().map(|&i| rows_q[i].clone()).collect::<Vec<BuyRow>>();
    let outs = deep_check(ch, &g, &st, pick_rows(&sel), &types, (deep_w - FAST_MAX as f64 * 900.0).max(0.0) + order_w + rest_w).await;
    let mut rows: Vec<BuyRow> = Vec::new();
    let mut results: IndexMap<String, BuyResult> = IndexMap::new();
    let mut replaced: FxHashSet<usize> = FxHashSet::default();
    for (&i, o) in sel.iter().zip(outs) {
        if let Some((row, res)) = scored_of(o) {
            replaced.insert(i);
            if rows.iter().any(|r| r.key == row.key) {
                continue; // a replacement that turned out to be the upgrade of the same tiles
            }
            if let Some(res) = res {
                results.insert(row.key.clone(), res);
            }
            rows.push(row);
        }
    }
    finish_rows(&g, &st, rows.iter_mut());
    ch.log(format!("  the best {} checked closely ({:.1} s)", sel.len(), (now_ms() - t0) / 1000.0));
    ch.ahead.set(order_w + rest_w);
    if opts.relaid {
        relaid(ch, &g, &st, &mut rows, &mut results, RELAID_FAST).await;
    }
    let rest_rows = pick_rows(&rest);
    // a plot's other rough row goes when a close one stands for it
    let plots: FxHashSet<(i64, i64)> = rows.iter().filter_map(|r| r.chunk.flatten()).collect();
    for (i, mut r) in rows_q.drain(..).enumerate() {
        if replaced.contains(&i) || r.chunk.flatten().is_some_and(|c| plots.contains(&c)) {
            continue;
        }
        if rows.iter().any(|x| x.key == r.key) {
            continue; // checked closely under another row
        }
        r.rough = Some(true);
        if let Some(x) = results_q.get(&r.key) {
            results.entry(r.key.clone()).or_insert_with(|| x.clone());
        }
        rows.push(r);
    }
    ch.so.borrow_mut().whole = Some((rows.clone(), results.clone()));
    let t1 = now_ms();
    ch.ahead.set(opts.steps.saturating_sub(2) as f64 * ORDER_W + rest_w);
    let fqo = f0.with_fid(STEP).with_pocket0(0);
    let go = G::new(&fqo);
    let mut ords = order(ch, &go, &st, &rows, &results, opts.steps).await;
    ch.log(format!("  order ({:.1} s); {:.1} s in all", (now_ms() - t1) / 1000.0, (now_ms() - t0) / 1000.0));
    // hand aim: the first answer stands (the ranking so far, with its order) while the rest are checked closely
    let rest_rows: Vec<BuyRow> = rest_rows.into_iter().filter(|r| rows.iter().any(|x| x.key == r.key && x.rough == Some(true))).collect();
    if !rest_rows.is_empty() {
        let t2 = now_ms();
        ch.so.borrow_mut().first = Some(First { rows: rows.clone(), results: results.clone(), order: ords.clone(), total: rest_rows.len(), checked: IndexMap::new(), alias: FxHashMap::default() });
        // the order's pool (order(): the best POOL by payback) as it stood: its keys and whether each was rough
        let pool_of = |rows: &[BuyRow]| -> Vec<(String, bool)> {
            ranked_idx(rows, false).into_iter().take(POOL).map(|i| (rows[i].key.clone(), rows[i].rough == Some(true))).collect()
        };
        let pool0 = pool_of(&rows);
        let outs = deep_check(ch, &g, &st, rest_rows.clone(), &types, 0.0).await;
        for (r0, o) in rest_rows.iter().zip(outs) {
            if let Some((mut row, res)) = scored_of(o) {
                rows.retain(|x| !(x.key == r0.key && x.rough == Some(true)));
                if rows.iter().any(|x| x.key == row.key) {
                    continue;
                }
                if let Some(res) = res {
                    results.insert(row.key.clone(), res);
                }
                finish_rows(&g, &st, std::iter::once(&mut row));
                rows.push(row);
            }
        }
        ch.log(format!("  the other {} checked closely ({:.1} s)", rest_rows.len(), (now_ms() - t2) / 1000.0));
        // again when the pool changed: another member, or a member that was rough (its close check changed its gain,
        // placement and town even with the same key)
        if pool_of(&rows) != pool0 || pool0.iter().any(|(_, rough)| *rough) {
            let t3 = now_ms();
            ords = order(ch, &go, &st, &rows, &results, opts.steps).await;
            ch.log(format!("  order again, its pool changed ({:.1} s)", (now_ms() - t3) / 1000.0));
        }
        let mut so = ch.so.borrow_mut();
        so.first = None;
        so.whole = Some((rows.clone(), results.clone()));
    }
    ch.ahead.set(0.0);
    let mut out = assemble(&g, &opts, &town, &st, &now, None, None, rows, results, ords, (now_ms() - t0) / 1000.0);
    out.rough_base = Some(rough.result());
    out
}

/// tools/buy_next.run, as the job's flow: it waits on each batch it hands out (`run`), so the order of the work is
/// written here once, whatever runs the batches.
async fn flow(ch: Rc<Chan>, f0: Arc<Fixed>, town: Arc<Town>, opts: BuyNextOpts, spec: bool) -> BuyNextOut {
    let ch = &*ch;
    let t0 = now_ms();
    let launch = full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch));
    let now = base_states(ch, vec![(town.clone(), launch)], CLIMB_ROUNDS, "base").await.pop().unwrap();
    // While the re-layout is searched and checked, the candidates are scored on the town as it stands (the base unless
    // the re-layout is used: then they are scored again on it), so the search's spare threads are not idle. The logs
    // of that wait until the base is known. The result is the one scoring after the re-layout gives.
    let now_a = Arc::new(now.clone());
    let f_now = f0.with_pocket0(now.trapped);
    let g_now = G::new(&f_now);
    let spec_log: RefCell<Vec<String>> = RefCell::new(Vec::new());
    let spec_on = spec && matches!(opts.relayout, Relayout::Search);
    let ((st, rl, relayout_found), spec) = join2(
        async {
            let found = match &opts.relayout {
        Relayout::None => None,
        Relayout::Found(f) => Some(f.clone()),
        Relayout::Search => {
            let mut b = Batch::default();
            let ti = b.town(&now.town);
            for seed in RELAYOUT_SEEDS {
                b.tasks.push(Task::Seed { town: ti, launch: now.launch.clone(), seed, iters: RELAYOUT_ITERS, movable: None });
            }
            let mut seeds = Vec::new();
            for (seed, o) in RELAYOUT_SEEDS.iter().zip(run(ch, b).await) {
                if let Out::Seed { layout, launch, secs } = o {
                    ch.log(format!("  re-layout seed {}: {} trial moves ({:.1} s)", seed, RELAYOUT_ITERS, secs));
                    seeds.push((*seed, layout, launch));
                }
            }
            Some(RelayoutFound { iters: RELAYOUT_ITERS, seeds })
        }
    };
            let relayout_found = found.clone();
            let (st, rl) = match found {
                None => (now.clone(), None),
                Some(fd) => {
                    let starts =
                        fd.seeds.iter().map(|(_, l, ln)| (Arc::new(apply_layout(&f0.gd, &now.town, l)), ln.clone())).collect();
                    let states = base_states(ch, starts, CLIMB_ROUNDS, "base").await;
                    let (s, i) = choose_relayout(&now, &fd, states, f0.trap_veto, f0.pocket_n);
                    (s, Some(i))
                }
            };
            (st, rl, relayout_found)
        },
        async {
            if spec_on {
                Some(candidates(ch, &g_now, &now_a, &|m| spec_log.borrow_mut().push(m)).await)
            } else {
                None
            }
        },
    )
    .await;
    let f = f0.with_pocket0(st.trapped);
    let g = G::new(&f);
    ch.log(format!("  setup and re-layout ({:.1} s)", (now_ms() - t0) / 1000.0));
    ch.log(format!("base: {} gold eq./h ({} aim, {} harvests/h)", py_fmt_f(st.value, 1), g.aim.as_str(), py_fmt_f(g.hph, 2)));
    let used = rl.as_ref().map(|r| r.used).unwrap_or(false);
    let st = if used { Arc::new(st) } else { now_a.clone() };
    let (mut rows, mut results) = match spec {
        Some(x) if !used => {
            for m in spec_log.take() {
                ch.log(m);
            }
            x
        }
        _ => candidates(ch, &g, &st, &|m| ch.log(m)).await,
    };
    if opts.relaid {
        relaid(ch, &g, &st, &mut rows, &mut results, RELAID_FULL).await;
    }
    let t1 = now_ms();
    let ords = order(ch, &g, &st, &rows, &results, opts.steps).await;
    ch.log(format!("  order ({:.1} s); {:.1} s in all", (now_ms() - t1) / 1000.0, (now_ms() - t0) / 1000.0));
    assemble(&g, &opts, &town, &st, &now, rl, relayout_found, rows, results, ords, (now_ms() - t0) / 1000.0)
}

/// The result: the rows ranked and sorted into their lists, with the base they are measured against.
#[allow(clippy::too_many_arguments)]
fn assemble(
    g: &G,
    opts: &BuyNextOpts,
    town: &Arc<Town>,
    st: &State,
    now: &State,
    rl: Option<RelayoutInfo>,
    relayout_found: Option<RelayoutFound>,
    rows: Vec<BuyRow>,
    results: IndexMap<String, BuyResult>,
    ords: Vec<BuyStep>,
    seconds: f64,
) -> BuyNextOut {
    let market = town.buildings.iter().any(|b| b.ty == "kMarket" && b.state == "kNormal");
    let rk = ranked_idx(&rows, false);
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
    let hs = harvester_notes(g, harvesters(g, st), &rows, st);
    BuyNextOut {
        aim: g.aim,
        goal: g.goal,
        harvests_per_hour: g.hph,
        harvests_per_hour_source: hph_src,
        values: ["kGold", "kWheat", "kWood", "kStone", "bp", "xp"].iter().map(|k| (k.to_string(), vw.0.get(*k).copied().unwrap_or(f64::NAN))).collect(),
        market,
        stock: RES4.iter().map(|r| (r.to_string(), town.resources.get(*r).copied().unwrap_or(0.0))).collect(),
        income_h: income(g, &st.check_rates),
        run_gold_h: g.run_gold_h,
        base: Side::of(st),
        now: Side { trap: trap_info(g, now), ..Side::of(now) },
        relayout: rl,
        relayout_found,
        rows: rk.iter().map(|&i| rows[i].clone()).collect(),
        dismantle: rows.iter().filter(|r| is_dis(r)).cloned().collect(),
        unvalued: unval.into_iter().cloned().collect(),
        unranked: rows
            .iter()
            .enumerate()
            .filter(|(i, r)| !rk.contains(i) && r.unvalued != Some(true) && !is_dis(r) && r.kind != "level")
            .map(|(_, r)| r.clone())
            .collect(),
        levels: {
            let mut v: Vec<BuyRow> = rows.iter().filter(|r| r.kind == "level").cloned().collect();
            v.sort_by(|a, b| b.gain_h.unwrap_or(0.0).partial_cmp(&a.gain_h.unwrap_or(0.0)).unwrap_or(std::cmp::Ordering::Equal).then(a.key.cmp(&b.key)));
            v
        },
        order: ords,
        harvesters: hs,
        seconds,
        results,
        rough_base: None,
        base_result: st.result(),
        now_town: now.town.clone(),
        values_basis: g.values_basis.clone(),
        pocket_runs: g.pocket_n,
        values_gold: values_gold(&vw.0),
        market_advice: market_advice(g, now, town),
        rest: None,
        rest_was: Vec::new(),
        plan: plan_of(g).map(|p| {
            // hours: each resource's at the town's own income now, as plan_h_now (the values were weighed on the
            // derivation's income, p.income_h)
            let (t_now, hours, pooled) = plan_hours_buy(&p.demand, &p.stock, &income(g, &now.check_rates), None, &p.buy);
            json!({"demand": resmap_json(&p.demand), "stock": resmap_json(&p.stock), "income_h": resmap_json(&p.income_h),
                   "hours": resmap_json(&hours), "weights": resmap_json(&p.weights), "p": p.p,
                   "buy": resmap_json(&p.buy), "pooled": pooled,
                   "plan_h_now": t_now, "plan_h": plan_h_of(g, p, &st.check_rates, None)})
        }),
    }
}

/// {resource: gold a unit is worth} by the values (values / values[gold]; empty when gold is worth nothing).
fn values_gold(v: &Values) -> IndexMap<String, f64> {
    let g = v.get("kGold").copied().unwrap_or(0.0);
    if !(g > 0.0) {
        return IndexMap::new();
    }
    RES4.iter().map(|r| (r.to_string(), v.get(*r).copied().unwrap_or(0.0) / g)).collect()
}

/// The Market of the town as it stands (None: none built): its upgrades to the max level (each level raises the sell
/// price: BuildingUtl.GetSellCost (0.1 + 0.05 x UpgradeLvl) x SellCosts, so stone 20 / 30 / 40), and for each of
/// wheat, wood and stone the biggest order (MarketUI: one price for the whole order, the price before it) of what is
/// left over the shopping list, with the gold it pays at today's level and at the max level, and whether selling pays
/// (a unit sells at the max level for at least what it is worth by the values). The upgrades go first when they add
/// more gold to the sales that pay than they cost. Their build points come from harvest hits on the Market (one point
/// a hit, the town's simulated harvest).
fn market_advice(g: &G, now: &State, town: &Town) -> Option<Value> {
    use crate::economy::{market_order, market_order_size, market_price, MARKET_MAX_LVL, MARKET_SELLABLE, MARKET_UPGRADE_BP};
    let why = &g.vw.1;
    let lvl = why.market_lvl?;
    let mkt = town.buildings.iter().filter(|b| b.ty == "kMarket" && b.state != "kScaffold").max_by_key(|b| b.upgrade_lvl)?;
    let worth = values_gold(&g.vw.0);
    let null = Value::Null;
    let sold_of = |r: &str| town.raw.get("market_resources").unwrap_or(&null).get(r).and_then(|x| x.as_f64()).unwrap_or(0.0);
    let hits = bounces_of(&now.sum, mkt.id, &layout_of(&now.town)).unwrap_or(0.0);
    let def = g.gd.buildings.get("kMarket");
    let mut ups = Vec::new();
    let mut up_gold = 0.0;
    let mut up_bp = 0.0;
    for l in lvl..MARKET_MAX_LVL {
        let stored = l - 1;
        let cost = crate::upgrades::next_cost(def, stored);
        let bp = MARKET_UPGRADE_BP.get(stored as usize).copied().unwrap_or(0.0);
        up_gold += cost.get("kGold").copied().unwrap_or(0.0);
        up_bp += bp;
        ups.push(json!({"to": l + 1, "cost": resmap_json(&cost), "bp": bp,
                        "harvests": if hits > 0.0 { json!((bp / hits).ceil()) } else { Value::Null }}));
    }
    let mut sales = Vec::new();
    let mut kept = Vec::new();
    // {resource: units kept} for what you buy next and the full plan: the "Sell all" button sells only past it
    let mut keeps = Map::new();
    let mut extra = 0.0;
    // the full plan (values by need): its stock is the town's, at the town's income now (as out.plan's hours)
    let plan = plan_of(g).map(|p| {
        let stock: IndexMap<String, f64> = PLAN_RES.iter().map(|r| (r.to_string(), town.resources.get(*r).copied().unwrap_or(0.0))).collect();
        (p, stock, income(g, &now.check_rates))
    });
    for r in MARKET_SELLABLE {
        let have = town.resources.get(r).copied().unwrap_or(0.0);
        let s = sold_of(r);
        // what you buy next (the shopping list), and what the full plan still needs of the stock: only the surplus past
        // both is sold (a unit sold at 4 that gold buys back at 18 is a loss: 5 Dec, 13,000 wheat)
        let keep_next = why.rows.iter().find(|x| x.res == r).map(|x| x.need).unwrap_or(0.0);
        let keep_plan = match &plan {
            Some((p, stock, inc)) => have - plan_sell_surplus(&p.demand, stock, inc, &p.buy, r, market_price(r, lvl, s) as f64),
            None => 0.0,
        };
        let keep = keep_next.max(keep_plan);
        keeps.insert(r.to_string(), json!(keep.min(have).max(0.0).ceil()));
        let gold_buys = plan.as_ref().is_some_and(|(p, ..)| p.pooled.iter().any(|x| x == r));
        if keep_plan > keep_next && gold_buys && market_order_size(have - keep_next).is_some() {
            // a sale the shopping list alone would allow of what gold buys for the plan: say why it is kept (selling it
            // at the Market's sell price and buying it back at its buy price is the loss of 5 Dec)
            let p = &plan.as_ref().unwrap().0;
            kept.push(json!({"res": r, "have": have, "keep": keep_plan, "plan_needs": (p.demand.get(r).copied().unwrap_or(0.0) - have).max(0.0),
                             "buy": p.buy.get(r), "sell": market_price(r, lvl, s), "gold_buys": gold_buys}));
        }
        let q = match market_order_size(have - keep) {
            Some(q) => q,
            None => continue,
        };
        let (gold_now, after) = market_order(r, lvl, s, q);
        let (gold_max, _) = market_order(r, MARKET_MAX_LVL, s, q);
        let w = worth.get(r).copied().unwrap_or(f64::INFINITY);
        let price_max = market_price(r, MARKET_MAX_LVL, s) as f64;
        let price_now = market_price(r, lvl, s) as f64;
        if price_max >= w {
            extra += gold_max - gold_now;
        }
        sales.push(json!({"res": r, "qty": q, "have": have, "keep": keep, "keep_for": if keep_plan > keep_next { "plan" } else { "next" }, "worth": w,
                          "price_now": price_now, "gold_now": gold_now,
                          "price_max": price_max, "gold_max": gold_max,
                          "after_now": market_price(r, lvl, after), "after_max": market_price(r, MARKET_MAX_LVL, after)}));
    }
    // the level the sales happen at: the max level when its upgrades add more than they cost, else today's; a sale pays
    // when a unit sells there for at least what it is worth, and "price_after" is the price it leaves there
    let upgrade_first = !ups.is_empty() && extra > up_gold;
    let at_max = upgrade_first || ups.is_empty();
    for sale in sales.iter_mut() {
        let (p, a) = if at_max { (sale["price_max"].clone(), sale["after_max"].clone()) } else { (sale["price_now"].clone(), sale["after_now"].clone()) };
        // with the best stockpile-and-sell policy known (market_cycle): a sale pays when the price is back to its
        // threshold; otherwise when a unit sells for at least what it is worth
        let at = sale["res"].as_str().and_then(|r| why.market_cycles.get(r)).map(|c| c.at_price as f64);
        let pays = p.as_f64().unwrap_or(0.0) >= at.unwrap_or_else(|| sale["worth"].as_f64().unwrap_or(f64::INFINITY));
        let o = sale.as_object_mut().unwrap();
        o.insert("pays".into(), json!(pays));
        o.insert("price_after".into(), a);
    }
    // the best play for a surplus (market_cycle): one big order when the price is back to its threshold. When it is not
    // back yet, or the spare stock is short of the order, say when (5 Dec, director: "Sell all your stone when it is
    // back to 40 (in about N game days)" instead of selling now at a low price)
    let hpd_now = g.opts.rules.harvests_per_day.filter(|h| h.is_finite() && *h > 0.0).or_else(|| crate::economy::harvests_per_day(town));
    let mut waits = Vec::new();
    for (r, c) in &why.market_cycles {
        let have = town.resources.get(r).copied().unwrap_or(0.0);
        let spare = (have - keeps.get(r).and_then(|x| x.as_f64()).unwrap_or(0.0)).max(0.0).floor();
        let lv = if at_max { MARKET_MAX_LVL } else { lvl };
        let sold = sold_of(r);
        let days = crate::economy::market_days_until(r, lv, sold, c.at_price);
        if spare < 1.0 || plan_of(g).is_some_and(|p| p.pooled.iter().any(|x| x == r)) {
            continue; // nothing spare: what you buy next and the plan keep it all (gold buys it for the plan: never sold)
        }
        if days == Some(0) && spare >= c.size as f64 {
            continue; // a sale above says it: the price is back and the stock holds the order
        }
        let daily = why.market_daily.get(r).map(|x| x.0).unwrap_or(0.0);
        // game days until the spare stock holds one order at the town's income
        let stock_days = if spare >= c.size as f64 { 0.0 } else if daily > 0.0 { ((c.size as f64 - spare) / daily).ceil() } else { f64::INFINITY };
        let wait_days = days.map(|d| (d as f64).max(stock_days));
        waits.push(json!({"res": r, "size": c.size, "at_price": c.at_price, "price_now": market_price(r, lv, sold), "spare": spare,
                          "price_days": days, "stock_days": if stock_days.is_finite() { json!(stock_days) } else { Value::Null },
                          "days": wait_days.filter(|d| d.is_finite()),
                          "hours": match (wait_days, hpd_now) { (Some(d), Some(h)) if d.is_finite() && g.hph > 0.0 => json!(d * h / g.hph), _ => Value::Null },
                          "per_unit": c.per_unit, "every_days": if c.every_days.is_finite() { json!(c.every_days) } else { Value::Null }, "share": c.share}));
    }
    Some(json!({"level": lvl, "max_level": MARKET_MAX_LVL, "id": mkt.id, "upgrades": ups, "upgrade_gold": up_gold,
                "upgrade_bp": up_bp, "hits_per_harvest": hits,
                "upgrade_harvests": if up_bp == 0.0 { json!(0) } else if hits > 0.0 { json!((up_bp / hits).ceil()) } else { Value::Null },
                "upgrade_first": upgrade_first, "upgrade_adds": extra,
                "gold_by": why.gold_by, "sales": sales, "kept": kept, "keep": keeps, "waits": waits,
                // what a unit is counted as (economy::market_sustained): the town's income a day and the day's orders
                "harvests_a_day": g.opts.rules.harvests_per_day.filter(|h| h.is_finite() && *h > 0.0).or_else(|| crate::economy::harvests_per_day(town)),
                "harvests_a_day_from": if g.opts.rules.harvests_per_day.filter(|h| h.is_finite() && *h > 0.0).is_some() { "recent" } else { "lifetime" },
                "harvests_a_day_source": g.hpd_source,
                "days": town.cur_day.clone(), "harvests": town.raw.get("num_harvests").cloned(),
                "daily": why.market_daily.iter().map(|(r, (u, o))| (r.clone(), json!({"units": u, "orders": o, "price": why.market_sell.get(r)}))).collect::<Map<String, Value>>()}))
}

/// Buy next as a job: next() hands out the batches of tasks one by one (run them with run_batch on threads, or on Web
/// Workers with run_task) and takes each one's results back, until the result (out()).
pub struct BuyJob {
    ch: Rc<Chan>,
    fut: Pin<Box<dyn Future<Output = BuyNextOut>>>,
    fixed: Arc<Fixed>,
    out: Option<BuyNextOut>,
    town: Arc<Town>,
    opts: BuyNextOpts,
    t0: f64,
}

impl BuyJob {
    /// The job. `overlap`: score the candidates on the town as it stands while the re-layout is searched (worth it when
    /// its batches run at once: run_job_par, the site's workers; the same result either way).
    pub fn new(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts, overlap: bool) -> BuyJob {
        BuyJob::with_ids_from(gd, town, opts, overlap, 0)
    }

    /// As new, its batch ids counted from `first` (the site's coordinator: one range per job, so a late result of an
    /// earlier job is never taken for this one's).
    pub fn with_ids_from(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts, overlap: bool, first: u64) -> BuyJob {
        let fixed = Arc::new(Fixed::new(gd, town, opts));
        let ch = Rc::new(Chan::default());
        ch.next.set(first);
        let mut t = match &opts.layout {
            Some(l) => apply_layout(&fixed.gd, town, l),
            None => town.clone(),
        };
        if opts.launch.is_some() {
            t.last_harvest = opts.launch.clone();
        }
        let town = Arc::new(t);
        let fut: Pin<Box<dyn Future<Output = BuyNextOut>>> = if opts.fast {
            Box::pin(fast_flow(ch.clone(), fixed.clone(), town.clone(), opts.clone()))
        } else {
            Box::pin(flow(ch.clone(), fixed.clone(), town.clone(), opts.clone(), overlap))
        };
        BuyJob { ch, fut, fixed, out: None, town, opts: opts.clone(), t0: now_ms() }
    }

    /// The fixed context the tasks run with (each batch carries its pocket0).
    pub fn fixed(&self) -> &Fixed {
        &self.fixed
    }

    /// Runs the job with the results of finished batches (by id; none the first time) until it waits again: the batches
    /// it newly handed out (each to run, its results back to next() by its id), or none when it has ended (then
    /// out()) or still waits only on batches out already.
    pub fn next(&mut self, done: Vec<(u64, Vec<Done>)>) -> Vec<(u64, Batch)> {
        if self.out.is_some() {
            return Vec::new();
        }
        self.ch.done.borrow_mut().extend(done);
        let mut cx = Context::from_waker(std::task::Waker::noop());
        match self.fut.as_mut().poll(&mut cx) {
            Poll::Ready(out) => {
                self.out = Some(out);
                Vec::new()
            }
            Poll::Pending => self.ch.pending.take(),
        }
    }

    /// Whether the job has its result.
    pub fn ended(&self) -> bool {
        self.out.is_some()
    }

    pub fn game_data(&self) -> Arc<GameData> {
        self.fixed.gd.clone()
    }

    /// About the work still to be handed out after the batches out now (Task::weight), in a fast run.
    pub fn ahead(&self) -> f64 {
        self.ch.ahead.get()
    }

    /// The purchases the fast run's first pass scores in all, as far as it is known (0: not yet).
    pub fn purchases(&self) -> usize {
        self.ch.purchases.get()
    }

    /// Task i of batch b of a fast run is done (before its batch is): its row joins the ranking so far. Whether there
    /// was one.
    pub fn note(&self, b: &Batch, i: usize, d: &Done) -> bool {
        let x = match &d.out {
            Out::Scored(Some(x)) if b.phase == "score" || b.phase == "deep" => x.clone(),
            Out::Land(Some(o)) if b.phase == "score" => (o.row.clone(), Some(o.res.clone())),
            _ => return false,
        };
        if !self.opts.fast {
            return false;
        }
        let mut row = x.0;
        let mut so = self.ch.so.borrow_mut();
        if let (Some(fa), "deep") = (so.first.as_mut(), b.phase.as_str()) {
            // hand aim's rest: the row is filled in where the first answer has it (so_far), under the rough row's key:
            // the task's row's (a plot placed then filled changes its key, build:..:land to landfill:, so the fill's
            // task row maps back through the placed row's key)
            let origin = match b.tasks.get(i) {
                Some(Task::Deep { row: t, .. }) => t.key.clone(),
                Some(Task::DeepPlace { row: t, .. }) => {
                    // its fill (Task::Fill, the placed row) follows: found back through this
                    fa.alias.insert(row.key.clone(), t.key.clone());
                    t.key.clone()
                }
                Some(Task::Fill { row: t, .. }) => fa.alias.get(&t.key).cloned().unwrap_or_else(|| t.key.clone()),
                _ => row.key.clone(),
            };
            fa.checked.insert(origin, (row, x.1));
            return true;
        }
        if row.skip.is_some() && row.gain_h.is_none() {
            // looked at closely it does not fit after all: its rough row goes
            return b.phase == "deep" && so.rows.shift_remove(&row.key).is_some();
        }
        if let (Some(_), true) = (&row.dismantles, b.phase == "score") {
            // candidates' rule: the same tiles replaced the same way are one row
            let same = |r: &BuyRow| (r.dismantles.clone(), r.places.clone(), r.ty.clone(), r.level);
            let me = same(&row);
            if so.rows.iter().any(|(k, v)| *k != row.key && same(&v.0) == me) {
                return false;
            }
        }
        // one row per plot of land: the better rough one, or the close one
        if let Some(c) = row.chunk.flatten() {
            let old: Option<(String, Option<f64>, bool)> =
                so.rows.iter().find(|(_, v)| v.0.chunk.flatten() == Some(c)).map(|(k, v)| (k.clone(), v.0.gain_h, v.0.rough == Some(true)));
            if let Some((k, gain, rough)) = old {
                let close = b.phase == "deep";
                if !close && (!rough || gain >= row.gain_h) {
                    return false;
                }
                so.rows.shift_remove(&k);
            }
        }
        if b.phase == "score" {
            row.rough = Some(true);
        }
        so.rows.insert(row.key.clone(), (row, x.1));
        true
    }

    /// The ranking so far of a fast run (None before its first base is known): the rows scored until now, the order
    /// left out. What a run that is stopped keeps.
    pub fn so_far(&self) -> Option<BuyNextOut> {
        let so = self.ch.so.borrow();
        let rough = so.rough_base.clone()?;
        let st = so.base.clone().unwrap_or_else(|| rough.clone());
        let f = self.fixed.with_pocket0(st.trapped);
        let g = G::new(&f);
        if let Some(fa) = &so.first {
            // the first answer, each row checked since in its place (a close row that does not fit after all: gone)
            // one row per purchase, as fast_flow's merge: a check that turns out to be a purchase the list has (a
            // replacement that is the upgrade of the same tiles, twice) takes no row of its own
            let mut rows: Vec<BuyRow> = Vec::new();
            let mut results = fa.results.clone();
            let mut keys: FxHashSet<String> = fa.rows.iter().filter(|r| r.rough != Some(true)).map(|r| r.key.clone()).collect();
            for r in &fa.rows {
                match fa.checked.get(&r.key) {
                    Some((c, res)) if r.rough == Some(true) => {
                        if c.gain_h.is_some() && (c.key == r.key || keys.insert(c.key.clone())) && !rows.iter().any(|x| x.key == c.key) {
                            let mut c = c.clone();
                            finish_rows(&g, &st, std::iter::once(&mut c));
                            if let Some(res) = res {
                                results.insert(c.key.clone(), res.clone());
                            }
                            rows.push(c);
                        }
                    }
                    _ => {
                        if !rows.iter().any(|x| x.key == r.key) {
                            rows.push(r.clone());
                        }
                    }
                }
            }
            let mut out = assemble(&g, &self.opts, &self.town, &st, &st, None, None, rows, results, fa.order.clone(), (now_ms() - self.t0) / 1000.0);
            out.rough_base = Some(rough.result());
            out.rest = Some((fa.checked.len().min(fa.total), fa.total));
            out.rest_was = fa.checked.iter().filter(|(k, c)| c.0.key != **k).map(|(k, c)| (c.0.key.clone(), k.clone())).collect();
            return Some(out);
        }
        let (rows, results) = match &so.whole {
            Some(w) => w.clone(),
            None => {
                let mut rows: Vec<BuyRow> = so.rows.values().map(|x| x.0.clone()).collect();
                finish_rows(&g, &rough, rows.iter_mut().filter(|r| r.rough == Some(true)));
                finish_rows(&g, &st, rows.iter_mut().filter(|r| r.rough != Some(true)));
                let results = so.rows.iter().filter_map(|(k, x)| x.1.clone().map(|r| (k.clone(), r))).collect();
                (rows, results)
            }
        };
        let mut out = assemble(&g, &self.opts, &self.town, &st, &st, None, None, rows, results, Vec::new(), (now_ms() - self.t0) / 1000.0);
        out.rough_base = Some(rough.result());
        Some(out)
    }

    /// The log lines since the last call.
    pub fn take_log(&self) -> Vec<String> {
        self.ch.log.take()
    }

    pub fn out(&mut self) -> Option<BuyNextOut> {
        self.out.take()
    }
}

/// BXP_BUY_PROFILE=1: a line per batch (its tasks, wall time, the sum and the longest of its tasks).
fn profile_on() -> bool {
    #[cfg(not(target_arch = "wasm32"))]
    {
        std::env::var("BXP_BUY_PROFILE").map(|v| !v.is_empty() && v != "0").unwrap_or(false)
    }
    #[cfg(target_arch = "wasm32")]
    {
        false
    }
}

fn profile_line(b: &Batch, d: &[Done], wall_ms: f64) -> String {
    let (mut sum, mut mi) = (0.0, 0);
    for (i, x) in d.iter().enumerate() {
        sum += x.ms;
        if x.ms > d[mi].ms {
            mi = i;
        }
    }
    let mut kinds: IndexMap<String, usize> = IndexMap::new();
    for t in &b.tasks {
        *kinds.entry(t.what().split(' ').next().unwrap_or("").to_string()).or_default() += 1;
    }
    let k: Vec<String> = kinds.iter().map(|(k, n)| format!("{} {}", n, k)).collect();
    let _ = mi;
    let mut idx: Vec<usize> = (0..d.len()).collect();
    idx.sort_by(|a, c| d[*c].ms.partial_cmp(&d[*a].ms).unwrap_or(std::cmp::Ordering::Equal));
    let top: Vec<String> = idx.iter().take(3).map(|&i| format!("{:.2} s {}", d[i].ms / 1000.0, b.tasks[i].what())).collect();
    format!(
        "  [profile] batch of {} ({}): wall {:.2} s, tasks {:.2} s in all, longest: {}",
        b.tasks.len(),
        k.join(", "),
        wall_ms / 1000.0,
        sum / 1000.0,
        top.join("; ")
    )
}

/// Runs a job to its end, its batches one after another through `runner`; log lines and progress (one per task's
/// tick) as they come.
pub fn run_job(
    mut job: BuyJob,
    runner: &mut dyn FnMut(&Fixed, &Batch) -> Vec<Done>,
    log: &mut dyn FnMut(&str),
    progress: &mut dyn FnMut(usize, usize, &str),
) -> BuyNextOut {
    let prof = profile_on();
    let mut done: Vec<(u64, Vec<Done>)> = Vec::new();
    let mut n = 0;
    loop {
        let bs = job.next(std::mem::take(&mut done));
        for m in job.take_log() {
            log(&m);
        }
        if job.ended() {
            return job.out().unwrap();
        }
        assert!(!bs.is_empty(), "buy next: the job waits on no batch");
        for (id, b) in bs {
            let t0 = now_ms();
            let d = runner(job.fixed(), &b);
            if prof {
                log(&profile_line(&b, &d, now_ms() - t0));
            }
            for t in d.iter().flat_map(|d| d.ticks.iter()) {
                n += 1;
                progress(n, 0, t);
            }
            done.push((id, d));
        }
    }
}

/// run_job with the batches out at once running at once on `pool` (None: rayon's current pool; each batch's tasks on
/// its threads too): a part of the job that waits on its batch lets the others go on. The same result as run_job.
#[cfg(feature = "parallel")]
pub fn run_job_par(
    job: BuyJob,
    pool: Option<&rayon::ThreadPool>,
    runner: &(dyn Fn(&Fixed, &Batch) -> Vec<Done> + Sync),
    log: &mut dyn FnMut(&str),
    progress: &mut dyn FnMut(usize, usize, &str),
) -> BuyNextOut {
    match pool {
        Some(p) => p.in_place_scope(|s| drive(s, job, runner, log, progress)),
        None => rayon::in_place_scope(|s| drive(s, job, runner, log, progress)),
    }
}

#[cfg(feature = "parallel")]
fn drive<'s>(
    s: &rayon::Scope<'s>,
    mut job: BuyJob,
    runner: &'s (dyn Fn(&Fixed, &Batch) -> Vec<Done> + Sync),
    log: &mut dyn FnMut(&str),
    progress: &mut dyn FnMut(usize, usize, &str),
) -> BuyNextOut {
    let prof = profile_on();
    let fixed = job.fixed.clone();
    type Res = std::thread::Result<Vec<Done>>;
    let (tx, rx) = std::sync::mpsc::channel::<(u64, Batch, Res, f64)>();
    let mut done: Vec<(u64, Vec<Done>)> = Vec::new();
    let (mut out, mut n) = (0usize, 0usize);
    loop {
        let bs = job.next(std::mem::take(&mut done));
        for m in job.take_log() {
            log(&m);
        }
        if job.ended() {
            return job.out().unwrap();
        }
        for (id, b) in bs {
            out += 1;
            let (tx, f) = (tx.clone(), fixed.clone());
            s.spawn(move |_| {
                let t0 = now_ms();
                // a task that panics sends its panic, raised again below (the channel would wait on it forever)
                let d = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| runner(&f, &b)));
                let _ = tx.send((id, b, d, now_ms() - t0));
            });
        }
        assert!(out > 0, "buy next: the job waits on no batch");
        let (id, b, d, ms) = rx.recv().expect("buy next: a batch thread ended without its results");
        let d = d.unwrap_or_else(|e| std::panic::resume_unwind(e));
        out -= 1;
        if prof {
            log(&profile_line(&b, &d, ms));
        }
        for t in d.iter().flat_map(|d| d.ticks.iter()) {
            n += 1;
            progress(n, 0, t);
        }
        done.push((id, d));
    }
}

/// tools/buy_next.run: the ranked candidates, the ones that could not be ranked, and the order of the next purchases
/// (the job, its batches on every thread with the `parallel` feature, else in this one).
pub fn buy_next(
    gd: Arc<GameData>,
    town: &Town,
    opts: &BuyNextOpts,
    log: &mut dyn FnMut(&str),
    progress: &mut dyn FnMut(usize, usize, &str),
) -> BuyNextOut {
    #[cfg(feature = "parallel")]
    {
        let on = rayon::current_num_threads() > 1;
        run_job_par(BuyJob::new(gd, town, opts, on), None, &run_batch, log, progress)
    }
    #[cfg(not(feature = "parallel"))]
    {
        run_job(BuyJob::new(gd, town, opts, false), &mut |f, b| run_batch(f, b), log, progress)
    }
}

/// The task wire (JSON, the site's Web Workers): towns go as the parts a purchase changes, and come back with the rest
/// (the save as read, its stats) from the base town of whoever decodes them (the same save on every worker).
pub mod reroll;
pub mod play;

pub mod wire {
    use super::{Batch, Done};
    use crate::town::{Blueprint, Chunk, Launch, Town, TownBuilding, TownChar};
    use indexmap::IndexMap;
    use serde::{Deserialize, Serialize};
    use std::cell::RefCell;
    use std::sync::Arc;

    thread_local! {
        static BASE: RefCell<Option<Arc<Town>>> = const { RefCell::new(None) };
    }

    #[derive(Serialize, Deserialize)]
    struct TownW {
        b: Vec<TownBuilding>,
        c: Vec<TownChar>,
        ch: Vec<Chunk>,
        bp: Vec<Blueprint>,
        o: Vec<String>,
        r: IndexMap<String, f64>,
        lh: Option<Launch>,
    }

    fn town_w(t: &Town) -> TownW {
        TownW {
            b: t.buildings.clone(),
            c: t.chars.clone(),
            ch: t.chunks.clone(),
            bp: t.blueprints.clone(),
            o: t.char_worker_order.clone(),
            r: t.resources.clone(),
            lh: t.last_harvest.clone(),
        }
    }

    fn town_of(w: TownW) -> Town {
        BASE.with(|b| {
            let b = b.borrow();
            let base = b.as_ref().expect("buy next wire: no base town to decode a town with");
            Town {
                raw: base.raw.clone(),
                cur_day: base.cur_day.clone(),
                total_resources_ever: base.total_resources_ever.clone(),
                stats: base.stats.clone(),
                resources: w.r,
                chunks: w.ch,
                buildings: w.b,
                chars: w.c,
                blueprints: w.bp,
                char_worker_order: w.o,
                last_harvest: w.lh,
            }
        })
    }

    pub mod town {
        use super::*;
        use serde::{Deserializer, Serializer};
        pub fn serialize<S: Serializer>(t: &Arc<Town>, s: S) -> Result<S::Ok, S::Error> {
            town_w(t).serialize(s)
        }
        pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Arc<Town>, D::Error> {
            Ok(Arc::new(town_of(TownW::deserialize(d)?)))
        }
    }

    pub mod towns {
        use super::*;
        use serde::{Deserializer, Serializer};
        pub fn serialize<S: Serializer>(t: &[Arc<Town>], s: S) -> Result<S::Ok, S::Error> {
            t.iter().map(|t| town_w(t)).collect::<Vec<_>>().serialize(s)
        }
        pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<Arc<Town>>, D::Error> {
            Ok(Vec::<TownW>::deserialize(d)?.into_iter().map(|w| Arc::new(town_of(w))).collect())
        }
    }

    fn with_base<T>(base: &Arc<Town>, f: impl FnOnce() -> T) -> T {
        BASE.with(|b| *b.borrow_mut() = Some(base.clone()));
        let r = f();
        BASE.with(|b| *b.borrow_mut() = None);
        r
    }

    pub fn batch_json(b: &Batch) -> String {
        serde_json::to_string(b).expect("buy next wire: a batch")
    }
    pub fn batch_of(s: &str, base: &Arc<Town>) -> Result<Batch, String> {
        with_base(base, || serde_json::from_str(s).map_err(|e| format!("buy next wire: a batch: {}", e)))
    }
    pub fn done_json(d: &Done) -> String {
        serde_json::to_string(d).expect("buy next wire: a result")
    }
    pub fn done_of(s: &str, base: &Arc<Town>) -> Result<Done, String> {
        with_base(base, || serde_json::from_str(s).map_err(|e| format!("buy next wire: a result: {}", e)))
    }

    /// run_batch through the wire both ways (what the site does), for checks: the result must be the same.
    pub fn run_batch_wire(f: &super::Fixed, b: &Batch, base: &Arc<Town>) -> Vec<Done> {
        let b2 = batch_of(&batch_json(b), base).unwrap();
        super::run_batch(f, &b2).iter().map(|d| done_of(&done_json(d), base).unwrap()).collect()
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
/// "3 of 12 (simulated) harvests", or "its one exact harvest" (helper aim, one run: the count is 0 or 1).
fn of_harvests(trapped: i64, runs: usize, simulated: bool) -> String {
    if runs == 1 {
        "its one exact harvest".to_string()
    } else {
        format!("{} of {} {}harvests", trapped, runs, if simulated { "simulated " } else { "" })
    }
}

/// "; the longest: kRepentant from 41.6 s for 12.2 s against #8, the wall".
fn trap_words(t: &TrapInfo) -> String {
    let mut what: Vec<String> = t.ids.iter().map(|i| format!("#{}", i)).collect();
    if t.walls {
        what.push("the wall".into());
    }
    format!(
        "; the longest: {} from {} s for {} s{}",
        t.ch,
        py_fmt_f(t.t0, 1),
        py_fmt_f(t.secs, 1),
        if what.is_empty() { String::new() } else { format!(" against {}", what.join(", ")) }
    )
}

pub fn trap_lines(out: &BuyNextOut) -> Vec<String> {
    let now = &out.now;
    let mut lines = Vec::new();
    match &out.relayout {
        None => lines.push("Base: the town as it stands (no re-layout).".to_string()),
        Some(rl) if rl.used => {
            let n = rl.moves.as_ref().map(|m| m.len()).unwrap_or(0);
            lines.push(format!(
                "Re-layout alone (no purchase): {}/h, moving {} building{} (layout search, seed {}, {} trial moves; town now {}/h, re-laid {}/h); \
                 a worker trapped in a pocket in {} ({} now). Every gain below is beyond it, on the re-laid town: make the \
                 re-layout first (scripts/layout-now.sh).",
                fmt_s1(rl.gain_h),
                n,
                if n != 1 { "s" } else { "" },
                rl.seed.unwrap(),
                rl.iters,
                py_fmt_f(now.value, 0),
                py_fmt_f(rl.value.unwrap(), 0),
                of_harvests(rl.trapped.unwrap(), out.pocket_runs, false),
                now.trapped
            ));
            if rl.trapped.unwrap() != 0 {
                lines.push(format!(
                    "Note: the re-laid town still traps a worker in a pocket in {} ({} aim); a purchase that frees him gains that too.",
                    of_harvests(rl.trapped.unwrap(), out.pocket_runs, true),
                    out.aim.as_str()
                ));
            }
        }
        Some(rl) => lines.push(format!("Re-layout alone: not used, the base is the town as it stands ({}).", rl.why.clone().unwrap_or_default())),
    }
    let used = out.relayout.as_ref().map(|r| r.used).unwrap_or(false);
    if now.trapped != 0 && !used {
        lines.push(format!(
            "Note: the town as it stands traps a worker in a pocket in {} ({} aim){}; a purchase that frees him gains that too.",
            of_harvests(now.trapped, out.pocket_runs, true),
            out.aim.as_str(),
            now.trap.as_ref().map(trap_words).unwrap_or_default()
        ));
    }
    lines
}

/// The Market advice (BuyNextOut::market_advice) as text: the upgrades first when they pay, then the sales that pay.
pub fn market_lines(out: &BuyNextOut) -> Vec<String> {
    let m = match &out.market_advice {
        Some(m) if !m.is_null() => m,
        _ => return vec![],
    };
    let f = |k: &str| m[k].as_f64().unwrap_or(0.0);
    let mut lines = Vec::new();
    let first = m["upgrade_first"].as_bool().unwrap_or(false);
    let at_max = first || f("level") >= f("max_level");
    for s in m["sales"].as_array().into_iter().flatten().filter(|s| s["pays"].as_bool() == Some(true)) {
        let r = s["res"].as_str().unwrap_or("");
        let (price, gold) = if at_max { (s["price_max"].as_f64(), s["gold_max"].as_f64()) } else { (s["price_now"].as_f64(), s["gold_now"].as_f64()) };
        lines.push(format!(
            "Market: sell {} {} in one order at {} gold each: +{} gold (keeps {} for {}; it then sells for {}).",
            js_num(s["qty"].as_f64().unwrap_or(0.0)),
            rname(r),
            js_num(price.unwrap_or(0.0)),
            js_num(gold.unwrap_or(0.0)),
            js_num(s["keep"].as_f64().unwrap_or(0.0)),
            if s["keep_for"].as_str() == Some("plan") { "the full plan" } else { "the shopping list" },
            js_num(s["price_after"].as_f64().unwrap_or(0.0))
        ));
    }
    for k in m["kept"].as_array().into_iter().flatten() {
        lines.push(kept_line(k));
    }
    for w in m["waits"].as_array().into_iter().flatten() {
        lines.push(wait_line(w));
    }
    if first && !lines.is_empty() {
        let h = match m["upgrade_harvests"].as_f64() {
            Some(n) => format!("about {} harvest{}", js_num(n), if n != 1.0 { "s" } else { "" }),
            None => "no harvest hits it yet".to_string(),
        };
        lines.insert(
            0,
            format!(
                "Market first: upgrade it to level {} ({} gold, {} build points: {}); the sales below then pay {} gold more.",
                js_num(f("max_level")),
                js_num(f("upgrade_gold")),
                js_num(f("upgrade_bp")),
                h,
                js_num(f("upgrade_adds"))
            ),
        );
    }
    lines
}

/// A resource the Market keeps for the full plan (market_advice "kept"): "Market: keep your wheat: the full plan still
/// needs 51,476 more than you have, and gold buys it at 18 a unit (it sells for 4)."
fn kept_line(k: &Value) -> String {
    let r = k["res"].as_str().unwrap_or("");
    let n = k["keep"].as_f64().unwrap_or(0.0);
    let all = n >= k["have"].as_f64().unwrap_or(0.0);
    format!(
        "Market: keep {} {}: the full plan still needs {} more than you have{} (it sells for {}).",
        if all { "all your".to_string() } else { js_num(n) },
        rname(r).to_lowercase(),
        js_num(k["plan_needs"].as_f64().unwrap_or(0.0)),
        match (k["gold_buys"].as_bool(), k["buy"].as_f64()) {
            (Some(true), Some(b)) => format!(", and gold buys it at {} a unit", js_num(b)),
            _ => String::new(),
        },
        js_num(k["sell"].as_f64().unwrap_or(0.0))
    )
}

/// The best way to sell a surplus when it is not now (market_advice "waits"): "Market: sell 10000 stone in one order
/// when its price is back to 25 (7 now): in about 3 game days (about 2.6 h of play). Each unit then brings 27 gold."
fn wait_line(w: &Value) -> String {
    let r = rname(w["res"].as_str().unwrap_or("")).to_lowercase();
    let size = js_num(w["size"].as_f64().unwrap_or(0.0));
    let when = match (w["days"].as_f64(), w["hours"].as_f64()) {
        (Some(d), Some(h)) => format!("in about {} game day{} (about {} h of play)", js_num(d), if d != 1.0 { "s" } else { "" }, py_fmt_f(h, 1)),
        (Some(d), None) => format!("in about {} game day{}", js_num(d), if d != 1.0 { "s" } else { "" }),
        _ => "not at this income".to_string(),
    };
    let (at, now) = (w["at_price"].as_f64().unwrap_or(0.0), w["price_now"].as_f64().unwrap_or(0.0));
    let spare = w["spare"].as_f64().unwrap_or(0.0);
    format!(
        "Market: sell {} {} in one order when its price is back to {}{}{}: {}. Each unit then brings {} gold.",
        size,
        r,
        js_num(at),
        if now < at { format!(" ({} now)", js_num(now)) } else { String::new() },
        if spare < w["size"].as_f64().unwrap_or(0.0) { format!(" and you have {} spare ({} now)", size, js_num(spare)) } else { String::new() },
        when,
        py_fmt_f(w["per_unit"].as_f64().unwrap_or(0.0), 1)
    )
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
    ];
    if let Some(pl) = &out.plan {
        // null is never (infinite): JSON has no infinity
        let h = |r: &str| pl["hours"][r].as_f64().unwrap_or(f64::INFINITY);
        let mut rs: Vec<&str> = RES4.to_vec();
        rs.sort_by(|a, b| h(b).partial_cmp(&h(a)).unwrap_or(std::cmp::Ordering::Equal));
        lines.push(format!(
            "Values by need (the full plan: every building you own maxed, every blueprint you do not own built and raised): {} of \
             income short; a unit is worth {}. The full plan takes {} h of play now, {} h re-laid.",
            rs.iter().map(|r| format!("{} {} h", rname(r), py_fmt_f(h(r), 0))).collect::<Vec<_>>().join(", "),
            RES4.iter().map(|r| format!("{} ({})", py_fmt_g(out.values[*r], 3), rname(r))).collect::<Vec<_>>().join(", "),
            py_fmt_f(pl["plan_h_now"].as_f64().unwrap_or(f64::INFINITY), 0),
            py_fmt_f(pl["plan_h"].as_f64().unwrap_or(f64::INFINITY), 0)
        ));
    }
    lines.extend([
        format!(
            "Stock: {}; income per harvest: {}",
            RES4.iter().map(|r| format!("{} {}", js_num(out.stock[*r]), rname(r))).collect::<Vec<_>>().join(", "),
            RES4.iter().map(|r| format!("{} {}", py_fmt_f(out.income_h[*r] / hph, 0), rname(r))).collect::<Vec<_>>().join(", ")
        ),
        format!(
            "Costs valued at the model's values ({}).",
            if out.market { "a Market is built: each value lies between what a unit sells and costs there" } else { "no Market: nothing can be bought for gold" }
        ),
    ]);
    if !out.values_gold.is_empty() {
        lines.push(format!(
            "In gold: {}.",
            RES4.iter().skip(1).map(|r| format!("1 {} = {} gold", rname(r), py_fmt_g(out.values_gold[*r], 3))).collect::<Vec<_>>().join(", ")
        ));
    }
    lines.extend(market_lines(out));
    lines.extend(trap_lines(out));
    lines.push(String::new());
    // re-laid with the purchase (relaid): its gain on today's layout too, next to the gain after the re-layout
    let today = out.rows.iter().take(top).any(|r| r.gain_now_h.is_some());
    lines.push(format!(
        "{} {} {} {}{} {} {}",
        padl("#", 2),
        pad("buy", 52),
        pad("cost", 26),
        padl("gain/h", 7),
        if today { format!(" {}", padl("today/h", 8)) } else { String::new() },
        padl("payback", 8),
        padl("afford", 12)
    ));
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
            "{} {} {} {}{} {} {}",
            padl(&(i + 1).to_string(), 2),
            pad(&cut(r.label.as_deref().unwrap_or(""), 52), 52),
            pad(&cut(&fmt_cost(&r.cost), 26), 26),
            padl(&fmt_s1(r.gain_h.unwrap()), 7),
            if today { format!(" {}", padl(&r.gain_now_h.map(fmt_s1).unwrap_or_default(), 8)) } else { String::new() },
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
    if !out.levels.is_empty() {
        lines.push(String::new());
        lines.push("House abilities at their next tier (not bought: the resident's level; gain on today's layout):".into());
        for r in &out.levels {
            lines.push(format!("  {}: {}/h", r.label.clone().unwrap_or_default(), fmt_s1(r.gain_h.unwrap_or(0.0))));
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
    #[test]
    fn the_stuck_worker_is_named_with_its_count() {
        // the warning's detail (TrapInfo) comes from the same runs as the count: helper aim's one exact harvest (0 or 1,
        // its stretch the exact run's), hand aim's 12; a stretch only when a run traps, longer than POCKET_SECS
        let g = gd();
        let town = fixture();
        let l0 = full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch));
        for aim in [AimMode::Scripted, AimMode::Human] {
            let opts = BuyNextOpts { aim, frame_dt: crate::harvest::fixed_frame_dt(240.0), harvests_per_hour: 1.0, fast: true, ..Default::default() };
            let f = Fixed::new(g.clone(), &town, &opts);
            let gg = G::new(&f);
            let vs = Vs::new(town.clone());
            let c = ctx_of(&gg, &vs);
            let (l, t, ln) = (layout_of(&vs.town), tiles_of(&vs.town), fit_launch(&vs.town, &l0));
            let (n, info) = pocket_trapped_info(c, &l, &t, &ln, POCKET_RUNS);
            assert_eq!(n, pocket_trapped(c, &l, &t, &ln, POCKET_RUNS));
            assert!(n <= f.pocket_n as i64);
            assert_eq!(info.is_some(), n > 0, "{aim:?}");
            if let Some(i) = info {
                assert!(i.secs > POCKET_SECS && i.t0 >= 0.0 && i.runs == f.pocket_n && i.run < i.runs);
                assert!(town.chars.iter().any(|ch| ch.ty == i.ch), "{}", i.ch);
                assert!(i.ids.iter().all(|id| town.buildings.iter().any(|b| b.id == *id)));
            }
        }
    }

    #[test]
    fn helper_aim_scores_one_exact_run() {
        // 4 Dec: helper aim = ONE exact run everywhere. Buy next's contexts (the values', every candidate's)
        // are one-run in scripted aim (at the fixed frame time asked for, else the player's frame rate's), never in hand
        // aim; the layout ScoreOpts follow it unless oneRun says otherwise
        let g = gd();
        let town = fixture();
        let dt = crate::harvest::fixed_frame_dt(240.0);
        for (aim, frame_dt, want) in
            [(AimMode::Scripted, dt, true), (AimMode::Scripted, None, true), (AimMode::Human, dt, false), (AimMode::Human, None, false)]
        {
            let opts = BuyNextOpts { aim, frame_dt, harvests_per_hour: 1.0, fast: true, ..Default::default() };
            let f = Fixed::new(g.clone(), &town, &opts);
            let gg = G::new(&f);
            let vs = Vs::new(town.clone());
            let c = ctx_of(&gg, &vs);
            assert_eq!(c.det(), want, "{aim:?} {frame_dt:?}");
            // the pocket check: the one exact harvest too (its trap count is 0 or 1), 12 over the spread otherwise
            assert_eq!(crate::pocket::pocket_runs(c, POCKET_RUNS, None), if want { 1 } else { POCKET_RUNS });
            assert_eq!(f.pocket_n, if want { 1 } else { POCKET_RUNS });
            assert_eq!(crate::pocket::pocket_runs(c, POCKET_RUNS, Some(AimMode::Human)), POCKET_RUNS);
            let mut so = crate::layout::ScoreOpts { aim: Some(aim), frame_dt, ..Default::default() };
            assert_eq!(crate::layout::ctx_for(g.clone(), Arc::new(town.clone()), &so).det(), want);
            so.one_run = Some(false);
            assert!(!crate::layout::ctx_for(g.clone(), Arc::new(town.clone()), &so).det());
        }
    }

    #[test]
    fn house_levels_are_scored_apart_from_what_is_bought() {
        // each built house below its top tier: one "level" row, the resident's level and the house's UpgradeLvl raised
        // (UpgradeLvl = tier - 1), never in the ranking, the order or the other lists; none without opts.levels
        let g = gd();
        let mut town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, steps: 2, gold_per_run: Some(500.0), ..Default::default() };
        let off = buy_next(g.clone(), &town, &opts, &mut |_| {}, &mut |_, _, _| {});
        assert!(off.levels.is_empty() && off.to_json().get("levels").is_none());
        // a resident one tier short of the top, in a house that is built
        let house = town.buildings.iter().find(|b| b.state == "kNormal" && g.bdef(&b.ty).and_then(|d| d.houses_char.clone()).filter(|c| !c.is_empty()).is_some()).cloned();
        let house = house.expect("the fixture has a built house with a resident");
        let ch = g.bdef(&house.ty).unwrap().houses_char.clone().unwrap();
        if let Some(c) = town.chars.iter_mut().find(|c| c.ty == ch) {
            c.unlocked = serde_json::Value::Bool(true);
            c.lvl = Some(HOUSE_TIER_LVLS[1]);
        }
        let on = buy_next(g.clone(), &town, &BuyNextOpts { levels: true, ..opts.clone() }, &mut |_| {}, &mut |_, _, _| {});
        let r = on.levels.iter().find(|r| r.id == Some(house.id)).expect("a level row for the house");
        assert_eq!(r.kind, "level");
        assert_eq!(r.key, format!("level:{}:{}:3", house.ty, house.id));
        let t = &on.results[&r.key].town;
        assert_eq!(t.chars.iter().find(|c| c.ty == ch).unwrap().lvl, Some(HOUSE_TIER_LVLS[2]));
        assert_eq!(t.buildings.iter().find(|b| b.id == house.id).unwrap().upgrade_lvl, house.upgrade_lvl.max(2));
        for l in [&on.rows, &on.unranked, &on.dismantle, &on.unvalued] {
            assert!(l.iter().all(|x| x.kind != "level"));
        }
        assert!(on.order.iter().all(|s| !s.key.starts_with("level:")));
        assert_eq!(on.to_json()["levels"].as_array().unwrap().len(), on.levels.len());
    }

    fn fixture() -> Town {
        Town::from_json_str(&repo("data/fixtures/save-2dec-1531.json")).unwrap()
    }

    #[test]
    fn a_tile_of_another_resource_is_scored_where_its_harvester_draws() {
        // 5 Dec (director): the swap back to stone once the plan has its wheat. A replacement by a tile of another
        // resource is scored on one of the group's tiles that a harvester of THAT resource draws from (a Dense Wheat ->
        // Granite Slab on a Dense Wheat in a Stone Mine's reach, not among the Farms: 0 stone there), and goes to the
        // close check (its best spot) near break-even
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Scripted, frame_dt: crate::harvest::fixed_frame_dt(240.0), harvests_per_hour: 3.0, fast: true, ..Default::default() };
        let f = Fixed::new(g.clone(), &town, &opts);
        let gg = G::new(&f);
        let l0 = full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch));
        let st = base_state(&gg, Vs::new(town.clone()), &l0);
        let ty: FxHashMap<i64, String> = town.buildings.iter().map(|b| (b.id, b.ty.clone())).collect();
        let drawn_by = |res: &str| -> FxHashSet<i64> {
            st.sum.reach.iter().filter(|(h, _)| ty.get(*h).and_then(|t| g.bdef(t)).and_then(|d| d.roles.harvest.as_ref()).is_some_and(|(r, _)| r == res)).flat_map(|(_, v)| v.iter().copied()).collect()
        };
        let mut moved = 0;
        for ids0 in replace_groups(&gg, &town) {
            let xt = ty[&ids0[0]].clone();
            for t in resource_tile_types(&gg, &town) {
                let res = match g.roles(&t).resource.clone() {
                    Some(r) if g.roles(&xt).resource.as_deref() != Some(r.as_str()) => r,
                    _ => continue,
                };
                let mut ids = ids0.clone();
                order_group(&gg, &st, &town, &mut ids);
                let before = ids.clone();
                first_in_reach_of(&gg, &st, &mut ids, &t);
                let drawn = drawn_by(&res);
                let mut a = before.clone();
                a.sort();
                let mut b = ids.clone();
                b.sort();
                assert_eq!(a, b, "the same tiles");
                if before.iter().any(|i| drawn.contains(i)) {
                    assert!(drawn.contains(&ids[0]), "{xt} -> {t}: {:?} first, {:?} in reach", ids[0], drawn);
                    moved += usize::from(ids[0] != before[0]);
                } else {
                    assert_eq!(ids, before, "{xt} -> {t}: none in reach keeps order_group's order");
                }
            }
        }
        // the fixture's own reach moves none (its wheat tiles are all among the Farms): with one stone harvester set to
        // draw from the LAST wheat tile of a group (and no other), that tile goes first for a Granite Slab, the others
        // keep their order
        let _ = moved;
        let wheat = |t: &str| g.bdef(t).is_some_and(|d| d.roles.resource.as_deref() == Some("kWheat"));
        let mut grp = replace_groups(&gg, &town).into_iter().find(|ids| ids.len() > 2 && wheat(&ty[&ids[0]])).expect("a group of wheat tiles");
        order_group(&gg, &st, &town, &mut grp);
        let last = *grp.last().unwrap();
        // a harvester of another resource (a Stone Mine; in this fixture whatever there is) and a tile of its resource
        let res_h = |b: &TownBuilding| g.bdef(&b.ty).and_then(|d| d.roles.harvest.as_ref()).map(|(r, _)| r.clone()).filter(|r| r != "kWheat");
        let (mine, res) = town.buildings.iter().find_map(|b| res_h(b).map(|r| (b.id, r))).expect("a harvester of another resource");
        let t = g.buildings.keys().find(|t| is_resource_tile(&g, t) && g.roles(t).resource.as_deref() == Some(res.as_str())).expect("a tile of it").clone();
        let mut st2 = st.clone();
        let mut sum = (*st2.sum).clone();
        for b in town.buildings.iter().filter(|b| res_h(b).as_deref() == Some(res.as_str())) {
            sum.reach.shift_remove(&b.id);
        }
        sum.reach.insert(mine, vec![last]);
        st2.sum = Arc::new(sum);
        let mut ids = grp.clone();
        first_in_reach_of(&gg, &st2, &mut ids, &t);
        assert_eq!(ids[0], last, "{t}");
        assert_eq!(&ids[1..], &grp[..grp.len() - 1], "the others keep their order");
        let row = |from: &str, to: &str, reach: Option<i64>| BuyRow { kind: "replace".into(), from_type: Some(from.into()), ty: Some(to.into()), reach, ..Default::default() };
        assert!(other_resource(&gg, &row("kDenseWheat", "kGraniteSlab", None)));
        assert!(!other_resource(&gg, &row("kBoulder", "kGraniteSlab", None)));
        assert!(!other_resource(&gg, &row("kDenseWheat", "kGraniteSlab", Some(7))));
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
            let tr = trapped_at(g.clone(), &town, &opts, &res.town, &res.launch);
            assert_eq!((r.key.as_str(), r.trapped.flatten()), (r.key.as_str(), Some(tr)));
            // no trap veto (the default): a row may trap more harvests than the base; it is ranked by its check
        }

        // every gain is measured against the town re-laid out with no purchase, reported once (PR #13 round 2)
        let rl = out.relayout.as_ref().unwrap();
        assert_eq!(rl.iters, RELAYOUT_ITERS);
        assert!(rl.used);
        assert_eq!(Some(out.base.value), rl.value);
        assert!(rl.value.unwrap() > out.now.value);
        // no trap veto: a used re-layout beats the town by its check, whatever it traps
        assert!(!rl.used || rl.value.unwrap_or(f64::NEG_INFINITY) > rl.now_value);
        assert!(rl.dead.unwrap() <= rl.now_dead);
        for r in &out.rows {
            assert!((r.value.unwrap() - out.base.value - r.gain_h.unwrap()).abs() < 1e-9);
        }

        // the base result is the re-laid town, so a row's before / after shows only its purchase
        let base = &out.base_result;
        let at: FxHashMap<i64, [i64; 3]> = base.town.buildings.iter().map(|b| (b.id, [b.x, b.y, b.rotation])).collect();
        let moves = rl.moves.as_ref().unwrap();
        assert!(!moves.is_empty());
        for m in moves {
            assert_eq!(at[&m.id], m.to);
        }
        assert!(!Arc::ptr_eq(&out.now_town, &base.town));
        let ups: Vec<&BuyRow> = out.rows.iter().filter(|r| r.kind == "upgrade" && out.results.contains_key(&r.key)).collect();
        assert!(!ups.is_empty());
        for r in ups {
            let moved: Vec<i64> =
                out.results[&r.key].town.buildings.iter().filter(|b| at.get(&b.id) != Some(&[b.x, b.y, b.rotation])).map(|b| b.id).collect();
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

    #[cfg(feature = "parallel")]
    #[test]
    fn a_task_that_panics_ends_the_parallel_job_with_its_panic() {
        // the driver waits on a channel: a task that panics must not leave it waiting forever
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, steps: 1, ..Default::default() };
        let pool = rayon::ThreadPoolBuilder::new().num_threads(2).build().unwrap();
        let runner = |_: &Fixed, _: &Batch| -> Vec<Done> { panic!("a task failed") };
        let r = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            run_job_par(BuyJob::new(g.clone(), &town, &opts, true), Some(&pool), &runner, &mut |_| {}, &mut |_, _, _| {})
        }));
        let e = match r {
            Ok(_) => panic!("the job ended without the task's panic"),
            Err(e) => e,
        };
        assert_eq!(e.downcast_ref::<&str>().copied(), Some("a task failed"));
    }

    #[test]
    fn relaid_with_the_purchase_scores_the_chosen_rows_after_their_re_layout() {
        // the gain after a re-layout with the purchase, against the base re-laid the same way: one result however the
        // batches run; every re-laid row keeps its gain on today's layout, its payback follows the new gain
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, steps: 1, relaid: true, ..Default::default() };
        let a = buy_next(g.clone(), &town, &opts, &mut |_| {}, &mut |_, _, _| {});
        let base = Arc::new(town.clone());
        let b = run_job(BuyJob::new(g.clone(), &town, &opts, false), &mut |f, bt| wire::run_batch_wire(f, bt, &base), &mut |_| {}, &mut |_, _, _| {});
        let strip = |o: &BuyNextOut| {
            let mut j = o.to_json();
            j.as_object_mut().unwrap().remove("seconds");
            (j, o.results_json())
        };
        assert_eq!(strip(&a), strip(&b));
        let all: Vec<&BuyRow> = a.rows.iter().chain(a.unranked.iter()).collect();
        let re: Vec<&&BuyRow> = all.iter().filter(|r| r.gain_now_h.is_some()).collect();
        assert!(!re.is_empty(), "no row was re-laid");
        assert!(re.len() <= RELAID_MAX);
        for r in re {
            let gain = r.gain_h.unwrap();
            assert!(r.relaid_moves.is_some());
            assert!(!r.dismantles() && r.dismantles.as_ref().is_none_or(|d| d.is_empty()), "{}: a row that dismantles was re-laid", r.key);
            match r.payback() {
                Some(p) => assert!(gain > 0.0 && (p - r.cost_ge.unwrap().max(0.0) / gain).abs() < 1e-9, "{}: payback {} for gain {}", r.key, p, gain),
                None => assert!(gain <= 0.0, "{}: no payback for a gain of {}", r.key, gain),
            }
            assert!(r.why.as_deref().unwrap_or("").contains("with the buildings around it moved"));
            // the purchase's gain is the purchase alone: its re-laid town against the base re-laid over the same
            // buildings; what that move brings without it is kept beside it (audit 4 Dec, msg 138)
            let alone = r.relayout_alone_h.expect("a re-laid row says what the move alone brings");
            assert!(alone >= 0.0, "{}: the base's own re-layout {}", r.key, alone);
            let v = r.value.unwrap();
            assert!((v - gain - alone - a.base.value).abs() < 1e-6 * a.base.value.abs().max(1.0), "{}: {} - {} - {} != base {}", r.key, v, gain, alone, a.base.value);
        }
    }

    #[test]
    fn replace_all_takes_every_tile_of_the_kind_down_and_builds_on_their_cells() {
        // the maintainer's three (5 Dec): every Forest / Boulder / Wheat Field taken down (the game refunds everything spent
        // on each), the better kind built on their cells, new (level reset) or straight to a level; one purchase. The 3 Dec
        // 01:22 save: Forests, Boulders and Wheat Fields; of the better kinds' blueprints only Dense Wheat's
        let g = gd();
        let saved = Town::from_json_str(&repo("data/fixtures/save-3dec-0122.json")).unwrap();
        {
            // a kind with no blueprint: its row says so and is never scored or placed (the page never buys it)
            let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, fast: true, ..Default::default() };
            let f = Fixed::new(g.clone(), &saved, &opts);
            let gg = G::new(&f);
            let l0 = full_launch(&saved, &saved.last_harvest.clone().unwrap_or_else(default_launch));
            let st = base_state(&gg, Vs::new(saved.clone()), &l0);
            let (row, res) = score_replace_all(&gg, &st, "kBoulder", "kGraniteSlab", 0).unwrap();
            assert!(row.skip.as_deref().unwrap_or("").contains("blueprint") && res.is_none() && row.places.is_none());
        }
        // the three blueprints owned
        let mut town = saved.clone();
        for bp in town.blueprints.iter_mut() {
            if REPLACE_ALL.iter().any(|(_, t)| *t == bp.ty) {
                bp.has = serde_json::Value::Bool(true);
            }
        }
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, fast: true, ..Default::default() };
        // the pocket limit a real run has (limit_of: no limit with the trap veto off, the default); Fixed::new alone
        // leaves 0, which vetoes any trap: with the board's bottom side walls (8 Dec) one of the 12 hand-aim runs of
        // the Grand Trees town holds a worker 7.8 s among five buildings, and the row was skipped as a trap
        let f = Fixed::new(g.clone(), &town, &opts).with_pocket0(0);
        let gg = G::new(&f);
        let l0 = full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch));
        let st = base_state(&gg, Vs::new(town.clone()), &l0);
        let mut seen = 0;
        for (from, to) in REPLACE_ALL {
            let mut gone: Vec<&TownBuilding> = town.buildings.iter().filter(|b| b.ty == from && b.state == "kNormal").collect();
            if gone.is_empty() {
                assert!(score_replace_all(&gg, &st, from, to, 0).is_none());
                continue;
            }
            gone.sort_by_key(|b| b.id);
            let (row, res) = score_replace_all(&gg, &st, from, to, 0).unwrap();
            assert_eq!(row.key, format!("replace-all:{}:1:{}:1", from, to));
            assert_eq!(row.dismantles, Some(gone.iter().map(|b| b.id).collect::<Vec<_>>()));
            if !owned_blueprints(&town).iter().any(|t| t == to) {
                assert!(row.skip.is_some() && res.is_none() && row.places.is_none());
                continue;
            }
            seen += 1;
            let res = res.unwrap();
            let places = row.places.clone().unwrap();
            // as many as fit on their cells: one per tile of the same size, four per 2x2 tile for a 1x1 kind
            let per = |t: &str| g.footprint(t, 0).cells.len();
            assert_eq!(places.len(), gone.len() * per(from) / per(to), "{} -> {}", from, to);
            // the town: none of the old kind, the new ones where the row says, nothing else changed
            let t2 = &res.vs.town;
            assert!(!t2.buildings.iter().any(|b| b.ty == from && b.state == "kNormal"));
            for p in &places {
                let b = t2.buildings.iter().find(|b| b.id == p[0]).unwrap();
                assert_eq!((b.ty.as_str(), b.x, b.y, b.upgrade_lvl), (to, p[1], p[2], 0));
            }
            assert_eq!(t2.buildings.len(), town.buildings.len() - gone.len() + places.len());
            // cost: the new tiles' build less the refund of everything spent on the old ones
            let mut want = ResourceMap::new();
            for _ in 0..places.len() {
                add_cost(&mut want, &build_cost(&g, to));
            }
            for b in &gone {
                for (r, a) in refund_of(&g, b) {
                    *want.entry(r).or_insert(0.0) -= a;
                }
            }
            want.retain(|_, a| *a != 0.0);
            assert_eq!(row.cost, want);
            assert_eq!(row.gain_h, Some(row.value.unwrap() - st.check));
            // straight to the top level: the upgrades on top, the same tiles
            let top = max_lvl(&g, to, 99);
            let (r3, res3) = score_replace_all(&gg, &st, from, to, top).unwrap();
            assert_eq!(r3.key, format!("replace-all:{}:1:{}:{}", from, to, top + 1));
            assert_eq!(r3.places, row.places);
            assert!(res3.unwrap().vs.town.buildings.iter().filter(|b| b.ty == to && b.id >= places[0][0]).all(|b| b.upgrade_lvl == top));
            let mut want3 = ResourceMap::new();
            for _ in 0..places.len() {
                add_cost(&mut want3, &levels_cost(&g, to, top));
            }
            for b in &gone {
                for (r, a) in refund_of(&g, b) {
                    *want3.entry(r).or_insert(0.0) -= a;
                }
            }
            want3.retain(|_, a| *a != 0.0);
            assert_eq!(r3.cost, want3);
            // the order re-scores it on its town: the same purchase while the kind is there
            assert_eq!(rescore(&gg, &st, &row).map(|x| x.0.key), Some(row.key.clone()));
        }
        assert_eq!(seen, 3, "the fixture has all three pairs to replace");
    }

    #[test]
    fn stack_ns_are_every_n_to_10_then_steps_and_the_most() {
        assert_eq!(stack_ns(0), Vec::<usize>::new());
        assert_eq!(stack_ns(3), vec![1, 2, 3]);
        assert_eq!(stack_ns(10), (1..=10).collect::<Vec<_>>());
        assert_eq!(stack_ns(27), vec![1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 27]);
        assert_eq!(stack_ns(130), vec![1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 40, 50, 60, 80, 120, 130]);
    }

    #[test]
    fn buy_n_scores_each_n_as_a_town_of_its_own() {
        // "buy X number of Granite / Stone / Wheat ... (available space is the max number)" (5 Dec): every free
        // spot of the kind, best first and not overlapping; each N a town with the first N built, scored by the check;
        // cost N builds at the game's price; the row stands for the N that gains the most
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, fast: true, ..Default::default() };
        let f = Fixed::new(g.clone(), &town, &opts);
        let gg = G::new(&f);
        let l0 = full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch));
        let st = base_state(&gg, Vs::new(town.clone()), &l0);
        let types = resource_tile_types(&gg, &town);
        assert!(!types.is_empty());
        let t = types.iter().find(|t| g.bdef(t).map(|d| d.tile_size == Some([1, 1])).unwrap_or(false)).unwrap_or(&types[0]).clone();
        let (row, res) = score_stack(&gg, &st, &t).expect("a free spot for the kind");
        let res = res.unwrap();
        assert_eq!((row.key.as_str(), row.kind.as_str()), (format!("stack:{}", t).as_str(), "stack"));
        let places = row.places.clone().unwrap();
        let max = places.len();
        // every spot on owned land, free, none overlapping another
        let tiles = tiles_of(&town);
        let mut used: FxHashSet<i64> = town.buildings.iter().flat_map(|b| b.cells.iter().map(|&(x, y)| tkey(x, y))).collect();
        for p in &places {
            for (a, b) in &g.footprint(&t, p[3]).cells {
                let k = tkey(p[1] + a, p[2] + b);
                assert!(tiles.contains(&k) && used.insert(k), "{:?}", p);
            }
        }
        let series = row.series.clone().unwrap();
        assert_eq!(series.iter().map(|s| s.n).collect::<Vec<_>>(), stack_ns(max));
        let one = build_cost(&g, &t);
        for s in &series {
            let mut c = ResourceMap::new();
            for _ in 0..s.n {
                add_cost(&mut c, &one);
            }
            assert_eq!(s.cost, c, "N {}", s.n);
            assert_eq!(s.payback_h, if s.gain_h > 0.0 { Some(cost_ge(&gg, &s.cost).max(0.0) / s.gain_h) } else { None });
        }
        // N's gain: its own town (the first N spots built) by the check, on the launch a re-plan fires (as every row's
        // town: tuned around the town's launch, never worse than the town's own launch)
        let last = series.last().unwrap();
        let mut v = town.clone();
        for p in &places[..last.n] {
            add_building(&g, &mut v, &t, p[0], p[1], p[2], p[3], None);
        }
        let v = Vs::new(v);
        assert_eq!(stack_check(&gg, &v, &st.launch).0.v - st.check, last.gain_h);
        assert!(last.gain_h >= check(&gg, &v, &fit_launch(&v.town, &st.launch)).v - st.check);
        // the row: the N that gains the most (a bigger N only past 1 % more), its town the result's
        let n = row.count.unwrap();
        let s = series.iter().find(|s| s.n == n).unwrap();
        assert_eq!((row.gain_h, row.cost.clone()), (Some(s.gain_h), s.cost.clone()));
        assert!(series.iter().all(|x| x.gain_h <= s.gain_h + 0.01 * s.gain_h.abs() + 1e-9), "{:?}", series.iter().map(|x| (x.n, x.gain_h)).collect::<Vec<_>>());
        assert!(series.iter().filter(|x| x.n < n).all(|x| x.gain_h < s.gain_h), "the smallest N of a plateau");
        assert_eq!(res.vs.town.buildings.len(), town.buildings.len() + n);
        // affordability per N and how many the stock pays for
        let mut st2 = st.clone();
        let mut t2 = town.clone();
        t2.resources = one.iter().map(|(r, a)| (r.clone(), a * 2.5)).collect();
        st2.town = Arc::new(t2);
        let mut r2 = row.clone();
        finish_rows(&gg, &st2, std::iter::once(&mut r2));
        assert_eq!(r2.afford_count, Some(2.min(max)));
        for x in r2.series.as_ref().unwrap() {
            assert_eq!(x.afford_now, x.n <= 2, "N {}", x.n);
        }
        // never a step of the order (its N is the player's)
        assert!(rescore(&gg, &st, &row).is_none());
    }

    #[test]
    fn upgrade_all_is_one_purchase_scored_on_one_town() {
        // "Upgrade all 42 Granite Slabs level 1 -> 2" (5 Dec): its cost the sum of every one's upgrade at the
        // game's price, its gain the town with every one of them upgraded scored once by the check (not N x one), its
        // payback that cost over that gain; the stock's share of it ("28 of 42 now")
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, fast: true, ..Default::default() };
        let f = Fixed::new(g.clone(), &town, &opts);
        let gg = G::new(&f);
        let l0 = full_launch(&town, &town.last_harvest.clone().unwrap_or_else(default_launch));
        let st = base_state(&gg, Vs::new(town.clone()), &l0);
        let groups = upgrade_all_groups(&gg, &town);
        let ids = groups.iter().filter(|v| !unvalued(&g, &town.buildings.iter().find(|b| b.id == v[0]).unwrap().ty)).max_by_key(|v| v.len()).unwrap().clone();
        let b0 = town.buildings.iter().find(|b| b.id == ids[0]).unwrap();
        let (t, lvl, n) = (b0.ty.clone(), b0.upgrade_lvl, ids.len());
        let (row, res) = score_upgrade_all(&gg, &st, &ids).unwrap();
        let res = res.unwrap();
        assert_eq!(row.key, format!("upgrade-all:{}:{}", t, lvl + 2));
        assert_eq!(row.label.as_deref().unwrap(), format!("Upgrade all {} {} level {} -> {}", n, plural(&bname(&g, &t)), lvl + 1, lvl + 2));
        // every one of them, in the single upgrade's order (a partial buy takes the productive ones first)
        let mut ordered = ids.clone();
        order_group(&gg, &st, &st.town, &mut ordered);
        assert_eq!((row.ids.as_ref(), row.count), (Some(&ordered), Some(n)));
        assert_eq!(row.id, Some(ordered[0]));
        // the cost: every one's upgrade at the game's price (one type and level: n times one)
        let one = next_cost(g.bdef(&t), lvl);
        let mut sum = ResourceMap::new();
        for _ in 0..n {
            add_cost(&mut sum, &one);
        }
        assert_eq!(row.cost, sum);
        // the gain: one town with every one of them upgraded and nothing else, scored by the check
        for b in &res.vs.town.buildings {
            let was = town.buildings.iter().find(|x| x.id == b.id).unwrap();
            assert_eq!(b.upgrade_lvl, was.upgrade_lvl + i64::from(ids.contains(&b.id)), "#{}", b.id);
        }
        let chk = check(&gg, &res.vs, &res.launch).v;
        assert_eq!(row.value, Some(chk));
        assert_eq!(row.gain_h, Some(chk - st.check));
        let gain = row.gain_h.unwrap();
        assert_eq!(row.payback(), if gain > 0.0 { Some(cost_ge(&gg, &row.cost).max(0.0) / gain) } else { None });
        // a single upgrade of the group is another row, with one upgrade's cost
        let (single, _) = score_upgrade(&gg, &st, &ids).unwrap();
        assert!(single.key.starts_with("upgrades:") && single.cost == one);
        // how many the stock pays for: all, some, none
        let gold = one.get("kGold").copied().unwrap_or(0.0);
        assert!(gold > 0.0);
        let stock = |k: f64| -> IndexMap<String, f64> { one.iter().map(|(r, a)| (r.clone(), a * k)).collect() };
        assert_eq!(afford_count(&row, &stock(n as f64)), Some(n));
        assert_eq!(afford_count(&row, &stock(n as f64 - 0.5)), Some(n - 1));
        assert_eq!(afford_count(&row, &stock(1.0)), Some(1));
        assert_eq!(afford_count(&row, &stock(0.5)), Some(0));
        // finish_rows: the share only when it does not pay for all
        let mut st2 = st.clone();
        let mut t2 = town.clone();
        t2.resources = stock(2.0).into_iter().collect();
        st2.town = Arc::new(t2);
        let mut r2 = row.clone();
        finish_rows(&gg, &st2, std::iter::once(&mut r2));
        assert_eq!((r2.afford_now, r2.afford_count), (Some(n <= 2), if n <= 2 { None } else { Some(2) }));
        assert!(r2.why.as_deref().unwrap().contains(&format!("all {} upgraded together", n)));
        // the order's next step re-scores it on its town: every one of its type still at that level
        assert_eq!(rescore(&gg, &st, &row).map(|x| x.0.ids), Some(Some(ordered.clone())));
        // the single upgrade's row is scored on the same first one
        assert_eq!(single.id, Some(ordered[0]));
    }

    #[test]
    fn the_job_gives_one_result_however_its_batches_run() {
        // buy_next (with the parallel feature: batches out at once run at once, the candidates scored on the town as
        // it stands during the re-layout) == one batch after another through the site's JSON task wire, bit for bit
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, steps: 2, gold_per_run: Some(500.0), ..Default::default() };
        let a = buy_next(g.clone(), &town, &opts, &mut |_| {}, &mut |_, _, _| {});
        let base = Arc::new(town.clone());
        let b = run_job(BuyJob::new(g.clone(), &town, &opts, false), &mut |f, bt| wire::run_batch_wire(f, bt, &base), &mut |_| {}, &mut |_, _, _| {});
        let strip = |o: &BuyNextOut| {
            let mut j = o.to_json();
            j.as_object_mut().unwrap().remove("seconds");
            (j, o.results_json())
        };
        assert_eq!(strip(&a), strip(&b));
        // and on one thread (bxp --jobs 1; the site's workers score each task alone as this does)
        #[cfg(feature = "parallel")]
        {
            let one = rayon::ThreadPoolBuilder::new().num_threads(1).build().unwrap();
            let c = one.install(|| run_job(BuyJob::new(g.clone(), &town, &opts, false), &mut |f, bt| run_batch(f, bt), &mut |_| {}, &mut |_, _, _| {}));
            assert_eq!(strip(&a), strip(&c));
        }

        // upgrades: one row per type and level (#46), its buildings listed, scored on one of them; and beside it, for
        // two or more, one "upgrade all" row of every one of them (5 Dec)
        let mut seen = FxHashSet::default();
        let mut alls = FxHashSet::default();
        for r in a.rows.iter().chain(a.unranked.iter()).filter(|r| r.kind == "upgrade" && r.key.starts_with("upgrade-all:")) {
            assert!(alls.insert((r.ty.clone(), r.level)), "two upgrade-all rows for {:?} level {:?}", r.ty, r.level);
            let mut ids = r.ids.clone().unwrap();
            assert!(ids.len() > 1 && Some(ids.len()) == r.count);
            ids.sort();
            let lvl = r.level.unwrap() - 2;
            let want: Vec<i64> = {
                let mut v: Vec<i64> = town.buildings.iter().filter(|b| Some(&b.ty) == r.ty.as_ref() && b.upgrade_lvl == lvl && upgradable(&g, b)).map(|b| b.id).collect();
                v.sort();
                v
            };
            assert_eq!(ids, want, "{}", r.key);
        }
        assert!(!alls.is_empty(), "no upgrade-all row on the fixture");
        for r in a.rows.iter().chain(a.unranked.iter()).filter(|r| r.kind == "upgrade" && !r.key.starts_with("upgrade-all:")) {
            assert!(seen.insert((r.ty.clone(), r.level)), "two upgrade rows for {:?} level {:?}", r.ty, r.level);
            if let Some(ids) = &r.ids {
                assert!(r.key.starts_with("upgrades:"));
                assert_eq!(Some(ids.len()), r.count);
                assert!(ids.contains(&r.id.unwrap()));
            }
        }
    }

    #[test]
    fn the_fast_run_ranks_everything_roughly_then_checks_the_best_closely() {
        // the site's run: one result however its batches run; its rows so far are there before the end, every purchase
        // that gains is ranked, the closely checked rows first; a task stopped by the watchdog does not stop the run
        let g = gd();
        let town = fixture();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 1.0, steps: 2, relaid: true, levels: true, fast: true, dead_penalty: Some(0.0), ..Default::default() };
        let strip = |o: &BuyNextOut| {
            let mut j = o.to_json();
            j.as_object_mut().unwrap().remove("seconds");
            (j, o.results_json())
        };
        let a = buy_next(g.clone(), &town, &opts, &mut |_| {}, &mut |_, _, _| {});
        let base = Arc::new(town.clone());
        // one batch after another through the task wire, each task's result noted as the site does
        let drive = |skip: &dyn Fn(&Task) -> bool| -> (BuyNextOut, Vec<usize>, Vec<String>) {
            let mut job = BuyJob::new(g.clone(), &town, &opts, true);
            let mut done: Vec<(u64, Vec<Done>)> = Vec::new();
            let mut counts = Vec::new();
            let mut phases: Vec<String> = Vec::new();
            loop {
                let bs = job.next(std::mem::take(&mut done));
                if job.ended() {
                    return (job.out().unwrap(), counts, phases);
                }
                assert!(!bs.is_empty() || !done.is_empty());
                for (id, b) in bs {
                    let f = job.fixed().with_pocket0(b.pocket0);
                    let wired = wire::batch_of(&wire::batch_json(&b), &base).unwrap();
                    let mut ds = Vec::new();
                    for (i, t) in b.tasks.iter().enumerate() {
                        assert!(t.weight(b.fid) > 0.0);
                        let d = if skip(t) { t.skipped(&b, &g) } else { run_task(&f, &wired, i) };
                        let d = wire::done_of(&wire::done_json(&d), &base).unwrap();
                        if job.note(&b, i, &d) {
                            counts.push(job.so_far().unwrap().rows.len());
                        }
                        ds.push(d);
                    }
                    if !phases.contains(&b.phase) {
                        phases.push(b.phase.clone());
                    }
                    done.push((id, ds));
                }
            }
        };
        let (b, counts, phases) = drive(&|_| false);
        assert_eq!(strip(&a), strip(&b));
        assert!(phases.iter().all(|p| ["base", "score", "deep", "relaid", "order"].contains(&p.as_str())), "{:?}", phases);
        assert!(!counts.is_empty() && *counts.last().unwrap() > 0, "no ranking before the end");
        assert!(a.rows.iter().any(|r| r.rough != Some(true)), "no row was checked closely");
        let first_rough = a.rows.iter().position(|r| r.rough == Some(true) && !r.unlocks()).unwrap_or(a.rows.len());
        assert!(a.rows[first_rough..].iter().all(|r| r.rough == Some(true)), "a rough row stands above a closely checked one");
        for r in &a.rows {
            assert!(a.results.contains_key(&r.key), "{} has no before and after", r.key);
        }
        assert!(a.rough_base.is_some() && a.results_json().get("base:rough").is_some());
        // the soonest payback first among the closely checked (houses that unlock a character before them)
        let close: Vec<&BuyRow> = a.rows.iter().filter(|r| r.rough != Some(true) && !r.unlocks()).collect();
        let pb = |r: &BuyRow| r.payback().unwrap_or(f64::INFINITY);
        assert!(close.windows(2).all(|w| pb(w[0]) <= pb(w[1])));
        // every row's gain is what its resources are worth (and a little build progress and xp): nothing else counts
        for r in &a.rows {
            let d = r.rates_delta.as_ref().unwrap();
            let worth: f64 = d.iter().map(|(k, v)| a.values.get(k).copied().unwrap_or(0.0) * v).sum();
            let gain = r.gain_h.unwrap();
            assert!((gain - worth).abs() <= 25.0 + 0.1 * gain.abs(), "{}: gain {} but its resources are worth {}", r.key, gain, worth);
        }
        // a replacement is only there when it beats upgrading the same tiles
        for r in a.rows.iter().filter(|r| r.kind == "replace") {
            if let Some(u) = r.upgrade_gain_h {
                assert!(u < r.gain_h.unwrap(), "{}: upgrading the same tiles brings {}", r.key, u);
            }
        }
        // the page's layout: the town's own is the same run; a moved building is where the page has it in the base
        let l: Vec<[i64; 4]> = town.buildings.iter().map(|b| [b.id, b.x, b.y, b.rotation]).collect();
        let same = buy_next(g.clone(), &town, &BuyNextOpts { layout: Some(l), ..opts.clone() }, &mut |_| {}, &mut |_, _, _| {});
        assert_eq!(strip(&a), strip(&same));
        let m = town.buildings.iter().find(|b| b.state == "kNormal").unwrap();
        let mv = vec![[m.id, m.x + 1, m.y, m.rotation]];
        let launch = Launch { x: 9.0, aim: [0.0, 1.0], order: None, staff: None };
        let job = BuyJob::new(g.clone(), &town, &BuyNextOpts { layout: Some(mv), launch: Some(launch.clone()), ..opts.clone() }, true);
        assert_eq!(job.town.buildings.iter().find(|b| b.id == m.id).unwrap().x, m.x + 1);
        assert_eq!(job.town.last_harvest.as_ref().unwrap().x, 9.0);
        // every land and every replacement stopped, and the first search of each kind: the run still ends with a ranking
        let (c, _, _) = drive(&|t| matches!(t, Task::LandBuild { .. } | Task::Bare { .. } | Task::Replace { .. } | Task::Seed { .. } | Task::Pick { .. }));
        assert!(!c.rows.is_empty());
        assert!(c.rows.iter().all(|r| r.kind != "land" && r.kind != "replace"));
        let (d, _, _) = drive(&|t| matches!(t, Task::Deep { .. } | Task::Build { .. }));
        assert!(d.rows.iter().all(|r| r.rough == Some(true)));
    }

    #[test]
    fn thin_keeps_an_even_share() {
        assert_eq!(thin(vec![1, 2, 3], 5), vec![1, 2, 3]);
        let v = thin((0..100).collect::<Vec<i32>>(), 10);
        assert_eq!(v, (0..10).map(|k| k * 10).collect::<Vec<i32>>());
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
