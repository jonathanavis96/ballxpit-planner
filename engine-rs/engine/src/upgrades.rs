//! Every building's next upgrade (tools/upgrades_available.py classify, web/engine/src/upgrades.ts).

use crate::gamedata::{BoolOrList, BuildingDef, GameData, ResourceMap};
use crate::py::{js_num, py_round};
use crate::town::Town;
use indexmap::IndexMap;
use serde_json::{json, Map, Value};

pub const RES: [&str; 4] = ["kGold", "kWheat", "kWood", "kStone"];
pub fn res_names(k: &str) -> Option<&'static str> {
    match k {
        "kGold" => Some("gold"),
        "kWheat" => Some("wheat"),
        "kWood" => Some("wood"),
        "kStone" => Some("stone"),
        _ => None,
    }
}

/// A JSON number: an integer when the value is whole (as JSON.stringify prints it), else a float.
pub fn jnum(v: f64) -> Value {
    if v.fract() == 0.0 && v.abs() < 9.0e15 {
        Value::from(v as i64)
    } else {
        Value::from(v)
    }
}

pub fn mult(lvl: i64, stat_scaling: bool) -> f64 {
    if stat_scaling {
        return (lvl * lvl + 1) as f64;
    }
    for (top, k) in [(4, 0.5), (9, 2.0), (14, 4.0), (19, 8.0), (24, 16.0), (29, 32.0)] {
        if lvl <= top {
            return 1.0 + k * lvl as f64;
        }
    }
    1.0 + 64.0 * lvl as f64
}

/// Cost of upgrading from stored level lvl.
pub fn next_cost(d: Option<&BuildingDef>, lvl: i64) -> ResourceMap {
    let mut out = ResourceMap::new();
    if let Some(table) = d.and_then(|d| d.upgrade_cost.as_ref()) {
        if !table.is_empty() && lvl < table.len() as i64 {
            for (k, v) in &table[lvl as usize] {
                if *v != 0.0 {
                    out.insert(k.clone(), *v);
                }
            }
            return out;
        }
    }
    let m = mult(lvl, d.and_then(|d| d.stat_scaling.as_ref()).map(|s| !s.is_empty()).unwrap_or(false));
    if let Some(d) = d {
        for (k, v) in &d.base_upgrade_cost {
            if *v != 0.0 {
                out.insert(k.clone(), py_round(v * m));
            }
        }
    }
    out
}

/// None: no resource upgrades; Some(ok): whether stored level lvl can be upgraded.
pub fn can_upgrade(d: Option<&BuildingDef>, lvl: i64) -> Option<bool> {
    match d.and_then(|d| d.can_upgrade.as_ref()) {
        None => None,
        Some(BoolOrList::Bool(b)) => Some(*b),
        Some(BoolOrList::List(l)) => Some(lvl >= 0 && (lvl as usize) < l.len() && l[lvl as usize]),
    }
}

pub fn max_level(d: Option<&BuildingDef>) -> Option<i64> {
    match d.and_then(|d| d.can_upgrade.as_ref()) {
        Some(BoolOrList::List(f)) => {
            let i = f.iter().position(|ok| !*ok);
            Some(i.map(|i| i as i64).unwrap_or(f.len() as i64 - 1) + 1)
        }
        _ => None,
    }
}

pub const HEADS: [(&str, &str); 5] = [
    ("afford", "Affordable now"),
    ("short", "Not affordable yet"),
    ("busy", "Under construction or upgrading"),
    ("max", "At max level"),
    ("none", "Not upgradable with resources"),
];

#[derive(Clone, Debug)]
pub struct ClassifyRow {
    pub id: i64,
    pub name: Option<String>,
    pub lvl: i64,
    pub x: i64,
    pub y: i64,
    pub label: String,
    pub state: Value,
    pub cost: Option<ResourceMap>,
    pub short: Option<ResourceMap>,
}

fn resmap_json(m: &ResourceMap) -> Value {
    Value::Object(m.iter().map(|(k, v)| (k.clone(), jnum(*v))).collect())
}

impl ClassifyRow {
    pub fn to_json(&self) -> Value {
        let mut m = Map::new();
        m.insert("id".into(), Value::from(self.id));
        if let Some(n) = &self.name {
            m.insert("name".into(), Value::from(n.clone()));
        }
        m.insert("lvl".into(), Value::from(self.lvl));
        m.insert("x".into(), Value::from(self.x));
        m.insert("y".into(), Value::from(self.y));
        m.insert("label".into(), Value::from(self.label.clone()));
        m.insert("state".into(), self.state.clone());
        if let Some(c) = &self.cost {
            m.insert("cost".into(), resmap_json(c));
        }
        if let Some(s) = &self.short {
            m.insert("short".into(), resmap_json(s));
        }
        Value::Object(m)
    }
}

pub type Classified = IndexMap<&'static str, Vec<ClassifyRow>>;

fn name_str(n: &Option<String>) -> String {
    n.clone().unwrap_or_else(|| "undefined".into())
}

/// upgrades_available.classify(save, defs).
pub fn classify(town: &Town, gd: &GameData) -> Classified {
    let have = &town.resources;
    let mut rows: Classified = IndexMap::new();
    for (k, _) in HEADS {
        rows.insert(k, Vec::new());
    }
    for b in &town.buildings {
        let d = if b.type_is_str { gd.bdef(&b.ty) } else { None };
        let lvl = b.upgrade_lvl;
        let mut row = ClassifyRow {
            id: b.id,
            name: b.name.clone(),
            lvl: lvl + 1,
            x: b.x,
            y: b.y,
            label: format!("{} (level {}) at ({},{})", name_str(&b.name), lvl + 1, b.x, b.y),
            state: b.state_val.clone(),
            cost: None,
            short: None,
        };
        if b.state_val.as_str() != Some("kNormal") {
            rows.get_mut("busy").unwrap().push(row);
            continue;
        }
        let ok = can_upgrade(d, lvl);
        if ok != Some(true) {
            rows.get_mut(if ok.is_none() { "none" } else { "max" }).unwrap().push(row);
            continue;
        }
        let cost = next_cost(d, lvl);
        let mut short = ResourceMap::new();
        for (k, v) in &cost {
            let h = have.get(k).copied().unwrap_or(0.0);
            if *v > h {
                short.insert(k.clone(), v - h);
            }
        }
        let key = if short.is_empty() { "afford" } else { "short" };
        row.cost = Some(cost);
        row.short = Some(short);
        rows.get_mut(key).unwrap().push(row);
    }
    rows
}

pub fn classify_json(c: &Classified) -> Value {
    Value::Object(c.iter().map(|(k, v)| (k.to_string(), Value::Array(v.iter().map(|r| r.to_json()).collect()))).collect())
}

/// What going from stored level lvl to lvl + 1 gives: (text, changes [{param, from, to}]).
pub fn next_level_gives(d: Option<&BuildingDef>, lvl: i64) -> (String, Vec<Value>) {
    let d = match d {
        Some(d) => d,
        None => return (String::new(), vec![]),
    };
    let cur = if lvl >= 0 { d.levels.get(lvl as usize) } else { None };
    let nxt = d.levels.get((lvl + 1).max(0) as usize);
    let mut changes: Vec<(String, Option<String>, Option<String>)> = Vec::new();
    if let (Some(c), Some(n)) = (cur, nxt) {
        let mut keys: Vec<&String> = c.params.keys().collect();
        for k in n.params.keys() {
            if !keys.contains(&k) {
                keys.push(k);
            }
        }
        for k in keys {
            let a = c.params.get(k).cloned();
            let b = n.params.get(k).cloned();
            if a != b {
                changes.push((k.clone(), a, b));
            }
        }
    }
    let r0 = d.range.as_ref().and_then(|r| r.at_exact(lvl));
    let r1 = d.range.as_ref().and_then(|r| r.at_exact(lvl + 1));
    if let (Some(a), Some(b)) = (r0, r1) {
        if a != b {
            changes.push(("range".into(), Some(js_num(a / 1.125)), Some(js_num(b / 1.125))));
        }
    }
    let mut text = String::new();
    if let Some(n) = nxt {
        let same: Vec<&String> = cur.map(|c| c.text.iter().collect()).unwrap_or_default();
        text = n.text.iter().filter(|s| !same.contains(s)).cloned().collect::<Vec<_>>().join(" ");
    }
    if text.is_empty() && !changes.is_empty() {
        text = changes
            .iter()
            .map(|(p, f, t)| format!("{} {} -> {}", p, f.clone().unwrap_or("-".into()), t.clone().unwrap_or("-".into())))
            .collect::<Vec<_>>()
            .join(", ");
    }
    let ch = changes.into_iter().map(|(p, f, t)| json!({"param": p, "from": f, "to": t})).collect();
    (text, ch)
}

/// upgrades(gd, town): every building's next upgrade (docs/contracts.md UpgradeRow).
pub fn upgrades(gd: &GameData, town: &Town) -> Value {
    let mut out = Vec::new();
    for (state, rows) in classify(town, gd) {
        for r in rows {
            let b = town.buildings.iter().find(|b| b.id == r.id).unwrap();
            let d = gd.bdef(&b.ty);
            let lvl = b.upgrade_lvl;
            let open = state == "afford" || state == "short";
            let (text, changes) = if open { next_level_gives(d, lvl) } else { (String::new(), vec![]) };
            out.push(json!({
                "id": r.id, "type": b.ty, "name": r.name, "level": r.lvl, "maxLevel": max_level(d), "state": state,
                "buildingState": r.state, "x": r.x, "y": r.y, "label": r.label,
                "cost": r.cost.as_ref().map(resmap_json), "shortBy": r.short.as_ref().map(resmap_json),
                // GetUpgradeTgt is constant from level 10 (the table's last entry): a statue past it still has its number
                "buildPoints": if open { d.and_then(|d| d.upgrade_pts.as_ref()).and_then(|u| u.at(lvl)).map(jnum) } else { None },
                "nextEffect": text, "nextChanges": changes,
            }));
        }
    }
    Value::Array(out)
}

/// The text tools/upgrades_available.py prints.
pub fn upgrades_text(town: &Town, gd: &GameData) -> String {
    let have = &town.resources;
    let mut lines = vec![format!(
        "Have: {}",
        RES.iter()
            .map(|k| format!("{} {}", js_num(have.get(*k).copied().unwrap_or(0.0)), res_names(k).unwrap()))
            .collect::<Vec<_>>()
            .join(", ")
    )];
    let rows = classify(town, gd);
    let fmt = |m: &ResourceMap| {
        m.iter()
            .map(|(k, v)| format!("{} {}", js_num(*v), res_names(k).map(String::from).unwrap_or_else(|| k.clone())))
            .collect::<Vec<_>>()
            .join(", ")
    };
    for (key, head) in HEADS {
        let mut txt: Vec<String> = Vec::new();
        for r in &rows[key] {
            if key == "busy" {
                txt.push(format!("{}: {}", r.label, crate::town::js_str(&r.state)));
            } else if key == "max" || key == "none" {
                txt.push(r.label.clone());
            } else if r.short.as_ref().map(|s| !s.is_empty()).unwrap_or(false) {
                txt.push(format!(
                    "{} -> level {}: {}  (short {})",
                    r.label,
                    r.lvl + 1,
                    fmt(r.cost.as_ref().unwrap()),
                    fmt(r.short.as_ref().unwrap())
                ));
            } else {
                txt.push(format!("{} -> level {}: {}", r.label, r.lvl + 1, fmt(r.cost.as_ref().unwrap())));
            }
        }
        lines.push(String::new());
        lines.push(format!("{} ({}):", head, txt.len()));
        txt.sort();
        for s in txt {
            lines.push(format!("  {}", s));
        }
    }
    lines.join("\n") + "\n"
}
