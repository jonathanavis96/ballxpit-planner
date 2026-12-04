//! The decoded save (data/save.json, decode_save.py) as the engine reads it, plus the launch and plan types.

use indexmap::IndexMap;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::sync::Arc;

/// A launch: world x, aim vector (y up) and optionally the worker order.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Launch {
    pub x: f64,
    pub aim: [f64; 2],
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub order: Option<Vec<String>>,
    /// Staffing: who works these buildings instead of the save's worker ({building id: character, None: nobody}); None:
    /// the save's workers (ScoreCtx::town_of, staffing.rs).
    #[serde(skip_serializing_if = "Option::is_none", default)]
    pub staff: Option<Staff>,
}

/// {building id: the character who works there, None: nobody}.
pub type Staff = BTreeMap<i64, Option<String>>;

/// JavaScript `String(v)` of a JSON scalar.
pub fn js_str(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => crate::py::js_num(n.as_f64().unwrap_or(f64::NAN)),
        Value::Bool(b) => b.to_string(),
        Value::Null => "null".into(),
        other => other.to_string(),
    }
}

/// Python truthiness of a JSON value.
pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map(|x| x != 0.0).unwrap_or(false),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn f(v: Option<&Value>) -> Option<f64> {
    v.and_then(|x| x.as_f64())
}

fn resmap(v: Option<&Value>) -> IndexMap<String, f64> {
    let mut m = IndexMap::new();
    if let Some(Value::Object(o)) = v {
        for (k, x) in o {
            m.insert(k.clone(), x.as_f64().unwrap_or(0.0));
        }
    }
    m
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TownBuilding {
    pub id: i64,
    /// String(b.type)
    pub ty: String,
    pub type_is_str: bool,
    pub name: Option<String>,
    pub x: i64,
    pub y: i64,
    pub rotation: i64,
    pub upgrade_lvl: i64,
    pub upgrade_pts: Option<f64>,
    /// String(b.state); "undefined" when the key is missing (as String(undefined) in the TS engine)
    pub state: String,
    pub state_val: Value,
    pub scaffold_bounces_needed: Option<f64>,
    pub held_resources: Option<IndexMap<String, f64>>,
    /// CurTaskSecs: a resource tile's regrowth timer, a harvester's visit timer (seconds; None when missing).
    pub cur_task_secs: Option<f64>,
    pub worker_char: Value,
    /// Everything spent on it (decode_save's "resources_spent": its build and upgrades), what dismantling it refunds.
    pub resources_spent: Option<IndexMap<String, f64>>,
    /// LauncherAimDir (decode_save's launcher_aim: [x, y] or {"$items": [x, y]}); None when missing.
    pub launcher_aim: Option<[f64; 2]>,
    /// The tiles it covers (decode_save's "cells"; empty when the save JSON has none).
    pub cells: Vec<(i64, i64)>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TownChar {
    pub ty: String,
    /// its name in the game ("The Shieldbearer")
    #[serde(default)]
    pub name: Option<String>,
    pub unlocked: Value,
    pub lvl: Option<f64>,
    pub num_battles: Option<f64>,
    pub state: Value,
    pub worker_building_id: Option<i64>,
    pub harvest_upgrades: IndexMap<String, f64>,
}

impl TownChar {
    pub fn state_is(&self, s: &str) -> bool {
        self.state.as_str() == Some(s)
    }
    pub fn upg(&self, k: &str) -> f64 {
        self.harvest_upgrades.get(k).copied().unwrap_or(0.0)
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Chunk {
    pub cx: i64,
    pub cy: i64,
    pub purchased: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Blueprint {
    pub ty: String,
    pub has: Value,
}

#[derive(Clone, Debug)]
pub struct Town {
    /// The save JSON as read (shared: a virtual save is a clone of the town, and this is most of its size).
    pub raw: Arc<Value>,
    pub cur_day: Value,
    pub resources: IndexMap<String, f64>,
    pub total_resources_ever: IndexMap<String, f64>,
    pub stats: serde_json::Map<String, Value>,
    pub chunks: Vec<Chunk>,
    pub buildings: Vec<TownBuilding>,
    pub chars: Vec<TownChar>,
    pub blueprints: Vec<Blueprint>,
    pub char_worker_order: Vec<String>,
    pub last_harvest: Option<Launch>,
}

impl Town {
    pub fn from_value(v: Value) -> Result<Town, String> {
        let o = v.as_object().ok_or("save JSON is not an object")?;
        let buildings = o
            .get("buildings")
            .and_then(|b| b.as_array())
            .ok_or("save JSON has no buildings")?
            .iter()
            .map(|b| {
                let ty = b.get("type").cloned().unwrap_or(Value::Null);
                let st = b.get("state").cloned();
                TownBuilding {
                    id: b.get("id").and_then(|x| x.as_i64()).unwrap_or(0),
                    ty: js_str(&ty),
                    type_is_str: ty.is_string(),
                    name: b.get("name").and_then(|x| x.as_str()).map(String::from),
                    x: b.get("x").and_then(|x| x.as_i64()).unwrap_or(0),
                    y: b.get("y").and_then(|x| x.as_i64()).unwrap_or(0),
                    rotation: b.get("rotation").and_then(|x| x.as_i64()).unwrap_or(0),
                    upgrade_lvl: b.get("upgrade_lvl").and_then(|x| x.as_i64()).unwrap_or(0),
                    upgrade_pts: f(b.get("upgrade_pts")),
                    state: st.as_ref().map(js_str).unwrap_or_else(|| "undefined".into()),
                    state_val: st.unwrap_or(Value::Null),
                    scaffold_bounces_needed: f(b.get("scaffold_bounces_needed")),
                    held_resources: b.get("held_resources").map(|h| resmap(Some(h))),
                    cur_task_secs: f(b.get("cur_task_secs")),
                    worker_char: b.get("worker_char").cloned().unwrap_or(Value::Null),
                    resources_spent: b.get("resources_spent").filter(|h| !h.is_null()).map(|h| resmap(Some(h))),
                    launcher_aim: b.get("launcher_aim").and_then(|v| v.get("$items").or(Some(v))).and_then(|v| v.as_array()).and_then(|a| {
                        Some([a.first()?.as_f64()?, a.get(1)?.as_f64()?])
                    }),
                    cells: b
                        .get("cells")
                        .and_then(|c| c.as_array())
                        .map(|a| {
                            a.iter()
                                .filter_map(|p| Some((p.get(0)?.as_i64()?, p.get(1)?.as_i64()?)))
                                .collect()
                        })
                        .unwrap_or_default(),
                }
            })
            .collect();
        let chars = o
            .get("chars")
            .and_then(|b| b.as_array())
            .map(|a| {
                a.iter()
                    .map(|c| TownChar {
                        ty: js_str(c.get("type").unwrap_or(&Value::Null)),
                        name: c.get("name").and_then(|x| x.as_str()).map(String::from),
                        unlocked: c.get("unlocked").cloned().unwrap_or(Value::Null),
                        lvl: f(c.get("lvl")),
                        num_battles: f(c.get("num_battles")),
                        state: c.get("state").cloned().unwrap_or(Value::Null),
                        worker_building_id: c.get("worker_building_id").and_then(|x| x.as_i64()),
                        harvest_upgrades: resmap(c.get("harvest_upgrades")),
                    })
                    .collect()
            })
            .unwrap_or_default();
        let chunks = o
            .get("chunks")
            .and_then(|b| b.as_array())
            .map(|a| {
                a.iter()
                    .map(|c| Chunk {
                        cx: c.get("cx").and_then(|x| x.as_i64()).unwrap_or(0),
                        cy: c.get("cy").and_then(|x| x.as_i64()).unwrap_or(0),
                        purchased: c.get("purchased").map(truthy).unwrap_or(false),
                    })
                    .collect()
            })
            .unwrap_or_default();
        let blueprints = o
            .get("blueprints")
            .and_then(|b| b.as_array())
            .map(|a| {
                a.iter()
                    .map(|c| Blueprint {
                        ty: js_str(c.get("type").unwrap_or(&Value::Null)),
                        has: c.get("has").cloned().unwrap_or(Value::Null),
                    })
                    .collect()
            })
            .unwrap_or_default();
        let char_worker_order = o
            .get("char_worker_order")
            .and_then(|b| b.as_array())
            .map(|a| a.iter().map(js_str).collect())
            .unwrap_or_default();
        let last_harvest = o.get("last_harvest").and_then(|l| serde_json::from_value::<Launch>(l.clone()).ok());
        Ok(Town {
            cur_day: o.get("cur_day").cloned().unwrap_or(Value::Null),
            resources: resmap(o.get("resources")),
            total_resources_ever: resmap(o.get("total_resources_ever")),
            stats: o.get("stats").and_then(|s| s.as_object()).cloned().unwrap_or_default(),
            chunks,
            buildings,
            chars,
            blueprints,
            char_worker_order,
            last_harvest,
            raw: Arc::new(v),
        })
    }

    pub fn from_json_str(s: &str) -> Result<Town, String> {
        Self::from_value(serde_json::from_str(s).map_err(|e| e.to_string())?)
    }

    /// The town with these buildings worked by these characters, as the game's own assign dialog leaves it
    /// (AssignWorkerUI.SelectItem: BuildingInst.RemoveWorker, CharMetaInst.SetWorking): a character with a new job works
    /// there and nowhere else; one who lost theirs is idle.
    pub fn with_staff(&self, staff: &Staff) -> Town {
        let mut t = self.clone();
        let named: Vec<&String> = staff.values().flatten().collect();
        for b in t.buildings.iter_mut() {
            match staff.get(&b.id) {
                Some(Some(c)) => b.worker_char = Value::from(c.clone()),
                Some(None) => b.worker_char = Value::Null,
                None if truthy(&b.worker_char) && named.iter().any(|c| **c == js_str(&b.worker_char)) => b.worker_char = Value::Null,
                None => {}
            }
        }
        for c in t.chars.iter_mut() {
            if let Some((id, _)) = staff.iter().find(|(_, w)| w.as_deref() == Some(c.ty.as_str())) {
                c.state = Value::from("kWorking");
                c.worker_building_id = Some(*id);
            } else if c.worker_building_id.map(|id| staff.contains_key(&id)).unwrap_or(false) {
                c.state = Value::from("kIdle");
                c.worker_building_id = None;
            }
        }
        t
    }

    pub fn stat(&self, k: &str) -> f64 {
        self.stats.get(k).and_then(|v| v.as_f64()).unwrap_or(0.0)
    }
}

/// A plan's final positions (data/layout-moves*.json "final").
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct PlanEntry {
    pub id: i64,
    pub pos: [i64; 3],
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub planned: bool,
    #[serde(default, rename = "type", skip_serializing_if = "Option::is_none")]
    pub ty: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Plan {
    pub final_: Vec<PlanEntry>,
}

impl Plan {
    pub fn from_value(v: &Value) -> Result<Plan, String> {
        let fin = v.get("final").and_then(|x| x.as_array()).ok_or("plan has no 'final' list")?;
        let mut out = Vec::new();
        for e in fin {
            let id = e.get("id").and_then(|x| x.as_i64()).ok_or("plan entry without id")?;
            let p = e.get("pos").and_then(|x| x.as_array()).ok_or("plan entry without pos")?;
            let g = |i: usize| p.get(i).and_then(|x| x.as_f64()).unwrap_or(0.0) as i64;
            out.push(PlanEntry {
                id,
                pos: [g(0), g(1), g(2)],
                planned: e.get("planned").map(truthy).unwrap_or(false),
                ty: e.get("type").and_then(|x| x.as_str()).map(String::from),
            });
        }
        Ok(Plan { final_: out })
    }
}

/// Bottom-left tile and rotation per building id.
pub type Layout = std::collections::BTreeMap<i64, (i64, i64, i64)>;
