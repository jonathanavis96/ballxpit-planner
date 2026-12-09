//! NO RESOURCE TILE INSIDE THE BUILDING CLUSTER (8 Dec 2026: "i do not want any blocks of resources in the
//! middle of the town cluster"). A hard rule of every search (helper, site, script), on by default (RULE, ScoreCtx.enclosed,
//! ScoreOpts enclosedRule).
//!
//! THE RULE. The town's cells are either buildings (everything that is not a resource tile: houses, workstations,
//! trophies, sites, planned buildings) or open (a resource tile of any kind, or nothing). The FIELD is the largest
//! 4-connected group of open cells. A resource tile is INSIDE THE CLUSTER when none of its cells is part of the field:
//! buildings (and the town wall) close it in. The rule keeps that number at 0: the start clears it (clear_start), every
//! trial move of the search, of the tidy pass and of the planned-building step that would raise it is undone before it is
//! scored (search.rs AnnealOpts.enclosed), and the result says the pick's count (layout::search "enclosedRule").
//!
//! THE START (clear_start), on every seed's start whatever its kind:
//! 1. harvesters_out: a Farm, Stone Mine, Lumberyard or harvesting house that stands in the block of big buildings goes
//!    out into the field, to the free-standing spot with the most tiles of its resource in its range that no other
//!    harvester of that resource reaches (only when that is more than it reaches now); a Gatherer's Hut with no side on
//!    the field goes to the nearest free-standing spot. The tiles it lands on take the cells it left.
//! 2. pack: the block is packed again with no hole in it. An exact-cover search in the engine (no solver, no Python):
//!    the block's cells are covered deepest first (farthest from the field), each by a building of the block in any of
//!    its quarter turns, the building nearest that spot first and its own spot before any other; a cell that nothing
//!    fits is filled by a one-cell building (a trophy) while there are any; what the buildings do not cover is the
//!    block's border on the field. The search backtracks when a cell cannot be covered, within a node budget. A resource
//!    tile of more than one cell closed in by the block (the early game's Forest and Wheat Field, 2x2) is lifted out like
//!    the buildings and put back after the packing at the nearest spot with a cell on the field (enclosed2, 9 Dec).
//! 3. evict, the last resort: a tile still inside after the packing (a block no packing was found for) goes out to the
//!    nearest empty spot with a cell on the field; it leaves an empty pocket behind, which the rule allows.
//!
//! THE PICK between a search's seeds ranks the fewest tiles inside first (keep::PickRow.inside), above build first and the
//! score; and the planned buildings placed after the search take the first free spot that closes none in
//! (layout::place_planned, also layout.py's stage 2 through `bxp place`).
//!
//! v075faults (8 Dec, notes/search-tidy.md): his 13:37 pick had 27 one-cell holes in its block of 54 big buildings (16
//! slabs, 4 wheat, 1 tree, 6 trophies); a scratch CP-SAT packing closed them all, and with four harvesters out in the
//! field it was the start of the bundle that measured +2.04 %, SE 0.53 %, 8 of 8 pairs.

use crate::gamedata::GameData;
use crate::geometry::{in_range, is_valid, range_world, tx, ty, Bld, Tiles, CELL_HALF};
use crate::decode::TILE;
use crate::score::ScoreCtx;
use crate::zones::{classify, Role, Roles};
use rustc_hash::FxHashMap;

/// The rule is on for every search unless ScoreOpts enclosedRule says false (measurements).
pub const RULE: bool = true;
/// pack: placements tried before one attempt gives up, the candidates followed at one cell, the attempts (a new attempt
/// with other weights finds a packing more often than a longer search of the same one).
pub const PACK_BRANCH: usize = 6;
/// pack's attempts in turn: (from scratch, the weight of a building's own spot, noise, placements before it gives up).
/// The first two repair the block as it stands (the first also puts a spare one-cell building into a hole before any
/// building leaves its spot); "from scratch" packs the block by contact alone, no building preferring its own spot or
/// one near it: on his town's zoned starts that is what closes a block whose holes are already full of one-cell
/// buildings (8 Dec: every start cleared by the third attempt at the latest).
pub const PACK_PLAN: [(bool, f64, f64, u64); 8] = [
    (false, 10.0, 0.0, 6_000),
    (false, 10.0, 0.0, 6_000),
    (true, 0.0, 0.0, 20_000),
    (false, 3.0, 0.5, 6_000),
    (true, 0.0, 0.3, 20_000),
    (true, 0.0, 0.6, 20_000),
    (false, 3.0, 1.0, 6_000),
    (true, 0.0, 0.9, 20_000),
];
/// pack: the deepest the search's recursion may go (calls of Dfs::go). Measured 8 Dec on 63 starts (seven towns, the
/// save and eight zoned starts each): 344 calls at the deepest, about 610 bytes of stack a call in a native build (210 KB).
pub const PACK_DEPTH: usize = 600;
/// clear_start: the placements all its packings together may try (a start that cannot be cleared costs at most this).
pub const CLEAR_NODES: u64 = 400_000;
/// pack: how far into the field (cells from the block) a building of the block may be put.
pub const PACK_REACH: i32 = 6;
/// harvesters_out: a harvester counts as standing in the block when the buildings it touches (through buildings and the
/// cells they close in) include this many other buildings of more than one cell.
pub const BLOCK_MIN: usize = 4;

/// The owned land as a dense grid with one cell of margin all round (the anneal loop's own grid: the same indices).
#[derive(Clone, Debug)]
pub struct Land {
    pub x0: i64,
    pub y0: i64,
    pub w: i64,
    pub h: i64,
    pub owned: Vec<bool>,
}

impl Land {
    pub fn new(tiles: &Tiles) -> Land {
        let (mut minx, mut miny, mut maxx, mut maxy) = (i64::MAX, i64::MAX, i64::MIN, i64::MIN);
        for &k in tiles {
            minx = minx.min(tx(k));
            maxx = maxx.max(tx(k));
            miny = miny.min(ty(k));
            maxy = maxy.max(ty(k));
        }
        if tiles.is_empty() {
            return Land { x0: 0, y0: 0, w: 2, h: 2, owned: vec![false; 4] };
        }
        let (x0, y0) = (minx - 1, miny - 1);
        let (w, h) = (maxx - x0 + 2, maxy - y0 + 2);
        let mut owned = vec![false; (w * h) as usize];
        for &k in tiles {
            owned[((ty(k) - y0) * w + (tx(k) - x0)) as usize] = true;
        }
        Land { x0, y0, w, h, owned }
    }
    /// The cell's index; None outside the grid.
    #[inline]
    pub fn ix(&self, x: i64, y: i64) -> Option<usize> {
        let (cx, cy) = (x - self.x0, y - self.y0);
        (cx >= 0 && cy >= 0 && cx < self.w && cy < self.h).then(|| (cy * self.w + cx) as usize)
    }
    #[inline]
    pub fn xy(&self, c: usize) -> (i64, i64) {
        (c as i64 % self.w + self.x0, c as i64 / self.w + self.y0)
    }
    /// The four neighbours of an owned cell (the margin keeps them inside the grid).
    #[inline]
    pub fn nb(&self, c: usize) -> [usize; 4] {
        let w = self.w as usize;
        [c + 1, c - 1, c + w, c - w]
    }
    pub fn len(&self) -> usize {
        self.owned.len()
    }
    pub fn is_empty(&self) -> bool {
        self.owned.is_empty()
    }
}

/// The field test, with its scratch (one per search: the anneal loop asks on every trial move that moves a building).
pub struct Field {
    pub land: Land,
    open: Vec<bool>,
    comp: Vec<i32>,
    stack: Vec<usize>,
}

impl Field {
    pub fn new(tiles: &Tiles) -> Field {
        let land = Land::new(tiles);
        let n = land.len();
        Field { land, open: vec![false; n], comp: vec![-1; n], stack: Vec::with_capacity(n) }
    }

    /// Label the 4-connected groups of self.open; the id of the largest (the first found of equals), -1 when none.
    fn label(&mut self) -> i32 {
        let n = self.land.len();
        self.comp.clear();
        self.comp.resize(n, -1);
        let w = self.land.w as usize;
        let (mut best, mut best_n, mut id) = (-1i32, 0usize, 0i32);
        for s in 0..n {
            if !self.open[s] || self.comp[s] >= 0 {
                continue;
            }
            let mut size = 0usize;
            self.comp[s] = id;
            self.stack.push(s);
            while let Some(c) = self.stack.pop() {
                size += 1;
                for nk in [c + 1, c - 1, c + w, c - w] {
                    if self.open[nk] && self.comp[nk] < 0 {
                        self.comp[nk] = id;
                        self.stack.push(nk);
                    }
                }
            }
            if size > best_n {
                best_n = size;
                best = id;
            }
            id += 1;
        }
        best
    }

    /// From the anneal loop's occupancy (owner: the building on each cell or -1; res: per building, a resource tile): how
    /// many cells holding a resource tile are outside the field.
    pub fn inside_owner(&mut self, owner: &[i32], res: &[bool]) -> usize {
        let n = self.land.len();
        for c in 0..n {
            let o = owner[c];
            self.open[c] = self.land.owned[c] && (o < 0 || res[o as usize]);
        }
        let f = self.label();
        (0..n).filter(|&c| owner[c] >= 0 && res[owner[c] as usize] && self.land.owned[c] && self.comp[c] != f).count()
    }

    /// The occupancy of l on the land's grid (every building, planned ones too; -1: nothing). Cells off the grid are left out.
    pub fn owner_of(&self, gd: &GameData, l: &[Bld]) -> Vec<i32> {
        let mut owner = vec![-1i32; self.land.len()];
        for (i, b) in l.iter().enumerate() {
            for (a, c) in &gd.footprint(&b.ty, b.rot).cells {
                if let Some(k) = self.land.ix(b.x + a, b.y + c) {
                    owner[k] = i as i32;
                }
            }
        }
        owner
    }

    /// The resource tiles of l inside the cluster (indices of l): none of their cells is part of the field.
    pub fn inside(&mut self, gd: &GameData, l: &[Bld]) -> Vec<usize> {
        let res = res_of(gd, l);
        let owner = self.owner_of(gd, l);
        let n = self.land.len();
        for c in 0..n {
            let o = owner[c];
            self.open[c] = self.land.owned[c] && (o < 0 || res[o as usize]);
        }
        let f = self.label();
        let mut in_field = vec![false; l.len()];
        for c in 0..n {
            if owner[c] >= 0 && self.comp[c] == f && f >= 0 {
                in_field[owner[c] as usize] = true;
            }
        }
        (0..l.len()).filter(|&i| res[i] && !in_field[i]).collect()
    }
}

/// Per building of l: a resource tile (wheat, wood, stone: gamedata Roles.has_resource).
pub fn res_of(gd: &GameData, l: &[Bld]) -> Vec<bool> {
    l.iter().map(|b| gd.roles(&b.ty).has_resource).collect()
}

/// The resource tiles of l inside the building cluster (indices of l).
pub fn inside(gd: &GameData, l: &[Bld], tiles: &Tiles) -> Vec<usize> {
    Field::new(tiles).inside(gd, l)
}

/// How many resource tiles of l are inside the building cluster: what the rule keeps at 0.
pub fn count(gd: &GameData, l: &[Bld], tiles: &Tiles) -> usize {
    inside(gd, l, tiles).len()
}

// ---------------------------------------------------------------- the packer

/// What pack did.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Packed {
    /// buildings of more than one cell that changed place, and how many of them turned
    pub moved: usize,
    pub turned: usize,
    /// one-cell buildings put on a cell nothing else fitted
    pub fillers: usize,
    /// placements the search tried
    pub nodes: u64,
}

struct Piece {
    /// index in l
    i: usize,
    class: usize,
    x: i64,
    y: i64,
    rot: i64,
    used: bool,
}

struct Class {
    /// (rotation, its cells) for every distinct rotation
    rots: Vec<(i64, Vec<(i64, i64)>)>,
    area: usize,
    left: usize,
    /// its pieces (indices of Dfs.pieces)
    members: Vec<usize>,
}

struct Dfs<'a> {
    land: &'a Land,
    /// off the land, or a building that stays (not a piece, not a lifted one-cell building)
    wall: &'a [bool],
    /// open cells that nothing may cover (a pinned or many-celled resource tile)
    keep_open: &'a [bool],
    cov: Vec<bool>,
    depth: &'a [i32],
    order: &'a [usize],
    classes: Vec<Class>,
    pieces: Vec<Piece>,
    pieces_left: usize,
    trophies_left: usize,
    placed: Vec<(usize, i64, i64, i64)>,
    fillers: Vec<usize>,
    nodes: u64,
    budget: u64,
    /// which of PACK_PLAN's attempts this is, and its settings
    attempt: usize,
    scratch: bool,
    own_w: f64,
    noise_w: f64,
    noise: u64,
    open: Vec<bool>,
    comp: Vec<i32>,
    stack: Vec<usize>,
    /// cells another block closes in (not this packing's to fill)
    ignore: &'a [bool],
    /// cells a free one-cell building of the block stands on: it goes back there before anything else is tried
    home: &'a [bool],
    /// the most pieces placed at once (the debug trace)
    most: usize,
    /// how deep the search stands (go calls on the stack), the deepest it went, and the stack it used there (the
    /// address of a local at the first call and the lowest seen: the debug trace)
    level: usize,
    deepest: usize,
    sp: (usize, usize),
}

impl Dfs<'_> {
    #[inline]
    fn free(&self, c: usize) -> bool {
        !self.wall[c] && !self.keep_open[c] && !self.cov[c]
    }
    #[inline]
    fn blocked(&self, c: usize) -> bool {
        self.wall[c] || self.cov[c]
    }

    /// The open cells outside the largest open group, with everything placed so far (the cells trophies must fill).
    fn closed_cells(&mut self) -> Vec<usize> {
        let n = self.land.len();
        for c in 0..n {
            self.open[c] = !self.wall[c] && !self.cov[c];
        }
        self.comp.clear();
        self.comp.resize(n, -1);
        let w = self.land.w as usize;
        let (mut best, mut best_n, mut id) = (-1i32, 0usize, 0i32);
        for s in 0..n {
            if !self.open[s] || self.comp[s] >= 0 {
                continue;
            }
            let mut size = 0usize;
            self.comp[s] = id;
            self.stack.push(s);
            while let Some(c) = self.stack.pop() {
                size += 1;
                for nk in [c + 1, c - 1, c + w, c - w] {
                    if self.open[nk] && self.comp[nk] < 0 {
                        self.comp[nk] = id;
                        self.stack.push(nk);
                    }
                }
            }
            if size > best_n {
                best_n = size;
                best = id;
            }
            id += 1;
        }
        (0..n).filter(|&c| self.open[c] && self.comp[c] != best && !self.ignore[c]).collect()
    }

    fn rand(&mut self) -> f64 {
        // splitmix64
        self.noise = self.noise.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.noise;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^= z >> 31;
        (z >> 11) as f64 / (1u64 << 53) as f64
    }

    /// Cover the cells of `order` from `ptr` on. True: every piece is placed and no open cell is closed in. The search
    /// is recursive (a call per building placed, hole filled or border cell left open): past PACK_DEPTH calls a branch is
    /// given up, so its stack stays small whatever the town (the browser's engine has 1 MiB).
    fn go(&mut self, ptr: usize) -> bool {
        if self.level >= PACK_DEPTH {
            return false;
        }
        let probe = 0u8;
        let at = std::hint::black_box(&probe) as *const u8 as usize;
        self.level += 1;
        if self.level == 1 {
            self.sp = (at, at);
        }
        if self.level > self.deepest {
            self.deepest = self.level;
            self.sp.1 = self.sp.1.min(at);
        }
        let ok = self.go_at(ptr);
        self.level -= 1;
        ok
    }

    fn go_at(&mut self, mut ptr: usize) -> bool {
        self.most = self.most.max(self.placed.len());
        if self.pieces_left == 0 {
            let closed = self.closed_cells();
            // a closed-in cell nothing may cover (a pinned tile) cannot be filled
            if closed.len() > self.trophies_left || closed.iter().any(|&c| self.keep_open[c]) {
                return false;
            }
            for c in closed {
                self.cov[c] = true;
                self.fillers.push(c);
                self.trophies_left -= 1;
            }
            return true;
        }
        while ptr < self.order.len() && !self.free(self.order[ptr]) {
            ptr += 1;
        }
        if ptr >= self.order.len() || self.nodes >= self.budget {
            return false;
        }
        let c = self.order[ptr];
        let (cx, cy) = self.land.xy(c);
        let d = self.depth[c];
        // a one-cell building's own cell: it stays (first choice; the other choices follow when that fails)
        let scratch = self.scratch;
        let at_home = self.home[c] && d >= 2 && !scratch;
        if at_home && self.trophies_left > 0 {
            if self.fill(c, ptr) {
                return true;
            }
            if self.nodes >= self.budget {
                return false;
            }
        }
        // the placements that cover c: (score, class, rotation index, x, y, piece, the building's own spot)
        let mut cands: Vec<(f64, usize, usize, i64, i64, usize, bool)> = Vec::new();
        for k in 0..self.classes.len() {
            if self.classes[k].left == 0 {
                continue;
            }
            for r in 0..self.classes[k].rots.len() {
                let n_cells = self.classes[k].rots[r].1.len();
                for a in 0..n_cells {
                    let (ox, oy) = self.classes[k].rots[r].1[a];
                    let (x, y) = (cx - ox, cy - oy);
                    let rot = self.classes[k].rots[r].0;
                    // every cell free
                    let mut ok = true;
                    let mut outside = 0;
                    let mut cells: [usize; 16] = [0; 16];
                    for (j, (px, py)) in self.classes[k].rots[r].1.iter().enumerate() {
                        match self.land.ix(x + px, y + py) {
                            Some(q) if self.free(q) => {
                                if self.depth[q] <= 0 {
                                    outside += 1;
                                }
                                if j < 16 {
                                    cells[j] = q;
                                }
                            }
                            _ => {
                                ok = false;
                                break;
                            }
                        }
                    }
                    if !ok || n_cells > 16 {
                        continue;
                    }
                    let cells = &cells[..n_cells];
                    // contact (the share of its sides on something that stays) and the cells it would close in
                    let (mut sides, mut touch, mut lone) = (0usize, 0usize, 0usize);
                    for &q in cells {
                        for nk in self.land.nb(q) {
                            if cells.contains(&nk) {
                                continue;
                            }
                            sides += 1;
                            if self.blocked(nk) {
                                touch += 1;
                            } else if self.depth[nk] >= 2 && self.land.nb(nk).iter().all(|&m| self.blocked(m) || cells.contains(&m)) {
                                lone += 1;
                            }
                        }
                    }
                    if lone > self.trophies_left {
                        continue;
                    }
                    // the nearest unused building of this shape
                    let mut near: Option<(i64, usize)> = None;
                    for &pi in &self.classes[k].members {
                        let p = &self.pieces[pi];
                        if p.used {
                            continue;
                        }
                        let dist = (p.x - x).abs() + (p.y - y).abs() + (p.rot.rem_euclid(4) != rot.rem_euclid(4)) as i64;
                        if near.is_none_or(|(bd, _)| dist < bd) {
                            near = Some((dist, pi));
                        }
                    }
                    let Some((dist, pi)) = near else { continue };
                    let own = if dist == 0 && !scratch { self.own_w } else { 0.0 };
                    let far = if scratch { 0.05 } else { 0.5 };
                    let mut score = own + 3.0 * touch as f64 / sides.max(1) as f64 - far * (dist as f64).min(12.0) - 2.0 * outside as f64 - 5.0 * lone as f64
                        + 0.05 * self.classes[k].area as f64;
                    if self.noise_w > 0.0 {
                        score += self.rand() * self.noise_w;
                    }
                    cands.push((score, k, r, x, y, pi, dist == 0 && !scratch));
                }
            }
        }
        cands.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal).then((a.1, a.2, a.3, a.4).cmp(&(b.1, b.2, b.3, b.4))));
        // first a building on its own spot
        let mut tried = 0usize;
        for &(_, k, r, x, y, pi, own) in &cands {
            if !own {
                continue;
            }
            tried += 1;
            if self.place(ptr, k, r, x, y, pi) {
                return true;
            }
            if self.nodes >= self.budget {
                return false;
            }
        }
        // then (first attempt) a spare one-cell building into a hole, before any building leaves its spot for it: spare,
        // that is more of them than own cells still ahead
        let mut filled = at_home;
        if self.attempt == 0 && !filled && d >= 2 && self.trophies_left > 0 {
            let ahead = self.order[ptr + 1..].iter().filter(|&&q| self.home[q] && self.depth[q] >= 2 && self.free(q)).count();
            if self.trophies_left > ahead {
                filled = true;
                if self.fill(c, ptr) {
                    return true;
                }
                if self.nodes >= self.budget {
                    return false;
                }
            }
        }
        // then the other placements, the best few
        for &(_, k, r, x, y, pi, own) in &cands {
            if own {
                continue;
            }
            if tried >= PACK_BRANCH {
                break;
            }
            tried += 1;
            if self.place(ptr, k, r, x, y, pi) {
                return true;
            }
            if self.nodes >= self.budget {
                return false;
            }
        }
        // a cell on the block's border (or in the field) may stay open: a resource tile stands there
        if d <= 1 && self.go(ptr + 1) {
            return true;
        }
        // a one-cell building on it
        !filled && self.trophies_left > 0 && self.nodes < self.budget && self.fill(c, ptr)
    }

    /// A one-cell building on cell c, and on from there; undone when that fails.
    fn fill(&mut self, c: usize, ptr: usize) -> bool {
        self.nodes += 1;
        self.cov[c] = true;
        self.fillers.push(c);
        self.trophies_left -= 1;
        let n_fill = self.fillers.len();
        if self.go(ptr + 1) {
            return true;
        }
        for f in self.fillers.drain(n_fill..) {
            self.cov[f] = false;
        }
        self.fillers.pop();
        self.trophies_left += 1;
        self.cov[c] = false;
        false
    }

    /// Piece pi (class k, its r-th rotation) at (x, y), and on from there; undone when that fails.
    fn place(&mut self, ptr: usize, k: usize, r: usize, x: i64, y: i64, pi: usize) -> bool {
        self.nodes += 1;
        let rot = self.classes[k].rots[r].0;
        let cells: Vec<usize> = self.classes[k].rots[r].1.iter().map(|(px, py)| self.land.ix(x + px, y + py).unwrap()).collect();
        for &q in &cells {
            self.cov[q] = true;
        }
        self.pieces[pi].used = true;
        self.classes[k].left -= 1;
        self.pieces_left -= 1;
        self.placed.push((pi, x, y, rot));
        let n_fill = self.fillers.len();
        let n_troph = self.trophies_left;
        if self.go(ptr + 1) {
            return true;
        }
        for f in self.fillers.drain(n_fill..) {
            self.cov[f] = false;
        }
        self.trophies_left = n_troph;
        self.placed.pop();
        self.pieces_left += 1;
        self.classes[k].left += 1;
        self.pieces[pi].used = false;
        for &q in &cells {
            self.cov[q] = false;
        }
        false
    }
}

/// Pack every block that closes resource tiles in so that it closes in none (see the module text), the block closing in
/// the most first; a block no packing is found for is left as it is. `pin`: per building, never moved. None: nothing is
/// closed in, or no block could be packed (l unchanged).
pub fn pack(gd: &GameData, l: &mut Vec<Bld>, tiles: &Tiles, pin: &[bool], budget: &mut u64) -> Option<Packed> {
    let mut failed: Vec<usize> = Vec::new();
    let mut total: Option<Packed> = None;
    for _ in 0..24 {
        if *budget == 0 {
            break;
        }
        let mut anchor = None;
        match pack_block(gd, l, tiles, pin, &failed, &mut anchor, budget) {
            Some(p) => {
                let t = total.get_or_insert_with(Packed::default);
                t.moved += p.moved;
                t.turned += p.turned;
                t.fillers += p.fillers;
                t.nodes += p.nodes;
            }
            None => match anchor {
                Some(a) => failed.push(a),
                None => break,
            },
        }
    }
    total
}

/// pack's one block: the one closing in the most resource cells among those whose first cell is not in `skip`; `anchor`
/// is set to its first cell once it is chosen (None on return: no block left to try).
fn pack_block(gd: &GameData, l: &mut Vec<Bld>, tiles: &Tiles, pin: &[bool], skip: &[usize], anchor: &mut Option<usize>, budget: &mut u64) -> Option<Packed> {
    let mut field = Field::new(tiles);
    let land = field.land.clone();
    let n = land.len();
    let res = res_of(gd, l);
    let ncell: Vec<usize> = l.iter().map(|b| gd.footprint(&b.ty, b.rot).cells.len()).collect();
    let owner = field.owner_of(gd, l);
    for c in 0..n {
        let o = owner[c];
        field.open[c] = land.owned[c] && (o < 0 || res[o as usize]);
    }
    let f = field.label();
    let in_field = |c: usize| field.comp[c] == f && f >= 0;
    // the blocks: 4-connected groups of building cells and closed-in open cells
    let solid: Vec<bool> = (0..n).map(|c| land.owned[c] && !in_field(c)).collect();
    let mut group = vec![-1i32; n];
    let mut groups: Vec<Vec<usize>> = Vec::new();
    for s in 0..n {
        if !solid[s] || group[s] >= 0 {
            continue;
        }
        let id = groups.len() as i32;
        let mut cells = vec![];
        let mut stack = vec![s];
        group[s] = id;
        while let Some(c) = stack.pop() {
            cells.push(c);
            for nk in land.nb(c) {
                if solid[nk] && group[nk] < 0 {
                    group[nk] = id;
                    stack.push(nk);
                }
            }
        }
        groups.push(cells);
    }
    // the block with the most closed-in resource cells
    let closed_res = |cells: &[usize]| cells.iter().filter(|&&c| owner[c] >= 0 && res[owner[c] as usize]).count();
    let (gi, worst) = groups.iter().enumerate().filter(|(_, g)| !skip.contains(&g[0])).map(|(i, g)| (i, closed_res(g))).max_by_key(|&(i, k)| (k, std::cmp::Reverse(i)))?;
    if worst == 0 {
        return None;
    }
    let region = &groups[gi];
    *anchor = Some(region[0]);
    let in_region = |c: usize| group[c] == gi as i32;
    // the block's buildings: pieces (more than one cell, free to move), one-cell buildings (lifted: fillers)
    let mut is_piece = vec![false; l.len()];
    for &c in region {
        let o = owner[c];
        if o >= 0 && !res[o as usize] && !pin[o as usize] && ncell[o as usize] > 1 && ncell[o as usize] <= 16 {
            is_piece[o as usize] = true;
        }
    }
    // the one-cell buildings that can fill a hole: the block's own, and those standing on the field (one that fills a
    // hole of another block stays there: a tile put in its place would be closed in)
    let cell_of = |b: &Bld| {
        let (a, c) = gd.footprint(&b.ty, b.rot).cells[0];
        (b.x + a, b.y + c)
    };
    let spare_one: Vec<bool> = (0..l.len())
        .map(|i| {
            !res[i] && !pin[i] && ncell[i] == 1 && {
                let (x, y) = cell_of(&l[i]);
                land.ix(x, y).is_some_and(|c| land.owned[c] && (in_region(c) || land.nb(c).iter().any(|&nk| in_field(nk))))
            }
        })
        .collect();
    let trophies: Vec<usize> = (0..l.len()).filter(|&i| spare_one[i]).collect();
    let lifted = |i: usize| is_piece[i] || spare_one[i];
    // MANY-CELLED RESOURCE TILES IN THE BLOCK (enclosed2, 9 Dec: the early game's Forest and Wheat Field, 2x2): lifted out
    // like the pieces, their cells packed with the rest of the block, and put back after the packing at the nearest spot
    // with a cell on the field (its own spot when that is left open on the field), one-cell tiles in the way taken in hand
    let big_res: Vec<bool> = (0..l.len())
        .map(|i| res[i] && ncell[i] > 1 && !pin[i] && region.iter().any(|&c| owner[c] == i as i32))
        .collect();
    let mut wall = vec![false; n];
    let mut keep_open = vec![false; n];
    for c in 0..n {
        let o = owner[c];
        if !land.owned[c] {
            wall[c] = true;
        } else if o >= 0 {
            let i = o as usize;
            if res[i] {
                keep_open[c] = pin[i] || (ncell[i] > 1 && !big_res[i]);
            } else if !lifted(i) {
                wall[c] = true;
            }
        }
    }
    let debug = std::env::var("BXP_ENC_DEBUG").is_ok();
    // a closed-in resource tile that cannot be moved out (a pinned one): no packing of this block opens it, so none is
    // searched for
    if region.iter().any(|&c| keep_open[c]) {
        if debug {
            eprintln!("pack: block of {} cells closing in {worst} resource cells: a pinned resource tile is closed in, not packed", region.len());
        }
        return None;
    }
    // depth: for a cell of the block, its distance from the field through the block (1: on the field); for a field cell,
    // 1 - its distance from the block (0: beside it)
    let mut depth = vec![i32::MIN; n];
    let mut queue: std::collections::VecDeque<usize> = Default::default();
    for &c in region {
        if land.nb(c).iter().any(|&nk| land.owned[nk] && !in_region(nk)) {
            depth[c] = 1;
            queue.push_back(c);
        }
    }
    while let Some(c) = queue.pop_front() {
        for nk in land.nb(c) {
            if in_region(nk) && depth[nk] == i32::MIN {
                depth[nk] = depth[c] + 1;
                queue.push_back(nk);
            }
        }
    }
    for &c in region {
        if depth[c] == i32::MIN {
            depth[c] = 1; // (a block that is the whole town: no field beside it)
        }
    }
    let mut out_q: std::collections::VecDeque<usize> = Default::default();
    for &c in region {
        for nk in land.nb(c) {
            if land.owned[nk] && !in_region(nk) && depth[nk] == i32::MIN {
                depth[nk] = 0;
                out_q.push_back(nk);
            }
        }
    }
    while let Some(c) = out_q.pop_front() {
        if depth[c] <= 1 - PACK_REACH {
            continue;
        }
        for nk in land.nb(c) {
            if land.owned[nk] && !in_region(nk) && depth[nk] == i32::MIN {
                depth[nk] = depth[c] - 1;
                out_q.push_back(nk);
            }
        }
    }
    // the order: deepest first; of equals the nearest to the deepest cell
    let core = region.iter().copied().max_by_key(|&c| (depth[c], std::cmp::Reverse(c))).unwrap();
    let (kx, ky) = land.xy(core);
    let mut order: Vec<usize> = (0..n).filter(|&c| depth[c] != i32::MIN && !wall[c] && !keep_open[c]).collect();
    order.sort_by_key(|&c| {
        let (x, y) = land.xy(c);
        (std::cmp::Reverse(depth[c]), (x - kx).abs() + (y - ky).abs(), c)
    });
    // the shapes
    let mut class_of: FxHashMap<Vec<(i64, i64)>, usize> = FxHashMap::default();
    let mut classes: Vec<Class> = Vec::new();
    let mut pieces: Vec<Piece> = Vec::new();
    for i in 0..l.len() {
        if !is_piece[i] {
            continue;
        }
        let def = gd.def(&l[i].ty);
        // (the shape in every rotation: two types alike in one rotation can turn about different boxes)
        let mut key: Vec<(i64, i64)> = Vec::new();
        for r in 0..4 {
            let mut c = gd.footprint(&l[i].ty, r).cells.clone();
            c.sort_unstable();
            key.extend(c);
            key.push((i64::MIN, def.distinct.contains(&r) as i64));
        }
        let k = *class_of.entry(key).or_insert_with(|| {
            let rots = def.distinct.iter().map(|&r| (r, gd.footprint(&l[i].ty, r).cells.clone())).collect();
            classes.push(Class { rots, area: ncell[i], left: 0, members: vec![] });
            classes.len() - 1
        });
        classes[k].left += 1;
        classes[k].members.push(pieces.len());
        // (a building standing in a rotation that is not one of its distinct ones is the same shape as one that is)
        let rot = def.distinct.iter().copied().find(|&r| {
            let (mut a, mut b) = (gd.footprint(&l[i].ty, r).cells.clone(), gd.footprint(&l[i].ty, l[i].rot).cells.clone());
            a.sort_unstable();
            b.sort_unstable();
            a == b
        });
        pieces.push(Piece { i, class: k, x: l[i].x, y: l[i].y, rot: rot.unwrap_or(l[i].rot), used: false });
    }
    if pieces.is_empty() {
        return None;
    }
    let n_pieces = pieces.len();
    let ignore: Vec<bool> = (0..n).map(|c| solid[c] && !in_region(c) && !wall[c]).collect();
    let home: Vec<bool> = (0..n).map(|c| in_region(c) && owner[c] >= 0 && spare_one[owner[c] as usize]).collect();
    if debug {
        eprintln!("pack: block of {} cells closing in {worst} resource cells; {} pieces ({} cells), {} one-cell buildings, {} cells to cover in order ({} of the block)",
                  region.len(), pieces.len(), pieces.iter().map(|p| ncell[p.i]).sum::<usize>(), trophies.len(), order.len(), order.iter().filter(|&&c| depth[c] >= 1).count());
    }
    let mut nodes = 0u64;
    let mut found: Option<(Vec<(usize, i64, i64, i64)>, Vec<usize>, Vec<Piece>)> = None;
    for (attempt, &(scratch, own_w, noise_w, max_nodes)) in PACK_PLAN.iter().enumerate() {
        if *budget == 0 {
            break;
        }
        for c in classes.iter_mut() {
            c.left = 0;
        }
        for p in pieces.iter_mut() {
            p.used = false;
            classes[p.class].left += 1;
        }
        let mut dfs = Dfs {
            land: &land,
            wall: &wall,
            keep_open: &keep_open,
            cov: vec![false; n],
            depth: &depth,
            order: &order,
            classes: std::mem::take(&mut classes),
            pieces: std::mem::take(&mut pieces),
            pieces_left: n_pieces,
            trophies_left: trophies.len(),
            placed: Vec::with_capacity(n_pieces),
            fillers: vec![],
            nodes: 0,
            budget: max_nodes.min(*budget),
            attempt,
            scratch,
            own_w,
            noise_w,
            noise: 0x5EED_0000 + attempt as u64,
            open: vec![false; n],
            comp: vec![-1; n],
            stack: vec![],
            ignore: &ignore,
            home: &home,
            most: 0,
            level: 0,
            deepest: 0,
            sp: (0, 0),
        };
        let ok = dfs.go(0);
        nodes += dfs.nodes;
        *budget = budget.saturating_sub(dfs.nodes);
        if debug {
            eprintln!("  attempt {attempt}: {} after {} placements (at most {} of {} pieces placed; {} calls deep, {} bytes of stack)",
                      if ok { "packed" } else { "no packing" }, dfs.nodes, dfs.most, n_pieces, dfs.deepest, dfs.sp.0.saturating_sub(dfs.sp.1));
        }
        classes = std::mem::take(&mut dfs.classes);
        pieces = std::mem::take(&mut dfs.pieces);
        if ok {
            found = Some((dfs.placed, dfs.fillers, std::mem::take(&mut pieces)));
            break;
        }
    }
    let (placed, fillers, pieces) = found?;
    // the layout: the pieces where the search put them
    let mut out = l.clone();
    let (mut moved, mut turned) = (0usize, 0usize);
    for &(pi, x, y, rot) in &placed {
        let p = &pieces[pi];
        if (p.x, p.y) != (x, y) || p.rot.rem_euclid(4) != rot.rem_euclid(4) {
            moved += 1;
            turned += (p.rot.rem_euclid(4) != rot.rem_euclid(4)) as usize;
            let b = &mut out[p.i];
            b.x = x;
            b.y = y;
            b.rot = rot;
        }
    }
    // what now stands on each cell: the buildings that stay and the pieces; one-cell tiles under a piece and every free
    // one-cell building are in hand
    let mut occ = vec![-1i32; n];
    for (i, b) in out.iter().enumerate() {
        if (ncell[i] == 1 && (res[i] || lifted(i)) && !pin[i]) || big_res[i] {
            continue;
        }
        for (a, c) in &gd.footprint(&b.ty, b.rot).cells {
            if let Some(k) = land.ix(b.x + a, b.y + c) {
                occ[k] = i as i32;
            }
        }
    }
    let home = |i: usize| {
        let (x, y) = cell_of(&l[i]);
        land.ix(x, y)
    };
    let mut in_hand: Vec<usize> = Vec::new(); // resource tiles whose cell a piece took
    for i in 0..out.len() {
        if ncell[i] == 1 && res[i] && !pin[i] {
            match home(i) {
                Some(k) if occ[k] < 0 => occ[k] = i as i32,
                _ => in_hand.push(i),
            }
        }
    }
    let dist = |i: usize, c: usize| {
        let (x, y) = land.xy(c);
        let (hx, hy) = cell_of(&l[i]);
        (hx - x).abs() + (hy - y).abs()
    };
    let put = |out: &mut Vec<Bld>, occ: &mut Vec<i32>, i: usize, c: usize| {
        let (x, y) = land.xy(c);
        let (a, b) = gd.footprint(&out[i].ty, out[i].rot).cells[0];
        out[i].x = x - a;
        out[i].y = y - b;
        occ[c] = i as i32;
    };
    // the fillers: the nearest free one-cell building each (its cell must be free of a tile: a tile standing there is
    // taken in hand)
    let mut spare: Vec<usize> = trophies.clone();
    let mut n_fill = 0usize;
    for &c in &fillers {
        if occ[c] >= 0 {
            let t = occ[c] as usize;
            if ncell[t] == 1 && res[t] {
                in_hand.push(t);
                occ[c] = -1;
            } else {
                return None;
            }
        }
        let k = (0..spare.len()).min_by_key(|&k| (dist(spare[k], c), spare[k]))?;
        let t = spare.swap_remove(k);
        if home(t) != Some(c) {
            n_fill += 1;
        }
        put(&mut out, &mut occ, t, c);
    }
    // the one-cell buildings left over: back on their own cell when that closes nothing in, else the nearest cell that
    // does not
    let open_of = |occ: &[i32]| -> Vec<bool> { (0..n).map(|c| land.owned[c] && (occ[c] < 0 || res[occ[c] as usize])).collect() };
    let closes = |field: &mut Field, occ: &[i32]| -> usize {
        field.open = open_of(occ);
        let f = field.label();
        (0..n).filter(|&c| field.open[c] && field.comp[c] != f).count()
    };
    spare.sort_unstable();
    for t in spare {
        let mut cands: Vec<usize> = (0..n).filter(|&c| land.owned[c] && occ[c] < 0).collect();
        cands.sort_by_key(|&c| (dist(t, c), c));
        let mut done = false;
        let base = closes(&mut field, &occ); // (what other blocks close in)
        for &c in cands.iter().take(40) {
            occ[c] = t as i32;
            if closes(&mut field, &occ) <= base {
                put(&mut out, &mut occ, t, c);
                done = true;
                break;
            }
            occ[c] = -1;
        }
        if !done {
            // its own cell holds a tile now, or every near cell closes something in: swap with the nearest tile that works
            let mut tiles_near: Vec<usize> = (0..n).filter(|&c| occ[c] >= 0 && ncell[occ[c] as usize] == 1 && res[occ[c] as usize] && !pin[occ[c] as usize]).collect();
            tiles_near.sort_by_key(|&c| (dist(t, c), c));
            for &c in tiles_near.iter().take(60) {
                let was = occ[c];
                occ[c] = t as i32;
                if closes(&mut field, &occ) <= base {
                    in_hand.push(was as usize);
                    put(&mut out, &mut occ, t, c);
                    done = true;
                    break;
                }
                occ[c] = was;
            }
        }
        if !done {
            return None;
        }
    }
    // the tiles in hand: the nearest free cell each
    // (a free cell of the field: one another block closes in would close the tile in)
    field.open = open_of(&occ);
    let fid = field.label();
    let on_field: Vec<bool> = (0..n).map(|c| field.comp[c] == fid && fid >= 0).collect();
    // the lifted many-celled tiles first (the most cells first): the nearest spot of free cells or one-cell tiles (taken in
    // hand) with a cell on the field, a turn and each tile in the way costing a little (a tile's cells are open whatever
    // stands on them, so the field stays as it is)
    let mut bigs: Vec<usize> = (0..out.len()).filter(|&i| big_res[i]).collect();
    bigs.sort_by_key(|&i| (std::cmp::Reverse(ncell[i]), l[i].id));
    for t in bigs {
        let mut best: Option<(i64, i64, i64, i64)> = None; // (cost, x, y, rot)
        for &rot in &gd.def(&out[t].ty).distinct {
            let fp = gd.footprint(&out[t].ty, rot);
            for y in land.y0..land.y0 + land.h {
                'spot: for x in land.x0..land.x0 + land.w {
                    let (mut displaced, mut on) = (0i64, false);
                    for (a, b) in &fp.cells {
                        let Some(k) = land.ix(x + a, y + b).filter(|&k| land.owned[k]) else { continue 'spot };
                        if occ[k] >= 0 {
                            let o = occ[k] as usize;
                            if !(ncell[o] == 1 && res[o] && !pin[o]) {
                                continue 'spot;
                            }
                            displaced += 1;
                        }
                        on |= on_field[k];
                    }
                    if !on {
                        continue;
                    }
                    let cost = (x - l[t].x).abs() + (y - l[t].y).abs() + (gd.footprint(&out[t].ty, rot).cells != gd.footprint(&l[t].ty, l[t].rot).cells) as i64 + 3 * displaced;
                    if best.is_none_or(|b| (cost, x, y, rot) < b) {
                        best = Some((cost, x, y, rot));
                    }
                }
            }
        }
        let (_, x, y, rot) = best?;
        for (a, b) in &gd.footprint(&out[t].ty, rot).cells {
            let k = land.ix(x + a, y + b).unwrap();
            if occ[k] >= 0 {
                in_hand.push(occ[k] as usize);
            }
            occ[k] = t as i32;
        }
        // (a turn that gives the same cells, as a square tile's, is no turn)
        let cells_at = |r: i64| {
            let mut c = gd.footprint(&out[t].ty, r).cells.clone();
            c.sort_unstable();
            c
        };
        let turn = cells_at(rot) != cells_at(out[t].rot);
        if (out[t].x, out[t].y) != (x, y) || turn {
            moved += 1;
            turned += turn as usize;
        }
        out[t].x = x;
        out[t].y = y;
        out[t].rot = rot;
    }
    in_hand.sort_unstable();
    for t in in_hand {
        let c = (0..n).filter(|&c| land.owned[c] && occ[c] < 0).min_by_key(|&c| (!on_field[c], dist(t, c), c))?;
        put(&mut out, &mut occ, t, c);
    }
    if !is_valid(gd, &out, tiles) || field.inside(gd, &out).len() >= field.inside(gd, l).len() {
        if debug {
            eprintln!("  pack: the packing found is refused: valid {}, {} -> {} resource tiles inside", is_valid(gd, &out, tiles), field.inside(gd, l).len(), field.inside(gd, &out).len());
        }
        return None;
    }
    *l = out;
    Some(Packed { moved, turned, fillers: n_fill, nodes })
}

// ---------------------------------------------------------------- harvesters out in the field

/// Harvesters standing in the block go out into the field (the module text, step 1). `pin`: never moved. Returns how
/// many moved.
pub fn harvesters_out(gd: &GameData, l: &mut [Bld], tiles: &Tiles, roles: &Roles, pin: &[bool]) -> usize {
    let mut field = Field::new(tiles);
    let land = field.land.clone();
    let n = land.len();
    let res = res_of(gd, l);
    let ncell: Vec<usize> = l.iter().map(|b| gd.footprint(&b.ty, b.rot).cells.len()).collect();
    // each harvester's tiles
    let mut tiles_of: FxHashMap<usize, Vec<usize>> = FxHashMap::default();
    for (t, hs) in roles.harv_of.iter().enumerate() {
        if roles.role[t] == Role::Tile {
            for &h in hs {
                tiles_of.entry(h).or_default().push(t);
            }
        }
    }
    let mut hs: Vec<usize> = (0..l.len())
        .filter(|&i| !pin[i] && !l[i].planned && !res[i] && ((roles.role[i] == Role::Harvester && tiles_of.contains_key(&i)) || l[i].ty == crate::gatherer::HUT))
        .collect();
    hs.sort_by_key(|&i| l[i].id);
    let mut moved = 0usize;
    for h in hs {
        let owner = field.owner_of(gd, l);
        for c in 0..n {
            let o = owner[c];
            field.open[c] = land.owned[c] && (o < 0 || res[o as usize]);
        }
        let f = field.label();
        let in_field = |c: usize| field.comp[c] == f && f >= 0;
        // the block h stands in: the buildings joined to it through building cells and closed-in cells
        let solid = |c: usize| land.owned[c] && !in_field(c);
        let mine: Vec<usize> = gd.footprint(&l[h].ty, l[h].rot).cells.iter().filter_map(|(a, c)| land.ix(l[h].x + a, l[h].y + c)).filter(|&c| land.owned[c]).collect();
        // (a harvester with a cell off the owned land, an invalid start: left alone; the grid's margin has no neighbours)
        if mine.len() != gd.footprint(&l[h].ty, l[h].rot).cells.len() {
            continue;
        }
        let mut seen = vec![false; n];
        let mut stack = mine.clone();
        for &c in &mine {
            seen[c] = true;
        }
        let mut others: Vec<i32> = Vec::new();
        while let Some(c) = stack.pop() {
            let o = owner[c];
            if o >= 0 && o as usize != h && !res[o as usize] && ncell[o as usize] > 1 && !others.contains(&o) {
                others.push(o);
            }
            for nk in land.nb(c) {
                if solid(nk) && !seen[nk] {
                    seen[nk] = true;
                    stack.push(nk);
                }
            }
        }
        if others.len() < BLOCK_MIN {
            continue;
        }
        let hut = l[h].ty == crate::gatherer::HUT;
        let on_field = mine.iter().any(|&c| land.nb(c).iter().any(|&nk| land.owned[nk] && in_field(nk)));
        if hut && on_field {
            continue;
        }
        // the tiles of its resource no other harvester of it reaches
        let own: Vec<usize> = if hut {
            vec![]
        } else {
            tiles_of[&h].iter().copied().filter(|&t| !roles.harv_of[t].iter().any(|&o| o != h && in_range(gd, &l[o], &l[t]))).collect()
        };
        let now = own.iter().filter(|&&t| in_range(gd, &l[h], &l[t])).count();
        // prefix sums of those tiles' cells, for a first estimate
        let (w, hh) = (land.w as usize, land.h as usize);
        let mut pre = vec![0i32; (w + 1) * (hh + 1)];
        let mut mark = vec![0i32; n];
        for &t in &own {
            let (a, b) = gd.footprint(&l[t].ty, l[t].rot).cells[0];
            if let Some(c) = land.ix(l[t].x + a, l[t].y + b) {
                mark[c] = 1;
            }
        }
        for y in 0..hh {
            for x in 0..w {
                pre[(y + 1) * (w + 1) + x + 1] = mark[y * w + x] + pre[y * (w + 1) + x + 1] + pre[(y + 1) * (w + 1) + x] - pre[y * (w + 1) + x];
            }
        }
        let rect = |xa: i64, ya: i64, xb: i64, yb: i64| -> i32 {
            // cells xa..=xb, ya..=yb in tile coordinates
            let (xa, xb) = ((xa - land.x0).clamp(0, w as i64), (xb - land.x0 + 1).clamp(0, w as i64));
            let (ya, yb) = ((ya - land.y0).clamp(0, hh as i64), (yb - land.y0 + 1).clamp(0, hh as i64));
            if xb <= xa || yb <= ya {
                return 0;
            }
            let p = |x: i64, y: i64| pre[y as usize * (w + 1) + x as usize];
            p(xb, yb) - p(xa, yb) - p(xb, ya) + p(xa, ya)
        };
        let rr = range_world(gd, &l[h]);
        // the free-standing spots: every cell on a one-cell tile of the field (or nothing), nothing but open land all round
        let mut spots: Vec<(i32, i64, [i64; 3])> = Vec::new(); // (estimate, distance from where it stands, spot)
        for &rot in &gd.def(&l[h].ty).distinct {
            let fp = gd.footprint(&l[h].ty, rot);
            for y in land.y0 + 1..land.y0 + land.h - 1 {
                'spot: for x in land.x0 + 1..land.x0 + land.w - 1 {
                    for (a, c) in &fp.cells {
                        let Some(k) = land.ix(x + a, y + c) else { continue 'spot };
                        let o = owner[k];
                        if !land.owned[k] || !in_field(k) || (o >= 0 && (ncell[o as usize] != 1 || pin[o as usize])) {
                            continue 'spot;
                        }
                        for (dx, dy) in [(-1, -1), (0, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (0, 1), (1, 1)] {
                            match land.ix(x + a + dx, y + c + dy) {
                                Some(q) if land.owned[q] && in_field(q) => {}
                                _ => continue 'spot,
                            }
                        }
                    }
                    let (sx, sy) = ((x as f64 + (fp.w - 1) as f64 / 2.0) * TILE, (y as f64 + (fp.h - 1) as f64 / 2.0) * TILE);
                    let lo = |s: f64| ((s - rr - CELL_HALF) / TILE).ceil() as i64;
                    let hi = |s: f64| ((s + rr + CELL_HALF) / TILE).floor() as i64;
                    let mut est = rect(lo(sx), lo(sy), hi(sx), hi(sy));
                    // (the tiles it would stand on move away)
                    est -= fp.cells.iter().filter(|(a, c)| land.ix(x + a, y + c).is_some_and(|k| mark[k] == 1)).count() as i32;
                    let far = (x - l[h].x).abs() + (y - l[h].y).abs();
                    spots.push((est, far, [x, y, rot]));
                }
            }
        }
        if spots.is_empty() {
            continue;
        }
        if hut {
            spots.sort_by_key(|s| (s.1, s.2));
        } else {
            spots.sort_by_key(|s| (std::cmp::Reverse(s.0), s.1, s.2));
        }
        // the exact count of the best few
        let mut best: Option<(usize, [i64; 3])> = None;
        for &(_, _, p) in spots.iter().take(if hut { 1 } else { 8 }) {
            let mut q = l[h].clone();
            q.x = p[0];
            q.y = p[1];
            q.rot = p[2];
            let under: Vec<usize> = gd.footprint(&q.ty, q.rot).cells.iter().filter_map(|(a, c)| land.ix(q.x + a, q.y + c)).filter(|&k| owner[k] >= 0).map(|k| owner[k] as usize).collect();
            let cnt = own.iter().filter(|&&t| !under.contains(&t) && in_range(gd, &q, &l[t])).count();
            if best.is_none_or(|(bc, _)| cnt > bc) {
                best = Some((cnt, p));
            }
        }
        let Some((cnt, p)) = best else { continue };
        if !hut && cnt <= now {
            continue;
        }
        // move it; the tiles it lands on take the cells it left (the nearest each)
        let mut q = l[h].clone();
        q.x = p[0];
        q.y = p[1];
        q.rot = p[2];
        let new_cells: Vec<usize> = gd.footprint(&q.ty, q.rot).cells.iter().filter_map(|(a, c)| land.ix(q.x + a, q.y + c)).collect();
        let mut free: Vec<usize> = mine.iter().copied().filter(|c| !new_cells.contains(c)).collect();
        let mut under: Vec<usize> = new_cells.iter().filter(|&&k| owner[k] >= 0 && owner[k] as usize != h).map(|&k| owner[k] as usize).collect();
        under.sort_unstable();
        l[h] = q;
        for t in under {
            let (a, b) = gd.footprint(&l[t].ty, l[t].rot).cells[0];
            let Some(k) = (0..free.len()).min_by_key(|&k| {
                let (x, y) = land.xy(free[k]);
                ((l[t].x + a - x).abs() + (l[t].y + b - y).abs(), free[k])
            }) else {
                break;
            };
            let (x, y) = land.xy(free.swap_remove(k));
            l[t].x = x - a;
            l[t].y = y - b;
        }
        moved += 1;
    }
    moved
}

// ---------------------------------------------------------------- the last resort: tiles out into the field

/// evict: how many spots (nearest first) one tile tries, each through the caller's check.
pub const EVICT_TRIES: usize = 4;

/// THE LAST RESORT (enclosed2, 9 Dec): every resource tile still inside the cluster after the packing (a block no packing
/// was found for, a zoned start whose buildings cut the field in two and leave tiles in the smaller part) goes out to the
/// nearest spot of empty cells with a cell on the field, the most cells first. A tile's cells are open whatever stands on
/// them, so the field does not change: what it leaves behind is an empty pocket, which the rule allows (only resource
/// tiles count) and the search may fill. `pin`: never moved. `ok`: the caller's check after each tile (a legal launch
/// stays legal, the wedge lock holds); a tile whose EVICT_TRIES nearest spots all fail it stays. Returns how many moved.
pub fn evict(gd: &GameData, l: &mut [Bld], tiles: &Tiles, pin: &[bool], ok: &mut dyn FnMut(&[Bld]) -> bool) -> usize {
    let mut field = Field::new(tiles);
    let land = field.land.clone();
    let n = land.len();
    let ins = field.inside(gd, l);
    if ins.is_empty() {
        return 0;
    }
    let res = res_of(gd, l);
    let mut owner = field.owner_of(gd, l);
    for c in 0..n {
        let o = owner[c];
        field.open[c] = land.owned[c] && (o < 0 || res[o as usize]);
    }
    let f = field.label();
    let on_field: Vec<bool> = (0..n).map(|c| f >= 0 && field.comp[c] == f).collect();
    let ncell = |b: &Bld| gd.footprint(&b.ty, b.rot).cells.len();
    let mut todo: Vec<usize> = ins.into_iter().filter(|&i| !pin[i]).collect();
    todo.sort_by_key(|&i| (std::cmp::Reverse(ncell(&l[i])), l[i].id));
    let mut moved = 0usize;
    for t in todo {
        let mut spots: Vec<(i64, i64, i64, i64)> = Vec::new(); // (distance, x, y, rot)
        for &rot in &gd.def(&l[t].ty).distinct {
            let fp = gd.footprint(&l[t].ty, rot);
            for y in land.y0..land.y0 + land.h {
                'spot: for x in land.x0..land.x0 + land.w {
                    let mut on = false;
                    for (a, b) in &fp.cells {
                        let Some(k) = land.ix(x + a, y + b).filter(|&k| land.owned[k] && owner[k] < 0) else { continue 'spot };
                        on |= on_field[k];
                    }
                    if on {
                        spots.push(((x - l[t].x).abs() + (y - l[t].y).abs() + (rot.rem_euclid(4) != l[t].rot.rem_euclid(4)) as i64, x, y, rot));
                    }
                }
            }
        }
        spots.sort_unstable();
        let was = l[t].clone();
        for &(_, x, y, rot) in spots.iter().take(EVICT_TRIES) {
            l[t].x = x;
            l[t].y = y;
            l[t].rot = rot;
            if is_valid(gd, l, tiles) && ok(l) {
                for (a, b) in &gd.footprint(&was.ty, was.rot).cells {
                    if let Some(k) = land.ix(was.x + a, was.y + b) {
                        owner[k] = -1;
                    }
                }
                for (a, b) in &gd.footprint(&l[t].ty, rot).cells {
                    owner[land.ix(x + a, y + b).unwrap()] = t as i32;
                }
                moved += 1;
                break;
            }
            l[t] = was.clone();
        }
    }
    moved
}

// ---------------------------------------------------------------- the start

/// What clear_start did to a start.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Cleared {
    /// resource tiles inside the cluster before and after
    pub before: usize,
    pub left: usize,
    /// harvesters moved out into the field
    pub out: usize,
    /// buildings of the block that changed place, how many of them turned, one-cell buildings put in holes
    pub moved: usize,
    pub turned: usize,
    pub fillers: usize,
    /// resource tiles the last resort (evict) put out into the field
    pub evicted: usize,
    /// the packer's placements tried
    pub nodes: u64,
}

impl Cleared {
    pub fn text(&self) -> String {
        format!(
            "no resource tile inside the cluster: {} at the start, {} left; {} harvester(s) moved out into the field, the block packed again ({} buildings moved, {} of them turned, {} one-cell building(s) into holes){}",
            self.before, self.left, self.out, self.moved, self.turned, self.fillers,
            if self.evicted > 0 { format!("; {} resource tile(s) put out into the field", self.evicted) } else { String::new() }
        )
    }
}

/// Who never moves in the packer, by level: 0 the Iron Fortress, the build sites, the launch-lane buildings, the
/// harvesters and the Gatherer's Hut; 1 the Fortress and the sites; 2 only `keep`.
fn pins(l: &[Bld], roles: &Roles, keep: &[usize], level: u8, near: &[bool]) -> Vec<bool> {
    (0..l.len())
        .map(|i| {
            keep.contains(&i)
                || near[i]
                || match roles.role[i] {
                    Role::Fortress | Role::Site => level <= 1,
                    Role::Lane | Role::Harvester => level == 0,
                    _ => level == 0 && l[i].ty == crate::gatherer::HUT,
                }
        })
        .collect()
}

/// THE START OF EVERY SEED under the rule (the module text): harvesters out of the block into the field, then the block
/// packed with no hole. A start with no resource tile inside is left as it is. `keep`: indices of l that never move (the
/// wedge lock's buildings). `ok`: a check the result must pass (layout::clear_start_checked: the wedge lock still holds,
/// a launch the game allows stays allowed); a result that fails it, or is not a valid layout, is tried again with the
/// buildings near `keep` left alone, then without moving harvesters, and given up (l unchanged) when nothing passes.
pub fn clear_start(ctx: &ScoreCtx, l: &mut Vec<Bld>, tiles: &Tiles, keep: &[usize], ok: &mut dyn FnMut(&[Bld]) -> bool) -> Cleared {
    let gd = &*ctx.gd;
    let before = count(gd, l, tiles);
    // nothing inside: the start stays as it is (a searched layout's harvesters are where the search put them: a round-2
    // start, the planned-building stage, a town already cleared)
    if before == 0 {
        return Cleared::default();
    }
    let roles = classify(ctx, l);
    // the buildings within 3 cells of a kept one (second try)
    let near_keep: Vec<bool> = {
        let cells: Vec<(i64, i64)> = keep.iter().flat_map(|&k| crate::geometry::cells_of(gd, &l[k])).collect();
        l.iter()
            .map(|b| crate::geometry::cells_of(gd, b).iter().any(|&(x, y)| cells.iter().any(|&(kx, ky)| (x - kx).abs() <= 3 && (y - ky).abs() <= 3)))
            .collect()
    };
    let none = vec![false; l.len()];
    let mut best: Option<(Vec<Bld>, Cleared)> = None;
    let mut budget = CLEAR_NODES;
    let mut no_out = [false; 2]; // tried with no harvester moved, [far, near]
    for (out, near) in [(true, false), (true, true), (false, false), (false, true)] {
        if (keep.is_empty() && near) || (!out && no_out[near as usize]) {
            continue;
        }
        let near_v = if near { &near_keep } else { &none };
        let mut l2 = l.clone();
        let mut c = Cleared { before, ..Default::default() };
        if out {
            c.out = harvesters_out(gd, &mut l2, tiles, &roles, &pins(l, &roles, keep, 2, near_v));
        }
        if c.out == 0 {
            no_out[near as usize] = true;
        }
        c.left = count(gd, &l2, tiles);
        let budget0 = budget;
        // the blocks, the one closing in the most first; a block the packer cannot close at one level of pins is tried at
        // the next
        let mut level = 0u8;
        while c.left > 0 && level <= 2 {
            let pin = pins(&l2, &roles, keep, level, near_v);
            if let Some(p) = pack(gd, &mut l2, tiles, &pin, &mut budget) {
                c.moved += p.moved;
                c.turned += p.turned;
                c.fillers += p.fillers;
                c.left = count(gd, &l2, tiles);
            }
            level += 1;
        }
        c.nodes = budget0 - budget;
        if (c.left < before || (c.left == before && c.out > 0)) && best.as_ref().is_none_or(|b| c.left < b.1.left) && is_valid(gd, &l2, tiles) && ok(&l2) {
            let done = c.left == 0;
            best = Some((l2, c));
            if done {
                break;
            }
        }
    }
    // THE LAST RESORT, once no attempt cleared the start (review of #418: inside the attempts it stopped the later ones,
    // which might pack the block with no tile moved): what is still inside the best result (or the start as it is) goes
    // out into the field, each tile through the caller's check; skipped when that result fails the check already
    if best.as_ref().is_none_or(|b| b.1.left > 0) {
        let (mut l2, mut c) = best.clone().unwrap_or_else(|| (l.clone(), Cleared { before, left: before, ..Default::default() }));
        if is_valid(gd, &l2, tiles) && ok(&l2) {
            let pin = pins(&l2, &roles, keep, 2, &none);
            c.evicted = evict(gd, &mut l2, tiles, &pin, ok);
            c.left = count(gd, &l2, tiles);
            if c.evicted > 0 && c.left < best.as_ref().map_or(before, |b| b.1.left) && is_valid(gd, &l2, tiles) && ok(&l2) {
                best = Some((l2, c));
            }
        }
    }
    match best {
        Some((l2, c)) => {
            *l = l2;
            c
        }
        None => Cleared { before, left: before, ..Default::default() },
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::economy::Goal;
    use crate::geometry::cells_of;
    use crate::harvest::AimMode;
    use crate::layout::{ctx_for, ScoreOpts};
    use crate::score::build_start;
    use crate::town::Town;
    use std::path::PathBuf;
    use std::sync::Arc;

    /// (the save, whether the start can be cleared: every one since enclosed2, 9 Dec; the two early towns have Forests and
    /// Wheat Fields (2x2) closed in, which the packer lifts out and puts back on the field)
    const SAVES: [(&str, bool); 5] = [
        ("data/fixtures/save-3dec-0230.json", true),
        ("data/fixtures/save-3dec-1448.json", true),
        ("data/fixtures/save-3dec-2129.json", true),
        ("data/fixtures/pro/apo-zarcos.json", true),
        ("data/fixtures/harvests/n-20261208-0457/before.json", true),
    ];

    fn setup(save: &str) -> Option<(ScoreCtx, crate::score::Start)> {
        let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (gp, sp) = (root.join("web/app/src/data/gamedata.json"), root.join(save));
        if !gp.exists() || !sp.exists() {
            return None;
        }
        let gd = Arc::new(GameData::from_json_str(&std::fs::read_to_string(gp).unwrap()).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap()).unwrap());
        let o = ScoreOpts { aim: Some(AimMode::Scripted), harvests_per_hour: Some(1.69), goal: Some(Goal::Build), site_min_bp: Some(8.0), ..Default::default() };
        let ctx = ctx_for(gd, town, &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        Some((ctx, st))
    }

    /// The rule's count by its definition, the slow way: a resource tile is inside when no cell of it can reach the
    /// largest group of open cells.
    fn slow_inside(gd: &GameData, l: &[Bld], tiles: &Tiles) -> Vec<usize> {
        let res = res_of(gd, l);
        let mut at: FxHashMap<i64, usize> = FxHashMap::default();
        for (i, b) in l.iter().enumerate() {
            for (x, y) in cells_of(gd, b) {
                at.insert(crate::geometry::tkey(x, y), i);
            }
        }
        let open = |k: i64| tiles.contains(&k) && at.get(&k).is_none_or(|&i| res[i]);
        let mut group: FxHashMap<i64, usize> = FxHashMap::default();
        let mut sizes: Vec<usize> = Vec::new();
        let mut keys: Vec<i64> = tiles.iter().copied().collect();
        keys.sort_by_key(|&k| (ty(k), tx(k)));
        for &k in &keys {
            if !open(k) || group.contains_key(&k) {
                continue;
            }
            let id = sizes.len();
            let mut n = 0;
            let mut stack = vec![k];
            group.insert(k, id);
            while let Some(c) = stack.pop() {
                n += 1;
                let (x, y) = (tx(c), ty(c));
                for nk in [(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)].map(|(a, b)| crate::geometry::tkey(a, b)) {
                    if open(nk) && !group.contains_key(&nk) {
                        group.insert(nk, id);
                        stack.push(nk);
                    }
                }
            }
            sizes.push(n);
        }
        let field = (0..sizes.len()).max_by_key(|&i| (sizes[i], std::cmp::Reverse(i)));
        (0..l.len())
            .filter(|&i| res[i] && !cells_of(gd, &l[i]).iter().any(|&(x, y)| group.get(&crate::geometry::tkey(x, y)).copied() == field && field.is_some()))
            .collect()
    }

    /// The field test agrees with the definition done the slow way, on every fixture, and the anneal loop's form of it
    /// (from the occupancy grid) gives the same number.
    #[test]
    fn inside_is_the_tiles_cut_off_from_the_field() {
        for (save, _) in SAVES {
            let Some((ctx, st)) = setup(save) else { return };
            let gd = &*ctx.gd;
            let got = inside(gd, &st.start, &st.tiles);
            assert_eq!(got, slow_inside(gd, &st.start, &st.tiles), "{save}");
            assert!(got.iter().all(|&i| gd.roles(&st.start[i].ty).has_resource), "{save}: only resource tiles are counted");
            let mut f = Field::new(&st.tiles);
            let owner = f.owner_of(gd, &st.start);
            let cells: usize = got.iter().map(|&i| cells_of(gd, &st.start[i]).len()).sum();
            assert_eq!(f.inside_owner(&owner, &res_of(gd, &st.start)), cells, "{save}: the anneal loop's count");
            eprintln!("{save}: {} resource tiles inside the cluster", got.len());
        }
    }

    /// clear_start on every fixture: no resource tile is left inside the cluster (his town of 8 Dec, a pro town, his 3 Dec
    /// evening town) or no more than before (the early towns with many-celled tiles closed in), the layout is valid with
    /// the same buildings, one-cell buildings only change cells (never turn), a kept building never moves, a check that
    /// refuses everything leaves the start as it was, the same start gives the same result twice, and a start with nothing
    /// inside is not touched (no harvester moved either).
    #[test]
    fn clear_start_leaves_no_tile_inside() {
        let mut cleared_any = 0;
        for (save, clears) in SAVES {
            let Some((ctx, st)) = setup(save) else { return };
            let gd = &*ctx.gd;
            let (start, tiles) = (&st.start, &st.tiles);
            let before = count(gd, start, tiles);
            let mut l = start.clone();
            let t = std::time::Instant::now();
            let c = clear_start(&ctx, &mut l, tiles, &[], &mut |_| true);
            eprintln!("{save}: {} ({} placements, {:.2} s)", c.text(), c.nodes, t.elapsed().as_secs_f64());
            assert_eq!(c.before, before, "{save}");
            assert_eq!(c.left, count(gd, &l, tiles), "{save}: the count it reports");
            assert!(c.left <= before, "{save}: more inside the cluster than before");
            if clears {
                assert_eq!(c.left, 0, "{save}: {} resource tiles left inside the cluster (of {before})", c.left);
                cleared_any += before;
            }
            assert!(is_valid(gd, &l, tiles), "{save}: an invalid layout");
            assert!(l.iter().zip(start.iter()).all(|(a, b)| a.id == b.id && a.ty == b.ty && a.lvl == b.lvl && a.state == b.state), "{save}: the buildings changed");
            for (a, b) in l.iter().zip(start.iter()) {
                if cells_of(gd, b).len() == 1 {
                    assert_eq!(a.rot, b.rot, "{save}: one-cell #{} turned", b.id);
                }
            }
            // the same start gives the same result (no clock, no map order in it)
            let mut twin = start.clone();
            let ct = clear_start(&ctx, &mut twin, tiles, &[], &mut |_| true);
            assert!(twin == l && ct == c, "{save}: the same start cleared twice gives two results");
            // a second call: a cleared start (nothing inside) is left exactly as it is, harvesters included; one that could
            // not be cleared never gets worse
            let mut again = l.clone();
            let c2 = clear_start(&ctx, &mut again, tiles, &[], &mut |_| true);
            if c.left == 0 {
                assert!(again == l && c2 == Cleared::default(), "{save}: a start with nothing inside was changed: {}", c2.text());
            } else {
                assert!(c2.before == c.left && c2.left <= c.left, "{save}: a second call");
            }
            assert!(is_valid(gd, &again, tiles), "{save}: a second call left an invalid layout");
            // kept buildings never move: keep the first buildings that moved
            let keep: Vec<usize> = (0..l.len()).filter(|&i| l[i].pos() != start[i].pos() && cells_of(gd, &l[i]).len() > 1).take(3).collect();
            let mut lk = start.clone();
            let ck = clear_start(&ctx, &mut lk, tiles, &keep, &mut |_| true);
            for &i in &keep {
                assert_eq!(lk[i].pos(), start[i].pos(), "{save}: kept #{} moved", start[i].id);
            }
            assert!(ck.left <= before && is_valid(gd, &lk, tiles), "{save}: with kept buildings");
            // a check that refuses every result: the start stays
            let mut ln = start.clone();
            let cn = clear_start(&ctx, &mut ln, tiles, &[], &mut |_| false);
            assert_eq!(&ln, start, "{save}: a refused result changed the start");
            assert_eq!((cn.left, cn.moved, cn.out), (before, 0, 0), "{save}");
        }
        assert!(cleared_any > 0, "no fixture had a resource tile inside its cluster (the test proves little)");
    }

    /// enclosed2 (9 Dec): the zoned starts of the early towns, whose Forests and Wheat Fields the zones close in (his 3 Dec
    /// evening town's kept 28 to 69 before), all clear to 0, valid, with the same buildings.
    #[test]
    fn zoned_starts_of_early_towns_clear() {
        for save in ["data/fixtures/save-3dec-0230.json", "data/fixtures/save-3dec-2129.json"] {
            let Some((ctx, st)) = setup(save) else { return };
            let gd = &*ctx.gd;
            let mut tried = 0;
            for v in 0..8 {
                let Some((mut l, _, _)) = crate::zones::zone_start(&ctx, &st.start, &st.tiles, &ctx.launch, v) else { continue };
                let before = count(gd, &l, &st.tiles);
                let z = l.clone();
                let c = clear_start(&ctx, &mut l, &st.tiles, &[], &mut |_| true);
                eprintln!("{save} zone {v}: {}", c.text());
                assert_eq!(c.left, 0, "{save} zone {v}: {} of {before} left inside", c.left);
                assert!(is_valid(gd, &l, &st.tiles), "{save} zone {v}: an invalid layout");
                assert!(l.iter().zip(z.iter()).all(|(a, b)| a.id == b.id && a.ty == b.ty), "{save} zone {v}: the buildings changed");
                tried += (before > 0) as usize;
            }
            assert!(tried > 0, "{save}: no zoned start had a tile inside (the test proves little)");
        }
    }

    /// The last resort (evict): a tile left inside goes to the nearest empty spot with a cell on the field; the field does
    /// not change, a pinned tile stays, a check that refuses every spot leaves the tile where it was.
    #[test]
    fn evict_puts_tiles_out_on_the_field() {
        let Some((ctx, st)) = setup("data/fixtures/save-3dec-1448.json") else { return };
        let gd = &*ctx.gd;
        let (l0, tiles) = (&st.start, &st.tiles);
        let ins = inside(gd, l0, tiles);
        assert!(!ins.is_empty());
        let none = vec![false; l0.len()];
        let mut l = l0.clone();
        let n = evict(gd, &mut l, tiles, &none, &mut |_| true);
        assert!(n > 0 && is_valid(gd, &l, tiles));
        let left = count(gd, &l, tiles);
        assert!(left < ins.len(), "{} -> {left}", ins.len());
        // only the tiles that were inside moved
        for i in 0..l.len() {
            if l[i] != l0[i] {
                assert!(ins.contains(&i), "#{} moved but was not inside", l0[i].id);
            }
        }
        // pinned: none moves
        let mut lp = l0.clone();
        let pin: Vec<bool> = (0..l0.len()).map(|i| ins.contains(&i)).collect();
        assert_eq!(evict(gd, &mut lp, tiles, &pin, &mut |_| true), 0);
        assert_eq!(&lp, l0);
        // refused: none moves
        let mut lr = l0.clone();
        assert_eq!(evict(gd, &mut lr, tiles, &none, &mut |_| false), 0);
        assert_eq!(&lr, l0);
    }
}
