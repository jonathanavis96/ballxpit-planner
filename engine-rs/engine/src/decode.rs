//! Decode a save (meta1.yankai) into the JSON tools/decode_save.py writes to data/save.json
//! (web/engine/src/decode.ts). Grid: 5x5 chunks of 8x6 tiles, tile = 1.125 world units.

use crate::gamedata::GameData;
use crate::odin::{parse_odin, Node, OdinError, OV};
use crate::py::py_round;
use crate::town::Launch;
use serde_json::{Map, Value};

pub const TILE: f64 = 1.125;
pub const CHUNK_W: i64 = 8;
pub const CHUNK_H: i64 = 6;
pub const CHUNKS: i64 = 5;

fn get<'a>(d: &'a OV, k: &str) -> Option<&'a OV> {
    d.get(k)
}

fn getj(d: &OV, k: &str) -> Value {
    get(d, k).map(|v| v.to_json()).unwrap_or(Value::Null)
}

/// Python `table[i] if isinstance(i, int) and 0 <= i < len(table) else i`.
fn enum_name(table: &[String], i: Option<&OV>) -> Value {
    let v = match i {
        Some(OV::Bool(b)) => Some(*b as i64),
        Some(OV::Int(x)) => Some(*x),
        Some(OV::UInt(x)) => Some(*x as i64),
        _ => None,
    };
    if let Some(v) = v {
        if v >= 0 && (v as usize) < table.len() {
            return Value::from(table[v as usize].clone());
        }
    }
    i.map(|x| x.to_json()).unwrap_or(Value::Null)
}

/// Python iteration of `arr(x) or []`.
fn iter_of(x: Option<&OV>) -> Vec<OV> {
    let a = match x {
        None => return vec![],
        Some(v) => v.arr(),
    };
    if !a.truthy() {
        return vec![];
    }
    match a {
        OV::Arr(l) => l.clone(),
        OV::Node(n) => n.fields.iter().map(|(k, _)| OV::Str(k.clone())).collect(),
        OV::Str(s) => s.chars().map(|c| OV::Str(c.to_string())).collect(),
        _ => vec![],
    }
}

fn res(gd: &GameData, x: Option<&OV>) -> Value {
    let mut out = Map::new();
    for (i, v) in iter_of(x).iter().enumerate() {
        if i < gd.enums.resources.len() {
            out.insert(gd.enums.resources[i].clone(), v.to_json());
        }
    }
    Value::Object(out)
}

fn cost(gd: &GameData, c: Option<&OV>) -> Value {
    match c {
        Some(c @ OV::Node(_)) => res(gd, get(c, "Num")),
        _ => Value::Null,
    }
}

fn is_emptyish(v: &Value) -> bool {
    match v {
        Value::Null => true,
        Value::Array(a) => a.is_empty(),
        Value::Object(o) => o.is_empty(),
        _ => false,
    }
}

fn ge0(v: Option<&OV>) -> bool {
    match v {
        Some(OV::Bool(_)) => true,
        Some(x) => x.as_f64().map(|f| f >= 0.0).unwrap_or(false),
        None => false,
    }
}

const UNPARSED_KNOWN: [&str; 32] = [
    "VersionNum", "NumResources", "TotalResources", "NumIdleResources", "MarketResources", "CurDay", "ElevatorLvl",
    "ElevatorDLCLvl", "WarRoomLevel", "LastLevel", "LastChar", "CharUnlockOrder", "CharWorkerOrder", "DidHarvestToday",
    "NumHarvests", "BaseChunks", "Buildings", "Chars", "Blueprints", "LvlData", "NumBuildingsBuilt",
    "NumBuildingsConstructed", "NumResourcesConstructed", "NumBuildingsUpgraded", "NumResourcesUpgraded",
    "NumBattlesPlayed", "NumKills", "NumBossWavesCompleted", "NumBossBlueprintsDropped", "PlayTime", "WorldTime",
    "EggDropRate",
];
const STAT_KEYS: [&str; 12] = [
    "NumBuildingsBuilt", "NumBuildingsConstructed", "NumResourcesConstructed", "NumBuildingsUpgraded",
    "NumResourcesUpgraded", "NumBattlesPlayed", "NumKills", "NumBossWavesCompleted", "NumBossBlueprintsDropped",
    "PlayTime", "WorldTime", "EggDropRate",
];

fn list(x: Option<&OV>) -> Vec<OV> {
    match x.map(|v| v.arr()) {
        Some(OV::Arr(a)) => a.clone(),
        _ => vec![],
    }
}

fn num(v: Option<&OV>) -> f64 {
    v.and_then(|x| x.as_f64()).unwrap_or(f64::NAN)
}

/// Decode an already-parsed Odin tree. `source` is the file name decode_save.py records.
pub fn decode_tree(raw: &OV, gd: &GameData, source: &str) -> Value {
    let r = raw;
    let e = &gd.enums;
    let mut out = Map::new();
    out.insert("source".into(), Value::from(source));
    out.insert("version".into(), getj(r, "VersionNum"));
    out.insert("cur_day".into(), getj(r, "CurDay"));
    out.insert("resources".into(), res(gd, get(r, "NumResources")));
    out.insert("total_resources_ever".into(), res(gd, get(r, "TotalResources")));
    out.insert("idle_resources_pending".into(), res(gd, get(r, "NumIdleResources")));
    out.insert("market_resources".into(), res(gd, get(r, "MarketResources")));
    out.insert("elevator_lvl".into(), getj(r, "ElevatorLvl"));
    out.insert("elevator_dlc_lvl".into(), getj(r, "ElevatorDLCLvl"));
    out.insert("war_room_level".into(), enum_name(&e.level_type, get(r, "WarRoomLevel")));
    out.insert("last_level".into(), enum_name(&e.level_type, get(r, "LastLevel")));
    out.insert("last_char".into(), enum_name(&e.char_type, get(r, "LastChar")));
    out.insert(
        "char_unlock_order".into(),
        Value::Array(iter_of(get(r, "CharUnlockOrder")).iter().map(|c| enum_name(&e.char_type, Some(c))).collect()),
    );
    out.insert(
        "char_worker_order".into(),
        Value::Array(iter_of(get(r, "CharWorkerOrder")).iter().map(|c| enum_name(&e.char_type, Some(c))).collect()),
    );
    out.insert("did_harvest_today".into(), getj(r, "DidHarvestToday"));
    out.insert("num_harvests".into(), getj(r, "NumHarvests"));
    let mut stats = Map::new();
    for k in STAT_KEYS {
        stats.insert(k.into(), getj(r, k));
    }
    out.insert("stats".into(), Value::Object(stats));

    // chunks
    let mut chunks = Vec::new();
    for row in list(get(r, "BaseChunks")) {
        for c in list(Some(&row)) {
            let mut stone = 0;
            for col in iter_of(get(&c, "Tiles")) {
                if let OV::Arr(a) = col.arr() {
                    for v in a {
                        if matches!(v, OV::Int(1) | OV::UInt(1) | OV::Bool(true)) {
                            stone += 1;
                        }
                    }
                }
            }
            let mut m = Map::new();
            m.insert("cx".into(), getj(&c, "X"));
            m.insert("cy".into(), getj(&c, "Y"));
            m.insert("purchased".into(), getj(&c, "IsPurchased"));
            m.insert("stone_road_tiles".into(), Value::from(stone));
            chunks.push(Value::Object(m));
        }
    }
    out.insert("chunks".into(), Value::Array(chunks));

    // buildings
    let mut blds: Vec<(i64, usize, Value)> = Vec::new();
    let mut occ: indexmap::IndexMap<String, Vec<Value>> = indexmap::IndexMap::new();
    for (bi, b) in list(get(r, "Buildings")).iter().enumerate() {
        let t = enum_name(&e.building_type, get(b, "Type"));
        let info = t.as_str().and_then(|s| gd.bdef(s));
        let ts = match info {
            Some(d) => d.tile_size,
            None => Some([1, 1]),
        };
        let [w0, h0] = ts.expect("building type has no tile size");
        let rot = get(b, "Rotation").and_then(|v| v.as_i64()).unwrap_or(0);
        let (mut w, mut h) = (w0, h0);
        if rot.rem_euclid(2) == 1 {
            std::mem::swap(&mut w, &mut h);
        }
        let bx = num(get(b, "X"));
        let by = num(get(b, "Y"));
        let gx = py_round(bx / TILE - w as f64 / 2.0 + 0.5) as i64;
        let gy = py_round(by / TILE - h as f64 / 2.0 + 0.5) as i64;
        let fpc = crate::gamedata::footprint_cells(info.and_then(|d| d.grid.as_ref()), w0, h0, rot);
        let cells: Vec<(i64, i64)> = fpc.iter().map(|(dx, dy)| (gx + dx, gy + dy)).collect();
        let la = get(b, "LauncherAimDir");
        let la_arr = la.map(|v| v.arr().clone());
        let wc = if b.get("WorkerChar").is_some() { get(b, "WorkerChar") } else { None };
        let wc_ge0 = match wc {
            None => true, // getOr(b, "WorkerChar", -1) -> -1 -> false
            Some(_) => ge0(wc),
        };
        let wc_ge0 = if wc.is_none() { false } else { wc_ge0 };
        let id = get(b, "Id").and_then(|v| v.as_i64()).unwrap_or(0);
        let mut rec: Vec<(&str, Value)> = vec![
            ("id", getj(b, "Id")),
            ("type", t.clone()),
            ("name", info.and_then(|d| d.name.clone()).map(Value::from).unwrap_or(Value::Null)),
            ("cat", info.and_then(|d| d.cat.clone()).map(Value::from).unwrap_or(Value::Null)),
            ("x", Value::from(gx)),
            ("y", Value::from(gy)),
            ("w", Value::from(w)),
            ("h", Value::from(h)),
            ("world", Value::Array(vec![getj(b, "X"), getj(b, "Y")])),
            ("rotation", Value::from(rot)),
            ("upgrade_lvl", getj(b, "UpgradeLvl")),
            ("upgrade_pts", getj(b, "UpgradePts")),
            ("state", enum_name(&e.building_state, get(b, "CurState"))),
            (
                "scaffold_bounces_needed",
                info.and_then(|d| d.scaffold_bounces).map(|v| Value::from(v as i64)).unwrap_or(Value::Null),
            ),
            ("resources_spent", cost(gd, get(b, "ResourcesSpent"))),
            ("held_resources", cost(gd, get(b, "HeldResources"))),
            ("worker_char", if wc_ge0 { enum_name(&e.char_type, get(b, "WorkerChar")) } else { Value::Null }),
            ("cur_task_secs", getj(b, "CurTaskSecs")),
            ("num_bounces_this_harvest", getj(b, "NumBouncesThisHarvest")),
            ("launcher_aim", {
                match &la_arr {
                    Some(a) if a.truthy() => a.to_json(),
                    _ => {
                        let d = match la {
                            Some(l) if l.truthy() => get(l, "$items").map(|v| v.to_json()),
                            _ => None,
                        };
                        d.unwrap_or(Value::Null)
                    }
                }
            }),
            ("launcher_hit_buildings", get(b, "LauncherHitBuildings").map(|v| v.arr().to_json()).unwrap_or(Value::Null)),
            ("cells", Value::Array(cells.iter().map(|(x, y)| Value::from(vec![*x, *y])).collect())),
        ];
        rec.retain(|(k, v)| *k == "worker_char" || !is_emptyish(v));
        let mut m = Map::new();
        for (k, v) in rec {
            m.insert(k.to_string(), v);
        }
        blds.push((id, bi, Value::Object(m)));
        for (cx, cy) in &cells {
            occ.entry(format!("{},{}", cx, cy)).or_default().push(getj(b, "Id"));
        }
    }
    blds.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.cmp(&b.1)));
    out.insert("buildings".into(), Value::Array(blds.into_iter().map(|x| x.2).collect()));
    let mut overlaps = Map::new();
    for (k, v) in occ {
        if v.len() > 1 {
            overlaps.insert(k, Value::Array(v));
        }
    }
    out.insert("cell_overlaps".into(), Value::Object(overlaps));

    // characters
    let mut chars = Vec::new();
    for c in list(get(r, "Chars")) {
        let t = enum_name(&e.char_type, get(&c, "Type"));
        let wb = get(&c, "WorkerBuildingId");
        let wb_ok = wb.is_some() && ge0(wb);
        let mut hu = Map::new();
        for h in iter_of(get(&c, "HarvestUpgrades")) {
            let k = enum_name(&e.harvest_upgrade, get(&h, "Type"));
            let key = match &k {
                Value::String(s) => s.clone(),
                other => other.to_string(),
            };
            hu.insert(key, getj(&h, "Lvl"));
        }
        let mut bs = Map::new();
        let stats = iter_of(get(&c, "BonusStats"));
        for i in 0..e.stat.len().min(stats.len()) {
            bs.insert(e.stat[i].clone(), stats[i].to_json());
        }
        let cd = t.as_str().and_then(|s| gd.characters.get(s));
        let mut m = Map::new();
        m.insert("type".into(), t.clone());
        m.insert("name".into(), cd.and_then(|d| d.name.clone()).map(Value::from).unwrap_or(Value::Null));
        m.insert("unlocked".into(), getj(&c, "IsUnlocked"));
        m.insert("lvl".into(), getj(&c, "Lvl"));
        m.insert("cur_xp".into(), getj(&c, "CurXP"));
        m.insert("num_battles".into(), getj(&c, "NumBattles"));
        m.insert("state".into(), enum_name(&e.char_state, get(&c, "CurState")));
        m.insert("worker_building_id".into(), if wb_ok { getj(&c, "WorkerBuildingId") } else { Value::Null });
        m.insert(
            "worker_building_type".into(),
            if wb_ok { enum_name(&e.building_type, get(&c, "WorkerBuildingType")) } else { Value::Null },
        );
        m.insert("harvest_upgrades".into(), Value::Object(hu));
        m.insert("bonus_stats".into(), Value::Object(bs));
        m.insert("num_times_rerolled".into(), getj(&c, "NumTimesRerolled"));
        chars.push(Value::Object(m));
    }
    out.insert("chars".into(), Value::Array(chars));

    // blueprints
    let mut bps = Vec::new();
    for (i, bp) in list(get(r, "Blueprints")).iter().enumerate() {
        if matches!(bp, OV::Null) {
            continue;
        }
        let tgt = get(bp, "TgtBuilding").cloned().unwrap_or(OV::Int(i as i64));
        let t = enum_name(&e.building_type, Some(&tgt));
        let info = t.as_str().and_then(|s| gd.bdef(s));
        let mut m = Map::new();
        m.insert("type".into(), t.clone());
        m.insert("name".into(), info.and_then(|d| d.name.clone()).map(Value::from).unwrap_or(Value::Null));
        m.insert("has".into(), getj(bp, "HasBlueprint"));
        m.insert("seen_in_build_menu".into(), getj(bp, "SeenInBuildMenu"));
        bps.push(Value::Object(m));
    }
    out.insert("blueprints".into(), Value::Array(bps));

    // level progress
    let mut lv = Vec::new();
    for (i, d) in iter_of(get(r, "LvlData")).iter().enumerate() {
        let n: &Node = match d.node() {
            Some(n) => n,
            None => continue,
        };
        let mut m = Map::new();
        m.insert("level".into(), enum_name(&e.level_type, Some(&OV::Int(i as i64))));
        for (k, v) in &n.fields {
            if k.starts_with('$') {
                continue;
            }
            m.insert(k.clone(), if v.is_dict() { v.arr().to_json() } else { v.to_json() });
        }
        lv.push(Value::Object(m));
    }
    out.insert("level_data".into(), Value::Array(lv));
    let mut keys: Vec<String> = r
        .node()
        .map(|n| n.fields.iter().map(|(k, _)| k.clone()).filter(|k| !k.starts_with('$') && !UNPARSED_KNOWN.contains(&k.as_str())).collect())
        .unwrap_or_default();
    keys.sort();
    out.insert("unparsed_top_level_keys".into(), Value::from(keys));
    Value::Object(out)
}

/// readSave(bytes): the save as data/save.json.
pub fn read_save(bytes: &[u8], gd: &GameData, source: &str) -> Result<Value, OdinError> {
    Ok(decode_tree(&parse_odin(bytes, false)?, gd, source))
}

/// The 2026-12-02 launch tools/layout.py falls back to when a save has none.
pub fn default_launch() -> Launch {
    Launch { x: 18.98130226135254, aim: [0.9053872227668762, 0.42458686232566833], order: None, staff: None }
}

/// The save's last launch (LastHarvestX, LastHarvestAim), or None (x = 0 counts as none).
pub fn launch_of(raw: &OV) -> Option<Launch> {
    let x = raw.get("LastHarvestX")?.as_f64()?;
    let aim = raw.get("LastHarvestAim")?.get("$items")?.as_list()?;
    if x != 0.0 && !x.is_nan() && aim.len() == 2 {
        return Some(Launch { x, aim: [aim[0].as_f64()?, aim[1].as_f64()?], order: None, staff: None });
    }
    None
}

/// When the game wrote the save and its world clock then, as tools/layout_now.py decode() records it in save.json:
/// {seconds_since_2040 (SecondsSince2040, local time), world_time, last_harvest_world_time}; None without a timestamp.
pub fn saved_of(raw: &OV) -> Option<Value> {
    let n = |k: &str| raw.get(k).and_then(|x| x.as_f64()).map(Value::from).unwrap_or(Value::Null);
    let s = n("SecondsSince2040");
    if s.is_null() {
        return None;
    }
    Some(serde_json::json!({"seconds_since_2040": s, "world_time": n("WorldTime"), "last_harvest_world_time": n("LastHarvestWorldTime")}))
}

/// Decode and read the launch in one pass. The town carries `saved` (saved_of) when the save has a timestamp: the
/// website's one exact run is scored at the stock of the coming harvest from it (onesearch2), as layout_now.py's.
pub fn read_save_with_launch(bytes: &[u8], gd: &GameData, source: &str) -> Result<(Value, Option<Launch>), OdinError> {
    let raw = parse_odin(bytes, false)?;
    let mut town = decode_tree(&raw, gd, source);
    if let (Some(sv), Some(o)) = (saved_of(&raw), town.as_object_mut()) {
        o.insert("saved".into(), sv);
    }
    Ok((town, launch_of(&raw)))
}
