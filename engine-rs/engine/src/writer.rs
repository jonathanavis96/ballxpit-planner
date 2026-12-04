//! Write a layout into a save by patching positions in place (tools/save_layout.py `build` / `check`,
//! web/engine/src/writer.ts): Buildings[i].X, .Y (float32), .Rotation (int32), and ShouldRecalculateLaunchers = true
//! when anything moved; with a launch (the plan's launch_exact) also MetaSaveData.LastHarvestX and the two floats of
//! LastHarvestAim; with a staffing (the plan's "staffing", save_layout.py --staff) the jobs it changes, on both sides:
//! Buildings[].WorkerChar and the characters' Chars[].CurState / WorkerBuildingId / WorkerBuildingType. Every write is
//! re-parsed and verified; refusals are worded as the Python writer words them.

use crate::decode::{CHUNKS, CHUNK_H, CHUNK_W, TILE};
use crate::gamedata::{footprint_cells, GameData};
use crate::odin::{parse_odin, OV};
use crate::fdlibm::{atan2, degrees};
use crate::py::{py_fmt_f, py_hypot, py_list, py_round, py_tuple};
use indexmap::IndexMap;
use serde_json::Value;
use std::collections::{HashMap, HashSet};

pub const GRID_W: i64 = CHUNK_W * CHUNKS;
pub const GRID_H: i64 = CHUNK_H * CHUNKS;

pub type Pos = [i64; 3];

#[derive(Debug, Clone)]
pub enum WriteError {
    /// A plan the writer will not apply; the reason as tools/save_layout.py gives it.
    Refused(String),
    /// Anything else (a broken save the Python tool would crash on).
    Other(String),
}
impl std::fmt::Display for WriteError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            WriteError::Refused(s) => write!(f, "REFUSED: {}", s),
            WriteError::Other(s) => write!(f, "{}", s),
        }
    }
}
type R<T> = Result<T, WriteError>;
fn refuse<T>(s: String) -> R<T> {
    Err(WriteError::Refused(s))
}

fn buildings(root: &OV) -> Vec<&OV> {
    match root.get("Buildings").map(|b| b.arr()) {
        Some(OV::Arr(a)) => a.iter().collect(),
        _ => vec![],
    }
}

fn bid(b: &OV) -> i64 {
    b.get("Id").and_then(|v| v.as_i64()).unwrap_or(0)
}

fn btype(gd: &GameData, b: &OV) -> R<String> {
    let ti = b.get("Type").and_then(|v| v.as_i64());
    match ti.and_then(|i| if i >= 0 { gd.enums.building_type.get(i as usize) } else { None }) {
        Some(t) => Ok(t.clone()),
        None => Err(WriteError::Other(format!(
            "building {}: unknown type index {}",
            bid(b),
            b.get("Type").map(|v| format!("{:?}", v)).unwrap_or_default()
        ))),
    }
}

fn tile_size(gd: &GameData, t: &str, rot: i64) -> (i64, i64) {
    let ts = gd.bdef(t).and_then(|d| d.tile_size).unwrap_or([1, 1]);
    if rot.rem_euclid(2) == 1 {
        (ts[1], ts[0])
    } else {
        (ts[0], ts[1])
    }
}

fn grid_pos(gd: &GameData, b: &OV) -> R<Pos> {
    let t = btype(gd, b)?;
    let rot = b.get("Rotation").and_then(|v| v.as_i64()).unwrap_or(0);
    let (w, h) = tile_size(gd, &t, rot);
    let x = b.get("X").and_then(|v| v.as_f64()).unwrap_or(f64::NAN);
    let y = b.get("Y").and_then(|v| v.as_f64()).unwrap_or(f64::NAN);
    Ok([
        py_round(x / TILE - w as f64 / 2.0 + 0.5) as i64,
        py_round(y / TILE - h as f64 / 2.0 + 0.5) as i64,
        rot,
    ])
}

fn world_pos(gd: &GameData, t: &str, x: i64, y: i64, rot: i64) -> (f32, f32) {
    let (w, h) = tile_size(gd, t, rot);
    (((x as f64 + w as f64 / 2.0 - 0.5) * TILE) as f32, ((y as f64 + h as f64 / 2.0 - 0.5) * TILE) as f32)
}

fn cells_of(gd: &GameData, t: &str, x: i64, y: i64, rot: i64) -> Vec<(i64, i64)> {
    let info = gd.bdef(t);
    let [w0, h0] = info.and_then(|d| d.tile_size).unwrap_or([1, 1]);
    footprint_cells(info.and_then(|d| d.grid.as_ref()), w0, h0, rot).into_iter().map(|(a, c)| (x + a, y + c)).collect()
}

fn purchased_tiles(root: &OV) -> HashSet<(i64, i64)> {
    let mut out = HashSet::new();
    if let Some(OV::Arr(rows)) = root.get("BaseChunks").map(|v| v.arr()) {
        for row in rows {
            if let OV::Arr(cs) = row.arr() {
                for c in cs {
                    if !c.get("IsPurchased").map(|v| v.truthy()).unwrap_or(false) {
                        continue;
                    }
                    let cx = c.get("X").and_then(|v| v.as_i64()).unwrap_or(0);
                    let cy = c.get("Y").and_then(|v| v.as_i64()).unwrap_or(0);
                    for i in 0..CHUNK_W {
                        for j in 0..CHUNK_H {
                            out.insert((cx * CHUNK_W + i, cy * CHUNK_H + j));
                        }
                    }
                }
            }
        }
    }
    out
}

fn current_layout(gd: &GameData, root: &OV) -> R<IndexMap<i64, Pos>> {
    let mut m = IndexMap::new();
    for b in buildings(root) {
        m.insert(bid(b), grid_pos(gd, b)?);
    }
    Ok(m)
}

/// Python int() of a plan value.
fn to_int(v: &Value) -> R<i64> {
    let n = match v {
        Value::Number(n) => n.as_f64().unwrap_or(f64::NAN),
        Value::String(s) => s.trim().parse::<f64>().unwrap_or(f64::NAN),
        Value::Bool(b) => *b as i64 as f64,
        _ => f64::NAN,
    };
    if !n.is_finite() {
        return refuse(format!("invalid literal for int(): {}", v));
    }
    Ok(n.trunc() as i64)
}

pub struct PlanTargets {
    pub target: IndexMap<i64, Pos>,
    pub types: HashMap<i64, String>,
}

fn pos_of(v: Option<&Value>) -> R<Pos> {
    let a = v.and_then(|x| x.as_array()).cloned().unwrap_or_default();
    let mut p = [0i64; 3];
    for (i, x) in a.iter().take(3).enumerate() {
        p[i] = to_int(x)?;
    }
    Ok(p)
}

/// save_layout.load_plan: {id: [x, y, rot]} from "final" (planned entries skipped), else "moves", else a save.json.
pub fn load_plan(d: &Value) -> R<PlanTargets> {
    let mut target = IndexMap::new();
    let mut types = HashMap::new();
    let obj = d.as_object();
    if let Some(fin) = obj.and_then(|o| o.get("final")) {
        for e in fin.as_array().cloned().unwrap_or_default() {
            if e.get("planned").map(crate::town::truthy).unwrap_or(false) {
                continue;
            }
            let id = e.get("id").and_then(|x| x.as_i64()).unwrap_or(0);
            if target.contains_key(&id) {
                return refuse(format!("plan lists building {} twice", id));
            }
            target.insert(id, pos_of(e.get("pos"))?);
            if let Some(t) = e.get("type").filter(|t| crate::town::truthy(t)) {
                types.insert(id, crate::town::js_str(t));
            }
        }
    } else if let Some(mv) = obj.and_then(|o| o.get("moves")) {
        for m in mv.as_array().cloned().unwrap_or_default() {
            let id = m.get("id").and_then(|x| x.as_i64()).unwrap_or(0);
            let p = pos_of(m.get("to"))?;
            target.insert(id, p);
        }
    } else if let Some(bs) = obj.and_then(|o| o.get("buildings")) {
        for b in bs.as_array().cloned().unwrap_or_default() {
            let id = b.get("id").and_then(|x| x.as_i64()).unwrap_or(0);
            let g = |k: &str| b.get(k).and_then(|x| x.as_i64()).unwrap_or(0);
            target.insert(id, [g("x"), g("y"), g("rotation")]);
            types.insert(id, crate::town::js_str(b.get("type").unwrap_or(&Value::Null)));
        }
    } else if obj.map(|o| ["launch_exact", "hut_aim", "staffing"].iter().any(|k| o.contains_key(*k))).unwrap_or(false) {
        // no building moves
    } else {
        return refuse("plan has neither 'final' nor 'moves'".into());
    }
    Ok(PlanTargets { target, types })
}

/// A harvest launch: x in world units and the aim as a unit vector (MetaSaveData.LastHarvestX / LastHarvestAim).
#[derive(Debug, Clone, Copy)]
pub struct Launch {
    pub x: f64,
    pub aim: [f64; 2],
}

/// save_layout.load_launch: the plan's "launch_exact" (tools/layout.py).
pub fn load_launch(d: &Value) -> R<Launch> {
    let le = match d.as_object().and_then(|o| o.get("launch_exact")).and_then(|v| v.as_object()) {
        Some(le) => le,
        None => return refuse("plan has no 'launch_exact' to write (tools/layout.py writes it with every plan)".into()),
    };
    let bad = || WriteError::Refused("bad launch_exact: it needs a number x_world and aim [ax, ay]".into());
    let num = |v: &Value| -> R<f64> {
        match v {
            Value::Number(n) => n.as_f64().ok_or_else(bad),
            Value::String(s) if !s.trim().is_empty() => s.trim().parse::<f64>().map_err(|_| bad()),
            _ => Err(bad()),
        }
    };
    let x = num(le.get("x_world").ok_or_else(bad)?)?;
    let aim = match le.get("aim").and_then(|a| a.as_array()) {
        Some(a) if a.len() == 2 => [num(&a[0])?, num(&a[1])?],
        _ => return Err(bad()),
    };
    Ok(Launch { x, aim })
}

/// World x range of the launcher: over the bottom purchased row's columns (save_layout.launch_range).
fn launch_range(root: &OV) -> (f64, f64) {
    let tiles = purchased_tiles(root);
    let y0 = tiles.iter().map(|t| t.1).min().unwrap_or(0);
    let cols: Vec<i64> = tiles.iter().filter(|t| t.1 == y0).map(|t| t.0).collect();
    let lo = cols.iter().min().copied().unwrap_or(0);
    let hi = cols.iter().max().copied().unwrap_or(0);
    ((lo as f64 - 0.45) * TILE, (hi as f64 + 0.45) * TILE)
}

/// save_layout.check_launch: the float32 [x, ax, ay] the writer stores, or a refusal.
fn check_launch(root: &OV, launch: &Launch) -> R<[f32; 3]> {
    let x = launch.x;
    let [mut ax, mut ay] = launch.aim;
    if ![x, ax, ay].iter().all(|v| v.is_finite()) {
        return refuse("launch x or aim is not a finite number".into());
    }
    let n = py_hypot(ax, ay);
    if (n - 1.0).abs() > 1e-3 {
        return refuse(format!(
            "launch aim ({}, {}) is not a unit vector (length {})",
            py_fmt_f(ax, 6),
            py_fmt_f(ay, 6),
            py_fmt_f(n, 6)
        ));
    }
    if (n - 1.0).abs() > 1e-6 {
        ax /= n;
        ay /= n;
    }
    let ang = degrees(atan2(ay, ax));
    if !(ang >= 20.0 - 1e-3 && ang <= 160.0 + 1e-3) {
        return refuse(format!("launch angle {} degrees is outside the game's 20-160 degree range", py_fmt_f(ang, 3)));
    }
    let (lo, hi) = launch_range(root);
    if !(x >= lo && x <= hi) {
        return refuse(format!(
            "launch x {} is outside the launcher's range {}..{} (bottom purchased row)",
            py_fmt_f(x, 4),
            py_fmt_f(lo, 3),
            py_fmt_f(hi, 3)
        ));
    }
    Ok([x as f32, ax as f32, ay as f32])
}

// ------------------------------------------------------------------------------------------------ staffing

/// CharMetaInst.CurState (save_layout.CHAR_IDLE, CHAR_WORKING, CHAR_MOON).
const CHAR_IDLE: i64 = 0;
const CHAR_WORKING: i64 = 1;
const CHAR_MOON: i64 = 2;
/// The game never lets this character work a building (save_layout.NEVER_WORKS).
const NEVER_WORKS: &str = "kInfluencer";

/// A plan's staffing: building id -> CharType name, None = nobody (save_layout.load_staffing), in the plan's order.
pub type Staffing = IndexMap<i64, Option<String>>;

/// Python repr() of a str.
fn py_repr_str(s: &str) -> String {
    let q = if s.contains('\'') && !s.contains('"') { '"' } else { '\'' };
    let mut o = String::new();
    o.push(q);
    for ch in s.chars() {
        match ch {
            '\\' => o.push_str("\\\\"),
            '\n' => o.push_str("\\n"),
            '\r' => o.push_str("\\r"),
            '\t' => o.push_str("\\t"),
            c if c == q => {
                o.push('\\');
                o.push(c);
            }
            c if (c as u32) < 0x20 || c as u32 == 0x7f => o.push_str(&format!("\\x{:02x}", c as u32)),
            c => o.push(c),
        }
    }
    o.push(q);
    o
}

/// Python repr() of a JSON value as json.load gives it.
fn py_repr(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::Bool(b) => (if *b { "True" } else { "False" }).into(),
        Value::Number(n) => {
            if n.is_f64() {
                crate::py::py_float_repr(n.as_f64().unwrap())
            } else {
                n.to_string()
            }
        }
        Value::String(s) => py_repr_str(s),
        Value::Array(a) => format!("[{}]", a.iter().map(py_repr).collect::<Vec<_>>().join(", ")),
        Value::Object(m) => format!(
            "{{{}}}",
            m.iter().map(|(k, x)| format!("{}: {}", py_repr_str(k), py_repr(x))).collect::<Vec<_>>().join(", ")
        ),
    }
}

/// Python int() of a str: surrounding whitespace, a sign, digits with single underscores between them.
fn py_int_str(s: &str) -> Option<i64> {
    let t = s.trim();
    let (neg, body) = match t.as_bytes().first() {
        Some(b'-') => (true, &t[1..]),
        Some(b'+') => (false, &t[1..]),
        _ => (false, t),
    };
    if body.is_empty() || body.starts_with('_') || body.ends_with('_') || body.contains("__") {
        return None;
    }
    let digits: String = body.chars().filter(|c| *c != '_').collect();
    if !digits.chars().all(|c| c.is_ascii_digit()) {
        return None;
    }
    let n: i64 = digits.parse().ok()?;
    Some(if neg { -n } else { n })
}

/// Python int() of a JSON value, or None where it would raise.
fn py_int(v: &Value) -> Option<i64> {
    match v {
        Value::Number(n) => n.as_i64().or_else(|| n.as_f64().filter(|f| f.is_finite()).map(|f| f.trunc() as i64)),
        Value::String(s) => py_int_str(s),
        Value::Bool(b) => Some(*b as i64),
        _ => None,
    }
}

/// save_layout.planned_ids: ids of a plan's buildings that are not built yet.
fn planned_ids(d: &Value) -> R<HashSet<i64>> {
    let mut out = HashSet::new();
    if let Some(fin) = d.get("final").and_then(|f| f.as_array()) {
        for e in fin {
            if !e.get("planned").map(crate::town::truthy).unwrap_or(false) {
                continue;
            }
            match e.get("id").and_then(py_int) {
                Some(i) => {
                    out.insert(i);
                }
                None => return refuse("a planned entry of the plan's 'final' has no numeric id".into()),
            }
        }
    }
    Ok(out)
}

/// save_layout.load_staffing: (the plan's staffing, its planned ids); the staffing is None when the plan has none or
/// an empty one (older plans): nothing is written then.
pub fn load_staffing(d: &Value) -> R<(Option<Staffing>, HashSet<i64>)> {
    let st = d.as_object().and_then(|o| o.get("staffing"));
    let empty = match st {
        None | Some(Value::Null) => true,
        Some(Value::Object(m)) => m.is_empty(),
        _ => false,
    };
    if empty {
        return Ok((None, if d.is_object() { planned_ids(d)? } else { HashSet::new() }));
    }
    let m = match st {
        Some(Value::Object(m)) => m,
        _ => return refuse("the plan's staffing must be {building id: character type name or null}".into()),
    };
    let mut out = Staffing::new();
    for (k, v) in m {
        let bid = match py_int_str(k) {
            Some(b) => b,
            None => {
                return refuse(format!("bad staffing entry {}: {} (it needs a building id)", py_repr_str(k), py_repr(v)))
            }
        };
        let c = match v {
            Value::Null => None,
            Value::String(s) => Some(s.clone()),
            _ => {
                return refuse(format!(
                    "bad staffing entry {}: {} (it needs a character type name or null)",
                    py_repr_str(k),
                    py_repr(v)
                ))
            }
        };
        if out.contains_key(&bid) {
            return refuse(format!("staffing names building {} twice", bid));
        }
        out.insert(bid, c);
    }
    Ok((Some(out), planned_ids(d)?))
}

/// An integer field of a save node (a missing one is a broken save, as the Python tool's KeyError).
fn ival(o: &OV, k: &str) -> R<i64> {
    o.get(k).and_then(|v| v.as_f64_strict()).map(|f| f as i64).ok_or_else(|| WriteError::Other(format!("KeyError: {}", py_repr_str(k))))
}

fn char_name(gd: &GameData, v: i64) -> String {
    match usize::try_from(v).ok().and_then(|i| gd.enums.char_type.get(i)) {
        Some(n) => n.clone(),
        None => format!("character {}", v),
    }
}

/// save_layout.save_chars: Chars[], each at the index of its own CharType.
fn save_chars(root: &OV) -> R<Vec<&OV>> {
    let bad = || WriteError::Refused("Chars is not a list with one entry per character type, in order".into());
    let chars = match root.get("Chars").map(|c| c.arr()) {
        Some(OV::Arr(a)) => a,
        _ => return Err(bad()),
    };
    for (i, c) in chars.iter().enumerate() {
        if !c.is_dict() || c.get("Type").and_then(|t| t.as_f64_strict()) != Some(i as f64) {
            return Err(bad());
        }
    }
    Ok(chars.iter().collect())
}

/// Buildings by id (a repeated id keeps its first position and takes the last building, as a Python dict).
fn by_id<'a>(root: &'a OV) -> IndexMap<i64, &'a OV> {
    let mut m = IndexMap::new();
    for b in buildings(root) {
        m.insert(bid(b), b);
    }
    m
}

/// save_layout.check_jobs: every job in the save agrees on both sides, as the game's load checks it.
fn check_jobs(gd: &GameData, root: &OV) -> R<()> {
    let chars = save_chars(root)?;
    let by = by_id(root);
    for (&id, b) in &by {
        let v = ival(b, "WorkerChar")?;
        if v == -1 {
            continue;
        }
        if !(v >= 0 && (v as usize) < chars.len()) {
            return refuse(format!("building {} has worker {}, which is no character of the save", id, v));
        }
        let c = chars[v as usize];
        let (st, wb) = (ival(c, "CurState")?, ival(c, "WorkerBuildingId")?);
        if st != CHAR_WORKING || wb != id {
            return refuse(format!(
                "building {} has worker {}, but that character's own record is state {} at building {}",
                id,
                char_name(gd, v),
                st,
                wb
            ));
        }
    }
    for (v, c) in chars.iter().enumerate() {
        let (st, wb) = (ival(c, "CurState")?, ival(c, "WorkerBuildingId")?);
        if st == CHAR_WORKING || (st == CHAR_IDLE && wb != -1) {
            let ok = match by.get(&wb) {
                Some(b) => ival(b, "WorkerChar")? == v as i64,
                None => false,
            };
            if !ok {
                return refuse(format!(
                    "{}'s own record is state {} at building {}, but that building does not have it as its worker",
                    char_name(gd, v as i64),
                    st,
                    wb
                ));
            }
        }
    }
    Ok(())
}

/// save_layout.check_staffing: {id: CharType int, -1 = nobody} the writer will store for the buildings the plan
/// names (by id), or a refusal. Buildings not in the save are left out when planned or when the plan has nobody there.
fn check_staffing(gd: &GameData, root: &OV, staffing: &Staffing, planned: &HashSet<i64>) -> R<IndexMap<i64, i64>> {
    check_jobs(gd, root)?;
    let chars = save_chars(root)?;
    let order: Vec<i64> = match root.get("CharWorkerOrder").map(|o| o.arr()) {
        Some(OV::Arr(a)) => a.iter().filter_map(|x| x.as_f64_strict()).map(|f| f as i64).collect(),
        _ => return Err(WriteError::Other("KeyError: 'CharWorkerOrder'".into())),
    };
    let by = by_id(root);
    let scaffold = gd.enums.building_state.iter().position(|s| s == "kScaffold").map(|i| i as i64);
    let mut out = IndexMap::new();
    let mut named: HashMap<i64, i64> = HashMap::new();
    let mut items: Vec<(&i64, &Option<String>)> = staffing.iter().collect();
    items.sort_by_key(|(k, _)| **k);
    for (&id, c) in items {
        let mut v = -1i64;
        if let Some(c) = c {
            match gd.enums.char_type.iter().position(|n| n == c) {
                Some(i) if i < chars.len() => v = i as i64,
                _ => return refuse(format!("unknown character type {} in the staffing", py_repr_str(c))),
            }
            if let Some(o) = named.get(&v) {
                return refuse(format!("{} is named at two buildings in the staffing ({} and {})", c, o, id));
            }
            named.insert(v, id);
        }
        let b = match by.get(&id) {
            Some(b) => *b,
            None => {
                if planned.contains(&id) || v == -1 {
                    continue;
                }
                return refuse(format!("staffing names building {}, which is not in the save", id));
            }
        };
        out.insert(id, v);
        let c = match c {
            Some(c) if v != -1 => c,
            _ => continue,
        };
        let t = btype(gd, b)?;
        if !gd.bdef(&t).map(|d| d.flags.iter().any(|f| f == "IsWorkstation")).unwrap_or(false) {
            return refuse(format!("staffing puts {} at building {} ({}), where nobody can work", c, id, t));
        }
        if Some(ival(b, "CurState")?) == scaffold {
            return refuse(format!("staffing puts {} at building {} ({}), which is not built yet (a scaffold)", c, id, t));
        }
        if c == NEVER_WORKS {
            return refuse(format!("{} can never work a building", c));
        }
        let ch = chars[v as usize];
        if ch.get("IsUnlocked") != Some(&OV::Bool(true)) {
            return refuse(format!("{} is not unlocked in the save", c));
        }
        if ival(ch, "CurState")? == CHAR_MOON {
            return refuse(format!("{} is on the moon and cannot work a building", c));
        }
        if !order.contains(&v) {
            let names: Vec<String> = order.iter().map(|x| py_repr_str(&char_name(gd, *x))).collect();
            return refuse(format!("{} is not in the save's worker list [{}]", c, names.join(", ")));
        }
    }
    for (&id, b) in &by {
        let w = ival(b, "WorkerChar")?;
        if !out.contains_key(&id) && w != -1 && out.values().any(|x| *x == w) {
            return refuse(format!(
                "{} works at building {}, which the staffing does not name, and the staffing puts it at building {}",
                char_name(gd, w),
                id,
                named[&w]
            ));
        }
    }
    Ok(out)
}

/// save_layout.staffing_jobs: {CharType int: new building id, -1 = none} of the characters whose job a checked
/// staffing changes.
fn staffing_jobs(root: &OV, want: &IndexMap<i64, i64>) -> R<IndexMap<i64, i64>> {
    let new: IndexMap<i64, i64> = want.iter().filter(|(_, v)| **v != -1).map(|(b, v)| (*v, *b)).collect();
    let mut old: IndexMap<i64, i64> = IndexMap::new();
    for b in buildings(root) {
        let w = ival(b, "WorkerChar")?;
        if w != -1 {
            old.insert(w, bid(b));
        }
    }
    let mut out = IndexMap::new();
    for (v, b) in &old {
        if want.contains_key(b) && new.get(v) != Some(b) {
            out.insert(*v, new.get(v).copied().unwrap_or(-1));
        }
    }
    for (v, b) in &new {
        if old.get(v) != Some(b) {
            out.insert(*v, *b);
        }
    }
    Ok(out)
}

/// A building whose worker the write changes (save_layout.staffing_changes; None = nobody).
#[derive(Debug, Clone, PartialEq)]
pub struct StaffChange {
    pub id: i64,
    pub ty: String,
    pub name: Option<String>,
    pub from: Option<String>,
    pub to: Option<String>,
}

impl StaffChange {
    /// {"id", "type", "name", "from", "to"}, as save_layout.py's report["staff"] entries.
    pub fn to_json(&self) -> Value {
        serde_json::json!({"id": self.id, "type": self.ty, "name": self.name, "from": self.from, "to": self.to})
    }
}

/// save_layout.staffing_changes of a checked staffing.
fn staffing_changes(gd: &GameData, root: &OV, want: &IndexMap<i64, i64>) -> R<Vec<StaffChange>> {
    let nm = |v: i64| if v == -1 { None } else { Some(char_name(gd, v)) };
    let mut out = Vec::new();
    for b in buildings(root) {
        let id = bid(b);
        let w = ival(b, "WorkerChar")?;
        if let Some(&v) = want.get(&id) {
            if v != w {
                let t = btype(gd, b)?;
                let name = gd.bdef(&t).and_then(|d| d.name.clone());
                out.push(StaffChange { id, ty: t, name, from: nm(w), to: nm(v) });
            }
        }
    }
    Ok(out)
}

/// save_layout.staffing_text: one line for a list of staffing changes.
pub fn staffing_text(changes: &[StaffChange]) -> String {
    changes
        .iter()
        .map(|c| {
            format!(
                "{} #{} {} -> {}",
                c.name.as_deref().unwrap_or("None"),
                c.id,
                c.from.as_deref().unwrap_or("nobody"),
                c.to.as_deref().unwrap_or("nobody")
            )
        })
        .collect::<Vec<_>>()
        .join(", ")
}

/// The fields a write may change, in save_layout.AUTHORIZED_FIELDS order (this writer never writes the worker
/// order or a hut's direction, so those stay empty here).
const AUTHORIZED_FIELDS: [&str; 12] = [
    "Buildings[].X",
    "Buildings[].Y",
    "Buildings[].Rotation",
    "ShouldRecalculateLaunchers",
    "LastHarvestX",
    "LastHarvestAim",
    "CharWorkerOrder",
    "Buildings[].LauncherAimDir",
    "Buildings[].WorkerChar",
    "Chars[].CurState",
    "Chars[].WorkerBuildingId",
    "Chars[].WorkerBuildingType",
];

/// save_layout.authorized_bytes: {field: byte offsets} a write may change, read from the original save's own offsets
/// (not from what build_save says it patched). staff: WorkerChar only of the buildings named, the character fields
/// only of the characters whose job changes.
fn authorized_bytes(root: &OV, moved: bool, launch: bool, staff: Option<&IndexMap<i64, i64>>) -> R<IndexMap<&'static str, HashSet<usize>>> {
    let mut out: IndexMap<&'static str, HashSet<usize>> = AUTHORIZED_FIELDS.iter().map(|f| (*f, HashSet::new())).collect();
    let miss = |k: &str| WriteError::Other(format!("KeyError: {}", py_repr_str(k)));
    let span = |set: &mut HashSet<usize>, p: usize, n: usize| set.extend(p..p + n);
    for b in buildings(root) {
        let n = b.node().ok_or_else(|| miss("$off"))?;
        for (k, f) in [("X", "Buildings[].X"), ("Y", "Buildings[].Y"), ("Rotation", "Buildings[].Rotation")] {
            let (p, _) = n.offset(k).ok_or_else(|| miss(k))?;
            span(out.get_mut(f).unwrap(), p, 4);
        }
    }
    let rn = root.node();
    if moved {
        let (p, _) = rn.and_then(|n| n.offset("ShouldRecalculateLaunchers")).ok_or_else(|| miss("ShouldRecalculateLaunchers"))?;
        out.get_mut("ShouldRecalculateLaunchers").unwrap().insert(p);
    }
    if launch {
        let (p, _) = rn.and_then(|n| n.offset("LastHarvestX")).ok_or_else(|| miss("LastHarvestX"))?;
        span(out.get_mut("LastHarvestX").unwrap(), p, 4);
        if let Some(io) = root.get("LastHarvestAim").and_then(|a| a.node()).and_then(|a| a.item_offsets.as_ref()) {
            for (q, _) in io.values() {
                span(out.get_mut("LastHarvestAim").unwrap(), *q, 4);
            }
        }
    }
    if let Some(staff) = staff.filter(|s| !s.is_empty()) {
        for b in buildings(root) {
            if staff.contains_key(&bid(b)) {
                let (p, e) = b.node().and_then(|n| n.offset("WorkerChar")).ok_or_else(|| miss("WorkerChar"))?;
                span(out.get_mut("Buildings[].WorkerChar").unwrap(), p, crate::odin::scalar_size(e).unwrap_or(0));
            }
        }
        let chars = save_chars(root)?;
        for (v, b) in staffing_jobs(root, staff)? {
            let keys: &[&str] = if b != -1 {
                &["CurState", "WorkerBuildingId", "WorkerBuildingType"]
            } else {
                &["CurState", "WorkerBuildingId"]
            };
            for k in keys {
                let (p, e) = chars[v as usize].node().and_then(|n| n.offset(k)).ok_or_else(|| miss(k))?;
                let f = match *k {
                    "CurState" => "Chars[].CurState",
                    "WorkerBuildingId" => "Chars[].WorkerBuildingId",
                    _ => "Chars[].WorkerBuildingType",
                };
                span(out.get_mut(f).unwrap(), p, crate::odin::scalar_size(e).unwrap_or(0));
            }
        }
    }
    Ok(out)
}

/// Write one job field the way the game stores it: WorkerChar / WorkerBuildingId Int32, CurState /
/// WorkerBuildingType UInt64 (save_layout.build's put).
fn put_job(out: &mut [u8], patched: &mut Vec<(usize, usize)>, node: &OV, what: &str, key: &str, val: i64) -> R<()> {
    let is_i32 = key == "WorkerChar" || key == "WorkerBuildingId";
    let off = node.node().and_then(|n| n.offset(key));
    match off {
        Some((p, e)) if e == if is_i32 { 23 } else { 29 } => {
            if is_i32 {
                out[p..p + 4].copy_from_slice(&(val as i32).to_le_bytes());
            } else {
                out[p..p + 8].copy_from_slice(&(val as u64).to_le_bytes());
            }
            patched.push((p, crate::odin::scalar_size(e).unwrap()));
            Ok(())
        }
        _ => refuse(format!(
            "{}: {} is entry type {}, not the one the game writes",
            what,
            key,
            off.map(|(_, e)| e.to_string()).unwrap_or("None".into())
        )),
    }
}

fn check_layout(gd: &GameData, root: &OV, fin: &IndexMap<i64, Pos>) -> R<()> {
    let owned = purchased_tiles(root);
    let mut occ: HashMap<(i64, i64), i64> = HashMap::new();
    for b in buildings(root) {
        let t = btype(gd, b)?;
        let id = bid(b);
        let [x, y, rot] = fin[&id];
        if gd.bdef(&t).and_then(|d| d.tile_size).is_none() {
            return refuse(format!("building {} type {} has no footprint in data/buildings.json", id, t));
        }
        for c in cells_of(gd, &t, x, y, rot) {
            if !(c.0 >= 0 && c.0 < GRID_W && c.1 >= 0 && c.1 < GRID_H) {
                return refuse(format!(
                    "building {} ({}) at {},{} r{}: cell {} is off the grid",
                    id,
                    t,
                    x,
                    y,
                    rot,
                    py_tuple(&[c.0, c.1])
                ));
            }
            if !owned.contains(&c) {
                return refuse(format!(
                    "building {} ({}) at {},{} r{}: cell {} is not on a purchased chunk",
                    id,
                    t,
                    x,
                    y,
                    rot,
                    py_tuple(&[c.0, c.1])
                ));
            }
            if let Some(o) = occ.get(&c) {
                return refuse(format!(
                    "building {} ({}) at {},{} r{} overlaps building {} at {}",
                    id,
                    t,
                    x,
                    y,
                    rot,
                    o,
                    py_tuple(&[c.0, c.1])
                ));
            }
            occ.insert(c, id);
        }
    }
    Ok(())
}

fn resolve(gd: &GameData, root: &OV, target: &IndexMap<i64, Pos>, types: &HashMap<i64, String>) -> R<IndexMap<i64, Pos>> {
    let mut by_id: HashMap<i64, &OV> = HashMap::new();
    let bl = buildings(root);
    for b in &bl {
        by_id.insert(bid(b), b);
    }
    if by_id.len() != bl.len() {
        return refuse("save has duplicate building ids".into());
    }
    let mut unknown: Vec<i64> = target.keys().filter(|k| !by_id.contains_key(k)).copied().collect();
    unknown.sort();
    if !unknown.is_empty() {
        return refuse(format!("plan moves buildings that are not in the save: {}", py_list(&unknown)));
    }
    let mut fin = current_layout(gd, root)?;
    for (id, pos) in target {
        let b = match by_id.get(id) {
            Some(b) => b,
            None => continue,
        };
        let t = btype(gd, b)?;
        if let Some(pt) = types.get(id) {
            if *pt != t {
                return refuse(format!("building {} is {} in the save but {} in the plan", id, t, pt));
            }
        }
        if !(pos[2] >= 0 && pos[2] <= 3) {
            return refuse(format!("building {}: rotation {} not in 0..3", id, pos[2]));
        }
        fin.insert(*id, *pos);
    }
    check_layout(gd, root, &fin)?;
    Ok(fin)
}

fn num_eq(a: &OV, b: &OV) -> Option<bool> {
    let x = a.as_f64_strict()?;
    let y = b.as_f64_strict()?;
    Some(x == y || (x.is_nan() && y.is_nan()))
}

impl OV {
    fn as_f64_strict(&self) -> Option<f64> {
        match self {
            OV::Int(i) => Some(*i as f64),
            OV::UInt(u) => Some(*u as f64),
            OV::Float(f) => Some(*f),
            _ => None,
        }
    }
    fn kind(&self) -> &'static str {
        match self {
            OV::Null => "none",
            OV::Arr(_) => "list",
            OV::Node(_) => "dict",
            OV::Int(_) | OV::UInt(_) | OV::Float(_) => "num",
            OV::Bool(_) => "boolean",
            OV::Str(_) => "string",
        }
    }
}

fn tree_diff(a: &OV, b: &OV, path: &str, out: &mut Vec<(String, String, String)>) {
    if a.kind() != b.kind() {
        out.push((path.into(), format!("{:?}", a), format!("{:?}", b)));
        return;
    }
    match (a, b) {
        (OV::Node(x), OV::Node(y)) => {
            let mut keys: Vec<&String> = x.fields.iter().map(|(k, _)| k).chain(y.fields.iter().map(|(k, _)| k)).collect();
            keys.sort();
            keys.dedup();
            for k in keys {
                let p = format!("{}.{}", path, k);
                match (x.get(k), y.get(k)) {
                    (Some(u), Some(v)) => tree_diff(u, v, &p, out),
                    (u, v) => out.push((p, format!("{:?}", u), format!("{:?}", v))),
                }
            }
        }
        (OV::Arr(x), OV::Arr(y)) => {
            if x.len() != y.len() {
                out.push((format!("{}.len", path), x.len().to_string(), y.len().to_string()));
            }
            for i in 0..x.len().min(y.len()) {
                tree_diff(&x[i], &y[i], &format!("{}[{}]", path, i), out);
            }
        }
        _ => {
            let same = num_eq(a, b).unwrap_or(a == b);
            if !same {
                out.push((path.into(), format!("{:?}", a), format!("{:?}", b)));
            }
        }
    }
}

fn verify(
    gd: &GameData,
    old: &[u8],
    neu: &[u8],
    fin: &IndexMap<i64, Pos>,
    patched: &[(usize, usize)],
    moved: bool,
    launch: Option<[f32; 3]>,
    staff: Option<&IndexMap<i64, i64>>,
) -> R<()> {
    if old.len() != neu.len() {
        return refuse("size changed".into());
    }
    let mut allowed = vec![false; old.len()];
    for &(p, n) in patched {
        for a in allowed.iter_mut().skip(p).take(n) {
            *a = true;
        }
    }
    let mut n_stray = 0;
    let mut first: i64 = -1;
    for i in 0..old.len() {
        if old[i] != neu[i] && !allowed[i] {
            if first < 0 {
                first = i as i64;
            }
            n_stray += 1;
        }
    }
    if n_stray > 0 {
        return refuse(format!("{} bytes changed outside the patched values, first at {}", n_stray, first));
    }
    // save_layout.verify's byte check: every changed byte inside the authorized fields this write was asked for
    let root_old = match parse_odin(old, true) {
        Ok(r) => r,
        Err(e) => return refuse(format!("save does not parse: {}", e)),
    };
    let auth = authorized_bytes(&root_old, moved, launch.is_some(), staff)?;
    let mut n_out = 0;
    let mut first_out: i64 = -1;
    for i in 0..old.len() {
        if old[i] != neu[i] && !auth.values().any(|s| s.contains(&i)) {
            if first_out < 0 {
                first_out = i as i64;
            }
            n_out += 1;
        }
    }
    if n_out > 0 {
        let asked: Vec<String> = auth.iter().filter(|(_, v)| !v.is_empty()).map(|(f, _)| py_repr_str(f)).collect();
        return refuse(format!(
            "{} bytes changed outside the authorized fields of this write ([{}]), first at {}",
            n_out,
            asked.join(", "),
            first_out
        ));
    }
    let (a, b) = match (parse_odin(old, false), parse_odin(neu, false)) {
        (Ok(a), Ok(b)) => (a, b),
        (Err(e), _) | (_, Err(e)) => return refuse(format!("output does not parse: {}", e)),
    };
    let mut ok: HashSet<String> = HashSet::new();
    if moved {
        ok.insert(".ShouldRecalculateLaunchers".into());
    }
    for i in 0..buildings(&a).len() {
        for k in ["X", "Y", "Rotation"] {
            ok.insert(format!(".Buildings.$array[{}].{}", i, k));
        }
    }
    if let Some(staff) = staff.filter(|s| !s.is_empty()) {
        let mut blds_a: HashMap<i64, usize> = HashMap::new();
        for (i, x) in buildings(&a).iter().enumerate() {
            blds_a.insert(bid(x), i);
        }
        for id in staff.keys() {
            if let Some(i) = blds_a.get(id) {
                ok.insert(format!(".Buildings.$array[{}].WorkerChar", i));
            }
        }
        for v in staffing_jobs(&a, staff)?.keys() {
            for k in ["CurState", "WorkerBuildingId", "WorkerBuildingType"] {
                ok.insert(format!(".Chars.$array[{}].{}", v, k));
            }
        }
    }
    if launch.is_some() {
        for k in [".LastHarvestX", ".LastHarvestAim.$items[0]", ".LastHarvestAim.$items[1]"] {
            ok.insert(k.into());
        }
    }
    let mut diff = Vec::new();
    tree_diff(&a, &b, "", &mut diff);
    let bad: Vec<_> = diff.into_iter().filter(|d| !ok.contains(&d.0)).collect();
    if !bad.is_empty() {
        let s: Vec<String> = bad.iter().take(5).map(|d| format!("[{:?}, {}, {}]", d.0, d.1, d.2)).collect();
        return refuse(format!("unexpected changes in the parsed tree: [{}]", s.join(",")));
    }
    if moved && b.get("ShouldRecalculateLaunchers") != Some(&OV::Bool(true)) {
        return refuse("ShouldRecalculateLaunchers not set".into());
    }
    if let Some(l) = launch {
        let items = match b.get("LastHarvestAim").and_then(|v| v.get("$items")) {
            Some(OV::Arr(a)) => a.clone(),
            _ => vec![],
        };
        let got: Vec<Option<f64>> = std::iter::once(b.get("LastHarvestX"))
            .chain(items.iter().map(Some))
            .map(|v| v.and_then(|v| v.as_f64_strict()))
            .collect();
        if got.len() != 3 || got.iter().zip(l.iter()).any(|(g, w)| *g != Some(*w as f64)) {
            return refuse("launch read back differs from the plan's".into());
        }
    }
    if let Some(staff) = staff {
        check_jobs(gd, &b)?; // both sides of every job in the whole save, by the game's own load rule
        let jobs = staffing_jobs(&a, staff)?;
        let by_b = by_id(&b);
        for (id, v) in staff {
            let w = match by_b.get(id) {
                Some(x) => ival(x, "WorkerChar")?,
                None => return Err(WriteError::Other(format!("KeyError: {}", id))),
            };
            if w != *v {
                return refuse(format!("building {}: worker read back differs from the plan's", id));
            }
        }
        for (v, (x, y)) in save_chars(&a)?.into_iter().zip(save_chars(&b)?).enumerate() {
            let job = |c: &OV| -> R<(i64, i64, i64)> {
                Ok((ival(c, "CurState")?, ival(c, "WorkerBuildingId")?, ival(c, "WorkerBuildingType")?))
            };
            let was = job(x)?;
            let want = match jobs.get(&(v as i64)) {
                None => was,
                Some(-1) => (CHAR_IDLE, -1, was.2),
                Some(&id) => (CHAR_WORKING, id, by_b.get(&id).map(|x| ival(x, "Type")).transpose()?.unwrap_or(-1)),
            };
            if job(y)? != want {
                return refuse(format!("{}: job read back differs from the plan's", char_name(gd, v as i64)));
            }
        }
    }
    let mut got: IndexMap<i64, Pos> = IndexMap::new();
    for x in buildings(&b) {
        got.insert(bid(x), grid_pos(gd, x)?);
    }
    let mut keys: Vec<i64> = got.keys().copied().collect();
    for k in fin.keys() {
        if !got.contains_key(k) {
            keys.push(*k);
        }
    }
    let mut d = Vec::new();
    for k in keys {
        if got.get(&k) != fin.get(&k) {
            let f = |p: Option<&Pos>| p.map(|p| format!("[{},{},{}]", p[0], p[1], p[2])).unwrap_or("null".into());
            d.push(format!("{}: ({}, {})", k, f(got.get(&k)), f(fin.get(&k))));
        }
    }
    if !d.is_empty() {
        return refuse(format!("decoded positions differ from the plan: {{{}}}", d.join(", ")));
    }
    check_layout(gd, &b, &got)
}

#[derive(Debug, Clone)]
pub struct Moved {
    pub id: i64,
    pub ty: String,
    pub from: Pos,
    pub to: Pos,
}

/// One end of a launch change: x in world units, the aim and its angle in degrees.
#[derive(Debug, Clone, Copy)]
pub struct LaunchEnd {
    pub x_world: f64,
    pub aim: [f64; 2],
    pub angle_deg: f64,
}

pub struct BuildResult {
    pub bytes: Vec<u8>,
    pub moved: Vec<Moved>,
    pub n_buildings: usize,
    /// the launch written (from, to), or None when none was asked for
    pub launch: Option<(LaunchEnd, LaunchEnd)>,
    /// the buildings whose worker changed (save_layout.py report["staff"]), or None when no staffing was asked for
    pub staff: Option<Vec<StaffChange>>,
    /// staffed buildings not in the save yet (planned), skipped (report["staff_skipped"])
    pub staff_skipped: Vec<i64>,
}

/// save_layout.build(data, target, types, launch): the patched, verified file.
pub fn build_save(
    gd: &GameData,
    data: &[u8],
    target: &IndexMap<i64, Pos>,
    types: &HashMap<i64, String>,
    launch: Option<&Launch>,
) -> R<BuildResult> {
    build_save_with(gd, data, target, types, launch, None, &HashSet::new())
}

/// save_layout.build(data, target, types, launch, planned=planned, staff=staff): with a staffing also the jobs it
/// changes (Buildings[].WorkerChar and the characters' CurState / WorkerBuildingId / WorkerBuildingType, as
/// CharMetaInst.SetWorking / RemoveFromWorkstation store them). planned: plan ids not built yet (their workers are
/// skipped).
pub fn build_save_with(
    gd: &GameData,
    data: &[u8],
    target: &IndexMap<i64, Pos>,
    types: &HashMap<i64, String>,
    launch: Option<&Launch>,
    staff: Option<&Staffing>,
    planned: &HashSet<i64>,
) -> R<BuildResult> {
    let root = match parse_odin(data, true) {
        Ok(r) => r,
        Err(e) => return refuse(format!("save does not parse: {}", e)),
    };
    let fin = resolve(gd, &root, target, types)?;
    let want_launch = match launch {
        Some(l) => Some(check_launch(&root, l)?),
        None => None,
    };
    let want_staff = match staff {
        Some(s) => Some(check_staffing(gd, &root, s, planned)?),
        None => None,
    };
    let cur = current_layout(gd, &root)?;
    let mut out = data.to_vec();
    let mut patched = Vec::new();
    let mut moved = Vec::new();
    for b in buildings(&root) {
        let id = bid(b);
        let t = btype(gd, b)?;
        let [x, y, rot] = fin[&id];
        let (wx, wy) = world_pos(gd, &t, x, y, rot);
        let node = b.node().unwrap();
        for k in ["X", "Y", "Rotation"] {
            if node.offset(k).is_none() {
                return refuse(format!("building {}: no fixed-size {} entry in the save", id, k));
            }
        }
        for (k, is_f, fv, iv) in [("X", true, wx, 0i32), ("Y", true, wy, 0), ("Rotation", false, 0.0f32, rot as i32)] {
            let (off, entry) = node.offset(k).unwrap();
            let ok = (entry == 31 && is_f) || (entry == 23 && !is_f);
            if !ok {
                return refuse(format!("building {}: {} is entry type {}, expected {}", id, k, entry, if is_f { "<f" } else { "<i" }));
            }
            let bytes = if is_f { fv.to_le_bytes() } else { iv.to_le_bytes() };
            out[off..off + 4].copy_from_slice(&bytes);
            patched.push((off, 4));
        }
        if cur.get(&id) != fin.get(&id) {
            moved.push(Moved { id, ty: t, from: cur[&id], to: fin[&id] });
        }
    }
    if !moved.is_empty() {
        match root.node().and_then(|n| n.offset("ShouldRecalculateLaunchers")) {
            Some((off, 43)) => {
                out[off] = 1;
                patched.push((off, 1));
            }
            _ => return refuse("ShouldRecalculateLaunchers is not a boolean entry".into()),
        }
    }
    let mut launch_rep = None;
    if let Some([x, ax, ay]) = want_launch {
        let fx = match root.node().and_then(|n| n.offset("LastHarvestX")) {
            Some((off, 31)) => off,
            _ => return refuse("LastHarvestX is not a float entry".into()),
        };
        let aim = root.get("LastHarvestAim").and_then(|v| v.node());
        let ok = aim.map(|a| {
            let is_v2 = matches!(a.get("$type"), Some(OV::Str(t)) if t.starts_with("UnityEngine.Vector2"));
            let n_items = match a.get("$items") {
                Some(OV::Arr(v)) => v.len(),
                _ => 0,
            };
            let io = a.item_offsets.as_ref();
            is_v2
                && n_items == 2
                && io.map(|m| m.len() == 2 && [0, 1].iter().all(|i| matches!(m.get(i), Some((_, 32))))).unwrap_or(false)
        });
        let aim = match (aim, ok) {
            (Some(a), Some(true)) => a,
            _ => return refuse("LastHarvestAim is not a Vector2 of two float entries".into()),
        };
        out[fx..fx + 4].copy_from_slice(&x.to_le_bytes());
        patched.push((fx, 4));
        for (i, v) in [(0usize, ax), (1, ay)] {
            let (off, _) = aim.item_offset(i).unwrap();
            out[off..off + 4].copy_from_slice(&v.to_le_bytes());
            patched.push((off, 4));
        }
        let f = |v: Option<&OV>| v.and_then(|v| v.as_f64_strict()).unwrap_or(f64::NAN);
        let ox = f(root.get("LastHarvestX"));
        let oa = match aim.get("$items") {
            Some(OV::Arr(v)) => [f(v.first()), f(v.get(1))],
            _ => [f64::NAN, f64::NAN],
        };
        let (x, ax, ay) = (x as f64, ax as f64, ay as f64);
        launch_rep = Some((
            LaunchEnd { x_world: ox, aim: oa, angle_deg: degrees(atan2(oa[1], oa[0])) },
            LaunchEnd { x_world: x, aim: [ax, ay], angle_deg: degrees(atan2(ay, ax)) },
        ));
    }
    let mut rep_staff = None;
    if let Some(ws) = &want_staff {
        rep_staff = Some(staffing_changes(gd, &root, ws)?);
        let by = by_id(&root);
        for (id, v) in ws {
            let b = by[id];
            if ival(b, "WorkerChar")? != *v {
                put_job(&mut out, &mut patched, b, &format!("building {}", id), "WorkerChar", *v)?;
            }
        }
        let chars = save_chars(&root)?;
        for (v, id) in staffing_jobs(&root, ws)? {
            // as CharMetaInst.SetWorking / RemoveFromWorkstation
            let c = chars[v as usize];
            let what = char_name(gd, v);
            put_job(&mut out, &mut patched, c, &what, "CurState", if id != -1 { CHAR_WORKING } else { CHAR_IDLE })?;
            put_job(&mut out, &mut patched, c, &what, "WorkerBuildingId", id)?;
            if id != -1 {
                put_job(&mut out, &mut patched, c, &what, "WorkerBuildingType", ival(by[&id], "Type")?)?;
            }
        }
    }
    verify(gd, data, &out, &fin, &patched, !moved.is_empty(), want_launch, want_staff.as_ref())?;
    let mut staff_skipped: Vec<i64> = staff
        .map(|s| s.keys().filter(|k| !want_staff.as_ref().map(|w| w.contains_key(*k)).unwrap_or(false)).copied().collect())
        .unwrap_or_default();
    staff_skipped.sort();
    Ok(BuildResult { bytes: out, moved, n_buildings: fin.len(), launch: launch_rep, staff: rep_staff, staff_skipped })
}

/// writeSave(original, plan): the plan's positions, its launch when it has one (launch_exact: LastHarvestX /
/// LastHarvestAim, so the game puts the launcher where the plan was scored and the player only aims, even outside the
/// walkable sim::WALK_X), and its staffing when it has one (the site's download then holds the same workers the search
/// scored). A plan without staffing, or with an empty one, writes no worker byte; one without launch_exact no launch.
pub fn write_save(gd: &GameData, original: &[u8], plan: &Value) -> R<BuildResult> {
    let p = load_plan(plan)?;
    let launch = match plan.get("launch_exact") {
        Some(v) if !v.is_null() => Some(load_launch(plan)?),
        _ => None,
    };
    let (staff, planned) = load_staffing(plan)?;
    build_save_with(gd, original, &p.target, &p.types, launch.as_ref(), staff.as_ref(), &planned)
}

#[cfg(test)]
mod tests {
    //! The staffing writer against save_layout.py's selftest_staff cases, and byte for byte against the Python writer
    //! (python3 tools/save_layout.py's build) on the committed saves (plus BXP_WRITER_EXTRA_SAVES, colon-separated).
    use super::*;
    use serde_json::json;

    fn repo() -> String {
        format!("{}/../..", env!("CARGO_MANIFEST_DIR"))
    }

    fn gd() -> GameData {
        GameData::from_json_str(&std::fs::read_to_string(format!("{}/web/app/src/data/gamedata.json", repo())).unwrap()).unwrap()
    }

    #[test]
    fn write_save_writes_the_plans_launch() {
        // the site's "Download new save": a plan with launch_exact puts it into LastHarvestX / LastHarvestAim, so the
        // game starts the harvest there (any x on the bottom row, outside the walkable sim::WALK_X too)
        let gd = gd();
        let Ok(data) = std::fs::read(format!("{}/web/app/src/data/demo-town.yankai", repo())) else { return };
        let root = parse_odin(&data, true).unwrap();
        let (lo, _) = launch_range(&root);
        let (x, a) = (lo + 0.25, 41.0f64.to_radians());
        let plan = json!({"final": [], "launch_exact": {"x_world": x, "aim": [a.cos(), a.sin()]}});
        let r = write_save(&gd, &data, &plan).unwrap();
        assert!(r.launch.is_some());
        let nr = parse_odin(&r.bytes, false).unwrap();
        let got = nr.get("LastHarvestX").and_then(|v| v.as_f64()).unwrap();
        assert!((got - x).abs() < 1e-5, "LastHarvestX {got} != {x}");
        // without launch_exact nothing but positions: the save's own bytes back
        assert_eq!(write_save(&gd, &data, &json!({"final": []})).unwrap().bytes, data);
    }

    fn saves() -> Vec<String> {
        let mut v: Vec<String> = [
            "web/app/src/data/demo-town.yankai",
            "data/fixtures/save-3dec-grown/meta1.yankai",
            "data/fixtures/save-3dec-30rows/meta1.yankai",
            "data/fixtures/save-2dec-1554/meta1.yankai",
        ]
        .iter()
        .map(|p| format!("{}/{}", repo(), p))
        .filter(|p| std::path::Path::new(p).exists())
        .collect();
        if let Ok(x) = std::env::var("BXP_WRITER_EXTRA_SAVES") {
            v.extend(x.split(':').filter(|s| !s.is_empty()).map(String::from));
        }
        v
    }

    struct Fix {
        own: Staffing,
        busy: Vec<i64>,
        idle: Vec<String>,
        plain: i64,
    }

    fn fixture(gd: &GameData, root: &OV) -> Option<Fix> {
        let chars = save_chars(root).unwrap();
        let mut own = Staffing::new();
        let mut plain = None;
        for b in buildings(root) {
            let t = btype(gd, b).unwrap();
            let ws = gd.bdef(&t).map(|d| d.flags.iter().any(|f| f == "IsWorkstation")).unwrap_or(false);
            if !ws {
                plain.get_or_insert(bid(b));
                continue;
            }
            if ival(b, "CurState").unwrap() == 1 {
                continue; // a scaffold
            }
            let w = ival(b, "WorkerChar").unwrap();
            own.insert(bid(b), if w == -1 { None } else { Some(char_name(gd, w)) });
        }
        let busy: Vec<i64> = own.iter().filter(|(_, c)| c.is_some()).map(|(b, _)| *b).collect();
        let order: Vec<i64> = root.get("CharWorkerOrder").unwrap().arr().as_list().unwrap().iter().map(|x| x.as_i64().unwrap()).collect();
        let idle: Vec<String> = order
            .iter()
            .filter(|v| {
                let c = chars[**v as usize];
                ival(c, "CurState").unwrap() == CHAR_IDLE && c.get("IsUnlocked").map(|u| u.truthy()).unwrap_or(false)
            })
            .map(|v| char_name(gd, *v))
            .filter(|n| n != NEVER_WORKS)
            .collect();
        if busy.len() < 2 || idle.is_empty() {
            return None;
        }
        Some(Fix { own, busy, idle, plain: plain? })
    }

    fn st(pairs: &[(i64, Option<&str>)]) -> Staffing {
        pairs.iter().map(|(b, c)| (*b, c.map(String::from))).collect()
    }

    fn build(gd: &GameData, data: &[u8], s: &Staffing) -> R<BuildResult> {
        build_save_with(gd, data, &IndexMap::new(), &HashMap::new(), None, Some(s), &HashSet::new())
    }

    /// The save with one field of a node rewritten (as the selftest's patched()).
    fn patch(data: &[u8], changes: &[(&OV, &str, i64)]) -> Vec<u8> {
        let mut d = data.to_vec();
        for (node, key, val) in changes {
            let (p, e) = node.node().unwrap().offset(key).unwrap();
            match crate::odin::scalar_size(e).unwrap() {
                1 => d[p] = (*val != 0) as u8,
                4 => d[p..p + 4].copy_from_slice(&(*val as i32).to_le_bytes()),
                8 => d[p..p + 8].copy_from_slice(&(*val as u64).to_le_bytes()),
                n => panic!("size {}", n),
            }
        }
        d
    }

    fn plan_of(s: &Staffing) -> Value {
        let m: serde_json::Map<String, Value> = s.iter().map(|(b, c)| (b.to_string(), json!(c))).collect();
        json!({ "staffing": m })
    }

    fn refusal(r: R<BuildResult>) -> String {
        match r {
            Err(WriteError::Refused(m)) => m,
            Err(WriteError::Other(m)) => panic!("not a refusal: {}", m),
            Ok(_) => "ACCEPTED".into(),
        }
    }

    #[test]
    fn writer_staffing_selftest() {
        let gd = gd();
        let mut ran = 0;
        for path in saves() {
            let data = std::fs::read(&path).unwrap();
            let root = parse_odin(&data, true).unwrap();
            let f = match fixture(&gd, &root) {
                Some(f) => f,
                None => continue,
            };
            ran += 1;
            let (b1, b2) = (f.busy[0], f.busy[1]);
            let (c1, c2) = (f.own[&b1].clone().unwrap(), f.own[&b2].clone().unwrap());
            let i0 = f.idle[0].clone();
            // identity
            let r = build(&gd, &data, &f.own).unwrap();
            assert!(r.bytes == data && r.staff == Some(vec![]), "{}: own staffing not byte-identical", path);
            let r = build(&gd, &data, &Staffing::new()).unwrap();
            assert!(r.bytes == data && r.staff == Some(vec![]), "{}: empty staffing not byte-identical", path);
            assert!(load_staffing(&json!({"final": []})).unwrap().0.is_none());
            assert!(load_staffing(&json!({"staffing": {}})).unwrap().0.is_none());
            assert!(load_staffing(&json!({"staffing": null})).unwrap().0.is_none());
            // a plan without staffing writes no worker byte
            let r = write_save(&gd, &data, &json!({"final": []})).unwrap();
            assert!(r.bytes == data && r.staff.is_none(), "{}: a plan without staffing changed the file", path);
            // the changes
            let cases = [
                ("two workers swapped", st(&[(b1, Some(&c2)), (b2, Some(&c1))])),
                ("an idle character in for a worker", st(&[(b1, Some(&i0))])),
                ("a building emptied", st(&[(b1, None)])),
                ("a worker moved, an idle one in its place", st(&[(b1, Some(&c2)), (b2, Some(&i0))])),
            ];
            for (label, want) in &cases {
                let r = write_save(&gd, &data, &plan_of(want)).unwrap_or_else(|e| panic!("{} {}: {}", path, label, e));
                let out = &r.bytes;
                assert_eq!(out.len(), data.len());
                let diff: HashSet<usize> = (0..data.len()).filter(|i| data[*i] != out[*i]).collect();
                let ws = check_staffing(&gd, &root, want, &HashSet::new()).unwrap();
                let auth = authorized_bytes(&root, false, false, Some(&ws)).unwrap();
                let mine: HashSet<usize> =
                    auth.iter().filter(|(k, _)| k.contains("Worker") || **k == "Chars[].CurState").flat_map(|(_, v)| v.iter().copied()).collect();
                assert!(!diff.is_empty() && diff.is_subset(&mine), "{} {}: bytes outside the named jobs", path, label);
                let nr = parse_odin(out, false).unwrap();
                check_jobs(&gd, &nr).unwrap();
                let by = by_id(&nr);
                for (b, c) in want {
                    let w = ival(by[b], "WorkerChar").unwrap();
                    assert_eq!(if w == -1 { None } else { Some(char_name(&gd, w)) }, *c, "{} {}: building {}", path, label, b);
                }
                let ids: Vec<i64> = r.staff.as_ref().unwrap().iter().map(|c| c.id).collect();
                let want_ids: Vec<i64> = buildings(&root).iter().map(|b| bid(b)).filter(|b| want.contains_key(b)).collect();
                assert_eq!(ids, want_ids, "{} {}", path, label);
                // the save's own staffing back restores every byte but an idle-again character's WorkerBuildingType
                let back_st: Staffing = want.keys().map(|b| (*b, f.own[b].clone())).collect();
                let back = build(&gd, out, &back_st).unwrap().bytes;
                let chars = save_chars(&root).unwrap();
                let was: HashSet<usize> = chars
                    .iter()
                    .filter(|c| ival(c, "CurState").unwrap() != CHAR_WORKING)
                    .flat_map(|c| {
                        let p = c.node().unwrap().offset("WorkerBuildingType").unwrap().0;
                        p..p + 8
                    })
                    .collect();
                assert!((0..data.len()).filter(|i| data[*i] != back[*i]).all(|i| was.contains(&i)), "{} {}: write-back", path, label);
            }
            // staffing and a launch in one write
            let (lo, hi) = launch_range(&root);
            let l = Launch { x: (lo + hi) / 2.0, aim: [0.0, 1.0] };
            let r = build_save_with(&gd, &data, &IndexMap::new(), &HashMap::new(), Some(&l), Some(&st(&[(b1, Some(&c2)), (b2, Some(&c1))])), &HashSet::new())
                .unwrap();
            let nr = parse_odin(&r.bytes, false).unwrap();
            let by = by_id(&nr);
            assert_eq!(nr.get("LastHarvestX").unwrap().as_f64_strict(), Some(((lo + hi) / 2.0) as f32 as f64));
            assert_eq!((char_name(&gd, ival(by[&b1], "WorkerChar").unwrap()), char_name(&gd, ival(by[&b2], "WorkerChar").unwrap())), (c2.clone(), c1.clone()));
            // a planned building is skipped
            let planned: HashSet<i64> = [99999].into_iter().collect();
            let r = build_save_with(&gd, &data, &IndexMap::new(), &HashMap::new(), None, Some(&st(&[(99999, Some(&i0)), (99998, None)])), &planned).unwrap();
            assert!(r.bytes == data && r.staff_skipped == vec![99998, 99999]);
            // refusals
            let bn = by_id(&root);
            let chars = save_chars(&root).unwrap();
            let cn = |n: &str| chars[gd.enums.char_type.iter().position(|x| x == n).unwrap()];
            let refuse_cases: Vec<(&str, Vec<u8>, Staffing, &str)> = vec![
                ("an unknown character", data.clone(), st(&[(b1, Some("kNotACharacter"))]), "unknown"),
                ("the character that never works", data.clone(), st(&[(b1, Some(NEVER_WORKS))]), "never work"),
                ("a locked character", patch(&data, &[(cn(&i0), "IsUnlocked", 0)]), st(&[(b1, Some(&i0))]), "not unlocked"),
                ("a character on the moon", patch(&data, &[(cn(&i0), "CurState", CHAR_MOON)]), st(&[(b1, Some(&i0))]), "moon"),
                ("a character in two buildings", data.clone(), st(&[(b1, Some(&i0)), (b2, Some(&i0))]), "two buildings"),
                ("a building nobody can work", data.clone(), st(&[(f.plain, Some(&i0))]), "nobody can work"),
                (
                    "a scaffold",
                    patch(&data, &[(bn[&b1], "WorkerChar", -1), (bn[&b1], "CurState", 1), (cn(&c1), "CurState", CHAR_IDLE), (cn(&c1), "WorkerBuildingId", -1)]),
                    st(&[(b1, Some(&i0))]),
                    "scaffold",
                ),
                ("a building not in the save", data.clone(), st(&[(99999, Some(&i0))]), "not in the save"),
                ("an unnamed building's worker moved", data.clone(), st(&[(b1, Some(&c2))]), "does not name"),
                ("a worker whose record says idle", patch(&data, &[(cn(&c1), "CurState", CHAR_IDLE)]), st(&[(b2, None)]), "own record"),
                ("a worker whose building has nobody", patch(&data, &[(bn[&b1], "WorkerChar", -1)]), st(&[(b2, None)]), "own record"),
            ];
            for (label, d, want, word) in &refuse_cases {
                let m = refusal(build(&gd, d, want));
                assert!(m.contains(word), "{} {}: {}", path, label, m);
            }
            for bad in [json!([1]), json!({"x": null}), json!({"3": null, "03": null}), json!({"3": 4})] {
                assert!(load_staffing(&json!({ "staffing": bad })).is_err(), "{}: plan staffing {} accepted", path, bad);
            }
            // the byte check: the same bytes refused when the write was not asked to staff, or for another building
            let out = build(&gd, &data, &st(&[(b1, Some(&i0))])).unwrap().bytes;
            let slots: Vec<(usize, usize)> = (0..data.len()).filter(|i| data[*i] != out[*i]).map(|i| (i, 1)).collect();
            let cur = current_layout(&gd, &root).unwrap();
            let v2 = gd.enums.char_type.iter().position(|x| *x == c2).unwrap() as i64;
            let other: IndexMap<i64, i64> = [(b2, v2)].into_iter().collect();
            for s in [None, Some(&other)] {
                let m = refusal(verify(&gd, &data, &out, &cur, &slots, false, None, s).map(|_| unreachable_result()));
                assert!(m.contains("authorized fields"), "{}: byte check: {}", path, m);
            }
            let vi = gd.enums.char_type.iter().position(|x| *x == i0).unwrap() as i64;
            let half = patch(&data, &[(bn[&b1], "WorkerChar", vi)]);
            let one: IndexMap<i64, i64> = [(b1, vi)].into_iter().collect();
            let m = refusal(verify(&gd, &data, &half, &cur, &slots, false, None, Some(&one)).map(|_| unreachable_result()));
            assert!(m.contains("own record"), "{}: one side only: {}", path, m);
        }
        assert!(ran > 0, "no save with two worked buildings and an idle character");
    }

    fn unreachable_result() -> BuildResult {
        BuildResult { bytes: vec![], moved: vec![], n_buildings: 0, launch: None, staff: None, staff_skipped: vec![] }
    }

    /// Every case (the selftest's, and the plan-level refusals) through write_save here and save_layout.build in
    /// Python: the same bytes and the same report["staff"], or the same refusal word for word.
    #[test]
    fn writer_staffing_equals_python() {
        let gd = gd();
        let tmp = std::env::temp_dir().join(format!("bxp-writer-staff-{}", std::process::id()));
        std::fs::create_dir_all(&tmp).unwrap();
        let mut cases: Vec<(String, Vec<u8>, Value)> = Vec::new();
        for path in saves() {
            let data = std::fs::read(&path).unwrap();
            let root = parse_odin(&data, true).unwrap();
            let f = match fixture(&gd, &root) {
                Some(f) => f,
                None => continue,
            };
            let (b1, b2) = (f.busy[0], f.busy[1]);
            let (c1, c2) = (f.own[&b1].clone().unwrap(), f.own[&b2].clone().unwrap());
            let i0 = f.idle[0].clone();
            let bn = by_id(&root);
            let chars = save_chars(&root).unwrap();
            let cn = |n: &str| chars[gd.enums.char_type.iter().position(|x| x == n).unwrap()];
            let mut add = |label: &str, d: Vec<u8>, plan: Value| cases.push((format!("{} {}", path, label), d, plan));
            add("own", data.clone(), plan_of(&f.own));
            add("empty", data.clone(), json!({"staffing": {}}));
            add("none", data.clone(), json!({"final": []}));
            add("swap", data.clone(), plan_of(&st(&[(b1, Some(&c2)), (b2, Some(&c1))])));
            add("idle in", data.clone(), plan_of(&st(&[(b1, Some(&i0))])));
            add("emptied", data.clone(), plan_of(&st(&[(b1, None)])));
            add("moved + idle in", data.clone(), plan_of(&st(&[(b1, Some(&c2)), (b2, Some(&i0))])));
            let mut all = f.own.clone();
            if f.idle.len() > 1 {
                all.insert(b1, Some(f.idle[1].clone()));
            }
            all.insert(b2, None);
            add("everything named", data.clone(), plan_of(&all));
            let mut planned = plan_of(&st(&[(99999, Some(&i0)), (99998, None), (b1, Some(&c2)), (b2, Some(&c1))]));
            planned["final"] = json!([{"id": 99999, "pos": [0, 0, 0], "planned": true}]);
            add("planned skipped", data.clone(), planned);
            add("unknown", data.clone(), plan_of(&st(&[(b1, Some("kNotACharacter"))])));
            add("never works", data.clone(), plan_of(&st(&[(b1, Some(NEVER_WORKS))])));
            add("locked", patch(&data, &[(cn(&i0), "IsUnlocked", 0)]), plan_of(&st(&[(b1, Some(&i0))])));
            add("moon", patch(&data, &[(cn(&i0), "CurState", CHAR_MOON)]), plan_of(&st(&[(b1, Some(&i0))])));
            add("two buildings", data.clone(), plan_of(&st(&[(b1, Some(&i0)), (b2, Some(&i0))])));
            add("nobody can work", data.clone(), plan_of(&st(&[(f.plain, Some(&i0))])));
            add(
                "scaffold",
                patch(&data, &[(bn[&b1], "WorkerChar", -1), (bn[&b1], "CurState", 1), (cn(&c1), "CurState", CHAR_IDLE), (cn(&c1), "WorkerBuildingId", -1)]),
                plan_of(&st(&[(b1, Some(&i0))])),
            );
            add("not in the save", data.clone(), plan_of(&st(&[(99999, Some(&i0))])));
            add("unnamed worker moved", data.clone(), plan_of(&st(&[(b1, Some(&c2))])));
            add("record says idle", patch(&data, &[(cn(&c1), "CurState", CHAR_IDLE)]), plan_of(&st(&[(b2, None)])));
            add("building has nobody", patch(&data, &[(bn[&b1], "WorkerChar", -1)]), plan_of(&st(&[(b2, None)])));
            add("bad worker index", patch(&data, &[(bn[&b1], "WorkerChar", 99)]), plan_of(&st(&[(b2, None)])));
            add("not a map", data.clone(), json!({"staffing": [1]}));
            add("id no number", data.clone(), json!({"staffing": {"x": null}}));
            add("named twice", data.clone(), json!({"staffing": {"3": null, "03": null}}));
            add("worker no name", data.clone(), json!({"staffing": {"3": 4}}));
            add("worker a list", data.clone(), json!({"staffing": {" 7 ": ["it's", 1.5, true]}}));
            add("planned no id", data.clone(), json!({"staffing": {"3": null}, "final": [{"planned": true, "pos": [0, 0, 0]}]}));
        }
        assert!(!cases.is_empty());
        let mut list = Vec::new();
        for (i, (_, d, plan)) in cases.iter().enumerate() {
            let s = tmp.join(format!("in-{}.yankai", i));
            std::fs::write(&s, d).unwrap();
            list.push(json!({"save": s, "plan": plan, "out": tmp.join(format!("py-{}.yankai", i))}));
        }
        let cf = tmp.join("cases.json");
        std::fs::write(&cf, serde_json::to_string(&list).unwrap()).unwrap();
        let script = r#"
import json, sys
sys.path.insert(0, 'tools')
import save_layout as sl
res = []
for c in json.load(open(sys.argv[1])):
    d = open(c['save'], 'rb').read()
    try:
        t, ty = sl.load_plan(c['plan'])
        st, pl = sl.load_staffing(c['plan'])
        out, rep = sl.build(d, t, ty, None, None, None, set(pl), st)
        open(c['out'], 'wb').write(out)
        res.append({'staff': rep['staff'], 'skipped': rep['staff_skipped']})
    except sl.SaveError as e:
        res.append({'refused': str(e)})
print(json.dumps(res))
"#;
        let o = std::process::Command::new("python3").arg("-c").arg(script).arg(&cf).current_dir(repo()).output().expect("python3");
        assert!(o.status.success(), "python: {}", String::from_utf8_lossy(&o.stderr));
        let py: Vec<Value> = serde_json::from_slice(&o.stdout).unwrap();
        let mut n_same = 0;
        let mut n_ref = 0;
        for (i, ((label, d, plan), p)) in cases.iter().zip(&py).enumerate() {
            let r = write_save(&gd, d, plan);
            match (&r, p.get("refused")) {
                (Ok(r), None) => {
                    let pb = std::fs::read(tmp.join(format!("py-{}.yankai", i))).unwrap();
                    assert!(r.bytes == pb, "{}: bytes differ from Python's", label);
                    let rs = r.staff.as_ref().map(|s| Value::Array(s.iter().map(|c| c.to_json()).collect())).unwrap_or(Value::Null);
                    assert_eq!(rs, p["staff"], "{}: report differs", label);
                    assert_eq!(json!(r.staff_skipped), p["skipped"], "{}: skipped differs", label);
                    n_same += 1;
                }
                (Err(WriteError::Refused(m)), Some(pm)) => {
                    assert_eq!(Value::String(m.clone()), *pm, "{}: refusal wording", label);
                    n_ref += 1;
                }
                _ => panic!("{}: Rust {:?} vs Python {}", label, r.as_ref().map(|r| r.staff.clone()).map_err(|e| e.to_string()), p),
            }
        }
        let _ = std::fs::remove_dir_all(&tmp);
        eprintln!("writer staffing vs Python: {} writes byte-identical, {} refusals word for word", n_same, n_ref);
        assert!(n_same > 0 && n_ref > 0);
    }
}
