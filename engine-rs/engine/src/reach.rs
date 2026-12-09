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
//!
//! THE RING RULE (ringrule; 9 Dec 01:5x): a harvester's ring holds its own resource. Harvesters collect while he
//! is away (the game's idle harvest), so a tree in a Stone Mine's range, a slab in a Lumberyard's or stone and trees in a
//! Farm's are lost away income every hour, which the one harvest's score barely sees ("even if it's a tiny bit worse, you
//! still could get more in the long run"). A RING VIOLATION is a pair (ruled harvester h, built tile t of wheat, wood or
//! stone in h's range, geometry::in_range) whose resources differ; a cell of the range that holds a building or nothing is
//! fine. On with the reach rule (ScoreCtx.ring, ScoreOpts ringRule; Marks.ring), the rule keeps their number from rising:
//! - the start (fix_start, after the harvesters' moves): each wrong tile trades places with a tile of the harvester's
//!   resource elsewhere (best: one standing in a harvester's range of the wrong tile's resource, so both are harvested), or
//!   with a one-cell building or an empty cell when no tile fits; a trade is taken only when it lowers the number and keeps
//!   the edge rule, the enclosed rule, the reach rule, the wedge lock and a legal launch (fix_ring);
//! - every trial move of the search, the tidy pass and the planned-building step that would raise it is undone
//!   (search.rs, ring_delta);
//! - THE COUNT BEFORE THE SCORE (ringzero; 9 Dec 12:5x: a hard 0 even when it costs score): a trial move that
//!   lowers it is kept whatever its score (AnnealResult.ring_forced counts the ones the score alone would have undone); a
//!   search's best is the state with the fewest, then the highest score; the tidy, the keep of the current layout and the
//!   final pick between the searches (keep::PickRow ring) rank it before the value, under build first and unlock first;
//!   the site swap never raises it;
//! - the result says the pick's number and each pair (layout::search "ringRule"); a pick that still has some says why
//!   ("left"): no trade, harvester move or search move found that lowers it within every other rule.
//!
//! THE RING RULE'S SPACING (ringspace; 9 Dec): two harvesters of the same type (two Stone Mines, two Farms, two
//! Lumberyards, two of one house) share no ring cell. His 20-minute layout of 9 Dec 02:48 had two Stone Mines a cell
//! apart: both mine the same slabs, so the idle harvest covers fewer slabs than two mines could. A harvester's RING is the
//! town's cells in its range (a one-cell tile there would be in range, geometry::in_range) that are not its own cells; two
//! rings that only touch are fine. A SHARED CELL is a cell of the town in the rings of two harvesters of one type (counted
//! once per pair). With the ring rule (ScoreCtx.ring_space, ScoreOpts ringSpace; Marks.space) the rule keeps their number
//! from rising, apart from the wrong tiles' count (neither may rise):
//! - the start (fix_start, after the reach rule's harvesters and before the ring rule's trades): a harvester whose ring
//!   shares cells moves to the spot (the reach rule's spot search) that shares the fewest, then has the most of its resource
//!   in range less the wrong tiles, then is nearest; taken only when the shared cells fall, the wrong tiles do not rise
//!   (after the trades it makes possible) and every rule of the reach fix holds;
//! - every trial move of the search, the tidy pass and the planned-building step that would raise it is undone
//!   (search.rs, shared_delta); the ring rule's own harvester moves never raise it;
//! - when the town has no room, what is left is the fewest the start found, and the result reports each pair
//!   (layout::search "ringRule" `shared`, `sharedPairs`).

use crate::decode::TILE;
use crate::gamedata::{GameData, HarvKind};
use crate::geometry::{cells_of, centre, in_range, is_valid, range_world, tkey, tx, ty, Bld, Tiles, CELL_HALF};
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
/// THE RING RULE (module doc) is on with the reach rule unless ScoreOpts ringRule says false (measurements).
pub const RING: bool = true;
/// fix_ring: the best trades (by violations removed, then tiles harvested) given the full check, per round.
pub const RING_TRIES: usize = 60;
/// fix_start's ring step: the harvester spots a harvester tries with the trades after them (look-ahead), when no spot
/// lowers the ring violations by itself.
pub const RING_AHEAD: usize = 40;
/// THE RING RULE'S SPACING (module doc) is on with the ring rule unless ScoreOpts ringSpace says false (measurements).
pub const SPACE: bool = true;

/// What the rule watches on a layout (by index of l).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Marks {
    /// +r for a ruled harvester of resource r, -r for a built resource tile of r, 0 otherwise.
    pub res: Vec<i32>,
    /// per ruled harvester: the least seeds::wall_dist each of its cells must have (0: none; edge depth + 2 for a
    /// workstation of a resource the edge rule keeps off the wall rows).
    pub clear: Vec<i64>,
    /// THE RING RULE is on (ScoreCtx.ring): no tile of another watched resource in a ruled harvester's range.
    pub ring: bool,
    /// THE RING RULE'S SPACING is on (ScoreCtx.ring && ScoreCtx.ring_space): no ring cell shared by two harvesters of one
    /// type.
    pub space: bool,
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
    Marks { res, clear, ring: ctx.ring, space: ctx.ring && ctx.ring_space }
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

// ---------------------------------------------------------------- the ring rule

/// The ruled harvesters of l (indices; mk.res > 0).
fn harvs(mk: &Marks) -> Vec<usize> {
    (0..mk.res.len()).filter(|&h| mk.res[h] > 0).collect()
}

/// How many of the ruled harvesters `hs` of another resource than `tr` have the tile b (of resource tr) in range: its ring
/// violations where it stands. `skip`: harvesters not counted (they are counted elsewhere).
#[inline]
fn wrongs_at(gd: &GameData, l: &[Bld], mk: &Marks, hs: &[usize], b: &Bld, tr: i32, skip: &[usize]) -> usize {
    hs.iter()
        .filter(|&&h| {
            let r = mk.res[h];
            r != tr && !skip.contains(&h) && near(centre(gd, &l[h]), range_world(gd, &l[h]), b) && in_range(gd, &l[h], b)
        })
        .count()
}

/// Whether one of the ruled harvesters `hs` of resource tr has the tile b in range (it is harvested where it stands).
#[inline]
fn harvested_at(gd: &GameData, l: &[Bld], mk: &Marks, hs: &[usize], b: &Bld, tr: i32) -> bool {
    hs.iter().any(|&h| mk.res[h] == tr && near(centre(gd, &l[h]), range_world(gd, &l[h]), b) && in_range(gd, &l[h], b))
}

/// The ring violations of l: (harvester, wrong tile) pairs (none when the ring rule is off).
pub fn ring_list(gd: &GameData, l: &[Bld], mk: &Marks) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    if !mk.ring || mk.res.len() != l.len() {
        return out;
    }
    for h in 0..l.len() {
        let r = mk.res[h];
        if r <= 0 {
            continue;
        }
        let (c, rr) = (centre(gd, &l[h]), range_world(gd, &l[h]));
        for t in 0..l.len() {
            let m = mk.res[t];
            if m < 0 && -m != r && near(c, rr, &l[t]) && in_range(gd, &l[h], &l[t]) {
                out.push((h, t));
            }
        }
    }
    out
}

/// How many ring violations l has (what the ring rule keeps from rising).
pub fn ring_count(gd: &GameData, l: &[Bld], mk: &Marks) -> usize {
    ring_list(gd, l, mk).len()
}

/// The change in the number of ring violations when the buildings `moved` went from `old` (x, y, rot each) to where they
/// stand on l: only the pairs with a moved building in them can change, so only those are counted, before and after.
pub fn ring_delta(gd: &GameData, l: &[Bld], mk: &Marks, moved: &[usize], old: &[(i64, i64, i64)]) -> i64 {
    if !mk.ring || mk.res.len() != l.len() || !moved.iter().any(|&k| mk.res[k] != 0) {
        return 0;
    }
    let olds: Vec<Bld> = moved
        .iter()
        .zip(old)
        .map(|(&k, &(x, y, r))| {
            let mut b = l[k].clone();
            (b.x, b.y, b.rot) = (x, y, r);
            b
        })
        .collect();
    let hs = harvs(mk);
    let after = ring_pairs(gd, l, mk, &hs, moved, &|i| &l[i]);
    let before = ring_pairs(gd, l, mk, &hs, moved, &|i| moved.iter().position(|&k| k == i).map(|j| &olds[j]).unwrap_or(&l[i]));
    after - before
}

/// ring_delta's count: the pairs with a moved harvester (all its tiles, moved or not), then those of a moved tile with a
/// harvester that stayed, each building where `at` puts it.
fn ring_pairs<'a>(gd: &GameData, l: &'a [Bld], mk: &Marks, hs: &[usize], moved: &[usize], at: &dyn Fn(usize) -> &'a Bld) -> i64 {
    let mut n = 0i64;
    for &h in moved {
        let r = mk.res[h];
        if r <= 0 {
            continue;
        }
        let hb = at(h);
        let (c, rr) = (centre(gd, hb), range_world(gd, hb));
        for t in 0..l.len() {
            let m = mk.res[t];
            if m < 0 && -m != r {
                let tb = at(t);
                if near(c, rr, tb) && in_range(gd, hb, tb) {
                    n += 1;
                }
            }
        }
    }
    for &t in moved {
        let m = mk.res[t];
        if m < 0 {
            n += wrongs_at(gd, l, mk, hs, at(t), -m, moved) as i64;
        }
    }
    n
}

/// The pick's ring violations for the result: their number and each pair (harvester and tile: id, name, x, y).
pub fn ring_report(gd: &GameData, l: &[Bld], mk: &Marks) -> serde_json::Value {
    let mk_on = Marks { ring: true, ..mk.clone() };
    let pairs = ring_list(gd, l, &mk_on);
    let rows: Vec<serde_json::Value> = pairs
        .iter()
        .map(|&(h, t)| {
            json!({"harvester": {"id": l[h].id, "name": gd.name_of(&l[h].ty), "res": res_name(mk.res[h]), "x": l[h].x, "y": l[h].y},
                   "tile": {"id": l[t].id, "name": gd.name_of(&l[t].ty), "res": res_name(-mk.res[t]), "x": l[t].x, "y": l[t].y}})
        })
        .collect();
    json!({"on": mk.ring, "violations": pairs.len(), "pairs": rows})
}

/// Why a pick keeps ring violations (THE RING RULE FIRST ranks the count before the score, so nothing found lowered it):
/// each pair and how far its tile stands from a wall (the caller adds what refused the trades and the search's moves).
pub fn ring_left_why(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks, depth: i64) -> String {
    let mk_on = Marks { ring: true, ..mk.clone() };
    let pairs = ring_list(gd, l, &mk_on);
    let parts: Vec<String> = pairs
        .iter()
        .map(|&(h, t)| {
            format!("{} #{} ({},{}) holds {} #{} ({},{}), {} cells from a wall", gd.name_of(&l[h].ty), l[h].id, l[h].x, l[h].y,
                    gd.name_of(&l[t].ty), l[t].id, l[t].x, l[t].y, crate::seeds::wall_dist(tiles, l[t].x, l[t].y, depth + 3))
        })
        .collect();
    format!("{} left, no trade, harvester move or search move lowers it within the other rules: {}", pairs.len(), parts.join("; "))
}

// ---------------------------------------------------------------- the ring rule's spacing

/// The cells of h's ring as a box (x0, x1, y0, y1, inclusive): every cell a one-cell tile in which would be in h's range
/// (geometry::in_range_r's cell test), its own cells included (shared_cells leaves them out).
fn ring_box(gd: &GameData, b: &Bld) -> (i64, i64, i64, i64) {
    let (sx, sy) = centre(gd, b);
    let rr = range_world(gd, b);
    let inside = |s: f64, v: i64| s + rr >= v as f64 * TILE - CELL_HALF && v as f64 * TILE + CELL_HALF >= s - rr;
    // (a few steps from the estimate settle the float edge exactly as the cell test has it; none inside: an empty box)
    let lo = |s: f64| {
        let v0 = ((s - rr - CELL_HALF) / TILE).floor() as i64 - 1;
        (v0..v0 + 4).find(|&v| inside(s, v)).unwrap_or(v0 + 4)
    };
    let hi = |s: f64| {
        let v0 = ((s + rr + CELL_HALF) / TILE).ceil() as i64 + 1;
        (v0 - 3..=v0).rev().find(|&v| inside(s, v)).unwrap_or(v0 - 4)
    };
    (lo(sx), hi(sx), lo(sy), hi(sy))
}

/// The ring cells two buildings of one type share: the town's cells in both boxes that are neither one's own.
pub fn shared_cells(gd: &GameData, a: &Bld, b: &Bld, tiles: &Tiles) -> Vec<(i64, i64)> {
    let (a0, a1, a2, a3) = ring_box(gd, a);
    let (b0, b1, b2, b3) = ring_box(gd, b);
    let (x0, x1, y0, y1) = (a0.max(b0), a1.min(b1), a2.max(b2), a3.min(b3));
    if x0 > x1 || y0 > y1 {
        return vec![];
    }
    let own: Vec<(i64, i64)> = cells_of(gd, a).into_iter().chain(cells_of(gd, b)).collect();
    let mut out = Vec::new();
    for x in x0..=x1 {
        for y in y0..=y1 {
            if tiles.contains(&tkey(x, y)) && !own.contains(&(x, y)) {
                out.push((x, y));
            }
        }
    }
    out
}

/// How many ring cells two buildings share (shared_cells' count, without the list).
fn shared_n(gd: &GameData, a: &Bld, b: &Bld, tiles: &Tiles) -> usize {
    let (a0, a1, a2, a3) = ring_box(gd, a);
    let (b0, b1, b2, b3) = ring_box(gd, b);
    let (x0, x1, y0, y1) = (a0.max(b0), a1.min(b1), a2.max(b2), a3.min(b3));
    if x0 > x1 || y0 > y1 {
        return 0;
    }
    let (ca, cb) = (cells_of(gd, a), cells_of(gd, b));
    let mut n = 0;
    for x in x0..=x1 {
        for y in y0..=y1 {
            if tiles.contains(&tkey(x, y)) && !ca.contains(&(x, y)) && !cb.contains(&(x, y)) {
                n += 1;
            }
        }
    }
    n
}

/// Whether h and g are spaced by the rule: two ruled harvesters of one building type.
#[inline]
fn same_kind(l: &[Bld], mk: &Marks, h: usize, g: usize) -> bool {
    h != g && mk.res[h] > 0 && mk.res[g] > 0 && l[h].ty == l[g].ty
}

/// The pairs of harvesters of one type whose rings share cells: (h, g, shared cells), h < g (none when the spacing is off).
pub fn shared_list(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks) -> Vec<(usize, usize, usize)> {
    let mut out = Vec::new();
    if !mk.space || mk.res.len() != l.len() {
        return out;
    }
    let hs = harvs(mk);
    for (i, &h) in hs.iter().enumerate() {
        for &g in &hs[i + 1..] {
            if same_kind(l, mk, h, g) {
                let n = shared_n(gd, &l[h], &l[g], tiles);
                if n > 0 {
                    out.push((h, g, n));
                }
            }
        }
    }
    out
}

/// How many ring cells harvesters of one type share, summed over the pairs (what the spacing keeps from rising).
pub fn shared_count(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks) -> usize {
    shared_list(gd, l, tiles, mk).iter().map(|p| p.2).sum()
}

/// The ring cells h shares with the other harvesters of its type on l.
fn shared_of(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks, h: usize, hb: &Bld) -> usize {
    harvs(mk).into_iter().filter(|&g| same_kind(l, mk, h, g)).map(|g| shared_n(gd, hb, &l[g], tiles)).sum()
}

/// The change in shared_count when the buildings `moved` went from `old` (x, y, rot each) to where they stand on l: only
/// the pairs with a moved harvester can change.
pub fn shared_delta(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks, moved: &[usize], old: &[(i64, i64, i64)]) -> i64 {
    if !mk.space || mk.res.len() != l.len() || !moved.iter().any(|&k| mk.res[k] > 0) {
        return 0;
    }
    let was = |i: usize| -> Bld {
        let mut b = l[i].clone();
        if let Some(j) = moved.iter().position(|&k| k == i) {
            (b.x, b.y, b.rot) = old[j];
        }
        b
    };
    let hs = harvs(mk);
    let mut d = 0i64;
    for (j, &h) in moved.iter().enumerate() {
        if mk.res[h] <= 0 || moved[..j].contains(&h) {
            continue;
        }
        let hw = was(h);
        for &g in &hs {
            // a pair of two moved harvesters once (at the first of them in `moved`)
            if !same_kind(l, mk, h, g) || moved[..j].contains(&g) {
                continue;
            }
            d += shared_n(gd, &l[h], &l[g], tiles) as i64 - shared_n(gd, &hw, &was(g), tiles) as i64;
        }
    }
    d
}

/// The pick's shared ring cells for the result: their number and each pair (both harvesters: id, name, x, y; the cells).
pub fn shared_report(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks) -> (usize, serde_json::Value) {
    let mk_on = Marks { space: true, ..mk.clone() };
    let pairs = shared_list(gd, l, tiles, &mk_on);
    let rows: Vec<serde_json::Value> = pairs
        .iter()
        .map(|&(h, g, n)| {
            json!({"a": {"id": l[h].id, "name": gd.name_of(&l[h].ty), "x": l[h].x, "y": l[h].y},
                   "b": {"id": l[g].id, "name": gd.name_of(&l[g].ty), "x": l[g].x, "y": l[g].y},
                   "cells": n, "at": shared_cells(gd, &l[h], &l[g], tiles)})
        })
        .collect();
    (pairs.iter().map(|p| p.2).sum(), json!(rows))
}

/// One line: "12 ring cells shared by harvesters of one type: Stone Mine #191 (11,12) and #196 (11,10): 8; ...".
pub fn shared_text(gd: &GameData, l: &[Bld], tiles: &Tiles, mk: &Marks) -> String {
    let mk_on = Marks { space: true, ..mk.clone() };
    let pairs = shared_list(gd, l, tiles, &mk_on);
    let n: usize = pairs.iter().map(|p| p.2).sum();
    let parts: Vec<String> = pairs.iter().map(|&(h, g, c)| format!("{} #{} ({},{}) and #{} ({},{}): {c}", gd.name_of(&l[h].ty), l[h].id, l[h].x, l[h].y, l[g].id, l[g].x, l[g].y)).collect();
    format!("{n} ring cells shared by harvesters of one type{}{}", if parts.is_empty() { "" } else { ": " }, parts.join("; "))
}

/// What fix_ring did.
#[derive(Clone, Debug, Default)]
pub struct RingFixed {
    pub before: usize,
    pub left: usize,
    /// (wrong tile id, partner id or -1 for an empty cell, violations removed)
    pub trades: Vec<(i64, i64, i64)>,
    /// harvesters moved to a spot whose range holds fewer wrong tiles
    pub moved: usize,
    /// When it stopped with some left: the trades it found that would have lowered the count, refused by [the layout's
    /// validity or the reach rule, the enclosed rule, the wedge lock or a legal launch], and how many it found at all.
    pub refused: [usize; 3],
    pub found: usize,
}

/// THE RING RULE'S START: while a ring holds a tile of another resource, the trade that removes the most violations (then
/// harvests the most tiles, then is shortest) among: the wrong tile and another watched tile of the same shape changing
/// places (a tree in a Stone Mine's ring with a slab in a Lumberyard's: both then harvested), a one-cell wrong tile and a
/// one-cell building that is no harvester changing places, a one-cell wrong tile moving to an empty cell. A trade is taken
/// only when the layout stays valid, the violations fall, no more harvesters are bad (the reach rule), no pierced slab or
/// tree goes nearer a wall than the edge rule allows (`pierced`, `depth`), no more resource tiles are closed in (when
/// ctx.enclosed) and `check` (the wedge lock, a legal launch) passes. `keep`: indices that never move.
pub fn fix_ring(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, mk: &Marks, pierced: &[bool], depth: i64, keep: &[usize], check: &mut dyn FnMut(&[Bld]) -> bool) -> RingFixed {
    let gd = &*ctx.gd;
    let mut out = RingFixed { before: ring_count(gd, l, mk), ..Default::default() };
    out.left = out.before;
    if out.before == 0 {
        return out;
    }
    let depth = depth.max(1);
    let bad0 = count(gd, l, tiles, mk);
    let enc0 = if ctx.enclosed { crate::enclosed::count(gd, l, tiles) } else { 0 };
    let pr = |o: usize| pierced.get(o).copied().unwrap_or(false);
    // the edge rule: a pierced tile from (x0, y0) to (x, y) may not newly stand within the depth, nor newly on the wall
    let edge_ok = |o: usize, x0: i64, y0: i64, x: i64, y: i64| -> bool {
        if !pr(o) {
            return true;
        }
        let (da, db) = (crate::seeds::wall_dist(tiles, x, y, depth), crate::seeds::wall_dist(tiles, x0, y0, depth));
        !((da <= depth && db > depth) || (da == 1 && db > 1))
    };
    let shape = |b: &Bld| -> Vec<(i64, i64)> {
        let mut c: Vec<(i64, i64)> = cells_of(gd, b).iter().map(|&(x, y)| (x - b.x, y - b.y)).collect();
        c.sort_unstable();
        c
    };
    let free_ok = |l: &[Bld], o: usize| !keep.contains(&o) && !l[o].planned;
    let mut tl: Vec<i64> = tiles.iter().copied().collect();
    tl.sort_unstable();
    let dbg = std::env::var("BXP_REACH_DEBUG").is_ok();
    let hs = harvs(mk);
    let mut rounds = 0usize;
    while out.left > 0 && rounds < 4 * out.before + 8 && !ctx.setup_late() {
        rounds += 1;
        let pairs = ring_list(gd, l, mk);
        let mut wrong: Vec<usize> = pairs.iter().map(|&(_, t)| t).filter(|&t| free_ok(l, t)).collect();
        wrong.sort_unstable();
        wrong.dedup();
        if wrong.is_empty() {
            break;
        }
        let mut occ: rustc_hash::FxHashSet<i64> = Default::default();
        for b in l.iter() {
            for (x, y) in cells_of(gd, b) {
                occ.insert(tkey(x, y));
            }
        }
        let empty: Vec<(i64, i64)> = tl.iter().copied().filter(|k| !occ.contains(k)).map(|k| (tx(k), ty(k))).collect();
        // (violations removed, tiles harvested gained, distance, wrong tile, partner (usize::MAX: an empty cell), the cell)
        let mut cands: Vec<(i64, i64, i64, usize, usize, (i64, i64, i64))> = Vec::new();
        for &t in &wrong {
            let tr = -mk.res[t];
            let tb = l[t].clone();
            let st = shape(&tb);
            let one = st.len() == 1;
            let (w_t, h_t) = (wrongs_at(gd, l, mk, &hs, &tb, tr, &[]) as i64, harvested_at(gd, l, mk, &hs, &tb, tr) as i64);
            let at = |x: i64, y: i64, r: i64| {
                let mut b = tb.clone();
                (b.x, b.y, b.rot) = (x, y, r);
                b
            };
            for p in 0..l.len() {
                if p == t || !free_ok(l, p) || mk.res[p] > 0 {
                    continue;
                }
                let pb = &l[p];
                let sp = shape(pb);
                let watched = mk.res[p] < 0;
                // another resource tile of the same shape, or (a one-cell wrong tile) any one-cell building that is no harvester
                if !(sp == st && (watched || gd.roles(&pb.ty).has_resource)) && !(one && sp.len() == 1) {
                    continue;
                }
                if !edge_ok(t, tb.x, tb.y, pb.x, pb.y) || !edge_ok(p, pb.x, pb.y, tb.x, tb.y) {
                    continue;
                }
                let tb2 = at(pb.x, pb.y, if one { tb.rot } else { pb.rot });
                let mut pb2 = pb.clone();
                (pb2.x, pb2.y, pb2.rot) = (tb.x, tb.y, if one { pb.rot } else { tb.rot });
                let (mut w0, mut w1, mut h0, mut h1) = (w_t, wrongs_at(gd, l, mk, &hs, &tb2, tr, &[]) as i64, h_t, harvested_at(gd, l, mk, &hs, &tb2, tr) as i64);
                if watched {
                    let r = -mk.res[p];
                    w0 += wrongs_at(gd, l, mk, &hs, pb, r, &[]) as i64;
                    w1 += wrongs_at(gd, l, mk, &hs, &pb2, r, &[]) as i64;
                    h0 += harvested_at(gd, l, mk, &hs, pb, r) as i64;
                    h1 += harvested_at(gd, l, mk, &hs, &pb2, r) as i64;
                }
                if w1 < w0 {
                    cands.push((w0 - w1, h1 - h0, (pb.x - tb.x).abs() + (pb.y - tb.y).abs(), t, p, (pb.x, pb.y, 0)));
                }
            }
            // a free spot: every cell of it owned and empty (or its own), in any of its rotations
            let own: Vec<i64> = cells_of(gd, &tb).iter().map(|&(x, y)| tkey(x, y)).collect();
            let rots: Vec<i64> = if one { vec![tb.rot] } else {
                let mut v = vec![tb.rot];
                v.extend(gd.def(&tb.ty).distinct.iter().copied().filter(|&r| r != tb.rot));
                v
            };
            let anchors: Vec<(i64, i64)> = if one { empty.clone() } else { empty.iter().copied().chain(cells_of(gd, &tb)).collect() };
            for &(x, y) in &anchors {
                for &rot in &rots {
                    if (x, y, rot) == (tb.x, tb.y, tb.rot) || !edge_ok(t, tb.x, tb.y, x, y) {
                        continue;
                    }
                    let tb2 = at(x, y, rot);
                    if !one && !cells_of(gd, &tb2).iter().all(|&(cx, cy)| {
                        let k = tkey(cx, cy);
                        tiles.contains(&k) && (!occ.contains(&k) || own.contains(&k))
                    }) {
                        continue;
                    }
                    let w1 = wrongs_at(gd, l, mk, &hs, &tb2, tr, &[]) as i64;
                    if w1 < w_t {
                        let h1 = harvested_at(gd, l, mk, &hs, &tb2, tr) as i64;
                        cands.push((w_t - w1, h1 - h_t, (x - tb.x).abs() + (y - tb.y).abs(), t, usize::MAX, (x, y, rot)));
                    }
                }
            }
        }
        cands.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.cmp(&a.1)).then(a.2.cmp(&b.2)).then((a.3, a.4, a.5).cmp(&(b.3, b.4, b.5))));
        let ncand = cands.len();
        if dbg {
            eprintln!("ring fix round {rounds}: {} violations, {} wrong tiles, {} empty cells, {} candidate trades", out.left, wrong.len(), empty.len(), cands.len());
        }
        let mut why = [0usize; 4];
        let mut done = false;
        for (gain, _, _, t, p, cell) in cands.into_iter().take(RING_TRIES) {
            let mut l2 = l.clone();
            let one = shape(&l[t]).len() == 1;
            if p == usize::MAX {
                (l2[t].x, l2[t].y, l2[t].rot) = cell;
            } else {
                (l2[t].x, l2[t].y) = (l[p].x, l[p].y);
                (l2[p].x, l2[p].y) = (l[t].x, l[t].y);
                if !one {
                    (l2[t].rot, l2[p].rot) = (l[p].rot, l[t].rot);
                }
            }
            let n2 = ring_count(gd, &l2, mk);
            if n2 >= out.left || !is_valid(gd, &l2, tiles) || count(gd, &l2, tiles, mk) > bad0 {
                why[0] += 1;
                continue;
            }
            if ctx.enclosed && crate::enclosed::count(gd, &l2, tiles) > enc0 {
                why[1] += 1;
                if dbg {
                    eprintln!("  ring trade {} #{} ({},{}) <-> {} enclosed {} > {enc0}", gd.name_of(&l[t].ty), l[t].id, l[t].x, l[t].y,
                              if p == usize::MAX { format!("empty ({},{})", cell.0, cell.1) } else { format!("{} #{} ({},{})", gd.name_of(&l[p].ty), l[p].id, l[p].x, l[p].y) },
                              crate::enclosed::count(gd, &l2, tiles));
                }
                continue;
            }
            if !check(&l2) {
                why[2] += 1;
                continue;
            }
            if dbg {
                eprintln!("ring fix: {} #{} -> {} ({gain} removed): {} -> {n2}", gd.name_of(&l[t].ty), l[t].id,
                          if p == usize::MAX { format!("empty ({},{})", cell.0, cell.1) } else { format!("{} #{}", gd.name_of(&l[p].ty), l[p].id) }, out.left);
            }
            out.trades.push((l[t].id, if p == usize::MAX { -1 } else { l[p].id }, (out.left - n2) as i64));
            out.left = n2;
            *l = l2;
            done = true;
            break;
        }
        if !done {
            if dbg {
                eprintln!("ring fix stops: no trade passes (count/valid/reach {}, enclosed {}, check {})", why[0], why[1], why[2]);
            }
            out.refused = [why[0], why[1], why[2]];
            out.found = ncand;
            break;
        }
    }
    out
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
    /// THE RING RULE'S START (fix_ring), after the harvesters' moves.
    pub ring: RingFixed,
    /// THE SPACING'S START: shared ring cells before and left, the harvesters moved (as `moved`).
    pub space: SpaceFixed,
}

/// What the spacing's start did.
#[derive(Clone, Debug, Default)]
pub struct SpaceFixed {
    pub before: usize,
    pub left: usize,
    pub moved: Vec<(i64, [i64; 3], [i64; 3], usize, usize)>,
}

impl Fixed {
    pub fn text(&self) -> String {
        let mut t = format!("harvesters next to their resource: {} bad at the start (nothing in range, or on the wall rows), {} moved, {} left", self.before, self.moved.len(), self.left);
        if self.ring.before > 0 {
            t += &format!("; ring rule: {} tiles of another resource in a harvester's range at the start, {} trades, {} harvesters moved, {} left", self.ring.before, self.ring.trades.len(), self.ring.moved, self.ring.left);
        }
        if self.space.before > 0 {
            t += &format!("; spacing: {} ring cells shared by harvesters of one type at the start, {} harvesters moved, {} left", self.space.before, self.space.moved.len(), self.space.left);
        }
        t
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
/// Then THE RING RULE'S START (fix_ring) when mk.ring: Fixed.ring.
pub fn fix_start(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, mk: &Marks, pierced: &[bool], depth: i64, keep: &[usize], check: &mut dyn FnMut(&[Bld]) -> bool) -> Fixed {
    let mut out = fix_harvesters(ctx, l, tiles, mk, pierced, depth, keep, check, Mode::Bad);
    if mk.space {
        // THE SPACING: harvesters of one type whose rings share cells move apart (before the ring rule's trades, which then
        // clear the wrong tiles their new rings hold)
        out.space.before = shared_count(&ctx.gd, l, tiles, mk);
        for _ in 0..3 {
            if shared_count(&ctx.gd, l, tiles, mk) == 0 {
                break;
            }
            let mv = fix_harvesters(ctx, l, tiles, mk, pierced, depth, keep, check, Mode::Space);
            if mv.moved.is_empty() {
                break;
            }
            out.space.moved.extend(mv.moved);
        }
        out.space.left = shared_count(&ctx.gd, l, tiles, mk);
    }
    if mk.ring {
        // the tiles' trades; while some are left, the harvesters whose range still holds a wrong tile move (the same spot
        // search, ranked by the wrong tiles in range), and the trades again
        out.ring = fix_ring(ctx, l, tiles, mk, pierced, depth, keep, check);
        for _ in 0..3 {
            if out.ring.left == 0 {
                break;
            }
            let mv = fix_harvesters(ctx, l, tiles, mk, pierced, depth, keep, check, Mode::Ring);
            if mv.moved.is_empty() {
                break;
            }
            out.ring.moved += mv.moved.len();
            let again = fix_ring(ctx, l, tiles, mk, pierced, depth, keep, check);
            out.ring.trades.extend(again.trades);
            out.ring.left = ring_count(&ctx.gd, l, mk);
        }
    }
    if mk.space {
        out.space.left = shared_count(&ctx.gd, l, tiles, mk);
    }
    out
}

/// fix_harvesters' kind of move.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Mode {
    /// the bad harvesters (stranded, on the wall rows) to a spot with their resource in range
    Bad,
    /// THE RING RULE: harvesters whose range holds a wrong tile, to a spot with fewer
    Ring,
    /// THE SPACING: harvesters whose ring shares cells with one of their type, to a spot that shares fewer
    Space,
}

/// The harvesters' spot search: `ring` false, the bad ones (fix_start); true, those whose range holds a tile of another
/// resource (fix_start's ring step: a spot is ranked by the wrong tiles it has in range, then its own, then the distance,
/// and taken only when the ring violations fall and no more harvesters are bad).
#[allow(clippy::too_many_arguments)]
fn fix_harvesters(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, mk: &Marks, pierced: &[bool], depth: i64, keep: &[usize], check: &mut dyn FnMut(&[Bld]) -> bool, mode: Mode) -> Fixed {
    let gd = &*ctx.gd;
    let ring = mode == Mode::Ring;
    let space = mode == Mode::Space;
    let mut out = Fixed::default();
    let hs_all = harvs(mk);
    let wrong_of = |l: &[Bld], h: usize| -> usize {
        let (r, rr, c) = (mk.res[h], range_world(gd, &l[h]), centre(gd, &l[h]));
        (0..l.len()).filter(|&t| mk.res[t] < 0 && -mk.res[t] != r && near(c, rr, &l[t]) && in_range(gd, &l[h], &l[t])).count()
    };
    let mut st: Vec<usize> = match mode {
        Mode::Ring => hs_all.iter().copied().filter(|&h| wrong_of(l, h) > 0).collect(),
        Mode::Space => hs_all.iter().copied().filter(|&h| shared_of(gd, l, tiles, mk, h, &l[h]) > 0).collect(),
        Mode::Bad => bad_list(gd, l, tiles, mk),
    };
    out.before = st.len();
    if st.is_empty() {
        return out;
    }
    if ring {
        st.sort_by_key(|&h| (std::cmp::Reverse(wrong_of(l, h)), l[h].id));
    } else if space {
        st.sort_by_key(|&h| (std::cmp::Reverse(shared_of(gd, l, tiles, mk, h, &l[h])), l[h].id));
    } else {
        st.sort_by_key(|&h| l[h].id);
    }
    let depth = depth.max(1);
    let enc0 = if ctx.enclosed { crate::enclosed::count(gd, l, tiles) } else { 0 };
    let mut tl: Vec<i64> = tiles.iter().copied().collect();
    tl.sort_unstable();
    let dbg = std::env::var("BXP_REACH_DEBUG").is_ok();
    for h in st {
        if ctx.setup_late() {
            break; // a timed search's setup limit: the moves made stand (each passed every rule)
        }
        let done = match mode {
            Mode::Ring => wrong_of(l, h) == 0,
            Mode::Space => shared_of(gd, l, tiles, mk, h, &l[h]) == 0,
            Mode::Bad => !bad(gd, l, tiles, mk, h),
        };
        if keep.contains(&h) || l[h].planned || done {
            continue;
        }
        let n_now = count(gd, l, tiles, mk);
        let ring_now = if ring || space { ring_count(gd, l, mk) } else { 0 };
        let space_now = if mk.space { shared_count(gd, l, tiles, mk) } else { 0 };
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
        let mut cands: Vec<(usize, usize, i64, [i64; 3], Vec<(usize, [i64; 3])>, usize)> = Vec::new();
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
                let (mut n, mut w) = (0usize, 0usize);
                for t in 0..l.len() {
                    if mk.res[t] >= 0 || (mk.res[t] != -r && !ring && !space) {
                        continue;
                    }
                    let mut b = l[t].clone();
                    if let Some(&[x, y, _]) = moved_to.get(&t) {
                        b.x = x;
                        b.y = y;
                    }
                    if near(qc, rr, &b) && in_range(gd, &q, &b) {
                        if mk.res[t] == -r {
                            n += 1;
                        } else {
                            w += 1;
                        }
                    }
                }
                if n == 0 {
                    why[2] += 1;
                    continue;
                }
                let d = (q.x - ox).abs() + (q.y - oy).abs();
                // (the spacing: the ring cells the spot shares with the others of its type; ring moves rank by it too)
                let sh = if mk.space && (space || ring) { shared_of(gd, l, tiles, mk, h, &q) } else { 0 };
                cands.push((n, w, d, [q.x, q.y, q.rot], asg, sh));
            }
        }
        if ring {
            cands.sort_by(|a, b| a.1.cmp(&b.1).then(a.5.cmp(&b.5)).then(b.0.cmp(&a.0)).then(a.2.cmp(&b.2)).then(a.3.cmp(&b.3)));
        } else if space {
            // the fewest shared cells, then its own tiles less the wrong ones (the trades clear those), then nearest
            let net = |c: &(usize, usize, i64, [i64; 3], Vec<(usize, [i64; 3])>, usize)| c.0 as i64 - c.1 as i64;
            cands.sort_by(|a, b| a.5.cmp(&b.5).then(net(b).cmp(&net(a))).then(a.2.cmp(&b.2)).then(a.3.cmp(&b.3)));
        } else {
            cands.sort_by(|a, b| b.0.cmp(&a.0).then(a.2.cmp(&b.2)).then(a.3.cmp(&b.3)));
        }
        if dbg {
            eprintln!("reach fix: {} #{} at ({},{}) rot {}: {} candidate spots (not: cells {}, edge trade {}, nothing in range {}; {} relays)", gd.name_of(&l[h].ty), l[h].id, ox, oy, l[h].rot, cands.len(), why[0], why[1], why[2], relays.len());
        }
        let mut ahead = 0usize;
        for (n, _, _, p, asg, _) in cands.into_iter().take(FIX_TRIES) {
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
            if !is_valid(gd, &l2, tiles) || bad(gd, &l2, tiles, mk, h) {
                continue;
            }
            // (ring: a spot that does not lower the count at once may still, with the trades it makes possible: LOOK-AHEAD,
            // the tiles' trades on it, at most RING_AHEAD spots a harvester)
            let r2 = if ring || space { ring_count(gd, &l2, mk) } else { 0 };
            // (the spacing: never more shared cells after a ring move; fewer after a spacing move)
            if mk.space && (ring || space) {
                let s2 = shared_count(gd, &l2, tiles, mk);
                if s2 > space_now || (space && s2 >= space_now) {
                    continue;
                }
            }
            let refuse = match mode {
                Mode::Ring => count(gd, &l2, tiles, mk) > n_now || (r2 >= ring_now && ahead >= RING_AHEAD),
                Mode::Space => count(gd, &l2, tiles, mk) > n_now || (r2 > ring_now && ahead >= RING_AHEAD),
                Mode::Bad => count(gd, &l2, tiles, mk) >= n_now,
            };
            if refuse {
                continue;
            }
            if ctx.enclosed && crate::enclosed::count(gd, &l2, tiles) > enc0 {
                continue;
            }
            if !check(&l2) {
                continue;
            }
            if (ring && r2 >= ring_now) || (space && r2 > ring_now) {
                ahead += 1;
                let f = fix_ring(ctx, &mut l2, tiles, mk, pierced, depth, keep, &mut *check);
                if if ring { f.left >= ring_now } else { f.left > ring_now } {
                    continue;
                }
                if dbg {
                    eprintln!("  look-ahead: {} #{} to {p:?}, then {} trades: ring {ring_now} -> {}", gd.name_of(&l[h].ty), l[h].id, f.trades.len(), f.left);
                }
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

    /// His 20-minute layout of 9 Dec 02:48 on its save (data/fixtures/ringspace: two Stone Mines whose rings share cells),
    /// at Fast harvest's 1/25 s.
    fn his_0248() -> Option<(ScoreCtx, Vec<Bld>, Tiles)> {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (save, plan, gdp) = (root.join("data/fixtures/ringspace/save-9dec-0248.json"), root.join("data/fixtures/ringspace/plan-9dec-0248.json"), root.join("web/app/src/data/gamedata.json"));
        let gd = Arc::new(crate::gamedata::GameData::from_json_str(&std::fs::read_to_string(gdp).ok()?).ok()?);
        let town = Arc::new(crate::town::Town::from_value(serde_json::from_str(&std::fs::read_to_string(save).ok()?).ok()?).ok()?);
        let p: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(plan).ok()?).ok()?;
        let lay: crate::town::Layout = p["final"].as_array()?.iter().map(|f| (f["id"].as_i64().unwrap(), (f["pos"][0].as_i64().unwrap(), f["pos"][1].as_i64().unwrap(), f["pos"][2].as_i64().unwrap()))).collect();
        let so = ScoreOpts { aim: Some(crate::harvest::AimMode::Scripted), frame_dt: Some(0.03999999910593033), ..Default::default() };
        let ctx = ctx_for(gd, town, &so);
        let b = layout_blds(&ctx, Some(&lay), &so).ok()?;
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

    /// ring_delta (the search's check) equals the full recount's change over many random moves and swaps of one or two
    /// buildings, harvesters and tiles included.
    #[test]
    fn ring_delta_is_the_recount() {
        let Some((ctx, l, _tiles)) = his() else { return };
        let gd = ctx.gd.clone();
        let mk = marks(&ctx, &l, &ctx.launch, true);
        assert!(mk.ring);
        let idx: Vec<usize> = (0..l.len()).filter(|&i| mk.res[i] != 0).collect();
        let mut rng = crate::rng::Rng::new(7);
        let (mut l, mut nonzero) = (l, 0);
        for _ in 0..3000 {
            let a = idx[rng.index(idx.len())];
            let b = rng.index(l.len());
            let before = ring_count(&gd, &l, &mk) as i64;
            let (moved, old) = if a != b && rng.random() < 0.5 {
                let old = vec![(l[a].x, l[a].y, l[a].rot), (l[b].x, l[b].y, l[b].rot)];
                (l[a].x, l[a].y, l[b].x, l[b].y) = (l[b].x, l[b].y, l[a].x, l[a].y);
                (vec![a, b], old)
            } else {
                let old = vec![(l[a].x, l[a].y, l[a].rot)];
                l[a].x += rng.randint(-3, 3);
                l[a].y += rng.randint(-3, 3);
                (vec![a], old)
            };
            let d = ring_delta(&gd, &l, &mk, &moved, &old);
            assert_eq!(d, ring_count(&gd, &l, &mk) as i64 - before, "moved {moved:?}");
            nonzero += (d != 0) as usize;
        }
        assert!(nonzero > 50, "only {nonzero} moves changed the count (the test proves little)");
    }

    /// The ring rule's start on his save (after the edge-safe start and the harvesters' fix): the violations fall (to 0 on
    /// his save with the spacing off), the layout stays valid, and the edge, enclosed and reach rules are no worse. With the
    /// spacing on one is left: the Farm move that cleared it put two Farms' rings together, which the spacing refuses.
    #[test]
    fn fix_ring_clears_his_save() {
        let Some((ctx, l0, tiles)) = his() else { return };
        let gd = ctx.gd.clone();
        let mk0 = marks(&ctx, &l0, &ctx.launch, true);
        {
            let mut l = l0.clone();
            crate::seeds::edge_safe(&ctx, &mut l, &tiles, &ctx.launch, &[]);
            let pierced = crate::seeds::edge_pierced(&ctx, &l, &ctx.launch);
            let s0 = shared_count(&gd, &l, &tiles, &mk0);
            let f = fix_start(&ctx, &mut l, &tiles, &mk0, &pierced, ctx.edge_depth, &[], &mut |_| true);
            eprintln!("spacing on: {}", f.text());
            assert!(f.ring.left <= 1, "the ring fix left {} of {} with the spacing", f.ring.left, f.ring.before);
            assert!(shared_count(&gd, &l, &tiles, &mk0) <= s0, "the start shared more ring cells");
        }
        let mut l = l0;
        let mk = Marks { space: false, ..mk0 };
        crate::seeds::edge_safe(&ctx, &mut l, &tiles, &ctx.launch, &[]);
        let pierced = crate::seeds::edge_pierced(&ctx, &l, &ctx.launch);
        let depth = ctx.edge_depth;
        let edge = |l: &[Bld]| crate::seeds::edge_count_within(&ctx, l, &tiles, &ctx.launch, depth);
        let (e0, enc0) = (edge(&l), crate::enclosed::count(&gd, &l, &tiles));
        let f = fix_start(&ctx, &mut l, &tiles, &mk, &pierced, depth, &[], &mut |_| true);
        eprintln!("{}", f.text());
        assert!(f.ring.before > 0, "his save had no ring violation (the test proves little)");
        assert_eq!(f.ring.left, ring_count(&gd, &l, &mk));
        assert_eq!(f.ring.left, 0, "the ring fix left {} of {}", f.ring.left, f.ring.before);
        assert!(count(&gd, &l, &tiles, &mk) <= f.left, "the ring fix made a harvester bad");
        assert!(is_valid(&gd, &l, &tiles));
        assert!(edge(&l) <= e0, "the start fix put a pierced tile nearer a wall");
        assert!(crate::enclosed::count(&gd, &l, &tiles) <= enc0, "the start fix closed a resource tile in");
    }

    /// shared_delta (the search's check) equals the full recount's change over many random moves and swaps of one or two
    /// buildings, harvesters included; shared_cells agrees with shared_count.
    #[test]
    fn shared_delta_is_the_recount() {
        let Some((ctx, l, tiles)) = his() else { return };
        let gd = ctx.gd.clone();
        let mk = marks(&ctx, &l, &ctx.launch, true);
        assert!(mk.space, "the spacing is off by default");
        let hs: Vec<usize> = (0..l.len()).filter(|&i| mk.res[i] > 0).collect();
        let mut rng = crate::rng::Rng::new(11);
        let (mut l, mut nonzero) = (l, 0);
        for _ in 0..3000 {
            let a = hs[rng.index(hs.len())];
            let b = if rng.random() < 0.5 { hs[rng.index(hs.len())] } else { rng.index(l.len()) };
            let before = shared_count(&gd, &l, &tiles, &mk) as i64;
            let (moved, old) = if a != b && rng.random() < 0.5 {
                let old = vec![(l[a].x, l[a].y, l[a].rot), (l[b].x, l[b].y, l[b].rot)];
                (l[a].x, l[a].y, l[b].x, l[b].y) = (l[b].x, l[b].y, l[a].x, l[a].y);
                (vec![a, b], old)
            } else {
                let old = vec![(l[a].x, l[a].y, l[a].rot)];
                l[a].x += rng.randint(-3, 3);
                l[a].y += rng.randint(-3, 3);
                (vec![a], old)
            };
            let d = shared_delta(&gd, &l, &tiles, &mk, &moved, &old);
            let after = shared_count(&gd, &l, &tiles, &mk) as i64;
            assert_eq!(d, after - before, "moved {moved:?}");
            let listed: usize = shared_list(&gd, &l, &tiles, &mk).iter().map(|&(h, g, _)| shared_cells(&gd, &l[h], &l[g], &tiles).len()).sum();
            assert_eq!(listed as i64, after);
            nonzero += (d != 0) as usize;
        }
        assert!(nonzero > 50, "only {nonzero} moves changed the count (the test proves little)");
    }

    /// A ring box is the cells in range: every cell in it passes geometry::in_range for a one-cell tile there, and the
    /// cells just outside it do not.
    #[test]
    fn ring_box_is_the_range() {
        let Some((ctx, l, _tiles)) = his() else { return };
        let gd = ctx.gd.clone();
        let mk = marks(&ctx, &l, &ctx.launch, true);
        let one = l.iter().find(|b| gd.def(&b.ty).collider == Some(1) && cells_of(&gd, b).len() == 1).cloned();
        let Some(one) = one else { return };
        for h in (0..l.len()).filter(|&i| mk.res[i] > 0) {
            let (x0, x1, y0, y1) = ring_box(&gd, &l[h]);
            assert!(x0 <= x1 && y0 <= y1);
            for x in x0 - 1..=x1 + 1 {
                for y in y0 - 1..=y1 + 1 {
                    let mut t = one.clone();
                    (t.x, t.y) = (x, y);
                    let inside = (x0..=x1).contains(&x) && (y0..=y1).contains(&y);
                    assert_eq!(in_range(&gd, &l[h], &t), inside, "{} at ({},{}) cell ({x},{y})", gd.name_of(&l[h].ty), l[h].x, l[h].y);
                }
            }
        }
    }

    /// The spacing's start on his 9 Dec 02:48 layout (after the edge-safe start, the harvesters' fix and the ring rule's trades): the
    /// shared ring cells fall to 0, the wrong tiles are no more than without the spacing, and the layout stays valid with
    /// the edge, enclosed and reach rules no worse.
    #[test]
    fn fix_start_spaces_his_save() {
        let Some((ctx, l0, tiles)) = his_0248() else { return };
        let gd = ctx.gd.clone();
        let mut l = l0.clone();
        let mk = marks(&ctx, &l, &ctx.launch, true);
        crate::seeds::edge_safe(&ctx, &mut l, &tiles, &ctx.launch, &[]);
        let pierced = crate::seeds::edge_pierced(&ctx, &l, &ctx.launch);
        let depth = ctx.edge_depth;
        let edge = |l: &[Bld]| crate::seeds::edge_count_within(&ctx, l, &tiles, &ctx.launch, depth);
        let (e0, enc0, s0) = (edge(&l), crate::enclosed::count(&gd, &l, &tiles), shared_count(&gd, &l, &tiles, &mk));
        let mut off = l.clone();
        let f_off = fix_start(&ctx, &mut off, &tiles, &Marks { space: false, ..mk.clone() }, &pierced, depth, &[], &mut |_| true);
        let f = fix_start(&ctx, &mut l, &tiles, &mk, &pierced, depth, &[], &mut |_| true);
        eprintln!("{}\n{}", f.text(), shared_text(&gd, &l, &tiles, &mk));
        assert!(s0 > 0, "his save had no shared ring cells (the test proves little)");
        assert_eq!(f.space.before, s0);
        assert_eq!(f.space.left, shared_count(&gd, &l, &tiles, &mk));
        assert_eq!(f.space.left, 0, "the spacing left {} of {}", f.space.left, f.space.before);
        assert!(f.ring.left <= f_off.ring.left.max(1), "the spacing left {} wrong tiles ({} without it)", f.ring.left, f_off.ring.left);
        assert!(count(&gd, &l, &tiles, &mk) <= f.left);
        assert!(is_valid(&gd, &l, &tiles));
        assert!(edge(&l) <= e0, "the start fix put a pierced tile nearer a wall");
        assert!(crate::enclosed::count(&gd, &l, &tiles) <= enc0, "the start fix closed a resource tile in");
    }

}
