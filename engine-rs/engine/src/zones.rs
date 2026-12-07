//! Zoned constructive starts and ruin-and-recreate moves for the layout search (branch `zones`, 3 Dec; the research:
//! notes/search-research-zones.md).
//!
//! The search anchors on the player's current layout and moves one or two buildings at a time. The community's best
//! layouts (Phoenicys, Zarcos, apo: notes/pro-layouts.md) are zoned instead: a resource field (each harvester with its
//! tiles packed into its reach), a compact bounce area at the launch, and every building whose bounce does nothing
//! packed into one block to the side. Two things here, both hypotheses the regression benchmark judges
//! (tools/bench_towns.py):
//!
//! - `zone_start`: a start built from scratch for the save's own buildings and plots. The Iron Fortress stands in the
//!   bottom rows over the launch lane (row 0 under it holds wheat, which does not bounce, so the launch's first hit is
//!   the Fortress and the aim preview is not red), its build sites round it, the Haunted House / Monastery / staffed
//!   Gold Mines beside it; harvesters on a lattice next to the inert block with their tiles nearest them; the tiles no
//!   harvester reaches round the lane (they are collected by bounces); the aura sources (Mansion, Captain's Quarters,
//!   Veteran's Hut) at the inert block's centre with the inert buildings packed round them. Variants: the block in
//!   one of the four corners, along the top or down one side, the lane opposite it.
//! - `ruin_move` / `block_move` (search.rs, AnnealOpts.ruin): ruin and recreate (Schrimpf et al. 2000; Misevicius,
//!   GECCO 2003): lift every building touching a random rectangle and put them back greedily by role; or move a
//!   connected group of inert buildings as one piece, the buildings it lands on taking the cells it left. Each is one
//!   trial move of the annealing loop, accepted or rejected by its usual rule.

use crate::decode::TILE;
use crate::economy::needs_bp;
use crate::gamedata::{Aura, GameData};
use crate::geometry::{cells_of, in_range, is_valid, tkey, tx, ty, Bld, Tiles};
use crate::rng::Rng;
use crate::score::{model, ScoreCtx};
use crate::seeds::{fortress_of, harvesters_by_res};
use crate::town::Launch;
use rustc_hash::{FxHashMap, FxHashSet};

/// What a building is for, as the zones see it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum Role {
    /// The active Iron Fortress (its bounces give build points to every site in its range).
    Fortress,
    /// A build site (scaffold or upgrade in progress): wants the Fortress's range.
    Site,
    /// A bounce that does something early in the harvest: active Haunted House / Monastery, a staffed Gold Mine, a
    /// launch-lane house.
    Lane,
    /// A workstation or harvesting house that drains tiles in its range.
    Harvester,
    /// A resource tile (wheat field, forest, boulder, slab).
    Tile,
    /// A regrowth booster (Villa, Rocky Hill, ...): near its resource.
    Booster,
    /// An aura source (house XP, stat, any building): the inert block's centre.
    AuraSrc,
    /// Its bounce does nothing (economy BModel.inert).
    Inert,
}

impl Role {
    fn prio(self) -> u8 {
        match self {
            Role::Fortress => 0,
            Role::AuraSrc => 1,
            Role::Lane => 2,
            Role::Site => 3,
            Role::Harvester => 4,
            Role::Booster => 5,
            Role::Inert => 6,
            Role::Tile => 7,
        }
    }
    pub fn name(self) -> &'static str {
        match self {
            Role::Fortress => "fortress",
            Role::Site => "site",
            Role::Lane => "lane",
            Role::Harvester => "harvester",
            Role::Tile => "tile",
            Role::Booster => "booster",
            Role::AuraSrc => "aura",
            Role::Inert => "inert",
        }
    }
    /// Packed in the inert block.
    pub fn blocky(self) -> bool {
        matches!(self, Role::Inert | Role::AuraSrc)
    }
}

/// Each building's role, and for each tile the harvesters of its resource (the best first).
#[derive(Clone, Debug)]
pub struct Roles {
    pub role: Vec<Role>,
    pub harv_of: Vec<Vec<usize>>,
    /// Per booster: the harvesters of the resource it boosts (empty: none).
    pub boost_of: Vec<Vec<usize>>,
    pub fort: Option<usize>,
}

/// The roles of l's buildings (planned ones by their type and state, as the built).
pub fn classify(ctx: &ScoreCtx, l: &[Bld]) -> Roles {
    let gd = &*ctx.gd;
    let m = model(ctx, l, None);
    let fort = fortress_of(ctx, l);
    let hb = harvesters_by_res(ctx, l);
    let hset: FxHashSet<usize> = hb.values().flatten().copied().collect();
    let mut role = Vec::with_capacity(l.len());
    let mut harv_of = vec![Vec::new(); l.len()];
    let mut boost_of = vec![Vec::new(); l.len()];
    for (i, b) in l.iter().enumerate() {
        let bm = &m.b[i];
        let ro = gd.roles(&b.ty);
        let r = if Some(i) == fort {
            Role::Fortress
        } else if needs_bp(&b.state) {
            Role::Site
        } else if hset.contains(&i) {
            Role::Harvester
        } else if let Some(t) = bm.tile {
            harv_of[i] = hb.get(&t.0).cloned().unwrap_or_default();
            Role::Tile
        } else if !bm.inert {
            Role::Lane
        } else if let Some(bo) = bm.boost {
            boost_of[i] = hb.get(&bo.0).cloned().unwrap_or_default();
            Role::Booster
        } else if matches!(ro.aura, Some(Aura::House | Aura::Stat | Aura::Any)) {
            Role::AuraSrc
        } else {
            Role::Inert
        };
        if r != Role::Tile {
            if let Some(t) = bm.tile {
                harv_of[i] = hb.get(&t.0).cloned().unwrap_or_default();
            }
        }
        role.push(r);
    }
    Roles { role, harv_of, boost_of, fort }
}

// ---------------------------------------------------------------- placement helpers

/// Bounding box of the owned tiles: (x0, y0, x1, y1).
pub fn bbox(tiles: &Tiles) -> (i64, i64, i64, i64) {
    let (mut x0, mut y0, mut x1, mut y1) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
    for &k in tiles {
        x0 = x0.min(tx(k));
        x1 = x1.max(tx(k));
        y0 = y0.min(ty(k));
        y1 = y1.max(ty(k));
    }
    (x0, y0, x1, y1)
}

/// Centre of b's footprint rectangle in tile units.
fn ctile(gd: &GameData, b: &Bld) -> (f64, f64) {
    let f = gd.footprint(&b.ty, b.rot);
    (b.x as f64 + (f.w - 1) as f64 / 2.0, b.y as f64 + (f.h - 1) as f64 / 2.0)
}

fn area(gd: &GameData, b: &Bld) -> usize {
    gd.footprint(&b.ty, b.rot).cells.len()
}

/// Share of the cells round b's footprint that are walls or taken (packs buildings against each other).
fn contact(gd: &GameData, b: &Bld, tiles: &Tiles, occ: &FxHashSet<i64>) -> f64 {
    let cells: FxHashSet<i64> = cells_of(gd, b).into_iter().map(|(x, y)| tkey(x, y)).collect();
    let (mut n, mut c) = (0usize, 0usize);
    for &k in &cells {
        let (x, y) = (tx(k), ty(k));
        for nk in [tkey(x + 1, y), tkey(x - 1, y), tkey(x, y + 1), tkey(x, y - 1)] {
            if cells.contains(&nk) {
                continue;
            }
            n += 1;
            if !tiles.contains(&nk) || occ.contains(&nk) {
                c += 1;
            }
        }
    }
    if n == 0 {
        0.0
    } else {
        c as f64 / n as f64
    }
}

/// What one building wants: a target point (tile units), a hard minimum row, and an anchor it should be in range of
/// (anchor, true: in range of the anchor; the anchor's own range) or be in range of (false: the building's own range
/// over the anchor).
struct Want {
    target: (f64, f64),
    min_y: i64,
    /// buildings b should be in range of (b a tile or site: the harvester's / Fortress's range over b)
    in_range_of: Vec<usize>,
}

/// The spot for l[i] among the free owned cells: (x, y, rot), cheapest by distance to the target, a big bonus when in
/// range of one of `in_range_of` (placed buildings), a small one for contact (packing).
fn best_spot(gd: &GameData, l: &[Bld], i: usize, w: &Want, tiles: &Tiles, occ: &FxHashSet<i64>, placed: &[bool], axes: &(Vec<i64>, Vec<i64>)) -> Option<[i64; 3]> {
    let mut q = l[i].clone();
    let mut best: Option<(f64, [i64; 3])> = None;
    let anchors: Vec<&Bld> = w.in_range_of.iter().filter(|&&a| placed[a]).map(|&a| &l[a]).collect();
    for &rot in &gd.def(&q.ty).distinct {
        let f = gd.footprint(&q.ty, rot);
        for &y in &axes.1 {
            if y < w.min_y {
                continue;
            }
            for &x in &axes.0 {
                // cheap rejection on distance before the cell checks
                let (cx, cy) = (x as f64 + (f.w - 1) as f64 / 2.0, y as f64 + (f.h - 1) as f64 / 2.0);
                let d = ((cx - w.target.0).powi(2) + (cy - w.target.1).powi(2)).sqrt();
                if let Some((bc, _)) = best {
                    if d - 1.5 - 1000.0 * (!anchors.is_empty()) as i32 as f64 > bc {
                        continue;
                    }
                }
                if !f.cells.iter().all(|&(a, c)| {
                    let k = tkey(x + a, y + c);
                    tiles.contains(&k) && !occ.contains(&k)
                }) {
                    continue;
                }
                q.x = x;
                q.y = y;
                q.rot = rot;
                let mut cost = d - 1.5 * contact(gd, &q, tiles, occ);
                if !anchors.is_empty() && anchors.iter().any(|a| in_range(gd, a, &q)) {
                    cost -= 1000.0;
                }
                if best.map(|(bc, _)| cost < bc).unwrap_or(true) {
                    best = Some((cost, [x, y, rot]));
                }
            }
        }
    }
    best.map(|b| b.1)
}

fn occupy(gd: &GameData, b: &Bld, occ: &mut FxHashSet<i64>) {
    for (x, y) in cells_of(gd, b) {
        occ.insert(tkey(x, y));
    }
}

// ---------------------------------------------------------------- the zoned start

/// Zoned start variants (the maintainer's 17:47 variant, 3 Dec: the inert buildings in one block bottom right, check -4,492
/// against the search's -18,245): the inert block in the bottom-right / bottom-left corner (0, 1), the top-left /
/// top-right corner (2, 3), along the top (4), down the right / left side (5, 6), a narrow bottom-right block (7);
/// 8, 9: bottom right / left with the Gold Mines as the launcher (Drake Ravenwolf's Regal layout: the workers reach top
/// speed on the mines' first bounces, then run a builder alley of sites round the Fortress).
pub const ZONE_VARIANTS: usize = 10;

/// The plan of one variant (tile units).
#[derive(Clone, Debug)]
pub struct ZonePlan {
    /// The inert block's rectangle (x0, y0, x1, y1) and centre.
    pub rect: (i64, i64, i64, i64),
    pub block: (f64, f64),
    /// Slots along the block's side facing the field, the launcher's first: the Fortress (or the Gold Mines), then
    /// the Haunted House, Monastery, staffed Gold Mines.
    pub front: Vec<(f64, f64)>,
    /// The launch column (row 0 there holds wheat).
    pub launch_col: f64,
    /// The block is right of the launch (aim up and left) / left of it (up and right) / above it.
    pub aim_deg: f64,
    /// The Gold Mines are the launcher (first hit, over row-0 wheat); the Fortress stands beside them.
    pub mines: bool,
    /// A lane pocket (lane_plan): the front stands side by side along row 1 over wheat in row 0, the launch at its end.
    pub lane: bool,
    pub what: String,
}

pub fn zone_plan(gd: &GameData, l: &[Bld], roles: &Roles, tiles: &Tiles, variant: usize) -> ZonePlan {
    let (x0, y0, x1, y1) = bbox(tiles);
    let (w, h) = ((x1 - x0 + 1) as f64, (y1 - y0 + 1) as f64);
    let a: f64 = l.iter().enumerate().filter(|(i, _)| roles.role[*i].blocky()).map(|(_, b)| area(gd, b) as f64).sum();
    let v = variant % ZONE_VARIANTS;
    // a corner block: as wide as its area's root but at most half the town (the maintainer's: 8 of 16 columns); 7: a third
    let cap = if v == 7 { (w / 3.0).ceil() } else { (w / 2.0).ceil() };
    let bw = (a.sqrt().ceil().min(cap).max(1.0)) as i64;
    let bh = ((a / bw as f64).ceil().min(h)) as i64;
    let sw = ((a / h).ceil().min(w)) as i64; // a side strip's width
    let th = ((a / w).ceil().min(h)) as i64; // a top band's height
    let (rect, kind) = match v {
        0 | 7 | 8 => ((x1 - bw + 1, y0, x1, y0 + bh - 1), "bottom right"),
        1 | 9 => ((x0, y0, x0 + bw - 1, y0 + bh - 1), "bottom left"),
        2 => ((x0, y1 - bh + 1, x0 + bw - 1, y1), "top left"),
        3 => ((x1 - bw + 1, y1 - bh + 1, x1, y1), "top right"),
        4 => ((x0, y1 - th + 1, x1, y1), "along the top"),
        5 => ((x1 - sw + 1, y0, x1, y1), "down the right side"),
        _ => ((x0, y0, x0 + sw - 1, y1), "down the left side"),
    };
    let block = ((rect.0 + rect.2) as f64 / 2.0, (rect.1 + rect.3) as f64 / 2.0);
    let right_side = rect.2 == x1 && rect.0 > x0;
    let left_side = rect.0 == x0 && rect.2 < x1;
    let bottom = rect.1 == y0;
    let mut front = Vec::new();
    let (launch_col, aim_deg);
    if bottom && (right_side || left_side) {
        // a column of slots up the block's field side, from row 1
        let fx = if right_side { rect.0 as f64 - 1.5 } else { rect.2 as f64 + 1.5 };
        for k in 0..8 {
            front.push((fx, y0 as f64 + 2.0 + 3.0 * k as f64));
        }
        launch_col = fx;
        aim_deg = if right_side { 105.0 } else { 75.0 };
    } else {
        // a row of slots under the block, from its middle outwards
        let fy = rect.1 as f64 - 1.5;
        for k in 0..8usize {
            let d = 3.0 * k.div_ceil(2) as f64 * if k % 2 == 0 { 1.0 } else { -1.0 };
            front.push((block.0 + d, fy));
        }
        launch_col = block.0;
        aim_deg = 80.0;
    }
    let launch_col = launch_col.round().max(x0 as f64 + 1.0).min(x1 as f64 - 1.0);
    let mines = v >= 8;
    let what = format!("inert block {} ({}x{}){}, launch at column {}", kind, rect.2 - rect.0 + 1, rect.3 - rect.1 + 1,
        if mines { ", Gold Mines as the launcher" } else { "" }, launch_col);
    ZonePlan { rect, block, front, launch_col, aim_deg, mines, lane: false, what }
}

/// LANE POCKET starts (optimal, 7 Dec; 6 Dec: "3 buildings trap the worker in a single block ... it would
/// bounce for 17 s and leave at max speed", and with the Iron Fortress and the statues round that pocket "the build
/// points come almost free"). The mechanics, from BaseMgr.MoveBalls: every bounce adds 0.2 speed up to 100, whatever it
/// bounces on, so a worker is at top speed after about 465 bounces, and how long that takes is the distance between
/// bounces alone: 13.5 s x the leg in world units from 6.7 units/s. Between the floor (y -0.5) and the underside of a
/// building standing on row 1 (y 0.5625) the leg is 1.06, 14 s, and while the walls are ordinary buildings every worker
/// repeats the first one's path, 0.3 s apart, on every harvest whatever the tiles hold. The start: the zoned start with
/// its inert block bottom left (even variants) or bottom right (odd), the front (the Iron Fortress first, then the
/// Haunted House, Monastery and staffed Gold Mines) side by side along row 1 from the block outwards as the lane's
/// ceiling, wheat under all of it (no bounce), the launch under the Fortress's near end, aimed 2 degrees (variants 0, 1)
/// or 1 degree (2, 3) off straight up so the worker drifts along the ceiling one bounce at a time: the Fortress's hits
/// build the sites in its range, the mines and the Monastery take their capped hits, and the worker leaves the far end
/// at speed. On his 7 Dec town the workers of the search's pick reached top speed at a median of 29 s of 83.
pub const LANE_VARIANTS: usize = 4;

pub fn lane_plan(gd: &GameData, l: &[Bld], roles: &Roles, tiles: &Tiles, variant: usize) -> ZonePlan {
    let v = variant % LANE_VARIANTS;
    let right = v % 2 == 0; // the lane runs right from a block bottom left, else left from one bottom right
    let mut p = zone_plan(gd, l, roles, tiles, if right { 1 } else { 0 });
    let (x0, y0, x1, _) = bbox(tiles);
    let dir = if right { 1.0 } else { -1.0 };
    let fx0 = if right { p.rect.2 as f64 + 2.0 } else { p.rect.0 as f64 - 2.0 };
    p.front = (0..8).map(|k| (fx0 + 3.0 * k as f64 * dir, y0 as f64 + 2.0)).collect();
    p.launch_col = (fx0 - dir).round().max(x0 as f64 + 1.0).min(x1 as f64 - 1.0);
    let off = if v < 2 { 2.0 } else { 1.0 };
    p.aim_deg = 90.0 - off * dir;
    p.mines = false;
    p.lane = true;
    p.what = format!("lane pocket {}: the Fortress, Haunted House, Monastery and Gold Mines as the ceiling of a wheat lane along row 1, {} from the inert block, launch at column {} aimed {} deg",
        variant, if right { "right" } else { "left" }, p.launch_col, p.aim_deg);
    p
}

/// A lane-pocket start (lane_plan). None when the buildings do not all fit.
pub fn lane_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, launch: &Launch, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    let roles = classify(ctx, start);
    let plan = lane_plan(&ctx.gd, start, &roles, tiles, variant);
    let what = plan.what.clone();
    zone_layout(ctx, start, tiles, launch, &roles, plan).map(|(l, ln)| (l, ln, what))
}

/// A zoned start for `start`'s buildings on `tiles` (see the module text). None when they do not all fit.
/// Returns (layout, launch, origin text).
pub fn zone_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, launch: &Launch, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    let roles = classify(ctx, start);
    let plan = zone_plan(&ctx.gd, start, &roles, tiles, variant);
    let what = format!("zoned {}: {}", variant, plan.what);
    zone_layout(ctx, start, tiles, launch, &roles, plan).map(|(l, ln)| (l, ln, what))
}

/// The layout and launch of a zone plan (zone_start, lane_start). None when the buildings do not all fit.
fn zone_layout(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, launch: &Launch, roles: &Roles, plan: ZonePlan) -> Option<(Vec<Bld>, Launch)> {
    let gd = &*ctx.gd;
    let (x0, y0, x1, y1) = bbox(tiles);
    let mut xs: Vec<i64> = tiles.iter().map(|&k| tx(k)).collect();
    let mut ys: Vec<i64> = tiles.iter().map(|&k| ty(k)).collect();
    xs.sort_unstable();
    xs.dedup();
    ys.sort_unstable();
    ys.dedup();
    let axes = (xs, ys);
    let n = start.len();
    let mut l = start.to_vec();
    let mut placed = vec![false; n];
    let mut occ: FxHashSet<i64> = FxHashSet::default();
    let launch_pt = (plan.launch_col, y0 as f64);
    // the front: the launcher (the Gold Mines on variants 8, 9, else the Fortress), then the lane buildings
    let mines: Vec<usize> = if plan.mines { (0..n).filter(|&i| start[i].ty == "kGoldMine").collect() } else { vec![] };
    let mut front_users: Vec<usize> = mines.clone();
    front_users.extend(roles.fort);
    front_users.extend((0..n).filter(|&i| roles.role[i] == Role::Lane && !mines.contains(&i)));
    // harvester fields on a lattice over the field (outside the block), farthest from the launch first: the tiles they
    // drain need no bounces, the bounce-only tiles take the cells round the launch
    let (rx0, ry0, rx1, ry1) = plan.rect;
    let mut lattice: Vec<(f64, f64)> = Vec::new();
    let mut yy = y0 + 2;
    while yy <= y1 - 1 {
        let mut xx = x0 + 2;
        while xx <= x1 - 1 {
            let inside = xx >= rx0 - 2 && xx <= rx1 + 2 && yy >= ry0 - 2 && yy <= ry1 + 2;
            if !inside {
                lattice.push((xx as f64 + 0.5, yy as f64 + 0.5));
            }
            xx += 6;
        }
        yy += 6;
    }
    let ld = |p: (f64, f64)| ((p.0 - launch_pt.0).powi(2) + (p.1 - launch_pt.1).powi(2)).sqrt();
    lattice.sort_by(|a, b| ld(*b).partial_cmp(&ld(*a)).unwrap().then(a.partial_cmp(b).unwrap()));
    let harvesters: Vec<usize> = (0..n).filter(|&i| roles.role[i] == Role::Harvester || (roles.role[i] == Role::Site && start_is_harvester(ctx, start, i))).collect();
    let mut htarget: FxHashMap<usize, (f64, f64)> = FxHashMap::default();
    for (k, &h) in harvesters.iter().enumerate() {
        if roles.role[h] == Role::Site {
            continue; // an upgrading harvester stands with the sites
        }
        let p = if lattice.is_empty() { plan.block } else { lattice[k % lattice.len()] };
        htarget.insert(h, p);
    }
    let bounce_pt = (plan.launch_col, y0 as f64 + 3.0);
    let fort_pt = roles.fort.and_then(|f| front_users.iter().position(|&u| u == f))
        .map(|k| plan.front[(k - mines.len() + usize::from(!mines.is_empty())).min(plan.front.len() - 1)]);
    let want = |i: usize| -> Want {
        let none = Want { target: bounce_pt, min_y: i64::MIN, in_range_of: vec![] };
        if let Some(k) = front_users.iter().position(|&u| u == i) {
            // never in the launch row: a bouncing building there walls the launcher (pick, 19:40: a Haunted House in
            // row 0 cost -117k). The Gold Mines of variants 8, 9 share the first slot as one cluster (2 wide).
            let nm = mines.len();
            let target = if k < nm {
                let p = plan.front[0];
                (p.0 + 2.0 * (k % 2) as f64 * if plan.aim_deg > 90.0 { -1.0 } else { 1.0 }, p.1 - 0.5 + 2.0 * (k / 2) as f64)
            } else {
                plan.front[(k - nm + usize::from(nm > 0)).min(plan.front.len() - 1)]
            };
            return Want { target, min_y: y0 + 1, in_range_of: vec![] };
        }
        match roles.role[i] {
            Role::Site => Want { target: fort_pt.unwrap_or(plan.front[0]), min_y: y0 + 1, in_range_of: roles.fort.into_iter().collect() },
            Role::Harvester => Want { target: *htarget.get(&i).unwrap_or(&plan.block), ..none },
            Role::Tile => {
                let hs = &roles.harv_of[i];
                match hs.first() {
                    Some(&h) => Want { target: htarget.get(&h).copied().or(fort_pt).unwrap_or(bounce_pt), min_y: i64::MIN, in_range_of: hs.clone() },
                    None => none,
                }
            }
            Role::Booster => match roles.boost_of[i].first() {
                Some(&h) => Want { target: htarget.get(&h).copied().unwrap_or(bounce_pt), ..none },
                None => none,
            },
            Role::AuraSrc | Role::Inert => Want { target: plan.block, ..none },
            Role::Fortress | Role::Lane => none,
        }
    };
    let mut order: Vec<usize> = (0..n).collect();
    order.sort_by_key(|&i| {
        // the front in its order, then the aura sources, then everything by size (largest first), the roles in turn
        let phase = match front_users.iter().position(|&u| u == i) {
            Some(k) => k as i64 - 100,
            None if roles.role[i] == Role::AuraSrc => 0,
            None => 1,
        };
        (phase, std::cmp::Reverse(area(gd, &start[i])), roles.role[i].prio(), i)
    });
    // row 0 under the launch: wheat (no bounce), so the launch's first hit is the launcher and the preview is not red
    let wheat: Vec<usize> = (0..n).filter(|&i| roles.role[i] == Role::Tile && !crate::geometry::bounces(gd, &start[i].ty)).collect();
    let mut wheat_q: std::collections::VecDeque<usize> = wheat.into_iter().collect();
    let mut launcher_x: Option<f64> = None;
    let mut put_wheat = |l: &mut Vec<Bld>, occ: &mut FxHashSet<i64>, placed: &mut Vec<bool>, xa: i64, xb: i64| {
        for x in xa..=xb {
            let k = tkey(x, y0);
            if !tiles.contains(&k) || occ.contains(&k) {
                continue;
            }
            let Some(wi) = wheat_q.pop_front() else { break };
            l[wi].x = x;
            l[wi].y = y0;
            l[wi].rot = gd.def(&l[wi].ty).distinct[0];
            if cells_of(gd, &l[wi]).iter().all(|&(a, c)| tiles.contains(&tkey(a, c)) && !occ.contains(&tkey(a, c))) {
                occupy(gd, &l[wi], occ);
                placed[wi] = true;
            } else {
                wheat_q.push_front(wi);
            }
        }
    };
    if plan.front[0].1 > y0 as f64 + 3.0 {
        // the launcher stands high (a top block): wheat under the launch column itself, first
        let c = plan.launch_col as i64;
        put_wheat(&mut l, &mut occ, &mut placed, c - 1, c + 1);
    }
    for &i in &order {
        if placed[i] {
            continue;
        }
        let w = want(i);
        let p = best_spot(gd, &l, i, &w, tiles, &occ, &placed, &axes)?;
        l[i].x = p[0];
        l[i].y = p[1];
        l[i].rot = p[2];
        occupy(gd, &l[i], &mut occ);
        placed[i] = true;
        if front_users.first() == Some(&i) {
            let f = gd.footprint(&l[i].ty, l[i].rot);
            if l[i].y <= y0 + 2 {
                // a lane pocket launches under the launcher's near end (the worker drifts along the whole ceiling)
                launcher_x = Some(if !plan.lane { ctile(gd, &l[i]).0 } else if plan.aim_deg < 90.0 { l[i].x as f64 } else { (l[i].x + f.w - 1) as f64 });
                let (xa, xb) = (l[i].x - 1, l[i].x + f.w);
                put_wheat(&mut l, &mut occ, &mut placed, xa, xb);
            }
        } else if plan.lane && front_users.contains(&i) && l[i].y <= y0 + 2 {
            // the lane's ceiling: wheat under every building of the front
            let f = gd.footprint(&l[i].ty, l[i].rot);
            let (xa, xb) = (l[i].x - 1, l[i].x + f.w);
            put_wheat(&mut l, &mut occ, &mut placed, xa, xb);
        }
    }
    if !is_valid(gd, &l, tiles) {
        return None;
    }
    let mut ln = crate::sim::full_launch(&ctx.town, launch);
    let (lo, hi) = crate::sim::aim_launch_range(ctx, tiles);
    ln.x = (launcher_x.unwrap_or(plan.launch_col) * TILE).max(lo).min(hi);
    ln.aim = [crate::fdlibm::cos(plan.aim_deg.to_radians()), crate::fdlibm::sin(plan.aim_deg.to_radians())];
    let _ = (x1, rx0, ry0, rx1, ry1);
    Some((l, ln))
}

/// Funnel start variants (4 Dec: "if you funneled it with the gold you could collect every stone and get the max
/// hits on the gold"; the pro towns' lanes, notes/pro-layouts.md): the lane left, middle, right of the town, straight up or
/// leaning (0 to 5).
pub const FUNNEL_VARIANTS: usize = 6;

/// A funnel start: a lane LANE cells wide from row 0 up the town that nothing bouncing stands in (wheat and free cells), the
/// Gold Mines on both sides of its mouth, the Haunted House and Monastery after them, then the bouncing resource tiles
/// along its walls with the harvesters behind them, inert buildings as the outer walls, the launch into the mouth. None when
/// they do not all fit.
pub fn funnel_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, launch: &Launch, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    const LANE: i64 = 2;
    let gd = &*ctx.gd;
    let roles = classify(ctx, start);
    let (x0, y0, x1, y1) = bbox(tiles);
    let mut xs: Vec<i64> = tiles.iter().map(|&k| tx(k)).collect();
    let mut ys: Vec<i64> = tiles.iter().map(|&k| ty(k)).collect();
    xs.sort_unstable();
    xs.dedup();
    ys.sort_unstable();
    ys.dedup();
    let axes = (xs, ys);
    let (v, lean) = (variant % FUNNEL_VARIANTS % 3, variant % FUNNEL_VARIANTS >= 3);
    let w = x1 - x0 + 1;
    if x1 - x0 < LANE + 3 {
        return None; // too narrow a town for a lane between walls
    }
    let cx = (x0 + (w * (2 * v as i64 + 1)) / 6 - LANE / 2).clamp(x0 + 2, x1 - LANE - 1);
    let n = start.len();
    // as long as the free cells and the wheat allow
    let used: usize = start.iter().map(|b| cells_of(gd, b).len()).sum();
    let wheat: Vec<usize> = (0..n)
        .filter(|&i| roles.role[i] == Role::Tile && !crate::geometry::bounces(gd, &start[i].ty) && cells_of(gd, &start[i]).len() == 1)
        .collect();
    let room = tiles.len().saturating_sub(used) + wheat.len();
    let mut l = start.to_vec();
    let mut placed = vec![false; n];
    // a leaning lane steps one column over in its upper half
    let lane_x = |y: i64| if lean && y - y0 >= (y1 - y0) / 2 { if cx + LANE < x1 - 2 { cx + 1 } else { cx - 1 } } else { cx };
    // (a fifth of the room stays free for the packing)
    let len = ((room * 4 / 5) as i64 / LANE).min(y1 - y0 + 1);
    for len in [len, len * 3 / 4, len / 2] {
        let mut occ: FxHashSet<i64> = FxHashSet::default();
        let mut lane: Vec<(i64, i64)> = Vec::new();
        for y in y0..y0 + len {
            for x in lane_x(y)..lane_x(y) + LANE {
                if tiles.contains(&tkey(x, y)) {
                    lane.push((x, y));
                }
            }
        }
        l.clone_from_slice(start);
        placed.iter_mut().for_each(|p| *p = false);
        // wheat in the lane, from the launch row up, one row in two once past the mouth
        let mut q = wheat.iter().copied();
        for (k, &(x, y)) in lane.iter().enumerate() {
            if y > y0 && (k + (y - y0) as usize) % 2 == 1 && wheat.len() < lane.len() {
                continue;
            }
            let Some(i) = q.next() else { break };
            (l[i].x, l[i].y, l[i].rot) = (x, y, gd.def(&l[i].ty).distinct[0]);
            placed[i] = true;
        }
        occ.extend(lane.iter().map(|&(x, y)| tkey(x, y)));
        // who stands where along the lane: (side, height above row 0)
        let side = |k: usize, y: f64| {
            let lx = lane_x(y0 + y as i64) as f64;
            (if k % 2 == 0 { lx - 1.5 } else { lx + LANE as f64 + 0.5 }, y0 as f64 + y)
        };
        let mines: Vec<usize> = (0..n).filter(|&i| start[i].ty == "kGoldMine").collect();
        let lanes: Vec<usize> = (0..n).filter(|&i| roles.role[i] == Role::Lane && !mines.contains(&i)).collect();
        let mut stone: Vec<usize> =
            (0..n).filter(|&i| roles.role[i] == Role::Tile && crate::geometry::bounces(gd, &start[i].ty)).collect();
        stone.sort_by_key(|&i| (area(gd, &start[i]), i));
        let mut target: FxHashMap<usize, (f64, f64)> = FxHashMap::default();
        for (k, &i) in mines.iter().enumerate() {
            target.insert(i, side(k, 1.5 + 2.5 * (k / 2) as f64));
        }
        let top = 2.0 + 2.5 * mines.len().div_ceil(2) as f64;
        for (k, &i) in roles.fort.iter().chain(lanes.iter()).enumerate() {
            target.insert(i, side(k, top + 2.5 * (k / 2) as f64));
        }
        let from = top + 2.5 * (lanes.len() + 1).div_ceil(2) as f64;
        // the smallest tiles one by one up both walls; the rest above and behind them
        let rows = (len as f64 - from).max(0.0) as usize;
        let walls: FxHashSet<usize> = stone.iter().take(2 * rows).copied().collect();
        for (k, &i) in stone.iter().enumerate() {
            let y = if k < 2 * rows { from + (k / 2) as f64 } else { from + (k % rows.max(1)) as f64 };
            let (sx, sy) = side(k, y);
            let out = if k < 2 * rows { 0.0 } else { 1.0 + (k / (2 * rows.max(1))) as f64 };
            // (the cell beside the lane for a wall tile)
            let near = if k % 2 == 0 { sx + 0.5 - out } else { sx - 0.5 + out };
            target.insert(i, (near, sy));
        }
        let harv: Vec<usize> = (0..n).filter(|&i| roles.role[i] == Role::Harvester).collect();
        for (k, &i) in harv.iter().enumerate() {
            let y = from + (k as f64 + 0.5) * ((y1 - y0) as f64 - from).max(1.0) / harv.len().max(1) as f64;
            let (sx, sy) = side(k, y);
            target.insert(i, (sx + if k % 2 == 0 { -3.0 } else { 3.0 }, sy));
        }
        let outer = (if cx - x0 > x1 - cx { x0 as f64 + 1.0 } else { x1 as f64 - 1.0 }, y0 as f64 + 4.0);
        let want = |i: usize| -> Want {
            let t = target.get(&i).copied();
            match roles.role[i] {
                Role::Site => Want { target: t.unwrap_or(side(0, top)), min_y: y0 + 1, in_range_of: roles.fort.into_iter().collect() },
                Role::Tile => Want { target: t.unwrap_or(side(i, from)), min_y: i64::MIN, in_range_of: vec![] },
                Role::Booster => Want {
                    target: roles.boost_of[i].first().and_then(|h| target.get(h)).copied().unwrap_or(outer),
                    min_y: i64::MIN,
                    in_range_of: vec![],
                },
                _ => Want { target: t.unwrap_or(outer), min_y: if t.is_some() { y0 + 1 } else { i64::MIN }, in_range_of: vec![] },
            }
        };
        let mut order: Vec<usize> = (0..n).filter(|&i| !placed[i]).collect();
        order.sort_by_key(|&i| {
            let phase = if mines.contains(&i) || lanes.contains(&i) || roles.fort == Some(i) {
                0
            } else if walls.contains(&i) {
                1
            } else {
                2
            };
            // big ones before small ones that fill the gaps; the tiles along the lane before the rest of their size
            (phase, std::cmp::Reverse(area(gd, &start[i])), roles.role[i] != Role::Tile, roles.role[i].prio(), i)
        });
        let mut ok = true;
        for &i in &order {
            let Some(p) = best_spot(gd, &l, i, &want(i), tiles, &occ, &placed, &axes).or_else(|| {
                let any = Want { target: want(i).target, min_y: i64::MIN, in_range_of: vec![] };
                best_spot(gd, &l, i, &any, tiles, &occ, &placed, &axes)
            }) else {
                ok = false;
                break;
            };
            (l[i].x, l[i].y, l[i].rot) = (p[0], p[1], p[2]);
            occupy(gd, &l[i], &mut occ);
            placed[i] = true;
        }
        if !ok || !is_valid(gd, &l, tiles) {
            continue;
        }
        let mut ln = crate::sim::full_launch(&ctx.town, launch);
        let (lo, hi) = crate::sim::aim_launch_range(ctx, tiles);
        ln.x = ((cx as f64 + (LANE - 1) as f64 / 2.0) * TILE).max(lo).min(hi);
        let deg: f64 = if lean == (lane_x(y1) >= cx) { 82.0 } else { 98.0 };
        ln.aim = [crate::fdlibm::cos(deg.to_radians()), crate::fdlibm::sin(deg.to_radians())];
        return Some((l, ln, format!("funnel {variant}: lane of {} rows at column {cx}{}, {} Gold Mines at its mouth", len, if lean { " leaning" } else { "" }, mines.len())));
    }
    None
}

/// Top-block starts (the maintainer's idea, 4 Dec): the empty cells gathered in one block along the top edge, where no worker
/// goes, and the buildings packed into a dense harvest area below it. 0: each building as near its spot in `start` as the
/// room below the block allows (the resource tiles in reach of their harvesters); 1, 2: the zoned starts 0, 1 below it.
/// The bottom-row cells a wedge pocket start tries (nearest the Iron Fortress first, else the launch).
pub const POCKET_SPOTS: usize = 24;
/// A pocket launch must get the first worker to top speed within this many seconds (a one-tile lane takes 14).
pub const POCKET_T100: f64 = 5.0;

/// WEDGE POCKET START (optimal, 7 Dec; the maintainer: "max speed in 5 s with a polygon"). `base` with its one-cell building
/// whose collider is not a square (harvest::HULLS: the Wishing Well's hexagon) swapped into the bottom row, and the
/// launch into the wedge between its slanted underside and the floor (layout::pocket_rows has the mechanism: every
/// worker at top speed 1.2-1.4 s after its own launch, against 14 s in a one-tile lane). For up to POCKET_SPOTS
/// bottom-row cells that hold a one-cell building (nearest the Iron Fortress first, so the crew's first bounces can pay
/// its sites), both rotations: the launches within 0.6 tile are scanned for the first worker (6 s), the fastest four
/// flown with the whole crew for 20 s, and the start kept is the one whose crew ALL reach top speed, first those where
/// every worker does within POCKET_T100 of its own launch, then by what the crew gives (build points + units taken in
/// those 20 s: a crew that never leaves the wedge gives nothing). `variant` takes the next best. None: no such building, no one-run scoring (a hand cannot aim this), or no launch does it.
pub fn pocket_start(ctx: &ScoreCtx, base: &[Bld], tiles: &Tiles, launch: &Launch, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    use crate::layout::pocket_rows;
    if !ctx.det() {
        return None;
    }
    let gd = &*ctx.gd;
    let one = |b: &Bld| !b.planned && cells_of(gd, b).len() == 1;
    let w = base.iter().position(|b| one(b) && crate::harvest::HULLS.iter().any(|(t, _)| *t == b.ty))?;
    let (x0, x1) = crate::sim::launch_range(tiles);
    let y0 = tiles.iter().map(|&k| ty(k)).min()?;
    let near = match fortress_of(ctx, base) {
        Some(f) => base[f].x as f64,
        None => launch.x / TILE,
    };
    let mut spots: Vec<usize> = (0..base.len()).filter(|&i| i != w && one(&base[i]) && base[i].y == y0).collect();
    spots.sort_by(|&a, &b| (base[a].x as f64 - near).abs().partial_cmp(&(base[b].x as f64 - near).abs()).unwrap().then(base[a].x.cmp(&base[b].x)));
    let degs: Vec<f64> = (0..=100).map(|k| 20.0 + k as f64 * 1.4).collect();
    // (gain, last worker at top speed, layout, launch x, aim degrees, the first worker's time)
    let mut found: Vec<(f64, f64, Vec<Bld>, f64, f64, f64)> = Vec::new();
    for &j in spots.iter().take(POCKET_SPOTS) {
        for rot in [0i64, 1] {
            let mut l = base.to_vec();
            let (wx, wy) = (l[w].x, l[w].y);
            l[w].x = l[j].x;
            l[w].y = l[j].y;
            l[w].rot = rot;
            l[j].x = wx;
            l[j].y = wy;
            if !is_valid(gd, &l, tiles) {
                continue;
            }
            let cx = l[w].x as f64 * TILE;
            let xs: Vec<f64> = (-12..=12).map(|k| cx + k as f64 * 0.05 * TILE).filter(|x| *x >= x0 && *x <= x1).collect();
            let rows = pocket_rows(ctx, &l, tiles, launch, &xs, &degs, 6.0, 1);
            let mut fast: Vec<&crate::layout::PocketRow> = rows.iter().filter(|r| r.legal && r.t100 >= 0.0 && r.t100 <= POCKET_T100).collect();
            fast.sort_by(|a, b| a.t100.partial_cmp(&b.t100).unwrap());
            for r in fast.iter().take(4) {
                let c = &pocket_rows(ctx, &l, tiles, launch, &[r.x], &[r.deg], 20.0, usize::MAX)[0];
                if c.all >= 0.0 {
                    // tight: every worker at top speed within POCKET_T100 of its own launch (they launch LAUNCH_GAP apart);
                    // a tight pocket's gain counts double the worst case of a loose one (the sort below)
                    let tight = c.all <= crate::harvest::LAUNCH_GAP * (c.each.len().max(1) as f64 - 1.0) + POCKET_T100;
                    found.push(((if tight { 1.0e9 } else { 0.0 }) + c.bp + c.took, c.all, l.clone(), r.x, r.deg, r.t100));
                }
            }
        }
    }
    found.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap().then(a.1.partial_cmp(&b.1).unwrap()));
    // a variant's own spot: the next best start whose wedge building stands elsewhere
    let mut seen: Vec<(i64, i64)> = Vec::new();
    let mut picks: Vec<&(f64, f64, Vec<Bld>, f64, f64, f64)> = Vec::new();
    for f in &found {
        let at = (f.2[w].x, f.2[w].rot);
        if !seen.contains(&at) {
            seen.push(at);
            picks.push(f);
        }
    }
    let f = picks.get(variant % picks.len().max(1))?;
    let (ax, ay) = (crate::fdlibm::cos(crate::fdlibm::radians(f.4)), crate::fdlibm::sin(crate::fdlibm::radians(f.4)));
    let ln = Launch { x: f.3, aim: [ax, ay], order: launch.order.clone(), staff: launch.staff.clone() };
    let b = &f.2[w];
    let what = format!(
        "wedge pocket {}: {} at ({},{}) rot {}, launch x {:.3} at {:.1} degrees: first worker at top speed in {:.1} s, the whole crew by {:.1} s",
        variant, gd.name_of(&b.ty), b.x, b.y, b.rot, f.3, f.4, f.5, f.1
    );
    Some((f.2.clone(), ln, what))
}

pub const TOPFREE_VARIANTS: usize = 3;

pub fn topfree_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, launch: &Launch, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    let gd = &*ctx.gd;
    let used: usize = start.iter().map(|b| cells_of(gd, b).len()).sum();
    let free = tiles.len().saturating_sub(used);
    let mut cells: Vec<i64> = tiles.iter().copied().collect();
    cells.sort_by_key(|&k| (std::cmp::Reverse(ty(k)), tx(k))); // the top row first, left to right
    let v = variant % TOPFREE_VARIANTS;
    // a tenth of the empty cells (then a quarter, a half) stays below the block: room to pack
    for keep in [free * 9 / 10, free * 3 / 4, free / 2] {
        if keep == 0 {
            break;
        }
        let band: FxHashSet<i64> = cells.iter().take(keep).copied().collect();
        let inner: Tiles = tiles.iter().copied().filter(|k| !band.contains(k)).collect();
        let got = if v == 0 { near_start(ctx, start, &inner).map(|l| (l, launch.clone())) } else { zone_start(ctx, start, &inner, launch, v - 1).map(|(l, ln, _)| (l, ln)) };
        if let Some((l, ln)) = got {
            if is_valid(gd, &l, tiles) {
                let what = if v == 0 { "each building near its spot".to_string() } else { format!("zoned {} below it", v - 1) };
                return Some((l, ln, format!("top block {variant}: {keep} empty cells along the top, {what}")));
            }
        }
    }
    if free == 0 {
        // a full town has no cells to gather (this seed searched from the save): the wedge pocket on the save's own
        // layout in its place, when the town has a wedge building; else None as before (the seed starts from the save).
        // The lane pocket start (lane_start) is not used here: on the maintainer's town of 7 Dec that seed reached 379,024
        // against 595,276 from the save (60,000 moves, the same seed).
        return pocket_start(ctx, start, tiles, launch, variant);
    }
    None
}

/// `start`'s buildings packed on `tiles` (fewer cells than they had), each as near its old spot as it can be: the biggest
/// first, the harvesters before the tiles, a tile in reach of its harvesters when it can be.
fn near_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles) -> Option<Vec<Bld>> {
    let gd = &*ctx.gd;
    let roles = classify(ctx, start);
    let mut xs: Vec<i64> = tiles.iter().map(|&k| tx(k)).collect();
    let mut ys: Vec<i64> = tiles.iter().map(|&k| ty(k)).collect();
    xs.sort_unstable();
    xs.dedup();
    ys.sort_unstable();
    ys.dedup();
    let axes = (xs, ys);
    let n = start.len();
    let mut l = start.to_vec();
    let mut placed = vec![false; n];
    let mut occ: FxHashSet<i64> = FxHashSet::default();
    let mut order: Vec<usize> = (0..n).collect();
    order.sort_by_key(|&i| (roles.role[i] == Role::Tile, std::cmp::Reverse(area(gd, &start[i])), roles.role[i].prio(), i));
    for &i in &order {
        let target = ctile(gd, &start[i]);
        let hs = if roles.role[i] == Role::Tile { roles.harv_of[i].clone() } else { vec![] };
        let w = Want { target, min_y: i64::MIN, in_range_of: hs };
        let p = best_spot(gd, &l, i, &w, tiles, &occ, &placed, &axes)?;
        (l[i].x, l[i].y, l[i].rot) = (p[0], p[1], p[2]);
        occupy(gd, &l[i], &mut occ);
        placed[i] = true;
    }
    Some(l)
}

fn start_is_harvester(ctx: &ScoreCtx, l: &[Bld], i: usize) -> bool {
    ctx.gd.roles(&l[i].ty).harvest.is_some()
}

// ---------------------------------------------------------------- ruin and recreate (search.rs)

/// The ruin-and-recreate moves' settings and what they need to know of the town (AnnealOpts.ruin).
#[derive(Clone, Debug)]
pub struct RuinOpts {
    /// Share of trial moves that ruin a rectangle and recreate it.
    pub p_rect: f64,
    /// Share of trial moves that move a group of inert buildings as one piece.
    pub p_block: f64,
    pub roles: Roles,
    /// Bottom row of the owned tiles.
    pub y0: i64,
}

impl RuinOpts {
    pub fn new(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, p_rect: f64, p_block: f64) -> RuinOpts {
        RuinOpts { p_rect, p_block, roles: classify(ctx, start), y0: bbox(tiles).1 }
    }
    pub fn p(&self) -> f64 {
        self.p_rect + self.p_block
    }
}

/// The search's grid (search.rs anneal): the owner of each cell (-1 free), the grid's origin and width, the owned
/// cells. `mask(t, x, y, rot)`: the grid cells of type t there, None off the owned tiles.
pub struct Grid<'a> {
    pub owner: &'a [i32],
    pub gx0: i64,
    pub gy0: i64,
    pub wd: i64,
    pub hd: i64,
    /// 1 where the cell is an owned tile
    pub is_tile: &'a [u8],
    pub mask: &'a mut dyn FnMut(usize, i64, i64, i64) -> Option<std::rc::Rc<Vec<usize>>>,
}

/// Where the recreate wants building k (tile units) and the buildings it should be in range of.
fn rr_want(gd: &GameData, cur: &[Bld], ru: &RuinOpts, k: usize, inert_c: (f64, f64), launch_col: f64) -> ((f64, f64), Vec<usize>) {
    let home = ctile(gd, &cur[k]);
    let lanep = (launch_col, ru.y0 as f64 + 2.0);
    match ru.roles.role[k] {
        Role::Tile => match ru.roles.harv_of[k].first() {
            Some(&h) => (ctile(gd, &cur[h]), ru.roles.harv_of[k].clone()),
            None => ((launch_col, ru.y0 as f64 + 4.0), vec![]),
        },
        Role::Site => match ru.roles.fort {
            Some(f) => (ctile(gd, &cur[f]), vec![f]),
            None => (home, vec![]),
        },
        Role::Fortress => (lanep, vec![]),
        Role::Lane => ((launch_col, ru.y0 as f64 + 1.0), vec![]),
        Role::Booster => match ru.roles.boost_of[k].first() {
            Some(&h) => (ctile(gd, &cur[h]), vec![]),
            None => (home, vec![]),
        },
        Role::AuraSrc | Role::Inert => (inert_c, vec![]),
        Role::Harvester => (home, vec![]),
    }
}

/// Recreate: put each of `lift` (their positions in `cur` are their old ones) on free cells of `taken`, largest
/// first, each at its cheapest spot by rr_want (+ jitter, + packing) within `win` (x0, y0, x1, y1), else anywhere.
/// Returns the moves (k, x, y, rot) or None when one does not fit.
#[allow(clippy::too_many_arguments)]
fn recreate(gd: &GameData, cur: &[Bld], tix: &[usize], drot: &[Vec<i64>], ru: &RuinOpts, lift: &[usize], taken: &mut [bool], g: &mut Grid, win: (i64, i64, i64, i64), rnd: &mut Rng, launch_col: f64, inert_c: (f64, f64)) -> Option<Vec<(usize, i64, i64, i64)>> {
    let mut ord: Vec<usize> = lift.to_vec();
    ord.sort_by_key(|&k| (std::cmp::Reverse(gd.def_ix(tix[k]).fp[0].cells.len()), ru.roles.role[k].prio(), k));
    let mut out: Vec<(usize, i64, i64, i64)> = Vec::new();
    // new positions of the lifted ones placed so far (anchors may be among them)
    let mut now: FxHashMap<usize, Bld> = FxHashMap::default();
    for &k in &ord {
        let (target, anchors) = rr_want(gd, cur, ru, k, inert_c, launch_col);
        // the Fortress and the lane buildings never in the launch row (they would wall the launcher)
        let min_y = if matches!(ru.roles.role[k], Role::Fortress | Role::Lane) { ru.y0 + 1 } else { i64::MIN };
        let anchor_blds: Vec<Bld> = anchors.iter().map(|a| now.get(a).cloned().unwrap_or_else(|| cur[*a].clone())).collect();
        let mut best: Option<(f64, i64, i64, i64)> = None;
        for pass in 0..2 {
            let (wx0, wy0, wx1, wy1) = if pass == 0 { win } else { (g.gx0, g.gy0, g.gx0 + g.wd - 1, g.gy0 + g.hd - 1) };
            for y in wy0.max(min_y)..=wy1 {
                for x in wx0..=wx1 {
                    for &r in &drot[k] {
                        let Some(m) = (g.mask)(tix[k], x, y, r) else { continue };
                        if m.iter().any(|&c| taken[c]) {
                            continue;
                        }
                        let fp = &gd.def_ix(tix[k]).fp[r.rem_euclid(4) as usize];
                        let (cx, cy) = (x as f64 + (fp.w - 1) as f64 / 2.0, y as f64 + (fp.h - 1) as f64 / 2.0);
                        let mut cost = ((cx - target.0).powi(2) + (cy - target.1).powi(2)).sqrt() + 2.0 * rnd.random();
                        if !anchor_blds.is_empty() {
                            let mut q = cur[k].clone();
                            q.x = x;
                            q.y = y;
                            q.rot = r;
                            if anchor_blds.iter().any(|a| in_range(gd, a, &q)) {
                                cost -= 100.0;
                            }
                        }
                        // packing: cells round the footprint that are taken or off the grid
                        let mut nb = 0usize;
                        let mut tk = 0usize;
                        for &c in m.iter() {
                            let (ci, cj) = ((c as i64) % g.wd, (c as i64) / g.wd);
                            for (di, dj) in [(1i64, 0i64), (-1, 0), (0, 1), (0, -1)] {
                                let (ni, nj) = (ci + di, cj + dj);
                                if ni < 0 || nj < 0 || ni >= g.wd || nj >= g.hd {
                                    nb += 1;
                                    tk += 1;
                                    continue;
                                }
                                let nc = (nj * g.wd + ni) as usize;
                                if m.contains(&nc) {
                                    continue;
                                }
                                nb += 1;
                                if taken[nc] || g.is_tile[nc] == 0 {
                                    tk += 1;
                                }
                            }
                        }
                        if nb > 0 {
                            cost -= 1.5 * tk as f64 / nb as f64;
                        }
                        if best.map(|b| cost < b.0).unwrap_or(true) {
                            best = Some((cost, x, y, r));
                        }
                    }
                }
            }
            if best.is_some() {
                break;
            }
        }
        let (_, x, y, r) = best?;
        for &c in (g.mask)(tix[k], x, y, r).unwrap().iter() {
            taken[c] = true;
        }
        let mut q = cur[k].clone();
        q.x = x;
        q.y = y;
        q.rot = r;
        now.insert(k, q);
        out.push((k, x, y, r));
    }
    Some(out)
}

fn inert_centre(gd: &GameData, cur: &[Bld], ru: &RuinOpts) -> (f64, f64) {
    let (mut sx, mut sy, mut sw) = (0.0, 0.0, 0.0);
    for (k, b) in cur.iter().enumerate() {
        if ru.roles.role[k].blocky() {
            let a = gd.footprint(&b.ty, b.rot).cells.len() as f64;
            let (cx, cy) = ctile(gd, b);
            sx += a * cx;
            sy += a * cy;
            sw += a;
        }
    }
    if sw == 0.0 {
        (0.0, 0.0)
    } else {
        (sx / sw, sy / sw)
    }
}

/// Ruin a random rectangle (3-6 x 3-6 tiles round a random building) and recreate it: every movable building with a
/// cell in it is lifted and put back by `recreate` within the rectangle grown by 2. None: nothing to do or no fit.
#[allow(clippy::too_many_arguments)]
pub fn ruin_move(gd: &GameData, cur: &[Bld], tix: &[usize], drot: &[Vec<i64>], mov: &[bool], ru: &RuinOpts, g: &mut Grid, rnd: &mut Rng, launch_x: f64) -> Option<Vec<(usize, i64, i64, i64)>> {
    let n = cur.len();
    let c = &cur[rnd.index(n)];
    let (w, h) = (rnd.randint(3, 6), rnd.randint(3, 6));
    let rx0 = c.x - rnd.randint(0, w - 1);
    let ry0 = c.y - rnd.randint(0, h - 1);
    let (rx1, ry1) = (rx0 + w - 1, ry0 + h - 1);
    let lift: Vec<usize> = (0..n)
        .filter(|&k| mov[k] && cells_of(gd, &cur[k]).iter().any(|&(x, y)| x >= rx0 && x <= rx1 && y >= ry0 && y <= ry1))
        .collect();
    if lift.len() < 2 {
        return None;
    }
    let mut taken: Vec<bool> = g.owner.iter().map(|&o| o >= 0).collect();
    for &k in &lift {
        if let Some(m) = (g.mask)(tix[k], cur[k].x, cur[k].y, cur[k].rot) {
            for &cc in m.iter() {
                taken[cc] = false;
            }
        }
    }
    let ic = inert_centre(gd, cur, ru);
    // grid cell indices of the window: mask indices are (y - gy0) * wd + (x - gx0); recreate scans tile coordinates
    let win = (rx0 - 2, ry0 - 2, rx1 + 2, ry1 + 2);
    let out = recreate(gd, cur, tix, drot, ru, &lift, &mut taken, g, win, rnd, launch_x / TILE, ic)?;
    if out.iter().all(|&(k, x, y, r)| (cur[k].x, cur[k].y, cur[k].rot) == (x, y, r)) {
        return None;
    }
    Some(out)
}

/// Move a connected group of inert buildings (the 4-connected component of a random one, at most 40) as one piece:
/// translated by a random step (or across the town), the buildings it lands on recreated on the cells it left.
#[allow(clippy::too_many_arguments)]
pub fn block_move(gd: &GameData, cur: &[Bld], tix: &[usize], drot: &[Vec<i64>], mov: &[bool], ru: &RuinOpts, g: &mut Grid, rnd: &mut Rng, launch_x: f64) -> Option<Vec<(usize, i64, i64, i64)>> {
    let n = cur.len();
    let blocky: Vec<usize> = (0..n).filter(|&k| ru.roles.role[k].blocky() && mov[k]).collect();
    if blocky.is_empty() {
        return None;
    }
    let s = *rnd.choice(&blocky);
    // cell -> building, for the component
    let mut at: FxHashMap<i64, usize> = FxHashMap::default();
    for (k, b) in cur.iter().enumerate() {
        for (x, y) in cells_of(gd, b) {
            at.insert(tkey(x, y), k);
        }
    }
    let mut comp: Vec<usize> = vec![s];
    let mut seen: FxHashSet<usize> = [s].into_iter().collect();
    let mut qi = 0;
    while qi < comp.len() && comp.len() < 40 {
        let k = comp[qi];
        qi += 1;
        for (x, y) in cells_of(gd, &cur[k]) {
            for (nx, ny) in [(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)] {
                if let Some(&o) = at.get(&tkey(nx, ny)) {
                    if !seen.contains(&o) && ru.roles.role[o].blocky() && mov[o] {
                        seen.insert(o);
                        comp.push(o);
                    }
                }
            }
        }
    }
    // the step
    let (mut bx0, mut by0, mut bx1, mut by1) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
    for &k in &comp {
        for (x, y) in cells_of(gd, &cur[k]) {
            bx0 = bx0.min(x);
            bx1 = bx1.max(x);
            by0 = by0.min(y);
            by1 = by1.max(y);
        }
    }
    let (gx1, gy1) = (g.gx0 + g.wd - 1, g.gy0 + g.hd - 1);
    let (dx, dy) = if rnd.random() < 0.3 {
        // across the town: the mirror position (grid without its 1-cell margin)
        ((g.gx0 + 1) + (gx1 - 1) - bx0 - bx1, 0)
    } else {
        (rnd.randint(-4, 4), rnd.randint(-4, 4))
    };
    if dx == 0 && dy == 0 {
        return None;
    }
    let mut taken: Vec<bool> = g.owner.iter().map(|&o| o >= 0).collect();
    for &k in &comp {
        let m = (g.mask)(tix[k], cur[k].x, cur[k].y, cur[k].rot)?;
        for &c in m.iter() {
            taken[c] = false;
        }
    }
    let cset: FxHashSet<usize> = comp.iter().copied().collect();
    let mut displaced: FxHashSet<usize> = FxHashSet::default();
    let mut new_masks = Vec::new();
    for &k in &comp {
        let m = (g.mask)(tix[k], cur[k].x + dx, cur[k].y + dy, cur[k].rot)?;
        for &c in m.iter() {
            let o = g.owner[c];
            if o >= 0 && !cset.contains(&(o as usize)) {
                if !mov[o as usize] {
                    return None;
                }
                displaced.insert(o as usize);
            }
        }
        new_masks.push(m);
    }
    for &d in &displaced {
        if let Some(m) = (g.mask)(tix[d], cur[d].x, cur[d].y, cur[d].rot) {
            for &c in m.iter() {
                taken[c] = false;
            }
        }
    }
    for m in &new_masks {
        for &c in m.iter() {
            taken[c] = true;
        }
    }
    let mut out: Vec<(usize, i64, i64, i64)> = comp.iter().map(|&k| (k, cur[k].x + dx, cur[k].y + dy, cur[k].rot)).collect();
    if !displaced.is_empty() {
        let mut d: Vec<usize> = displaced.into_iter().collect();
        d.sort_unstable();
        let ic = inert_centre(gd, cur, ru);
        let win = (bx0.min(bx0 + dx) - 2, by0.min(by0 + dy) - 2, bx1.max(bx1 + dx) + 2, by1.max(by1 + dy) + 2);
        out.extend(recreate(gd, cur, tix, drot, ru, &d, &mut taken, g, win, rnd, launch_x / TILE, ic)?);
    }
    let _ = gy1;
    Some(out)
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

    fn setup(save: &str) -> Option<(ScoreCtx, crate::score::Start)> {
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gp = repo.join("web/app/src/data/gamedata.json");
        let sp = repo.join(save);
        if !gp.exists() || !sp.exists() {
            eprintln!("note: {} missing; zones tests skipped", sp.display());
            return None;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap()).unwrap());
        let o = ScoreOpts { aim: Some(AimMode::Scripted), harvests_per_hour: Some(1.6), goal: Some(Goal::Build), site_min_bp: Some(8.0), ..Default::default() };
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
    fn zoned_starts_are_valid_on_the_saves() {
        for save in ["data/fixtures/save-3dec-0230.json", "data/fixtures/save-3dec-1448.json", "data/fixtures/save-3dec-1522.json"] {
            let Some((ctx, st)) = setup(save) else { continue };
            let gd = &*ctx.gd;
            let r = classify(&ctx, &st.start);
            let count = |x: Role| r.role.iter().filter(|&&q| q == x).count();
            eprintln!("{save}: fortress {:?}, sites {}, lane {}, harvesters {}, tiles {}, boosters {}, aura {}, inert {}", r.fort,
                count(Role::Site), count(Role::Lane), count(Role::Harvester), count(Role::Tile), count(Role::Booster), count(Role::AuraSrc), count(Role::Inert));
            let mut ok = 0;
            for v in 0..ZONE_VARIANTS {
                match zone_start(&ctx, &st.start, &st.tiles, &ctx.launch, v) {
                    Some((l, ln, what)) => {
                        assert!(is_valid(gd, &l, &st.tiles), "{save} {what}: invalid");
                        assert_eq!(ids(&l), ids(&st.start));
                        assert!((20.0..=160.0).contains(&crate::fdlibm::atan2(ln.aim[1], ln.aim[0]).to_degrees()));
                        if let Some(f) = r.fort {
                            let sites: Vec<usize> = (0..l.len()).filter(|&i| r.role[i] == Role::Site).collect();
                            let inr = sites.iter().filter(|&&s| in_range(gd, &l[f], &l[s])).count();
                            eprintln!("  {what}: Fortress at {:?}, {inr} of {} sites in range", l[f].pos(), sites.len());
                        }
                        ok += 1;
                    }
                    None => eprintln!("  variant {v} does not fit"),
                }
            }
            assert!(ok > 0, "{save}: no zoned variant fits");
        }
    }

    /// Lane-pocket starts: lane_plan marks its plan a lane (zone_plan does not) and aims 2 (variants 0, 1) or 1 (2, 3)
    /// degrees off straight up, left of 90 for a lane running right (even variants), right of it for one running left;
    /// every lane_start that fits is a valid layout of the same buildings with that aim. A town with no free cell and
    /// no wedge pocket (pocket_start: these saves have no Wishing Well) has no top-block start (the seed starts from
    /// the save, as before).
    #[test]
    fn lane_starts_are_valid_and_aim_along_the_lane() {
        let mut fits = 0;
        for save in ["data/fixtures/save-3dec-0230.json", "data/fixtures/save-3dec-1448.json", "data/fixtures/save-3dec-1522.json"] {
            let Some((ctx, st)) = setup(save) else { continue };
            let gd = &*ctx.gd;
            let roles = classify(&ctx, &st.start);
            for v in 0..ZONE_VARIANTS {
                assert!(!zone_plan(gd, &st.start, &roles, &st.tiles, v).lane, "{save}: zone_plan {v} is not a lane");
            }
            for v in 0..LANE_VARIANTS + 1 {
                let p = lane_plan(gd, &st.start, &roles, &st.tiles, v);
                let want = match v % LANE_VARIANTS { 0 => 88.0, 1 => 92.0, 2 => 89.0, _ => 91.0 };
                assert!(p.lane && !p.mines, "{save} lane {v}");
                assert_eq!(p.aim_deg, want, "{save} lane {v}: aim");
                match lane_start(&ctx, &st.start, &st.tiles, &ctx.launch, v) {
                    Some((l, ln, what)) => {
                        assert!(what.starts_with("lane pocket"), "{what}");
                        assert!(is_valid(gd, &l, &st.tiles), "{save} {what}: invalid");
                        assert_eq!(ids(&l), ids(&st.start));
                        let deg = crate::fdlibm::atan2(ln.aim[1], ln.aim[0]).to_degrees();
                        assert!((20.0..=160.0).contains(&deg));
                        assert!((deg - want).abs() < 1e-6, "{save} {what}: aimed {deg} deg, want {want}");
                        fits += 1;
                    }
                    None => eprintln!("{save}: lane {v} does not fit"),
                }
            }
            // a town whose buildings cover every owned cell and has no wedge building: no top-block start
            let full: Tiles = st.start.iter().flat_map(|b| cells_of(gd, b)).map(|(x, y)| tkey(x, y)).collect();
            let used: usize = st.start.iter().map(|b| cells_of(gd, b).len()).sum();
            if full.len() == used {
                for v in 0..2 {
                    assert!(topfree_start(&ctx, &st.start, &full, &ctx.launch, v).is_none(), "{save}: a full town without a wedge building has no top-block start {v}");
                }
            }
        }
        assert!(fits > 0, "no lane start fits any fixture");
    }

    /// The wedge pocket start (pocket_start) on a town with a Wishing Well (the pro town apo-zarcos), one-run scoring: a
    /// valid layout of the same buildings, only the Well and the building it swapped with moved, the Well in the bottom
    /// row, a launch the game allows inside the launch range that gets the first worker to top speed within POCKET_T100
    /// and the whole crew there. No pocket start without one-run scoring (a hand cannot aim it) or without such a building.
    #[test]
    fn pocket_start_puts_the_well_at_the_launch() {
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (gp, sp) = (repo.join("web/app/src/data/gamedata.json"), repo.join("data/fixtures/pro/apo-zarcos.json"));
        if !gp.exists() || !sp.exists() {
            eprintln!("note: {} missing; pocket start test skipped", sp.display());
            return;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let load = |p: &std::path::Path| Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(p).unwrap()).unwrap()).unwrap());
        let one = ScoreOpts { aim: Some(AimMode::Scripted), frame_dt: Some(1.0 / 172.0), harvests_per_hour: Some(1.6), goal: Some(Goal::Build), site_min_bp: Some(8.0), ..Default::default() };
        let ctx = ctx_for(gd.clone(), load(&sp), &one);
        assert!(ctx.det(), "one-run scoring");
        let st = build_start(&ctx, &one.start_opts()).unwrap();
        let (l, ln, what) = pocket_start(&ctx, &st.start, &st.tiles, &ctx.launch, 0).expect("a town with a Wishing Well has a wedge pocket start");
        eprintln!("{what}");
        assert!(what.starts_with("wedge pocket 0: Wishing Well"), "{what}");
        assert!(is_valid(&gd, &l, &st.tiles));
        assert_eq!(ids(&l), ids(&st.start));
        let moved = st.start.iter().zip(&l).filter(|(a, b)| (a.x, a.y, a.rot) != (b.x, b.y, b.rot)).count();
        assert!((1..=2).contains(&moved), "{moved} buildings moved");
        let y0 = st.tiles.iter().map(|&k| ty(k)).min().unwrap();
        let w = l.iter().find(|b| b.ty == "kWishingWell").unwrap();
        assert_eq!(w.y, y0, "the Well stands in the bottom row");
        let (x0, x1) = crate::sim::launch_range(&st.tiles);
        assert!(ln.x >= x0 && ln.x <= x1, "launch x {} in {x0}..{x1}", ln.x);
        // the aim is one of the scan's own (20 + 1.4 k degrees): the same bits, so the same flight
        let deg = (0..=100).map(|k| 20.0 + k as f64 * 1.4).find(|d| [crate::fdlibm::cos(crate::fdlibm::radians(*d)), crate::fdlibm::sin(crate::fdlibm::radians(*d))] == ln.aim).expect("an aim of the scan");
        let row = &crate::layout::pocket_rows(&ctx, &l, &st.tiles, &ctx.launch, &[ln.x], &[deg], 20.0, usize::MAX)[0];
        assert!(row.legal, "the game allows the launch");
        assert!(row.t100 >= 0.0 && row.t100 <= POCKET_T100, "first worker at top speed at {} s", row.t100);
        assert!(row.all >= 0.0 && row.each.len() > 1 && row.each.iter().all(|t| *t >= 0.0), "the whole crew reaches top speed: {:?}", row.each);
        // the save's own launch is far slower: the pocket is what does it
        let d0 = crate::fdlibm::atan2(ctx.launch.aim[1], ctx.launch.aim[0]).to_degrees();
        let was = &crate::layout::pocket_rows(&ctx, &st.start, &st.tiles, &ctx.launch, &[ctx.launch.x], &[d0], 20.0, 1)[0];
        assert!(was.t100 < 0.0 || was.t100 > row.t100 + 2.0, "the save's launch: {} s, the pocket: {} s", was.t100, row.t100);
        // no pocket start by hand aim, nor for a town without a building of another shape than a square
        let hand = ScoreOpts { aim: Some(AimMode::Human), ..one.clone() };
        let ctx_h = ctx_for(gd.clone(), load(&sp), &hand);
        assert!(pocket_start(&ctx_h, &st.start, &st.tiles, &ctx_h.launch, 0).is_none());
        let p2 = repo.join("data/fixtures/save-3dec-0230.json");
        if p2.exists() {
            let ctx2 = ctx_for(gd.clone(), load(&p2), &one);
            let st2 = build_start(&ctx2, &one.start_opts()).unwrap();
            assert!(pocket_start(&ctx2, &st2.start, &st2.tiles, &ctx2.launch, 0).is_none(), "no Wishing Well, no wedge pocket");
        }
    }

    /// The ruin-and-recreate and block moves inside the annealing loop keep every state valid and the buildings the
    /// same, and some of them are accepted; without AnnealOpts.ruin the loop is unchanged (same plan, same score).
    #[test]
    fn ruin_moves_in_the_loop() {
        use crate::search::{anneal, AnnealOpts};
        let Some((ctx, st)) = setup("data/fixtures/save-3dec-1448.json") else { return };
        let gd = &*ctx.gd;
        let run = |ruin: Option<RuinOpts>| {
            anneal(gd, &st.start, &st.tiles, &st.base, &mut |l| crate::layout::make_scorer(&ctx, &st.tiles, &st.base, l),
                AnnealOpts { seed: 3, iters: Some(300), keep_bests: 5, ruin, ..Default::default() }, &mut |_| ())
        };
        let a = run(None);
        let b = run(None);
        assert_eq!(a.score, b.score);
        assert_eq!(a.ruin, [0, 0, 0, 0]);
        let r = run(Some(RuinOpts::new(&ctx, &st.start, &st.tiles, 0.25, 0.15)));
        eprintln!("ruin: {:?}, score {} (without {})", r.ruin, r.score, a.score);
        assert!(r.ruin[0] > 10 && r.ruin[2] > 0, "{:?}", r.ruin);
        assert!(is_valid(gd, &r.layout, &st.tiles));
        assert_eq!(ids(&r.layout), ids(&st.start));
        for (l, _, _) in &r.bests {
            assert!(is_valid(gd, l, &st.tiles));
        }
    }
}
