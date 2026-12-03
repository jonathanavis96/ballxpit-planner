//! Write a layout into a save by patching positions in place (tools/save_layout.py `build` / `check`,
//! web/engine/src/writer.ts): Buildings[i].X, .Y (float32), .Rotation (int32), and ShouldRecalculateLaunchers = true
//! when anything moved; with a launch (the plan's launch_exact) also MetaSaveData.LastHarvestX and the two floats of
//! LastHarvestAim. Every write is re-parsed and verified; refusals are worded as the Python writer words them.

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
    } else if obj.map(|o| o.contains_key("launch_exact")).unwrap_or(false) {
        // a launch-only plan: no building moves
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
}

/// save_layout.build(data, target, types, launch): the patched, verified file.
pub fn build_save(
    gd: &GameData,
    data: &[u8],
    target: &IndexMap<i64, Pos>,
    types: &HashMap<i64, String>,
    launch: Option<&Launch>,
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
    verify(gd, data, &out, &fin, &patched, !moved.is_empty(), want_launch)?;
    Ok(BuildResult { bytes: out, moved, n_buildings: fin.len(), launch: launch_rep })
}

/// writeSave(original, plan).
pub fn write_save(gd: &GameData, original: &[u8], plan: &Value) -> R<BuildResult> {
    let p = load_plan(plan)?;
    build_save(gd, original, &p.target, &p.types, None)
}
