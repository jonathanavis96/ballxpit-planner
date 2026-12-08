//! Strategy seeds and the piece-value table (notes/search-goals.md "Strategy seeds"; the Python design reference is
//! branch strategy-seeds: tools/piece_values.py and layout.strategy_start / place_by_table / swap_into / swap_pack /
//! swap_hub / wall_tiles, measured on 3 Dec).
//!
//! crin's lessons 3 and 4: use the strongest pieces on purpose and start the search from distinct strategies, not
//! only from random starts. The 3 Dec 02:30 save has 16 free cells: every free-cell builder failed on it and every
//! seed began from the save, with none of the 3 build sites in the Iron Fortress's range. The builders here need no
//! free space: a piece is swapped with another, or takes a spot and the small buildings on it go to the free cells
//! nearest where they were (the cells it left among them).
//!
//! The piece-value table moves every piece of the town into many spots, scores each with the search's own scorer
//! (make_scorer: FastScore, the run's aim mode) and files the score change under the piece's type and KIND of spot:
//!   Iron Fortress (active)  "hub k/N": k of the N build sites in its range (sites arranged round it, k = 0..N)
//!   harvesters              "res 0" / "res 1-3" / "res 4-7" / "res 8+": tiles of its own resource in range
//!   every other piece       "pocket" (a face on a dead end of the bounce area), "wall" (a face on it), "buried",
//!                           "no bounce"
//! A swap's value includes what the other piece gains or loses: the table is a marginal guide.
//!
//! seed_starts gives each seed of a run its start: Fortress hub, Gold Mine pocket, compact stone, piece table, the
//! save, a random layout (by swaps), in turn; a strategy that does not fit falls back to the save.

use crate::economy::needs_bp;
use crate::gamedata::GameData;
use crate::geometry::{bounces, cells_of, centre, exposed, in_range, is_valid, occupancy, playfield, tkey, tx, ty, Bld, FxIndexSet, Tiles};
use crate::layout::make_scorer;
use crate::rng::Rng;
use crate::score::{model, repair_info, ScoreCtx};
use crate::search::now_ms;
use crate::town::Launch;
use indexmap::IndexMap;
use rustc_hash::{FxHashMap, FxHashSet};
use serde_json::{json, Value};

/// One seed's start for the search loop.
#[derive(Clone, Debug)]
pub struct SeedStart {
    pub seed: u32,
    pub layout: Vec<Bld>,
    pub launch: Launch,
    pub origin: String,
}

/// The distinct plans a strategy start is built from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Strategy {
    Hub,
    Pocket,
    Stone,
    Table,
    /// A zoned start built from scratch (zones.rs zone_start): its own launch, no piece table.
    Zone,
    /// A funnel (zones.rs funnel_start): a lane with the Gold Mines at its mouth and the resource tiles along its walls.
    Funnel,
    /// The empty cells in one block along the top, the buildings packed below it (zones.rs topfree_start).
    TopFree,
    /// The Iron Fortress among its build sites and the Wishing Well's wedge pocket beside it, the launch in the wedge
    /// (zones.rs wellfort_start; one-run scoring only).
    WellFort,
    /// The launch into the slot beside an unbought plot (zones.rs gap_start; one-run scoring only).
    Gap,
}

impl Strategy {
    pub fn name(self) -> &'static str {
        match self {
            Strategy::Hub => "Fortress hub",
            Strategy::Pocket => "Gold Mine pocket",
            Strategy::Stone => "compact stone",
            Strategy::Table => "piece table",
            Strategy::Zone => "zoned",
            Strategy::Funnel => "funnel",
            Strategy::TopFree => "top block",
            Strategy::WellFort => "Well + Fortress",
            Strategy::Gap => "gap",
        }
    }
}

/// What seed k of a run starts from (seed_starts: ROTATION[k % 6]).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum StartKind {
    Strategy(Strategy),
    Save,
    Random,
}

pub const ROTATION: [StartKind; 6] = [
    StartKind::Strategy(Strategy::Hub),
    StartKind::Strategy(Strategy::Pocket),
    StartKind::Strategy(Strategy::Stone),
    StartKind::Strategy(Strategy::Table),
    StartKind::Save,
    StartKind::Random,
];

/// Swaps of the random start (layout.shuffled).
pub const RANDOM_SWAPS: usize = 3000;
/// EDGE-SAFE START by default (edge_safe): bxp anneal's opts edge_safe when the request does not say, and the site's and
/// helper's search (layout::search). layout.py --no-edge-safe turns it off.
pub const EDGE_SAFE: bool = true;

/// EDGE RULE in the moves (ScoreCtx.edge_hard, ScoreOpts edgeHard; search.rs AnnealOpts.edge_hard), ON for every search
/// with one-run scoring (the helper's, the site's with a helper, layout.py's) since 8 Dec (the maintainer: no slab or tree on a
/// wall-side cell of any of the four walls; those cells hold wheat or buildings). The edge-safe start only fixes where a
/// search begins, and the search then moved slabs and trees back onto wall-side cells (escape, 8 Dec: the edge-safe picks
/// still lost 5-8 of 17 workers; his 13:37 pick of 8 Dec lost 4 of 19 within 14 s, each right after a pierced Granite
/// Slab in the top row). With the rule a trial move of the search or of the tidy pass that would leave more pierced
/// one-cell slabs or trees on wall-side cells than before it is undone before it is scored: from an edge-safe start the
/// count stays 0 (a start with fewer inner wheat fields and 1 x 1 buildings than pierced edge tiles keeps the rest until
/// a move takes them off; it never gains one). ScoreOpts edgeHard false turns it off (measurements).
pub const EDGE_HARD: bool = true;
/// EDGE RULE DEPTH (ScoreCtx.edge_depth, ScoreOpts edgeDepth): how many cells from a wall the rule reaches. A pierce
/// carries the worker on for the rest of that frame's step whatever is in the way (search.rs EXIT_P), and the step grows
/// with the frame time: at top speed 0.58 world units (half a cell) at 1/172 s, 4.0 (3.6 cells) at Fast harvest's 1/25 s.
/// With the one-cell rule on, a 2-minute search on his save at 1/25 s (8 Dec) still lost 5 of 17 workers, every one right
/// after piercing a tile in the second row from the wall. So from EDGE_DEEP_DT (Fast harvest) the rule is EDGE_DEEP cells
/// deep (the director's decision, 8 Dec: two cells, at Fast harvest only), otherwise one. A building on the wall cell
/// behind does not help: the step ignores it.
pub const EDGE_DEEP: i64 = 2;
pub const EDGE_DEEP_DT: f64 = 0.039;

/// The edge rule's depth at a frame time (None: no fixed frame time, one cell).
pub fn edge_depth_for(frame_dt: Option<f64>) -> i64 {
    if frame_dt.is_some_and(|d| d >= EDGE_DEEP_DT) {
        EDGE_DEEP
    } else {
        1
    }
}

/// How far the cell (x, y) is from a wall, along a row or a column: 1 for a wall-side cell, 2 for the next one in, ...;
/// `max` + 1 when no wall is within `max` cells.
pub fn wall_dist(tiles: &Tiles, x: i64, y: i64, max: i64) -> i64 {
    for d in 1..=max {
        if [(1, 0), (-1, 0), (0, 1), (0, -1)].iter().any(|(dx, dy)| !tiles.contains(&tkey(x + dx * d, y + dy * d))) {
            return d;
        }
    }
    max + 1
}

/// Per building of l: a one-cell wood or stone tile, built or planned, that some worker of the town pierces (Pierce Wood /
/// Pierce Stone; crew_pierces). Empty when nobody pierces (the edge rule then has nothing to keep).
pub fn edge_pierced(ctx: &ScoreCtx, l: &[Bld], launch: &Launch) -> Vec<bool> {
    let gd = &*ctx.gd;
    let (pw, ps) = crew_pierces(ctx, l, launch);
    if !pw && !ps {
        return Vec::new();
    }
    l.iter()
        .map(|b| {
            cells_of(gd, b).len() == 1
                && match gd.roles(&b.ty).resource.as_deref() {
                    Some("kWood") => pw,
                    Some("kStone") => ps,
                    _ => false,
                }
        })
        .collect()
}

/// (Pierce Wood, Pierce Stone): whether a worker the town has can pierce it. The crew the context launches on l, and
/// (8 Dec, with the edge rule) every other character of the town as well, whatever it is doing now: the staffing step
/// after a search can take a character out of a building and launch it, and the layout must be safe for that crew too.
pub(crate) fn crew_pierces(ctx: &ScoreCtx, l: &[Bld], launch: &Launch) -> (bool, bool) {
    let bmask = crate::sim::stage_mask(l, false);
    let full = crate::sim::full_launch(&ctx.town, launch);
    let crew = crate::sim::stage_crew(ctx, l, &bmask, &full);
    let has = |k: &str| {
        crew.iter().any(|w| w.upg.get(k).copied().unwrap_or(0.0) != 0.0) || ctx.town.chars.iter().any(|c| c.harvest_upgrades.get(k).copied().unwrap_or(0.0) != 0.0)
    };
    (has("kPierceWood"), has("kPierceStone"))
}

/// How many of l's pierced one-cell slabs and trees (edge_pierced) stand on a wall-side cell: what the edge rule keeps at
/// 0 (the search's log and result say it for the pick).
pub fn edge_count(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> usize {
    edge_count_within(ctx, l, tiles, launch, 1)
}

/// ... within `depth` cells of a wall (edge_count: depth 1; the rule's own count: ScoreCtx.edge_depth).
pub fn edge_count_within(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, depth: i64) -> usize {
    let marked = edge_pierced(ctx, l, launch);
    l.iter().enumerate().filter(|(i, b)| marked.get(*i).copied().unwrap_or(false) && wall_dist(tiles, b.x, b.y, depth) <= depth).count()
}
/// region_into moves at most this many buildings off the spot it takes.
pub const REGION_MAX_DISPLACED: usize = 8;

// ---------------------------------------------------------------- small helpers

type Fixed = FxHashSet<usize>;
/// place_by_table's candidate: (swap partner or usize::MAX for a move, new spot of the piece, new spot of the
/// partner, the partner's old spot).
type Cand = (usize, [i64; 3], [i64; 3], [i64; 3]);

fn keys_of(gd: &GameData, b: &Bld) -> Vec<i64> {
    cells_of(gd, b).into_iter().map(|(x, y)| tkey(x, y)).collect()
}

fn occ_except(gd: &GameData, l: &[Bld], skip: &[usize]) -> FxHashMap<i64, usize> {
    let mut occ = FxHashMap::default();
    for (i, b) in l.iter().enumerate() {
        if skip.contains(&i) {
            continue;
        }
        for k in keys_of(gd, b) {
            occ.insert(k, i);
        }
    }
    occ
}

fn fits(gd: &GameData, b: &Bld, tiles: &Tiles, occ: &FxHashMap<i64, usize>) -> bool {
    keys_of(gd, b).iter().all(|k| tiles.contains(k) && !occ.contains_key(k))
}

fn dist2(gd: &GameData, b: &Bld, p: (f64, f64)) -> f64 {
    let (x, y) = centre(gd, b);
    (x - p.0) * (x - p.0) + (y - p.1) * (y - p.1)
}

fn sorted_axes(tiles: &Tiles) -> (Vec<i64>, Vec<i64>) {
    let mut xs: Vec<i64> = tiles.iter().map(|&k| tx(k)).collect();
    let mut ys: Vec<i64> = tiles.iter().map(|&k| ty(k)).collect();
    xs.sort_unstable();
    xs.dedup();
    ys.sort_unstable();
    ys.dedup();
    (xs, ys)
}

/// (x, y, rot) where b fits on free owned tiles (occ without b), rotation, then y, then x order.
fn free_spots(gd: &GameData, b: &Bld, tiles: &Tiles, occ: &FxHashMap<i64, usize>) -> Vec<[i64; 3]> {
    let (xs, ys) = sorted_axes(tiles);
    let mut q = b.clone();
    let mut out = Vec::new();
    for &rot in &gd.def(&b.ty).distinct {
        for &y in &ys {
            for &x in &xs {
                q.x = x;
                q.y = y;
                q.rot = rot;
                if fits(gd, &q, tiles, occ) {
                    out.push([x, y, rot]);
                }
            }
        }
    }
    out
}

fn set_pos(b: &mut Bld, p: [i64; 3]) {
    b.x = p[0];
    b.y = p[1];
    b.rot = p[2];
}

/// Index of the Iron Fortress built in this stage whose ability is active (layout.fortress_of).
pub fn fortress_of(ctx: &ScoreCtx, l: &[Bld]) -> Option<usize> {
    let m = model(ctx, l, None);
    l.iter().enumerate().position(|(i, b)| {
        b.ty == "kBrickHouse" && b.state != "kScaffold" && !b.planned && m.b[i].house.as_ref().map(|h| h.tier != 0).unwrap_or(false)
    })
}

/// Build sites of this stage (scaffolds, upgrades in progress).
pub fn sites_of(l: &[Bld]) -> Vec<usize> {
    l.iter().enumerate().filter(|(_, b)| !b.planned && needs_bp(&b.state)).map(|(i, _)| i).collect()
}

/// {resource: harvesters}, the biggest draw first (layout.harvesters_by_res).
pub fn harvesters_by_res(ctx: &ScoreCtx, l: &[Bld]) -> IndexMap<i32, Vec<usize>> {
    let m = model(ctx, l, None);
    let mut out: IndexMap<i32, Vec<usize>> = IndexMap::new();
    for (i, b) in l.iter().enumerate() {
        if let Some(h) = m.b[i].harv {
            if !b.planned && ctx.gd.roles(&b.ty).harvest.is_some() && h.3 > 0.0 && h.2.map(|s| s != 0.0).unwrap_or(false) {
                out.entry(h.0).or_default().push(i);
            }
        }
    }
    let draw = |i: usize| {
        let h = m.b[i].harv.unwrap();
        h.1 * h.3 / h.2.unwrap()
    };
    for hs in out.values_mut() {
        hs.sort_by(|&a, &b| draw(b).partial_cmp(&draw(a)).unwrap_or(std::cmp::Ordering::Equal).then(a.cmp(&b)));
    }
    out
}

/// A piece the table values: built in this stage and not a resource tile.
pub fn is_piece(gd: &GameData, b: &Bld) -> bool {
    !b.planned && !gd.roles(&b.ty).has_resource
}

/// Resource tiles out of all their harvesters' range (repair_info's pairs).
pub fn tiles_out(ctx: &ScoreCtx, l: &[Bld]) -> Vec<usize> {
    repair_info(ctx, l).pairs.into_iter().filter(|(t, hs)| !hs.iter().any(|&h| in_range(&ctx.gd, &l[h], &l[*t]))).map(|(t, _)| t).collect()
}

// ---------------------------------------------------------------- spot kinds

/// The kind of spot each piece stands in (see the module text); built once per layout state.
pub struct Kinds {
    pub fort: Option<usize>,
    pub sites: Vec<usize>,
    /// harvester -> its resource
    pub hres: FxHashMap<usize, i32>,
    /// tile -> its resource
    pub tres: FxHashMap<usize, i32>,
}

impl Kinds {
    pub fn new(ctx: &ScoreCtx, l: &[Bld]) -> Kinds {
        let m = model(ctx, l, None);
        let mut hres = FxHashMap::default();
        for (r, hs) in harvesters_by_res(ctx, l) {
            for h in hs {
                hres.insert(h, r);
            }
        }
        let mut tres = FxHashMap::default();
        for (i, b) in l.iter().enumerate() {
            if let Some(t) = m.b[i].tile {
                if !b.planned {
                    tres.insert(i, t.0);
                }
            }
        }
        Kinds { fort: fortress_of(ctx, l), sites: sites_of(l), hres, tres }
    }

    pub fn of(&self, gd: &GameData, l: &[Bld], i: usize, tiles: &Tiles, field: &FxIndexSet<i64>) -> String {
        let b = &l[i];
        if Some(i) == self.fort {
            let others: Vec<usize> = self.sites.iter().copied().filter(|&j| j != i).collect();
            let n = others.iter().filter(|&&j| in_range(gd, b, &l[j])).count();
            return format!("hub {}/{}", n, others.len());
        }
        if let Some(&r) = self.hres.get(&i) {
            let n = self.tres.iter().filter(|(&t, &tr)| tr == r && in_range(gd, b, &l[t])).count();
            return match n {
                0 => "res 0",
                1..=3 => "res 1-3",
                4..=7 => "res 4-7",
                _ => "res 8+",
            }
            .into();
        }
        exposure_kind(gd, l, b, tiles, field)
    }
}

/// "pocket", "wall", "buried" or "no bounce" for b.
pub fn exposure_kind(gd: &GameData, l: &[Bld], b: &Bld, tiles: &Tiles, field: &FxIndexSet<i64>) -> String {
    if !bounces(gd, &b.ty) {
        return "no bounce".into();
    }
    let occ = occupancy(gd, l, false);
    let mut faces: Vec<(i64, i64)> = Vec::new();
    for (cx, cy) in cells_of(gd, b) {
        for (nx, ny) in [(cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)] {
            if field.contains(&tkey(nx, ny)) && !faces.contains(&(nx, ny)) {
                faces.push((nx, ny));
            }
        }
    }
    if faces.is_empty() {
        return "buried".into();
    }
    for (fx, fy) in faces {
        let walls = [(fx + 1, fy), (fx - 1, fy), (fx, fy + 1), (fx, fy - 1)]
            .iter()
            .filter(|(x, y)| {
                let k = tkey(*x, *y);
                !tiles.contains(&k) || occ.get(&k).map(|&j| bounces(gd, &l[j].ty)).unwrap_or(false)
            })
            .count();
        if walls >= 3 {
            return "pocket".into();
        }
    }
    "wall".into()
}

fn field_of(gd: &GameData, l: &[Bld], tiles: &Tiles) -> FxIndexSet<i64> {
    let occ = occupancy(gd, l, false);
    playfield(gd, l, &occ, tiles).0
}

// ---------------------------------------------------------------- moves that need no free space

/// EDGE-SAFE START (optimal, 7 Dec; search.rs EXIT_P has the mechanics and the game's evidence): a worker with Pierce
/// Wood / Pierce Stone that pierces a tile in an edge row or column ends that frame's step inside the town wall and is
/// lost. Every wood or stone tile of one cell that some launched worker pierces and that stands on an edge cell (a cell
/// with a side on the town wall or on the floor) swaps places with the nearest one-cell building nobody pierces (a wheat
/// field, a 1 x 1 building) that is not on the edge, while there is one. Returns how many tiles moved (0: no launched
/// worker pierces, or nothing to do); the layout stays valid (one cell for one cell).
///
/// On by default (EDGE_SAFE, escape 8 Dec): every one-run seed of layout.py's search (bxp anneal's opts edge_safe) and of
/// the site's and helper's search (layout::search) starts edge-safe. His 8 Dec save at 25 Hz: 8 of 17 workers leave, each
/// one right after a pierced Granite Slab or Grand Tree in the top row or on the floor.
/// `keep`: indices of l that never move (the wedge lock's fixed buildings: the Wishing Well, a gap's squares), neither as a
/// pierced tile nor as the building it swaps with.
pub fn edge_safe(ctx: &ScoreCtx, l: &mut [Bld], tiles: &Tiles, launch: &Launch, keep: &[usize]) -> usize {
    let gd = &*ctx.gd;
    let (pw, ps) = crew_pierces(ctx, l, launch);
    if !pw && !ps {
        return 0;
    }
    let pierced = |b: &Bld| match gd.roles(&b.ty).resource.as_deref() {
        Some("kWood") => pw,
        Some("kStone") => ps,
        _ => false,
    };
    // the rule's depth (ScoreCtx.edge_depth; 1: the wall-side cells, as before): the wall-side cells are cleared first, then
    // the cells behind them, each pierced tile swapping with the nearest unpierced one-cell building farther from the wall
    // than it stands, so a town short of those still gets its walls clear
    let depth = ctx.edge_depth.max(1);
    let one = |b: &Bld| !b.planned && cells_of(gd, b).len() == 1;
    let mut moved = 0;
    for d in 1..=depth {
        let dist = |b: &Bld| wall_dist(tiles, b.x, b.y, depth);
        let at_edge: Vec<usize> = (0..l.len()).filter(|&i| !keep.contains(&i) && one(&l[i]) && pierced(&l[i]) && dist(&l[i]) == d).collect();
        // (the cells out of the rule's reach first: a swap with one inside it only moves the tile one row in)
        // (ENCLOSED RULE, enclosed.rs: with it a one-cell building stays where it is, since it may be filling a hole of the
        // block and a slab put there would be closed in; two resource tiles changing places close nothing in)
        let mut inner: Vec<usize> = (0..l.len())
            .filter(|&i| !keep.contains(&i) && one(&l[i]) && dist(&l[i]) > d && !matches!(gd.roles(&l[i].ty).resource.as_deref(), Some("kWood") | Some("kStone")))
            .filter(|&i| !ctx.enclosed || gd.roles(&l[i].ty).has_resource)
            .collect();
        for i in at_edge {
            let (x, y) = (l[i].x, l[i].y);
            let Some(k) = (0..inner.len()).min_by_key(|&k| {
                let b = &l[inner[k]];
                (dist(b) <= depth, (b.x - x).abs() + (b.y - y).abs(), b.id)
            }) else {
                break;
            };
            let j = inner.swap_remove(k);
            let (bx, by) = (l[j].x, l[j].y);
            l[j].x = x;
            l[j].y = y;
            l[i].x = bx;
            l[i].y = by;
            moved += 1;
        }
    }
    moved
}

/// Swap the spots of l[i] and l[j] in the first rotations that fit (each's own first); false and nothing changed
/// when no pair fits (piece_values._swap).
pub fn swap(gd: &GameData, l: &mut [Bld], i: usize, j: usize, tiles: &Tiles) -> bool {
    if i == j {
        return false;
    }
    let (pa, pb) = (l[i].pos(), l[j].pos());
    let others = occ_except(gd, l, &[i, j]);
    let ra_list: Vec<i64> = std::iter::once(pa[2]).chain(gd.def(&l[i].ty).distinct.iter().copied()).collect();
    let rb_list: Vec<i64> = std::iter::once(pb[2]).chain(gd.def(&l[j].ty).distinct.iter().copied()).collect();
    for &ra in &ra_list {
        set_pos(&mut l[i], [pb[0], pb[1], ra]);
        if !fits(gd, &l[i], tiles, &others) {
            continue;
        }
        let ka: FxHashSet<i64> = keys_of(gd, &l[i]).into_iter().collect();
        for &rb in &rb_list {
            set_pos(&mut l[j], [pa[0], pa[1], rb]);
            if fits(gd, &l[j], tiles, &others) && !keys_of(gd, &l[j]).iter().any(|k| ka.contains(k)) {
                return true;
            }
        }
        set_pos(&mut l[j], pb);
    }
    set_pos(&mut l[i], pa);
    set_pos(&mut l[j], pb);
    false
}

/// Every displaced building (largest first) to the free spot nearest where it was; false when one does not fit
/// (positions of the ones already placed are then changed: the caller restores them).
fn replace_displaced(gd: &GameData, l: &mut [Bld], occ: &mut FxHashMap<i64, usize>, displaced: &[usize], tiles: &Tiles) -> bool {
    let mut order = displaced.to_vec();
    order.sort_by_key(|&k| std::cmp::Reverse(keys_of(gd, &l[k]).len()));
    for j in order {
        let o = centre(gd, &l[j]);
        let spots = free_spots(gd, &l[j], tiles, occ);
        let mut best: Option<(f64, [i64; 3])> = None;
        for p in spots {
            let mut q = l[j].clone();
            set_pos(&mut q, p);
            let d = dist2(gd, &q, o);
            if best.map(|(bd, bp)| d < bd || (d == bd && p < bp)).unwrap_or(true) {
                best = Some((d, p));
            }
        }
        match best {
            Some((_, p)) => {
                set_pos(&mut l[j], p);
                for k in keys_of(gd, &l[j]) {
                    occ.insert(k, j);
                }
            }
            None => return false,
        }
    }
    true
}

/// swap_into's fallback (layout.region_into): l[i] takes a spot where ok holds; every building on that spot (none
/// fixed, at most REGION_MAX_DISPLACED) goes to the free cells nearest where it was. Of the spots, fewest displaced
/// cells first, then key. True when done, else false and l unchanged.
pub fn region_into(gd: &GameData, l: &mut [Bld], i: usize, ok: &dyn Fn(&[Bld], &Bld) -> bool, fixed: &Fixed, tiles: &Tiles, key: &dyn Fn(&Bld) -> f64) -> bool {
    let old = l[i].pos();
    let occ = occ_except(gd, l, &[i]);
    let (xs, ys) = sorted_axes(tiles);
    let mut cands: Vec<(usize, f64, [i64; 3], Vec<usize>)> = Vec::new();
    let mut q = l[i].clone();
    for &rot in &gd.def(&q.ty).distinct.clone() {
        for &y in &ys {
            for &x in &xs {
                set_pos(&mut q, [x, y, rot]);
                let ks = keys_of(gd, &q);
                if !ks.iter().all(|k| tiles.contains(k)) || !ok(l, &q) {
                    continue;
                }
                let mut hit: Vec<usize> = ks.iter().filter_map(|k| occ.get(k).copied()).collect();
                hit.sort_unstable();
                hit.dedup();
                if hit.len() > REGION_MAX_DISPLACED || hit.iter().any(|k| fixed.contains(k) || l[*k].planned) {
                    continue;
                }
                let n: usize = hit.iter().map(|&k| keys_of(gd, &l[k]).len()).sum();
                cands.push((n, key(&q), [x, y, rot], hit));
            }
        }
    }
    cands.sort_by(|a, b| a.0.cmp(&b.0).then(a.1.partial_cmp(&b.1).unwrap_or(std::cmp::Ordering::Equal)).then(a.2.cmp(&b.2)));
    for (_, _, p, hit) in cands.into_iter().take(40) {
        let saved: Vec<(usize, [i64; 3])> = hit.iter().map(|&k| (k, l[k].pos())).collect();
        let mut occ2: FxHashMap<i64, usize> = occ.iter().filter(|(_, v)| !hit.contains(v)).map(|(&k, &v)| (k, v)).collect();
        set_pos(&mut l[i], p);
        for k in keys_of(gd, &l[i]) {
            occ2.insert(k, i);
        }
        if replace_displaced(gd, l, &mut occ2, &hit, tiles) {
            return true;
        }
        for (k, pk) in saved {
            set_pos(&mut l[k], pk);
        }
        set_pos(&mut l[i], old);
    }
    false
}

/// Bring l[i] to a spot where ok holds by swapping it with a building outside `fixed` (the swap with the smallest
/// key of l[i] there), else by a region move (layout.swap_into). True when ok already held or a move did it.
pub fn swap_into(gd: &GameData, l: &mut [Bld], i: usize, ok: &dyn Fn(&[Bld], &Bld) -> bool, fixed: &Fixed, tiles: &Tiles, key: &dyn Fn(&Bld) -> f64) -> bool {
    if ok(l, &l[i]) {
        return true;
    }
    let old = l[i].pos();
    let mut best: Option<(f64, usize, [i64; 3], [i64; 3])> = None;
    for j in 0..l.len() {
        if j == i || fixed.contains(&j) || l[j].planned {
            continue;
        }
        let pj = l[j].pos();
        if swap(gd, l, i, j, tiles) {
            if ok(l, &l[i]) {
                let k = key(&l[i]);
                if best.as_ref().map(|b| k < b.0).unwrap_or(true) {
                    best = Some((k, j, l[i].pos(), l[j].pos()));
                }
            }
            set_pos(&mut l[i], old);
            set_pos(&mut l[j], pj);
        }
    }
    match best {
        Some((_, j, pi, pj)) => {
            set_pos(&mut l[i], pi);
            set_pos(&mut l[j], pj);
            true
        }
        None => region_into(gd, l, i, ok, fixed, tiles, key),
    }
}

// ---------------------------------------------------------------- builders

/// Every resource tile out of all its harvesters' range swapped into range of its resource's main harvester (else
/// another), with a building that is neither fixed, a harvester nor a tile already in range (layout.swap_pack).
/// Returns (layout, tiles moved, tiles still out).
pub fn swap_pack(ctx: &ScoreCtx, l0: &[Bld], tiles: &Tiles, fixed: &Fixed) -> (Vec<Bld>, usize, usize) {
    let gd = &*ctx.gd;
    let mut l = l0.to_vec();
    let hb = harvesters_by_res(ctx, &l);
    let kinds = Kinds::new(ctx, &l);
    let mut fx: Fixed = fixed.clone();
    for hs in hb.values() {
        fx.extend(hs.iter().copied());
    }
    let pairs = repair_info(ctx, &l).pairs;
    let mut inr: Fixed = pairs.iter().filter(|(t, hs)| hs.iter().any(|&h| in_range(gd, &l[h], &l[*t]))).map(|(t, _)| *t).collect();
    let mut moved = 0;
    for (t, hs) in &pairs {
        if inr.contains(t) {
            continue;
        }
        let main: Vec<usize> = kinds.tres.get(t).and_then(|r| hb.get(r)).cloned().unwrap_or_default();
        let mut order: Vec<usize> = hs.clone();
        order.sort_by_key(|h| main.iter().position(|x| x == h).unwrap_or(99));
        for h in order {
            let hc = centre(gd, &l[h]);
            let hb_ = l[h].clone();
            let ok = |_: &[Bld], q: &Bld| in_range(gd, &hb_, q);
            let key = |q: &Bld| dist2(gd, q, hc);
            let mut f2 = fx.clone();
            f2.extend(inr.iter().copied());
            if swap_into(gd, &mut l, *t, &ok, &f2, tiles, &key) {
                inr.insert(*t);
                moved += 1;
                break;
            }
        }
    }
    if !is_valid(gd, &l, tiles) {
        return (l0.to_vec(), 0, tiles_out(ctx, l0).len());
    }
    let left = tiles_out(ctx, &l).len();
    (l, moved, left)
}

/// Walls that earn (layout.wall_tiles): every bouncing resource tile (of `res` when given) out of all its
/// harvesters' range swapped onto the bounce area's wall in place of a bouncing piece there that is neither fixed, a
/// harvester, a build site nor a tile; nearest the tile's main harvester first. (layout, tiles moved).
pub fn wall_tiles(ctx: &ScoreCtx, l0: &[Bld], tiles: &Tiles, fixed: &Fixed, res: Option<i32>) -> (Vec<Bld>, usize) {
    let gd = &*ctx.gd;
    let mut l = l0.to_vec();
    let hb = harvesters_by_res(ctx, &l);
    let kinds = Kinds::new(ctx, &l);
    let hs_all: Fixed = hb.values().flatten().copied().collect();
    let out: Vec<usize> = tiles_out(ctx, &l)
        .into_iter()
        .filter(|&t| bounces(gd, &l[t].ty) && (res.is_none() || kinds.tres.get(&t).copied() == res))
        .collect();
    let mut field = field_of(gd, &l, tiles);
    let mut walls: Fixed = (0..l.len())
        .filter(|&j| {
            let q = &l[j];
            bounces(gd, &q.ty)
                && !q.planned
                && exposed(gd, q, &field) > 0
                && !gd.roles(&q.ty).has_resource
                && !hs_all.contains(&j)
                && !needs_bp(&q.state)
                && !fixed.contains(&j)
        })
        .collect();
    let mut moved = 0;
    for t in out {
        let h = kinds.tres.get(&t).and_then(|r| hb.get(r)).and_then(|v| v.first().copied());
        let hc = centre(gd, &l[h.unwrap_or(t)]);
        let others: Fixed = (0..l.len()).filter(|j| !walls.contains(j)).collect();
        let f = field.clone();
        let ok = move |_: &[Bld], q: &Bld| exposed(gd, q, &f) > 0;
        let key = |q: &Bld| dist2(gd, q, hc);
        if swap_into(gd, &mut l, t, &ok, &others, tiles, &key) {
            moved += 1;
            field = field_of(gd, &l, tiles);
            walls.retain(|&j| exposed(gd, &l[j], &field) > 0);
        }
    }
    if !is_valid(gd, &l, tiles) {
        return (l0.to_vec(), 0);
    }
    (l, moved)
}

/// Fortress spots swap_hub tries in the bottom six rows (nearest the launch lane first), beyond the variant asked for.
pub const HUB_SPOTS: usize = 10;

/// The order swap_hub brings build sites into the Fortress's range: character unlocks first (all their points in one
/// harvest), then the sites that need the most build points (the Fortress's +bonus a bounce pays most there; a site
/// needing few is finished by direct bounces), then the biggest.
pub fn hub_order(ctx: &ScoreCtx, l: &[Bld], sites: &[usize]) -> Vec<usize> {
    let gd = &*ctx.gd;
    let m = model(ctx, l, None);
    let w = |j: usize| m.site_w.get(j).copied().unwrap_or(1.0);
    let left = |j: usize| m.bp_left.get(j).copied().unwrap_or(0.0);
    let mut order = sites.to_vec();
    order.sort_by(|&a, &b| {
        w(b).partial_cmp(&w(a))
            .unwrap_or(std::cmp::Ordering::Equal)
            .then(left(b).partial_cmp(&left(a)).unwrap_or(std::cmp::Ordering::Equal))
            .then(keys_of(gd, &l[b]).len().cmp(&keys_of(gd, &l[a]).len()))
            .then(a.cmp(&b))
    });
    order
}

/// Fortress hub for a full town (layout.swap_hub): the active Iron Fortress where it stands when that is in the
/// bottom six rows, else swapped to a spot there nearest the launch lane; then as many build sites as fit brought
/// into its range (hub_order: unlocks, then the most build points needed, then the biggest; a site that does not
/// fit stays where it is and is finished by direct bounces). Each spot is tried with hub_order and with the
/// biggest-first order (which packs better); the spots are ranked by sites in range, then the lane order, and the
/// variant-th is returned. None without an active Fortress, a site or a spot taking one site. The launch stays (the
/// search tunes it). (layout, text). Until 3 Dec every site had to fit (13 sites on the 14:48 save: never).
pub fn swap_hub(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, launch: &Launch, variant: usize) -> Option<(Vec<Bld>, String)> {
    let gd = &*ctx.gd;
    let f = fortress_of(ctx, start)?;
    let sites: Vec<usize> = sites_of(start).into_iter().filter(|&i| i != f).collect();
    if sites.is_empty() {
        return None;
    }
    let by_need = hub_order(ctx, start, &sites);
    let mut by_size = sites.clone();
    by_size.sort_by_key(|&k| (std::cmp::Reverse(keys_of(gd, &start[k]).len()), k));
    let (_, ys) = sorted_axes(tiles);
    let bottom: Vec<i64> = ys.iter().take(6).copied().collect();
    let lcol = launch.x / crate::decode::TILE;
    let lane_key = |q: &Bld| {
        let (cx, cy) = centre(gd, q);
        (cx / crate::decode::TILE - lcol).abs() + 0.5 * cy / crate::decode::TILE
    };
    let mut tried: Vec<[i64; 3]> = Vec::new();
    // (sites in range, spot rank, layout)
    let mut found: Vec<(usize, usize, Vec<Bld>)> = Vec::new();
    for attempt in 0..(variant + HUB_SPOTS) {
        let mut l0 = start.to_vec();
        if attempt == 0 {
            if !bottom.contains(&l0[f].y) {
                continue;
            }
        } else {
            let tr = tried.clone();
            let bt = bottom.clone();
            let ok = move |_: &[Bld], q: &Bld| bt.contains(&q.y) && !tr.contains(&q.pos());
            if !swap_into(gd, &mut l0, f, &ok, &Fixed::default(), tiles, &lane_key) {
                break;
            }
        }
        tried.push(l0[f].pos());
        let mut best: Option<(usize, Vec<Bld>)> = None;
        for order in [&by_need, &by_size] {
            let mut l = l0.clone();
            let mut fixed: Fixed = [f].into_iter().collect();
            let mut n = 0;
            for &s in order.iter() {
                let fb = l[f].clone();
                let fc = centre(gd, &fb);
                let ok = move |_: &[Bld], q: &Bld| in_range(gd, &fb, q);
                let key = |q: &Bld| dist2(gd, q, fc);
                if swap_into(gd, &mut l, s, &ok, &fixed, tiles, &key) {
                    fixed.insert(s);
                    n += 1;
                }
            }
            if n > 0 && is_valid(gd, &l, tiles) && best.as_ref().map(|b| n > b.0).unwrap_or(true) {
                best = Some((n, l));
            }
        }
        if let Some((n, l)) = best {
            found.push((n, attempt, l));
        }
    }
    found.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
    let k = variant.min(found.len().checked_sub(1)?);
    let (n, _, l) = found.swap_remove(k);
    let p = l[f].pos();
    let what = if n == sites.len() { format!("all {}", n) } else { format!("{} of the {}", n, sites.len()) };
    Some((l, format!("Iron Fortress hub {} (Fortress at {},{}, {} build sites in its range)", variant, p[0], p[1], what)))
}

/// A random layout reached from l0 by `swaps` random swaps and relocations (layout.shuffled).
pub fn shuffled(gd: &GameData, l0: &[Bld], tiles: &Tiles, seed: u32, swaps: usize) -> Vec<Bld> {
    let mut rnd = Rng::new(seed);
    let mut l = l0.to_vec();
    let tl: Vec<i64> = {
        let mut v: Vec<i64> = tiles.iter().copied().collect();
        v.sort_by_key(|&k| (tx(k), ty(k)));
        v
    };
    let n = l.len();
    if n == 0 || tl.is_empty() {
        return l;
    }
    for _ in 0..swaps {
        let a = rnd.index(n);
        if l[a].planned {
            continue;
        }
        if rnd.random() < 0.3 {
            let k = *rnd.choice(&tl);
            let rots = gd.def(&l[a].ty).distinct.clone();
            let r = *rnd.choice(&rots);
            let old = l[a].pos();
            let occ = occ_except(gd, &l, &[a]);
            set_pos(&mut l[a], [tx(k), ty(k), r]);
            if !fits(gd, &l[a], tiles, &occ) {
                set_pos(&mut l[a], old);
            }
            continue;
        }
        let b = rnd.index(n);
        if b != a && !l[b].planned {
            swap(gd, &mut l, a, b, tiles);
        }
    }
    if is_valid(gd, &l, tiles) {
        l
    } else {
        l0.to_vec()
    }
}

// ---------------------------------------------------------------- the piece-value table

#[derive(Clone, Debug, Default)]
pub struct KindStat {
    pub n: usize,
    pub sum: f64,
    pub max: f64,
    /// (building id, position) of the best spot seen
    pub best: Option<(i64, [i64; 3])>,
}

#[derive(Clone, Debug, Default)]
pub struct PieceTable {
    pub base: String,
    pub baseline: f64,
    pub evals: usize,
    pub ms: f64,
    /// type -> kind -> stats
    pub kinds: IndexMap<String, IndexMap<String, KindStat>>,
    /// piece id -> the kind it stands in on the table's base
    pub current: IndexMap<i64, String>,
}

impl PieceTable {
    fn add(&mut self, t: &str, kind: &str, d: f64, id: i64, pos: [i64; 3]) {
        let e = self.kinds.entry(t.to_string()).or_default().entry(kind.to_string()).or_insert(KindStat { max: f64::NEG_INFINITY, ..Default::default() });
        e.n += 1;
        e.sum += d;
        if d > e.max {
            e.max = d;
            e.best = Some((id, pos));
        }
    }

    /// Mean value of type t in that kind of spot (a kind seen once counts at half: one spot is a weak guide).
    pub fn value(&self, t: &str, kind: &str) -> Option<f64> {
        let e = self.kinds.get(t)?.get(kind)?;
        let m = e.sum / e.n as f64;
        Some(if e.n > 1 { m } else { 0.5 * m })
    }

    /// Type t's best-valued kind of spot and its value.
    pub fn best_kind(&self, t: &str) -> Option<(String, f64)> {
        let ks = self.kinds.get(t)?;
        let mut best: Option<(String, f64)> = None;
        for k in ks.keys() {
            let v = self.value(t, k)?;
            if best.as_ref().map(|b| v > b.1).unwrap_or(true) {
                best = Some((k.clone(), v));
            }
        }
        best
    }

    pub fn to_json(&self) -> Value {
        let types: serde_json::Map<String, Value> = self
            .kinds
            .iter()
            .map(|(t, ks)| {
                let kv: serde_json::Map<String, Value> = ks
                    .iter()
                    .map(|(k, e)| (k.clone(), json!({"n": e.n, "mean": e.sum / e.n as f64, "max": e.max, "best": e.best.map(|(id, p)| json!({"id": id, "pos": p}))})))
                    .collect();
                (t.clone(), Value::Object(kv))
            })
            .collect();
        json!({"base": self.base, "baseline": self.baseline, "evals": self.evals, "ms": self.ms, "types": types,
               "current": self.current.iter().map(|(k, v)| (k.to_string(), json!(v))).collect::<serde_json::Map<String, Value>>()})
    }
}

/// The table's base: start with its out-of-range tiles packed by swaps (the tile rule's penalty would swamp the
/// pieces' own values otherwise).
pub fn table_base(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles) -> (Vec<Bld>, String) {
    let (l, moved, left) = swap_pack(ctx, start, tiles, &Fixed::default());
    (l, format!("the save with {} resource tiles packed round their harvesters by swaps ({} still out)", moved, left))
}

/// "hub k/N" rows: the Fortress where the hub builder puts it (variants 0..spots) with the first k build sites
/// (largest first) brought into its range, k = 0..N; full score change of each.
fn hub_rows(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, spots: usize, s0: f64) -> Vec<(String, f64, [i64; 3])> {
    let gd = &*ctx.gd;
    let f = match fortress_of(ctx, l) {
        Some(f) => f,
        None => return vec![],
    };
    let mut sites: Vec<usize> = sites_of(l).into_iter().filter(|&i| i != f).collect();
    if sites.is_empty() {
        return vec![];
    }
    sites.sort_by_key(|&k| std::cmp::Reverse(keys_of(gd, &l[k]).len()));
    let mut out = Vec::new();
    for v in 0..spots {
        let (hub, _) = match swap_hub(ctx, l, tiles, launch, v) {
            Some(h) => h,
            None => break,
        };
        // hub has every site in range; put back the sites after the first k (their save spots, by swaps)
        for k in 0..=sites.len() {
            let mut lk = hub.clone();
            let mut fixed: Fixed = std::iter::once(f).chain(sites[..k].iter().copied()).collect();
            for &s in &sites[k..] {
                let target = l[s].pos();
                let tb = Bld { x: target[0], y: target[1], rot: target[2], ..l[s].clone() };
                let fb = lk[f].clone();
                let ok = move |_: &[Bld], q: &Bld| !in_range(gd, &fb, q);
                let key = |q: &Bld| dist2(gd, q, centre(gd, &tb));
                swap_into(gd, &mut lk, s, &ok, &fixed, tiles, &key);
                fixed.insert(s); // a site put out of range stays out while the next ones move
            }
            if !is_valid(gd, &lk, tiles) {
                continue;
            }
            let n = sites.iter().filter(|&&s| in_range(gd, &lk[f], &lk[s])).count();
            let mut sc = make_scorer(ctx, tiles, base, &lk);
            sc.set_launch(launch);
            let d = sc.total(&lk, None) - s0;
            out.push((format!("hub {}/{}", n, sites.len()), d, lk[f].pos()));
        }
    }
    out
}

/// The piece-value table (see the module text): relocations to free spots and swaps between pieces sampled for
/// `budget_ms`, each scored with the search's scorer and put back; then the Fortress hub rows.
#[allow(clippy::too_many_arguments)]
/// `trials` > 0: exactly that many trial moves, whatever the machine's speed (a run with --iters must give the same
/// starts on any machine); 0: as many as fit in `budget_ms`.
#[allow(clippy::too_many_arguments)]
pub fn piece_table(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, budget_ms: f64, trials: usize, seed: u32, hub_spots: usize) -> PieceTable {
    let gd = &*ctx.gd;
    let t0 = now_ms();
    let (mut l, what) = table_base(ctx, start, tiles);
    let mut sc = make_scorer(ctx, tiles, base, &l);
    sc.set_launch(launch);
    let s0 = sc.total(&l, None);
    sc.accept();
    let kinds = Kinds::new(ctx, &l);
    let field = field_of(gd, &l, tiles);
    let mut tab = PieceTable { base: what, baseline: s0, ..Default::default() };
    let pieces: Vec<usize> = (0..l.len()).filter(|&i| is_piece(gd, &l[i])).collect();
    for &i in &pieces {
        let k = kinds.of(gd, &l, i, tiles, &field);
        tab.current.insert(l[i].id, k.clone());
        tab.add(&l[i].ty.clone(), &k, 0.0, l[i].id, l[i].pos());
    }
    let movable: Vec<usize> = pieces.iter().copied().filter(|&i| Some(i) != kinds.fort).collect();
    let mut rnd = Rng::new(seed);
    let mut done_trials = 0usize;
    while !movable.is_empty() && (if trials > 0 { done_trials < trials } else { now_ms() - t0 < budget_ms }) {
        done_trials += 1;
        let i = *rnd.choice(&movable);
        let j = *rnd.choice(&movable);
        let before = [(i, l[i].pos()), (j, l[j].pos())];
        let moved: Vec<usize> = if rnd.random() < 0.5 {
            let occ = occ_except(gd, &l, &[i]);
            let spots: Vec<[i64; 3]> = free_spots(gd, &l[i], tiles, &occ).into_iter().filter(|p| *p != l[i].pos()).collect();
            if spots.is_empty() {
                continue;
            }
            let p = *rnd.choice(&spots);
            set_pos(&mut l[i], p);
            vec![i]
        } else {
            if i == j || !swap(gd, &mut l, i, j, tiles) {
                continue;
            }
            vec![i, j]
        };
        sc.update(&l, &moved);
        let d = sc.total(&l, None) - s0;
        tab.evals += 1;
        let f2 = field_of(gd, &l, tiles);
        let k = kinds.of(gd, &l, i, tiles, &f2);
        tab.add(&l[i].ty.clone(), &k, d, l[i].id, l[i].pos());
        for (k_, p) in before {
            set_pos(&mut l[k_], p);
        }
        sc.update(&l, &moved);
    }
    if hub_spots > 0 {
        if let Some(f) = kinds.fort {
            for (kind, d, pos) in hub_rows(ctx, &l, tiles, base, launch, hub_spots, s0) {
                tab.add(&l[f].ty.clone(), &kind, d, l[f].id, pos);
                tab.evals += 1;
            }
        }
    }
    tab.ms = now_ms() - t0;
    tab
}

/// Strong pieces into their roles (layout.place_by_table): each piece (outside `fixed`, of the `only` types when
/// given, never the Fortress) whose best-valued kind beats its current kind goes to the best-scoring of up to
/// max_cands spots of that kind (a free spot or a swap with another piece) when that raises the score; a type in
/// `want` goes to that kind whatever the table says and whatever the score does (a strategy's own idea). The
/// largest expected gain first. Returns (layout, one text per move).
#[allow(clippy::too_many_arguments)]
pub fn place_by_table(
    ctx: &ScoreCtx,
    l0: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    launch: &Launch,
    tab: &PieceTable,
    fixed: &Fixed,
    only: Option<&[&str]>,
    want: &[(&str, &str)],
    max_cands: usize,
) -> (Vec<Bld>, Vec<String>) {
    let gd = &*ctx.gd;
    let mut l = l0.to_vec();
    let mut sc = make_scorer(ctx, tiles, base, &l);
    sc.set_launch(launch);
    let mut s = sc.total(&l, None);
    sc.accept();
    let kinds = Kinds::new(ctx, &l);
    let mut fixed = fixed.clone();
    let field = field_of(gd, &l, tiles);
    let mut order: Vec<(f64, usize, String, bool)> = Vec::new();
    for i in 0..l.len() {
        let b = &l[i];
        if !is_piece(gd, b) || fixed.contains(&i) || Some(i) == kinds.fort || only.map(|o| !o.contains(&b.ty.as_str())).unwrap_or(false) {
            continue;
        }
        let cur = kinds.of(gd, &l, i, tiles, &field);
        let forced = want.iter().find(|(t, _)| *t == b.ty).map(|(_, k)| k.to_string());
        let (bk, bv) = match &forced {
            Some(k) => (k.clone(), f64::INFINITY),
            None => match tab.best_kind(&b.ty) {
                Some(x) => x,
                None => continue,
            },
        };
        let cv = tab.value(&b.ty, &cur).unwrap_or(0.0);
        if bk != cur && bv > cv + 1.0 {
            order.push((if bv.is_finite() { bv - cv } else { f64::MAX }, i, bk, forced.is_some()));
        }
    }
    order.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1)));
    let mut swappable: Vec<usize> = (0..l.len()).filter(|&j| is_piece(gd, &l[j]) && !fixed.contains(&j) && Some(j) != kinds.fort).collect();
    let mut rnd = Rng::new(l.len() as u32);
    let mut done = Vec::new();
    for (_, i, kind, forced) in order {
        let old = l[i].pos();
        // candidates: (j or usize::MAX for a move, new pos of i, new pos of j, old pos of j)
        let mut cands: Vec<Cand> = Vec::new();
        let occ = occ_except(gd, &l, &[i]);
        for p in free_spots(gd, &l[i], tiles, &occ) {
            set_pos(&mut l[i], p);
            let f2 = field_of(gd, &l, tiles);
            if kinds.of(gd, &l, i, tiles, &f2) == kind {
                cands.push((usize::MAX, p, p, p));
            }
        }
        set_pos(&mut l[i], old);
        for &j in &swappable {
            if j == i {
                continue;
            }
            let pj = l[j].pos();
            if swap(gd, &mut l, i, j, tiles) {
                let f2 = field_of(gd, &l, tiles);
                if kinds.of(gd, &l, i, tiles, &f2) == kind {
                    cands.push((j, l[i].pos(), l[j].pos(), pj));
                }
                set_pos(&mut l[i], old);
                set_pos(&mut l[j], pj);
            }
        }
        while cands.len() > max_cands {
            let k = rnd.index(cands.len());
            cands.swap_remove(k);
        }
        let mut best: Option<(f64, usize, [i64; 3], [i64; 3])> = None;
        for &(j, pi, pj, pj_old) in &cands {
            set_pos(&mut l[i], pi);
            let idx: Vec<usize> = if j == usize::MAX { vec![i] } else { vec![i, j] };
            if j != usize::MAX {
                set_pos(&mut l[j], pj);
            }
            sc.update(&l, &idx);
            let v = sc.total(&l, None);
            if (v > s + 1e-9 || forced) && best.map(|b| v > b.0).unwrap_or(true) {
                best = Some((v, j, pi, pj));
            }
            set_pos(&mut l[i], old);
            if j != usize::MAX {
                set_pos(&mut l[j], pj_old);
            }
            sc.update(&l, &idx);
        }
        if let Some((v, j, pi, pj)) = best {
            set_pos(&mut l[i], pi);
            let idx: Vec<usize> = if j == usize::MAX { vec![i] } else { vec![i, j] };
            if j != usize::MAX {
                set_pos(&mut l[j], pj);
                done.push(format!("{} #{} <-> {} #{}: {} ({:+.1})", gd.name_of(&l[i].ty), l[i].id, gd.name_of(&l[j].ty), l[j].id, kind, v - s));
            } else {
                done.push(format!("{} #{} -> {} at {:?} ({:+.1})", gd.name_of(&l[i].ty), l[i].id, kind, pi, v - s));
            }
            sc.update(&l, &idx);
            s = sc.total(&l, None);
            sc.accept();
            fixed.insert(i);
            swappable.retain(|&x| x != i);
        }
    }
    if !is_valid(gd, &l, tiles) {
        return (l0.to_vec(), vec![]);
    }
    (l, done)
}

/// A start built from one distinct plan, its strong pieces then placed by the table (layout.strategy_start).
/// Returns (layout, origin text) or None when the plan does not fit this town.
#[allow(clippy::too_many_arguments)]
pub fn strategy_start(ctx: &ScoreCtx, kind: Strategy, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, tab: &PieceTable, variant: usize) -> Option<(Vec<Bld>, String)> {
    let gd = &*ctx.gd;
    let none = Fixed::default();
    let harv = |l: &[Bld]| -> Fixed { harvesters_by_res(ctx, l).values().flatten().copied().collect() };
    let (l, label, done) = match kind {
        Strategy::Hub => {
            let (l0, what) = swap_hub(ctx, start, tiles, launch, variant)?;
            let f = fortress_of(ctx, &l0)?;
            let fixed: Fixed = std::iter::once(f).chain(sites_of(&l0).into_iter().filter(|&s| in_range(gd, &l0[f], &l0[s]))).collect();
            let (l1, _, _) = swap_pack(ctx, &l0, tiles, &fixed);
            let (l2, nw) = wall_tiles(ctx, &l1, tiles, &fixed, None);
            let fx: Fixed = fixed.union(&harv(&l2)).copied().collect();
            let (l3, done) = place_by_table(ctx, &l2, tiles, base, launch, tab, &fx, None, &[], 8);
            (l3, format!("Fortress hub {}: {}, tiles packed by swaps, {} tiles onto the bounce area's wall", variant, what, nw), done)
        }
        Strategy::Pocket => {
            if !start.iter().any(|b| b.ty == "kGoldMine" && !b.planned) {
                return None;
            }
            let (l1, _, _) = swap_pack(ctx, start, tiles, &none);
            let hs = harv(&l1);
            let (l2, mut done) = place_by_table(ctx, &l1, tiles, base, launch, tab, &hs, Some(&["kGoldMine"]), &[("kGoldMine", "pocket")], 8);
            let mines: Fixed = (0..l2.len()).filter(|&i| l2[i].ty == "kGoldMine").collect();
            let fx: Fixed = hs.union(&mines).copied().collect();
            let (l3, d2) = place_by_table(ctx, &l2, tiles, base, launch, tab, &fx, None, &[], 8);
            done.extend(d2);
            (l3, "Gold Mine pocket".to_string(), done)
        }
        Strategy::Stone => {
            let (l1, _, _) = swap_pack(ctx, start, tiles, &none);
            let stone = Some(crate::economy::res_idx(Some("kStone")));
            let (l2, nw) = wall_tiles(ctx, &l1, tiles, &none, stone);
            let hs = harv(&l2);
            let (l3, done) = place_by_table(ctx, &l2, tiles, base, launch, tab, &hs, None, &[], 8);
            (l3, format!("compact stone, {} boulders onto the bounce area's wall", nw), done)
        }
        Strategy::Zone => {
            let (l, _, what) = crate::zones::zone_start(ctx, start, tiles, launch, variant)?;
            (l, what, vec![])
        }
        Strategy::Funnel => {
            let (l, _, what) = crate::zones::funnel_start(ctx, start, tiles, launch, variant)?;
            (l, what, vec![])
        }
        Strategy::TopFree | Strategy::WellFort | Strategy::Gap => {
            let (l, _, what) = zoned_start(ctx, start, tiles, base, launch, kind, variant)?;
            (l, what, vec![])
        }
        Strategy::Table => {
            let (l1, done) = place_by_table(ctx, start, tiles, base, launch, tab, &none, None, &[], 8);
            let (l2, _, _) = swap_pack(ctx, &l1, tiles, &none);
            let (l3, _) = wall_tiles(ctx, &l2, tiles, &none, None);
            (l3, "piece table".to_string(), done)
        }
    };
    if !is_valid(gd, &l, tiles) {
        return None;
    }
    let ids = |v: &[Bld]| {
        let mut x: Vec<(i64, String)> = v.iter().map(|b| (b.id, b.ty.clone())).collect();
        x.sort();
        x
    };
    if ids(&l) != ids(start) {
        return None;
    }
    let text = if done.is_empty() { String::new() } else { format!("; {} pieces placed by the table", done.len()) };
    Some((l, format!("strategy {}{}", label, text)))
}

/// Each seed's start (the hook for the search loop): seed k takes ROTATION[k % 6] (Fortress hub, Gold Mine pocket,
/// compact stone, piece table, the save, a random layout by swaps); the k-th seed of a strategy takes variant k
/// (the Fortress hub's next spot). The piece-value table is measured once, for `table_ms`, before the first
/// strategy start. A strategy that does not fit falls back to the save. The launch is the run's: the loop's launch
/// moves (and its launch rules) tune it from there.
#[allow(clippy::too_many_arguments)]
pub fn seed_starts(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, seeds: &[u32], table_ms: f64, table_trials: usize, log: &mut dyn FnMut(String)) -> Vec<SeedStart> {
    let gd = &*ctx.gd;
    let mut tab: Option<PieceTable> = None;
    let mut nvar: FxHashMap<&'static str, usize> = FxHashMap::default();
    let mut out = Vec::new();
    for (k, &seed) in seeds.iter().enumerate() {
        let kind = ROTATION[k % ROTATION.len()];
        let save = || SeedStart { seed, layout: start.to_vec(), launch: launch.clone(), origin: "the save".into() };
        let ss = match kind {
            StartKind::Save => save(),
            StartKind::Random => SeedStart {
                seed,
                layout: shuffled(gd, start, tiles, seed.wrapping_mul(7919), RANDOM_SWAPS),
                launch: launch.clone(),
                origin: format!("random layout ({} random swaps of the save)", RANDOM_SWAPS),
            },
            StartKind::Strategy(s) => {
                if tab.is_none() {
                    let t = piece_table(ctx, start, tiles, base, launch, table_ms, table_trials, seeds[0], 2);
                    log(format!("piece values: {} spots scored in {:.0} ms on {} (baseline {:.1})", t.evals, t.ms, t.base, t.baseline));
                    tab = Some(t);
                }
                let v = nvar.entry(s.name()).or_insert(0);
                let variant = *v;
                *v += 1;
                match strategy_start(ctx, s, start, tiles, base, launch, tab.as_ref().unwrap(), variant) {
                    Some((l, origin)) => SeedStart { seed, layout: l, launch: launch.clone(), origin },
                    None => {
                        log(format!("seed {}: strategy {} {} does not fit this town; it starts from the save", seed, s.name(), variant));
                        SeedStart { origin: format!("the save (strategy {} did not fit)", s.name()), ..save() }
                    }
                }
            }
        };
        log(format!("seed {} starts from {}", seed, ss.origin));
        out.push(ss);
    }
    out
}

/// One strategy's start at a given variant, as named_starts gives the variant-th seed naming it (the website's search,
/// layout.rs: each search builds only its own start): (layout, launch, origin) or None when it does not fit. The piece
/// table (non-zoned strategies) is measured for `table_ms` with `seed`.
#[allow(clippy::too_many_arguments)]
/// The strategies zones.rs builds (no piece table).
pub fn built_by_zones(s: Strategy) -> bool {
    matches!(s, Strategy::Zone | Strategy::Funnel | Strategy::TopFree | Strategy::WellFort | Strategy::Gap)
}

/// zones.rs's start for a strategy it builds (built_by_zones).
fn zoned_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, s: Strategy, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    match s {
        Strategy::Zone => crate::zones::zone_start(ctx, start, tiles, launch, variant),
        Strategy::Funnel => crate::zones::funnel_start(ctx, start, tiles, launch, variant),
        Strategy::WellFort => crate::zones::wellfort_start(ctx, start, tiles, base, launch, variant),
        Strategy::Gap => crate::zones::gap_start(ctx, start, tiles, base, launch, variant),
        _ => crate::zones::topfree_start(ctx, start, tiles, launch, variant),
    }
}

pub fn named_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, s: Strategy, variant: usize, seed: u32, table_ms: f64) -> Option<(Vec<Bld>, Launch, String)> {
    match s {
        Strategy::Zone | Strategy::Funnel | Strategy::TopFree | Strategy::WellFort | Strategy::Gap => {
            let z = zoned_start(ctx, start, tiles, base, launch, s, variant);
            z.map(|(l, ln, what)| (l, ln, format!("strategy {}", what)))
        }
        _ => {
            let tab = piece_table(ctx, start, tiles, base, launch, table_ms, 0, seed, 2);
            strategy_start(ctx, s, start, tiles, base, launch, &tab, variant).map(|(l, o)| (l, launch.clone(), o))
        }
    }
}

/// The strategy a request names for one seed (bxp anneal's per-seed `"strategy"`): hub, pocket, stone, table.
pub fn strategy_named(name: &str) -> Option<Strategy> {
    match name {
        "hub" => Some(Strategy::Hub),
        "pocket" => Some(Strategy::Pocket),
        "stone" => Some(Strategy::Stone),
        "table" => Some(Strategy::Table),
        "zone" => Some(Strategy::Zone),
        "funnel" => Some(Strategy::Funnel),
        "topfree" => Some(Strategy::TopFree),
        "wellfort" => Some(Strategy::WellFort),
        "gap" => Some(Strategy::Gap),
        _ => None,
    }
}

/// Starts for seeds that each name their strategy (layout.py's default path asks for Fortress hubs this way, the
/// other seeds keeping layout.py's own starts): the k-th seed naming a strategy takes its variant k, unless `given`
/// names that seed's own (layout.py --chain: one seed of a longer list takes the variant it has there); the piece table
/// is measured once, for `table_ms`, before the first. None for a seed whose strategy does not fit this town (its
/// search then starts from the request's start) and the log says why.
#[allow(clippy::too_many_arguments)]
pub fn named_starts(
    ctx: &ScoreCtx,
    start: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    launch: &Launch,
    kinds: &[(u32, Strategy)],
    given: &[(u32, usize)],
    table_seed: Option<u32>,
    table_ms: f64,
    table_trials: usize,
    log: &mut dyn FnMut(String),
) -> Vec<Option<SeedStart>> {
    let mut tab: Option<PieceTable> = None;
    let mut nvar: FxHashMap<&'static str, usize> = FxHashMap::default();
    let mut out = Vec::new();
    for &(seed, s) in kinds {
        if built_by_zones(s) {
            let v = nvar.entry(s.name()).or_insert(0);
            let variant = given.iter().find(|g| g.0 == seed).map_or(*v, |g| g.1);
            *v += 1;
            let z = zoned_start(ctx, start, tiles, base, launch, s, variant);
            match z {
                Some((l, ln, what)) => {
                    let origin = format!("strategy {}", what);
                    log(format!("seed {} starts from {}", seed, origin));
                    out.push(Some(SeedStart { seed, layout: l, launch: ln, origin }));
                }
                None => {
                    log(format!("seed {}: strategy {} {} does not fit this town; it starts from the request's start", seed, s.name(), variant));
                    out.push(None);
                }
            }
            continue;
        }
        if tab.is_none() {
            // the table is measured once, with the first seed needing it; `table_seed` names that seed when this request
            // holds only part of the list (layout.py --chain)
            let t = piece_table(ctx, start, tiles, base, launch, table_ms, table_trials, table_seed.unwrap_or(seed), 2);
            log(format!("piece values: {} spots scored in {:.0} ms on {} (baseline {:.1})", t.evals, t.ms, t.base, t.baseline));
            tab = Some(t);
        }
        let v = nvar.entry(s.name()).or_insert(0);
        let variant = given.iter().find(|g| g.0 == seed).map_or(*v, |g| g.1);
        *v += 1;
        match strategy_start(ctx, s, start, tiles, base, launch, tab.as_ref().unwrap(), variant) {
            Some((l, origin)) => {
                log(format!("seed {} starts from {}", seed, origin));
                out.push(Some(SeedStart { seed, layout: l, launch: launch.clone(), origin }));
            }
            None => {
                log(format!("seed {}: strategy {} {} does not fit this town; it starts from the request's start", seed, s.name(), variant));
                out.push(None);
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::economy::Goal;
    use crate::harvest::AimMode;
    use crate::layout::{ctx_for, ScoreOpts};
    use crate::score::build_start;
    use crate::town::Town;
    use std::path::PathBuf;
    use std::sync::Arc;

    fn repo() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
    }

    fn setup(save: &str) -> Option<(ScoreCtx, crate::score::Start)> {
        let gp = repo().join("web/app/src/data/gamedata.json");
        let sp = repo().join(save);
        if !gp.exists() || !sp.exists() {
            eprintln!("note: {} or {} missing; seeds tests skipped", gp.display(), sp.display());
            return None;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap()).unwrap());
        let o = ScoreOpts {
            aim: Some(AimMode::Scripted),
            harvests_per_hour: Some(1.69),
            goal: Some(Goal::Build),
            site_min_bp: Some(8.0),
            ..Default::default()
        };
        let ctx = ctx_for(gd, town, &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        Some((ctx, st))
    }

    fn ids(l: &[Bld]) -> Vec<(i64, String)> {
        let mut v: Vec<(i64, String)> = l.iter().map(|b| (b.id, b.ty.clone())).collect();
        v.sort();
        v
    }

    #[test]
    fn swap_and_region_keep_a_valid_layout() {
        let Some((ctx, st)) = setup("data/fixtures/save-3dec-0230.json") else { return };
        let gd = &*ctx.gd;
        let mut l = st.start.clone();
        assert!(is_valid(gd, &l, &st.tiles));
        let n = l.len();
        let mut ok = 0;
        for i in 0..n {
            let j = (i * 7 + 3) % n;
            let before = l.clone();
            if swap(gd, &mut l, i, j, &st.tiles) {
                ok += 1;
                assert!(is_valid(gd, &l, &st.tiles), "swap {} {} left an invalid layout", i, j);
            } else {
                assert_eq!(l, before, "a failed swap changed the layout");
            }
        }
        assert!(ok > 0);
        assert_eq!(ids(&l), ids(&st.start));
    }

    #[test]
    fn full_town_builders_02_30() {
        let Some((ctx, st)) = setup("data/fixtures/save-3dec-0230.json") else { return };
        let gd = &*ctx.gd;
        let (tiles, start) = (&st.tiles, &st.start);
        let out0 = tiles_out(&ctx, start).len();
        let (l, _, left) = swap_pack(&ctx, start, tiles, &Fixed::default());
        assert!(is_valid(gd, &l, tiles));
        assert_eq!(ids(&l), ids(start));
        assert!(left <= out0, "swap_pack: tiles out of range {} -> {}", out0, left);
        let (lw, _) = wall_tiles(&ctx, &l, tiles, &Fixed::default(), None);
        assert!(is_valid(gd, &lw, tiles));
        assert_eq!(ids(&lw), ids(start));
        // the hub: every build site in the active Fortress's range (02:30: none of the 3 was)
        let f = fortress_of(&ctx, start).expect("the 02:30 save has an active Iron Fortress");
        let sites: Vec<usize> = sites_of(start).into_iter().filter(|&s| s != f).collect();
        assert!(!sites.is_empty());
        let (hub, _) = swap_hub(&ctx, start, tiles, &ctx.launch, 0).expect("swap_hub fits on the 02:30 save");
        assert!(is_valid(gd, &hub, tiles));
        assert_eq!(ids(&hub), ids(start));
        assert!(sites.iter().all(|&s| in_range(gd, &hub[f], &hub[s])));
    }

    /// fort-hub, 3 Dec: the 14:48 save has 13 build sites (all upgrades) and an Iron Fortress with none in range.
    /// swap_hub used to need every site in range and gave None; now it brings as many as fit (most build points
    /// needed first), and the named "hub" start keeps them in range.
    #[test]
    fn partial_hub_14_48() {
        let Some((ctx, st)) = setup("data/fixtures/save-3dec-1448.json") else { return };
        let gd = &*ctx.gd;
        let (tiles, start) = (&st.tiles, &st.start);
        let f = fortress_of(&ctx, start).expect("the 14:48 save has an active Iron Fortress");
        let sites: Vec<usize> = sites_of(start).into_iter().filter(|&s| s != f).collect();
        assert_eq!(sites.len(), 13);
        let n0 = sites.iter().filter(|&&s| in_range(gd, &start[f], &start[s])).count();
        assert_eq!(n0, 0, "none in range on the save");
        let (hub, what) = swap_hub(&ctx, start, tiles, &ctx.launch, 0).expect("a partial hub fits");
        assert!(is_valid(gd, &hub, tiles));
        assert_eq!(ids(&hub), ids(start));
        let n = sites.iter().filter(|&&s| in_range(gd, &hub[f], &hub[s])).count();
        eprintln!("{what}: {n} of 13 in range");
        assert!(n >= 7, "only {n} of 13 sites in the Fortress's range: {what}");
        // the order: the sites needing the most points first
        let ord = hub_order(&ctx, start, &sites);
        let m = model(&ctx, start, None);
        assert!(ord.windows(2).all(|w| m.bp_left[w[0]] >= m.bp_left[w[1]] || m.site_w[w[0]] > m.site_w[w[1]]));
        let launch = crate::sim::full_launch(&ctx.town, &ctx.launch);
        let mut logs = Vec::new();
        let ns = named_starts(&ctx, start, tiles, &st.base, &launch, &[(2, Strategy::Hub), (3, Strategy::Hub)], &[], None, 1500.0, 0, &mut |m| logs.push(m));
        assert_eq!(ns.len(), 2);
        for s in ns.iter().flatten() {
            assert!(s.origin.starts_with("strategy Fortress hub"), "{}", s.origin);
            assert!(is_valid(gd, &s.layout, tiles));
            let k = sites.iter().filter(|&&j| in_range(gd, &s.layout[f], &s.layout[j])).count();
            assert!(k >= 7, "{}: {k} of 13 in range", s.origin);
        }
        assert!(ns[0].is_some(), "{logs:?}");
        // a fixed trial count (layout.py --iters) gives the same hub starts whatever the machine's speed
        let pos = |v: &[Option<SeedStart>]| -> Vec<Vec<[i64; 3]>> { v.iter().flatten().map(|s| s.layout.iter().map(|b| b.pos()).collect()).collect() };
        let a = named_starts(&ctx, start, tiles, &st.base, &launch, &[(2, Strategy::Hub)], &[], None, 1.0, 60, &mut |_| ());
        let b = named_starts(&ctx, start, tiles, &st.base, &launch, &[(2, Strategy::Hub)], &[], None, 1.0e6, 60, &mut |_| ());
        assert_eq!(pos(&a), pos(&b));
        assert!(!pos(&a).is_empty());
    }

    /// setup's context from a save whose JSON `edit` changed first.
    fn setup_edited(save: &str, edit: impl Fn(&mut serde_json::Value)) -> Option<(ScoreCtx, crate::score::Start)> {
        let gp = repo().join("web/app/src/data/gamedata.json");
        let sp = repo().join(save);
        if !gp.exists() || !sp.exists() {
            return None;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let mut v: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap();
        edit(&mut v);
        let town = Arc::new(Town::from_value(v).unwrap());
        let o = ScoreOpts {
            aim: Some(AimMode::Scripted),
            harvests_per_hour: Some(1.69),
            goal: Some(Goal::Build),
            site_min_bp: Some(8.0),
            ..Default::default()
        };
        let ctx = ctx_for(gd, town, &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        Some((ctx, st))
    }

    /// Every object key kPierceWood / kPierceStone removed (the crew's harvest upgrades without piercing).
    fn strip_pierce(v: &mut serde_json::Value) {
        match v {
            serde_json::Value::Object(m) => {
                m.remove("kPierceWood");
                m.remove("kPierceStone");
                m.values_mut().for_each(strip_pierce);
            }
            serde_json::Value::Array(a) => a.iter_mut().for_each(strip_pierce),
            _ => {}
        }
    }

    /// (pierces wood, pierces stone) of the crew the context launches on l (edge_safe's own crew).
    fn piercing(ctx: &ScoreCtx, l: &[Bld]) -> (bool, bool) {
        crew_pierces(ctx, l, &ctx.launch) // the rule's own check: the launched crew and every other character of the town
    }

    fn on_edge(tiles: &Tiles, b: &Bld) -> bool {
        [(1, 0), (-1, 0), (0, 1), (0, -1)].iter().any(|(dx, dy)| !tiles.contains(&tkey(b.x + dx, b.y + dy)))
    }

    /// edge_safe on the fixtures whose crews pierce: it moves exactly min(edge tiles pierced, inner one-cell
    /// non-wood/stone buildings) wood/stone tiles, each swapped with one such building; afterwards no pierced one-cell tile
    /// is on an edge cell unless no inner one-cell building is left; the layout stays valid with the same buildings; a
    /// second call has nothing to do; and a crew without piercing upgrades leaves the layout untouched.
    #[test]
    fn edge_safe_takes_pierced_tiles_off_the_edge() {
        let mut moved_any = 0;
        for save in ["data/fixtures/save-3dec-0230.json", "data/fixtures/save-3dec-1448.json", "data/fixtures/save-3dec-2129.json"] {
            let Some((ctx, st)) = setup(save) else { return };
            let gd = &*ctx.gd;
            let tiles = &st.tiles;
            let start = &st.start;
            let (pw, ps) = piercing(&ctx, start);
            assert!(pw || ps, "{save}: a launched worker pierces (the fixture's crew has kPierceWood / kPierceStone)");
            let res = |b: &Bld| gd.roles(&b.ty).resource.clone();
            let woodstone = |b: &Bld| matches!(res(b).as_deref(), Some("kWood") | Some("kStone"));
            let pierced = |b: &Bld| match res(b).as_deref() {
                Some("kWood") => pw,
                Some("kStone") => ps,
                _ => false,
            };
            let one = |b: &Bld| !b.planned && cells_of(gd, b).len() == 1;
            let at_edge = |l: &[Bld]| l.iter().filter(|b| one(b) && pierced(b) && on_edge(tiles, b)).count();
            let inner = |l: &[Bld]| l.iter().filter(|b| one(b) && !woodstone(b) && !on_edge(tiles, b)).count();
            let (e0, i0) = (at_edge(start), inner(start));
            let mut l = start.clone();
            let n = edge_safe(&ctx, &mut l, tiles, &ctx.launch, &[]);
            eprintln!("{save}: pierce wood {pw} stone {ps}; {e0} pierced tiles on the edge, {i0} inner one-cell buildings; moved {n}");
            assert_eq!(n, e0.min(i0), "{save}: one move per edge tile while an inner building is left");
            let changed: Vec<usize> = (0..l.len()).filter(|&i| (l[i].x, l[i].y) != (start[i].x, start[i].y)).collect();
            assert_eq!(changed.iter().filter(|&&i| woodstone(&start[i])).count(), n, "{save}: the return value is the tiles that moved");
            assert_eq!(changed.len(), 2 * n, "{save}: each tile swapped with one building");
            for &i in &changed {
                assert!(one(&start[i]), "{save}: only one-cell buildings move");
                if woodstone(&start[i]) {
                    assert!(pierced(&start[i]) && on_edge(tiles, &start[i]) && !on_edge(tiles, &l[i]), "{save}: #{} left the edge", start[i].id);
                } else {
                    assert!(!on_edge(tiles, &start[i]), "{save}: its partner #{} came from an inner cell", start[i].id);
                }
            }
            assert!(at_edge(&l) == 0 || inner(&l) == 0, "{save}: {} pierced tiles left on the edge with {} inner buildings free", at_edge(&l), inner(&l));
            assert!(l.iter().zip(start.iter()).all(|(a, b)| a.rot == b.rot && a.id == b.id && a.ty == b.ty));
            let mut pa: Vec<(i64, i64)> = l.iter().map(|b| (b.x, b.y)).collect();
            let mut pb: Vec<(i64, i64)> = start.iter().map(|b| (b.x, b.y)).collect();
            pa.sort();
            pb.sort();
            assert_eq!(pa, pb, "{save}: the same cells occupied");
            assert!(is_valid(gd, &l, tiles), "{save}: edge_safe left an invalid layout");
            assert_eq!(ids(&l), ids(start));
            let again = l.clone();
            assert_eq!(edge_safe(&ctx, &mut l, tiles, &ctx.launch, &[]), 0, "{save}: a second call has nothing to do");
            assert_eq!(l, again);
            moved_any += n;
            // kept buildings (the wedge lock's fixed ones) never move: keep the partners the first call used
            let keep: Vec<usize> = changed.iter().copied().filter(|&i| !woodstone(&start[i])).collect();
            let mut lk = start.clone();
            edge_safe(&ctx, &mut lk, tiles, &ctx.launch, &keep);
            for &i in &keep {
                assert_eq!((lk[i].x, lk[i].y), (start[i].x, start[i].y), "{save}: kept #{} moved", start[i].id);
            }
            assert!(is_valid(gd, &lk, tiles), "{save}: edge_safe with kept buildings left an invalid layout");
            // the same town with no piercing upgrade: nothing to do
            let (ctx0, st0) = setup_edited(save, strip_pierce).unwrap();
            assert_eq!(piercing(&ctx0, &st0.start), (false, false), "{save}: the stripped crew still pierces");
            let mut l0 = st0.start.clone();
            assert_eq!(edge_safe(&ctx0, &mut l0, &st0.tiles, &ctx0.launch, &[]), 0, "{save}: no piercer, no move");
            assert_eq!(l0, st0.start);
        }
        assert!(moved_any > 0, "no fixture had a pierced tile on the edge: the test proves little");
    }

    #[test]
    fn table_and_seed_starts_02_30() {
        let Some((ctx, st)) = setup("data/fixtures/save-3dec-0230.json") else { return };
        let gd = &*ctx.gd;
        let launch = crate::sim::full_launch(&ctx.town, &ctx.launch);
        let tab = piece_table(&ctx, &st.start, &st.tiles, &st.base, &launch, 1500.0, 0, 2, 1);
        assert!(tab.evals > 5, "only {} spots scored", tab.evals);
        let f = fortress_of(&ctx, &st.start).unwrap();
        assert!(tab.kinds[&st.start[f].ty].keys().any(|k| k.starts_with("hub ")), "no hub rows");
        let mut logs = Vec::new();
        let seeds: Vec<u32> = (1..=6).collect();
        let ss = seed_starts(&ctx, &st.start, &st.tiles, &st.base, &launch, &seeds, 1500.0, 0, &mut |m| logs.push(m));
        assert_eq!(ss.len(), 6);
        for s in &ss {
            assert!(is_valid(gd, &s.layout, &st.tiles), "{}: invalid", s.origin);
            assert_eq!(ids(&s.layout), ids(&st.start), "{}: other buildings", s.origin);
        }
        let origins: FxHashSet<&str> = ss.iter().map(|s| s.origin.as_str()).collect();
        assert_eq!(origins.len(), 6, "six seeds, six different starts: {:?}", ss.iter().map(|s| &s.origin).collect::<Vec<_>>());
        assert!(ss[0].origin.starts_with("strategy Fortress hub"), "{}", ss[0].origin);
        let hub = &ss[0].layout;
        assert!(sites_of(hub).iter().filter(|&&s| s != f).all(|&s| in_range(gd, &hub[f], &hub[s])));
    }
}
