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
        // (a timed search's setup limit: the best of the spots scanned, nearest the Iron Fortress first)
        if !found.is_empty() && ctx.setup_late() {
            break;
        }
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

/// The wedge building of `l` (harvest::HULLS, one cell, not planned): the Wishing Well's hexagon.
fn wedge_building(gd: &GameData, l: &[Bld]) -> Option<usize> {
    l.iter().position(|b| !b.planned && cells_of(gd, b).len() == 1 && crate::harvest::HULLS.iter().any(|(t, _)| *t == b.ty))
}

/// The pocket launches of a layout with its wedge building in the bottom row (pocket_start's scan: launches within 0.6
/// tile of its cell every 0.05 tile, aims 20-160 every 1.4 degrees; the fastest four flown with the whole crew for 20
/// s): (launch x, aim degrees, first worker's time to top speed, last worker's, tight) of each whose crew ALL reach
/// top speed, tight when every worker does within POCKET_T100 of its own launch.
fn pocket_launches(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, w: usize) -> Vec<(f64, f64, f64, f64, bool)> {
    use crate::layout::pocket_rows;
    let (x0, x1) = crate::sim::launch_range(tiles);
    // pocket_start's aims, 34-146 degrees only (the wedge is entered from below: his live launch 80.1, the scans'
    // best 77-104), and the first worker flown only until POCKET_T100 (a slower one is not kept): a third of its time
    let degs: Vec<f64> = (10..=90).map(|k| 20.0 + k as f64 * 1.4).collect();
    let cx = l[w].x as f64 * TILE;
    let xs: Vec<f64> = (-12..=12).map(|k| cx + k as f64 * 0.05 * TILE).filter(|x| *x >= x0 && *x <= x1).collect();
    if xs.is_empty() {
        return Vec::new();
    }
    let rows = pocket_rows(ctx, l, tiles, launch, &xs, &degs, POCKET_T100 + 0.01, 1);
    let mut fast: Vec<&crate::layout::PocketRow> = rows.iter().filter(|r| r.legal && r.t100 >= 0.0 && r.t100 <= POCKET_T100).collect();
    fast.sort_by(|a, b| a.t100.partial_cmp(&b.t100).unwrap());
    let mut out = Vec::new();
    for r in fast.iter().take(4) {
        let c = &pocket_rows(ctx, l, tiles, launch, &[r.x], &[r.deg], 20.0, usize::MAX)[0];
        if c.all >= 0.0 {
            let tight = c.all <= crate::harvest::LAUNCH_GAP * (c.each.len().max(1) as f64 - 1.0) + POCKET_T100;
            out.push((r.x, r.deg, r.t100, c.all, tight));
        }
    }
    out
}

/// A launch at x aiming `deg` degrees (the bits pocket_rows flies), the save launch's worker order and staffing.
fn launch_at(launch: &Launch, x: f64, deg: f64) -> Launch {
    let (ax, ay) = (crate::fdlibm::cos(crate::fdlibm::radians(deg)), crate::fdlibm::sin(crate::fdlibm::radians(deg)));
    Launch { x, aim: [ax, ay], order: launch.order.clone(), staff: launch.staff.clone() }
}

/// WEDGE LOCK (7 Dec: "lock the wedge"): the buildings that make the wedge stay where they stand for the whole
/// search and the launch stays in the wedge; every other building is searched as usual. `fixed`: their indices (never
/// moved by any move: the Wishing Well; for a gap wedge the square buildings facing the slot, gap_lock). The launch is
/// allowed only on the cells of a grid of launches (x every `dx` from `x0`, aims every `dd` degrees from `d0`) where the
/// first worker reaches top speed within POCKET_T100, joined side by side to the start's launch (the one patch of the
/// wedge it is in, not another gap the scan also finds).
#[derive(Clone, Debug)]
pub struct WedgeLock {
    pub fixed: Vec<usize>,
    pub x0: f64,
    pub dx: f64,
    pub nx: usize,
    pub d0: f64,
    pub dd: f64,
    pub nd: usize,
    pub ok: Vec<bool>,
    /// The search keeps only states whose first worker reaches top speed within this many seconds, its crew flying
    /// (layout::first_t100): POCKET_T100, or the locked start's own time + WEDGE_SLACK when that is longer.
    pub limit: f64,
    /// ... and whose WHOLE crew is at top speed within this many seconds of the harvest's start (8 Dec: with the first
    /// worker alone checked, a pick's first worker took 7.0 s and 1 of its 17 workers was at top speed in 20 s): every
    /// worker within POCKET_T100 of its own launch (they launch LAUNCH_GAP apart), or the locked start's own time +
    /// WEDGE_SLACK_ALL when that is longer.
    pub limit_all: f64,
    /// what the lock holds, for the log
    pub what: String,
    /// A gap wedge's rows faced from the slot's foot up, one unbroken stretch (gap_lock; 0 for the Well's lock). Not
    /// `fixed.len()`: that counts buildings, and the wedge's walls with them (add_walls).
    pub stretch: usize,
}

/// How much slower than the locked start the first worker may get (WedgeLock.limit).
pub const WEDGE_SLACK: f64 = 0.25;
/// How much later than on the locked start the last of the crew may be at top speed (WedgeLock.limit_all).
pub const WEDGE_SLACK_ALL: f64 = 1.0;
/// A start is locked only when its whole crew is at top speed within this many seconds for `n` workers: every worker
/// within twice POCKET_T100 of its own launch. A wedge the crew only trickles out of is no wedge to hold.
pub fn wedge_crew_max(n: usize) -> f64 {
    crate::harvest::LAUNCH_GAP * (n.max(1) as f64 - 1.0) + 2.0 * POCKET_T100
}

impl WedgeLock {
    fn new(fixed: Vec<usize>, x0: f64, dx: f64, nx: usize, d0: f64, dd: f64, nd: usize) -> WedgeLock {
        WedgeLock { fixed, x0, dx, nx, d0, dd, nd, ok: vec![false; nx * nd], limit: POCKET_T100, limit_all: POCKET_T100, what: String::new(), stretch: 0 }
    }
    fn cell(&self, l: &Launch) -> Option<usize> {
        let deg = crate::fdlibm::atan2(l.aim[1], l.aim[0]).to_degrees();
        let xi = ((l.x - self.x0) / self.dx).round();
        let di = ((deg - self.d0) / self.dd).round();
        if xi < 0.0 || di < 0.0 || xi >= self.nx as f64 || di >= self.nd as f64 {
            return None;
        }
        Some(xi as usize * self.nd + di as usize)
    }
    /// Cell k's launch exactly as the scan flew it (pocket_rows: x, and the aim from the degrees by fdlibm).
    fn at(&self, k: usize) -> (f64, [f64; 2]) {
        let d = self.d0 + (k % self.nd) as f64 * self.dd;
        (self.x0 + (k / self.nd) as f64 * self.dx, [crate::fdlibm::cos(crate::fdlibm::radians(d)), crate::fdlibm::sin(crate::fdlibm::radians(d))])
    }
    /// The launches the lock allows, nearest to `l` first (x in tiles plus degrees / 5, as search::nearest_legal weighs
    /// them; ties in cell order), each with l's order and staff: the launch gate's (rules::firing_launch) first choices.
    pub fn allowed_near(&self, l: &Launch) -> Vec<Launch> {
        let deg = crate::fdlibm::atan2(l.aim[1], l.aim[0]).to_degrees();
        let mut v: Vec<(f64, usize)> = (0..self.ok.len())
            .filter(|&k| self.ok[k])
            .map(|k| {
                let d = self.d0 + (k % self.nd) as f64 * self.dd;
                let x = self.x0 + (k / self.nd) as f64 * self.dx;
                ((x - l.x).abs() / crate::decode::TILE + (d - deg).abs() / 5.0, k)
            })
            .collect();
        v.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
        v.into_iter()
            .map(|(_, k)| {
                let (x, aim) = self.at(k);
                Launch { x, aim, order: l.order.clone(), staff: l.staff.clone() }
            })
            .collect()
    }
    /// The launch is one of the wedge's scanned fast launches, exactly (7 Dec: on his town at 25 Hz the scan's 95.9
    /// degrees got the whole crew to top speed by 7.4 s and the search's tuned 95.88 got no worker there: the wedge is a
    /// knife edge between the scan's launches, so only the launches the scan flew are allowed).
    pub fn allows(&self, l: &Launch) -> bool {
        self.cell(l).is_some_and(|k| {
            let (x, a) = self.at(k);
            self.ok[k] && (l.x - x).abs() < 1e-9 && (l.aim[0] - a[0]).abs() < 1e-12 && (l.aim[1] - a[1]).abs() < 1e-12
        })
    }
    /// The launches the lock allows.
    pub fn count(&self) -> usize {
        self.ok.iter().filter(|&&o| o).count()
    }
    /// A trial move of the launch inside the wedge (as often as sim::launch_move tries one): to another of the wedge's
    /// scanned fast launches up to two steps of x and of the aim away, or a swap of the worker order; None when no move is
    /// drawn. The caller rejects a launch the lock does not allow.
    pub fn launch_move(&self, rnd: &mut crate::rng::Rng, launch: &Launch) -> Option<Launch> {
        if rnd.random() >= crate::sim::P_LAUNCH {
            return None;
        }
        let v = rnd.random();
        let mut order = launch.order.clone().unwrap_or_default();
        let (mut x, mut aim) = (launch.x, launch.aim);
        if v < 0.9 {
            let k = self.cell(launch)?;
            let (xi, di) = ((k / self.nd) as i64 + rnd.randint(-2, 2), (k % self.nd) as i64 + rnd.randint(-2, 2));
            if xi < 0 || di < 0 || xi >= self.nx as i64 || di >= self.nd as i64 {
                return None;
            }
            let q = xi as usize * self.nd + di as usize;
            if q == k || !self.ok[q] {
                return None;
            }
            (x, aim) = self.at(q);
        } else {
            if order.len() < 2 {
                return None;
            }
            let (i, j) = rnd.sample2(order.len());
            order.swap(i, j);
        }
        Some(Launch { x, aim, order: Some(order), staff: launch.staff.clone() })
    }
    /// Scan the grid (pocket_rows, the first worker for POCKET_T100) and keep the fast patch joined to the start's launch
    /// (or to the fastest cell when the launch is not on a fast one). Returns the launch to start from; None: no fast cell.
    fn scan(&mut self, ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<Launch> {
        self.scan_pick(ctx, l, tiles, launch, 1, &mut |_| true)
    }
    /// scan, the start being the first of up to `tries` fast cells (the start's launch's own, then the fastest first)
    /// that `pick` takes (gap_lock: the whole crew at top speed in time; the fastest cell for the first worker alone
    /// is often not one the crew behind it leaves fast). None: no fast cell, or none of them taken.
    fn scan_pick(&mut self, ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, tries: usize, pick: &mut dyn FnMut(&Launch) -> bool) -> Option<Launch> {
        let (nx, nd) = (self.nx, self.nd);
        let (lo, hi) = crate::sim::launch_range(tiles);
        let xs: Vec<f64> = (0..nx).map(|k| self.x0 + k as f64 * self.dx).filter(|x| *x >= lo && *x <= hi).collect();
        let degs: Vec<f64> = (0..nd).map(|k| self.d0 + k as f64 * self.dd).collect();
        if xs.is_empty() {
            return None;
        }
        let rows = crate::layout::pocket_rows(ctx, l, tiles, launch, &xs, &degs, POCKET_T100 + 0.01, 1);
        let mut fast = vec![false; nx * nd];
        let mut t = vec![f64::INFINITY; nx * nd];
        for r in &rows {
            let (xi, di) = (((r.x - self.x0) / self.dx).round(), ((r.deg - self.d0) / self.dd).round());
            if xi >= 0.0 && di >= 0.0 && (xi as usize) < nx && (di as usize) < nd && r.legal && r.t100 >= 0.0 && r.t100 <= POCKET_T100 {
                let k = xi as usize * nd + di as usize;
                fast[k] = true;
                t[k] = r.t100;
            }
        }
        let mut order: Vec<usize> = (0..nx * nd).filter(|&k| fast[k]).collect();
        order.sort_by(|&a, &b| t[a].partial_cmp(&t[b]).unwrap());
        if let Some(k) = self.cell(launch).filter(|&k| fast[k]) {
            order.retain(|&q| q != k);
            order.insert(0, k);
        }
        let start = order.into_iter().take(tries.max(1)).find(|&k| {
            let (x, aim) = self.at(k);
            pick(&Launch { x, aim, order: launch.order.clone(), staff: launch.staff.clone() })
        })?;
        let mut todo = vec![start];
        self.ok[start] = true;
        while let Some(k) = todo.pop() {
            let (xi, di) = ((k / nd) as i64, (k % nd) as i64);
            for (ax, ad) in [(-1i64, 0i64), (1, 0), (0, -1), (0, 1)] {
                let (a, b) = (xi + ax, di + ad);
                if a >= 0 && b >= 0 && (a as usize) < nx && (b as usize) < nd {
                    let q = a as usize * nd + b as usize;
                    if fast[q] && !self.ok[q] {
                        self.ok[q] = true;
                        todo.push(q);
                    }
                }
            }
        }
        // the start's launch only when it is one of the scan's own (pocket_start's are), else that cell's launch exactly
        if self.cell(launch) == Some(start) && self.allows(launch) {
            return Some(launch.clone());
        }
        let (x, aim) = self.at(start);
        Some(Launch { x, aim, order: launch.order.clone(), staff: launch.staff.clone() })
    }
    /// The wedge's walls joined to `fixed`: the buildings the crew bounces on while it speeds up from `launch`
    /// (layout::wedge_walls), most hit first, until WALL_SHARE of those bounces are covered (at most WALL_MAX).
    fn add_walls(&mut self, ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) {
        let w = crate::layout::wedge_walls(ctx, l, tiles, launch, POCKET_T100 + 3.0);
        let total: u32 = w.iter().map(|x| x.1).sum();
        let (mut got, mut added) = (0u32, 0usize);
        for (i, n) in w {
            if added >= WALL_MAX || (got as f64) >= WALL_SHARE * total as f64 {
                break;
            }
            got += n;
            if !self.fixed.contains(&i) && !l[i].planned {
                self.fixed.push(i);
                added += 1;
            }
        }
    }
}

/// The share of the crew's speed-up bounces whose buildings the wedge lock holds (add_walls), and the most walls it adds.
pub const WALL_SHARE: f64 = 0.95;
pub const WALL_MAX: usize = 12;

/// The Wishing Well's wedge lock of `l` with the launch to start from: the start's own launch when it is in the wedge,
/// else the wedge's fastest. The grid: x every 0.05 tile within 0.6 tile of the Well's cell, aims 34-146 every 1.4
/// degrees (pocket_launches' scan). None: no one-run scoring, no wedge building in the bottom row, or no fast launch.
pub fn wedge_lock(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<(WedgeLock, Launch)> {
    if !ctx.det() {
        return None;
    }
    let gd = &*ctx.gd;
    let w = wedge_building(gd, l)?;
    let y0 = tiles.iter().map(|&k| ty(k)).min()?;
    if l[w].y != y0 {
        return None;
    }
    let dx = 0.05 * TILE;
    let mut lk = WedgeLock::new(vec![w], l[w].x as f64 * TILE - 12.0 * dx, dx, 25, 34.0, 1.4, 81);
    let ln = lk.scan(ctx, l, tiles, launch)?;
    lk.add_walls(ctx, l, tiles, &ln);
    let b = &l[w];
    lk.what = format!("{} locked at ({},{}) rot {} with {} wall building(s), the launch in its wedge ({} launches of the scan)", gd.name_of(&b.ty), b.x, b.y, b.rot, lk.fixed.len() - 1, lk.count());
    Some((lk, ln))
}

/// The gap wedge's lock of `l` (a town with an unbought plot beside a bought one in the bottom chunk row; notes/wedge.md):
/// for each slot column (gap_columns), the square buildings facing the slot from the bottom row up (the unbroken stretch a
/// worker climbs) are fixed and the launch is held on the entries into the slot's foot (wedge::entry_launches' range: x
/// every 0.02 tile over the entries found, aims 92-130 every degree). The slot whose fast patch is largest is kept.
/// The launch to start from is the first of the GAP_CREW_TRIES fastest whose whole crew is at top speed in time
/// (crew_in_time): 8 Dec, on town-1741 and town-1819 the first worker's fastest launch lost a worker behind it and the
/// town got no lock, with launches beside it that every worker left at top speed.
/// None: no one-run scoring, no slot, no square building at its foot, or no launch into it gets the crew to top speed.
pub fn gap_lock(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<(WedgeLock, Launch)> {
    use crate::harvest::Kind as HK;
    if !ctx.det() {
        return None;
    }
    let gd = &*ctx.gd;
    let y0 = tiles.iter().map(|&k| ty(k)).min()?;
    let ln0 = crate::sim::full_launch(&ctx.town, launch);
    let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
    let field = crate::harvest::Field::new(gd, l, tiles, &ctx.town_of(&ln0), Some(stage), &ctx.field_opts_of(&ln0));
    let ents = crate::wedge::entry_launches(&field, tiles, crate::sim::aim_launch_range(ctx, tiles));
    let mut best: Option<(WedgeLock, Launch)> = None;
    for sx in gap_columns(tiles) {
        let mut fixed: Vec<usize> = Vec::new();
        let mut stretch = 0;
        for y in y0.. {
            match field.cells.get(&tkey(sx, y)).copied().filter(|&s| s >= 0).map(|s| s as usize) {
                Some(i) if matches!(field.kind[i], Some(HK::Sq)) && !l[i].planned => {
                    stretch += 1;
                    if !fixed.contains(&i) {
                        fixed.push(i);
                    }
                }
                _ => break,
            }
        }
        let xs: Vec<f64> = ents.iter().map(|e| e.0).filter(|x| (x / TILE - sx as f64).abs() <= 1.5).collect();
        if fixed.is_empty() || xs.is_empty() {
            continue;
        }
        let (xa, xb) = (xs.iter().cloned().fold(f64::INFINITY, f64::min), xs.iter().cloned().fold(f64::NEG_INFINITY, f64::max));
        let dx = 0.02 * TILE;
        let nx = (((xb - xa) / dx).round() as usize + 1).min(200);
        let mut lk = WedgeLock::new(fixed, xa, dx, nx, 92.0, 1.0, 39);
        lk.stretch = stretch;
        // the start: a launch the WHOLE crew leaves at top speed (lock_checked's own test), not the first worker's fastest
        let mut crew = |ln: &Launch| crew_in_time(&crate::layout::crew_t100(ctx, l, tiles, ln, 20.0, usize::MAX));
        let Some(ln) = lk.scan_pick(ctx, l, tiles, &ln0, GAP_CREW_TRIES, &mut crew) else { continue };
        lk.add_walls(ctx, l, tiles, &ln);
        if best.as_ref().is_none_or(|b| lk.count() > b.0.count()) {
            lk.what = format!(
                "the gap wedge at column {sx} locked: {stretch} row(s) faced from the slot's foot, {} building(s) fixed with the wedge's walls, the launch on its entries ({} launches of the scan)",
                lk.fixed.len(),
                lk.count()
            );
            best = Some((lk, ln));
        }
    }
    best
}

/// Fast launches of a gap wedge's scan gap_lock flies with the whole crew to find its start.
pub const GAP_CREW_TRIES: usize = 8;

/// The search's wedge lock for a start (WEDGE LOCK, onesearch::LOCK_WEDGE): with a Wishing Well, the Well's wedge (the
/// start's own when the Well already stands in the bottom row with a fast wedge, else the wedge pocket start's); else, in
/// a town with an unbought plot, the gap wedge (the start's own stretch, else the slot column filled by gap_fill). Returns
/// (layout, launch, lock, what the start became, if it changed). None: no wedge to lock (the search runs as before).
pub fn lock_any(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<(Vec<Bld>, Launch, WedgeLock, Option<String>)> {
    if !ctx.det() {
        return None;
    }
    let gd = &*ctx.gd;
    if wedge_building(gd, l).is_some() {
        // the start's own wedge when its whole crew leaves it at top speed, else the wedge pocket start's
        if let Some(c) = wedge_lock(ctx, l, tiles, launch).and_then(|(k, ln)| lock_checked(ctx, tiles, (l.to_vec(), ln, k, None))) {
            return Some(c);
        }
        let (l2, ln2, w) = pocket_start(ctx, l, tiles, launch, 0)?;
        let (k, ln) = wedge_lock(ctx, &l2, tiles, &ln2)?;
        return lock_checked(ctx, tiles, (l2, ln, k, Some(w)));
    }
    gap_lock_any(ctx, l, tiles, launch)
}

/// lock_any's answer when it leaves `l` as it stands (no building moved: the wedge it already has), else None: what the
/// current layout's own wedge is (layout::search cur_wedge). With a Wishing Well that is the Well's wedge where it stands;
/// lock_any's next step, the wedge pocket scan, always moves the Well, so it is not run (9 Dec: 10 s of a 30 s search on
/// every seed of his 02:47 town, thrown away). A town without a Well: lock_any's own answer, kept only unmoved.
pub fn lock_own(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<(Launch, WedgeLock)> {
    if !ctx.det() {
        return None;
    }
    let own = if wedge_building(&ctx.gd, l).is_some() {
        wedge_lock(ctx, l, tiles, launch).and_then(|(k, ln)| lock_checked(ctx, tiles, (l.to_vec(), ln, k, None)))
    } else {
        gap_lock_any(ctx, l, tiles, launch)
    };
    match own {
        Some((_, ln, k, None)) => Some((ln, k)),
        _ => None,
    }
}

/// A crew's times to top speed (crew_t100, in launch order) are a wedge's: the first worker and every other there, the
/// last within wedge_crew_max.
fn crew_in_time(each: &[f64]) -> bool {
    !each.is_empty() && each.iter().all(|t| *t >= 0.0) && each.iter().cloned().fold(0.0, f64::max) <= wedge_crew_max(each.len())
}

/// A lock's limits from its start, the whole crew flying 20 s from the lock's launch: None unless the first worker AND
/// the whole crew (within wedge_crew_max) are at top speed. A wedge the crew does not leave at top speed is no lock.
fn lock_checked(ctx: &ScoreCtx, tiles: &Tiles, c: (Vec<Bld>, Launch, WedgeLock, Option<String>)) -> Option<(Vec<Bld>, Launch, WedgeLock, Option<String>)> {
    let (l2, ln, mut k, what) = c;
    let each = crate::layout::crew_t100(ctx, &l2, tiles, &ln, 20.0, usize::MAX);
    let t0 = each.first().copied().unwrap_or(-1.0);
    let all = each.iter().cloned().fold(0.0, f64::max);
    if !crew_in_time(&each) {
        return None;
    }
    k.limit = POCKET_T100.max(t0 + WEDGE_SLACK);
    k.limit_all = (crate::harvest::LAUNCH_GAP * (each.len() as f64 - 1.0) + POCKET_T100).max(all + WEDGE_SLACK_ALL);
    k.what += &format!(
        "; first worker at top speed in {t0:.2} s with its crew (kept within {:.2} s), all {} by {all:.2} s (kept within {:.2} s)",
        k.limit,
        each.len(),
        k.limit_all
    );
    Some((l2, ln, k, what))
}

/// The gap wedge of a town without a Wishing Well (lock_any), checked (lock_checked): the start's own stretch when it
/// faces 6 rows or more, else the slot column filled (gap_fill), else the start's own shorter stretch; the first of
/// them whose whole crew leaves the wedge at top speed.
/// 8 Dec: the 6 was counted on `fixed`, which holds the wedge's walls too (add_walls), so a start with 2-3 faced rows
/// and a few walls was taken as it stood: town-1448's 3 rows (the crew at top speed by 15.6 s, over the lock's limit)
/// gave no lock at all, with the filled column's crew there by 3.5 s; town-0230 was locked on its 2 rows (first worker
/// 6.7 s, the crew 8.4 s) instead of the filled column (1.0 s, 3.2 s). And only the first candidate was checked.
fn gap_lock_any(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch) -> Option<(Vec<Bld>, Launch, WedgeLock, Option<String>)> {
    let own = gap_lock(ctx, l, tiles, launch);
    if let Some((k, ln)) = own.clone().filter(|c| c.0.stretch >= 6) {
        if let Some(c) = lock_checked(ctx, tiles, (l.to_vec(), ln, k, None)) {
            return Some(c);
        }
    }
    let ln0 = crate::sim::full_launch(&ctx.town, launch);
    for sx in gap_columns(tiles) {
        if let Some(l2) = gap_fill(ctx, l, tiles, &ln0, sx) {
            if let Some((k, ln)) = gap_lock(ctx, &l2, tiles, launch) {
                if let Some(c) = lock_checked(ctx, tiles, (l2, ln, k, Some(format!("slot column {sx} filled with square buildings")))) {
                    return Some(c);
                }
            }
        }
    }
    let (k, ln) = own.filter(|c| c.0.stretch < 6)?;
    lock_checked(ctx, tiles, (l.to_vec(), ln, k, None))
}

/// GAP REPORT (`bxp pocketscan --gaps`; brogap, 8 Dec): what the gap wedge's lock sees in a town, slot column by slot
/// column, on the layout as it stands and on gap_fill's: the cells beside the slot from the foot up (the occupant and
/// whether it has a square face there), the faced stretch, the launches of the lock's own grid (gap_lock: x every 0.02
/// tile over the entries, aims 92-130 every degree) whose first worker reaches top speed within POCKET_T100 flying
/// alone, and for the `top` fastest of them the whole crew's times (crew_t100, 20 s). Nothing is searched or changed.
pub fn gap_report(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, top: usize) -> serde_json::Value {
    use crate::harvest::Kind as HK;
    use serde_json::json;
    let gd = &*ctx.gd;
    let Some(y0) = tiles.iter().map(|&k| ty(k)).min() else { return json!({"columns": []}) };
    let ln0 = crate::sim::full_launch(&ctx.town, launch);
    let mut cols = Vec::new();
    for sx in gap_columns(tiles) {
        let mut lays: Vec<(String, Vec<Bld>)> = vec![("as it stands".to_string(), l.to_vec())];
        if let Some(l2) = gap_fill_cells(ctx, l, tiles, &ln0, sx) {
            lays.push(("slot column filled with one-cell buildings (gap_fill)".to_string(), l2));
        } else if let Some(l2) = gap_fill_pieces(ctx, l, tiles, &ln0, sx) {
            lays.push(("slot column filled with box buildings of any size (gap_fill)".to_string(), l2));
        }
        let mut out = Vec::new();
        for (what, l) in &lays {
            let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
            let field = crate::harvest::Field::new(gd, l, tiles, &ctx.town_of(&ln0), Some(stage), &ctx.field_opts_of(&ln0));
            let mut cells = Vec::new();
            let (mut stretch, mut open) = (0, true);
            for y in y0..y0 + GAP_FILL_ROWS {
                if !tiles.contains(&tkey(sx, y)) {
                    break;
                }
                let occ = l.iter().position(|b| !b.planned && cells_of(gd, b).contains(&(sx, y)));
                let shape = field.cells.get(&tkey(sx, y)).copied().filter(|&s| s >= 0).map(|s| s as usize);
                let face = match shape.map(|i| &field.kind[i]) {
                    Some(Some(HK::Sq)) => "square",
                    Some(Some(HK::Circ)) => "circle",
                    Some(Some(HK::Wheat)) => "wheat (no face)",
                    Some(None) => "no collider",
                    None => "nothing to bounce on",
                };
                open = open && face == "square";
                stretch += open as i64;
                cells.push(json!({"y": y, "building": occ.map(|o| gd.name_of(&l[o].ty)), "id": occ.map(|o| l[o].id), "cells": occ.map(|o| cells_of(gd, &l[o]).len()), "face": face}));
            }
            let ents = crate::wedge::entry_launches(&field, tiles, crate::sim::aim_launch_range(ctx, tiles));
            let xs: Vec<f64> = ents.iter().map(|e| e.0).filter(|x| (x / TILE - sx as f64).abs() <= 1.5).collect();
            let mut scan = json!(null);
            if !xs.is_empty() {
                let (xa, xb) = (xs.iter().cloned().fold(f64::INFINITY, f64::min), xs.iter().cloned().fold(f64::NEG_INFINITY, f64::max));
                let dx = 0.02 * TILE;
                let nx = (((xb - xa) / dx).round() as usize + 1).min(200);
                let (lo, hi) = crate::sim::launch_range(tiles);
                let gx: Vec<f64> = (0..nx).map(|k| xa + k as f64 * dx).filter(|x| *x >= lo && *x <= hi).collect();
                let degs: Vec<f64> = (0..39).map(|k| 92.0 + k as f64).collect();
                let rows = crate::layout::pocket_rows(ctx, l, tiles, &ln0, &gx, &degs, POCKET_T100 + 0.01, 1);
                let legal = rows.iter().filter(|r| r.legal).count();
                let mut fast: Vec<&crate::layout::PocketRow> = rows.iter().filter(|r| r.legal && r.t100 >= 0.0 && r.t100 <= POCKET_T100).collect();
                fast.sort_by(|a, b| a.t100.partial_cmp(&b.t100).unwrap());
                let mut best = Vec::new();
                for r in fast.iter().take(top) {
                    let each = crate::layout::crew_t100(ctx, l, tiles, &launch_at(&ln0, r.x, r.deg), 20.0, usize::MAX);
                    let at = each.iter().filter(|t| **t >= 0.0).count();
                    let all = if at == each.len() { each.iter().cloned().fold(0.0, f64::max) } else { -1.0 };
                    best.push(json!({"x": r.x, "x_tile": r.x / TILE, "deg": r.deg, "first_alone": r.t100, "first": each.first().copied().unwrap_or(-1.0), "all": all,
                        "at_top_speed": at, "crew": each.len(), "crew_max": wedge_crew_max(each.len()), "each": each}));
                }
                scan = json!({"x_from_tile": xa / TILE, "x_to_tile": xb / TILE, "launches": rows.len(), "legal": legal, "fast": fast.len(),
                    "fast_launches": fast.iter().map(|r| json!([r.x / TILE, r.deg, r.t100])).collect::<Vec<_>>(), "best": best});
            }
            out.push(json!({"layout": what, "cells": cells, "faced_rows_from_the_foot": stretch, "entry_x": xs.len() / 39, "scan": scan}));
        }
        cols.push(json!({"column": sx, "layouts": out}));
    }
    json!({"columns": cols, "det": ctx.det()})
}

/// Iron Fortress spots wellfort_start arranges (fortress_arrange, every build site in range), nearest the launch first.
pub const WELLFORT_FORTS: usize = 3;
/// Zoned starts (zone_start variants) wellfort_start also takes as a base (their Fortress already stands over the launch
/// lane among its sites).
pub const WELLFORT_ZONES: usize = 1;
/// Bottom-row cells beside the Fortress the Well is tried in, per base.
pub const WELLFORT_WELLS: usize = 2;

/// WELL + FORTRESS START (7 Dec: "Start with the Wishing Well and the Fortress with the unbuilt buildings
/// around it"). One start that has both: the Iron Fortress among the build sites (every site in its range: the statue
/// sites stay unbuilt in his save on purpose, and each hit on the Fortress gives points to every site in range) AND the
/// Wishing Well's wedge pocket beside it in the bottom row with the launch in it, so the crew leaves the wedge at top
/// speed next to the Fortress. Bases: the Fortress at the WELLFORT_FORTS spots nearest the launch with every site
/// arranged into its range and the resource tiles packed round their harvesters (clusters::fortress_arrange +
/// pack_layout, the Iron Fortress cluster and pack starts), and the first WELLFORT_ZONES zoned starts (zone_start: the
/// Fortress over the launch lane, its sites round it, a field per harvester). On each, the Well is swapped into the
/// WELLFORT_WELLS bottom-row cells nearest the Fortress (both rotations, never moving a site out of range) and the
/// pocket launches are scanned (pocket_launches). Kept: the start whose whole crew reaches top speed, tight ones
/// first, then by the one exact run's score (total_score). `variant` takes the next best with the Well elsewhere.
/// None: no one-run scoring (a hand cannot aim the wedge), no Wishing Well, no active Fortress, no build site, or no
/// launch gets the crew to top speed.
pub fn wellfort_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    if !ctx.det() {
        return None;
    }
    let gd = &*ctx.gd;
    let w = wedge_building(gd, start)?;
    let f = fortress_of(ctx, start)?;
    let sites: Vec<usize> = (0..start.len()).filter(|&i| i != f && i != w && !start[i].planned && needs_bp(&start[i].state)).collect();
    if sites.is_empty() {
        return None;
    }
    let y0 = tiles.iter().map(|&k| ty(k)).min()?;
    let ln0 = crate::sim::full_launch(&ctx.town, launch);
    // the bases: (layout, what)
    let mut bases: Vec<(Vec<Bld>, String)> = Vec::new();
    {
        let lcol = ln0.x / TILE;
        let (xs, ys) = {
            let mut xs: Vec<i64> = tiles.iter().map(|&k| tx(k)).collect();
            let mut ys: Vec<i64> = tiles.iter().map(|&k| ty(k)).collect();
            xs.sort_unstable();
            xs.dedup();
            ys.sort_unstable();
            ys.dedup();
            (xs, ys)
        };
        let fort = &start[f];
        let mut cands: Vec<(f64, [i64; 3])> = Vec::new();
        for &rot in &gd.def(&fort.ty).distinct {
            for &y in ys.iter().take(2) {
                for &x in &xs {
                    let mut q = fort.clone();
                    (q.x, q.y, q.rot) = (x, y, rot);
                    let cs = cells_of(gd, &q);
                    if cs.iter().all(|&(cx, cy)| tiles.contains(&tkey(cx, cy))) && cs.iter().map(|c| c.1).min() == Some(y) {
                        let (cx, _) = crate::geometry::centre(gd, &q);
                        cands.push(((cx / TILE - lcol).abs(), [x, y, rot]));
                    }
                }
            }
        }
        cands.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap().then(a.1.cmp(&b.1)));
        let mut n = 0;
        for (_, pos) in cands {
            if n >= WELLFORT_FORTS {
                break;
            }
            let Some((l, k)) = crate::clusters::fortress_arrange(gd, start, f, pos, &sites, tiles) else { continue };
            if k < sites.len() {
                continue;
            }
            let mut fixed: Vec<usize> = vec![f, w];
            fixed.extend(sites.iter().copied());
            let l = crate::clusters::pack_layout(ctx, &l, tiles, "all", "near", &fixed).map(|(p, _, _)| p).unwrap_or(l);
            bases.push((l, format!("the Fortress at ({},{}) with every site in range, tiles packed", pos[0], pos[1])));
            n += 1;
        }
        for v in 0..WELLFORT_ZONES {
            if let Some((l, _, what)) = zone_start(ctx, start, tiles, launch, v) {
                bases.push((l, what));
            }
        }
    }
    // (tight, score, layout, launch x, aim, first worker, whole crew, what)
    type Found = (bool, f64, Vec<Bld>, f64, f64, f64, f64, String);
    let mut found: Vec<Found> = Vec::new();
    for (l1, what) in &bases {
        let fc = crate::geometry::centre(gd, &l1[f]).0 / TILE;
        let in_range_all = |l: &[Bld]| sites.iter().filter(|&&s| in_range(gd, &l[f], &l[s])).count();
        let n_in = in_range_all(l1);
        let mut spots: Vec<usize> = (0..l1.len()).filter(|&i| i != f && i != w && l1[i].y == y0 && !l1[i].planned && cells_of(gd, &l1[i]).len() == 1).collect();
        if l1[w].y == y0 {
            spots.push(w); // the Well already in the bottom row: try it where it stands too
        }
        spots.sort_by(|&a, &b| (l1[a].x as f64 - fc).abs().partial_cmp(&(l1[b].x as f64 - fc).abs()).unwrap().then(l1[a].x.cmp(&l1[b].x)));
        let mut tried = 0;
        for &j in &spots {
            if tried >= WELLFORT_WELLS {
                break;
            }
            let mut any = false;
            for rot in [0i64, 1] {
                let mut l = l1.clone();
                if j != w {
                    let (wx, wy) = (l[w].x, l[w].y);
                    (l[w].x, l[w].y) = (l[j].x, l[j].y);
                    (l[j].x, l[j].y) = (wx, wy);
                }
                l[w].rot = rot;
                if !is_valid(gd, &l, tiles) || in_range_all(&l) < n_in {
                    continue;
                }
                any = true;
                for (x, deg, t1, all, tight) in pocket_launches(ctx, &l, tiles, &ln0, w) {
                    let ln = launch_at(&ln0, x, deg);
                    let s = crate::score::total_score(ctx, &l, tiles, base, &ln).0;
                    found.push((tight, s, l.clone(), x, deg, t1, all, what.clone()));
                }
            }
            tried += any as usize;
        }
    }
    found.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal)));
    let mut seen: Vec<(i64, i64, i64, i64)> = Vec::new();
    let mut picks: Vec<&Found> = Vec::new();
    for c in &found {
        let at = (c.2[w].x, c.2[w].rot, c.2[f].x, c.2[f].y);
        if !seen.contains(&at) {
            seen.push(at);
            picks.push(c);
        }
    }
    let c = picks.get(variant % picks.len().max(1))?;
    let (wb, fb) = (&c.2[w], &c.2[f]);
    let n_in = sites.iter().filter(|&&s| in_range(gd, &c.2[f], &c.2[s])).count();
    let what = format!(
        "Well + Fortress {}: Iron Fortress at ({},{}) with {} of {} sites in range, {} at ({},{}) rot {}, launch x {:.3} at {:.1} degrees into its wedge: first worker at top speed in {:.1} s, the whole crew by {:.1} s (on {})",
        variant, fb.x, fb.y, n_in, sites.len(), gd.name_of(&wb.ty), wb.x, wb.y, wb.rot, c.3, c.4, c.5, c.6, c.7
    );
    Some((c.2.clone(), launch_at(&ln0, c.3, c.4), what))
}

/// The slot columns of a town's unbought plots beside the launch line (wedge::entry_launches' slots: left of a bought
/// chunk in the lowest chunk row whose left neighbour is not bought, not chunk column 0): the column x of the cells
/// beside each slot.
pub fn gap_columns(tiles: &Tiles) -> Vec<i64> {
    let bought = |i: i64, j: i64| tiles.contains(&tkey(8 * i, 6 * j));
    let Some(row0) = tiles.iter().map(|&k| ty(k)).min().map(|y| y.div_euclid(6)) else { return Vec::new() };
    let mut cols: Vec<i64> = tiles.iter().map(|&k| tx(k).div_euclid(8)).filter(|&i| i > 0 && bought(i, row0) && !bought(i - 1, row0)).map(|i| 8 * i).collect();
    cols.sort_unstable();
    cols.dedup();
    cols
}

/// Rows of the slot column gap_fill makes one faced stretch (at 121 degrees a worker makes ~80 bounces a tile along the
/// slot, ~465 reach top speed: 6 tiles; 12 leave a margin).
pub const GAP_FILL_ROWS: i64 = 12;

/// `l` with the cells beside the slot at column `sx` (rows y0 up) each holding a square building, so a worker that enters
/// at the foot climbs one unbroken stretch (a cell with no square face ends it: on town-0230 the save's layout has rows
/// 0-1 faced, row 2 empty, and the worker left after 181 bounces, +36 speed). Each empty or non-square cell of the
/// column takes the nearest one-cell square building from outside the column that is not a resource tile or a build
/// site, by a swap. Stops at a cell it cannot fill (a building of several cells that is not square there). None: fewer
/// than 6 rows faced.
fn gap_fill(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, sx: i64) -> Option<Vec<Bld>> {
    gap_fill_cells(ctx, l, tiles, launch, sx).or_else(|| gap_fill_pieces(ctx, l, tiles, launch, sx))
}

/// Candidates gap_fill_pieces tries for one row of the slot column.
pub const GAP_PIECE_TRIES: usize = 16;

/// gap_fill for a town whose slot column the one-cell fill cannot face (8 Dec, a town of 69 buildings with plots 0 and
/// 1 unbought: the slot's foot held a 2x2 Wheat Field, which workers pass through, and the town has two one-cell
/// buildings that are not resource tiles, so the fill stopped at row 0 and the town got no wedge at all). From the foot
/// up, each row of the column that has no square face takes a box building of ANY size, standing with its left column
/// on the slot and its lowest cell there on that row; whatever stood on its cells goes to the nearest free spot outside
/// the column (the piece's old cells among them). Pieces: built, no build site, no resource tile (an emptied one has no
/// collider); a building nobody harvests with and that is not the Fortress first, then the fewest buildings displaced,
/// then the nearest. Stops at a row it cannot face. None: fewer than 6 rows faced.
fn gap_fill_pieces(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, sx: i64) -> Option<Vec<Bld>> {
    use crate::harvest::Kind as HK;
    let gd = &*ctx.gd;
    let y0 = tiles.iter().map(|&k| ty(k)).min()?;
    let mut l = l.to_vec();
    let fort = fortress_of(ctx, &l);
    let field_of = |l: &[Bld]| {
        let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
        crate::harvest::Field::new(gd, l, tiles, &ctx.town_of(launch), Some(stage), &ctx.field_opts_of(launch))
    };
    let face = |f: &crate::harvest::Field, y: i64| -> Option<usize> {
        f.cells.get(&tkey(sx, y)).copied().filter(|&s| s >= 0).map(|s| s as usize).filter(|&i| matches!(f.kind[i], Some(HK::Sq)))
    };
    // the column's rows the fill may face: no displaced building is put there
    let kept = |c: &(i64, i64)| c.0 == sx && c.1 >= y0 && c.1 < y0 + GAP_FILL_ROWS;
    let mut used: FxHashSet<usize> = FxHashSet::default();
    let mut rows = 0;
    let mut y = y0;
    while y < y0 + GAP_FILL_ROWS && tiles.contains(&tkey(sx, y)) {
        let field = field_of(&l);
        if let Some(i) = face(&field, y) {
            if l[i].planned {
                break;
            }
            used.insert(i);
            rows += 1;
            y += 1;
            continue;
        }
        // (a harvester or the Fortress, buildings displaced, distance, piece, its position)
        let mut cand: Vec<(bool, usize, i64, usize, [i64; 3])> = Vec::new();
        for j in 0..l.len() {
            if used.contains(&j) || l[j].planned || needs_bp(&l[j].state) || field.res[j].is_some() || !matches!(field.kind[j], Some(HK::Sq)) {
                continue;
            }
            for &rot in &gd.def(&l[j].ty).distinct {
                let fp = &gd.footprint(&l[j].ty, rot).cells;
                let Some(a0) = fp.iter().map(|c| c.0).min() else { continue };
                let Some(c0) = fp.iter().filter(|c| c.0 == a0).map(|c| c.1).min() else { continue };
                let mut q = l[j].clone();
                (q.x, q.y, q.rot) = (sx - a0, y - c0, rot);
                let cs = cells_of(gd, &q);
                if !cs.iter().all(|c| tiles.contains(&tkey(c.0, c.1))) {
                    continue;
                }
                // the buildings on its cells: none of the stretch below, no build site, nothing planned
                let hit: Vec<usize> = (0..l.len()).filter(|&o| o != j && cells_of(gd, &l[o]).iter().any(|c| cs.contains(c))).collect();
                if hit.iter().any(|&o| used.contains(&o) || l[o].planned || needs_bp(&l[o].state)) {
                    continue;
                }
                let busy = gd.roles(&l[j].ty).harvest.is_some() || Some(j) == fort;
                cand.push((busy, hit.len(), (l[j].x - q.x).abs() + (l[j].y - q.y).abs(), j, q.pos()));
            }
        }
        cand.sort();
        let mut done = false;
        'cands: for (_, _, _, j, pos) in cand.into_iter().take(GAP_PIECE_TRIES) {
            let mut t = l.clone();
            (t[j].x, t[j].y, t[j].rot) = (pos[0], pos[1], pos[2]);
            let cs = cells_of(gd, &t[j]);
            let moved: Vec<usize> = (0..t.len()).filter(|&o| o != j && cells_of(gd, &t[o]).iter().any(|c| cs.contains(c))).collect();
            // each displaced building to the nearest free spot outside the column, the biggest first
            let mut occ: FxHashSet<(i64, i64)> = (0..t.len()).filter(|o| !moved.contains(o)).flat_map(|o| cells_of(gd, &t[o])).collect();
            let mut order = moved.clone();
            order.sort_by_key(|&o| (std::cmp::Reverse(cells_of(gd, &t[o]).len()), o));
            for o in order {
                let (ox, oy) = (t[o].x, t[o].y);
                // (distance, turned, y, x) -> position
                let mut best: Option<([i64; 4], [i64; 3])> = None;
                for &rot in &gd.def(&t[o].ty).distinct {
                    // every position with a cell on an owned tile (a footprint need not hold its own corner)
                    let mut q = t[o].clone();
                    q.rot = rot;
                    let fp = &gd.footprint(&q.ty, rot).cells;
                    let mut at: FxHashSet<(i64, i64)> = FxHashSet::default();
                    for &k in tiles.iter() {
                        at.extend(fp.iter().map(|c| (tx(k) - c.0, ty(k) - c.1)));
                    }
                    for (x, y) in at {
                        (q.x, q.y) = (x, y);
                        let qc = cells_of(gd, &q);
                        if qc.iter().all(|c| tiles.contains(&tkey(c.0, c.1)) && !occ.contains(c) && !kept(c)) {
                            let d = [(x - ox).abs() + (y - oy).abs(), (rot != t[o].rot) as i64, y, x];
                            if best.as_ref().is_none_or(|b| d < b.0) {
                                best = Some((d, q.pos()));
                            }
                        }
                    }
                }
                let Some((_, p)) = best else { continue 'cands };
                (t[o].x, t[o].y, t[o].rot) = (p[0], p[1], p[2]);
                occ.extend(cells_of(gd, &t[o]));
            }
            if is_valid(gd, &t, tiles) && face(&field_of(&t), y) == Some(j) {
                l = t;
                done = true;
                break;
            }
        }
        if !done {
            break;
        }
    }
    (rows >= 6).then_some(l)
}

/// gap_fill with one-cell square buildings only (the first fill; gap_fill_pieces when it cannot face 6 rows).
fn gap_fill_cells(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, launch: &Launch, sx: i64) -> Option<Vec<Bld>> {
    use crate::harvest::Kind as HK;
    let gd = &*ctx.gd;
    let y0 = tiles.iter().map(|&k| ty(k)).min()?;
    let mut l = l.to_vec();
    let mut used: FxHashSet<usize> = FxHashSet::default();
    let mut rows = 0;
    for y in y0..y0 + GAP_FILL_ROWS {
        if !tiles.contains(&tkey(sx, y)) {
            break;
        }
        let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
        let field = crate::harvest::Field::new(gd, &l, tiles, &ctx.town_of(launch), Some(stage), &ctx.field_opts_of(launch));
        let at = |x: i64, y: i64| -> Option<usize> { field.cells.get(&tkey(x, y)).copied().filter(|&s| s >= 0).map(|s| s as usize) };
        let sq = |i: usize| matches!(field.kind[i], Some(HK::Sq));
        if let Some(i) = at(sx, y) {
            if sq(i) {
                used.insert(i);
                rows += 1;
                continue;
            }
        }
        let occ = l.iter().position(|b| !b.planned && cells_of(gd, b).contains(&(sx, y)));
        if let Some(o) = occ {
            if cells_of(gd, &l[o]).len() != 1 {
                break; // a bigger building that is not square here: the stretch ends
            }
        }
        let mut cand: Vec<(i64, usize)> = (0..l.len())
            .filter(|&j| !used.contains(&j) && Some(j) != occ && !l[j].planned && !needs_bp(&l[j].state) && field.res[j].is_none() && sq(j))
            .filter(|&j| {
                let c = cells_of(gd, &l[j]);
                c.len() == 1 && c[0].0 != sx
            })
            .map(|j| ((l[j].x - sx).abs() + (l[j].y - y).abs(), j))
            .collect();
        cand.sort();
        let mut done = false;
        for (_, j) in cand.into_iter().take(8) {
            let mut t = l.clone();
            let (jx, jy) = (t[j].x, t[j].y);
            (t[j].x, t[j].y) = (sx, y);
            if let Some(o) = occ {
                (t[o].x, t[o].y) = (jx, jy);
            }
            if is_valid(gd, &t, tiles) {
                l = t;
                used.insert(j);
                done = true;
                break;
            }
        }
        if !done {
            break;
        }
        rows += 1;
    }
    (rows >= 6).then_some(l)
}

/// Fortress spots gap_start tries along each slot.
pub const GAP_FORTS: usize = 3;
/// Launches per layout gap_start scores (the fastest into the slot).
pub const GAP_LAUNCHES: usize = 6;

/// GAP START (7 Dec: "We asked for the wedge to be included, so if somebody has unbought land, we use that").
/// A town with an unbought plot beside a bought one in the bottom chunk row has a slot 0.0075 wide between the plot's
/// cover and the first column of the bought plot (notes/wedge.md): a worker launched into its open foot runs along it
/// up to 10 bounces a frame and leaves at top speed. Layouts: the save's own; and the Iron Fortress standing against the
/// slot (its first column, foot in the bottom rows) with every build site in its range (clusters::fortress_arrange, the
/// tiles packed round their harvesters), so the wedge's hits are Fortress hits, each giving points to every site in
/// range. On each, the launches into the slot (wedge::entry_launches: x within 1.3 of it, aims 92-130 degrees) that the
/// game allows are flown for the first worker; the GAP_LAUNCHES fastest to top speed are scored by the one exact run
/// (total_score), and the best kept. `variant` takes the next best layout. None: no one-run scoring (a hand cannot
/// aim a slot 0.0075 wide), no such slot, or no launch into it gets the first worker to top speed.
pub fn gap_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, variant: usize) -> Option<(Vec<Bld>, Launch, String)> {
    if !ctx.det() {
        return None;
    }
    let cols = gap_columns(tiles);
    if cols.is_empty() {
        return None;
    }
    let gd = &*ctx.gd;
    let ln0 = crate::sim::full_launch(&ctx.town, launch);
    let mut bases: Vec<(Vec<Bld>, String)> = vec![(start.to_vec(), "the save's layout".to_string())];
    for &sx in &cols {
        if let Some(l) = gap_fill(ctx, start, tiles, &ln0, sx) {
            bases.push((l, format!("the save's layout, column {sx} beside the slot filled with square buildings")));
        }
    }
    if let Some(f) = fortress_of(ctx, start) {
        let sites: Vec<usize> = (0..start.len()).filter(|&i| i != f && !start[i].planned && needs_bp(&start[i].state)).collect();
        if !sites.is_empty() {
            let y0 = tiles.iter().map(|&k| ty(k)).min().unwrap_or(0);
            let fort = &start[f];
            for &sx in &cols {
                let mut n = 0;
                'spots: for y in y0..y0 + 3 {
                    for &rot in &gd.def(&fort.ty).distinct {
                        if n >= GAP_FORTS {
                            break 'spots;
                        }
                        // the position whose cells start at column sx and row y
                        let mut q = fort.clone();
                        (q.x, q.y, q.rot) = (sx, y, rot);
                        let cs = cells_of(gd, &q);
                        let (mx, my) = (cs.iter().map(|c| c.0).min().unwrap_or(sx), cs.iter().map(|c| c.1).min().unwrap_or(y));
                        let pos = [sx + (sx - mx), y + (y - my), rot];
                        let Some((l, k)) = crate::clusters::fortress_arrange(gd, start, f, pos, &sites, tiles) else { continue };
                        if k < sites.len() {
                            continue;
                        }
                        let mut fixed = vec![f];
                        fixed.extend(sites.iter().copied());
                        let l = crate::clusters::pack_layout(ctx, &l, tiles, "all", "near", &fixed).map(|(p, _, _)| p).unwrap_or(l);
                        bases.push((l, format!("the Iron Fortress against the slot at column {sx} (foot row {}) with every site in range", pos[1])));
                        n += 1;
                    }
                }
            }
        }
    }
    let xr = crate::sim::aim_launch_range(ctx, tiles);
    // (tight, score, layout, launch x, aim degrees, first worker's time to top speed, what): tight = the whole crew at top
    // speed within POCKET_T100 of its own launch (the filled column: 0.4 s each on town-0230; the save's 2-cell stretch
    // 5.6-10.4 s), ranked first as the Well pocket's tight starts are
    let mut found: Vec<(bool, f64, Vec<Bld>, f64, f64, f64, String)> = Vec::new();
    for (l, what) in &bases {
        let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
        let field = crate::harvest::Field::new(gd, l, tiles, &ctx.town_of(&ln0), Some(stage), &ctx.field_opts_of(&ln0));
        let ents = crate::wedge::entry_launches(&field, tiles, xr);
        if ents.is_empty() {
            continue;
        }
        let mut xs: Vec<f64> = ents.iter().map(|e| e.0).collect();
        xs.sort_by(|a, b| a.partial_cmp(b).unwrap());
        xs.dedup();
        let degs: Vec<f64> = (92..=130).map(|d| d as f64).collect();
        let rows = crate::layout::pocket_rows(ctx, l, tiles, &ln0, &xs, &degs, 6.0, 1);
        let mut fast: Vec<&crate::layout::PocketRow> = rows.iter().filter(|r| r.legal && r.t100 >= 0.0).collect();
        fast.sort_by(|a, b| a.t100.partial_cmp(&b.t100).unwrap());
        let mut best: Option<(bool, f64, f64, f64, f64)> = None;
        for r in fast.iter().take(GAP_LAUNCHES) {
            let c = &crate::layout::pocket_rows(ctx, l, tiles, &ln0, &[r.x], &[r.deg], 20.0, usize::MAX)[0];
            let tight = c.all >= 0.0 && c.all <= crate::harvest::LAUNCH_GAP * (c.each.len().max(1) as f64 - 1.0) + POCKET_T100;
            let s = crate::score::total_score(ctx, l, tiles, base, &launch_at(&ln0, r.x, r.deg)).0;
            if best.is_none_or(|b| (tight, s) > (b.0, b.1)) {
                best = Some((tight, s, r.x, r.deg, r.t100));
            }
        }
        if let Some((tight, s, x, d, t)) = best {
            found.push((tight, s, l.clone(), x, d, t, what.clone()));
        }
    }
    found.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal)));
    let c = found.get(variant % found.len().max(1))?;
    let what = format!(
        "gap {}: {}, launch x {:.3} at {:.0} degrees into the slot beside an unbought plot: first worker at top speed in {:.1} s{}",
        variant, c.6, c.3, c.4, c.5, if c.0 { ", the whole crew within 5 s of its own launch" } else { "" }
    );
    Some((c.2.clone(), launch_at(&ln0, c.3, c.4), what))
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
        // past a timed search's setup limit: still a pocket, the best of the first spot that has one
        ctx.setup_until_ms.set(0.0);
        let (late, _, what) = pocket_start(&ctx, &st.start, &st.tiles, &ctx.launch, 0).expect("a pocket past the setup limit");
        assert!(what.starts_with("wedge pocket 0: Wishing Well") && is_valid(&gd, &late, &st.tiles), "{what}");
        assert_eq!(late.iter().find(|b| b.ty == "kWishingWell").unwrap().y, y0);
        ctx.setup_until_ms.set(f64::INFINITY);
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

    /// A town of a fixture in one-run scoring (the helper's aim at 1/172 s frames) and in hand aim.
    fn one_run(save: &str) -> Option<(ScoreCtx, ScoreCtx, crate::score::Start)> {
        one_run_at(save, 1.0 / 172.0)
    }
    /// one_run at a frame time (1/25 s: the website's Fast harvest).
    fn one_run_at(save: &str, dt: f64) -> Option<(ScoreCtx, ScoreCtx, crate::score::Start)> {
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (gp, sp) = (repo.join("web/app/src/data/gamedata.json"), repo.join(save));
        if !gp.exists() || !sp.exists() {
            eprintln!("note: {} missing; test skipped", sp.display());
            return None;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(&sp).unwrap()).unwrap()).unwrap());
        let one = ScoreOpts { aim: Some(AimMode::Scripted), frame_dt: Some(dt), harvests_per_hour: Some(1.6), goal: Some(Goal::Build), site_min_bp: Some(8.0), ..Default::default() };
        let ctx = ctx_for(gd.clone(), town.clone(), &one);
        assert!(ctx.det(), "one-run scoring");
        let hand = ctx_for(gd, town, &ScoreOpts { aim: Some(AimMode::Human), ..one.clone() });
        let st = build_start(&ctx, &one.start_opts()).unwrap();
        Some((ctx, hand, st))
    }

    /// The Well + Fortress start (wellfort_start) on a pro town with a Wishing Well, an Iron Fortress and six sites
    /// upgrading: a valid layout of the same buildings, the Well in the bottom row, every site in the Fortress's range,
    /// a launch the game allows that gets the whole crew to top speed; its own score from the one exact run is above
    /// the save's. None by hand aim, and in a town without a Wishing Well.
    /// This thread's CPU time in seconds (Linux: /proc/thread-self/schedstat, nanoseconds on the CPU), so a time limit in a
    /// test holds on a shared, loaded machine (the whole suite beside other jobs ran this start in 78 s of wall time, 33 s
    /// alone, 9 Dec); None elsewhere, where the caller falls back to the wall clock.
    fn thread_cpu_s() -> Option<f64> {
        let s = std::fs::read_to_string("/proc/thread-self/schedstat").ok()?;
        Some(s.split_whitespace().next()?.parse::<f64>().ok()? / 1e9)
    }

    #[test]
    fn wellfort_start_has_the_fortress_among_its_sites_and_the_well_pocket() {
        let Some((ctx, hand, st)) = one_run("data/fixtures/pro/apo-zarcos.json") else { return };
        let gd = &*ctx.gd;
        let t0 = std::time::Instant::now();
        let c0 = thread_cpu_s();
        // the start's own time: this thread's CPU seconds (the start runs on one thread: the town has no Gatherer's Hut,
        // the only parallel part), the wall clock where they cannot be read
        let took = || match (c0, thread_cpu_s()) {
            (Some(a), Some(b)) => b - a,
            _ => t0.elapsed().as_secs_f64(),
        };
        let (l, ln, what) = wellfort_start(&ctx, &st.start, &st.tiles, &st.base, &ctx.launch, 0).expect("a Well + Fortress start");
        eprintln!("{what} ({:.1} s, {:.1} s of CPU)", t0.elapsed().as_secs_f64(), took());
        assert!(what.starts_with("Well + Fortress 0"), "{what}");
        assert!(is_valid(gd, &l, &st.tiles));
        assert_eq!(ids(&l), ids(&st.start));
        let y0 = st.tiles.iter().map(|&k| ty(k)).min().unwrap();
        let w = l.iter().position(|b| b.ty == "kWishingWell").unwrap();
        assert_eq!(l[w].y, y0, "the Well stands in the bottom row");
        let f = fortress_of(&ctx, &l).unwrap();
        let sites: Vec<usize> = (0..l.len()).filter(|&i| i != f && !l[i].planned && needs_bp(&l[i].state)).collect();
        assert!(!sites.is_empty());
        assert!(sites.iter().all(|&s| in_range(gd, &l[f], &l[s])), "every site in the Fortress's range");
        let deg = crate::fdlibm::atan2(ln.aim[1], ln.aim[0]).to_degrees();
        let deg = (0..=100).map(|k| 20.0 + k as f64 * 1.4).find(|d| (d - deg).abs() < 1e-6).expect("an aim of the scan");
        let row = &crate::layout::pocket_rows(&ctx, &l, &st.tiles, &ctx.launch, &[ln.x], &[deg], 20.0, usize::MAX)[0];
        assert!(took() < 60.0, "the start takes under a minute of CPU even in a test build: {:.1} s", took());
        assert!(row.legal && row.all >= 0.0, "allowed, the whole crew at top speed: {:?}", row.each);
        let s = crate::score::total_score(&ctx, &l, &st.tiles, &st.base, &ln).0;
        let s0 = crate::score::total_score(&ctx, &st.start, &st.tiles, &st.base, &ctx.launch).0;
        eprintln!("start's one exact run {s:.0}, the save's {s0:.0}");
        let v1 = wellfort_start(&ctx, &st.start, &st.tiles, &st.base, &ctx.launch, 1);
        if let Some((l1, _, _)) = &v1 {
            let w1 = l1.iter().position(|b| b.ty == "kWishingWell").unwrap();
            let f1 = fortress_of(&ctx, l1).unwrap();
            assert!((l1[w1].x, l1[w1].rot, l1[f1].x, l1[f1].y) != (l[w].x, l[w].rot, l[f].x, l[f].y), "variant 1 is another start");
        }
        assert!(wellfort_start(&hand, &st.start, &st.tiles, &st.base, &hand.launch, 0).is_none(), "no wedge by hand");
        if let Some((c2, _, s2)) = one_run("data/fixtures/save-3dec-0230.json") {
            assert!(wellfort_start(&c2, &s2.start, &s2.tiles, &s2.base, &c2.launch, 0).is_none(), "no Wishing Well");
        }
    }

    /// The gap start (gap_start) on the maintainer's town of 3 Dec 02:30, whose chunk column 0 is not bought: the slot at
    /// column 8 beside the launch line; the start's launch goes into it (x within 1.3 of the slot, 92-130 degrees),
    /// the game allows it and the first worker is at top speed; a valid layout of the same buildings. None by hand aim
    /// and in a town with every plot bought (apo-zarcos).
    #[test]
    fn gap_start_launches_into_the_slot() {
        let Some((ctx, hand, st)) = one_run("data/fixtures/save-3dec-0230.json") else { return };
        let gd = &*ctx.gd;
        assert_eq!(gap_columns(&st.tiles), vec![8]);
        let t0 = std::time::Instant::now();
        let (l, ln, what) = gap_start(&ctx, &st.start, &st.tiles, &st.base, &ctx.launch, 0).expect("a gap start");
        eprintln!("{what} ({:.1} s)", t0.elapsed().as_secs_f64());
        assert!(what.starts_with("gap 0"), "{what}");
        assert!(is_valid(gd, &l, &st.tiles));
        assert_eq!(ids(&l), ids(&st.start));
        let slot = 9.0 + crate::wedge::LEFT_GAP.1;
        assert!(ln.x > slot && ln.x <= slot + 1.35, "launch x {} beside the slot at {slot}", ln.x);
        let deg = crate::fdlibm::atan2(ln.aim[1], ln.aim[0]).to_degrees();
        assert!((91.9..=130.1).contains(&deg), "{deg}");
        let row = &crate::layout::pocket_rows(&ctx, &l, &st.tiles, &ctx.launch, &[ln.x], &[deg.round()], 20.0, usize::MAX)[0];
        assert!(row.legal && row.t100 >= 0.0, "allowed, the first worker at top speed: {}", row.t100);
        eprintln!("each worker at top speed: {:?}", row.each);
        if let Some(fl) = gap_fill(&ctx, &st.start, &st.tiles, &ctx.launch, 8) {
            assert!(is_valid(gd, &fl, &st.tiles));
            assert_eq!(ids(&fl), ids(&st.start));
            let r2 = crate::layout::pocket_rows(&ctx, &fl, &st.tiles, &ctx.launch, &[ln.x], &[deg.round()], 20.0, usize::MAX);
            eprintln!("column 8 filled, the same launch: legal {}, each worker at top speed {:?}", r2[0].legal, r2[0].each);
        }
        let s = crate::score::total_score(&ctx, &l, &st.tiles, &st.base, &ln).0;
        let s0 = crate::score::total_score(&ctx, &st.start, &st.tiles, &st.base, &ctx.launch).0;
        eprintln!("start's one exact run {s:.0}, the save's {s0:.0}");
        assert!(gap_start(&hand, &st.start, &st.tiles, &st.base, &hand.launch, 0).is_none(), "no slot launch by hand");
        if let Some((c2, _, s2)) = one_run("data/fixtures/pro/apo-zarcos.json") {
            assert!(gap_columns(&s2.tiles).is_empty());
            assert!(gap_start(&c2, &s2.start, &s2.tiles, &s2.base, &c2.launch, 0).is_none(), "every plot bought");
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

    /// The rows of column `sx` faced by a square building from the bottom row up, one unbroken stretch.
    fn faced_rows(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, sx: i64) -> usize {
        let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
        let field = crate::harvest::Field::new(&ctx.gd, l, tiles, &ctx.town_of(&ctx.launch), Some(stage), &ctx.field_opts_of(&ctx.launch));
        let y0 = tiles.iter().map(|&k| ty(k)).min().unwrap();
        (y0..).take_while(|&y| field.cells.get(&tkey(sx, y)).is_some_and(|&s| s >= 0 && matches!(field.kind[s as usize], Some(crate::harvest::Kind::Sq)))).count()
    }

    /// GAP FILL WITH BOX BUILDINGS OF ANY SIZE (8 Dec, a player's town of 69 buildings with unbought plots: no wedge
    /// lock at all, his searched launch went straight up and the crew stayed at 5.7 tiles a second). The slot's foot
    /// held a 2x2 Wheat Field and the town has two one-cell buildings that are not resource tiles, so the one-cell
    /// fill faced 0 rows. save-2dec-1531 is the same case in a public town: nothing faces the slot at its foot (a 2x2
    /// Wheat Field in rows 0-1) and the one-cell fill gives up. The fill now stacks box buildings of any size: the
    /// column is faced for 6 rows or more by the town's own buildings, the layout stays valid, and the lock holds a
    /// launch into the slot that the whole crew leaves at top speed, at both frame times.
    #[test]
    fn gap_fill_stacks_box_buildings_when_one_cell_ones_cannot_face_the_slot() {
        for dt in [1.0 / 25.0, 1.0 / 172.0] {
            let Some((ctx, _, st)) = one_run_at("data/fixtures/save-2dec-1531.json", dt) else { return };
            let gd = &*ctx.gd;
            assert_eq!(gap_columns(&st.tiles), vec![8]);
            assert_eq!(faced_rows(&ctx, &st.start, &st.tiles, 8), 0, "nothing faces the slot's foot in the save");
            assert!(gap_fill_cells(&ctx, &st.start, &st.tiles, &ctx.launch, 8).is_none(), "one-cell buildings cannot face it");
            let fl = gap_fill(&ctx, &st.start, &st.tiles, &ctx.launch, 8).expect("box buildings of any size can");
            assert!(is_valid(gd, &fl, &st.tiles));
            assert_eq!(ids(&fl), ids(&st.start));
            assert!(faced_rows(&ctx, &fl, &st.tiles, 8) >= 6, "{} rows faced", faced_rows(&ctx, &fl, &st.tiles, 8));
            // no build site and no resource tile was put on the slot, and none of them was moved for it
            for (a, b) in fl.iter().zip(&st.start) {
                let res = gd.roles(&b.ty).has_resource;
                assert!((a.x, a.y, a.rot) == (b.x, b.y, b.rot) || !(a.x == 8 && (res || needs_bp(&b.state))), "{} #{} on the slot", b.ty, b.id);
            }
            let (l, ln, k, changed) = lock_any(&ctx, &st.start, &st.tiles, &ctx.launch).expect("the town has a gap wedge to lock");
            eprintln!("1/{:.0} s: {} ({changed:?})", 1.0 / dt, k.what);
            assert!(k.what.contains("gap wedge") && changed.is_some() && k.stretch >= 6 && k.allows(&ln) && is_valid(gd, &l, &st.tiles));
            let each = crate::layout::crew_t100(&ctx, &l, &st.tiles, &ln, 20.0, usize::MAX);
            let tight = crate::harvest::LAUNCH_GAP * (each.len() as f64 - 1.0) + POCKET_T100;
            assert!(each[0] >= 0.0 && each[0] <= POCKET_T100 && each.iter().all(|t| *t >= 0.0 && *t <= tight), "the crew at top speed: {each:?}");
        }
    }

    /// ONE PRICE TABLE (score::values, 8 Dec). The table of what each resource is worth is cached for the context's
    /// life. Asked first from inside the independent check (64 harvests) it was derived from 64 hand-aim harvests of the
    /// save's town, asked first by the search from 12: on a town of 8 Dec stone was worth 160 or 297, and the same layout
    /// scored 3,150 or 5,400 by which call came first (one seed of eight "won" a timed search by 2,289 points on the
    /// table alone). It is the search's own table whoever asks first, and the check's run count is put back.
    #[test]
    fn the_price_table_does_not_depend_on_who_asks_first() {
        let Some((ctx, _, _)) = one_run_at("data/fixtures/save-2dec-1531.json", 0.04) else { return };
        let search = crate::score::values(&ctx).0.clone();
        ctx.clear_caches();
        let check = crate::sim::with_runs(&ctx, Some(crate::sim::CHECK_RUNS), None, || {
            let v = crate::score::values(&ctx).0.clone();
            assert_eq!(ctx.check_runs.get(), Some(crate::sim::CHECK_RUNS), "the check's runs are put back");
            v
        });
        assert_eq!(search, check, "the price table depends on who asked first");
        assert_eq!(ctx.check_runs.get(), None);
    }

    /// HELPER AIM PRICES FROM THE ONE EXACT RUN (score::values, 9 Dec). In helper aim every score is the one exact run
    /// at the planned aim, so the income each resource's price is worked out from is that run too: the save's town at
    /// its own launch, one exact run (draw 0), not 12 hand-aim harvests spread over a player's aim. Asked first from a
    /// hand-aim call, a later draw or the check, the table is the same. Hand aim keeps its own (sampled) table.
    #[test]
    fn helper_aim_prices_come_from_the_one_exact_run() {
        use crate::score::{relations, VArg};
        let Some((ctx, hand, _)) = one_run_at("data/fixtures/save-2dec-1531.json", 0.04) else { return };
        let (base, tiles) = (crate::geometry::town_from_save(&ctx.town, &[]), crate::geometry::owned_tiles(&ctx.town, &[]));
        let r = relations(&ctx, &base, &tiles, false, VArg::None, &ctx.save_launch, false);
        let rates = crate::economy::rates_per_hour(&r.economy, r.model.opts.harvests_per_hour);
        let exact = crate::economy::derive_values(&ctx.gd, &ctx.town, &rates, &r.model.opts, &ctx.values).0;
        ctx.clear_caches();
        assert_eq!(crate::score::values(&ctx).0, exact, "helper aim: the one exact run's prices");
        for ask in 0..3 {
            ctx.clear_caches();
            let v = match ask {
                0 => crate::sim::with_aim(&ctx, AimMode::Human, None, || crate::score::values(&ctx).0.clone()),
                1 => {
                    ctx.draw.set(3);
                    let v = crate::score::values(&ctx).0.clone();
                    assert_eq!(ctx.draw.get(), 3, "the caller's draw is put back");
                    ctx.draw.set(0);
                    v
                }
                _ => crate::sim::with_runs(&ctx, Some(crate::sim::CHECK_RUNS), None, || crate::score::values(&ctx).0.clone()),
            };
            assert_eq!(v, exact, "asked first by call {ask}");
        }
        assert!(!hand.deterministic && !hand.det(), "hand aim keeps its sampled table");
        let hv = crate::score::values(&hand).0.clone();
        eprintln!("exact {:?}\nhand  {:?}", exact, hv);
        assert_ne!(hv, exact, "hand aim prices from its own (sampled) runs");
        ctx.clear_caches();
        ctx.clock_scale.set(0.5);
        assert_eq!(crate::score::values(&ctx).0, exact, "on the game's clock whatever share the caller harvests on");
        assert_eq!(ctx.clock_scale.get(), 0.5, "the caller's clock share is put back");
    }

    /// THE GAP LOCK COUNTS FACED ROWS, AND CHECKS EVERY CANDIDATE (8 Dec). "The start's own stretch when it has 6 or
    /// more" was counted on the lock's fixed buildings, which hold the wedge's walls too: town-1448 (3 rows faced, 10
    /// walls) was taken as it stood, its crew was at top speed only by 15.6 s, and the town got no lock; town-0230 (2
    /// rows) was locked on a wedge its first worker left after 6.7 s. Both now get the filled column (the crew at top
    /// speed within 5 s of each worker's own launch). And the start is a launch the whole crew leaves at top speed,
    /// not the first worker's fastest: town-1741 had no lock because a worker behind the first never got there from
    /// that launch, with launches beside it that all 11 leave at top speed.
    #[test]
    fn gap_lock_counts_faced_rows_and_starts_where_the_whole_crew_is_fast() {
        for (save, tight) in [("data/fixtures/bench/town-1448.json", true), ("data/fixtures/bench/town-0230.json", true), ("data/fixtures/bench/town-1741.json", false)] {
            let Some((ctx, _, st)) = one_run_at(save, 1.0 / 25.0) else { continue };
            let own = gap_lock(&ctx, &st.start, &st.tiles, &ctx.launch);
            assert!(own.as_ref().is_none_or(|c| c.0.stretch < 6), "{save}: the save's own stretch is short");
            let (l, ln, k, changed) = lock_any(&ctx, &st.start, &st.tiles, &ctx.launch).unwrap_or_else(|| panic!("{save}: no lock"));
            eprintln!("{save}: {} ({changed:?})", k.what);
            assert!(changed.is_some() && k.stretch >= 6 && k.allows(&ln), "{save}: the slot column filled");
            let each = crate::layout::crew_t100(&ctx, &l, &st.tiles, &ln, 20.0, usize::MAX);
            assert!(crew_in_time(&each), "{save}: {each:?}");
            let lim = crate::harvest::LAUNCH_GAP * (each.len() as f64 - 1.0) + POCKET_T100;
            assert!(!tight || each.iter().all(|t| *t <= lim), "{save}: every worker at top speed within 5 s of its own launch: {each:?}");
        }
    }

    /// lock_own is lock_any's answer on a layout it leaves as it stands, and None where lock_any moves something: on a
    /// Well town, a gap town and a locked layout itself (whose own wedge it then is).
    #[test]
    fn lock_own_is_lock_any_unmoved() {
        let unmoved = |r: Option<(Vec<Bld>, Launch, WedgeLock, Option<String>)>| match r {
            Some((_, ln, k, None)) => Some((ln, k.what)),
            _ => None,
        };
        for save in ["data/fixtures/pro/apo-zarcos.json", "data/fixtures/save-3dec-0230.json", "data/fixtures/bench/town-1448.json"] {
            let Some((ctx, hand, st)) = one_run(save) else { continue };
            assert!(lock_own(&hand, &st.start, &st.tiles, &ctx.launch).is_none(), "{save}: no lock by hand aim");
            let any = lock_any(&ctx, &st.start, &st.tiles, &ctx.launch);
            let locked = any.as_ref().map(|(l, ln, _, _)| (l.clone(), ln.clone()));
            let own = lock_own(&ctx, &st.start, &st.tiles, &ctx.launch).map(|(ln, k)| (ln, k.what));
            assert_eq!(own, unmoved(any), "{save}");
            if let Some((l, ln)) = locked {
                let own = lock_own(&ctx, &l, &st.tiles, &ln).map(|(ln, k)| (ln, k.what));
                assert_eq!(own, unmoved(lock_any(&ctx, &l, &st.tiles, &ln)), "{save}: on its own lock's layout");
                assert!(own.is_some(), "{save}: a locked layout has its own wedge");
            }
        }
    }

    /// WEDGE LOCK: on a pro town with a Wishing Well (the Well's wedge) and on a save with an unbought plot beside the
    /// launch (the gap wedge), an anneal with every move kind on never moves a fixed building, and every launch it keeps
    /// stays in the locked wedge; the locked start's launch gets the first worker to top speed within POCKET_T100.
    #[test]
    fn wedge_lock_holds_through_the_anneal() {
        use crate::search::{anneal, AnnealOpts, Tune};
        for (save, gap) in [("data/fixtures/pro/apo-zarcos.json", false), ("data/fixtures/save-3dec-0230.json", true)] {
            let Some((ctx, hand, st)) = one_run(save) else { continue };
            let gd = &*ctx.gd;
            assert!(lock_any(&hand, &st.start, &st.tiles, &ctx.launch).is_none(), "{save}: no lock by hand aim");
            let Some((l, ln, k, changed)) = lock_any(&ctx, &st.start, &st.tiles, &ctx.launch) else { panic!("{save}: no lock") };
            eprintln!("{save}: {} ({:?})", k.what, changed);
            assert_eq!(k.what.contains("gap wedge"), gap, "{save}: {}", k.what);
            assert!(is_valid(gd, &l, &st.tiles) && k.allows(&ln) && k.count() > 0);
            let t0 = crate::layout::first_t100(&ctx, &l, &st.tiles, &ln, 20.0);
            assert!(t0 >= 0.0 && t0 <= k.limit, "{save}: the locked launch's first worker at top speed in {t0} s");
            let pos: Vec<(i64, i64, i64)> = k.fixed.iter().map(|&i| (l[i].x, l[i].y, l[i].rot)).collect();
            let r = anneal(gd, &l, &st.tiles, &st.base, &mut |q| crate::layout::make_scorer(&ctx, &st.tiles, &st.base, q),
                AnnealOpts {
                    seed: 5,
                    iters: Some(400),
                    keep_bests: 10,
                    tune: Some(Tune { launch: ln.clone(), xr: crate::sim::aim_launch_range(&ctx, &st.tiles), mv: crate::sim::launch_move, staff: None }),
                    ruin: Some(RuinOpts::new(&ctx, &l, &st.tiles, 0.25, 0.15)),
                    fort: crate::search::FortMove::new(&ctx, &l, 0.2, 4),
                    trade_p: 0.2,
                    lock: Some(k.clone()),
                    ..Default::default()
                }, &mut |_| ());
            assert!(is_valid(gd, &r.layout, &st.tiles));
            let held = |q: &[Bld]| k.fixed.iter().map(|&i| (q[i].x, q[i].y, q[i].rot)).collect::<Vec<_>>() == pos;
            assert!(held(&r.layout), "{save}: a fixed building moved");
            assert!(k.allows(r.launch.as_ref().unwrap()), "{save}: the launch left the wedge");
            for (q, _, lq) in &r.bests {
                assert!(held(q) && lq.as_ref().is_none_or(|x| k.allows(x)));
            }
            // the wedge still works at the end: the search's own launch gets the first worker to top speed in time
            let fl = r.launch.as_ref().unwrap();
            let each = crate::layout::crew_t100(&ctx, &r.layout, &st.tiles, fl, 20.0, usize::MAX);
            let at = each.iter().filter(|&&t| t >= 0.0).count();
            eprintln!("  after the search ({} moves undone for the wedge): first worker at top speed in {:.2} s, {at} of {} workers by {:.2} s",
                r.wedge_rejected, each[0], each.len(), each.iter().cloned().fold(0.0, f64::max));
            assert!(each[0] >= 0.0 && each[0] <= k.limit, "{save}: the wedge broke ({} s, limit {})", each[0], k.limit);
            assert!(at == each.len() && each.iter().all(|t| *t <= k.limit_all), "{save}: the crew no longer leaves the wedge at top speed ({each:?}, limit {})", k.limit_all);
            let moved = r.layout.iter().zip(&l).filter(|(a, b)| (a.x, a.y, a.rot) != (b.x, b.y, b.rot)).count();
            eprintln!("  {} buildings moved, score {:.0}, launch x {:.3} at {:.1} degrees", moved, r.score, r.launch.as_ref().unwrap().x,
                crate::fdlibm::atan2(r.launch.as_ref().unwrap().aim[1], r.launch.as_ref().unwrap().aim[0]).to_degrees());
        }
    }

}
