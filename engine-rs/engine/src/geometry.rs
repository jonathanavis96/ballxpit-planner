//! Town geometry of tools/layout.py (web/engine/src/geometry.ts): footprints, the game's range rule
//! (BuildingUtl.IsInRange), owned tiles, validation, the launch ray (first_hit), the harvest area (playfield).

use crate::decode::TILE;
use crate::gamedata::GameData;
use crate::py::{py_hypot, py_round, py_tuple};
use crate::town::{Layout, Town};
use rustc_hash::FxBuildHasher;

pub type FxIndexSet<T> = indexmap::IndexSet<T, FxBuildHasher>;
pub type FxIndexMap<K, V> = indexmap::IndexMap<K, V, FxBuildHasher>;
/// Owned tiles (tile keys) in insertion order, like the TS engine's Set<number>.
pub type Tiles = FxIndexSet<i64>;

pub const CELL_HALF: f64 = 0.3125;

/// A building on the town grid (layout.Bld).
#[derive(Clone, Debug, PartialEq)]
pub struct Bld {
    pub id: i64,
    pub ty: String,
    pub x: i64,
    pub y: i64,
    pub rot: i64,
    pub lvl: i64,
    pub state: String,
    pub planned: bool,
}

impl Bld {
    pub fn pos(&self) -> [i64; 3] {
        [self.x, self.y, self.rot]
    }
}

#[inline]
pub fn tkey(x: i64, y: i64) -> i64 {
    (x + 1024) * 4096 + (y + 1024)
}
#[inline]
pub fn tx(k: i64) -> i64 {
    k.div_euclid(4096) - 1024
}
#[inline]
pub fn ty(k: i64) -> i64 {
    k.rem_euclid(4096) - 1024
}

pub fn cells_of(gd: &GameData, b: &Bld) -> Vec<(i64, i64)> {
    gd.footprint(&b.ty, b.rot).cells.iter().map(|(a, c)| (b.x + a, b.y + c)).collect()
}

pub fn size_of(gd: &GameData, b: &Bld) -> (i64, i64) {
    let f = gd.footprint(&b.ty, b.rot);
    (f.w, f.h)
}

pub fn centre(gd: &GameData, b: &Bld) -> (f64, f64) {
    let (w, h) = size_of(gd, b);
    ((b.x as f64 + (w - 1) as f64 / 2.0) * TILE, (b.y as f64 + (h - 1) as f64 / 2.0) * TILE)
}

/// The building's range in world units at its level (JS null -> 0).
pub fn range_world(gd: &GameData, b: &Bld) -> f64 {
    gd.def(&b.ty).range.as_ref().and_then(|r| r.at(b.lvl)).unwrap_or(0.0)
}

/// BuildingUtl.IsInRange(src centre, src range, tgt).
pub fn in_range(gd: &GameData, src: &Bld, tgt: &Bld) -> bool {
    in_range_r(gd, src, tgt, range_world(gd, src))
}

pub fn in_range_r(gd: &GameData, src: &Bld, tgt: &Bld, rr: f64) -> bool {
    let (sx, sy) = centre(gd, src);
    let (x0, x1, y0, y1) = (sx - rr, sx + rr, sy - rr, sy + rr);
    let ct = gd.def(&tgt.ty).collider;
    if ct == Some(0) {
        let (tx_, ty_) = centre(gd, tgt);
        let (w, h) = size_of(gd, tgt);
        let (w, h) = (w as f64, h as f64);
        return x1 >= tx_ - w * 0.5 && tx_ + w * 0.5 >= x0 && y1 >= ty_ - h * 0.5 && ty_ + h * 0.5 >= y0;
    }
    if ct == Some(1) {
        for (a, c) in &gd.footprint(&tgt.ty, tgt.rot).cells {
            let wx = (tgt.x + a) as f64 * TILE;
            let wy = (tgt.y + c) as f64 * TILE;
            if x1 >= wx - CELL_HALF && wx + CELL_HALF >= x0 && y1 >= wy - CELL_HALF && wy + CELL_HALF >= y0 {
                return true;
            }
        }
        return false;
    }
    let (tx_, ty_) = centre(gd, tgt);
    (tx_ - sx).abs() <= rr && (ty_ - sy).abs() <= rr
}

/// Wheat tiles do not bounce workers; everything else does.
pub fn bounces(gd: &GameData, t: &str) -> bool {
    gd.roles(t).resource.as_deref() != Some("kWheat")
}

/// Owned tiles: every tile of a purchased chunk, plus `extra_chunks`.
pub fn owned_tiles(town: &Town, extra_chunks: &[(i64, i64)]) -> Tiles {
    let mut tiles = Tiles::default();
    let chunks: Vec<(i64, i64)> = town.chunks.iter().filter(|c| c.purchased).map(|c| (c.cx, c.cy)).collect();
    for &(cx, cy) in chunks.iter().chain(extra_chunks.iter()) {
        for x in cx * 8..cx * 8 + 8 {
            for y in cy * 6..cy * 6 + 6 {
                tiles.insert(tkey(x, y));
            }
        }
    }
    tiles
}

/// layout.town_from_save; ids in `scaffold_ids` count as scaffolds.
pub fn town_from_save(town: &Town, scaffold_ids: &[i64]) -> Vec<Bld> {
    town.buildings
        .iter()
        .map(|b| Bld {
            id: b.id,
            ty: b.ty.clone(),
            x: b.x,
            y: b.y,
            rot: b.rotation,
            lvl: b.upgrade_lvl,
            state: if scaffold_ids.contains(&b.id) { "kScaffold".into() } else { b.state.clone() },
            planned: false,
        })
        .collect()
}

pub fn layout_of(town: &Town) -> Layout {
    town.buildings.iter().map(|b| (b.id, (b.x, b.y, b.rotation.rem_euclid(4)))).collect()
}

pub fn apply_layout(town: &Town, layout: &Layout) -> Vec<Bld> {
    town_from_save(town, &[])
        .into_iter()
        .map(|mut b| {
            if let Some(&(x, y, r)) = layout.get(&b.id) {
                b.x = x;
                b.y = y;
                b.rot = r;
            }
            b
        })
        .collect()
}

#[derive(Clone, Debug, serde::Serialize)]
pub struct Problem {
    pub id: i64,
    pub kind: &'static str,
    pub message: String,
}

/// layout.validate: cells outside the owned tiles and overlapping cells.
pub fn validate_blds(gd: &GameData, layout: &[Bld], tiles: &Tiles) -> Vec<Problem> {
    let mut probs = Vec::new();
    let mut occ: FxIndexMap<i64, usize> = FxIndexMap::default();
    for (i, b) in layout.iter().enumerate() {
        for c in cells_of(gd, b) {
            let k = tkey(c.0, c.1);
            if !tiles.contains(&k) {
                probs.push(Problem {
                    id: b.id,
                    kind: "off-land",
                    message: format!("{} #{} cell {} outside owned tiles", gd.name_of(&b.ty), b.id, py_tuple(&[c.0, c.1])),
                });
            }
            if let Some(&o) = occ.get(&k) {
                let ob = &layout[o];
                probs.push(Problem {
                    id: b.id,
                    kind: "overlap",
                    message: format!(
                        "{} #{} overlaps {} #{} at {}",
                        gd.name_of(&b.ty),
                        b.id,
                        gd.name_of(&ob.ty),
                        ob.id,
                        py_tuple(&[c.0, c.1])
                    ),
                });
            }
            occ.insert(k, i);
        }
    }
    probs
}

/// Fast validity test (no messages): true when every cell is owned and no two buildings share one.
pub fn is_valid(gd: &GameData, layout: &[Bld], tiles: &Tiles) -> bool {
    let mut occ: rustc_hash::FxHashSet<i64> = Default::default();
    for b in layout {
        for (a, c) in &gd.footprint(&b.ty, b.rot).cells {
            let k = tkey(b.x + a, b.y + c);
            if !tiles.contains(&k) || !occ.insert(k) {
                return false;
            }
        }
    }
    true
}

/// validate(gd, town, layout): bad rotations, unknown types, cells off the owned land, overlaps.
pub fn validate(gd: &GameData, town: &Town, layout: &Layout, extra_chunks: &[(i64, i64)]) -> Vec<Problem> {
    let mut probs = Vec::new();
    for (id, p) in layout {
        if !(0..=3).contains(&p.2) {
            probs.push(Problem { id: *id, kind: "rotation", message: format!("building {}: rotation {} not in 0..3", id, p.2) });
        }
    }
    let blds = apply_layout(town, layout);
    let mut ok = Vec::new();
    for b in &blds {
        if gd.bdef(&b.ty).is_none() {
            probs.push(Problem { id: b.id, kind: "unknown-type", message: format!("building {}: unknown type {}", b.id, b.ty) });
        } else {
            ok.push(b.clone());
        }
    }
    let mut seen = std::collections::HashSet::new();
    for b in &blds {
        if !seen.insert(b.id) {
            probs.push(Problem { id: b.id, kind: "duplicate-id", message: format!("building id {} appears twice", b.id) });
        }
    }
    if probs.iter().any(|p| p.kind == "rotation") {
        return probs;
    }
    probs.extend(validate_blds(gd, &ok, &owned_tiles(town, extra_chunks)));
    probs
}

/// Cell -> building index; planned buildings left out unless build_all.
pub type Occ = FxIndexMap<i64, usize>;

pub fn occupancy(gd: &GameData, layout: &[Bld], build_all: bool) -> Occ {
    let mut occ = Occ::default();
    for (i, b) in layout.iter().enumerate() {
        if b.planned && !build_all {
            continue;
        }
        for (a, c) in &gd.footprint(&b.ty, b.rot).cells {
            occ.insert(tkey(b.x + a, b.y + c), i);
        }
    }
    occ
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Hit {
    None,
    Edge,
    B(usize),
}

pub struct RayHit {
    pub hit: Hit,
    pub path: Vec<(i64, i64)>,
}

/// layout.first_hit: march a ray from just below row 0 along aim (step 0.1, 40 units).
pub fn first_hit(gd: &GameData, layout: &[Bld], occ: &Occ, tiles: &Tiles, x0: f64, aim: [f64; 2]) -> RayHit {
    first_hit_step(gd, layout, occ, tiles, x0, aim, 0.1, 40.0)
}

#[allow(clippy::too_many_arguments)]
pub fn first_hit_step(gd: &GameData, layout: &[Bld], occ: &Occ, tiles: &Tiles, x0: f64, aim: [f64; 2], step: f64, max_len: f64) -> RayHit {
    let mut x = x0;
    let mut y = -0.5 * TILE - 0.01;
    let n = py_hypot(aim[0], aim[1]);
    let dx = (aim[0] / n) * step;
    let dy = (aim[1] / n) * step;
    let mut path: Vec<(i64, i64)> = Vec::new();
    let steps = (max_len / step).trunc() as i64;
    for _ in 0..steps {
        x += dx;
        y += dy;
        let cx = py_round(x / TILE) as i64;
        let cy = py_round(y / TILE) as i64;
        if cy < 0 {
            continue;
        }
        let k = tkey(cx, cy);
        if !tiles.contains(&k) {
            return RayHit { hit: Hit::Edge, path };
        }
        if let Some(&bi) = occ.get(&k) {
            if bounces(gd, &layout[bi].ty) {
                return RayHit { hit: Hit::B(bi), path };
            }
        }
        if path.last() != Some(&(cx, cy)) {
            path.push((cx, cy));
        }
    }
    RayHit { hit: Hit::None, path }
}

/// layout.playfield: (field, entry).
pub fn playfield(gd: &GameData, layout: &[Bld], occ: &Occ, tiles: &Tiles) -> (FxIndexSet<i64>, FxIndexSet<i64>) {
    let y0 = tiles.iter().map(|&k| ty(k)).min().unwrap_or(i64::MAX);
    let mut free = FxIndexSet::default();
    for &k in tiles {
        match occ.get(&k) {
            Some(&bi) if bounces(gd, &layout[bi].ty) => {}
            _ => {
                free.insert(k);
            }
        }
    }
    let mut entry = FxIndexSet::default();
    for &k in &free {
        if ty(k) == y0 {
            entry.insert(k);
        }
    }
    let mut seen = entry.clone();
    let mut stack: Vec<i64> = entry.iter().copied().collect();
    while let Some(k) = stack.pop() {
        let (cx, cy) = (tx(k), ty(k));
        for nk in [tkey(cx + 1, cy), tkey(cx - 1, cy), tkey(cx, cy + 1), tkey(cx, cy - 1)] {
            if free.contains(&nk) && !seen.contains(&nk) {
                seen.insert(nk);
                stack.push(nk);
            }
        }
    }
    (seen, entry)
}

/// layout.exposed: how many of b's cells have a side on the field.
pub fn exposed(gd: &GameData, b: &Bld, field: &FxIndexSet<i64>) -> i64 {
    let mut n = 0;
    for (cx, cy) in cells_of(gd, b) {
        if field.contains(&tkey(cx + 1, cy))
            || field.contains(&tkey(cx - 1, cy))
            || field.contains(&tkey(cx, cy + 1))
            || field.contains(&tkey(cx, cy - 1))
        {
            n += 1;
        }
    }
    n
}

/// layout.place_free: a planned building of type t at the first free spot (top row first, then left).
pub fn place_free(gd: &GameData, layout: &[Bld], tiles: &Tiles, t: &str, id: i64) -> Option<Bld> {
    place_free_where(gd, layout, tiles, t, id, &mut |_| true)
}

/// place_free's first free spot that `ok` accepts (the same order: top row first, left to right, each rotation).
pub fn place_free_where(gd: &GameData, layout: &[Bld], tiles: &Tiles, t: &str, id: i64, ok: &mut dyn FnMut(&Bld) -> bool) -> Option<Bld> {
    let mut occ: rustc_hash::FxHashSet<i64> = Default::default();
    for b in layout {
        for (x, y) in cells_of(gd, b) {
            occ.insert(tkey(x, y));
        }
    }
    let mut order: Vec<i64> = tiles.iter().copied().collect();
    order.sort_by(|a, b| ty(*b).cmp(&ty(*a)).then(tx(*a).cmp(&tx(*b))));
    for k in order {
        for &r in &gd.def(t).distinct {
            let b = Bld { id, ty: t.into(), x: tx(k), y: ty(k), rot: r, lvl: 0, state: "kNormal".into(), planned: true };
            if cells_of(gd, &b).iter().all(|&(x, y)| tiles.contains(&tkey(x, y)) && !occ.contains(&tkey(x, y))) && ok(&b) {
                return Some(b);
            }
        }
    }
    None
}
