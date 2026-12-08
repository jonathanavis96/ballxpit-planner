//! EVERY HARVESTER NEXT TO ITS RESOURCE (mineedge; a screenshot of his layout, 8 Dec 22:2x: Stone Mines by the
//! left and bottom walls sit among wheat). A hard rule of every search (helper, site, script), on by default (RULE,
//! ScoreCtx.reach, ScoreOpts reachRule).
//!
//! WHY. The edge rule (seeds::EDGE_HARD) keeps pierced slabs and trees off the cells within its depth of a wall (two rows
//! at Fast harvest's 1/25 s), and a Stone Mine reaches only one ring past its own cells. A Stone Mine on the wall then has
//! at most the four cells of its ring's inner side for stone (his town, 8 Dec: 3 or 4 stone where a mine in the open has
//! 12), the rest wheat; one the edge-safe start emptied has nothing. The one exact run hardly sees a harvester's trickle
//! beside the workers' bounces, so nothing in the search kept them off the wall (measured: with the rule off, 8 of 8
//! picks of a 2-minute search on his save had 2 to 5 of the 6 Stone Mines on the wall, with 3 or 4 stone each).
//!
//! THE RULE. A RULED HARVESTER is a built harvester of wheat, wood or stone (seeds::harvesters_by_res: Farms, Lumberyards,
//! Stone Mines and the harvesting houses). It is BAD when
//! - no built tile of its resource is in its range (geometry::in_range, the game's BuildingUtl.IsInRange): STRANDED; or
//! - it is a workstation (Farm, Lumberyard, Stone Mine) of a resource the edge rule keeps off the wall rows (a slab or
//!   tree some worker pierces, the rule on) and one of its cells is within the rule's depth plus one ring of a wall
//!   (seeds::wall_dist <= depth + 1): ON THE WALL ROWS, its ring partly where its resource may not stand.
//! The rule keeps the number of bad harvesters from rising:
//! - the start (fix_start), on every seed's start after the enclosed rule's packing and the edge-safe start: each bad
//!   harvester takes the spot with the most tiles of its resource in range that is clear of the wall rows (when it has to
//!   be), trading places with the one-cell buildings on it (they take the cells it left), when that keeps the edge rule (a
//!   pierced tile it displaces never goes nearer a wall than the rule allows), closes no resource tile in, makes no other
//!   harvester bad and keeps the wedge lock and a legal launch (the caller's check);
//! - every trial move of the search, of the tidy pass and of the planned-building step that would raise the number is
//!   undone before it is scored (search.rs AnnealOpts.reach);
//! - the result says the pick's number and each harvester's tiles in range (layout::search "reachRule").

use crate::decode::TILE;
use crate::gamedata::{GameData, HarvKind};
use crate::geometry::{cells_of, centre, in_range, is_valid, range_world, tkey, tx, ty, Bld, Tiles};
use crate::score::{model, ScoreCtx};
use crate::town::Launch;
use rustc_hash::FxHashMap;
use serde_json::json;

/// The rule is on for every search unless ScoreOpts reachRule says false (measurements).
pub const RULE: bool = true;
/// The resources the rule watches (economy RES index): wheat, wood, stone.
pub const RES: [i32; 3] = [1, 2, 3];
/// fix_start: the best spots (by tiles in range) given the full check, per bad harvester.
pub const FIX_TRIES: usize = 400;

/// What the rule watches on a layout (by index of l).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Marks {
    /// +r for a ruled harvester of resource r, -r for a built resource tile of r, 0 otherwise.
    pub res: Vec<i32>,
    /// per ruled harvester: the least seeds::wall_dist each of its cells must have (0: none; edge depth + 2 for a
    /// workstation of a resource the edge rule keeps off the wall rows).
    pub clear: Vec<i64>,
}

impl Marks {
    pub fn is_empty(&self) -> bool {
        !self.res.iter().any(|&m| m > 0)
    }
}

/// The rule's marks on l. `edge`: the edge rule is on for this search (its depth ctx.edge_depth), so a workstation of a
/// resource the crew pierces must stand clear of the wall rows.
pub fn marks(ctx: &ScoreCtx, l: &[Bld], launch: &Launch, edge: bool) -> Marks {
    let gd = &*ctx.gd;
    let m = model(ctx, l, None);
    let mut res = vec![0i32; l.len()];
    let mut clear = vec![0i64; l.len()];
    for (r, hs) in crate::seeds::harvesters_by_res(ctx, l) {
        if RES.contains(&r) {
            for h in hs {
                res[h] = r;
            }
        }
    }
    for (i, b) in l.iter().enumerate() {
        if res[i] == 0 && !b.planned {
            if let Some(t) = m.b[i].tile {
                if RES.contains(&t.0) {
                    res[i] = -t.0;
                }
            }
        }
    }
    if edge {
        let (pw, ps) = crate::seeds::crew_pierces(ctx, l, launch);
        for (i, b) in l.iter().enumerate() {
            let ws = matches!(gd.roles(&b.ty).harvest, Some((_, HarvKind::Workstation)));
            if ws && ((res[i] == 2 && pw) || (res[i] == 3 && ps)) {
                clear[i] = ctx.edge_depth.max(1) + 2;
            }
        }
    }
    Marks { res, clear }
}

/// Whether the rule has anything to watch (a ruled harvester).
pub fn active(mk: &Marks) -> bool {
    !mk.is_empty()
}

/// Whether the tile b may be in range of a harvester centred at c with range rr: a cheap box test before
/// geometry::in_range (a tile's anchor within the range plus three cells of the centre).
#[inline]
fn near(c: (f64, f64), rr: f64, b: &Bld) -> bool {
    let m = rr + 3.0 * TILE;
    (b.x as f64 * TILE - c.0).abs() <= m && (b.y as f64 * TILE - c.1).abs() <= m
}

/// The tiles of h's resource in its range on l (indices), h a ruled harvester.
pub fn tiles_in_range(gd: &GameData, l: &[Bld], mk: &Marks, h: usize) -> Vec<usize> {
    let (r, rr, c) = (mk.res[h], range_world(gd, &l[h]), centre(gd, &l[h]));
    (0..l.len()).filter(|&t| mk.res[t] == -r && near(c, rr, &l[t]) && in_range(gd, &l[h], &l[t])).collect()
}

/// Whether h has any tile of its resource in range (tiles_in_range, stopping at the first).
pub fn reaches(gd: &GameData, l: &[Bld], mk: &Marks, h: usize) -> bool {
    let (r, rr, c) = (mk.res[h], range_world(gd, &l[h]), centre(gd, &l[h]));
    (0..l.len()).any(|t| mk.res[t] == -r && near(c, rr, &l[t]) && in_range(gd, &l[h], &l[t]))
}

/// The nearest a building's cells come to a wall (seeds::wall_dist, up to `max`; max + 1: farther).
pub fn wall_of(gd: &GameData, b: &Bld, tiles: &Tiles, max: i64) -> i64 {
    cells_of(gd, b).iter().map(|&(x, y)| crate::seeds::wall_dist(tiles, x, y, max)).min().unwrap_or(max + 1)
}

/// Whether h stands clear of the wall rows (always, when it need not).
pub fn clear_of_wall(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks, h: usize) -> bool {
    let need = mk.clear[h];
    need <= 1 || wall_of(gd, &l[h], tiles, need) >= need
}

/// Whether the ruled harvester h is bad: stranded, or on the wall rows.
pub fn bad(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks, h: usize) -> bool {
    mk.res[h] > 0 && (!clear_of_wall(gd, l, tiles, mk, h) || !reaches(gd, l, mk, h))
}

/// The bad harvesters of l, by index.
pub fn bad_list(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks) -> Vec<usize> {
    (0..l.len()).filter(|&h| bad(gd, l, tiles, mk, h)).collect()
}

/// How many harvesters of l are bad (what the rule keeps from rising).
pub fn count(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks) -> usize {
    (0..l.len()).filter(|&h| bad(gd, l, tiles, mk, h)).count()
}

fn res_name(r: i32) -> &'static str {
    match r {
        1 => "wheat",
        2 => "wood",
        3 => "stone",
        _ => "?",
    }
}

/// Each ruled harvester of l: its tiles of its resource in range, how far it stands from a wall (seeds::wall_dist up to
/// 6), the clearance it needs, whether it is bad. For the result and `bxp reach`.
pub fn report(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks) -> serde_json::Value {
    let mut rows = Vec::new();
    let mut hs: Vec<usize> = (0..l.len()).filter(|&h| mk.res[h] > 0).collect();
    hs.sort_by_key(|&h| (mk.res[h], l[h].id));
    for h in hs {
        let n = tiles_in_range(gd, l, mk, h).len();
        rows.push(json!({"id": l[h].id, "name": gd.name_of(&l[h].ty), "res": res_name(mk.res[h]), "x": l[h].x, "y": l[h].y,
                         "inRange": n, "wall": wall_of(gd, &l[h], tiles, 6), "needWall": mk.clear[h], "bad": bad(gd, l, tiles, mk, h)}));
    }
    let stranded = rows.iter().filter(|r| r["inRange"].as_u64() == Some(0)).count();
    let n = rows.iter().filter(|r| r["bad"].as_bool() == Some(true)).count();
    json!({"bad": n, "stranded": stranded, "harvesters": rows})
}

/// One line: "Stone Mine #12 (3,4): 0 stone in range, 1 from a wall (needs 4); ...".
pub fn text(rep: &serde_json::Value) -> String {
    let rows = rep["harvesters"].as_array().cloned().unwrap_or_default();
    let parts: Vec<String> = rows
        .iter()
        .map(|r| {
            let need = r["needWall"].as_i64().unwrap_or(0);
            format!("{} #{} ({},{}): {} {} in range, {} from a wall{}{}", r["name"].as_str().unwrap_or("?"), r["id"], r["x"], r["y"], r["inRange"], r["res"].as_str().unwrap_or("?"),
                    r["wall"], if need > 1 { format!(" (needs {need})") } else { String::new() }, if r["bad"].as_bool() == Some(true) { " BAD" } else { "" })
        })
        .collect();
    format!("{} of {} harvesters bad ({} with nothing of their resource in range, the rest on the wall rows); {}", rep["bad"], rows.len(), rep["stranded"], parts.join("; "))
}

/// What fix_start did.
#[derive(Clone, Debug, Default)]
pub struct Fixed {
    pub before: usize,
    pub left: usize,
    /// (id, from (x, y, rot), to (x, y, rot), tiles of its resource in range after, one-cell buildings it traded with)
    pub moved: Vec<(i64, [i64; 3], [i64; 3], usize, usize)>,
}

impl Fixed {
    pub fn text(&self) -> String {
        format!("harvesters next to their resource: {} bad at the start (nothing in range, or on the wall rows), {} moved, {} left", self.before, self.moved.len(), self.left)
    }
}

/// THE START: each bad harvester to the spot with the most tiles of its resource in range (clear of the wall rows when it
/// must be), trading places with the one-cell buildings on that spot (they take the cells it leaves; a slab or tree the
/// edge rule keeps off those cells relays through a wheat field), or with a building of the same shape that is no
/// harvester and no resource tile. A spot is taken only
/// when every check holds: the layout is valid, the harvester is then not bad, fewer harvesters are bad than before, no
/// pierced slab or tree (`pierced`, seeds::edge_pierced; empty: the edge rule is off) lands nearer a wall than the rule
/// allows (`depth`), no more resource tiles are closed in (enclosed.rs, when ctx.enclosed), and `check` (the wedge lock,
/// a legal launch) passes. `keep`: indices that never move. l is changed only by moves that pass.
pub fn fix_start(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, mk: &Marks, pierced: &[bool], depth: i64, keep: &[usize], check: &mut dyn FnMut(&[Bld]) -> bool) -> Fixed {
    let gd = &*ctx.gd;
    let mut out = Fixed::default();
    let mut st = bad_list(gd, l, tiles, mk);
    out.before = st.len();
    if st.is_empty() {
        return out;
    }
    st.sort_by_key(|&h| l[h].id);
    let depth = depth.max(1);
    let enc0 = if ctx.enclosed { crate::enclosed::count(gd, l, tiles) } else { 0 };
    let mut tl: Vec<i64> = tiles.iter().copied().collect();
    tl.sort_unstable();
    let dbg = std::env::var("BXP_REACH_DEBUG").is_ok();
    for h in st {
        if keep.contains(&h) || l[h].planned || !bad(gd, l, tiles, mk, h) {
            continue;
        }
        let n_now = count(gd, l, tiles, mk);
        let mut occ: FxHashMap<i64, usize> = FxHashMap::default();
        for (i, b) in l.iter().enumerate() {
            for (x, y) in cells_of(gd, b) {
                occ.insert(tkey(x, y), i);
            }
        }
        let mut old_cells: Vec<(i64, i64)> = cells_of(gd, &l[h]);
        old_cells.sort_unstable();
        let mine: rustc_hash::FxHashSet<i64> = old_cells.iter().map(|&(x, y)| tkey(x, y)).collect();
        let rots: Vec<i64> = {
            let mut v = vec![l[h].rot];
            v.extend(gd.def(&l[h].ty).distinct.iter().copied().filter(|&r| r != l[h].rot));
            v
        };
        let r = mk.res[h];
        let need = mk.clear[h];
        let rr = range_world(gd, &l[h]);
        let (ox, oy) = (l[h].x, l[h].y);
        // the displaced one-cell buildings into the cells it left: the pierced slabs and trees first, each to the free cell
        // farthest from a wall when the edge rule allows it there, else (a RELAY) to the cell of the nearest wheat field (or
        // other unpierced one-cell resource tile) that stands outside the rule's rows and off the new spot, that tile going
        // to the free cell instead; then the others each to the nearest free cell. None when no way keeps the edge rule.
        // The moves are (building, its new cell).
        let pr = |o: usize| pierced.get(o).copied().unwrap_or(false);
        let relays: Vec<usize> = (0..l.len())
            .filter(|&w| {
                w != h && !keep.contains(&w) && !l[w].planned && !pr(w) && mk.res[w] <= 0 && gd.roles(&l[w].ty).has_resource && cells_of(gd, &l[w]).len() == 1
                    && crate::seeds::wall_dist(tiles, l[w].x, l[w].y, depth) > depth
            })
            .collect();
        let assign = |occs: &[usize], foot: &[(i64, i64)]| -> Option<Vec<(usize, [i64; 3])>> {
            let mut free = old_cells.clone();
            let mut os = occs.to_vec();
            os.sort_by_key(|&o| (!pr(o), l[o].id));
            let mut out: Vec<(usize, [i64; 3])> = Vec::with_capacity(os.len());
            let mut used: Vec<usize> = Vec::new();
            for o in os {
                let (x0, y0) = (l[o].x, l[o].y);
                if pr(o) {
                    let db = crate::seeds::wall_dist(tiles, x0, y0, depth);
                    let j = (0..free.len()).max_by_key(|&j| (crate::seeds::wall_dist(tiles, free[j].0, free[j].1, depth), -((free[j].0 - x0).abs() + (free[j].1 - y0).abs())))?;
                    let da = crate::seeds::wall_dist(tiles, free[j].0, free[j].1, depth);
                    if !((da <= depth && db > depth) || (da == 1 && db > 1)) {
                        let (x, y) = free.swap_remove(j);
                        out.push((o, [x, y, l[o].rot]));
                        continue;
                    }
                    // a relay: the nearest unpierced one-cell tile outside the rule's rows, not on the new spot
                    let w = relays
                        .iter()
                        .copied()
                        .filter(|w| !occs.contains(w) && !used.contains(w) && !foot.contains(&(l[*w].x, l[*w].y)))
                        .min_by_key(|&w| ((l[w].x - x0).abs() + (l[w].y - y0).abs(), l[w].id))?;
                    used.push(w);
                    let j = (0..free.len()).min_by_key(|&j| ((free[j].0 - l[w].x).abs() + (free[j].1 - l[w].y).abs(), free[j]))?;
                    out.push((o, [l[w].x, l[w].y, l[o].rot]));
                    let (x, y) = free.swap_remove(j);
                    out.push((w, [x, y, l[w].rot]));
                } else {
                    let j = (0..free.len()).min_by_key(|&j| ((free[j].0 - x0).abs() + (free[j].1 - y0).abs(), free[j]))?;
                    let (x, y) = free.swap_remove(j);
                    out.push((o, [x, y, l[o].rot]));
                }
            }
            Some(out)
        };
        // (score: tiles in range not counting the ones it displaces, then nearest its old spot)
        let mut cands: Vec<(usize, i64, [i64; 3], Vec<(usize, [i64; 3])>)> = Vec::new();
        // a SAME-SHAPE SWAP: a building that is no harvester and no resource tile, covering exactly the spot's cells, takes
        // the cells h leaves (in a rotation that covers them exactly): a house may stand on the wall rows, a slab may not
        let mut old_sorted = old_cells.clone();
        old_sorted.sort_unstable();
        let swap_into_old = |o: usize| -> Option<[i64; 3]> {
            let mut rs = vec![l[o].rot];
            rs.extend(gd.def(&l[o].ty).distinct.iter().copied().filter(|&r| r != l[o].rot));
            for r2 in rs {
                for &(ax, ay) in &old_cells {
                    let mut b = l[o].clone();
                    b.x = ax;
                    b.y = ay;
                    b.rot = r2;
                    let mut c = cells_of(gd, &b);
                    c.sort_unstable();
                    if c == old_sorted {
                        return Some([ax, ay, r2]);
                    }
                }
            }
            None
        };
        let mut why = [0usize; 3]; // (debug) spots that fail the cells, the edge rule's trade, have nothing in range
        for &k in &tl {
            for &rot in &rots {
                let mut q = l[h].clone();
                q.x = tx(k);
                q.y = ty(k);
                q.rot = rot;
                let cells = cells_of(gd, &q);
                let mut occs: Vec<usize> = Vec::new();
                let ok = cells.iter().all(|&(x, y)| {
                    let c = tkey(x, y);
                    if !tiles.contains(&c) || mine.contains(&c) || (need > 1 && crate::seeds::wall_dist(tiles, x, y, need) < need) {
                        return false;
                    }
                    match occ.get(&c) {
                        None => true,
                        Some(&o) => {
                            if !occs.contains(&o) {
                                occs.push(o);
                            }
                            !keep.contains(&o) && !l[o].planned && mk.res[o] <= 0 && (cells_of(gd, &l[o]).len() == 1 || !gd.roles(&l[o].ty).has_resource)
                        }
                    }
                });
                if !ok || occs.len() > old_cells.len() {
                    why[0] += 1;
                    continue;
                }
                let big: Vec<usize> = occs.iter().copied().filter(|&o| cells_of(gd, &l[o]).len() > 1).collect();
                let asg = if big.is_empty() {
                    assign(&occs, &cells)
                } else if occs.len() == 1 && {
                    let mut c = cells_of(gd, &l[big[0]]);
                    c.sort_unstable();
                    let mut sc = cells.clone();
                    sc.sort_unstable();
                    c == sc
                } {
                    swap_into_old(big[0]).map(|p| vec![(big[0], p)])
                } else {
                    None
                };
                let Some(asg) = asg else {
                    why[1] += 1;
                    continue;
                };
                let qc = centre(gd, &q);
                // (the tiles it will have in range: where the trade leaves them)
                let moved_to: FxHashMap<usize, [i64; 3]> = asg.iter().copied().collect();
                let n = (0..l.len())
                    .filter(|&t| {
                        if mk.res[t] != -r {
                            return false;
                        }
                        let mut b = l[t].clone();
                        if let Some(&[x, y, _]) = moved_to.get(&t) {
                            b.x = x;
                            b.y = y;
                        }
                        near(qc, rr, &b) && in_range(gd, &q, &b)
                    })
                    .count();
                if n == 0 {
                    why[2] += 1;
                    continue;
                }
                let d = (q.x - ox).abs() + (q.y - oy).abs();
                cands.push((n, d, [q.x, q.y, q.rot], asg));
            }
        }
        cands.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)).then(a.2.cmp(&b.2)));
        if dbg {
            eprintln!("reach fix: {} #{} at ({},{}) rot {}: {} candidate spots (not: cells {}, edge trade {}, nothing in range {}; {} relays)", gd.name_of(&l[h].ty), l[h].id, ox, oy, l[h].rot, cands.len(), why[0], why[1], why[2], relays.len());
        }
        for (n, _, p, asg) in cands.into_iter().take(FIX_TRIES) {
            let mut l2 = l.clone();
            l2[h].x = p[0];
            l2[h].y = p[1];
            l2[h].rot = p[2];
            for &(o, [x, y, r2]) in &asg {
                l2[o].x = x;
                l2[o].y = y;
                l2[o].rot = r2;
            }
            if dbg {
                eprintln!("  spot {p:?} ({n} in range, {} traded): valid {} bad {} count {} (now {n_now}) enclosed {} (start {enc0})",
                          asg.len(), is_valid(gd, &l2, tiles), bad(gd, &l2, tiles, mk, h), count(gd, &l2, tiles, mk), crate::enclosed::count(gd, &l2, tiles));
            }
            if !is_valid(gd, &l2, tiles) || bad(gd, &l2, tiles, mk, h) || count(gd, &l2, tiles, mk) >= n_now {
                continue;
            }
            if ctx.enclosed && crate::enclosed::count(gd, &l2, tiles) > enc0 {
                continue;
            }
            if !check(&l2) {
                continue;
            }
            out.moved.push((l[h].id, [ox, oy, l[h].rot], p, n, asg.len()));
            *l = l2;
            break;
        }
    }
    out.left = count(gd, l, tiles, mk);
    out
}

/// fix_start with the edge rule as the search keeps it (one-run scoring: seeds::edge_pierced at ctx.edge_depth), and its
/// marks.
pub fn fix_start_edge(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, launch: &Launch, keep: &[usize], check: &mut dyn FnMut(&[Bld]) -> bool) -> Fixed {
    let edge = ctx.edge_hard && ctx.det();
    let pierced = if edge { crate::seeds::edge_pierced(ctx, l, launch) } else { vec![] };
    let mk = marks(ctx, l, launch, edge);
    fix_start(ctx, l, tiles, &mk, &pierced, ctx.edge_depth, keep, check)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::layout::{ctx_for, layout_blds, ScoreOpts};
    use std::sync::Arc;

    fn his() -> Option<(ScoreCtx, Vec<Bld>, Tiles)> {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let save = root.join("data/save.json");
        let gdp = root.join("web/app/src/data/gamedata.json");
        if !save.exists() || !gdp.exists() {
            return None;
        }
        let gd = Arc::new(crate::gamedata::GameData::from_json_str(&std::fs::read_to_string(gdp).ok()?).ok()?);
        let town = Arc::new(crate::town::Town::from_value(serde_json::from_str(&std::fs::read_to_string(save).ok()?).ok()?).ok()?);
        let so = ScoreOpts { aim: Some(crate::harvest::AimMode::Scripted), frame_dt: Some(0.03999999910593033), ..Default::default() };
        let ctx = ctx_for(gd, town, &so);
        let b = layout_blds(&ctx, None, &so).ok()?;
        Some((ctx, b.l, b.tiles))
    }

    /// fix_start leaves no stranded harvester it could fix, never strands another, keeps the layout valid and the edge rule.
    #[test]
    fn fix_start_keeps_every_rule() {
        let Some((ctx, mut l, tiles)) = his() else { return };
        let gd = ctx.gd.clone();
        let mk = marks(&ctx, &l, &ctx.launch, true);
        // the edge-safe start first, as the search's seeds: it empties the wall rows of slabs, which strands wall mines
        crate::seeds::edge_safe(&ctx, &mut l, &tiles, &ctx.launch, &[]);
        let before = count(&gd, &l, &tiles, &mk);
        let pierced = crate::seeds::edge_pierced(&ctx, &l, &ctx.launch);
        let depth = ctx.edge_depth;
        let edge = |l: &[Bld]| crate::seeds::edge_count_within(&ctx, l, &tiles, &ctx.launch, depth);
        let e0 = edge(&l);
        let enc0 = crate::enclosed::count(&gd, &l, &tiles);
        let f = fix_start(&ctx, &mut l, &tiles, &mk, &pierced, depth, &[], &mut |_| true);
        eprintln!("{} -> {}", f.text(), text(&report(&gd, &l, &tiles, &mk)));
        assert_eq!(f.before, before);
        assert!(before > 0, "his save had no bad harvester after the edge-safe start (the test proves little)");
        assert!(f.left < before, "the start fix moved nothing");
        assert!(is_valid(&gd, &l, &tiles));
        assert!(edge(&l) <= e0, "the start fix put a pierced tile nearer a wall");
        assert!(crate::enclosed::count(&gd, &l, &tiles) <= enc0, "the start fix closed a resource tile in");
    }
}
