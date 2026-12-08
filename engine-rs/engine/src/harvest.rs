//! The harvest simulator of tools/harvest_sim.py (web/engine/src/harvest.ts, tools/harvest_core.c): Field, crew,
//! pack, the reference loop `run` (bit-identical with run_py and the C core), aim spreads, sampled stock, ensembles,
//! first hits. + - * / sqrt floor only in the Python order; launches through fdlibm; CPython's Mersenne Twister for
//! the aim spread and the sampled stock; splitmix64 for Gold Mine rolls.

use crate::economy::{bp_left, char_levels, house_ability, opts_with, EconOptsPartial, StockParam};
use crate::fdlibm::{atan2, cos, radians, sin};
use crate::gamedata::{GameData, NumOrList};
use crate::geometry::{cells_of, centre, in_range, tkey, tx, ty, Bld, FxIndexMap, Tiles};
use crate::town::{truthy, Town};
use indexmap::IndexMap;
use rustc_hash::FxHashMap;
use serde_json::{json, Value};

pub const TILE: f64 = 1.125;
const HALF: f64 = TILE / 2.0;
pub const BASE_CLOCK: f64 = 5.0;
const CLOCK_PER_WORKER: f64 = 1.0;
pub const LAUNCH_GAP: f64 = 0.3;
const BASE_SPEED: f64 = 5.0;
const ACCEL: f64 = 0.2;
pub const MAX_SPEED: f64 = 100.0;
pub const PICKUP: f64 = 0.125;
/// The pickup circle reaches this much further (Box2D's polygon skin, b2TestOverlap with radii): two fixed-dt harvests
/// graze a wheat tile between 0.125 and 0.135 and the game takes it, or stays in touch with it (notes/sim-trace.md).
/// Only in the f32 mode: the 64-bit scoring keeps 0.125.
pub const PICKUP_SKIN: f64 = 0.01;
pub const SKIN: f64 = 0.001;
const MAX_SUBSTEPS: i32 = 10;
const WHEAT_BOX: f64 = 0.9;
const MASTER_SECS: f64 = 0.2;
const MASTER_MAX: i32 = 20;
/// The Road Keeper's BuildingType (58): CalculateBonuses adds its bonus x 0.01 to WorkerMoveSpeedMult.
pub const ROAD_KEEPER: &str = "kCobbler";
/// BuildingType 57: CalculateBonuses adds its bonus to HarvestLength.
pub const WATCH_TOWER: &str = "kWatchTower";
pub const EXCLUDED_WORKSTATIONS: [&str; 3] = ["kGoldMine", "kIdleLauncher", "kCrystalCavern"];
pub const WALL: i32 = -1;
pub const BOTTOM: i32 = -2;
/// The scene's BottomCollider top face (box 106.6 x 7 centred at y -4.0): the bottom wall is the plane y = BOTTOM_Y.
pub const BOTTOM_Y: f64 = -0.5;
pub const EMPTY: i32 = -9;
/// Frames per second: the game moves the workers by each frame's own delta (harvest_sim.py header).
pub const DEFAULT_FPS: f64 = 240.0;
/// Each frame lasts (1 / fps) x (1 + this x u), u uniform in [-1, 1) from the run's seed.
pub const DEFAULT_FRAME_JITTER: f64 = 0.002;
/// The share of frames that last two (a missed vsync) and three frame times: the game PC, 240 Hz VSync, the 3 Dec memory
/// traces (8.1 % doubled, 0.05-0.1 % tripled; the other frames sd/mean 0.13 %, DEFAULT_FRAME_JITTER).
pub const DEFAULT_FRAME_DOUBLE: f64 = 0.082;
pub const DEFAULT_FRAME_TRIPLE: f64 = 0.001;
/// harvest_sim.FRAME_SALT: the frame-time stream is splitmix64 seeded with (run seed XOR this).
/// TimeMgr._defaultFixedDeltaTime (float32 1/60 at game speed 1): a frame of at least this long runs
/// n = min(3, floor(frame / step)) fixed updates (MoveBalls passes) of frame / n each (TimeMgr.MyUpdate 0x1803EF210,
/// notes/sim-code-audit.md #4).
pub const FIXED_STEP: f64 = 0.01666666753590107;
pub const MAX_PASSES: i64 = 3;
/// The town's walls (scene level2, BoxCollider2D on layer 8 Environment, in kLayerMaskBounce; audit #3, #14): chunk
/// (i, j) is covered by Chunk_Base_Cover_Placed_* x [9i - 0.57, 9i + 8.43] by y [6.75j - 0.666, 6.75j + 6.084] while it
/// is not bought (BaseGridMgr.RefreshChunkCovers), 0.0075 left of and 0.1035 below its cells; the start chunk (2, 0)
/// has none. Plus the board's LeftWall, RightWall and TopWall, and the side faces of BotWall_Left / BotWall_Right
/// (BOT_WALLS; their top and the BottomCollider's are the BOTTOM plane).
pub const COVER: (f64, f64, f64, f64) = (-0.57, -0.666, 8.43, 6.084);
pub const BOARD_WALLS: [(f64, f64, f64, f64); 3] =
    [(-9.37, -10.0, -0.37, 114.2), (44.3, -29.1, 53.3, 95.1), (-34.425, 33.025, 84.825, 39.775)];
/// The board's two bottom side walls (scene level2 BotWall_Left / BotWall_Right: BoxCollider2D 9 x 7 at scale (3, 1),
/// centred at (4.03, -4.0) and (40.03, -4.0)): x [-9.47, 17.53] and [26.53, 53.53], y [-7.5, -0.5]. Their top is the
/// floor (the plane BOTTOM_Y, wall_hit leaves it to the floor test); their inner side faces stand below the floor at
/// x 17.53 and 26.53, 0.0925 inside the start chunk (2, 0)'s first and last columns. A launcher between them (x 17.53
/// to 26.53) is outside both, and a worker it sends sideways below the floor meets that face: on the 8 Dec "Fruitless
/// Endeavor" (launch x 17.6513 at 129 degrees, notes/wedge.md) every worker hit BotWall_Left's face at y -0.69 instead
/// of the chunk (1, 0) cover's at -0.57, bounced into the Snowy Trophy's underside and dropped out of the town.
/// A launcher inside one (x below 17.53 or above 26.53) is ignored by it, as Box2D ignores a collider holding the ray's
/// origin.
pub const BOT_WALLS: [(f64, f64, f64, f64); 2] = [(-9.47, -7.5, 17.53, BOTTOM_Y), (26.53, -7.5, 53.53, BOTTOM_Y)];

/// The wall boxes a worker in the bought chunks of `tiles` can reach (covers of the chunks not bought, board walls),
/// those within two cells of the bought area.
pub fn scene_walls(tiles: &Tiles) -> Vec<(f64, f64, f64, f64)> {
    let (mut minx, mut maxx, mut miny, mut maxy) = (i64::MAX, i64::MIN, i64::MAX, i64::MIN);
    let mut bought: FxHashMap<(i64, i64), ()> = FxHashMap::default();
    for &k in tiles {
        let (x, y) = (tx(k), ty(k));
        minx = minx.min(x);
        maxx = maxx.max(x);
        miny = miny.min(y);
        maxy = maxy.max(y);
        bought.insert((x.div_euclid(8), y.div_euclid(6)), ());
    }
    let (lo_x, hi_x) = ((minx as f64 - 2.5) * TILE, (maxx as f64 + 2.5) * TILE);
    let (lo_y, hi_y) = ((miny as f64 - 2.5) * TILE, (maxy as f64 + 2.5) * TILE);
    let mut out = Vec::new();
    for i in 0..5i64 {
        for j in 0..5i64 {
            if bought.contains_key(&(i, j)) || (i, j) == (2, 0) {
                continue;
            }
            let (fi, fj) = (9.0 * i as f64, 6.75 * j as f64);
            out.push((fi + COVER.0, fj + COVER.1, fi + COVER.2, fj + COVER.3));
        }
    }
    out.extend_from_slice(&BOARD_WALLS);
    out.extend_from_slice(&BOT_WALLS);
    out.retain(|b| b.2 > lo_x && b.0 < hi_x && b.3 > lo_y && b.1 < hi_y);
    out
}

/// The same wall boxes with the faces Box2D gets (FieldOpts.exact_f32): in f32, the collider's centre (level2's
/// Transforms: a cover at (9 i + 3.93, 6.75 j + 2.709), half 4.5 x 3.375) minus / plus the half size. Some faces are 1-2
/// ulps off the decimal value's f32: the underside of a second-row cover 6.0839996, the left board wall -0.3699999.
pub fn scene_walls32(tiles: &Tiles) -> Vec<(f64, f64, f64, f64)> {
    let face = |lo: f64, hi: f64, c: f64, h: f64| -> (f64, f64) {
        let (c, h) = (c as f32, h as f32);
        let (a, b) = ((c - h) as f64, (c + h) as f64);
        // the box must be the one scene_walls gave (a centre here that is not its middle would move a wall)
        debug_assert!((a - lo).abs() < 1e-5 && (b - hi).abs() < 1e-5, "wall {lo}..{hi} is not {a}..{b}");
        (a, b)
    };
    scene_walls(tiles)
        .into_iter()
        .map(|w| {
            // a board wall's centre and half size along x / y, where a worker can meet that face; the others as they are
            let (x0, x1) = if w == BOARD_WALLS[0] {
                face(w.0, w.2, -4.87, 4.5)
            } else if w == BOARD_WALLS[1] {
                face(w.0, w.2, 48.8, 4.5)
            } else if w == BOARD_WALLS[2] {
                (w.0, w.2)
            } else if w == BOT_WALLS[0] {
                face(w.0, w.2, 4.03, 13.5)
            } else if w == BOT_WALLS[1] {
                face(w.0, w.2, 40.03, 13.5)
            } else {
                face(w.0, w.2, w.0 - COVER.0 + 3.93, 4.5)
            };
            let (y0, y1) = if w == BOARD_WALLS[0] || w == BOARD_WALLS[1] || w == BOT_WALLS[0] || w == BOT_WALLS[1] {
                (w.1, w.3)
            } else if w == BOARD_WALLS[2] {
                face(w.1, w.3, 36.4, 3.375)
            } else {
                face(w.1, w.3, w.1 - COVER.1 + 2.709, 3.375)
            };
            (x0, y0, x1, y1)
        })
        .collect()
}

/// The length of a board wall's f32 normal (Pack.exact32). b2PolygonShape::Set normalizes an edge as edge x (1 / length):
/// for the edges of the board walls (119.25 along TopWall, 124.2 along LeftWall and RightWall) that is one ulp under 1,
/// for every other straight face (tiles, covers, the bottom) exactly 1. A bounce off one lengthens the aim's other
/// component by 2e-7 (m0346: every TopWall bounce).
const BOARD_NORMAL: f64 = 0.999_999_94_f32 as f64;

/// The normal of the wall face hit at coordinate face (scene_walls32), as Box2D has it in f32.
fn wall_normal32(nx: f64, ny: f64, face: f64) -> (f64, f64) {
    let f = face as f32;
    let board = if nx != 0.0 {
        f == -4.87f32 + 4.5f32 || f == 48.8f32 - 4.5f32
    } else {
        f == 36.4f32 - 3.375f32
    };
    if board { (nx * BOARD_NORMAL, ny * BOARD_NORMAL) } else { (nx, ny) }
}

/// The nearest wall box along the ray within dist: (t, nx, ny). A box that contains the origin is ignored
/// (Physics2DSettings.m_QueriesStartInColliders = false).
#[inline(never)]
fn wall_hit(wl: &[f64], x: f64, y: f64, dx: f64, dy: f64, dist: f64) -> Option<(f64, f64, f64, f64)> {
    let mut best: Option<(f64, f64, f64, f64)> = None;
    for b in wl.as_chunks::<4>().0 {
        let (x0, y0, x1, y1) = (b[0], b[1], b[2], b[3]);
        if x >= x0 && x <= x1 && y >= y0 && y <= y1 {
            continue;
        }
        let (ta, tb, na) = if dx > 0.0 {
            ((x0 - x) / dx, (x1 - x) / dx, -1.0)
        } else if dx < 0.0 {
            ((x1 - x) / dx, (x0 - x) / dx, 1.0)
        } else if x < x0 || x > x1 {
            continue;
        } else {
            (f64::NEG_INFINITY, f64::INFINITY, 0.0)
        };
        let (ua, ub, nb) = if dy > 0.0 {
            ((y0 - y) / dy, (y1 - y) / dy, -1.0)
        } else if dy < 0.0 {
            ((y1 - y) / dy, (y0 - y) / dy, 1.0)
        } else if y < y0 || y > y1 {
            continue;
        } else {
            (f64::NEG_INFINITY, f64::INFINITY, 0.0)
        };
        // the face's coordinate too (x0 / x1 / y0 / y1), for the f32 ray cast (Pack.exact32)
        let (te, nx, ny, face) = if ta > ua {
            (ta, na, 0.0, if dx > 0.0 { x0 } else { x1 })
        } else {
            (ua, 0.0, nb, if dy > 0.0 { y0 } else { y1 })
        };
        // a bottom side wall's top is the floor's face: the floor test (the plane BOTTOM_Y) takes a ray that enters there
        if ny > 0.0 && face == BOTTOM_Y {
            continue;
        }
        let tl = if tb < ub { tb } else { ub };
        if te <= tl && te >= 0.0 && te <= dist && best.is_none_or(|h| te < h.0) {
            best = Some((te, nx, ny, face));
        }
    }
    best
}

pub const FRAME_SALT: u64 = 0xD1B54A32D192ED03;
/// harvest_sim.jitter_launches' spread when no aim mode is given (the harvest-sim parity fixture only): no score uses it;
/// scoring draws its launches from the aim mode's spread (AimMode::spec, aim_launches).
pub const JITTER_X: f64 = 0.15;
pub const JITTER_DEG: f64 = 1.0;
/// Scripted aim's launch spread, from the memory traces of 3 Dec (director's decision): a launch the helper writes into
/// the save lands with x exactly the save's LastHarvestX (to 1e-5 tile) and its angle 0.0002-0.046 degrees off the
/// plan on four live harvests (memory trace and recorded launch). So x is exact and the angle uniform within
/// +-0.05 degrees, a margin over the worst measured 0.046 (was +-0.3 degrees, +-0.03 tile, from the first scripted
/// harvest of 2 Dec). The spread left is the chaos inside the harvest, which the frame model and the run seeds cover.
pub const SCRIPTED_AIM_DEG: f64 = 0.05;
/// ... and its x spread in tiles (exact).
pub const SCRIPTED_AIM_X_TILES: f64 = 0.0;
/// Human aim's launch spread: +-6 degrees, +-0.5 tile (unchanged).
pub const HUMAN_AIM_DEG: f64 = 6.0;
pub const HUMAN_AIM_X_TILES: f64 = 0.5;

pub fn res_of_type(t: &str) -> Option<&'static str> {
    match t {
        "kWheatField" => Some("kWheat"),
        "kForest" => Some("kWood"),
        "kBoulder" => Some("kStone"),
        "kCrystalMonolith" => Some("kGem"),
        _ => None,
    }
}
fn faster(r: i32) -> &'static str {
    ["", "kFasterWheat", "kFasterWood", "kFasterStone", "kFasterCrystal"][r as usize]
}
/// A worker's take per hit on a tile of resource `r` (1 wheat .. 4 crystal): its Faster upgrade's bonus, else 1 (the
/// harvest's w_fast; the Gatherer's Hut's offline replay, towntick).
pub fn hit_take(upg: &IndexMap<String, f64>, r: i32) -> i32 {
    if !(1..=4).contains(&r) {
        return 1;
    }
    let f = faster(r);
    let fb = hu_bonus(f, upg.get(f).copied().unwrap_or(0.0));
    if fb != 0.0 && !fb.is_nan() { i32_of(fb) } else { 1 }
}
fn master(r: i32) -> Option<&'static str> {
    [None, Some("kWheatTime"), Some("kWoodTime"), Some("kStoneTime"), None][r as usize]
}
pub fn rcode(r: &str) -> i32 {
    match r {
        "kWheat" => 1,
        "kWood" => 2,
        "kStone" => 3,
        "kGem" => 4,
        _ => 0,
    }
}
pub fn rname(c: i32) -> &'static str {
    ["", "kWheat", "kWood", "kStone", "kGem"][c as usize]
}

// ---------------------------------------------------------------- Python's random.Random (MT19937)

/// CPython's random.Random(int seed).
#[derive(Clone)]
pub struct PyRandom {
    mt: [u32; 624],
    mti: usize,
}

impl PyRandom {
    pub fn new(seed: u64) -> Self {
        let mut n = seed;
        let mut key: Vec<u32> = Vec::new();
        while n > 0 {
            key.push((n & 0xffff_ffff) as u32);
            n >>= 32;
        }
        if key.is_empty() {
            key.push(0);
        }
        let mut r = PyRandom { mt: [0; 624], mti: 625 };
        r.init_by_array(&key);
        r
    }
    pub fn from_i64(seed: i64) -> Self {
        Self::new(seed.unsigned_abs())
    }
    fn init_genrand(&mut self, s: u32) {
        let mt = &mut self.mt;
        mt[0] = s;
        for i in 1..624 {
            let p = mt[i - 1] ^ (mt[i - 1] >> 30);
            mt[i] = 1812433253u32.wrapping_mul(p).wrapping_add(i as u32);
        }
        self.mti = 624;
    }
    fn init_by_array(&mut self, key: &[u32]) {
        self.init_genrand(19650218);
        let mt = &mut self.mt;
        let (mut i, mut j) = (1usize, 0usize);
        let mut k = 624.max(key.len());
        while k > 0 {
            let p = mt[i - 1] ^ (mt[i - 1] >> 30);
            mt[i] = (mt[i] ^ p.wrapping_mul(1664525)).wrapping_add(key[j]).wrapping_add(j as u32);
            i += 1;
            j += 1;
            if i >= 624 {
                mt[0] = mt[623];
                i = 1;
            }
            if j >= key.len() {
                j = 0;
            }
            k -= 1;
        }
        let mut k = 623;
        while k > 0 {
            let p = mt[i - 1] ^ (mt[i - 1] >> 30);
            mt[i] = (mt[i] ^ p.wrapping_mul(1566083941)).wrapping_sub(i as u32);
            i += 1;
            if i >= 624 {
                mt[0] = mt[623];
                i = 1;
            }
            k -= 1;
        }
        mt[0] = 0x80000000;
    }
    pub fn genrand(&mut self) -> u32 {
        if self.mti >= 624 {
            let mt = &mut self.mt;
            let mag = |y: u32| if y & 1 == 1 { 0x9908b0dfu32 } else { 0 };
            let mut kk = 0;
            while kk < 624 - 397 {
                let y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
                mt[kk] = mt[kk + 397] ^ (y >> 1) ^ mag(y);
                kk += 1;
            }
            while kk < 623 {
                let y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
                mt[kk] = mt[kk + 397 - 624] ^ (y >> 1) ^ mag(y);
                kk += 1;
            }
            let y = (mt[623] & 0x80000000) | (mt[0] & 0x7fffffff);
            mt[623] = mt[396] ^ (y >> 1) ^ mag(y);
            self.mti = 0;
        }
        let mut y = self.mt[self.mti];
        self.mti += 1;
        y ^= y >> 11;
        y ^= (y << 7) & 0x9d2c5680;
        y ^= (y << 15) & 0xefc60000;
        y ^= y >> 18;
        y
    }
    pub fn random(&mut self) -> f64 {
        let a = (self.genrand() >> 5) as f64;
        let b = (self.genrand() >> 6) as f64;
        (a * 67108864.0 + b) * (1.0 / 9007199254740992.0)
    }
    pub fn uniform(&mut self, a: f64, b: f64) -> f64 {
        a + (b - a) * self.random()
    }
    pub fn getrandbits(&mut self, k: u32) -> u32 {
        self.genrand() >> (32 - k)
    }
    pub fn randbelow(&mut self, n: u32) -> u32 {
        let k = 32 - n.leading_zeros();
        let mut r = self.getrandbits(k);
        while r >= n {
            r = self.getrandbits(k);
        }
        r
    }
    pub fn shuffle<T>(&mut self, x: &mut [T]) {
        let mut i = x.len();
        while i > 1 {
            i -= 1;
            let j = self.randbelow((i + 1) as u32) as usize;
            x.swap(i, j);
        }
    }
}

// ---------------------------------------------------------------- the field

fn hat(v: &Option<NumOrList>, i: i64) -> Option<f64> {
    match v {
        Some(NumOrList::List(l)) if !l.is_empty() => Some(l[(i.max(0) as usize).min(l.len() - 1)]),
        Some(NumOrList::List(_)) => None,
        Some(NumOrList::Num(x)) => Some(*x),
        None => None,
    }
}
fn or_zero(v: Option<f64>) -> f64 {
    v.filter(|x| *x != 0.0 && !x.is_nan()).unwrap_or(0.0)
}

/// HarvestUpgradeInfo.GetBonusAmt(lvl).
pub fn hu_bonus(name: &str, lvl: f64) -> f64 {
    if lvl == 0.0 || lvl.is_nan() {
        return 0.0;
    }
    match name {
        "kFasterWheat" | "kFasterWood" | "kFasterStone" | "kFasterCrystal" => lvl + 1.0,
        "kExtraHarvestLength" => 2.0 * lvl,
        "kHarvestSpeed" | "kFarmSpeed" | "kLumberyardSpeed" | "kStoneMineSpeed" => 20.0 * lvl,
        "kWheatTime" | "kWoodTime" | "kStoneTime" | "kMoreBuildPts" | "kExtraGoldMined" | "kExtraCrystalMined" => lvl,
        _ => 0.0,
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Sq,
    Circ,
    Wheat,
}

#[derive(Clone, Debug)]
pub enum Effect {
    Mine { bonus: f64, who: String, limit: f64, gdig: f64 },
    Haunt { bonus: f64, limit: f64 },
    Monk { bonus: f64, limit: f64 },
    Fort { bonus: f64, targets: Vec<usize> },
}

/// IncreaseHarvestClock's own draws, when it adds (a known generator only).
#[inline]
fn clock_draws(u: &mut Option<UnityRand>) {
    if let Some(u) = u.as_mut() {
        for _ in 0..CLOCK_ADD_DRAWS {
            u.next();
        }
    }
}

/// The harvest clock's add (BaseMgr.IncreaseHarvestClock: RemainingHarvestSecs += secs, f32 in the game; Pack.exact32).
#[inline]
fn clock_add(clock: f64, secs: f64, exact32: bool) -> f64 {
    if exact32 {
        ((clock as f32) + (secs as f32)) as f64
    } else {
        clock + secs
    }
}

/// Unity's tick rate for Time.captureDeltaTime (TimeManager +0x178, helper/fixeddt.py RATE).
pub const CAPTURE_RATE: f64 = 141_120_000.0;

/// The frame length a fixed frame at `hz` frames a second runs at, exactly as the game reads it: the count
/// round(141120000 / hz) and back as a float (helper/fixeddt.py dt_of_count(count_for_rate(hz))). 240 Hz: (float)(1/240);
/// 165 Hz: count 855273. The website passes it as frameDt for the refresh rate it measured (requestAnimationFrame),
/// the helper for the rate the game holds. None for a rate that is not a number of frames a second (or under 1).
pub fn fixed_frame_dt(hz: f64) -> Option<f64> {
    if !hz.is_finite() || hz < 1.0 {
        return None;
    }
    let count = (CAPTURE_RATE / hz).round_ties_even(); // as Python's round (helper/fixeddt.py count_for_rate)
    (count >= 1.0).then(|| ((count * (1.0 / CAPTURE_RATE)) as f32) as f64)
}

/// The fast harvest (the website's "Fast harvest" setting, off by default; helper/fixeddt.py FAST_HZ): every frame
/// 1/25 s of game time (count 5644800, exact). TimeMgr.MyUpdate runs it as two fixed updates of exactly 0.02 s (f32
/// 0.04 / f32 1/60 = 2.4: n = 2, debt/2 is exact, so no debt is left for the next frame); the launch gap
/// (`_physicsTime - lastShoot >= 0.3f`) falls between frame 7 (0.28 s) and 8 (0.32 s), 0.02 s from either side, so the
/// f32 drift of `_physicsTime` in a long session cannot move a launch (at 1/240 s the margin is 1.5e-8 s). The game
/// renders as fast as it can (~190-240 fps on the game PC), so the harvest runs 7.5-9.6x faster than real time, exactly.
/// A frame time of 3/60 s or more would split into three passes whose debt can leave a residue: not used.
pub const FAST_FRAME_HZ: f64 = 25.0;

/// The fast harvest's frame time as the game reads it (fixed_frame_dt(FAST_FRAME_HZ)).
pub fn fast_frame_dt() -> f64 {
    fixed_frame_dt(FAST_FRAME_HZ).unwrap()
}

#[derive(Clone, Default)]
pub struct FieldOpts {
    pub staff: Option<std::collections::BTreeMap<i64, String>>,
    pub fps: Option<f64>,
    /// Every frame exactly this long (seconds), in place of 1 / fps: a harvest under a fixed frame time (Unity's
    /// Time.captureDeltaTime, helper/fixeddt.py), where each frame is the game's one f32 dt. Jitter and missed vsyncs
    /// still apply when asked; a fixed-dt forecast asks for neither.
    pub frame_dt: Option<f64>,
    /// The game's TimeMgr._physicsTime (game seconds since it started, f32) at the first launch, read from its memory:
    /// with it a worker launches when the f32 sum of the passes since then minus the last launch's reaches 0.3f, as
    /// <_LaunchWorkers>d__52 does, so the launch gaps are the game's at any frame rate (at 1/240 s 72 frames make
    /// 0.30000001 s, and the game takes 72 or 73 by the sum's rounding: 73 in his traces of 4 Dec). None: counted from 0
    /// in f64 (LAUNCH_GAP), exact only at rates whose gap sits mid-frame (helper/fixeddt.py exact_rate).
    pub physics_t0: Option<f64>,
    pub frame_jitter: Option<f64>,
    /// The share of frames that last 2x and 3x the frame time (missed vsyncs).
    pub frame_double: Option<f64>,
    pub frame_triple: Option<f64>,
    pub player_y: Option<f64>,
    pub open_bottom: bool,
    /// The walls as WALL cells on the grid edges (the model until 3 Dec 2026) instead of the scene's boxes.
    pub grid_walls: bool,
    /// Move the balls in f32 as the game does (BaseMgr.MoveBalls + Box2D's f32 ray casts): the hit, the reflection, the
    /// 0.001 skin, the distance and the speed rounded as the game rounds them. Off: f64 (the search's model).
    pub exact_f32: bool,
    /// Count each building's hits inside wedges (RunResult.wedge, Ensemble.wedge; wedge.rs): the --wedge prototype.
    pub wedge: bool,
    /// Deterministic scoring (ScoreCtx.deterministic): gold by its expected value, each tile's stock at its median.
    pub expected: bool,
    /// With expected: the stock of this draw (ScoreCtx.draw) instead of the median (0).
    pub draw: u32,
    /// The harvest clock times this (ScoreCtx.clock_scale: a search on a shorter clock). None: 1.
    pub clock_scale: Option<f64>,
    /// Build points given after this share of the harvest clock are not counted in RunResult.bp (ScoreCtx.bp_until: early
    /// build points; the flight is unchanged). None or >= 1: every point counts.
    pub bp_until: Option<f64>,
    /// A Gatherer's Hut's worker flies in this field's runs when the hut's timer comes round (Field.huts): the
    /// forecast's and the trace's runs (bxp forecast, bxp trace). Off everywhere else: the search values a hut by its
    /// proxy (gatherer.rs: its income an hour, its tiles drained before the main run), so its worker flying in the
    /// scored run too would count a fire twice.
    pub fly_huts: bool,
}

/// harvest_sim.circle_overlay_cells: cells outside b's footprint its circle collider reaches into (the Guild Hall's and
/// the Ball House's empty corner cells; another building may stand there, and both colliders count).
pub fn circle_overlay_cells(gd: &GameData, b: &Bld, circ: (f64, f64, f64)) -> Vec<(i64, i64)> {
    let (cx, cy, r) = circ;
    let own: Vec<(i64, i64)> = cells_of(gd, b);
    let mut out = Vec::new();
    let xa = ((cx - r) / TILE + 0.5).floor() as i64;
    let xb = ((cx + r) / TILE + 0.5).floor() as i64;
    let ya = ((cy - r) / TILE + 0.5).floor() as i64;
    let yb = ((cy + r) / TILE + 0.5).floor() as i64;
    for x in xa..=xb {
        for y in ya..=yb {
            if own.contains(&(x, y)) {
                continue;
            }
            let qx = cx.max((x as f64 - 0.5) * TILE).min((x as f64 + 0.5) * TILE);
            let qy = cy.max((y as f64 - 0.5) * TILE).min((y as f64 + 0.5) * TILE);
            if (qx - cx) * (qx - cx) + (qy - cy) * (qy - cy) < r * r - 1e-6 {
                out.push((x, y));
            }
        }
    }
    out
}

/// harvest_sim.partial_circle: a circle building whose footprint does not fill its tile_size box.
pub fn partial_circle(gd: &GameData, ty: &str) -> bool {
    let rec = gd.def(ty);
    let ts = rec.tile_size.unwrap_or([1, 1]);
    rec.collider == Some(2) && (gd.footprint(ty, 0).cells.len() as i64) < ts[0] * ts[1]
}

/// A staffed Gatherer's Hut's worker (BaseMgr.LaunchIdleLauncher 0x180487B10: CreateWorker(worker, inst.LauncherAimDir),
/// the harvest's own, then the ball put at the hut's position and added at the end of ActiveBalls): when the hut's
/// timer reaches its target during a harvest (towntick TickEv::Fire; BuildingInst.AddTaskSecs 0x1804AE530 never reads
/// the harvest state) the worker leaves the hut's centre along `aim` and bounces like a harvest worker until the
/// harvest ends. In kBounceWorkers neither end of a hut run applies: BallObj.IsWorkerAtHarvestLength (0x1806BDC70) is
/// false, and MoveBalls / WorkerHitBuilding skip the bounce-on-its-own-hut rule (`BaseMgr.CurState != 5`), so its own
/// hut is a building like any other. Its takes go through the same WorkerHarvestResource -> CompleteResourceNum into
/// ResourcesGathered, its Master upgrades add to the harvest clock (IncreaseHarvestClock, counted per character and
/// resource), its hits count in NumBouncesThisHarvest. Not modelled: past the bounds it flies back to its hut
/// (kReturning, no bounces or takes) instead of being removed at once, and stays in ActiveBalls for that flight.
/// The per-resource arrays are indexed by resource code (1 wheat, 2 wood, 3 stone, 4 gem), as Pack.w_fast's rows.
#[derive(Clone, Debug)]
pub struct HutShot {
    /// the hut's layout index (its circle's centre, Pack.cx / cy, is the launch point)
    pub i: usize,
    pub ch: String,
    /// LauncherAimDir as the save holds it (f32 values)
    pub aim: [f64; 2],
    pub mult: f64,
    pub pick: f64,
    pub fast: [i32; 5],
    pub mast: [i32; 5],
    pub build: i32,
    pub pierce: [i32; 5],
    pub pierceb: i32,
    /// its run's length in seconds outside a harvest (GetHarvestLength: 10 / 15 / 20 by level): a run that began before
    /// the launch (TickPack.pre_ticks) ends there unless the launch comes first
    pub len: f64,
}

/// One hut worker's part of a harvest (RunResult.huts).
#[derive(Clone, Debug)]
pub struct HutRun {
    /// the hut's layout index
    pub i: usize,
    /// seconds from the harvest's first frame to its launch (negative: it went out before the harvest's launch)
    pub t: f64,
    pub bounces: i32,
    /// units it took per resource code
    pub took: [i32; 5],
    /// as RunResult.ends: negative when it left before the harvest ended (its own hut, the bounds)
    pub end: f64,
}

/// Static geometry and per-building rules of one stage of a layout (harvest_sim.Field).
#[derive(Debug)]
pub struct Field {
    pub n: usize,
    pub stage: Vec<bool>,
    pub fps: f64,
    /// FieldOpts.frame_dt: the frame time when fixed (None: 1 / fps)
    pub frame_dt: Option<f64>,
    /// FieldOpts.physics_t0
    pub physics_t0: Option<f64>,
    pub frame_jitter: f64,
    pub frame_double: f64,
    pub frame_triple: f64,
    pub exact_f32: bool,
    /// FieldOpts.wedge
    pub wedge: bool,
    /// FieldOpts.clock_scale (1: the game's clock)
    pub clock_scale: f64,
    /// FieldOpts.bp_until (1: every build point counts)
    pub bp_until: f64,
    pub minx: i64,
    pub maxx: i64,
    pub miny: i64,
    pub maxy: i64,
    pub player_y: f64,
    pub oob_top: f64,
    pub oob_left: f64,
    pub oob_right: f64,
    pub bottom_top: f64,
    /// The scene's wall boxes (scene_walls); empty with FieldOpts.grid_walls (then the WALL cells are the walls).
    pub walls: Vec<(f64, f64, f64, f64)>,
    /// tile key -> shape (layout index or WALL; the bottom wall is the plane y = bottom_top).
    pub cells: FxIndexMap<i64, i32>,
    /// tile key -> the box building credited with a hit on that cell's faces that lie on the box's outline: a cell of
    /// another (non-circle) building inside a box's footprint (box_extra_cells), which keeps the cell for the ball's
    /// path (Pack.cred).
    pub cred: FxIndexMap<i64, i32>,
    /// tile key -> a circle building whose circle reaches into the cell from outside its footprint.
    pub ov: FxIndexMap<i64, usize>,
    /// FieldOpts.exact_f32 only: the f32 Box2D edge of each outline face of a rotated building, by (cell x, cell y,
    /// face 0 -x / 1 +x / 2 -y / 3 +y): [start vertex x, y, normal x, y] (rot_edges).
    pub redge: FxHashMap<(i64, i64, u8), [f32; 4]>,
    /// Per building: the convex pieces of a polygon collider Unity splits into several Box2D shapes (building_pieces).
    pub poly: Vec<Option<std::sync::Arc<Vec<PolyPiece>>>>,
    pub kind: Vec<Option<Kind>>,
    pub circ: Vec<Option<(f64, f64, f64)>>,
    pub boxes: Vec<Option<(f64, f64, f64, f64)>>,
    pub res: Vec<Option<String>>,
    pub cap: Vec<f64>,
    pub name: Vec<String>,
    pub wheat: Vec<usize>,
    pub wheat_cells: FxIndexMap<i64, Vec<usize>>,
    pub effect: Vec<Option<Effect>>,
    /// The effect once the scaffold / upgrade in progress completes during a harvest (harvest_sim.Field.effect1).
    pub effect1: Vec<Option<Effect>>,
    /// Change of the town's worker speed multiplier when it completes (a Road Keeper).
    pub rk1: Vec<f64>,
    pub bp_need: Vec<f64>,
    pub bp_state: Vec<i32>,
    /// FieldOpts.expected
    pub expected: bool,
    pub draw: u32,
    /// The staffed, built Gatherer's Huts with a direction, in layout order (HutShot; Pack.huts).
    pub huts: Vec<HutShot>,
}

impl Field {
    pub fn new(gd: &GameData, layout: &[Bld], tiles: &Tiles, town: &Town, stage: Option<Vec<bool>>, opts: &FieldOpts) -> Field {
        let fps = opts.fps.unwrap_or(DEFAULT_FPS);
        let frame_jitter = opts.frame_jitter.unwrap_or(DEFAULT_FRAME_JITTER);
        let frame_double = opts.frame_double.filter(|q| (0.0..1.0).contains(q)).unwrap_or(DEFAULT_FRAME_DOUBLE);
        let frame_triple = opts.frame_triple.filter(|q| (0.0..1.0).contains(q)).unwrap_or(DEFAULT_FRAME_TRIPLE);
        let n = layout.len();
        let stage = stage.unwrap_or_else(|| layout.iter().map(|b| !b.planned).collect());
        let (mut minx, mut maxx, mut miny, mut maxy) = (i64::MAX, i64::MIN, i64::MAX, i64::MIN);
        for &k in tiles {
            minx = minx.min(tx(k));
            maxx = maxx.max(tx(k));
            miny = miny.min(ty(k));
            maxy = maxy.max(ty(k));
        }
        let player_y = opts.player_y.unwrap_or((miny - 1) as f64 * TILE + 0.28125);
        let mut cells: FxIndexMap<i64, i32> = FxIndexMap::default();
        for x in minx - 1..maxx + 2 {
            for y in miny - 1..maxy + 2 {
                if !tiles.contains(&tkey(x, y)) {
                    cells.insert(tkey(x, y), WALL);
                }
            }
        }
        // the bottom wall is the BottomCollider's face y = -0.5, tested as a plane (harvest_sim.Field)
        let bottom_top = if opts.open_bottom { -1e300 } else { BOTTOM_Y };
        for x in minx - 1..maxx + 2 {
            if tiles.contains(&tkey(x, miny)) {
                cells.shift_remove(&tkey(x, miny - 1));
            }
        }
        let mut f = Field {
            n,
            stage,
            fps,
            frame_dt: opts.frame_dt.filter(|d| d.is_finite() && *d > 0.0),
            physics_t0: opts.physics_t0.filter(|t| t.is_finite() && *t >= 0.0),
            frame_jitter,
            frame_double,
            frame_triple,
            exact_f32: opts.exact_f32,
            wedge: opts.wedge,
            clock_scale: opts.clock_scale.filter(|k| k.is_finite() && *k > 0.0).unwrap_or(1.0),
            bp_until: opts.bp_until.filter(|k| k.is_finite() && *k >= 0.0).unwrap_or(1.0).min(1.0),
            expected: opts.expected,
            draw: opts.draw,
            minx,
            maxx,
            miny,
            maxy,
            player_y,
            // BaseGridMgr.RefreshBoardValues: GetMaxRow / GetMaxCol are one past the last row / column (audit #21)
            oob_top: (maxy + 1) as f64 * TILE + 1.0,
            oob_left: (minx - 1) as f64 * TILE - 1.0,
            oob_right: (maxx + 1) as f64 * TILE + 1.0,
            bottom_top,
            walls: if opts.grid_walls {
                Vec::new()
            } else if opts.exact_f32 {
                scene_walls32(tiles)
            } else {
                scene_walls(tiles)
            },
            cells,
            ov: FxIndexMap::default(),
            redge: FxHashMap::default(),
            poly: vec![None; n],
            kind: vec![None; n],
            circ: vec![None; n],
            boxes: vec![None; n],
            res: vec![None; n],
            cap: vec![0.0; n],
            name: layout.iter().map(|b| format!("{}#{}", b.ty, b.id)).collect(),
            wheat: Vec::new(),
            wheat_cells: FxIndexMap::default(),
            cred: FxIndexMap::default(),
            effect: vec![None; n],
            effect1: vec![None; n],
            rk1: vec![0.0; n],
            bp_need: vec![0.0; n],
            bp_state: vec![0; n],
            huts: Vec::new(),
        };
        let workers: FxHashMap<i64, &Value> = town.buildings.iter().map(|sb| (sb.id, &sb.worker_char)).collect();
        let empty = std::collections::BTreeMap::new();
        let staff = opts.staff.as_ref().unwrap_or(&empty);
        let mut house_on: FxHashMap<String, i64> = FxHashMap::default();
        let eopts = opts_with(&EconOptsPartial { lookahead_levels: Some(0.0), ..Default::default() });
        let levels = char_levels(town);
        let by_id: FxHashMap<i64, &crate::town::TownBuilding> = town.buildings.iter().map(|sb| (sb.id, sb)).collect();
        // The bounce effect of b as a built building at level lvl (None when it has none).
        let mut effect_at = |b: &Bld, lvl: i64| -> Option<Effect> {
            let rec = gd.def(&b.ty);
            if b.ty == "kGoldMine" {
                let wc = workers.get(&b.id).copied();
                let who: Option<String> = match wc {
                    Some(v) if truthy(v) => Some(crate::town::js_str(v)),
                    _ => staff.get(&b.id).cloned().filter(|s| !s.is_empty()),
                };
                let who = who?;
                let ch = town.chars.iter().find(|c| c.ty == who);
                let gdig = hu_bonus("kExtraGoldMined", ch.map(|c| c.upg("kExtraGoldMined")).unwrap_or(0.0));
                let limit = hat(&rec.bounce_limit, lvl).filter(|x| *x != 0.0 && !x.is_nan()).unwrap_or(100.0);
                return Some(Effect::Mine { bonus: hat(&rec.bonus_amt, lvl).unwrap_or(f64::NAN), who, limit, gdig });
            }
            if rec.houses_char.as_deref().map(|s| !s.is_empty()).unwrap_or(false) {
                let tier = *house_on.entry(b.ty.clone()).or_insert_with(|| {
                    let (w_, tier, _) = house_ability(gd, &b.ty, &levels, &eopts);
                    if w_ >= 1.0 {
                        tier
                    } else {
                        0
                    }
                });
                if tier == 0 {
                    return None;
                }
                // BuildingInst.GetStatBonusAmt / GetBabyWorkerBounceLimit pass the house's own UpgradeLvl; the
                // resident's tier only switches the ability on (HasHousingUpgrade; audit #8)
                let bonus = hat(&rec.bonus_amt, lvl).unwrap_or(f64::NAN);
                let limit = hat(&rec.bounce_limit, lvl).unwrap_or(f64::NAN);
                return match b.ty.as_str() {
                    "kHauntedHouse" => Some(Effect::Haunt { bonus, limit }),
                    "kMonastery" => Some(Effect::Monk { bonus: bonus / 100.0, limit }),
                    "kBrickHouse" => Some(Effect::Fort { bonus, targets: vec![] }),
                    _ => None,
                };
            }
            None
        };
        let mut box_cover = Vec::new();
        for (i, b) in layout.iter().enumerate() {
            if !f.stage[i] {
                continue;
            }
            let rec = gd.def(&b.ty);
            let res: Option<String> = res_of_type(&b.ty).map(String::from).or_else(|| {
                if rec.flags.iter().any(|x| x == "IsResource") {
                    rec.resource.clone()
                } else {
                    None
                }
            });
            let res = res.filter(|s| !s.is_empty());
            if let Some(r) = &res {
                f.res[i] = Some(r.clone());
                f.cap[i] = or_zero(hat(&rec.capacity, b.lvl));
            }
            let (cx, cy) = centre(gd, b);
            let fp = gd.footprint(&b.ty, b.rot);
            let (w, h) = (fp.w as f64, fp.h as f64);
            if res.as_deref() == Some("kWheat") {
                f.kind[i] = Some(Kind::Wheat);
                let hx = (w * WHEAT_BOX) / 2.0;
                let hy = (h * WHEAT_BOX) / 2.0;
                f.boxes[i] = Some((cx - hx, cy - hy, cx + hx, cy + hy));
                f.wheat.push(i);
                continue;
            }
            if rec.collider == Some(2) {
                f.kind[i] = Some(Kind::Circ);
                let c = (cx, cy, circle_radius(gd, b, opts.exact_f32));
                f.circ[i] = Some(c);
                for (x, y) in circle_overlay_cells(gd, b, c) {
                    f.ov.entry(tkey(x, y)).or_insert(i);
                }
            } else {
                f.kind[i] = Some(Kind::Sq);
                if opts.exact_f32 && b.rot.rem_euclid(4) != 0 {
                    f.redge.extend(building_edges(gd, b));
                }
                f.poly[i] = building_pieces(gd, b).map(std::sync::Arc::new);
            }
            for (x, y) in cells_of(gd, b) {
                f.cells.insert(tkey(x, y), i as i32);
            }
            // a box collider fills its whole footprint, also the cells its placeholder InnerGrid leaves out: set after
            // every building, as the box shadows whatever sits in such a cell (a ball meets the box first)
            for (x, y) in box_extra_cells(gd, b) {
                box_cover.push((tkey(x, y), i as i32));
            }
            let st = b.state.as_str();
            if st == "kScaffold" || st == "kUpgrading" {
                f.bp_need[i] = bp_left(gd, b, by_id.get(&b.id).copied());
                f.bp_state[i] = if st == "kScaffold" { 1 } else { 2 };
                // BuildingInst.AddUpgradePts: on completion the state becomes kNormal (an upgrade also gains a level) and
                // CalculateBonuses runs at once (a Road Keeper speeds up the workers launched after it)
                let lvl1 = b.lvl + if st == "kUpgrading" { 1 } else { 0 };
                f.effect1[i] = effect_at(b, lvl1);
                if b.ty == ROAD_KEEPER {
                    let b0 = if st == "kScaffold" { 0.0 } else { hat(&rec.bonus_amt, b.lvl).unwrap_or(f64::NAN) };
                    f.rk1[i] = (hat(&rec.bonus_amt, lvl1).unwrap_or(f64::NAN) - b0) / 100.0;
                }
            }
            if st == "kScaffold" {
                continue;
            }
            f.effect[i] = effect_at(b, b.lvl);
        }
        // the Gatherer's Huts that can send a worker out during the harvest (FieldOpts.fly_huts): built, staffed (the
        // save's worker, else the staff given, as a Gold Mine's), with a direction (the save's LauncherAimDir, where the
        // helper writes a plan's hut_aim before the harvest)
        for (i, b) in layout.iter().enumerate() {
            if !opts.fly_huts || !f.stage[i] || b.ty != crate::gatherer::HUT || b.state == "kScaffold" || f.kind[i] != Some(Kind::Circ) {
                continue;
            }
            let who: Option<String> = match workers.get(&b.id).copied() {
                Some(v) if truthy(v) => Some(crate::town::js_str(v)),
                _ => staff.get(&b.id).cloned().filter(|s| !s.is_empty()),
            };
            let Some(who) = who else { continue };
            let aim = by_id.get(&b.id).and_then(|sb| sb.launcher_aim).filter(|v| v[0].abs() > 1e-9 || v[1].abs() > 1e-9);
            let Some(aim) = aim else { continue };
            let w = crate::gatherer::worker_of(town, &who);
            let g = |k: &str| w.upg.get(k).copied().unwrap_or(0.0);
            let (mut fast, mut mast) = ([0i32; 5], [0i32; 5]);
            for c in 1..=4usize {
                let fname = faster(c as i32);
                let fb = hu_bonus(fname, g(fname));
                fast[c] = if fb != 0.0 && !fb.is_nan() { i32_of(fb) } else { 1 };
                mast[c] = master(c as i32).map(|m| i32_of(g(m))).unwrap_or(0);
            }
            let mut pierce = [0i32; 5];
            pierce[2] = (g("kPierceWood") != 0.0) as i32;
            pierce[3] = (g("kPierceStone") != 0.0) as i32;
            f.huts.push(HutShot {
                i,
                ch: who,
                aim,
                mult: w.speed_mult,
                pick: w.pickup + if opts.exact_f32 { PICKUP_SKIN } else { 0.0 },
                fast,
                mast,
                build: i32_of(1.0 + g("kMoreBuildPts")),
                pierce,
                pierceb: (g("kPierceBuildings") != 0.0) as i32,
                len: crate::gatherer::hut_timing(gd, b.lvl).1,
            });
        }
        for (k, i) in box_cover {
            // the box shadows an empty cell or a circle inside it (a Boulder: the ball meets the box's face first); a
            // box or polygon building there has the same faces, and keeps its cell (n-20261205-0138: the Savanna Idol
            // #85 in the Exorcist's other corner, workers 0 and 3 bit-exact with it)
            let other = f.cells.get(&k).copied();
            if other.is_none_or(|j| j < 0 || matches!(f.kind[j as usize], Some(Kind::Circ))) {
                f.cells.insert(k, i);
            } else {
                // its path stays the other building's (a ball can start inside both, and Box2D then ignores both:
                // QueriesStartInColliders), but a hit on the box's outline there is the box's (Pack.cred)
                f.cred.insert(k, i);
            }
        }
        for eff in [&mut f.effect, &mut f.effect1] {
            for i in 0..n {
                if let Some(Effect::Fort { bonus, .. }) = eff[i] {
                    let mut tg = Vec::new();
                    for j in 0..n {
                        if j != i && f.bp_state[j] != 0 && in_range(gd, &layout[i], &layout[j]) {
                            tg.push(j);
                        }
                    }
                    eff[i] = Some(Effect::Fort { bonus, targets: tg });
                }
            }
        }
        for wi in 0..f.wheat.len() {
            let i = f.wheat[wi];
            let (x0, y0, x1, y1) = f.boxes[i].unwrap();
            let r = 0.125 + 2.0;
            let xa = ((x0 - r) / TILE + 0.5).floor() as i64;
            let xb = ((x1 + r) / TILE + 0.5).floor() as i64;
            let ya = ((y0 - r) / TILE + 0.5).floor() as i64;
            let yb = ((y1 + r) / TILE + 0.5).floor() as i64;
            for x in xa..=xb {
                for y in ya..=yb {
                    f.wheat_cells.entry(tkey(x, y)).or_default().push(i);
                }
            }
        }
        f
    }
}

// ---------------------------------------------------------------- crew

#[derive(Clone, Debug)]
pub struct Worker {
    pub ch: String,
    pub speed_mult: f64,
    pub pickup: f64,
    pub upg: IndexMap<String, f64>,
    pub clock_bonus: f64,
}

/// harvest_sim.crew_from_save: the workers a harvest sends, in launch order.
pub fn crew_from_save(town: &Town, exclude: &[String], order: Option<&[String]>) -> Vec<Worker> {
    let chars: FxHashMap<&str, &crate::town::TownChar> = town.chars.iter().map(|c| (c.ty.as_str(), c)).collect();
    let bl: FxHashMap<i64, &crate::town::TownBuilding> = town.buildings.iter().map(|b| (b.id, b)).collect();
    let seq: &[String] = match order {
        Some(o) if !o.is_empty() => o,
        _ => &town.char_worker_order,
    };
    let mut out = Vec::new();
    for ct in seq {
        let c = match chars.get(ct.as_str()) {
            Some(c) => c,
            None => continue,
        };
        if !truthy(&c.unlocked) || exclude.contains(ct) {
            continue;
        }
        // BaseMgr.SetUpActiveWorkers / CharMetaInst.CanBeSentToWork: never the Influencer, and only an idle or working
        // character (not kMoon and the like; audit #9)
        if ct == "kInfluencer" || !(c.state_is("kIdle") || c.state_is("kWorking")) {
            continue;
        }
        let wb = if c.state_is("kWorking") { c.worker_building_id.and_then(|id| bl.get(&id)) } else { None };
        if let Some(wb) = wb {
            if EXCLUDED_WORKSTATIONS.contains(&wb.ty.as_str()) {
                continue;
            }
        }
        let up = &c.harvest_upgrades;
        let g = |k: &str| up.get(k).copied().unwrap_or(0.0);
        out.push(Worker {
            ch: ct.clone(),
            speed_mult: 1.0 + hu_bonus("kHarvestSpeed", g("kHarvestSpeed")) / 100.0,
            pickup: PICKUP + 0.5 * g("kWheatRange"),
            upg: up.clone(),
            clock_bonus: hu_bonus("kExtraHarvestLength", g("kExtraHarvestLength")),
        });
    }
    out
}

/// (Watch Tower clock seconds, Road Keeper speed multiplier) of the buildings in the stage that are not scaffolds
/// (harvest_sim.town_bonuses; the Road Keeper's type is kCobbler).
pub fn town_bonuses(gd: &GameData, layout: &[Bld], stage: Option<&[bool]>) -> (f64, f64) {
    let mut clock = 0.0;
    let mut mult = 1.0;
    for (i, b) in layout.iter().enumerate() {
        if let Some(s) = stage {
            if !s[i] {
                continue;
            }
        }
        if b.state == "kScaffold" {
            continue;
        }
        if b.ty == WATCH_TOWER {
            clock += hat(&gd.def(&b.ty).bonus_amt, b.lvl).unwrap_or(f64::NAN);
        } else if b.ty == ROAD_KEEPER {
            mult += hat(&gd.def(&b.ty).bonus_amt, b.lvl).unwrap_or(f64::NAN) / 100.0;
        }
    }
    (clock, mult)
}

// ---------------------------------------------------------------- packed harvest

#[derive(Clone)]
pub struct Pack {
    pub gx0: i64,
    pub gy0: i64,
    pub gw: i64,
    pub gh: i64,
    pub grid: Vec<i32>,
    pub n: usize,
    pub kind: Vec<i32>,
    pub cx: Vec<f64>,
    pub cy: Vec<f64>,
    pub cr: Vec<f64>,
    pub bx0: Vec<f64>,
    pub by0: Vec<f64>,
    pub bx1: Vec<f64>,
    pub by1: Vec<f64>,
    pub res: Vec<i32>,
    pub held: Vec<i32>,
    pub bps: Vec<i32>,
    pub need: Vec<i32>,
    pub eff: Vec<i32>,
    pub ea: Vec<f64>,
    pub el: Vec<i32>,
    pub ex: Vec<i32>,
    pub eff1: Vec<i32>,
    pub ea1: Vec<f64>,
    pub el1: Vec<i32>,
    pub ex1: Vec<i32>,
    pub rk1: Vec<f64>,
    pub f_off: Vec<usize>,
    pub f_tg: Vec<usize>,
    /// per grid cell: a circle reaching into it from outside its footprint, or -1.
    pub ov: Vec<i32>,
    /// per grid cell (empty when no cell has one): the box credited with a hit on this cell's faces on the box's
    /// outline, or -1 (Field.cred; credit_of).
    pub cred: Vec<i32>,
    pub w_off: Vec<usize>,
    pub w_idx: Vec<usize>,
    pub nw: usize,
    pub w_speed: Vec<f64>,
    pub w_mult: Vec<f64>,
    pub town_mult: f64,
    pub w_pick: Vec<f64>,
    pub w_fast: Vec<i32>,
    pub w_mast: Vec<i32>,
    pub w_build: Vec<i32>,
    pub w_pierce: Vec<i32>,
    /// kPierceBuildings (HarvestUpgradeType 7): passes through every non-resource building after the hit (audit #11).
    pub w_pierceb: Vec<i32>,
    /// The scene's wall boxes, flat (x0, y0, x1, y1, ...); empty: the grid's WALL cells are the walls.
    pub wl: Vec<f64>,
    /// Per grid cell: 1 when a wall box reaches into it. A ray tests the boxes only after crossing such a cell (or
    /// leaving the grid): a wall it reaches within its distance lies in a cell it crosses.
    pub wcell: Vec<u8>,
    pub clock0: f64,
    /// Field.bp_until in seconds of this run (bp_until x clock0): a build point given later is not added to RunResult.bp
    /// (the site still takes it: need, completion and its effects are the game's). INFINITY: every point counts.
    pub bp_cut: f64,
    pub dt: f64,
    /// Field.physics_t0 (with a fixed frame time only): the launches by the game's f32 _physicsTime from this value
    pub pt0: Option<f64>,
    pub jit: f64,
    /// The share of frames of 2x and 3x the frame time (Field.frame_double / frame_triple).
    pub fdbl: f64,
    pub ftri: f64,
    /// FieldOpts.exact_f32
    pub exact32: bool,
    /// FieldOpts.wedge
    pub wedge: bool,
    /// FieldOpts.expected: a Gold Mine's paying hit counts its mean, not a roll.
    pub expected: bool,
    pub bottom_top: f64,
    pub player_y: f64,
    pub top: f64,
    pub left: f64,
    pub right: f64,
    pub chars: Vec<String>,
    /// A Gatherer's Hut's run (harvest_sim.mini_pack, gatherer.rs): launched at y `ly` (the hut's centre; a harvest
    /// launches at player_y), the bounce counts start at `b0`, and with `mini` no mastery or Haunted House adds clock
    /// and a bounce on building `own` ends the worker (WorkerHitBuilding -> RemoveWorker). -1: none.
    pub ly: f64,
    pub own: i32,
    pub mini: bool,
    pub b0: Vec<i32>,
    /// Field.redge (exact32 only).
    pub redge: FxHashMap<(i64, i64, u8), [f32; 4]>,
    /// Field.poly: per building, its convex pieces when Unity splits its polygon collider (building_pieces).
    pub poly: Vec<Option<std::sync::Arc<Vec<PolyPiece>>>>,
    /// The town's idle tick during the harvest (towntick.rs): regrowth and harvester takes on the world clock. None: the
    /// stock only changes by the workers (as before 3 Dec; the search and Python's harvest_sim).
    pub tick: Option<std::sync::Arc<TickPack>>,
    /// Field.huts: the Gatherer's Huts whose worker a town tick (or RunScratch.hut_frames) can send out in this harvest.
    pub huts: std::sync::Arc<Vec<HutShot>>,
}

/// What the town tick needs in a harvest: the plan, the timers at the launch (towntick::project from the save), and the
/// world clock's fractional progress at the first frame (None: drawn from the run seed, uniform) and the frame before's dt.
#[derive(Clone, Debug)]
pub struct TickPack {
    pub plan: crate::towntick::IdlePlan,
    pub timer: Vec<i32>,
    pub phase: Option<f64>,
    pub prev_dt: f64,
    /// The pack's stock and `timer` are those of this many town seconds before the launch, and the run plays them first
    /// (towntick::project_to_launch: a Gatherer's Hut's timer runs out in them, so its worker is out, or has just been,
    /// when the harvest launches: BaseMgr's launch does not clear ActiveBalls, and a hut worker out at the launch stays
    /// for the whole harvest). The town ticks and the hut's worker flies by a run's own rules (home after HutShot.len
    /// or on a bounce on its hut) at the pack's frame time; the game's frames before the launch are its own, unrecorded
    /// ones, so this part is the model's best single path, not a replay. 0: the pack starts at the launch.
    pub pre_ticks: i32,
}

/// The tick-phase stream is splitmix64 seeded with (run seed XOR this).
pub const TICK_SALT: u64 = 0x8CB92BA72F3D8DD7;

/// The world clock's phase a run of this seed draws when neither the request nor the pack gives one (run_full).
pub fn seed_tick_phase(seed: u64) -> f64 {
    let mut st = seed ^ TICK_SALT;
    (splitmix(&mut st) >> 11) as f64 * 1.1102230246251565e-16
}

/// The world clock's phase the search's one exact run scores a plan at (its seed 0: ensemble_stock_trap, path_info):
/// the plan carries it (layout.py "tick_phase", from `bxp caps`) and the helper launches when the game's clock is there
/// (the phase-locked launch), so the town's ticks fall in the harvest where the plan's score had them.
pub fn plan_tick_phase() -> f64 {
    seed_tick_phase(0)
}

/// JS Int32Array element conversion (ToInt32) of a float.
#[inline]
fn i32_of(v: f64) -> i32 {
    if !v.is_finite() {
        return 0;
    }
    (v.trunc() as i64) as i32
}

pub type Stock = FxHashMap<usize, f64>;

/// One effect into a pack's effect arrays (harvest_sim.pack put); returns an Iron Fortress's targets, else None.
fn put_effect(e: &Effect, eff: &mut [i32], ea: &mut [f64], el: &mut [i32], ex: &mut [i32], i: usize) -> Option<Vec<usize>> {
    match e {
        Effect::Mine { bonus, limit, gdig, .. } => {
            eff[i] = 1;
            ea[i] = *bonus;
            el[i] = i32_of(*limit);
            ex[i] = i32_of(*gdig);
        }
        Effect::Haunt { bonus, limit } => {
            eff[i] = 2;
            ea[i] = 1.0 + bonus / 100.0;
            el[i] = i32_of(*limit);
        }
        Effect::Monk { bonus, limit } => {
            eff[i] = 3;
            ea[i] = *bonus;
            el[i] = i32_of(*limit);
        }
        Effect::Fort { bonus, targets } => {
            eff[i] = 4;
            ea[i] = *bonus;
            return Some(targets.clone());
        }
    }
    None
}

/// harvest_sim.pack. stock: layout index -> units (default: full).
pub fn pack(field: &Field, crew: &[Worker], stock: Option<&Stock>, clock_extra: f64, speed_mult: f64) -> Pack {
    let gx0 = field.minx - 1;
    let gy0 = field.miny - 1;
    let gw = field.maxx - field.minx + 3;
    let gh = field.maxy - field.miny + 3;
    let mut grid = vec![EMPTY; (gw * gh) as usize];
    for (&k, &s) in &field.cells {
        let gx = tx(k) - gx0;
        let gy = ty(k) - gy0;
        if gx >= 0 && gx < gw && gy >= 0 && gy < gh && !(s == WALL && !field.walls.is_empty()) {
            grid[(gy * gw + gx) as usize] = s;
        }
    }
    let n = field.n;
    let nw = crew.len();
    let mut p = Pack {
        gx0,
        gy0,
        gw,
        gh,
        grid,
        n,
        kind: vec![0; n],
        cx: vec![0.0; n],
        cy: vec![0.0; n],
        cr: vec![0.0; n],
        bx0: vec![0.0; n],
        by0: vec![0.0; n],
        bx1: vec![0.0; n],
        by1: vec![0.0; n],
        res: vec![0; n],
        held: vec![0; n],
        bps: vec![0; n],
        need: vec![0; n],
        eff: vec![0; n],
        ea: vec![0.0; n],
        el: vec![0; n],
        ex: vec![0; n],
        eff1: vec![0; n],
        ea1: vec![0.0; n],
        el1: vec![0; n],
        ex1: vec![0; n],
        rk1: field.rk1.clone(),
        f_off: vec![0; n + 1],
        f_tg: vec![],
        ov: vec![-1; (gw * gh) as usize],
        cred: Vec::new(),
        w_off: vec![0; (gw * gh + 1) as usize],
        w_idx: vec![],
        nw,
        w_speed: vec![0.0; nw],
        w_mult: vec![0.0; nw],
        town_mult: speed_mult,
        w_pick: vec![0.0; nw],
        w_fast: vec![0; nw * 5],
        w_mast: vec![0; nw * 5],
        w_build: vec![0; nw],
        w_pierce: vec![0; nw * 5],
        w_pierceb: vec![0; nw],
        wl: field.walls.iter().flat_map(|b| [b.0, b.1, b.2, b.3]).collect(),
        wcell: (0..gw * gh)
            .map(|q| {
                let (x, y) = ((q % gw + gx0) as f64, (q / gw + gy0) as f64);
                let (x0, x1, y0, y1) = ((x - 0.5) * TILE, (x + 0.5) * TILE, (y - 0.5) * TILE, (y + 0.5) * TILE);
                field.walls.iter().any(|b| b.0 <= x1 && b.2 >= x0 && b.1 <= y1 && b.3 >= y0) as u8
            })
            .collect(),
        clock0: 0.0,
        bp_cut: f64::INFINITY,
        dt: field.frame_dt.unwrap_or(1.0 / field.fps),
        pt0: if field.frame_dt.is_some() { field.physics_t0 } else { None },
        // a fixed frame time (frame_dt) has no jitter and no missed vsyncs, whatever the shares asked
        jit: if field.frame_dt.is_none() && field.frame_jitter != 0.0 && !field.frame_jitter.is_nan() { field.frame_jitter } else { 0.0 },
        fdbl: if field.frame_dt.is_some() { 0.0 } else { field.frame_double },
        exact32: field.exact_f32,
        wedge: field.wedge,
        expected: field.expected,
        ftri: if field.frame_dt.is_some() { 0.0 } else { field.frame_triple },
        bottom_top: field.bottom_top,
        player_y: field.player_y,
        top: field.oob_top,
        left: field.oob_left,
        right: field.oob_right,
        chars: crew.iter().map(|w| w.ch.clone()).collect(),
        ly: field.player_y,
        own: -1,
        mini: false,
        b0: vec![0; n],
        redge: field.redge.clone(),
        poly: field.poly.clone(),
        tick: None,
        huts: std::sync::Arc::new(field.huts.clone()),
    };
    for (&k, &i) in &field.ov {
        let gx = tx(k) - gx0;
        let gy = ty(k) - gy0;
        if gx >= 0 && gx < gw && gy >= 0 && gy < gh {
            p.ov[(gy * gw + gx) as usize] = i as i32;
        }
    }
    if !field.cred.is_empty() {
        p.cred = vec![-1; (gw * gh) as usize];
        for (&k, &i) in &field.cred {
            let gx = tx(k) - gx0;
            let gy = ty(k) - gy0;
            if gx >= 0 && gx < gw && gy >= 0 && gy < gh {
                p.cred[(gy * gw + gx) as usize] = i;
            }
        }
    }
    for i in 0..n {
        p.kind[i] = match field.kind[i] {
            None => 0,
            Some(Kind::Sq) => 1,
            Some(Kind::Circ) => 2,
            Some(Kind::Wheat) => 3,
        };
        if let Some((a, b, c)) = field.circ[i] {
            if field.kind[i] == Some(Kind::Circ) {
                p.cx[i] = a;
                p.cy[i] = b;
                p.cr[i] = c;
            }
        }
        if let Some((a, b, c, d)) = field.boxes[i] {
            if field.kind[i] == Some(Kind::Wheat) {
                p.bx0[i] = a;
                p.by0[i] = b;
                p.bx1[i] = c;
                p.by1[i] = d;
            }
        }
        if let Some(r) = &field.res[i] {
            p.res[i] = rcode(r);
            p.held[i] = match stock.and_then(|s| s.get(&i)) {
                Some(v) => i32_of(v.trunc().max(0.0)),
                None => i32_of(field.cap[i]),
            };
        }
        p.bps[i] = field.bp_state[i];
        p.need[i] = i32_of(field.bp_need[i]);
        let mut tg: Option<Vec<usize>> = None;
        if let Some(e) = &field.effect[i] {
            tg = put_effect(e, &mut p.eff, &mut p.ea, &mut p.el, &mut p.ex, i);
        }
        if let Some(e1) = &field.effect1[i] {
            let tg1 = put_effect(e1, &mut p.eff1, &mut p.ea1, &mut p.el1, &mut p.ex1, i);
            if tg.is_none() {
                tg = tg1; // a fort's targets do not depend on its level
            }
        }
        if let Some(t) = tg {
            p.f_tg.extend_from_slice(&t);
        }
        p.f_off[i + 1] = p.f_tg.len();
    }
    for gy in 0..gh {
        for gx in 0..gw {
            if let Some(a) = field.wheat_cells.get(&tkey(gx + gx0, gy + gy0)) {
                let mut s = a.clone();
                s.sort();
                p.w_idx.extend(s);
            }
            p.w_off[(gy * gw + gx + 1) as usize] = p.w_idx.len();
        }
    }
    let clock_sum = set_crew(&mut p, crew, speed_mult);
    p.clock0 = BASE_CLOCK + clock_extra + clock_sum;
    if field.clock_scale != 1.0 {
        p.clock0 *= field.clock_scale;
    }
    if field.bp_until < 1.0 {
        // early build points (Field.bp_until): the points of this run's first bp_until x clock0 seconds count
        p.bp_cut = field.bp_until * p.clock0;
    }
    p
}

/// pack()'s crew part: the per-worker arrays, the town's speed multiplier and the character list of `crew` (sized to it,
/// so a pack's crew can be swapped: a Gatherer's Hut's mini pack from a harvest's pack, gatherer::mini_pack_from).
/// Returns the crew's clock seconds (CLOCK_PER_WORKER + each worker's bonus), for clock0.
pub fn set_crew(p: &mut Pack, crew: &[Worker], speed_mult: f64) -> f64 {
    let nw = crew.len();
    p.nw = nw;
    p.town_mult = speed_mult;
    p.chars = crew.iter().map(|w| w.ch.clone()).collect();
    p.w_speed = vec![0.0; nw];
    p.w_mult = vec![0.0; nw];
    p.w_pick = vec![0.0; nw];
    p.w_fast = vec![0; nw * 5];
    p.w_mast = vec![0; nw * 5];
    p.w_build = vec![0; nw];
    p.w_pierce = vec![0; nw * 5];
    p.w_pierceb = vec![0; nw];
    let exact_f32 = p.exact32;
    let mut clock_sum = 0.0;
    for (q, w) in crew.iter().enumerate() {
        let up = &w.upg;
        let g = |k: &str| up.get(k).copied().unwrap_or(0.0);
        p.w_speed[q] = if exact_f32 {
            launch_speed32(speed_mult, w.speed_mult)
        } else {
            BASE_SPEED * speed_mult * w.speed_mult
        };
        p.w_mult[q] = w.speed_mult;
        p.w_pick[q] = w.pickup + if exact_f32 { PICKUP_SKIN } else { 0.0 };
        for c in 1..=4 {
            let f = faster(c);
            let fb = hu_bonus(f, g(f));
            p.w_fast[q * 5 + c as usize] = if fb != 0.0 && !fb.is_nan() { i32_of(fb) } else { 1 };
            p.w_mast[q * 5 + c as usize] = master(c).map(|m| i32_of(g(m))).unwrap_or(0);
        }
        p.w_build[q] = i32_of(1.0 + g("kMoreBuildPts"));
        p.w_pierce[q * 5 + 2] = (g("kPierceWood") != 0.0) as i32;
        p.w_pierce[q * 5 + 3] = (g("kPierceStone") != 0.0) as i32;
        p.w_pierceb[q] = (g("kPierceBuildings") != 0.0) as i32;
        clock_sum += CLOCK_PER_WORKER + w.clock_bonus;
    }
    clock_sum
}

/// JS Math.min of two numbers (NaN when either is NaN).
#[inline]
fn js_min(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        f64::NAN
    } else {
        a.min(b)
    }
}

/// harvest_sim.wheat_region: grid indices (pack frame) whose pickup lookup lists a wheat field with this pickup box.
pub fn wheat_region(bx: (f64, f64, f64, f64), gx0: i64, gy0: i64, gw: i64, gh: i64) -> Vec<usize> {
    let (x0, y0, x1, y1) = bx;
    let r = 0.125 + 2.0;
    let mut out = Vec::new();
    for x in ((x0 - r) / TILE + 0.5).floor() as i64..=((x1 + r) / TILE + 0.5).floor() as i64 {
        for y in ((y0 - r) / TILE + 0.5).floor() as i64..=((y1 + r) / TILE + 0.5).floor() as i64 {
            let (gx, gy) = (x - gx0, y - gy0);
            if gx >= 0 && gx < gw && gy >= 0 && gy < gh {
                out.push((gy * gw + gx) as usize);
            }
        }
    }
    out
}

fn wheat_box(gd: &GameData, b: &Bld) -> (f64, f64, f64, f64) {
    let (cx, cy) = centre(gd, b);
    let fp = gd.footprint(&b.ty, b.rot);
    let hx = (fp.w as f64 * WHEAT_BOX) / 2.0;
    let hy = (fp.h as f64 * WHEAT_BOX) / 2.0;
    (cx - hx, cy - hy, cx + hx, cy + hy)
}

type PosKey = (usize, i64, i64, i64);

fn pos_key(gd: &GameData, b: &Bld) -> PosKey {
    (gd.tix(&b.ty).unwrap_or(usize::MAX), b.x, b.y, b.rot)
}

/// How many solid buildings cover each grid cell and how many partial circles each overlay cell (PackBuilder::ray_full /
/// ray_moved), and each building's cells as last painted.
#[derive(Default)]
pub struct RayCover {
    cnt: Vec<u16>,
    ocnt: Vec<u16>,
    cells: Vec<Option<std::rc::Rc<Vec<usize>>>>,
    ovc: Vec<Option<std::rc::Rc<Vec<usize>>>>,
    circ: Vec<bool>,
    /// cells covered twice or more (grid and overlay together): ray_moved does the full build_ray while any
    pub(crate) shared: usize,
}

/// harvest_sim.PackBuilder: pack(Field::new(L, ...), crew, None, clock_extra, speed_mult) for the same buildings at
/// other positions without a new Field: the grid, circle centres, wheat boxes and lists and Iron Fortress targets are
/// redone, everything else is shared with the first pack.
pub struct PackBuilder {
    pub p0: Pack,
    base_grid: Vec<i32>,
    solid: Vec<usize>,
    circ: Vec<usize>,
    /// box-collider buildings whose footprint has cells its InnerGrid leaves out (box_extra_cells), and those cells
    pub boxb: Vec<usize>,
    box_memo: FxHashMap<PosKey, std::rc::Rc<Vec<usize>>>,
    /// circle buildings whose circle reaches other cells (partial_circle).
    pub ovb: Vec<usize>,
    ov_memo: FxHashMap<PosKey, std::rc::Rc<Vec<usize>>>,
    wheat: Vec<usize>,
    forts: Vec<usize>,
    bp_targets: Vec<usize>,
    cell_memo: FxHashMap<PosKey, std::rc::Rc<Vec<usize>>>,
    wreg_memo: FxHashMap<PosKey, std::rc::Rc<Vec<usize>>>,
    /// exact_f32 only: each rotated building's f32 edges (Pack.redge) by position.
    edge_memo: FxHashMap<PosKey, std::rc::Rc<Vec<((i64, i64, u8), [f32; 4])>>>,
    /// buildings with a split polygon collider (Field.poly), and their pieces by position.
    polyb: Vec<usize>,
    /// the polyb buildings that are one convex shape (HULLS): dda reads their piece, so build_ray and ray_moved refresh it
    hullb: Vec<usize>,
    poly_memo: FxHashMap<PosKey, Option<std::sync::Arc<Vec<PolyPiece>>>>,
}

impl PackBuilder {
    pub fn new(gd: &GameData, field: &Field, layout: &[Bld], crew: &[Worker], clock_extra: f64, speed_mult: f64) -> PackBuilder {
        let p0 = pack(field, crew, None, clock_extra, speed_mult);
        let mut base_grid = vec![EMPTY; (p0.gw * p0.gh) as usize];
        for (&k, &sh) in &field.cells {
            let gx = tx(k) - p0.gx0;
            let gy = ty(k) - p0.gy0;
            if sh < 0 && gx >= 0 && gx < p0.gw && gy >= 0 && gy < p0.gh && !(sh == WALL && !p0.wl.is_empty()) {
                base_grid[(gy * p0.gw + gx) as usize] = sh;
            }
        }
        let n = field.n;
        let solid: Vec<usize> = (0..n).filter(|&i| matches!(field.kind[i], Some(Kind::Sq) | Some(Kind::Circ))).collect();
        let circ: Vec<usize> = (0..n).filter(|&i| field.kind[i] == Some(Kind::Circ)).collect();
        let boxb: Vec<usize> = solid.iter().copied().filter(|&i| !box_extra_cells(gd, &layout[i]).is_empty()).collect();
        let ovb = circ.iter().copied().filter(|&i| partial_circle(gd, &layout[i].ty)).collect();
        let is_fort = |e: &Option<Effect>| matches!(e, Some(Effect::Fort { .. }));
        let forts = (0..n).filter(|&i| is_fort(&field.effect[i]) || is_fort(&field.effect1[i])).collect();
        let bp_targets = (0..n).filter(|&j| field.bp_state[j] != 0).collect();
        // a split type is split at every rotation (a concave outline stays concave), so the first layout finds them all
        let polyb = (0..n).filter(|&i| field.poly[i].is_some()).collect();
        let hullb = (0..n).filter(|&i| field.poly[i].as_ref().is_some_and(|v| v.len() == 1)).collect();
        PackBuilder {
            p0,
            base_grid,
            solid,
            circ,
            boxb,
            box_memo: FxHashMap::default(),
            ovb,
            ov_memo: FxHashMap::default(),
            wheat: field.wheat.clone(),
            forts,
            bp_targets,
            cell_memo: FxHashMap::default(),
            wreg_memo: FxHashMap::default(),
            edge_memo: FxHashMap::default(),
            polyb,
            hullb,
            poly_memo: FxHashMap::default(),
        }
    }

    /// building_edges of a rotated building (exact_f32).
    fn edges_of(&mut self, gd: &GameData, b: &Bld) -> std::rc::Rc<Vec<((i64, i64, u8), [f32; 4])>> {
        self.edge_memo.entry(pos_key(gd, b)).or_insert_with(|| std::rc::Rc::new(building_edges(gd, b))).clone()
    }

    fn cells(&mut self, gd: &GameData, b: &Bld) -> std::rc::Rc<Vec<usize>> {
        let key = pos_key(gd, b);
        let p0 = &self.p0;
        self.cell_memo
            .entry(key)
            .or_insert_with(|| {
                let mut out = Vec::new();
                for (x, y) in cells_of(gd, b) {
                    let (gx, gy) = (x - p0.gx0, y - p0.gy0);
                    if gx >= 0 && gx < p0.gw && gy >= 0 && gy < p0.gh {
                        out.push((gy * p0.gw + gx) as usize);
                    }
                }
                std::rc::Rc::new(out)
            })
            .clone()
    }

    /// Pack grid indices of box_extra_cells(b).
    pub fn box_cells(&mut self, gd: &GameData, b: &Bld) -> std::rc::Rc<Vec<usize>> {
        let key = pos_key(gd, b);
        let p0 = &self.p0;
        self.box_memo
            .entry(key)
            .or_insert_with(|| {
                let mut out = Vec::new();
                for (x, y) in box_extra_cells(gd, b) {
                    let (gx, gy) = (x - p0.gx0, y - p0.gy0);
                    if gx >= 0 && gx < p0.gw && gy >= 0 && gy < p0.gh {
                        out.push((gy * p0.gw + gx) as usize);
                    }
                }
                std::rc::Rc::new(out)
            })
            .clone()
    }

    /// Field::new's box coverage on a grid painted from the buildings' cells: a box's extra cells take an empty cell
    /// or a circle's, never another box's or polygon's, which go to cred instead (Field.cred; the same grid and cred as
    /// pack(Field::new(..)) for the same positions). cred is left empty when no cell has one.
    fn paint_boxes(&mut self, gd: &GameData, l: &[Bld], grid: &mut [i32], cred: &mut Vec<i32>) {
        cred.clear();
        for k in 0..self.boxb.len() {
            let i = self.boxb[k];
            for &c in self.box_cells(gd, &l[i]).iter() {
                let o = grid[c];
                if o < 0 || self.p0.kind[o as usize] == 2 {
                    grid[c] = i as i32;
                } else {
                    if cred.is_empty() {
                        cred.resize(grid.len(), -1);
                    }
                    cred[c] = i as i32;
                }
            }
        }
    }

    /// Pack grid indices of circle_overlay_cells(b).
    pub fn overlay_of(&mut self, gd: &GameData, b: &Bld) -> std::rc::Rc<Vec<usize>> {
        let key = pos_key(gd, b);
        let p0 = &self.p0;
        self.ov_memo
            .entry(key)
            .or_insert_with(|| {
                let (cx, cy) = centre(gd, b);
                let r = circle_radius(gd, b, p0.exact32);
                let mut out = Vec::new();
                for (x, y) in circle_overlay_cells(gd, b, (cx, cy, r)) {
                    let (gx, gy) = (x - p0.gx0, y - p0.gy0);
                    if gx >= 0 && gx < p0.gw && gy >= 0 && gy < p0.gh {
                        out.push((gy * p0.gw + gx) as usize);
                    }
                }
                std::rc::Rc::new(out)
            })
            .clone()
    }

    /// Pack grid indices whose pickup lookup lists wheat field b.
    pub fn wheat_cells_of(&mut self, gd: &GameData, b: &Bld) -> std::rc::Rc<Vec<usize>> {
        let key = pos_key(gd, b);
        let p0 = &self.p0;
        self.wreg_memo.entry(key).or_insert_with(|| std::rc::Rc::new(wheat_region(wheat_box(gd, b), p0.gx0, p0.gy0, p0.gw, p0.gh))).clone()
    }

    /// The part of build() raycast_pack reads (grid, ov, the circles' centres), refreshed in place on `p` (a pack
    /// cloned from p0 once): rules::FirstBounce asks for one ray per layout, and a whole build() per trial (the pack
    /// clone, wheat lists, Fortress ranges) cost the layout search half its trial moves.
    pub fn build_ray(&mut self, gd: &GameData, l: &[Bld], p: &mut Pack) {
        p.grid.clear();
        p.grid.extend_from_slice(&self.base_grid);
        for k in 0..self.solid.len() {
            let i = self.solid[k];
            for &c in self.cells(gd, &l[i]).iter() {
                p.grid[c] = i as i32;
            }
        }
        if !self.boxb.is_empty() {
            let mut g = std::mem::take(&mut p.grid);
            let mut cred = std::mem::take(&mut p.cred);
            self.paint_boxes(gd, l, &mut g, &mut cred);
            p.grid = g;
            p.cred = cred;
        } else {
            p.cred.clear();
        }
        if !self.ovb.is_empty() {
            p.ov.clear();
            p.ov.resize((self.p0.gw * self.p0.gh) as usize, -1);
            for k in 0..self.ovb.len() {
                let i = self.ovb[k];
                for &q in self.overlay_of(gd, &l[i]).iter() {
                    if p.ov[q] < 0 {
                        p.ov[q] = i as i32;
                    }
                }
            }
        }
        for &i in &self.circ {
            let (cx, cy) = centre(gd, &l[i]);
            p.cx[i] = cx;
            p.cy[i] = cy;
        }
        for k in 0..self.hullb.len() {
            let i = self.hullb[k];
            self.hull_to(gd, &l[i], i, p);
        }
    }

    /// A HULLS building's piece at its position in l, into p.poly (build_ray / ray_moved; dda tests it).
    fn hull_to(&mut self, gd: &GameData, b: &Bld, i: usize, p: &mut Pack) {
        p.poly[i] = self.poly_memo.entry(pos_key(gd, b)).or_insert_with(|| building_pieces(gd, b).map(std::sync::Arc::new)).clone();
    }

    /// build_ray kept up to date move by move (rules::FirstBounce): after a full build_ray (`ray_full`), `ray_moved`
    /// re-paints only the buildings in `moved`, which gives exactly build_ray's grid, ov and circle centres while no
    /// two solid buildings share a cell and no two partial circles share an overlay cell (counted per cell in `st`);
    /// on any shared cell it does the full build_ray instead.
    pub fn ray_full(&mut self, gd: &GameData, l: &[Bld], p: &mut Pack, st: &mut RayCover) {
        self.build_ray(gd, l, p);
        let cells = (self.p0.gw * self.p0.gh) as usize;
        st.cnt.clear();
        st.cnt.resize(cells, 0);
        st.ocnt.clear();
        st.ocnt.resize(cells, 0);
        st.cells.clear();
        st.cells.resize(l.len(), None);
        st.ovc.clear();
        st.ovc.resize(l.len(), None);
        st.shared = 0;
        for k in 0..self.solid.len() {
            let i = self.solid[k];
            let c = self.cells(gd, &l[i]);
            for &q in c.iter() {
                st.cnt[q] += 1;
                if st.cnt[q] == 2 {
                    st.shared += 1;
                }
            }
            st.cells[i] = Some(c);
        }
        for k in 0..self.ovb.len() {
            let i = self.ovb[k];
            let c = self.overlay_of(gd, &l[i]);
            for &q in c.iter() {
                st.ocnt[q] += 1;
                if st.ocnt[q] == 2 {
                    st.shared += 1;
                }
            }
            st.ovc[i] = Some(c);
        }
        if st.circ.len() != l.len() {
            st.circ = vec![false; l.len()];
            for &i in &self.circ {
                st.circ[i] = true;
            }
        }
    }

    /// See ray_full: `moved` lists the buildings of l whose position changed since the last ray_full / ray_moved on
    /// this pack (each once).
    pub fn ray_moved(&mut self, gd: &GameData, l: &[Bld], p: &mut Pack, st: &mut RayCover, moved: &[usize]) {
        // (a box's extra cells may overlap another building's: always the full paint then)
        if st.shared > 0 || st.cells.len() != l.len() || !self.boxb.is_empty() {
            return self.ray_full(gd, l, p, st);
        }
        // lift every moved building first (no cell is shared, so each of its cells goes back to the base grid), then
        // put each down; a cell another building already holds means the order of painting matters: full build_ray
        for &i in moved {
            if let Some(c) = st.cells[i].take() {
                for &q in c.iter() {
                    st.cnt[q] -= 1;
                    p.grid[q] = self.base_grid[q];
                }
            }
            if let Some(c) = st.ovc[i].take() {
                for &q in c.iter() {
                    st.ocnt[q] -= 1;
                    p.ov[q] = -1;
                }
            }
        }
        for &i in moved {
            if st.circ[i] {
                let (cx, cy) = centre(gd, &l[i]);
                p.cx[i] = cx;
                p.cy[i] = cy;
            }
            if self.hullb.binary_search(&i).is_ok() {
                self.hull_to(gd, &l[i], i, p);
            }
        }
        for &i in moved {
            if self.solid.binary_search(&i).is_ok() {
                let c = self.cells(gd, &l[i]);
                for &q in c.iter() {
                    st.cnt[q] += 1;
                    if st.cnt[q] > 1 {
                        return self.ray_full(gd, l, p, st);
                    }
                    p.grid[q] = i as i32;
                }
                st.cells[i] = Some(c);
            }
            if self.ovb.binary_search(&i).is_ok() {
                let c = self.overlay_of(gd, &l[i]);
                for &q in c.iter() {
                    st.ocnt[q] += 1;
                    if st.ocnt[q] > 1 {
                        return self.ray_full(gd, l, p, st);
                    }
                    p.ov[q] = i as i32;
                }
                st.ovc[i] = Some(c);
            }
        }
    }

    pub fn build(&mut self, gd: &GameData, l: &[Bld]) -> Pack {
        let mut p = self.p0.clone();
        let mut grid = self.base_grid.clone();
        for k in 0..self.solid.len() {
            let i = self.solid[k];
            for &c in self.cells(gd, &l[i]).iter() {
                grid[c] = i as i32;
            }
        }
        let mut cred = Vec::new();
        self.paint_boxes(gd, l, &mut grid, &mut cred);
        p.grid = grid;
        p.cred = cred;
        for k in 0..self.polyb.len() {
            let i = self.polyb[k];
            let b = &l[i];
            p.poly[i] = self.poly_memo.entry(pos_key(gd, b)).or_insert_with(|| building_pieces(gd, b).map(std::sync::Arc::new)).clone();
        }
        if !self.ovb.is_empty() {
            let mut ov = vec![-1i32; (self.p0.gw * self.p0.gh) as usize];
            for k in 0..self.ovb.len() {
                let i = self.ovb[k];
                for &q in self.overlay_of(gd, &l[i]).iter() {
                    if ov[q] < 0 {
                        ov[q] = i as i32;
                    }
                }
            }
            p.ov = ov;
        }
        for &i in &self.circ {
            let (cx, cy) = centre(gd, &l[i]);
            p.cx[i] = cx;
            p.cy[i] = cy;
            if p.exact32 {
                p.cr[i] = circle_radius(gd, &l[i], true);
            }
        }
        if p.exact32 {
            p.redge.clear();
            for k in 0..self.solid.len() {
                let i = self.solid[k];
                if self.p0.kind[i] == 1 && l[i].rot.rem_euclid(4) != 0 {
                    p.redge.extend(self.edges_of(gd, &l[i]).iter().copied());
                }
            }
        }
        if !self.wheat.is_empty() {
            let nc = (self.p0.gw * self.p0.gh) as usize;
            let mut lists: Vec<Vec<usize>> = vec![Vec::new(); nc];
            for k in 0..self.wheat.len() {
                let i = self.wheat[k];
                let (a, b, c, d) = wheat_box(gd, &l[i]);
                p.bx0[i] = a;
                p.by0[i] = b;
                p.bx1[i] = c;
                p.by1[i] = d;
                for &q in self.wheat_cells_of(gd, &l[i]).iter() {
                    lists[q].push(i);
                }
            }
            let mut w_off = vec![0usize; nc + 1];
            let mut w_idx = Vec::new();
            for c in 0..nc {
                w_idx.extend_from_slice(&lists[c]);
                w_off[c + 1] = w_idx.len();
            }
            p.w_off = w_off;
            p.w_idx = w_idx;
        }
        if !self.forts.is_empty() {
            let n = self.p0.n;
            let mut f_off = vec![0usize; n + 1];
            let mut ftg = Vec::new();
            for i in 0..n {
                if self.forts.contains(&i) {
                    for &j in &self.bp_targets {
                        if j != i && in_range(gd, &l[i], &l[j]) {
                            ftg.push(j);
                        }
                    }
                }
                f_off[i + 1] = ftg.len();
            }
            p.f_off = f_off;
            p.f_tg = ftg;
        }
        p
    }
}

/// The stock draws of one-run scoring (ScoreCtx.draw k > 0) are the runs DRAW0 + k of StockDraws.
pub const DRAW0: usize = 100_000;

/// harvest_sim.StockDraws: sample_stock(params, PyRandom(seed * 1000 + k + 1)) for run k with the draws kept, and the
/// stock as ensemble_stock sets it (held(params, k, base): base = the pack's own held).
#[derive(Default)]
pub struct StockDraws {
    pub seed: i64,
    /// FieldOpts.expected: every draw 0.5, as sample_stock without a generator (but for the runs of DRAW0 on: a search's
    /// other draws, FieldOpts.draw).
    pub median: bool,
    u: FxHashMap<usize, Vec<f64>>,
}

impl StockDraws {
    pub fn new(seed: i64) -> Self {
        StockDraws { seed, median: false, u: FxHashMap::default() }
    }

    pub fn held(&mut self, params: &[StockParam], k: usize, base: &[i32]) -> Vec<i32> {
        let need = params.len();
        let seed = self.seed;
        let median = self.median && k < DRAW0;
        if self.u.len() > 512 {
            self.u.clear();
        }
        let u = self.u.entry(k).or_default();
        if u.len() < need || u.is_empty() {
            let mut rnd = PyRandom::from_i64(seed * 1000 + k as i64 + 1);
            *u = (0..need.max(64)).map(|_| if median { 0.5 } else { rnd.random() }).collect();
        }
        let mut out = base.to_vec();
        let mut j = 0;
        for &(i, cap, g, f) in params {
            let v = if f == 0.0 || f.is_nan() {
                // a fractional cap is rounded stochastically, as sample_stock
                if cap.trunc() == cap {
                    cap
                } else {
                    let x = (cap + u[j]).trunc();
                    j += 1;
                    x
                }
            } else {
                let x = js_min(cap, ((g * u[j]) / f).trunc());
                j += 1;
                x
            };
            let t = v.trunc();
            out[i] = i32_of(if t.is_nan() { f64::NAN } else { t.max(0.0) });
        }
        out
    }
}

/// What one harvest read (harvest_sim run_py/run_c `seen`): grid cells its raycasts examined, grid cells its wheat
/// pickup looked up, and layout indices whose state it read. Flags, one byte per cell / building (reuse.rs reuses a
/// run when a layout change touches none of them).
#[derive(Clone, Debug)]
pub struct Seen {
    pub ray: Vec<u8>,
    pub pick: Vec<u8>,
    pub shape: Vec<u8>,
}

impl Seen {
    pub fn new(p: &Pack) -> Seen {
        let nc = (p.gw * p.gh) as usize;
        Seen { ray: vec![0; nc], pick: vec![0; nc], shape: vec![0; p.n.max(1)] }
    }
}

/// One timed event of a traced harvest, for the replay: (t, worker, shape index (walls < 0), kind, amount). Kind 0 is a
/// bounce (amount: speed after it), 1 units taken, 2 build points, 3 Gold Mine gold.
pub type RunEvent = (f64, usize, i32, u8, f64);

thread_local! {
    static SIM_HARVESTS: std::cell::Cell<u64> = const { std::cell::Cell::new(0) };
}

/// How many single harvests `run` has simulated in this thread (for the search's live progress; never reset, so read
/// it as a difference).
pub fn sim_count() -> u64 {
    SIM_HARVESTS.with(|c| c.get())
}

/// One harvest's raw result (run_py's tuple).
#[derive(Clone, Debug)]
pub struct RunResult {
    pub bounces: Vec<i32>,
    pub took: Vec<i32>,
    pub bp: Vec<i32>,
    pub gold: i64,
    pub wall_bounces: i64,
    pub duration: f64,
    pub ends: Vec<f64>,
    pub paths: Option<Vec<Vec<[f64; 3]>>>,
    pub wb: Vec<i32>,
    pub wt: Vec<i32>,
    /// Per building, its hits inside wedges (wedge.rs: runs of MIN_LEGS bounces of one worker, each within LEG_MAX of
    /// the last, a wall among them); empty unless Pack.wedge.
    pub wedge: Vec<i32>,
    /// Per building, its hits outside wedges, each weighted by the worker's launch speed over its speed after the hit
    /// (the share of a launch-speed bounce's time it took); empty unless Pack.wedge.
    pub slow: Vec<f64>,
    /// Pack.tick: per tile, the units harvesters took from it during the harvest (the harvest's tally counts them), and
    /// the units it regrew; the town ticks in the harvest. Empty / 0 without Pack.tick.
    pub ttook: Vec<i32>,
    pub regrown: Vec<i32>,
    pub ticks: i32,
    /// Pack.tick: each tile's and idle harvester's timer when the harvest ended (the next harvest's projection starts
    /// there). Empty without Pack.tick.
    pub timer_end: Vec<i32>,
    /// The Gatherer's Hut workers that went out during this harvest (Pack.huts; their takes, hits, gold and build points
    /// are in took, bounces, gold and bp with the crew's: the harvest's tally counts them). ends, wb, wt and paths hold
    /// the crew only.
    pub huts: Vec<HutRun>,
}

/// One event of a traced harvest for tools/trace_check.py (RunScratch.log): kind and fields as harvest_sim.run_py's
/// log tuples. 0 launch (w, a speed), 1 hit (w, s: a building, before its effects), 2 at (w, s, a x, b y: every bounce,
/// walls included, the position after it), 3 complete (s), 4 take (w, s, a units, b the worker's bounce number), 5 fort
/// (w, s fortress, a target, b points), 6 gold (w, s, a gold), 7 inside (w, s, a x, b y: a ray starting inside s,
/// which it ignores).
#[derive(Clone, Copy, Debug)]
pub struct TraceEv {
    pub kind: u8,
    pub t: f64,
    pub w: i32,
    pub s: i32,
    pub a: f64,
    pub b: f64,
}

/// Scratch buffers reused across runs (no allocation in the hot loop), and a traced run's inputs and log: frames, the
/// game's own frame times (seconds from the first launch's frame, a memory trace) used in place of 1 / fps and its
/// jitter while they last; rolls, the game's own Gold Mine results (gold per paying bounce, in order) used in place of
/// the simulated rolls while they last; log, filled when Some.
#[derive(Default)]
pub struct RunScratch {
    pub frames: Vec<f64>,
    pub rolls: Vec<i64>,
    /// The game's launch frames (indices into frames, per worker in launch order) in place of LAUNCH_GAP, while they last.
    pub launch_frames: Vec<usize>,
    /// The world clock's progress at the first frame (Pack.tick), in place of TickPack.phase and the seed's draw.
    pub tick_phase: Option<f64>,
    /// In place of the run seed for the frame-time stream and for the Gold Mine rolls (forecast: which source makes a
    /// range).
    pub frame_seed: Option<u64>,
    pub roll_seed: Option<u64>,
    /// UnityEngine.Random's state at the launch (read from the game, helper/rngread.py): the Gold Mine rolls are then
    /// the game's own draws from it (after "rolls"), the clock's adds drawing their two each in between. None: the
    /// rolls come from roll_seed's stream (or their mean with Pack.expected).
    pub unity_rng: Option<[u32; 4]>,
    /// After a run with unity_rng: the generator's draws in it.
    pub unity_draws: u64,
    pub log: Option<Vec<TraceEv>>,
    /// The game's own resource stock (a memory trace's K lines), for checking each worker against the game on its own:
    /// (frame index, building index, units held), by frame. From that frame on the building holds that stock every
    /// frame (and is passed through when empty), whatever the replay's other workers took (their paths can already
    /// differ from the game's). Empty: the replay's own stock. The fourth value: the units the K line itself rose by
    /// (the tile regrew) in a sample that was not torn, else 0: a regrowth joins the replay's own count at once, also
    /// right after the replay's own take (FORCE_RAISE_LAG).
    pub alive_force: Vec<(usize, usize, i32, i32)>,
    /// With alive_force: the replay frame the game's harvest clock reached 0 in (its F lines), in place of the
    /// replay's own clock (whose Master extensions follow the replay's takes).
    pub end_frame: Option<usize>,
    /// A memory trace's own Gatherer's Hut launches: (frame index, index into Pack.huts), by frame; the hut's worker
    /// goes out in that frame, as launch_frames does for the crew. With it the town tick's own launches are left out.
    pub hut_frames: Vec<(usize, usize)>,
    bx: Vec<f64>,
    by: Vec<f64>,
    bdx: Vec<f64>,
    bdy: Vec<f64>,
    bsp: Vec<f64>,
    bflag: Vec<u8>,
    bw: Vec<usize>,
    btouch: Vec<Vec<usize>>,
    /// The flight cast's results per worker (free_flight): how far it flies before anything can happen to it, how much
    /// further before its ray can hit, how far it flies before its wheat is looked up again, and (per pass) whether it
    /// needs the full step.
    bfree: Vec<f64>,
    /// Move every ball every pass (tests: the lazy flights give the same harvest).
    pub no_lazy: bool,
    bextra: Vec<f64>,
    bwin: Vec<f64>,
    bslow: Vec<u8>,
    now: Vec<usize>,
    alive: Vec<u8>,
    held: Vec<i32>,
    need: Vec<i32>,
    mast_n: Vec<i32>,
    wheat: Vec<usize>,
    /// Per grid cell, how many of the wheat fields its pickup lookup lists still hold stock.
    wlive: Vec<u16>,
    /// Tests: every step through the full ray cast (no free_flight).
    pub no_fly: bool,
    /// When Some, run_full appends every bounce as (t, worker, shape, x, y): run_py's ("at", ...) log, which the pocket
    /// check (buy_next.pocket_spans) reads.
    pub at_log: Option<Vec<(f64, usize, i32, f64, f64)>>,
}

/// harvest_sim.run_py: the harvest loop on a Pack.
pub fn run(p: &Pack, lx: f64, ax: f64, ay: f64, seed: u64, trace: bool, held0: Option<&[i32]>) -> RunResult {
    let mut s = RunScratch::default();
    run_with(p, lx, ax, ay, seed, trace, held0, &mut s)
}

#[allow(clippy::too_many_arguments)]
pub fn run_with(p: &Pack, lx: f64, ax0: f64, ay0: f64, seed: u64, trace: bool, held0: Option<&[i32]>, sc: &mut RunScratch) -> RunResult {
    run_full(p, lx, ax0, ay0, seed, trace, held0, sc, None, None)
}

/// UnityEngine.Random as the game runs it: xorshift128 on the one global state (UnityPlayer.dll 6000.0.62:
/// get_value 0xa4620, RandomRangeInt 0x48470; helper/rngread.py, notes/gold-exact.md). The helper reads its state
/// (read only); with it the Gold Mine rolls are the game's own draws.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct UnityRand {
    pub s: [u32; 4],
    pub draws: u64,
}

impl UnityRand {
    pub fn new(s: [u32; 4]) -> Self {
        UnityRand { s, draws: 0 }
    }
    #[inline]
    pub fn next(&mut self) -> u32 {
        let [x, y, z, w] = self.s;
        let t = x ^ (x << 11);
        let w2 = w ^ (w >> 19) ^ t ^ (t >> 8);
        self.s = [y, z, w, w2];
        self.draws += 1;
        w2
    }
    /// Random.RandomRangeInt(a, b): a + next() % (b - a) (a < b), a (a == b), a - next() % (a - b) (a > b).
    #[inline]
    pub fn range_int(&mut self, a: i32, b: i32) -> i32 {
        if a < b {
            a.wrapping_add((self.next() % (b.wrapping_sub(a) as u32)) as i32)
        } else if a > b {
            a.wrapping_sub((self.next() % (a.wrapping_sub(b) as u32)) as i32)
        } else {
            a
        }
    }
    /// Random.value: (next() & 0x7FFFFF) x (float)(1 / 8388607), in [0, 1].
    #[inline]
    pub fn value(&mut self) -> f32 {
        (self.next() & 0x7F_FFFF) as f32 * f32::from_bits(0x3400_0001)
    }
}

/// The draws BaseMgr.IncreaseHarvestClock makes when it adds (two Random.Range(-0.25, 0.25) for the number's place).
pub const CLOCK_ADD_DRAWS: u32 = 2;

#[inline]
fn splitmix(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9E3779B97F4A7C15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D049BB133111EB);
    z ^ (z >> 31)
}

/// v.floor() as i64 without a library call (baseline x86-64 has no rounding instruction): the same value for every v,
/// NaN (0) and out-of-range ones (saturated) included.
#[inline(always)]
fn ifloor(v: f64) -> i64 {
    let i = v as i64;
    i.saturating_sub(((i as f64) > v) as i64)
}

/// Margin of the flight cast, world units: far above the drift of a flight's summed steps (about 1e-11), far below the
/// skin (1e-3). FLIGHT_CORNER: a ray passing a cell corner nearer than this stops there (which cell the step-by-step
/// ray takes at the corner depends on rounding).
const FLIGHT_EPS: f64 = 1e-6;
const FLIGHT_CORNER: f64 = 1e-7;
const FLIGHT_MAX: f64 = 100.0;
/// The same margins for f32 movement (Pack.exact32): a flight's f32 sums drift by up to half an ulp a step, in the same
/// direction every step at worst (1.91e-6 at 32 to 64 world units): under 8.3e-4 in FLIGHT_STEPS32 steps, where a flight
/// is cut. Below SKIN, so a ball that has just bounced (SKIN off the face) flies at once. FLIGHT_DISC32: how much the drift
/// can change a circle's discriminant.
const FLIGHT_EPS32: f64 = 8.7e-4;
const FLIGHT_STEPS32: f64 = 430.0;
const FLIGHT_DISC32: f64 = 4.0 * FLIGHT_EPS32;

/// How far a worker at (x, y) flying along (dx, dy) goes before a step of run_full's ray cast could hit something or the
/// worker could leave the board: a lower bound, so a step that ends before it is exactly `position += direction x
/// distance`. Buildings only lose their colliders during a harvest without Pack.tick, so it stays valid until the worker
/// bounces. Marks what those steps' rays and wheat pickups would look at in `seen`. Also how far it flies before it is
/// in a cell whose pickup lookup lists a wheat field that still holds stock (wlive > 0).
#[inline(never)]
#[allow(clippy::too_many_arguments)]
fn free_flight(p: &Pack, alive: &[u8], wlive: &[u16], x: f64, y: f64, dx: f64, dy: f64, step: f64, seen: &mut Option<&mut Seen>) -> (f64, f64) {
    let (gx0, gy0, gw, gh) = (p.gx0, p.gy0, p.gw, p.gh);
    let f32_ = p.exact32;
    let (eps, corner) = if f32_ { (FLIGHT_EPS32, FLIGHT_EPS32) } else { (FLIGHT_EPS, FLIGHT_CORNER) };
    // a lower bound: the inverses' rounding is far below the margins
    const INV_TILE: f64 = 1.0 / TILE;
    let mut cx = ifloor(x * INV_TILE + 0.5);
    let mut cy = ifloor(y * INV_TILE + 0.5);
    // a start on a grid line: its cell depends on rounding
    let (ex, ey) = (x - (cx as f64 - 0.5) * TILE, y - (cy as f64 - 0.5) * TILE);
    if ex < FLIGHT_CORNER || ey < FLIGHT_CORNER || TILE - ex < FLIGHT_CORNER || TILE - ey < FLIGHT_CORNER {
        return (0.0, 0.0);
    }
    let (ix, iy) = (1.0 / dx, 1.0 / dy); // infinite for a ray along an axis: not used then
    let less = |a: f64, b: f64| if a < b { a } else { b };
    let mut lim = if f32_ { FLIGHT_STEPS32 * step } else { FLIGHT_MAX };
    if dy > 0.0 {
        lim = less((p.top - y) * iy, lim);
    } else if dy < 0.0 {
        let floor = if y >= p.bottom_top { p.bottom_top.max(p.player_y) } else { p.player_y };
        lim = less((floor - y) * iy, lim);
    }
    if dx > 0.0 {
        lim = less((p.right - x) * ix, lim);
    } else if dx < 0.0 {
        lim = less((p.left - x) * ix, lim);
    }
    let walls = !p.wl.is_empty();
    let (sx, mut tmx, tdx): (i64, f64, f64) = if dx > 0.0 {
        (1, ((cx as f64 + 0.5) * TILE - x) * ix, TILE * ix)
    } else if dx < 0.0 {
        (-1, ((cx as f64 - 0.5) * TILE - x) * ix, -TILE * ix)
    } else {
        (0, 1e300, 1e300)
    };
    let (sy, mut tmy, tdy): (i64, f64, f64) = if dy > 0.0 {
        (1, ((cy as f64 + 0.5) * TILE - y) * iy, TILE * iy)
    } else if dy < 0.0 {
        (-1, ((cy as f64 - 0.5) * TILE - y) * iy, -TILE * iy)
    } else {
        (0, 1e300, 1e300)
    };
    let cross = (dx * dy).abs();
    // where the ray may first touch circle c (INFINITY: never ahead of it)
    let circle = |c: usize| -> f64 {
        let ox = x - p.cx[c];
        let oy = y - p.cy[c];
        let bq = ox * dx + oy * dy;
        let cq = ox * ox + oy * oy - p.cr[c] * p.cr[c];
        let disc = bq * bq - cq;
        if f32_ {
            // outside and clearly leaving, or too far off the line whatever the drift: never; else the earliest touch
            if disc < -FLIGHT_DISC32 || (cq > 0.0 && bq > 0.05) {
                return f64::INFINITY;
            }
            return (-bq - (disc + FLIGHT_DISC32).max(0.0).sqrt()).max(0.0);
        }
        if disc < -FLIGHT_EPS {
            return f64::INFINITY;
        }
        let tt = -bq - disc.max(0.0).sqrt() - if disc < FLIGHT_EPS { 2e-3 } else { 0.0 };
        if -bq < -2.0 * p.cr[c] || (tt < -FLIGHT_EPS && disc > FLIGHT_EPS) {
            f64::INFINITY
        } else {
            tt.max(0.0)
        }
    };
    let mut skip: i32 = -1000;
    let mut left = false;
    let mut first = true;
    let mut near_wall = false;
    let mut t_in = 0.0f64;
    let mut t_wheat = f64::INFINITY;
    while t_in <= lim {
        let (gx, gy) = (cx - gx0, cy - gy0);
        if !(gx >= 0 && gx < gw && gy >= 0 && gy < gh) {
            if first {
                return (0.0, 0.0); // a start outside the grid could still fly into it
            }
            if walls {
                near_wall = true;
            } else {
                lim = t_in;
            }
            break;
        }
        let ci = (gy * gw + gx) as usize;
        let s = p.grid[ci];
        let o = p.ov[ci];
        near_wall |= p.wcell[ci] != 0;
        if wlive[ci] != 0 && t_in < t_wheat {
            t_wheat = t_in;
        }
        if let Some(sn) = seen.as_deref_mut() {
            if sn.ray[ci] == 0 {
                sn.ray[ci] = 1;
                if s >= 0 {
                    sn.shape[s as usize] = 1;
                }
                if o >= 0 {
                    sn.shape[o as usize] = 1;
                }
            }
            if sn.pick[ci] == 0 {
                sn.pick[ci] = 1;
                for &w in &p.w_idx[p.w_off[ci]..p.w_off[ci + 1]] {
                    sn.shape[w] = 1;
                }
            }
        }
        if first && s >= 0 && p.kind[s as usize] != 2 && hull_of(p, s as usize).is_none() {
            skip = s;
            if p.poly[s as usize].is_some() {
                // inside a split polygon building: its other pieces can stop the ray anywhere (piece_hit)
                return (0.0, 0.0);
            }
        }
        if !p.cred.is_empty() && p.cred[ci] >= 0 {
            // a box covers this cell beside its own building (Pack.cred): the cast decides which of the two stops
            // the ray here, so the free flight ends where the ray comes into the cell (in it: no free flight)
            if first {
                return (0.0, 0.0);
            }
            if t_in < lim {
                lim = t_in;
            }
            break;
        }
        if s != EMPTY && (s < 0 || alive[s as usize] != 0) {
            if s >= 0 && p.kind[s as usize] == 2 {
                let c = circle(s as usize);
                if c < lim {
                    lim = c;
                }
            } else if s >= 0 && hull_of(p, s as usize).is_some() {
                // a HULLS shape may stop the ray anywhere in its cells, the first one too
                if t_in < lim {
                    lim = t_in;
                }
                break;
            } else if !first && (s != skip || left) {
                if t_in < lim {
                    lim = t_in;
                }
                break;
            }
        }
        if s != skip {
            left = true;
        }
        if o >= 0 && o != s && alive[o as usize] != 0 {
            let c = circle(o as usize);
            if c < lim {
                lim = c;
            }
        }
        first = false;
        if sx != 0 && sy != 0 && (tmx - tmy).abs() * cross < corner {
            let t = if tmx < tmy { tmx } else { tmy };
            if t < lim {
                lim = t;
            }
            break;
        }
        if tmx < tmy {
            t_in = tmx;
            tmx += tdx;
            cx += sx;
        } else {
            t_in = tmy;
            tmy += tdy;
            cy += sy;
        }
    }
    if walls && near_wall {
        for b in p.wl.as_chunks::<4>().0 {
            let (x0, y0, x1, y1) = (b[0] - eps, b[1] - eps, b[2] + eps, b[3] + eps);
            let (mut ta, mut tb) = (f64::NEG_INFINITY, f64::INFINITY);
            if dx != 0.0 {
                let (u, v) = ((x0 - x) * ix, (x1 - x) * ix);
                (ta, tb) = if u < v { (u, v) } else { (v, u) };
            } else if x < x0 || x > x1 {
                continue;
            }
            if dy != 0.0 {
                let (u, v) = ((y0 - y) * iy, (y1 - y) * iy);
                let (u, v) = if u < v { (u, v) } else { (v, u) };
                ta = if u > ta { u } else { ta };
                tb = less(v, tb);
            } else if y < y0 || y > y1 {
                continue;
            }
            if ta <= tb && tb >= 0.0 && ta < lim {
                lim = ta.max(0.0);
            }
        }
    }
    ((lim - eps).max(0.0), (t_wheat - eps).max(0.0))
}

/// The wheat pickup ahead of a worker at (x, y) flying along (dx, dy) with pickup radius pr: (enter, leave). enter: how
/// far it flies before it can touch a wheat field that holds stock (0: it is at one now); leave: while at one, how far
/// before it has left those it is at.
#[inline(never)]
#[allow(clippy::too_many_arguments)]
fn wheat_ahead(p: &Pack, wheat: &mut Vec<usize>, held: &[i32], x: f64, y: f64, dx: f64, dy: f64, pr: f64) -> (f64, f64) {
    let eps = if p.exact32 { FLIGHT_EPS32 } else { FLIGHT_EPS };
    let r = pr + eps;
    let (mut enter, mut leave) = (f64::INFINITY, 0.0f64);
    let (ix, iy) = (1.0 / dx, 1.0 / dy);
    let mut q = 0;
    while q < wheat.len() {
        let i = wheat[q];
        if held[i] <= 0 {
            wheat.swap_remove(q); // no regrowth in this harvest
            continue;
        }
        q += 1;
        let (x0, y0, x1, y1) = (p.bx0[i] - r, p.by0[i] - r, p.bx1[i] + r, p.by1[i] + r);
        let (mut ta, mut tb) = (f64::NEG_INFINITY, f64::INFINITY);
        if dx != 0.0 {
            let (u, v) = ((x0 - x) * ix, (x1 - x) * ix);
            (ta, tb) = if u < v { (u, v) } else { (v, u) };
        } else if x < x0 || x > x1 {
            continue;
        }
        if dy != 0.0 {
            let (u, v) = ((y0 - y) * iy, (y1 - y) * iy);
            let (u, v) = if u < v { (u, v) } else { (v, u) };
            ta = if u > ta { u } else { ta };
            tb = if v < tb { v } else { tb };
        } else if y < y0 || y > y1 {
            continue;
        }
        if ta > tb || tb < 0.0 {
            continue;
        }
        if ta <= 0.0 {
            enter = 0.0;
            leave = leave.max(tb);
        } else if ta < enter {
            enter = ta;
        }
    }
    (enter, leave)
}

/// The harvest loop with what it read (`seen`) and its timeline (`events`) recorded when given.
#[allow(clippy::too_many_arguments)]
pub fn run_full(
    p: &Pack,
    lx: f64,
    ax0: f64,
    ay0: f64,
    seed: u64,
    trace: bool,
    held0: Option<&[i32]>,
    sc: &mut RunScratch,
    mut seen: Option<&mut Seen>,
    mut events: Option<&mut Vec<RunEvent>>,
) -> RunResult {
    SIM_HARVESTS.with(|c| c.set(c.get() + 1));
    let mut at_log = sc.at_log.take();
    let n = p.n;
    let (gx0, gy0, gw, gh) = (p.gx0, p.gy0, p.gw, p.gh);
    let grid = &p.grid;
    let ovl = &p.ov;
    let kind = &p.kind;
    let res = &p.res;
    let held = &mut sc.held;
    held.clear();
    held.extend_from_slice(held0.unwrap_or(&p.held));
    let alive = &mut sc.alive;
    alive.clear();
    for i in 0..n {
        alive.push(((kind[i] == 1 || kind[i] == 2) && (res[i] == 0 || held[i] > 0)) as u8);
    }
    let need = &mut sc.need;
    need.clear();
    need.extend_from_slice(&p.need);
    // scaffold / upgrade state now (0 once complete); completed during this harvest: its effect is now eff1 / ...
    let mut bst: Vec<i32> = p.bps.clone();
    let mut done = vec![0u8; n];
    let mut town_mult = p.town_mult;
    let mut rk_on = false; // a Road Keeper completed: later launches use BASE_SPEED x town_mult x w_mult
    let mut bounces = p.b0.clone();
    let mut took = vec![0i32; n];
    let mut bp = vec![0i32; n];
    // Pack.bp_cut (ScoreCtx.bp_until): a build point given after it still builds the site, but bp does not count it
    let bp_cut = p.bp_cut;
    let mut gold: i64 = 0;
    let mut gold_half: i64 = 0; // Pack.expected: twice the expected gold (a roll of 1..=m averages (m + 1) / 2)
    let mut wallb: i64 = 0;
    let mut rng: u64 = sc.roll_seed.unwrap_or(seed);
    let mut frs: u64 = sc.frame_seed.unwrap_or(seed) ^ FRAME_SALT; // frame-time stream (p.jit > 0)
    let jit = p.jit;
    // BaseMgr.RemainingHarvestSecs (+0x68) is an f32 (Pack.exact32: kept as one, add for add; clock_add)
    let mut clock = if p.exact32 { p.clock0 as f32 as f64 } else { p.clock0 };
    let dt0 = p.dt;
    let an = (ax0 * ax0 + ay0 * ay0).sqrt();
    // f32 (Pack.exact32): the aim as given, rounded to f32 (the game does not normalise LastHarvestAim: the first ball's
    // aim is its bits, 1 - 1e-7 long); an aim that is not a unit vector (a search's) is normalised first
    let (ax, ay) = if p.exact32 {
        let (ux, uy) = if (an - 1.0).abs() > 1e-6 { (ax0 / an, ay0 / an) } else { (ax0, ay0) };
        (ux as f32 as f64, uy as f32 as f64)
    } else {
        (ax0 / an, ay0 / an)
    };
    let nw = p.nw;
    // the Gatherer's Hut workers a town tick can send out (Pack.huts): worker nw + q is hut q's, after the crew. Without a
    // tick (and without a trace's hut_frames) none goes out, and nothing here is sized for them
    let huts: &[HutShot] = if p.tick.is_some() || !sc.hut_frames.is_empty() { &p.huts } else { &[] };
    let nwt = nw + huts.len();
    let w_fast = |wi: usize, c: usize| if wi < nw { p.w_fast[wi * 5 + c] } else { huts[wi - nw].fast[c] };
    let w_mast = |wi: usize, c: usize| if wi < nw { p.w_mast[wi * 5 + c] } else { huts[wi - nw].mast[c] };
    let w_pierce = |wi: usize, c: usize| if wi < nw { p.w_pierce[wi * 5 + c] } else { huts[wi - nw].pierce[c] };
    let w_build = |wi: usize| if wi < nw { p.w_build[wi] } else { huts[wi - nw].build };
    let w_pierceb = |wi: usize| if wi < nw { p.w_pierceb[wi] } else { huts[wi - nw].pierceb };
    let w_pick = |wi: usize| if wi < nw { p.w_pick[wi] } else { huts[wi - nw].pick };
    let mut hut_out: Vec<f64> = vec![f64::NAN; huts.len()];   // when each hut's worker went out (NaN: not yet)
    let mut fired: Vec<usize> = Vec::new();
    let hut_frames = &sc.hut_frames;
    let mut hf_i = 0usize;
    // Pack.wedge: per worker its current run of short legs (last position, legs, a wall in it, the buildings hit)
    let mut wedge: Vec<i32> = if p.wedge { vec![0; n] } else { Vec::new() };
    let mut w_last: Vec<(f64, f64)> = if p.wedge { vec![(f64::NAN, f64::NAN); nwt] } else { Vec::new() };
    let mut w_len: Vec<usize> = if p.wedge { vec![0; nwt] } else { Vec::new() };
    let mut w_wall: Vec<bool> = if p.wedge { vec![false; nwt] } else { Vec::new() };
    let mut w_hit: Vec<Vec<(i32, f64)>> = if p.wedge { vec![Vec::new(); nwt] } else { Vec::new() };
    let mut w_v0: Vec<f64> = if p.wedge { vec![0.0; nwt] } else { Vec::new() };
    let mut slow: Vec<f64> = if p.wedge { vec![0.0; n] } else { Vec::new() };
    let mast_n = &mut sc.mast_n;
    mast_n.clear();
    mast_n.resize(nwt * 5, 0);
    let (bx, by, bdx, bdy, bsp, bflag, bw, btouch) =
        (&mut sc.bx, &mut sc.by, &mut sc.bdx, &mut sc.bdy, &mut sc.bsp, &mut sc.bflag, &mut sc.bw, &mut sc.btouch);
    let (bfree, bextra, bwin, bslow) = (&mut sc.bfree, &mut sc.bextra, &mut sc.bwin, &mut sc.bslow);
    bfree.clear();
    bextra.clear();
    bwin.clear();
    bslow.clear();
    // the flight cast (free_flight): off where a step does more than move and hit, or a building's collider can come
    // back (the town tick's regrowth), or every step is wanted (a memory trace's log)
    // With the town tick (Pack.tick) the cast stays on: a tick that makes a collider or a stocked wheat field appear
    // (regrowth) casts every worker's flight again from where it is (a vanishing one only makes the cast short).
    let fly = sc.log.is_none() && !sc.no_fly;
    // fixed frame times and nobody looking at positions in between: a ball in flight is left alone until the pass its
    // flight ends (bdue), then moved there in one go by the same per-pass additions (blast: the passes it has moved)
    let lazy = fly && p.tick.is_none() && !trace && p.jit == 0.0 && p.fdbl == 0.0 && p.ftri == 0.0 && sc.frames.is_empty() && !sc.no_lazy;
    let (mut bdue, mut blast): (Vec<u64>, Vec<u64>) = (Vec::new(), Vec::new());
    let (mut pass_no, mut min_due) = (0u64, 0u64);
    let wheat = &mut sc.wheat;
    wheat.clear();
    wheat.extend((0..n).filter(|&i| kind[i] == 3));
    let wlive = &mut sc.wlive;
    wlive.clear();
    for ci in 0..(gw * gh) as usize {
        wlive.push(p.w_idx[p.w_off[ci]..p.w_off[ci + 1]].iter().filter(|&&i| held[i] > 0).count() as u16);
    }
    bx.clear();
    by.clear();
    bdx.clear();
    bdy.clear();
    bsp.clear();
    bflag.clear();
    bw.clear();
    btouch.clear();
    let now = &mut sc.now;
    let mut ends = vec![0.0f64; nwt];
    let mut wb = vec![0i32; nwt];
    let mut wt = vec![0i32; nwt * 5];
    let mut paths: Option<Vec<Vec<[f64; 3]>>> = if trace { Some(vec![Vec::new(); nwt]) } else { None };
    let mut t = 0.0f64;
    let mut nxt = 0usize;
    let mut last = -999.0f64;
    // the game's own launch clock (Params.pt0): TimeMgr._physicsTime in f32, each pass added as the game adds it
    let mut pt32: f32 = p.pt0.unwrap_or(0.0) as f32;
    let mut last32: f32 = -999.0;
    let bt = p.bottom_top;
    let frames = &sc.frames;
    let rolls = &sc.rolls;
    let launch_frames = &sc.launch_frames;
    let log = &mut sc.log;
    let alive_force = &sc.alive_force;
    let end_frame = sc.end_frame;
    let mut af_i = 0usize;
    let mut forced: Vec<i32> = if alive_force.is_empty() { Vec::new() } else { vec![-1; n] };
    // alive_force: the frame of the replay's own last take from a building (a K line can lag that take by a frame or
    // two: the game's held is read mid-frame); for FORCE_LAG frames after it the K lines do not overwrite its stock
    const FORCE_LAG: usize = 10;
    // and longer before they may put a stone back: a torn sample (the reader read for up to 86 frames of r0413 while the
    // game moved on) shows the stock before the replay's own take, so a higher K value would bring the stone back.
    // A K line that itself rose in a clean sample (alive_force's fourth value) is another matter: that is the tile
    // regrowing. While the lag holds the replay's own count, the regrown units are added to that count (the K line's
    // total may still miss a take the replay has already made: a Grand Tree at 3 of whose wood the replay took one a
    // frame before the game regrows to 4 in the K line, 3 in the replay). Without it a tile emptied and regrown inside
    // the 48 frames stayed empty in the replay, and a worker flew through where the game's bounced (8 Dec,
    // n-20261208-0457 worker 8's 13th bounce: Grand Tree #921 regrew 7.08 s in, in the game and in the engine's own town
    // tick alike; at 25 Hz the 48 frames are 1.9 s)
    const FORCE_RAISE_LAG: usize = 48;
    let mut own_take: Vec<usize> = if alive_force.is_empty() { Vec::new() } else { vec![usize::MAX; n] };
    let mut fi = 0usize;
    if p.exact32 && launch_frames.first() == Some(&0) {
        clock -= frames.first().copied().unwrap_or(0.0); // the frame before the replay's first one
    }
    let mut roll_i = 0usize;
    let mut urng = sc.unity_rng.map(UnityRand::new);
    let walls = !p.wl.is_empty();
    // Pack.tick: the town ticks on the world clock (towntick.rs) before the frame's movement (WorldTimeMgr.Update runs
    // before TimeMgr.MyUpdate, whose fixed updaters move the balls)
    let mut ttook: Vec<i32> = Vec::new();
    let mut regrown: Vec<i32> = Vec::new();
    let mut ticks = 0i32;
    let mut ttimer: Vec<i32> = Vec::new();
    let mut wclock = crate::towntick::WorldClock::new(0.0, dt0);
    if let Some(tp) = p.tick.as_deref() {
        ttook = vec![0; n];
        regrown = vec![0; n];
        ttimer = tp.timer.clone();
        let phase = sc.tick_phase.or(tp.phase).unwrap_or_else(|| seed_tick_phase(seed));
        wclock = crate::towntick::WorldClock::new(phase, tp.prev_dt);
    }
    // TickPack.pre_ticks: the town seconds before the launch that the run plays first (a Gatherer's Hut goes out in
    // them). pre_left: the frames of them still to come; pre_done: their ticks made so far
    let pre_ticks = p.tick.as_deref().map(|tp| tp.pre_ticks.max(0)).unwrap_or(0);
    let mut pre_left: i64 = if pre_ticks > 0 { ((pre_ticks as f64 / dt0).round() as i64).max(1) } else { 0 };
    let mut pre_done = 0i32;
    if pre_left > 0 {
        t = -(pre_left as f64) * dt0;
        // NumBouncesThisHarvest is reset only at a launch: the harvest before used up the limits (a Gold Mine's paying
        // hits, the Haunted House's and the Monastery's), as a hut's own run counts them (gatherer::limits_b0)
        for i in 0..n {
            if (1..=3).contains(&p.eff[i]) && bounces[i] < p.el[i] {
                bounces[i] = p.el[i];
            }
        }
    }
    // a ball leaves every per-ball list (the lazy lists only when they are kept)
    macro_rules! drop_ball {
        ($k:expr) => {{
            let k_ = $k;
            bx.remove(k_);
            by.remove(k_);
            bdx.remove(k_);
            bdy.remove(k_);
            bsp.remove(k_);
            bflag.remove(k_);
            bw.remove(k_);
            btouch.remove(k_);
            bfree.remove(k_);
            bextra.remove(k_);
            bwin.remove(k_);
            bslow.remove(k_);
            if lazy {
                bdue.remove(k_);
                blast.remove(k_);
            }
        }};
    }
    loop {
        let pre = pre_left > 0;
        // TimeMgr.MyUpdate: the frame's own delta (the game's when a memory trace gives it); a frame of at least the
        // fixed step runs min(3, floor(frame / step)) fixed updates of frame / n each (audit #4)
        let mut dt = dt0;
        if pre {
            // before the launch: the pack's frame time as it is (no recorded frame, no draw from the frame stream)
        } else if fi < frames.len() {
            dt = frames[fi];
            fi += 1;
            if !forced.is_empty() {
                while af_i < alive_force.len() && alive_force[af_i].0 < fi {
                    let (_, j, a, rose) = alive_force[af_i];
                    if j < n {
                        forced[j] = a;
                        if rose > 0 && own_take[j] != usize::MAX && fi <= own_take[j] + FORCE_RAISE_LAG {
                            // the game's own regrowth inside the lag: onto the replay's own count
                            held[j] += rose;
                            alive[j] = u8::from(held[j] > 0);
                        }
                    }
                    af_i += 1;
                }
                for (j, &u) in forced.iter().enumerate() {
                    let lag = if u > held[j] { FORCE_RAISE_LAG } else { FORCE_LAG };
                    if u >= 0 && !(own_take[j] != usize::MAX && fi <= own_take[j] + lag) {
                        held[j] = u;
                        alive[j] = u8::from(u > 0);
                    }
                }
            }
        } else {
            if jit > 0.0 {
                let z = splitmix(&mut frs);
                dt = dt0 * (1.0 + jit * ((z >> 11) as f64 * 1.1102230246251565e-16 * 2.0 - 1.0));
            }
            if p.fdbl > 0.0 || p.ftri > 0.0 {
                // a missed vsync: the frame lasts two (three) frame times; drawn only when on (recorded frames as given)
                let u = (splitmix(&mut frs) >> 11) as f64 * 1.1102230246251565e-16;
                if u < p.ftri {
                    dt *= 3.0;
                } else if u < p.ftri + p.fdbl {
                    dt *= 2.0;
                }
            }
        }
        if let Some(tp) = p.tick.as_deref() {
            let mut due = wclock.frame(dt);
            if pre {
                // exactly pre_ticks ticks before the launch, whatever the clock's rounding made of the last frame
                due = if pre_left == 1 { pre_ticks - pre_done } else { due.min(pre_ticks - pre_done) };
            }
            for _ in 0..due {
                if pre {
                    if pre_done == pre_ticks - crate::towntick::IN_FLIGHT_TICKS as i32 {
                        // what is taken from here on is still in flight to the tally at the launch, which clears
                        // ResourcesGathered (towntick::IN_FLIGHT_TICKS): it counts in the harvest, the takes before do not
                        took.iter_mut().for_each(|v| *v = 0);
                        ttook.iter_mut().for_each(|v| *v = 0);
                        regrown.iter_mut().for_each(|v| *v = 0);
                        wt.iter_mut().for_each(|v| *v = 0);
                        if let Some(ev) = events.as_deref_mut() {
                            ev.clear();
                        }
                        if let Some(a) = at_log.as_mut() {
                            a.clear();
                        }
                    }
                    pre_done += 1;
                } else {
                    ticks += 1;
                }
                if let Some(lg) = log.as_mut() {
                    lg.push(TraceEv { kind: 9, t, w: -1, s: -1, a: if pre { (pre_done - pre_ticks) as f64 } else { ticks as f64 }, b: 0.0 });
                }
                let done_ = &done;
                let mut recast = false;
                crate::towntick::tick(&tp.plan, held, &mut ttimer, true, &|i| done_[i] != 0, &mut |e| match e {
                    crate::towntick::TickEv::Fire { hut } => fired.push(hut),
                    crate::towntick::TickEv::Take { h, tile: j, units: a, left } => {
                        ttook[j] += a;
                        if left <= 0 && (kind[j] == 1 || kind[j] == 2) {
                            alive[j] = 0;
                        }
                        if fly && kind[j] == 3 && left <= 0 && a > 0 {
                            // a wheat field emptied by the town: its cells' live count, as a worker's take does
                            for ci in 0..wlive.len() {
                                if p.w_idx[p.w_off[ci]..p.w_off[ci + 1]].contains(&j) {
                                    wlive[ci] -= 1;
                                }
                            }
                        }
                        if let Some(lg) = log.as_mut() {
                            lg.push(TraceEv { kind: 10, t, w: h as i32, s: j as i32, a: a as f64, b: left as f64 });
                        }
                    }
                    crate::towntick::TickEv::Regrow { tile: j, now } => {
                        regrown[j] += 1;
                        if kind[j] == 1 || kind[j] == 2 {
                            recast |= alive[j] == 0;
                            alive[j] = 1;
                        }
                        if fly && kind[j] == 3 && now == 1 {
                            // a wheat field stocked again: its cells live again, the pickup lists it again
                            for ci in 0..wlive.len() {
                                if p.w_idx[p.w_off[ci]..p.w_off[ci + 1]].contains(&j) {
                                    wlive[ci] += 1;
                                }
                            }
                            if !wheat.contains(&j) {
                                wheat.push(j);
                            }
                            recast = true;
                        }
                        if let Some(lg) = log.as_mut() {
                            lg.push(TraceEv { kind: 11, t, w: -1, s: j as i32, a: now as f64, b: 0.0 });
                        }
                    }
                });
                if recast {
                    for k in 0..bfree.len() {
                        (bfree[k], bextra[k]) = (0.0, -1.0);
                    }
                }
            }
        }
        // ---- a Gatherer's Hut whose timer reached its target on this frame's tick sends its worker out (BuildingInst.
        // AddTaskSecs -> BaseMgr.LaunchIdleLauncher), before the frame's movement: the ball moves in this frame. A
        // memory trace's own hut launches (hut_frames) come in their frames instead
        if !hut_frames.is_empty() {
            fired.clear();
            while hf_i < hut_frames.len() && hut_frames[hf_i].0 < fi {
                if hut_frames[hf_i].1 < huts.len() {
                    fired.push(huts[hut_frames[hf_i].1].i);
                }
                hf_i += 1;
            }
        }
        for hi in fired.drain(..) {
            let Some(q) = huts.iter().position(|h| h.i == hi) else { continue };
            if !hut_out[q].is_nan() {
                continue;   // its worker is out already (one launch a harvest: the timer's target is minutes)
            }
            let h = &huts[q];
            hut_out[q] = t;
            let (hx, hy) = (p.cx[hi], p.cy[hi]);
            bx.push(if p.exact32 { hx as f32 as f64 } else { hx });
            by.push(if p.exact32 { hy as f32 as f64 } else { hy });
            let an = (h.aim[0] * h.aim[0] + h.aim[1] * h.aim[1]).sqrt();
            // the direction as the save holds it (f32: InitWorker takes LauncherAimDir as it is); 64-bit: normalised
            let (hax, hay) = if p.exact32 { (h.aim[0] as f32 as f64, h.aim[1] as f32 as f64) } else { (h.aim[0] / an, h.aim[1] / an) };
            bdx.push(hax);
            bdy.push(hay);
            // CreateWorker: the harvest's own launch speed (the Road Keeper's bonus as it is now)
            bsp.push(if p.exact32 { launch_speed32(town_mult, h.mult) } else { BASE_SPEED * town_mult * h.mult });
            if p.wedge {
                w_v0[nw + q] = *bsp.last().unwrap();
            }
            bflag.push(0);
            bfree.push(0.0);
            bextra.push(-1.0);
            bwin.push(0.0);
            bslow.push(1);
            bdue.push(pass_no);
            blast.push(pass_no);
            min_due = pass_no;
            btouch.push(Vec::new());
            bw.push(nw + q);
            if let Some(ps) = paths.as_mut() {
                ps[nw + q].push([hx, hy, t]);
            }
            if let Some(lg) = log.as_mut() {
                lg.push(TraceEv { kind: 0, t, w: (nw + q) as i32, s: hi as i32, a: *bsp.last().unwrap(), b: 0.0 });
            }
        }
        if pre {
            // a hut's run outside a harvest ends at its length (BallObj.IsWorkerAtHarvestLength, checked every frame)
            let mut k = 0usize;
            while k < bx.len() {
                let wi = bw[k];
                if wi >= nw && t - hut_out[wi - nw] >= huts[wi - nw].len {
                    ends[wi] = -t.abs() - 1e-9;
                    drop_ball!(k);
                } else {
                    k += 1;
                }
            }
        }
        let npass = if dt >= FIXED_STEP { ((dt / FIXED_STEP).floor() as i64).min(MAX_PASSES) } else { 1 };
        let pdt = dt / npass as f64;
        let launch = if pre {
            false
        } else if nxt < launch_frames.len() && launch_frames[nxt] < frames.len() {
            fi > launch_frames[nxt]
        } else if p.pt0.is_some() {
            pt32 - last32 >= LAUNCH_GAP as f32
        } else {
            t - last >= LAUNCH_GAP
        };
        if nxt < nw && launch {
            bx.push(if p.exact32 { lx as f32 as f64 } else { lx });
            by.push(if p.exact32 { p.ly as f32 as f64 } else { p.ly });
            bdx.push(ax);
            bdy.push(ay);
            bsp.push(if !rk_on {
                p.w_speed[nxt]
            } else if p.exact32 {
                launch_speed32(town_mult, p.w_mult[nxt])
            } else {
                BASE_SPEED * town_mult * p.w_mult[nxt]
            });
            if p.wedge {
                w_v0[nxt] = *bsp.last().unwrap();
            }
            bflag.push(0);
            bfree.push(0.0);
            bextra.push(-1.0);
            bwin.push(0.0);
            bslow.push(1);
            bdue.push(pass_no);
            blast.push(pass_no);
            min_due = pass_no;
            btouch.push(Vec::new());
            bw.push(nxt);
            if let Some(ps) = paths.as_mut() {
                ps[nxt].push([lx, p.ly, t]);
            }
            if let Some(lg) = log.as_mut() {
                lg.push(TraceEv { kind: 0, t, w: nxt as i32, s: -1, a: *bsp.last().unwrap(), b: 0.0 });
            }
            last = t;
            last32 = pt32;
            nxt += 1;
        }
        for _pass in 0..npass {
            if lazy {
                pass_no += 1;
                if min_due >= pass_no {
                    continue;
                }
            } else if fly {
                let m = bx.len();
                let (bx, by, bdx, bdy) = (&mut bx[..m], &mut by[..m], &bdx[..m], &bdy[..m]);
                let (bsp, bfree, bslow) = (&bsp[..m], &mut bfree[..m], &mut bslow[..m]);
                let mut slow_n = 0u32;
                if p.exact32 {
                    // MoveBalls: the step in f32, per component aim x dist + pos (as the slow path's tx_, ty_)
                    let pdt = pdt as f32;
                    for k in 0..m {
                        let d = (bsp[k] as f32) * pdt;
                        let f = (d as f64) < bfree[k];
                        let a = if f { d } else { 0.0 };
                        bx[k] = ((bdx[k] as f32) * a + bx[k] as f32) as f64;
                        by[k] = ((bdy[k] as f32) * a + by[k] as f32) as f64;
                        bfree[k] -= a as f64;
                        bslow[k] = !f as u8;
                        slow_n += !f as u32;
                    }
                } else {
                    for k in 0..m {
                        let d = bsp[k] * pdt;
                        let f = d < bfree[k];
                        let a = if f { d } else { 0.0 };
                        bx[k] += bdx[k] * a;
                        by[k] += bdy[k] * a;
                        bfree[k] -= a;
                        bslow[k] = !f as u8;
                        slow_n += !f as u32;
                    }
                }
                if slow_n == 0 {
                    continue;
                }
            }
            let mut k = 0usize;
            while k < bx.len() {
                if lazy {
                    if bdue[k] >= pass_no {
                        k += 1;
                        continue;
                    }
                    let steps = pass_no - 1 - blast[k];
                    if steps > 0 {
                        if p.exact32 {
                            let d = (bsp[k] as f32) * (pdt as f32);
                            let (cx, cy) = ((bdx[k] as f32) * d, (bdy[k] as f32) * d);
                            let (mut x, mut y) = (bx[k] as f32, by[k] as f32);
                            for _ in 0..steps {
                                x += cx;
                                y += cy;
                            }
                            (bx[k], by[k]) = (x as f64, y as f64);
                            bfree[k] -= steps as f64 * d as f64;
                        } else {
                            let d = bsp[k] * pdt;
                            let (cx, cy) = (bdx[k] * d, bdy[k] * d);
                            let (mut x, mut y) = (bx[k], by[k]);
                            for _ in 0..steps {
                                x += cx;
                                y += cy;
                            }
                            (bx[k], by[k]) = (x, y);
                            bfree[k] -= steps as f64 * d;
                        }
                    }
                } else if fly && bslow[k] == 0 {
                    k += 1;
                    continue;
                }
                let wi = bw[k];
                let mut dist = if p.exact32 { ((bsp[k] as f32) * (pdt as f32)) as f64 } else { bsp[k] * pdt };
                let mut sub = 0;
                let mut removed = false;
                while dist > 0.0 && sub < MAX_SUBSTEPS {
                    let (x, y, dx, dy) = (bx[k], by[k], bdx[k], bdy[k]);
                    let step = dist;
                    let (tx_, ty_) = if p.exact32 {
                        // MoveBalls: aim x dist + pos, per component, in f32
                        (((dx as f32) * (dist as f32) + x as f32) as f64, ((dy as f32) * (dist as f32) + y as f32) as f64)
                    } else {
                        (x + dx * dist, y + dy * dist)
                    };
                    // ---- raycast (grid DDA)
                    let mut hit_s = EMPTY;
                    let (mut th, mut hnx, mut hny) = (0.0f64, 0.0f64, 0.0f64);
                    // what was hit, for the f32 cast (Pack.exact32): 1 a box face at coordinate hface (normal hnx, hny),
                    // 2 the circle of building hcirc
                    let (mut hkind, mut hface, mut hcirc) = (0u8, 0.0f64, 0usize);
                    // a rotated building's f32 edge for that face (Pack.redge), else None
                    let mut hedge: Option<[f32; 4]> = None;
                    // the flight cast: a step that ends before anything its ray could hit needs no ray
                    let mut flying = false;
                    if fly {
                        let mut ray = bfree[k] + bextra[k];
                        if ray < 0.0 {
                            let wheat_at;
                            (ray, wheat_at) = free_flight(p, alive, wlive, x, y, dx, dy, step, &mut seen);
                            let free = if btouch[k].is_empty() && wheat_at < ray { wheat_at } else if btouch[k].is_empty() { ray } else { 0.0 };
                            bfree[k] = free;
                            bextra[k] = ray - free;
                            bwin[k] = 0.0;
                            if step < free {
                                bx[k] = tx_;
                                by[k] = ty_;
                                bfree[k] -= step;
                                break;
                            }
                        }
                        flying = dist < ray;
                        if !flying {
                            (bfree[k], bextra[k]) = (0.0, -1.0); // cast again after this step
                        }
                    }
                    let (cx0, cy0) = (ifloor(x / TILE + 0.5), ifloor(y / TILE + 0.5));
                    let (mut cx, mut cy) = (cx0, cy0);
                    let (sx, mut tmx, tdx): (i64, f64, f64);
                    if flying {
                        (sx, tmx, tdx) = (0, 0.0, 0.0);
                    } else if dx > 0.0 {
                        sx = 1;
                        tmx = ((cx as f64 + 0.5) * TILE - x) / dx;
                        tdx = TILE / dx;
                    } else if dx < 0.0 {
                        sx = -1;
                        tmx = ((cx as f64 - 0.5) * TILE - x) / dx;
                        tdx = -TILE / dx;
                    } else {
                        sx = 0;
                        tmx = 1e300;
                        tdx = 1e300;
                    }
                    let (sy, mut tmy, tdy): (i64, f64, f64);
                    if flying {
                        (sy, tmy, tdy) = (0, 0.0, 0.0);
                    } else if dy > 0.0 {
                        sy = 1;
                        tmy = ((cy as f64 + 0.5) * TILE - y) / dy;
                        tdy = TILE / dy;
                    } else if dy < 0.0 {
                        sy = -1;
                        tmy = ((cy as f64 - 0.5) * TILE - y) / dy;
                        tdy = -TILE / dy;
                    } else {
                        sy = 0;
                        tmy = 1e300;
                        tdy = 1e300;
                    }
                    let mut t_in = 0.0f64;
                    let mut axis = 0;
                    let mut first = true;
                    // (an origin exactly on the floor's face counts as inside it, as on a board wall's (wall_hit): Box2D's
                    // RayCast finds no entry face from a point on the face (numerator 0) and TestPoint calls it inside)
                    let skipb = y <= bt;
                    // Physics2DSettings.m_QueriesStartInColliders = false: the ray ignores, for its whole length, the
                    // building its origin is inside (after a pierce, or the skin at a concave corner), not just the start
                    // cell (audit #1); a circle does this through tt >= 0
                    let mut near_wall = false;
                    let mut skip: i32 = -1000;
                    // and the box whose footprint holds the origin's cell while another building has the cell
                    // (Pack.cred): the origin is inside both colliders, and Box2D ignores both
                    let mut skip2: i32 = -1000;
                    if !flying {
                        let (gx, gy) = (cx - gx0, cy - gy0);
                        if gx >= 0 && gx < gw && gy >= 0 && gy < gh {
                            let ci0 = (gy * gw + gx) as usize;
                            let s0 = grid[ci0];
                            if s0 >= 0 && kind[s0 as usize] != 2 && hull_of(p, s0 as usize).is_none() {
                                skip = s0;
                                if alive[s0 as usize] != 0 {
                                    if let Some(lg) = log.as_mut() {
                                        lg.push(TraceEv { kind: 7, t, w: wi as i32, s: s0, a: x, b: y });
                                    }
                                }
                            }
                            if !p.cred.is_empty() && p.cred[ci0] >= 0 {
                                skip2 = p.cred[ci0];
                            }
                        }
                    }
                    while !flying && t_in <= dist {
                        let gx = cx - gx0;
                        let gy = cy - gy0;
                        let s: i32;
                        let mut o: i32 = -1;
                        // the box that covers this cell while another building has it (Pack.cred), or -1
                        let mut cb: i32 = -1;
                        if gx >= 0 && gx < gw && gy >= 0 && gy < gh {
                            let ci = (gy * gw + gx) as usize;
                            s = grid[ci];
                            o = ovl[ci];
                            if !p.cred.is_empty() {
                                cb = p.cred[ci];
                            }
                            near_wall |= p.wcell[ci] != 0;
                            if let Some(sn) = seen.as_deref_mut() {
                                if sn.ray[ci] == 0 {
                                    sn.ray[ci] = 1;
                                    if s >= 0 {
                                        sn.shape[s as usize] = 1;
                                    }
                                    if o >= 0 {
                                        sn.shape[o as usize] = 1;
                                    }
                                }
                            }
                        } else if walls {
                            near_wall = true;
                            break; // out of the grid: no building beyond, the walls are boxes (tested below)
                        } else {
                            s = WALL;
                        }
                        let mut found = false;
                        let t_out = if tmx < tmy { tmx } else { tmy };
                        // the cell box's face the ray came in by, in f32 as the game's collider: cell x 1.125 -+ 0.5625
                        macro_rules! cell_face {
                            () => {{
                                const T32: f32 = TILE as f32;
                                const H32: f32 = (TILE / 2.0) as f32;
                                if axis == 1 {
                                    hnx = -(sx as f64);
                                    hny = 0.0;
                                    hface = ((cx as f32) * T32 - (sx as f32) * H32) as f64;
                                } else {
                                    hnx = 0.0;
                                    hny = -(sy as f64);
                                    hface = ((cy as f32) * T32 - (sy as f32) * H32) as f64;
                                }
                                hkind = 1;
                                hedge = if p.exact32 && !p.redge.is_empty() {
                                    let face = if axis == 1 { if sx > 0 { 0 } else { 1 } } else if sy > 0 { 2 } else { 3 };
                                    p.redge.get(&(cx, cy, face)).copied()
                                } else {
                                    None
                                };
                            }};
                        }
                        let own = s != EMPTY && s != skip && s != skip2 && (s < 0 || alive[s as usize] != 0);
                        if own {
                            if s >= 0 && kind[s as usize] == 2 {
                                let su = s as usize;
                                let ox = x - p.cx[su];
                                let oy = y - p.cy[su];
                                let r = p.cr[su];
                                let bq = ox * dx + oy * dy;
                                let cq = ox * ox + oy * oy - r * r;
                                let disc = bq * bq - cq;
                                if disc >= 0.0 {
                                    let tt = -bq - disc.sqrt();
                                    if tt >= 0.0 && tt >= t_in - 1e-9 && tt <= t_out && tt <= dist {
                                        hit_s = s;
                                        th = tt;
                                        hnx = (x + dx * tt - p.cx[su]) / r;
                                        hny = (y + dy * tt - p.cy[su]) / r;
                                        hkind = 2;
                                        hcirc = su;
                                        hedge = None;
                                        found = true;
                                    }
                                }
                            } else if let Some((tt, (qnx, qny), e)) = if s >= 0 {
                                hull_of(p, s as usize).and_then(|hl| hull_hit(hl, x, y, dx, dy, dist, p.exact32, t_out))
                            } else {
                                None
                            } {
                                // a HULLS shape (the Wishing Well's hexagon): its own edge, in any of its cells
                                hit_s = s;
                                th = tt;
                                hnx = qnx;
                                hny = qny;
                                hkind = 1;
                                hedge = Some(e);
                                found = true;
                            } else if s >= 0 && hull_of(p, s as usize).is_some() {
                                // the ray passes this cell of a HULLS building outside its shape
                            } else if !first {
                                hit_s = credit_of(p, s, cx, cy, axis, sx, sy);
                                th = t_in;
                                cell_face!();
                                found = true;
                            }
                        }
                        // The covering box is its own collider: when the ray did not start inside it, it stops the ray
                        // where the ray comes into its footprint, also when the cell's own building does not (the ray
                        // started inside that one, or it is an emptied tile, or the ray passes outside its HULLS
                        // shape). 8 Dec 04:57, 39.2 s: a pierce through Granite Slab #156 left the ball inside the
                        // Clinic #13; the game bounced on the top face of the Exorcist #302's box, which reaches into
                        // the Clinic's cell (21,9), and the run flew on to the Lab below
                        if !found && !first && cb >= 0 && cb != skip && cb != skip2 && alive[cb as usize] != 0 {
                            let (qx, qy) = if axis == 1 { (cx - sx - gx0, cy - gy0) } else { (cx - gx0, cy - sy - gy0) };
                            let from_box = qx >= 0 && qx < gw && qy >= 0 && qy < gh && {
                                let q = (qy * gw + qx) as usize;
                                grid[q] == cb || p.cred[q] == cb
                            };
                            if !from_box {
                                hit_s = cb;
                                th = t_in;
                                cell_face!();
                                found = true;
                            }
                        }
                        if o >= 0 && o != s && alive[o as usize] != 0 {
                            // a circle reaching into this cell from outside its footprint
                            let ou = o as usize;
                            let ox = x - p.cx[ou];
                            let oy = y - p.cy[ou];
                            let r = p.cr[ou];
                            let bq = ox * dx + oy * dy;
                            let cq = ox * ox + oy * oy - r * r;
                            let disc = bq * bq - cq;
                            if disc >= 0.0 {
                                let tt = -bq - disc.sqrt();
                                if tt >= 0.0 && tt >= t_in - 1e-9 && tt <= t_out && tt <= dist && (!found || tt < th) {
                                    hit_s = o;
                                    th = tt;
                                    hnx = (x + dx * tt - p.cx[ou]) / r;
                                    hny = (y + dy * tt - p.cy[ou]) / r;
                                    hkind = 2;
                                    hcirc = ou;
                                    hedge = None;
                                    found = true;
                                }
                            }
                        }
                        if found {
                            break;
                        }
                        first = false;
                        if tmx < tmy {
                            t_in = tmx;
                            tmx += tdx;
                            cx += sx;
                            axis = 1;
                        } else {
                            t_in = tmy;
                            tmy += tdy;
                            cy += sy;
                            axis = 2;
                        }
                    }
                    // ---- the other pieces of a split polygon building the ray starts in (piece_hit): only the piece
                    // holding the origin is skipped, the grid walk above skipped the whole building
                    if !flying && skip >= 0 && alive[skip as usize] != 0 {
                        if let Some(pcs) = p.poly[skip as usize].as_deref() {
                            if let Some((tq, fq, e, (qnx, qny))) = piece_hit(pcs, x, y, dx, dy, dist, p.exact32) {
                                let first = if hit_s == EMPTY {
                                    true
                                } else if p.exact32 {
                                    let fh = frac32(p, x, y, dx, dy, dist, hkind, hface, hcirc, hnx, hny, hedge)
                                        .map(|h| h.0)
                                        .unwrap_or((th / dist) as f32);
                                    fq < fh
                                } else {
                                    tq < th
                                };
                                if first {
                                    hit_s = skip;
                                    th = tq;
                                    hnx = qnx;
                                    hny = qny;
                                    hkind = 1;
                                    hface = 0.0;
                                    hedge = Some(e);
                                }
                            }
                        }
                    }
                    // ---- the scene's wall boxes (audit #3)
                    if walls && near_wall {
                        if let Some((tw, wx, wy, wf)) = wall_hit(&p.wl, x, y, dx, dy, dist) {
                            let (wx, wy) = if p.exact32 { wall_normal32(wx, wy, wf) } else { (wx, wy) };
                            let first = if p.exact32 && hit_s != EMPTY {
                                before32(p, x, y, dx, dy, dist, tw, wf, wx, wy, th, hkind, hface, hcirc, hnx, hny, hedge)
                            } else {
                                hit_s == EMPTY || tw < th
                            };
                            if first {
                                hit_s = WALL;
                                th = tw;
                                hnx = wx;
                                hny = wy;
                                hkind = 1;
                                hface = wf;
                                hedge = None;
                            }
                        }
                    }
                    // ---- the bottom wall: the plane y = bt, unless the ray starts below it (inside the collider)
                    if !flying && !skipb && dy < 0.0 {
                        let tb = (bt - y) / dy;
                        let first = if p.exact32 && hit_s != EMPTY && tb <= dist {
                            before32(p, x, y, dx, dy, dist, tb, bt, 0.0, 1.0, th, hkind, hface, hcirc, hnx, hny, hedge)
                        } else {
                            hit_s == EMPTY || tb < th
                        };
                        if tb <= dist && first {
                            hit_s = BOTTOM;
                            th = tb;
                            hnx = 0.0;
                            hny = 1.0;
                            hkind = 1;
                            hface = bt;
                            hedge = None;
                        }
                    }
                    // ---- hit handling
                    let (nx_, ny_);
                    let mut home = false;
                    if hit_s == EMPTY {
                        nx_ = tx_;
                        ny_ = ty_;
                        dist = 0.0;
                    } else {
                        let s = hit_s;
                        let mut bounce = true;
                        if s < 0 {
                            wallb += 1;
                        } else {
                            let su = s as usize;
                            if let Some(lg) = log.as_mut() {
                                lg.push(TraceEv { kind: 1, t, w: wi as i32, s, a: 0.0, b: 0.0 });
                            }
                            let rc = res[su];
                            if rc != 0 {
                                if held[su] > 0 {
                                    let ri = wi * 5 + rc as usize;
                                    let mut amt = w_fast(wi, rc as usize);
                                    if amt > held[su] {
                                        amt = held[su];
                                    }
                                    held[su] -= amt;
                                    took[su] += amt;
                                    if let Some(ev) = events.as_deref_mut() {
                                        ev.push((t, wi, s, 1, amt as f64));
                                    }
                                    if let Some(lg) = log.as_mut() {
                                        lg.push(TraceEv { kind: 4, t, w: wi as i32, s, a: amt as f64, b: (wb[wi] + 1) as f64 });
                                    }
                                    wt[ri] += amt;
                                    let ml = w_mast(wi, rc as usize);
                                    if ml != 0 && !p.mini && !pre && mast_n[ri] < MASTER_MAX {
                                        mast_n[ri] += 1;
                                        clock = clock_add(clock, MASTER_SECS * ml as f64, p.exact32);
                                        clock_draws(&mut urng);
                                    }
                                    if !own_take.is_empty() {
                                        own_take[su] = fi;
                                    }
                                    if held[su] <= 0 {
                                        alive[su] = 0;
                                    }
                                }
                                // WorkerHitBuilding -> BuildingObj.OnHit -> GetHitByWorker after the harvest: a tile being
                                // upgraded (or a scaffold) takes 1 + Builder points on every hit, pierced ones too (audit #10)
                                if bst[su] != 0 {
                                    let mut add = w_build(wi);
                                    if add > need[su] {
                                        add = need[su];
                                    }
                                    need[su] -= add;
                                    if t <= bp_cut {
                                        bp[su] += add;
                                    }
                                    if let Some(ev) = events.as_deref_mut() {
                                        ev.push((t, wi, s, 2, add as f64));
                                    }
                                    if need[su] <= 0 {
                                        bst[su] = 0;
                                        done[su] = 1;
                                        if let Some(lg) = log.as_mut() {
                                            lg.push(TraceEv { kind: 3, t, w: wi as i32, s, a: 0.0, b: 0.0 });
                                        }
                                    }
                                }
                                if w_pierce(wi, rc as usize) != 0 {
                                    bounce = false;
                                }
                            } else {
                                // GetHitByWorker: an upgrade takes its points, then its effect (at the new level once
                                // complete); a scaffold only takes its points and is an ordinary building from the next hit on
                                let st = bst[su];
                                if st != 0 {
                                    let mut add = w_build(wi);
                                    if add > need[su] {
                                        add = need[su];
                                    }
                                    need[su] -= add;
                                    if t <= bp_cut {
                                        bp[su] += add;
                                    }
                                    if let Some(ev) = events.as_deref_mut() {
                                        ev.push((t, wi, s, 2, add as f64));
                                    }
                                    if need[su] <= 0 {
                                        bst[su] = 0;
                                        done[su] = 1;
                                        if let Some(lg) = log.as_mut() {
                                            lg.push(TraceEv { kind: 3, t, w: wi as i32, s, a: 0.0, b: 0.0 });
                                        }
                                        if p.rk1[su] != 0.0 {
                                            town_mult += p.rk1[su];
                                            rk_on = true;
                                        }
                                    }
                                }
                                let d = done[su] != 0;
                                let (e, ea_, el_, ex_) =
                                    if d {
                                        (p.eff1[su], p.ea1[su], p.el1[su], p.ex1[su])
                                    } else {
                                        (p.eff[su], p.ea[su], p.el[su], p.ex[su])
                                    };
                                if e != 0 && st != 1 {
                                    if e == 1 {
                                        if bounces[su] < el_ {
                                            let mut mean_g: Option<f64> = None;
                                            let g = if roll_i < rolls.len() {
                                                // the game's own roll (Unity's global generator is never seeded: a memory
                                                // trace records each result instead)
                                                roll_i += 1;
                                                rolls[roll_i - 1]
                                            } else if let Some(u) = urng.as_mut() {
                                                // GetHitByWorker: Random.RandomRangeInt(1, bonus + 1) + Gold Digger
                                                u.range_int(1, ea_.trunc() as i32 + 1) as i64 + ex_ as i64
                                            } else if p.expected {
                                                let m = ea_.trunc() as i64;
                                                gold_half += m + 1 + 2 * ex_ as i64;
                                                mean_g = Some((m + 1 + 2 * ex_ as i64) as f64 / 2.0);
                                                0
                                            } else {
                                                let z = splitmix(&mut rng);
                                                let m = ea_.trunc() as i64 as u64;
                                                1 + (z % m) as i64 + ex_ as i64
                                            };
                                            gold += g;
                                            if let Some(ev) = events.as_deref_mut() {
                                                // with expected gold the hit adds its mean, (1 + bonus) / 2 + Gold Digger, at
                                                // the end (gold_half): the replay shows that mean on the hit, so its gold
                                                // counter climbs to the harvest's total instead of reading 0 (escape, 8 Dec)
                                                ev.push((t, wi, s, 3, mean_g.unwrap_or(g as f64)));
                                            }
                                            if let Some(lg) = log.as_mut() {
                                                lg.push(TraceEv { kind: 6, t, w: wi as i32, s, a: g as f64, b: 0.0 });
                                            }
                                        }
                                    } else if e == 2 {
                                        if bounces[su] < el_ {
                                            // BuildingInst.GetHitByWorker: BallSpeed = (bonus x 0.01f + 1f) x BallSpeed
                                            bsp[k] = if p.exact32 {
                                                (mult32(ea_) * bsp[k] as f32) as f64
                                            } else {
                                                bsp[k] * ea_
                                            };
                                        }
                                    } else if e == 3 {
                                        if bounces[su] < el_ && !p.mini && !pre {
                                            clock = clock_add(clock, ea_, p.exact32);
                                            if ea_ != 0.0 {
                                                clock_draws(&mut urng);
                                            }
                                        }
                                    } else {
                                        let a_ = ea_.trunc() as i32;
                                        for q in p.f_off[su]..p.f_off[su + 1] {
                                            let j = p.f_tg[q];
                                            if bst[j] != 0 {
                                                let add = if a_ < need[j] { a_ } else { need[j] };
                                                need[j] -= add;
                                                if t <= bp_cut {
                                                    bp[j] += add;
                                                }
                                                if let Some(ev) = events.as_deref_mut() {
                                                    ev.push((t, wi, j as i32, 2, add as f64));
                                                }
                                                if let Some(lg) = log.as_mut() {
                                                    lg.push(TraceEv { kind: 5, t, w: wi as i32, s, a: j as f64, b: add as f64 });
                                                }
                                                if need[j] <= 0 {
                                                    bst[j] = 0;
                                                    done[j] = 1;
                                                    if let Some(lg) = log.as_mut() {
                                                        let w = wi as i32;
                                                        lg.push(TraceEv { kind: 3, t, w, s: j as i32, a: 0.0, b: 0.0 });
                                                    }
                                                    if p.rk1[j] != 0.0 {
                                                        town_mult += p.rk1[j];
                                                        rk_on = true;
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                            // kPierceBuildings: no bounce on a building that is not a resource (audit #11)
                            if rc == 0 && w_pierceb(wi) != 0 {
                                bounce = false;
                            }
                            bounces[su] += 1;
                            // (a hut's worker out during a harvest bounces on its own hut like on any building: MoveBalls
                            // and WorkerHitBuilding skip the going-home rule while BaseMgr.CurState is kBounceWorkers)
                            if s == p.own || (pre && wi >= nw && su == huts[wi - nw].i) {
                                home = true;
                            }
                        }
                        // BallObj.NumBounces counts real bounces only, not pierced hits (audit #7)
                        if bounce {
                            wb[wi] += 1;
                        }
                        if !bounce {
                            nx_ = tx_;
                            ny_ = ty_;
                            dist = 0.0;
                        } else if p.exact32 {
                            let (nx3, ny3, rx3, ry3, d3) = exact_bounce(p, x, y, dx, dy, dist, th, hkind, hface, hcirc, hnx, hny, hedge);
                            bdx[k] = rx3;
                            bdy[k] = ry3;
                            nx_ = nx3;
                            ny_ = ny3;
                            dist = d3;
                            let sp = (bsp[k] as f32) + (ACCEL as f32);
                            bsp[k] = (if sp < MAX_SPEED as f32 { sp } else { MAX_SPEED as f32 }) as f64;
                            bflag[k] = 1;
                        } else {
                            let hx = x + dx * th;
                            let hy = y + dy * th;
                            let d2 = dx * hnx + dy * hny;
                            let mut rx = dx - 2.0 * d2 * hnx;
                            let mut ry = dy - 2.0 * d2 * hny;
                            let rn = (rx * rx + ry * ry).sqrt();
                            rx /= rn;
                            ry /= rn;
                            bdx[k] = rx;
                            bdy[k] = ry;
                            nx_ = hx + rx * SKIN;
                            ny_ = hy + ry * SKIN;
                            let ex_ = nx_ - x;
                            let ey_ = ny_ - y;
                            dist -= (ex_ * ex_ + ey_ * ey_).sqrt();
                            let sp = bsp[k] + ACCEL;
                            bsp[k] = if sp < MAX_SPEED { sp } else { MAX_SPEED };
                            bflag[k] = 1;
                        }
                    }
                    // ---- a mini-harvest worker that bounces on its own hut is removed (WorkerHitBuilding -> RemoveWorker)
                    if home {
                        removed = true;
                        ends[wi] = -t.abs() - 1e-9;
                        if let Some(ps) = paths.as_mut() {
                            ps[wi].push([nx_, ny_, t]);
                        }
                        break;
                    }
                    // ---- bounds: below PlayerY while moving down; the top, left and right lines whatever the direction
                    // (MoveBalls 0x180488CD7..0x180488D45, audit #21)
                    if (bdy[k] < 0.0 && ny_ < p.player_y) || ny_ > p.top || nx_ < p.left || nx_ > p.right {
                        removed = true;
                        ends[wi] = -t.abs() - 1e-9;
                        if let Some(ps) = paths.as_mut() {
                            ps[wi].push([nx_, ny_, t]);
                        }
                        break;
                    }
                    // ---- wheat pickup at the position before this sub-step
                    let (gx, gy) = (cx0 - gx0, cy0 - gy0);
                    let ci: i64 = if gx >= 0 && gx < gw && gy >= 0 && gy < gh { gy * gw + gx } else { -1 };
                    let lo = if ci >= 0 { p.w_off[ci as usize] } else { 0 };
                    let hi = if ci >= 0 { p.w_off[ci as usize + 1] } else { 0 };
                    if ci >= 0 {
                        if let Some(sn) = seen.as_deref_mut() {
                            if sn.pick[ci as usize] == 0 {
                                sn.pick[ci as usize] = 1;
                                for q in lo..hi {
                                    sn.shape[p.w_idx[q]] = 1;
                                }
                            }
                        }
                    }
                    if (lo < hi && (!fly || wlive[ci as usize] != 0)) || !btouch[k].is_empty() {
                        let pr = w_pick(wi);
                        now.clear();
                        for q in lo..hi {
                            let i = p.w_idx[q];
                            if held[i] <= 0 {
                                // BuildingObj.RefreshLayers: an empty field is on kDefault, unseen by the pickup (audit #2)
                                continue;
                            }
                            let qx = if x < p.bx0[i] {
                                p.bx0[i]
                            } else if x > p.bx1[i] {
                                p.bx1[i]
                            } else {
                                x
                            };
                            let qy = if y < p.by0[i] {
                                p.by0[i]
                            } else if y > p.by1[i] {
                                p.by1[i]
                            } else {
                                y
                            };
                            if (x - qx) * (x - qx) + (y - qy) * (y - qy) <= pr * pr {
                                now.push(i);
                            }
                        }
                        for &i in now.iter() {
                            if !btouch[k].contains(&i) || bflag[k] != 0 {
                                bounces[i] += 1; // pickup touches of a field that holds stock (the game counts none)
                                let ri = wi * 5 + 1;
                                let mut amt = w_fast(wi, 1);
                                if amt > held[i] {
                                    amt = held[i];
                                }
                                held[i] -= amt;
                                took[i] += amt;
                                if fly && held[i] <= 0 && amt > 0 {
                                    for ci in 0..wlive.len() {
                                        if p.w_idx[p.w_off[ci]..p.w_off[ci + 1]].contains(&i) {
                                            wlive[ci] -= 1;
                                        }
                                    }
                                }
                                if let Some(ev) = events.as_deref_mut() {
                                    ev.push((t, wi, i as i32, 1, amt as f64));
                                }
                                if let Some(lg) = log.as_mut() {
                                    lg.push(TraceEv { kind: 4, t, w: wi as i32, s: i as i32, a: amt as f64, b: wb[wi] as f64 });
                                }
                                wt[ri] += amt;
                                let ml = w_mast(wi, 1);
                                if ml != 0 && !p.mini && !pre && mast_n[ri] < MASTER_MAX {
                                    mast_n[ri] += 1;
                                    clock = clock_add(clock, MASTER_SECS * ml as f64, p.exact32);
                                    clock_draws(&mut urng);
                                }
                            }
                        }
                        // a bounce re-arms every field the circle touches, not only the first of them: a worker with
                        // a long reach (Long Sickle) touches several at once. 8 Dec 04:57, 71.88 s: worker 12 bounced
                        // three times inside Dense Wheat #680's cell and the game took a unit from it at each bounce
                        // (K lines 9 -> 6 in that frame) and one from #663 beside it; this loop cleared the flag at
                        // the first field taken and gave #680 one unit, 1 wheat short at the end of both traces
                        bflag[k] = 0;
                        btouch[k].clear();
                        btouch[k].extend_from_slice(now);
                    }
                    bx[k] = nx_;
                    by[k] = ny_;
                    if flying {
                        // how much further it can fly without even a wheat lookup
                        let ray = bfree[k] + bextra[k] - step;
                        bwin[k] -= step;
                        let mut free = 0.0;
                        if bwin[k] <= 0.0 && btouch[k].is_empty() {
                            let (enter, leave) = wheat_ahead(p, wheat, held, nx_, ny_, dx, dy, w_pick(wi));
                            if enter > 0.0 {
                                free = enter.min(ray).max(0.0);
                            } else {
                                bwin[k] = leave;
                            }
                        }
                        bfree[k] = free;
                        bextra[k] = ray - free;
                    }
                    if hit_s != EMPTY {
                        if let Some(ps) = paths.as_mut() {
                            ps[wi].push([nx_, ny_, t]);
                        }
                        if let Some(ev) = events.as_deref_mut() {
                            ev.push((t, wi, hit_s, 0, bsp[k]));
                        }
                        if let Some(lg) = log.as_mut() {
                            lg.push(TraceEv { kind: 2, t, w: wi as i32, s: hit_s, a: nx_, b: ny_ });
                            lg.push(TraceEv { kind: 8, t, w: wi as i32, s: hit_s, a: bdx[k], b: bdy[k] });
                        }
                        if let Some(a) = at_log.as_mut() {
                            a.push((t, wi, hit_s, nx_, ny_));
                        }
                        if p.wedge {
                            let (px, py) = w_last[wi];
                            if (nx_ - px).hypot(ny_ - py) < crate::wedge::LEG_MAX {
                                w_len[wi] += 1;
                            } else {
                                wedge_flush(&mut wedge, &mut slow, &w_hit[wi], w_len[wi], w_wall[wi]);
                                w_len[wi] = 1;
                                w_wall[wi] = false;
                                w_hit[wi].clear();
                            }
                            if hit_s < 0 {
                                w_wall[wi] = true;
                            } else {
                                let wt_ = w_v0[wi] / bsp[k];
                                slow[hit_s as usize] += wt_;
                                w_hit[wi].push((hit_s, wt_));
                            }
                            w_last[wi] = (nx_, ny_);
                        }
                    }
                    sub += 1;
                }
                if removed {
                    drop_ball!(k);
                } else {
                    if lazy {
                        // the passes it can fly: while the step is shorter than what is left of the flight
                        let d = if p.exact32 { ((bsp[k] as f32) * (pdt as f32)) as f64 } else { bsp[k] * pdt };
                        let n = if bfree[k] > d { (bfree[k] / d * (1.0 - 1e-9)).floor() as u64 } else { 0 };
                        blast[k] = pass_no;
                        bdue[k] = pass_no + n;
                    }
                    k += 1;
                }
            }
            if lazy {
                min_due = bdue.iter().copied().min().unwrap_or(u64::MAX);
            }
        }
        t += dt;
        if pre {
            pre_left -= 1;
            if pre_left == 0 {
                // the launch (<_LaunchWorkers>d__52, state 0): NumBouncesThisHarvest back to 0 for every building, the
                // Masters' clock adds counted anew, the tally cleared (what was still in flight to it lands after: kept
                // above). ActiveBalls is not cleared: a hut worker out now stays out, by the harvest's rules from here
                t = 0.0;
                bounces.copy_from_slice(&p.b0);
                bp.iter_mut().for_each(|v| *v = 0);
                (gold, gold_half, wallb) = (0, 0, 0);
                mast_n.iter_mut().for_each(|v| *v = 0);
                if let Some(tp) = p.tick.as_deref() {
                    let phase = sc.tick_phase.or(tp.phase).unwrap_or_else(|| seed_tick_phase(seed));
                    wclock = crate::towntick::WorldClock::new(phase, tp.prev_dt);
                }
            }
            continue;
        }
        if p.pt0.is_some() {
            // TimeMgr.MyUpdate: npass passes of dt / npass (f32), each added to _physicsTime (f32)
            let pp = (dt as f32) / (npass as f32);
            for _ in 0..npass {
                pt32 += pp;
            }
        }
        // the game's clock starts in the frame before the first launch (four fixed-dt traces: its last frame is then the
        // trace's to the frame); on recorded launch frames it waits for that one
        if launch_frames.first().map(|&f| fi >= f).unwrap_or(true) {
            // <_LaunchWorkers>d__52: RemainingHarvestSecs = max(0, RemainingHarvestSecs - TimeMgr._gameDeltaTime), in f32;
            // at a long fixed frame (1/25 s, FAST_FRAME_HZ) a 64-bit count could end the harvest a frame off
            clock = if p.exact32 { ((clock as f32) - (dt as f32)).max(0.0) as f64 } else { clock - dt };
        }
        if end_frame.map(|e| fi > e).unwrap_or(clock <= 0.0) {
            for q in 0..bx.len() {
                ends[bw[q]] = t;
                if let Some(ps) = paths.as_mut() {
                    ps[bw[q]].push([bx[q], by[q], t]);
                }
            }
            break;
        }
        if nxt >= nw && bx.is_empty() {
            break;
        }
    }
    sc.at_log = at_log;
    gold += (gold_half + 1) / 2;
    for w in 0..w_len.len() {
        wedge_flush(&mut wedge, &mut slow, &w_hit[w], w_len[w], w_wall[w]);
    }
    sc.unity_draws = urng.map(|u| u.draws).unwrap_or(0);
    // the hut workers that went out, apart from the crew: ends, wb, wt and paths stay the crew's
    let mut hut_runs: Vec<HutRun> = Vec::new();
    for (q, h) in huts.iter().enumerate() {
        if !hut_out[q].is_nan() {
            let w = nw + q;
            hut_runs.push(HutRun { i: h.i, t: hut_out[q], bounces: wb[w], took: [wt[w * 5], wt[w * 5 + 1], wt[w * 5 + 2], wt[w * 5 + 3], wt[w * 5 + 4]], end: ends[w] });
        }
    }
    ends.truncate(nw);
    wb.truncate(nw);
    wt.truncate(nw * 5);
    if let Some(ps) = paths.as_mut() {
        ps.truncate(nw);
    }
    RunResult { bounces, took, bp, gold, wall_bounces: wallb, duration: t, ends, paths, wb, wt, wedge, slow, ttook, regrown, ticks, timer_end: ttimer, huts: hut_runs }
}

/// A run of short legs is a wedge when it is MIN_LEGS long with a wall in it: its building hits go to `wedge` and come
/// out of `slow`.
fn wedge_flush(wedge: &mut [i32], slow: &mut [f64], hits: &[(i32, f64)], legs: usize, wall: bool) {
    if legs >= crate::wedge::MIN_LEGS && wall {
        for &(s, w) in hits {
            wedge[s as usize] += 1;
            slow[s as usize] -= w;
        }
    }
}

// ---------------------------------------------------------------- launches

/// A launch: world x and aim vector (x right, y up).
pub type LaunchXY = (f64, [f64; 2]);

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Dist {
    Uniform,
    Normal,
}
impl Dist {
    pub fn parse(s: &str) -> Option<Dist> {
        match s {
            "uniform" => Some(Dist::Uniform),
            "normal" => Some(Dist::Normal),
            _ => None,
        }
    }
    pub fn as_str(self) -> &'static str {
        match self {
            Dist::Uniform => "uniform",
            Dist::Normal => "normal",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct AimSpec {
    pub deg: f64,
    pub x: f64,
    pub dist: Dist,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AimMode {
    Human,
    Scripted,
}
impl AimMode {
    pub fn parse(s: &str) -> Option<AimMode> {
        match s {
            "human" => Some(AimMode::Human),
            "scripted" => Some(AimMode::Scripted),
            _ => None,
        }
    }
    pub fn as_str(self) -> &'static str {
        match self {
            AimMode::Human => "human",
            AimMode::Scripted => "scripted",
        }
    }
    pub fn spec(self) -> AimSpec {
        match self {
            // save-written launches land exactly (SCRIPTED_AIM_DEG: memory traces of 3 Dec)
            AimMode::Scripted => AimSpec { deg: SCRIPTED_AIM_DEG, x: SCRIPTED_AIM_X_TILES * TILE, dist: Dist::Uniform },
            AimMode::Human => AimSpec { deg: HUMAN_AIM_DEG, x: HUMAN_AIM_X_TILES * TILE, dist: Dist::Uniform },
        }
    }
}

/// harvest_sim.jitter_launches: the launch itself, then uniform within +-jx units and +-jdeg degrees.
pub fn jitter_launches(launch: LaunchXY, runs: usize, seed: i64, jx: Option<f64>, jdeg: Option<f64>) -> Vec<LaunchXY> {
    let jx_ = jx.unwrap_or(JITTER_X);
    let jd = jdeg.unwrap_or(JITTER_DEG);
    let mut rnd = PyRandom::from_i64(seed * 7919 + 17);
    let (x, [ax, ay]) = launch;
    let a0 = atan2(ay, ax);
    let mut out = vec![launch];
    for _ in 0..runs.saturating_sub(1) {
        let a = a0 + radians(rnd.uniform(-jd, jd));
        out.push((x + rnd.uniform(-jx_, jx_), [cos(a), sin(a)]));
    }
    out
}

/// statistics.NormalDist().inv_cdf (Wichura AS241, as CPython).
#[allow(clippy::excessive_precision)]
pub fn norm_inv_cdf(p: f64) -> f64 {
    let q = p - 0.5;
    let (num, den);
    if q.abs() <= 0.425 {
        let r = 0.180625 - q * q;
        num = (((((((2.5090809287301226727e+3 * r + 3.3430575583588128105e+4) * r + 6.7265770927008700853e+4) * r
            + 4.5921953931549871457e+4)
            * r
            + 1.3731693765509461125e+4)
            * r
            + 1.9715909503065514427e+3)
            * r
            + 1.3314166789178437745e+2)
            * r
            + 3.3871328727963666080e+0)
            * q;
        den = ((((((5.2264952788528545610e+3 * r + 2.8729085735721942674e+4) * r + 3.9307895800092710610e+4) * r
            + 2.1213794301586595867e+4)
            * r
            + 5.3941960214247511077e+3)
            * r
            + 6.8718700749205790830e+2)
            * r
            + 4.2313330701600911252e+1)
            * r
            + 1.0;
        return 0.0 + (num / den) * 1.0;
    }
    let mut r = if q <= 0.0 { p } else { 1.0 - p };
    r = (-r.ln()).sqrt();
    if r <= 5.0 {
        r -= 1.6;
        num = ((((((7.74545014278341407640e-4 * r + 2.27238449892691845833e-2) * r + 2.41780725177450611770e-1) * r
            + 1.27045825245236838258e+0)
            * r
            + 3.64784832476320460504e+0)
            * r
            + 5.76949722146069140550e+0)
            * r
            + 4.63033784615654529590e+0)
            * r
            + 1.42343711074968357734e+0;
        den = ((((((1.05075007164441684324e-9 * r + 5.47593808499534494600e-4) * r + 1.51986665636164571966e-2) * r
            + 1.48103976427480074590e-1)
            * r
            + 6.89767334985100004550e-1)
            * r
            + 1.67638483018380384940e+0)
            * r
            + 2.05319162663775882187e+0)
            * r
            + 1.0;
    } else {
        r -= 5.0;
        num = ((((((2.01033439929228813265e-7 * r + 2.71155556874348757815e-5) * r + 1.24266094738807843860e-3) * r
            + 2.65321895265761230930e-2)
            * r
            + 2.96560571828504891230e-1)
            * r
            + 1.78482653991729133580e+0)
            * r
            + 5.46378491116411436990e+0)
            * r
            + 6.65790464350110377720e+0;
        den = ((((((2.04426310338993978564e-15 * r + 1.42151175831644588870e-7) * r + 1.84631831751005468180e-5) * r
            + 7.86869131145613259100e-4)
            * r
            + 1.48753612908506148525e-2)
            * r
            + 1.36929880922735805310e-1)
            * r
            + 5.99832206555887937690e-1)
            * r
            + 1.0;
    }
    let mut x = num / den;
    if q < 0.0 {
        x = -x;
    }
    0.0 + x * 1.0
}

/// harvest_sim.aim_launches.
pub fn aim_launches(launch: LaunchXY, runs: usize, s: AimSpec, seed: i64, stratified: bool) -> Vec<LaunchXY> {
    let mut rnd = PyRandom::from_i64(seed * 7919 + 29);
    let (x, [ax, ay]) = launch;
    let a0 = atan2(ay, ax);
    let (us, vs): (Vec<f64>, Vec<f64>);
    if stratified {
        us = (0..runs).map(|k| (k as f64 + 0.5) / runs as f64).collect();
        let mut v = us.clone();
        rnd.shuffle(&mut v);
        vs = v;
    } else {
        us = (0..runs).map(|_| rnd.random()).collect();
        vs = (0..runs).map(|_| rnd.random()).collect();
    }
    let mut out = Vec::with_capacity(runs);
    for k in 0..runs {
        let (u, v) = (us[k], vs[k]);
        let off = if s.dist == Dist::Normal {
            s.deg * norm_inv_cdf(u.clamp(1e-9, 1.0 - 1e-9))
        } else {
            s.deg * (2.0 * u - 1.0)
        };
        let a = a0 + radians(off);
        out.push((x + s.x * (2.0 * v - 1.0), [cos(a), sin(a)]));
    }
    out
}

// ---------------------------------------------------------------- stock

/// harvest_sim.sample_stock: units each tile holds at a harvest start (rnd None: the mean phase).
pub fn sample_stock(model: &[StockParam], mut rnd: Option<&mut PyRandom>) -> Stock {
    let mut out = Stock::default();
    for &(i, cap, g, f) in model {
        if f == 0.0 || f.is_nan() {
            // a fractional cap (regrowth since the last harvest) is rounded stochastically: its mean stays cap
            if cap.trunc() == cap {
                out.insert(i, cap);
            } else {
                let u = match rnd.as_mut() {
                    Some(r) => r.random(),
                    None => 0.5,
                };
                out.insert(i, (cap + u).trunc());
            }
        } else {
            let u = match rnd.as_mut() {
                Some(r) => r.random(),
                None => 0.5,
            };
            out.insert(i, cap.min(((g * u) / f).trunc()));
        }
    }
    out
}

/// harvest_sim.stock_from_save: what the tiles hold according to the save.
pub fn stock_from_save(layout: &[Bld], town: &Town) -> Stock {
    let held: FxHashMap<i64, &Option<IndexMap<String, f64>>> = town.buildings.iter().map(|b| (b.id, &b.held_resources)).collect();
    let mut out = Stock::default();
    for (i, b) in layout.iter().enumerate() {
        if let Some(r) = res_of_type(&b.ty) {
            if let Some(h) = held.get(&b.id) {
                out.insert(i, h.as_ref().and_then(|m| m.get(r)).copied().unwrap_or(0.0));
            }
        }
    }
    out
}

/// Mean results of an ensemble of harvests.
#[derive(Clone, Debug)]
pub struct Ensemble {
    pub collected: IndexMap<String, f64>,
    pub bp: f64,
    pub gold: f64,
    pub bounces: Vec<f64>,
    pub took: Vec<f64>,
    pub bp_by: Vec<f64>,
    pub runs: usize,
    /// Per building, the share of the runs that bounced on it (wheat: touched it) at least once.
    pub hit: Vec<f64>,
    /// Runs left out of the means because a trapped worker lifted them (aggregate_runs_trap); 0 otherwise.
    pub trapped: usize,
    /// Per building, its mean hits inside wedges (RunCore.wedge) and its mean speed-weighted hits outside them
    /// (RunCore.slow); empty unless the runs counted them (Pack.wedge).
    pub wedge: Vec<f64>,
    pub slow: Vec<f64>,
    /// The town's part of the first run with Pack.tick (the one exact run's), None otherwise.
    pub town: Option<std::sync::Arc<TownRun>>,
    /// The harvest's own build points per building when bp_by also holds a Gatherer's Hut's (gatherer::merge_huts);
    /// None: bp_by is the harvest's own.
    pub bp_harvest: Option<Vec<f64>>,
}

impl Ensemble {
    /// Build points per building from the harvest itself, a Gatherer's Hut's left out (what the replay shows).
    pub fn bp_own(&self) -> &[f64] {
        self.bp_harvest.as_deref().unwrap_or(&self.bp_by)
    }
    pub fn to_json(&self) -> Value {
        let mut v = json!({"collected": self.collected, "bp": self.bp, "gold": self.gold, "bounces": self.bounces,
               "took": self.took, "bp_by": self.bp_by, "runs": self.runs, "hit": self.hit});
        if self.trapped > 0 {
            v["trapped"] = json!(self.trapped);
        }
        v
    }
}

/// harvest_sim.ensemble_stock: packs once, then each run samples the tiles' stock and runs launch k.
#[allow(clippy::too_many_arguments)]
pub fn ensemble_stock(
    field: &Field,
    crew: &[Worker],
    launch: LaunchXY,
    stock_params: &[StockParam],
    runs: usize,
    seed: i64,
    clock_extra: f64,
    speed_mult: f64,
    launches: Option<Vec<LaunchXY>>,
    p0: Option<&Pack>,
) -> Ensemble {
    ensemble_stock_trap(field, crew, launch, stock_params, runs, seed, clock_extra, speed_mult, launches, p0, None)
}

/// ensemble_stock under the score's trap check (aggregate_runs_trap; None: ensemble_stock).
#[allow(clippy::too_many_arguments)]
pub fn ensemble_stock_trap(
    field: &Field,
    crew: &[Worker],
    launch: LaunchXY,
    stock_params: &[StockParam],
    runs: usize,
    seed: i64,
    clock_extra: f64,
    speed_mult: f64,
    launches: Option<Vec<LaunchXY>>,
    p0: Option<&Pack>,
    rule: Option<&TrapRule>,
) -> Ensemble {
    let ls = launches.unwrap_or_else(|| jitter_launches(launch, runs, seed, None, None));
    let owned;
    let p = match p0 {
        Some(p) => p,
        None => {
            owned = pack(field, crew, None, clock_extra, speed_mult);
            &owned
        }
    };
    let n = field.n;
    let mut held = vec![0i32; n];
    let mut sc = RunScratch::default();
    let mut results: Vec<RunCore> = Vec::with_capacity(ls.len());
    for (k, &(lx, [ax, ay])) in ls.iter().enumerate() {
        let k_ = if field.draw > 0 { (DRAW0 + field.draw as usize) as i64 } else { k as i64 };
        let mut r = PyRandom::from_i64(seed * 1000 + k_ + 1);
        let stock = sample_stock(stock_params, if field.expected && field.draw == 0 { None } else { Some(&mut r) });
        for i in 0..n {
            held[i] = match stock.get(&i) {
                Some(v) => i32_of(v.trunc().max(0.0)),
                None => p.held[i],
            };
        }
        let rr = run_with(p, lx, ax, ay, (seed * 1000 + k as i64) as u64, false, Some(&held), &mut sc);
        results.push(RunCore::of(rr));
    }
    let refs: Vec<&RunCore> = results.iter().collect();
    aggregate_runs_trap(&field.res, n, &refs, rule)
}

/// The parts of a run the ensemble means use.
#[derive(Clone, Debug)]
pub struct RunCore {
    pub bounces: Vec<i32>,
    pub took: Vec<i32>,
    pub bp: Vec<i32>,
    pub gold: i64,
    /// The most bounces (walls included) any worker made in the run (TrapRule).
    pub max_wb: i32,
    /// RunResult.wedge and .slow (empty unless Pack.wedge)
    pub wedge: Vec<i32>,
    pub slow: Vec<f64>,
    /// The town's part of a run with Pack.tick (None without it).
    pub town: Option<std::sync::Arc<TownRun>>,
}

/// What the town did during a harvest with Pack.tick (RunResult.ttook, .regrown, .timer_end, .ticks).
#[derive(Clone, Debug)]
pub struct TownRun {
    pub ttook: Vec<i32>,
    pub regrown: Vec<i32>,
    pub timer_end: Vec<i32>,
    pub ticks: i32,
}

impl RunCore {
    pub fn of(r: RunResult) -> RunCore {
        let town = (!r.timer_end.is_empty()).then(|| std::sync::Arc::new(TownRun { ttook: r.ttook, regrown: r.regrown, timer_end: r.timer_end, ticks: r.ticks }));
        RunCore { max_wb: r.wb.iter().copied().max().unwrap_or(0), bounces: r.bounces, took: r.took, bp: r.bp, gold: r.gold, wedge: r.wedge, slow: r.slow, town }
    }
}

/// The trap check of the score (EconOpts trap_bounces; layout.trap_runs): a run whose max_wb passes `limit` has a
/// worker wedged (layout.TRAP_BOUNCES). Its value (gold equivalents, as trap_runs: units taken x the value of their
/// resource, build points, gold) is compared with the other runs'.
#[derive(Clone, Debug)]
pub struct TrapRule {
    pub limit: i32,
    /// Per building (layout index): the value of one unit taken from it (0 for a building with no resource).
    pub w_took: Vec<f64>,
    pub w_bp: f64,
    pub w_gold: f64,
}

impl TrapRule {
    fn value(&self, r: &RunCore) -> f64 {
        let mut v = 0.0;
        for (i, &t) in r.took.iter().enumerate() {
            if t != 0 {
                v += self.w_took.get(i).copied().unwrap_or(0.0) * t as f64;
            }
        }
        v + self.w_bp * r.bp.iter().map(|&b| b as f64).sum::<f64>() + self.w_gold * r.gold as f64
    }
}

/// aggregate_runs under the trap check: when some runs trap a worker (rule.limit) and they lift the mean value above
/// the other runs' (layout.trap_runs: gain > 0), the ensemble is the mean of the other runs only, and `trapped` says
/// how many runs were left out; else aggregate_runs of every run (bit-identical; trapped 0). No rule: aggregate_runs.
pub fn aggregate_runs_trap<'r>(res_of: &[Option<String>], n: usize, results: &[&'r RunCore], rule: Option<&TrapRule>) -> Ensemble {
    if let Some(rule) = rule {
        let trapped: Vec<bool> = results.iter().map(|r| r.max_wb > rule.limit).collect();
        let k = trapped.iter().filter(|&&t| t).count();
        if k > 0 && k < results.len() {
            let vals: Vec<f64> = results.iter().map(|r| rule.value(r)).collect();
            let mean = vals.iter().sum::<f64>() / vals.len() as f64;
            let clean: Vec<f64> = vals.iter().zip(&trapped).filter(|(_, &t)| !t).map(|(v, _)| *v).collect();
            let mean_clean = clean.iter().sum::<f64>() / clean.len() as f64;
            if mean > mean_clean {
                let mut e = aggregate_runs(res_of, n, results.iter().zip(&trapped).filter(|(_, &t)| !t).map(|(r, _)| *r));
                e.trapped = k;
                return e;
            }
        }
    }
    aggregate_runs(res_of, n, results.iter().copied())
}

/// harvest_sim.aggregate_runs: ensemble_stock's means over runs, in the order given (bit-identical to a fresh ensemble).
pub fn aggregate_runs<'r>(res_of: &[Option<String>], n: usize, results: impl Iterator<Item = &'r RunCore>) -> Ensemble {
    let mut acc_b = vec![0.0f64; n];
    let mut acc_t = vec![0.0f64; n];
    let mut acc_p = vec![0.0f64; n];
    let mut acc_h = vec![0.0f64; n];
    let mut gold = 0.0f64;
    let mut m_ = 0usize;
    let mut acc_w: Vec<f64> = Vec::new();
    let mut acc_s: Vec<f64> = Vec::new();
    let mut town: Option<std::sync::Arc<TownRun>> = None;
    for rr in results {
        if town.is_none() {
            town = rr.town.clone();
        }
        if !rr.wedge.is_empty() {
            acc_w.resize(n, 0.0);
            acc_s.resize(n, 0.0);
            for i in 0..n {
                acc_w[i] += rr.wedge[i] as f64;
                acc_s[i] += rr.slow[i];
            }
        }
        for i in 0..n {
            acc_b[i] += rr.bounces[i] as f64;
            acc_t[i] += rr.took[i] as f64;
            acc_p[i] += rr.bp[i] as f64;
            if rr.bounces[i] > 0 {
                acc_h[i] += 1.0;
            }
        }
        gold += rr.gold as f64;
        m_ += 1;
    }
    let m = m_ as f64;
    let mut coll: IndexMap<String, f64> = IndexMap::new();
    for i in 0..n {
        if acc_t[i] != 0.0 {
            let r = res_of[i].clone().unwrap_or_default();
            *coll.entry(r).or_insert(0.0) += acc_t[i] / m;
        }
    }
    let mut bp_sum = 0.0;
    for v in &acc_p {
        bp_sum += v;
    }
    Ensemble {
        collected: coll,
        bp: bp_sum / m,
        gold: gold / m,
        bounces: acc_b.iter().map(|v| v / m).collect(),
        took: acc_t.iter().map(|v| v / m).collect(),
        bp_by: acc_p.iter().map(|v| v / m).collect(),
        runs: m_,
        hit: acc_h.iter().map(|v| v / m).collect(),
        trapped: 0,
        wedge: acc_w.iter().map(|v| v / m).collect(),
        slow: acc_s.iter().map(|v| v / m).collect(),
        town,
        bp_harvest: None,
    }
}

/// The f32 quaternion (z, w) of a rotated building's collider transform, per rot 1..3 (index 0 unused), fitted on the
/// traced harvests of 3 Dec (sim-trace-4). BuildingObj.SetRot sets MeshWrapper's localEulerAngles to (0, 0, rot x -90)
/// and gives ColWrapper (the colliders' transform) the angles read back from MeshWrapper: 270, 180, 90. Rot 2 is
/// Quaternion.Euler(0, 0, 180) correctly rounded (sin 1, cos -4.371139e-8: a +180 rotation, not -180). For rot 1 and 3
/// both components are 0.70710683, one ulp above the correctly rounded sin/cos of 45 degrees (Unity's sincos): the
/// Hovel's (rot 1) bottom face then tilts by the measured 2 ulps and the Single Family Home's (rot 3) top face by 1 ulp,
/// with their side faces exact, as in the game. (q and -q give the same matrix.)
pub const ROT_Q: [(f32, f32); 4] = [(0.0, 1.0), (0.707_106_83, -0.707_106_83), (1.0, -4.371_139e-8), (-0.707_106_83, -0.707_106_83)];

/// The radius Box2D gets for a CircleCollider2D under a rotated ColWrapper (FieldOpts.exact_f32): radius x the larger
/// of the transform's lossy scale x / y. Unity takes the lossy scale as the diagonal of QuaternionToMatrix(Inverse(q)) x
/// QuaternionToMatrix(q) (the world rotation-and-scale matrix with the rotation taken off again). With ROT_Q's
/// quaternion one ulp above unit length that is m00 x m00 + m10 x m10 = 1.0000002 in f32 for rot 1 and 3 (exactly 1 for
/// rot 2), so a rot 1 / rot 3 circle is 2 ulps larger: the Guild Hall #50 (rot 3, radius 1.125 -> 1.1250002) of the
/// traced harvests of 3 Dec, whose first hits are bit-exact with this radius and with no other centre, radius or ball
/// position within a few ulps (n-20261203-0640 workers 1 and 2).
pub fn circle_radius32(r: f64, rot: i64) -> f32 {
    let (m00, _, m10, _) = rot_matrix32(rot.rem_euclid(4) as usize);
    let s = m00 * m00 + m10 * m10;
    (r as f32) * s
}

/// ColWrapper's rotation matrix in f32 for rot (Unity's QuaternionToMatrix of ROT_Q): (m00, m01, m10, m11).
fn rot_matrix32(rot: usize) -> (f32, f32, f32, f32) {
    let (z, w) = ROT_Q[rot];
    let z2 = z * 2.0;
    let zz = z * z2;
    let wz = w * z2;
    (1.0 - zz, -wz, wz, 1.0 - zz)
}

/// Box2D's f32 edges of a rotated building's collider (FieldOpts.exact_f32): the building's outline in its local frame
/// (centred on the footprint's centre, as PolyColPoints + offset or the BoxCollider2D are), each vertex taken to the
/// world through ColWrapper's f32 matrix (m x local, then + position) and each edge's normal from its two vertices as
/// b2PolygonShape::Set computes it (cross(edge, 1), normalised in f32). The ray cast then uses the edge's start vertex
/// (counter-clockwise) and that normal: a face of a rotated building tilts by an ulp or two, which the reflection keeps.
/// Faces are whole straight runs of the outline. Returns ((cell x, cell y, face), [start x, start y, normal x, normal y]).
pub fn rot_edges(cells: &[(i64, i64)], centre: (f64, f64), rot: i64) -> Vec<((i64, i64, u8), [f32; 4])> {
    let r = rot.rem_euclid(4) as usize;
    let (m00, m01, m10, m11) = rot_matrix32(r);
    let set: std::collections::HashSet<(i64, i64)> = cells.iter().copied().collect();
    const D: [(i64, i64); 4] = [(-1, 0), (1, 0), (0, -1), (0, 1)];
    let world32 = |wx: f64, wy: f64| -> (f32, f32) {
        // local = the inverse rotation (by +90 x rot, exact) of the offset from the centre
        let (mut lx, mut ly) = (wx - centre.0, wy - centre.1);
        for _ in 0..r {
            (lx, ly) = (-ly, lx);
        }
        let (lx, ly, px, py) = (lx as f32, ly as f32, centre.0 as f32, centre.1 as f32);
        ((m00 * lx + m01 * ly) + px, (m10 * lx + m11 * ly) + py)
    };
    let mut out = Vec::new();
    for &(x, y) in cells {
        for (d, &(ddx, ddy)) in D.iter().enumerate() {
            if set.contains(&(x + ddx, y + ddy)) {
                continue;
            }
            // the whole straight run of this face along the outline
            let (ax, ay) = if d < 2 { (0, 1) } else { (1, 0) };
            let open = |k: i64| set.contains(&(x + ax * k, y + ay * k)) && !set.contains(&(x + ax * k + ddx, y + ay * k + ddy));
            let (mut lo, mut hi) = (0i64, 0i64);
            while open(lo - 1) {
                lo -= 1;
            }
            while open(hi + 1) {
                hi += 1;
            }
            let (a, b) = if d < 2 {
                let fx = (x as f64 + 0.5 * ddx as f64) * TILE;
                ((fx, (y + lo) as f64 * TILE - HALF), (fx, (y + hi) as f64 * TILE + HALF))
            } else {
                let fy = (y as f64 + 0.5 * ddy as f64) * TILE;
                (((x + lo) as f64 * TILE - HALF, fy), ((x + hi) as f64 * TILE + HALF, fy))
            };
            // counter-clockwise: -x runs down, +x up, -y right, +y left
            let (s0, s1) = if d == 0 || d == 3 { (b, a) } else { (a, b) };
            let (v0, v1) = (world32(s0.0, s0.1), world32(s1.0, s1.1));
            let (ex, ey) = (v1.0 - v0.0, v1.1 - v0.1);
            let (mut nx, mut ny) = (ey, -ex);
            let len = (nx * nx + ny * ny).sqrt();
            if len >= f32::EPSILON {
                let inv = 1.0 / len;
                nx *= inv;
                ny *= inv;
            }
            out.push(((x, y, d as u8), [v0.0, v0.1, nx, ny]));
        }
    }
    out
}

/// A circle building's collider radius; with exact_f32 a rotated one's is circle_radius32.
fn circle_radius(gd: &GameData, b: &Bld, exact_f32: bool) -> f64 {
    let r = gd.def(&b.ty).tile_size.unwrap_or([1, 1])[0] as f64 * HALF;
    if exact_f32 && b.rot.rem_euclid(4) != 0 {
        circle_radius32(r, b.rot) as f64
    } else {
        r
    }
}

/// rot_edges of a rotated box or polygon building (FieldOpts.exact_f32): a BoxCollider2D (collider 0) is the whole
/// rotated footprint box (tile size x 1.125, centred like centre()), whatever cells its grid marks; a polygon follows
/// the cells.
fn building_edges(gd: &GameData, b: &Bld) -> Vec<((i64, i64, u8), [f32; 4])> {
    let fp = gd.footprint(&b.ty, b.rot);
    let cs: Vec<(i64, i64)> = if gd.def(&b.ty).collider == Some(0) {
        (b.x..b.x + fp.w).flat_map(|x| (b.y..b.y + fp.h).map(move |y| (x, y))).collect()
    } else {
        cells_of(gd, b)
    };
    let mut edges = rot_edges(&cs, centre(gd, b), b.rot);
    // A polygon Unity splits into convex pieces: a ball meets the edge of the piece under the face, which can run past
    // the outline's own straight run (under a neighbouring piece), and Box2D's normal is that whole edge's. The rot-1
    // Stone Domain's notch tops are its bottom row's 3-tile top edge: one f32 ulp of rise over 3.375, not over 1.125
    // (n-20261204-1510 workers 6, 8, 9 and 12 at #135: the game's normal x is in [1.393e-7, 1.465e-7] with y exactly 1).
    if let Some(pieces) = building_pieces(gd, b) {
        for ((x, y, d), e) in edges.iter_mut() {
            if let Some(pe) = piece_edge(&pieces, *x, *y, *d) {
                *e = pe;
            }
        }
    }
    edges
}

/// The f32 edge (start vertex, normal; as rot_edges) of the piece under face d (rot_edges' numbering: -x, +x, -y, +y)
/// of cell (x, y): the piece edge on the face's line, facing the same way, that holds the face's midpoint.
fn piece_edge(pieces: &[PolyPiece], x: i64, y: i64, d: u8) -> Option<[f32; 4]> {
    let (wx, wy) = [(-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0)][d as usize];
    let (mx, my) = (x as f64 * TILE + wx * HALF, y as f64 * TILE + wy * HALF);
    for p in pieces {
        let n = p.v64.len();
        for i in 0..n {
            let (a, q) = (p.v64[i], p.v64[(i + 1) % n]);
            if a[2] * wx + a[3] * wy < 0.999 {
                continue;
            }
            // on the edge's line and between its ends
            let (ex, ey) = (q[0] - a[0], q[1] - a[1]);
            let (px, py) = (mx - a[0], my - a[1]);
            let len2 = ex * ex + ey * ey;
            let t = (px * ex + py * ey) / len2;
            if (px * ey - py * ex).abs() < 1e-9 * len2.sqrt() && t > 0.0 && t < 1.0 {
                return Some(p.v32[i]);
            }
        }
    }
    None
}

/// The cells of a box-collider building (collider 0) that its footprint's cells leave out: Unity's BoxCollider2D is the
/// whole TileSize x 1.125 and the game never reads InnerGrid for it (notes/sim-code-audit.md item 12), so a ball meets
/// the box there. The Exorcist (3x2) has a 3x3 placeholder grid that keeps 4 of its 6 cells: cycle 79 of 5 Dec
/// (n-20261205-0127, #302 at rot 3 at (9, 8)) has Boulder #5 in its missing corner (9, 10): the game's balls meet the
/// box there, the replay met the boulder's circle (9 of 15 workers' first misses). Empty for any other building.
fn box_extra_cells(gd: &GameData, b: &Bld) -> Vec<(i64, i64)> {
    if gd.def(&b.ty).collider != Some(0) {
        return Vec::new();
    }
    let fp = gd.footprint(&b.ty, b.rot);
    if fp.cells.len() as i64 >= fp.w * fp.h {
        return Vec::new();
    }
    let have: std::collections::HashSet<(i64, i64)> = cells_of(gd, b).into_iter().collect();
    (b.x..b.x + fp.w).flat_map(|x| (b.y..b.y + fp.h).map(move |y| (x, y))).filter(|c| !have.contains(c)).collect()
}

/// One convex b2PolygonShape of a polygon building's collider (polypieces.rs): its vertices counter-clockwise, each with
/// the normal of the edge that starts there, in f32 as Box2D holds them ([x, y, normal x, normal y]) and in f64.
#[derive(Clone, Debug)]
pub struct PolyPiece {
    pub v32: Vec<[f32; 4]>,
    pub v64: Vec<[f64; 4]>,
}

/// The convex pieces of a polygon building (collider 1) whose collider Unity splits into more than one Box2D shape, in the
/// world (polypieces.rs: libtess2's tessellation of BuildingInfo.PolyColPoints turned by the building's rotation, as
/// PolygonCollider2D::PreparePolygonShapes runs it on the transformed points). Each corner is in the rotated footprint's
/// frame (as geometry::cells_of's cells), taken to f32 through ColWrapper's matrix as rot_edges' outline is; each normal
/// is b2PolygonShape::Set's cross(edge, 1), normalised (f32: x (1 / length)). None for any other building.
pub fn building_pieces(gd: &GameData, b: &Bld) -> Option<Vec<PolyPiece>> {
    let def = gd.def(&b.ty);
    if def.collider != Some(1) {
        return None;
    }
    if let Some(&(_, pts)) = HULLS.iter().find(|(t, _)| *t == b.ty) {
        return Some(vec![hull_piece(gd, b, pts)]);
    }
    let (_, per_rot) = crate::polypieces::POLY_PIECES.iter().find(|(t, _)| *t == b.ty)?;
    let r = b.rot.rem_euclid(4) as usize;
    let mut list = per_rot[r];
    if list.len() < 2 {
        return None;
    }
    // where the transform's f32 rounding changes libtess2's result at this cell (POLY_EXC)
    if let Some(k) = poly_exception(&b.ty, r, b.x, b.y) {
        list = crate::polypieces::EXC_SETS[k];
    }
    let (m00, m01, m10, m11) = rot_matrix32(r);
    let c = centre(gd, b);
    let world32 = |wx: f64, wy: f64| -> (f32, f32) {
        let (mut lx, mut ly) = (wx - c.0, wy - c.1);
        for _ in 0..r {
            (lx, ly) = (-ly, lx);
        }
        let (lx, ly, px, py) = (lx as f32, ly as f32, c.0 as f32, c.1 as f32);
        ((m00 * lx + m01 * ly) + px, (m10 * lx + m11 * ly) + py)
    };
    let mut out = Vec::with_capacity(list.len());
    for piece in list.iter() {
        let pts: Vec<(f64, f64)> =
            piece.iter().map(|&(u, v)| ((b.x as f64 + u as f64 - 0.5) * TILE, (b.y as f64 + v as f64 - 0.5) * TILE)).collect();
        let p32: Vec<(f32, f32)> = pts.iter().map(|&(x, y)| world32(x, y)).collect();
        out.push(piece_of(pts, p32));
    }
    Some(out)
}

/// BuildingInfo.PolyColPoints (data/poly_col_points.json, f32) of the polygon colliders that are one convex shape with
/// corners off the tile grid (audit item 13): the Wishing Well's hexagon and the Crystal Cavern's and Crystal Monolith's
/// octagons. The tile-grid outline (polypieces.rs, the cells) would give them square corners.
pub const HULLS: &[(&str, &[(f32, f32)])] = &[
    ("kCrystalCavern", &[(0.6, 0.0), (2.4, 0.0), (3.0, 0.6), (3.0, 2.4), (2.4, 3.0), (0.6, 3.0), (0.0, 2.4), (0.0, 0.6)]),
    ("kCrystalMonolith", &[(0.6, 0.0), (2.4, 0.0), (3.0, 0.6), (3.0, 2.4), (2.4, 3.0), (0.6, 3.0), (0.0, 2.4), (0.0, 0.6)]),
    ("kWishingWell", &[(0.0, 0.5), (-0.5, 0.3), (-0.5, -0.3), (0.0, -0.5), (0.5, -0.3), (0.5, 0.3)]),
];

/// The one b2PolygonShape of a HULLS building, in the world: PolygonCollider2D::TransformPoints' f32 points (p = points x
/// 1.125 + offset, the offset centring the points' box on the collider; then ColWrapper's matrix, + the footprint's
/// centre; |x| < 1.1920929e-6 -> 0), as PolyColPoints' piece corners are (building_pieces). The 5 Dec cycle 80
/// (n-20261205-0138) worker 13 bounce off Wishing Well #309 at (5, 11) gives the hexagon's top-left edge normal
/// (-0.371, 0.928) with its hit point on that edge of a hexagon centred on the cell.
fn hull_piece(gd: &GameData, b: &Bld, pts: &[(f32, f32)]) -> PolyPiece {
    let r = b.rot.rem_euclid(4) as usize;
    let (m00, m01, m10, m11) = rot_matrix32(r);
    let c = centre(gd, b);
    let (cx, cy) = (c.0 as f32, c.1 as f32);
    let lo = |k: usize| pts.iter().map(|p| if k == 0 { p.0 } else { p.1 }).fold(f32::INFINITY, f32::min);
    let hi = |k: usize| pts.iter().map(|p| if k == 0 { p.0 } else { p.1 }).fold(f32::NEG_INFINITY, f32::max);
    let (ox, oy) = (-((lo(0) + hi(0)) * 1.125f32) / 2.0, -((lo(1) + hi(1)) * 1.125f32) / 2.0);
    let snap = |v: f32| if v < 1.192_092_9e-6 && v > -1.192_092_9e-6 { 0.0 } else { v };
    let (e00, e01, e10, e11) = (m00.round() as f64, m01.round() as f64, m10.round() as f64, m11.round() as f64);
    let mut p64 = Vec::with_capacity(pts.len());
    let mut p32 = Vec::with_capacity(pts.len());
    for &(u, v) in pts {
        let (lx, ly) = (u * 1.125f32 + ox, v * 1.125f32 + oy);
        p32.push((snap(((lx * m00 + ly * m01) + 0.0) + cx), snap(((lx * m10 + ly * m11) + 0.0) + cy)));
        let (lx, ly) = (lx as f64, ly as f64);
        p64.push((e00 * lx + e01 * ly + c.0, e10 * lx + e11 * ly + c.1));
    }
    piece_of(p64, p32)
}

/// A convex piece's corners (f64 and Box2D's f32) as b2PolygonShape::Set holds them: counter-clockwise from the rightmost
/// (the lowest of a tie), each with its edge's normal cross(edge, 1), normalised.
fn piece_of(mut pts: Vec<(f64, f64)>, mut p32: Vec<(f32, f32)>) -> PolyPiece {
    {
        let area: f64 = (0..pts.len()).map(|i| {
            let (a, q) = (pts[(i + pts.len() - 1) % pts.len()], pts[i]);
            a.0 * q.1 - q.0 * a.1
        }).sum();
        if area < 0.0 {
            pts.reverse();
            p32.reverse();
        }
        // b2PolygonShape::Set's hull starts at the rightmost vertex (the lowest of a tie) and runs counter-clockwise:
        // the same edges, numbered as Box2D numbers them (RayCast keeps the first of two equal fractions)
        let i0 = (0..p32.len()).fold(0, |b, i| if p32[i].0 > p32[b].0 || (p32[i].0 == p32[b].0 && p32[i].1 < p32[b].1) { i } else { b });
        p32.rotate_left(i0);
        pts.rotate_left(i0);
        let n = pts.len();
        let mut v32 = Vec::with_capacity(n);
        let mut v64 = Vec::with_capacity(n);
        for i in 0..n {
            let (a, q) = (p32[i], p32[(i + 1) % n]);
            let (ex, ey) = (q.0 - a.0, q.1 - a.1);
            let (mut nx, mut ny) = (ey, -ex);
            let len = (nx * nx + ny * ny).sqrt();
            if len >= f32::EPSILON {
                let inv = 1.0 / len;
                nx *= inv;
                ny *= inv;
            }
            v32.push([a.0, a.1, nx, ny]);
            let (a, q) = (pts[i], pts[(i + 1) % n]);
            let (ex, ey) = (q.0 - a.0, q.1 - a.1);
            let len = (ex * ex + ey * ey).sqrt();
            v64.push([a.0, a.1, ey / len, -ex / len]);
        }
        PolyPiece { v32, v64 }
    }
}

/// polypieces::POLY_EXC's piece set for a building of type `ty`, rotation `r` at cell (x, y), if any.
fn poly_exception(ty: &str, r: usize, x: i64, y: i64) -> Option<usize> {
    use crate::polypieces::{EXC_RANGE, POLY_EXC};
    if x < EXC_RANGE.0 || x >= EXC_RANGE.1 || y < EXC_RANGE.0 || y >= EXC_RANGE.1 {
        return None;
    }
    let key = (ty, r as u8, x as i8, y as i8);
    // the last run starting at or before (x, y) for this type, rotation and x
    let i = POLY_EXC.partition_point(|e| (e.0, e.1, e.2, e.3) <= key);
    let e = POLY_EXC.get(i.checked_sub(1)?)?;
    (e.0 == ty && e.1 == key.1 && e.2 == key.2 && key.3 >= e.3 && key.3 <= e.4).then_some(e.5 as usize)
}

/// The first hit of a ray from (x, y) along (dx, dy) over dist on the pieces of a polygon building that do not hold its
/// origin (Physics2DSettings.m_QueriesStartInColliders = false skips a fixture whose b2PolygonShape::TestPoint holds the
/// ray's start; every other fixture of the same collider is cast: a ball pushed 0.001 inside a concave building at a
/// corner hits the inner edges of its other pieces, 4 Dec c68-c71). b2PolygonShape::RayCast, in f32 with `exact32` (the
/// ray p1 -> p1 + cast_dir32(aim) x dist) else in f64. Returns (distance along the ray, f32 fraction, the hit edge
/// [start x, start y, normal x, normal y] in f32, its f64 normal).
/// The one convex piece of a HULLS building (Pack.poly holds a single piece for them only: a split polygon has two or
/// more), else None. Such a building is tested as a shape inside its cells, as a circle is (piece_hit), not by the cells'
/// faces, and a ray starting in its cells is not skipped (b2PolygonShape::TestPoint skips it when inside).
#[inline]
pub fn hull_of(p: &Pack, s: usize) -> Option<&[PolyPiece]> {
    p.poly[s].as_deref().map(|v| v.as_slice()).filter(|v| v.len() == 1)
}

/// The first hit of a HULLS building's shape (hull_of) by a ray in a cell of it left at t_out: Some((t, f64 normal, f32
/// edge)) when it is at most t_out (+ 1e-7: a face on the cell's edge); a hit beyond lies in a later cell of the building.
#[inline]
fn hull_hit(h: &[PolyPiece], x: f64, y: f64, dx: f64, dy: f64, dist: f64, exact32: bool, t_out: f64) -> Option<(f64, (f64, f64), [f32; 4])> {
    piece_hit(h, x, y, dx, dy, dist, exact32).filter(|q| q.0 <= t_out + 1e-7).map(|q| (q.0, q.3, q.2))
}

#[allow(clippy::type_complexity)]
fn piece_hit(pieces: &[PolyPiece], x: f64, y: f64, dx: f64, dy: f64, dist: f64, exact32: bool) -> Option<(f64, f32, [f32; 4], (f64, f64))> {
    let mut best: Option<(f64, f32, [f32; 4], (f64, f64))> = None;
    if exact32 {
        let (x3, y3, d3) = (x as f32, y as f32, dist as f32);
        let (cx, cy) = cast_dir32(dx as f32, dy as f32);
        let (p2x, p2y) = (x3 + cx * d3, y3 + cy * d3);
        let (rx, ry) = (p2x - x3, p2y - y3);
        for pc in pieces {
            // b2PolygonShape::TestPoint: inside unless dot(normal, p - vertex) > 0 for some edge
            if pc.v32.iter().all(|e| e[2] * (x3 - e[0]) + e[3] * (y3 - e[1]) <= 0.0) {
                continue;
            }
            let (mut lower, mut upper, mut index) = (0.0f32, 1.0f32, usize::MAX);
            let mut miss = false;
            for (i, e) in pc.v32.iter().enumerate() {
                let num = e[2] * (e[0] - x3) + e[3] * (e[1] - y3);
                let den = e[2] * rx + e[3] * ry;
                if den == 0.0 {
                    if num < 0.0 {
                        miss = true;
                        break;
                    }
                } else if den < 0.0 && num < lower * den {
                    lower = num / den;
                    index = i;
                } else if den > 0.0 && num < upper * den {
                    upper = num / den;
                }
                if upper < lower {
                    miss = true;
                    break;
                }
            }
            if miss || index == usize::MAX {
                continue;
            }
            if best.map(|b| lower < b.1).unwrap_or(true) {
                let e64 = pc.v64[index];
                best = Some((lower as f64 * dist, lower, pc.v32[index], (e64[2], e64[3])));
            }
        }
    } else {
        let (rx, ry) = (dx * dist, dy * dist);
        for pc in pieces {
            if pc.v64.iter().all(|e| e[2] * (x - e[0]) + e[3] * (y - e[1]) <= 0.0) {
                continue;
            }
            let (mut lower, mut upper, mut index) = (0.0f64, 1.0f64, usize::MAX);
            let mut miss = false;
            for (i, e) in pc.v64.iter().enumerate() {
                let num = e[2] * (e[0] - x) + e[3] * (e[1] - y);
                let den = e[2] * rx + e[3] * ry;
                if den == 0.0 {
                    if num < 0.0 {
                        miss = true;
                        break;
                    }
                } else if den < 0.0 && num < lower * den {
                    lower = num / den;
                    index = i;
                } else if den > 0.0 && num < upper * den {
                    upper = num / den;
                }
                if upper < lower {
                    miss = true;
                    break;
                }
            }
            if miss || index == usize::MAX {
                continue;
            }
            if best.map(|b| lower * dist < b.0).unwrap_or(true) {
                let e = pc.v64[index];
                best = Some((lower * dist, lower as f32, pc.v32[index], (e[2], e[3])));
            }
        }
    }
    best
}

/// A speed multiplier in f32 as the game computes it from its whole percentage: bonus x 0.01f + 1f.
fn mult32(m: f64) -> f32 {
    ((m - 1.0) * 100.0).round() as f32 * 0.01f32 + 1.0f32
}

/// A worker's launch speed as the game computes it, in f32 (Pack.exact32): BuildingMgr.CalculateBonuses' worker speed
/// 5 x (1 + Road Keeper bonus), then BallObj.InitWorker's (kHarvestSpeed bonus x 0.01 + 1) x that. A +40 % worker with a
/// 30 % Road Keeper goes at 9.099999, not 9.1 (n-20261203-1620 and -1634 worker 3).
fn launch_speed32(town_mult: f64, worker_mult: f64) -> f64 {
    // the game's own steps from the whole percentages: bonus x 0.01f + 1f, twice
    (mult32(worker_mult) * (BASE_SPEED as f32 * mult32(town_mult))) as f64
}

/// The ray's direction as Physics2D.Raycast casts it (Pack.exact32): the ball's aim normalized again in f32, as
/// x * (1 / |v|). So p2 = p1 + dir x distance can differ from p1 + aim x distance by an ulp: n-20261203-0917 worker 1's
/// Boulder #100 bounce (its 2nd) is bit-exact only with it. The reciprocal, not x / |v| (Vector2.normalized's divide,
/// reflect32's), shows on the launch aim, which is 1 - 1e-7 long: of 55 workers that reach a round boulder over plain
/// faces with no lost frame, 55 match with the reciprocal and 53 with the divide; n-20261203-1236 and -1321 worker 1 are
/// bit-exact to the harvest's end only with it.
fn cast_dir32(ax: f32, ay: f32) -> (f32, f32) {
    let m = (ax * ax + ay * ay).sqrt();
    if m > 1e-5 {
        let inv = 1.0 / m;
        (ax * inv, ay * inv)
    } else {
        (ax, ay)
    }
}

/// One bounce in f32, as BaseMgr.MoveBalls and Box2D compute it (Pack.exact32; the Python prototype that checked it bit
/// for bit against the game's traces: 130+ bounces per worker in n-20261203-0610): the ray p1 = pos, p2 = pos + dir x
/// dist (cast_dir32); the hit fraction from b2PolygonShape::RayCast (num / den on the face) or b2CircleShape::RayCast; the hit point
/// (1 - f) p1 + f p2; the reflection k = (-n . aim) x -2, aim + k (-n), Vector2.normalized; the new position
/// aim x 0.001 + hit; dist minus the Vector3 length of the move. Returns (x, y, aim x, aim y, dist left), as f64.
#[allow(clippy::too_many_arguments)]
fn exact_bounce(
    p: &Pack, x: f64, y: f64, dx: f64, dy: f64, dist: f64, th: f64, kind: u8, face: f64, circ: usize, hnx: f64, hny: f64,
    edge: Option<[f32; 4]>,
) -> (f64, f64, f64, f64, f64) {
    let (x3, y3, ax, ay, d3) = (x as f32, y as f32, dx as f32, dy as f32, dist as f32);
    let (cx, cy) = cast_dir32(ax, ay);
    let p2x = x3 + cx * d3;
    let p2y = y3 + cy * d3;
    let (f, nx, ny) = match frac32(p, x, y, dx, dy, dist, kind, face, circ, hnx, hny, edge) {
        Some(h) => h,
        // no f32 hit where the f64 cast found one (a graze): the f64 fraction
        None => {
            let (nx, ny) = edge.map(|e| (e[2], e[3])).unwrap_or((hnx as f32, hny as f32));
            ((if dist > 0.0 { th / dist } else { 0.0 }) as f32, nx, ny)
        }
    };
    let (npx, npy, ox, oy, left) = reflect32(x3, y3, ax, ay, d3, p2x, p2y, f, nx, ny);
    (npx as f64, npy as f64, ox as f64, oy as f64, left as f64)
}

/// The f32 bounce after the hit (exact_bounce): the hit point (1 - f) p1 + f p2 (Box2D's b2World ray cast callback),
/// the reflection k = (-n . aim) x -2, aim + k (-n), Vector2.normalized, the new position aim x 0.001 + hit, and the
/// distance left (d minus the Vector3 length of the move). Returns (x, y, aim x, aim y, dist left).
#[allow(clippy::too_many_arguments)]
fn reflect32(x3: f32, y3: f32, ax: f32, ay: f32, d3: f32, p2x: f32, p2y: f32, f: f32, nx: f32, ny: f32) -> (f32, f32, f32, f32, f32) {
    let hx = (1.0 - f) * x3 + f * p2x;
    let hy = (1.0 - f) * y3 + f * p2y;
    let (mx, my) = (-nx, -ny);
    let k = (my * ay + mx * ax) * -2.0f32;
    let (vx, vy) = (k * mx + ax, k * my + ay);
    let mag = (vx * vx + vy * vy).sqrt();
    let (ox, oy) = if mag > 1e-5 { (vx / mag, vy / mag) } else { (0.0, 0.0) };
    let npx = ox * (SKIN as f32) + hx;
    let npy = oy * (SKIN as f32) + hy;
    let (ex, ey) = (npx - x3, npy - y3);
    let left = d3 - (ex * ex + ey * ey + 0.0 * 0.0).sqrt();
    (npx, npy, ox, oy, left)
}

/// b2CircleShape::RayCast in f32: the ray from (x3, y3) along (rx, ry) = p2 - p1 against the circle (cx, cy, r): the
/// fraction and the normal (b2Vec2::Normalize), or None when it misses (0 <= a <= 1).
fn circle_cast32(x3: f32, y3: f32, rx: f32, ry: f32, cx: f32, cy: f32, r: f32) -> Option<(f32, f32, f32)> {
    let (sx, sy) = (x3 - cx, y3 - cy);
    let b = (sx * sx + sy * sy) - r * r;
    let c = sx * rx + sy * ry;
    let rr = rx * rx + ry * ry;
    let sigma = c * c - rr * b;
    if sigma < 0.0 || rr < f32::EPSILON {
        return None;
    }
    let a = -(c + sigma.sqrt()) / rr;
    let (mx, my) = (sx + a * rx, sy + a * ry);
    let ln = (mx * mx + my * my).sqrt();
    let (nx, ny) = if ln >= f32::EPSILON {
        let inv = 1.0 / ln;
        (mx * inv, my * inv)
    } else {
        (mx, my)
    };
    if (0.0..=1.0).contains(&a) { Some((a, nx, ny)) } else { None }
}

/// Box2D's f32 ray cast of one hit (Pack.exact32): the fraction along p1 -> p1 + cast_dir32(aim) x dist and the normal, for a box
/// face (kind 1, at coordinate face, normal hnx, hny; or a rotated building's f32 edge: start vertex and normal, as
/// b2PolygonShape::RayCast takes them) or the circle of building circ (kind 2); None when f32 misses.
#[allow(clippy::too_many_arguments)]
fn frac32(p: &Pack, x: f64, y: f64, dx: f64, dy: f64, dist: f64, kind: u8, face: f64, circ: usize, hnx: f64, hny: f64,
    edge: Option<[f32; 4]>) -> Option<(f32, f32, f32)> {
    let (x3, y3, ax, ay, d3) = (x as f32, y as f32, dx as f32, dy as f32, dist as f32);
    let (ax, ay) = cast_dir32(ax, ay);
    let p2x = x3 + ax * d3;
    let p2y = y3 + ay * d3;
    let (rx, ry) = (p2x - x3, p2y - y3);
    let (mut f, mut nx, mut ny) = (0.0f32, hnx as f32, hny as f32);
    let mut ok = false;
    if kind == 2 {
        // b2CircleShape::RayCast: 0 <= a <= maxFraction
        if let Some(h) = circle_cast32(x3, y3, rx, ry, p.cx[circ] as f32, p.cy[circ] as f32, p.cr[circ] as f32) {
            (f, nx, ny) = h;
            ok = true;
        }
    } else if let (1, Some(e)) = (kind, edge) {
        // b2PolygonShape::RayCast: numerator dot(n, v - p1), denominator dot(n, p2 - p1)
        nx = e[2];
        ny = e[3];
        let num = nx * (e[0] - x3) + ny * (e[1] - y3);
        let den = nx * rx + ny * ry;
        if den != 0.0 {
            f = num / den;
            ok = (0.0..=1.0).contains(&f);
        }
    } else if kind == 1 {
        let v = face as f32;
        let (num, den) = if nx != 0.0 { (nx * (v - x3), nx * rx) } else { (ny * (v - y3), ny * ry) };
        if den != 0.0 {
            f = num / den;
            ok = (0.0..=1.0).contains(&f);   // outside the ray (a graze in f32): the f64 fraction instead
        }
    }
    if ok { Some((f, nx, ny)) } else { None }
}

/// Pack.exact32: whether a wall or bottom hit (fraction tw, box face) comes before the hit found so far, by the f32
/// fractions Box2D compares (a building's face and the bottom wall met within an ulp: the f64 order can differ).
#[allow(clippy::too_many_arguments)]
fn before32(p: &Pack, x: f64, y: f64, dx: f64, dy: f64, dist: f64, tw: f64, wface: f64, wnx: f64, wny: f64, th: f64,
    kind: u8, face: f64, circ: usize, hnx: f64, hny: f64, edge: Option<[f32; 4]>) -> bool {
    let fw = frac32(p, x, y, dx, dy, dist, 1, wface, 0, wnx, wny, None).map(|h| h.0).unwrap_or((tw / dist) as f32);
    let fh = frac32(p, x, y, dx, dy, dist, kind, face, circ, hnx, hny, edge).map(|h| h.0).unwrap_or((th / dist) as f32);
    fw < fh
}

// ---------------------------------------------------------------- first hits

/// The building credited with a face hit on grid cell (cx, cy), entered along axis (1: x, 2: y) going (sx, sy), whose
/// cell holds s: s, unless the cell lies in a box's footprint held by another building (Pack.cred) and the face is on
/// the box's outline (the cell it came from is not the box's). The game credits the box there: n-20261205-1934, the
/// Exorcist #302 got all 974 hits on the face it shares with the Iron Fortress #51's plus cell in its gap.
#[inline]
fn credit_of(p: &Pack, s: i32, cx: i64, cy: i64, axis: u8, sx: i64, sy: i64) -> i32 {
    if p.cred.is_empty() || s < 0 {
        return s;
    }
    let at = |x: i64, y: i64| {
        let (gx, gy) = (x - p.gx0, y - p.gy0);
        (gx >= 0 && gx < p.gw && gy >= 0 && gy < p.gh).then(|| (gy * p.gw + gx) as usize)
    };
    let Some(ci) = at(cx, cy) else { return s };
    let b = p.cred[ci];
    if b < 0 {
        return s;
    }
    let (px, py) = if axis == 1 { (cx - sx, cy) } else { (cx, cy - sy) };
    match at(px, py) {
        Some(q) if p.grid[q] == b || p.cred[q] == b => s,
        _ => b,
    }
}

/// harvest_sim.raycast_pack: (t, nx, ny, shape) of the first thing a ray from (x, y) hits.
pub fn raycast_pack(p: &Pack, alive: &[u8], x: f64, y: f64, dx: f64, dy: f64, dist: f64) -> Option<(f64, f64, f64, i32)> {
    let mut h = dda(p, alive, x, y, dx, dy, dist);
    if !p.wl.is_empty() {
        if let Some((tw, wx, wy, _)) = wall_hit(&p.wl, x, y, dx, dy, dist) {
            if h.map(|h| tw < h.0).unwrap_or(true) {
                h = Some((tw, wx, wy, WALL));
            }
        }
    }
    if y.partial_cmp(&p.bottom_top) == Some(std::cmp::Ordering::Greater) && dy < 0.0 {
        let tb = (p.bottom_top - y) / dy;
        if tb <= dist && h.map(|h| tb < h.0).unwrap_or(true) {
            return Some((tb, 0.0, 1.0, BOTTOM));
        }
    }
    h
}

/// The grid part of raycast_pack (buildings, circles reaching into other cells, walls): harvest_sim._dda.
fn dda(p: &Pack, alive: &[u8], x: f64, y: f64, dx: f64, dy: f64, dist: f64) -> Option<(f64, f64, f64, i32)> {
    let mut cx = (x / TILE + 0.5).floor() as i64;
    let mut cy = (y / TILE + 0.5).floor() as i64;
    let sx: i64 = if dx > 0.0 { 1 } else if dx < 0.0 { -1 } else { 0 };
    let sy: i64 = if dy > 0.0 { 1 } else if dy < 0.0 { -1 } else { 0 };
    let mut tmx = if sx != 0 { ((cx as f64 + 0.5 * sx as f64) * TILE - x) / dx } else { 1e300 };
    let mut tmy = if sy != 0 { ((cy as f64 + 0.5 * sy as f64) * TILE - y) / dy } else { 1e300 };
    let tdx = if sx != 0 { TILE / dx.abs() } else { 1e300 };
    let tdy = if sy != 0 { TILE / dy.abs() } else { 1e300 };
    let mut t_in = 0.0;
    let mut axis = 0;
    let mut first = true;
    let walls = !p.wl.is_empty();
    // the building the origin is inside is ignored for the whole ray (QueriesStartInColliders = false, audit #1), and
    // so is the box whose footprint holds the origin's cell beside that building (Pack.cred)
    let (skip, skip2): (i32, i32) = {
        let (gx, gy) = (cx - p.gx0, cy - p.gy0);
        let c0 = (gx >= 0 && gx < p.gw && gy >= 0 && gy < p.gh).then(|| (gy * p.gw + gx) as usize);
        let s0 = c0.map(|c| p.grid[c]).unwrap_or(-1);
        let b0 = c0.filter(|_| !p.cred.is_empty()).map(|c| p.cred[c]).filter(|&b| b >= 0).unwrap_or(-1000);
        (if s0 >= 0 && p.kind[s0 as usize] != 2 && hull_of(p, s0 as usize).is_none() { s0 } else { -1000 }, b0)
    };
    let circ = |s: usize, t_in: f64, t_out: f64| -> Option<(f64, f64, f64, i32)> {
        let (ox, oy, r) = (x - p.cx[s], y - p.cy[s], p.cr[s]);
        let bq = ox * dx + oy * dy;
        let disc = bq * bq - (ox * ox + oy * oy - r * r);
        if disc >= 0.0 {
            let tt = -bq - disc.sqrt();
            if tt >= 0.0 && t_in - 1e-9 <= tt && tt <= t_out.min(dist) {
                return Some((tt, (x + dx * tt - p.cx[s]) / r, (y + dy * tt - p.cy[s]) / r, s as i32));
            }
        }
        None
    };
    while t_in <= dist {
        let gx = cx - p.gx0;
        let gy = cy - p.gy0;
        let inside = gx >= 0 && gx < p.gw && gy >= 0 && gy < p.gh;
        if !inside && walls {
            return None; // out of the grid: the walls are boxes (raycast_pack)
        }
        let s = if inside { p.grid[(gy * p.gw + gx) as usize] } else { WALL };
        let o = if inside { p.ov[(gy * p.gw + gx) as usize] } else { -1 };
        let cb = if inside && !p.cred.is_empty() { p.cred[(gy * p.gw + gx) as usize] } else { -1 };
        let t_out = tmx.min(tmy);
        let mut h: Option<(f64, f64, f64, i32)> = None;
        if s != EMPTY && s != skip && s != skip2 && (s < 0 || alive[s as usize] != 0) {
            if s >= 0 && p.kind[s as usize] == 2 {
                h = circ(s as usize, t_in, t_out);
            } else if let Some(hl) = if s >= 0 { hull_of(p, s as usize) } else { None } {
                h = hull_hit(hl, x, y, dx, dy, dist, p.exact32, t_out).map(|(t, n, _)| (t, n.0, n.1, s));
            } else if !first {
                let s = credit_of(p, s, cx, cy, axis, sx, sy);
                h = Some(if axis == 1 { (t_in, -(sx as f64), 0.0, s) } else { (t_in, 0.0, -(sy as f64), s) });
            }
        }
        // the covering box stops a ray that did not start inside it where the ray comes into its footprint (run_full)
        if h.is_none() && !first && cb >= 0 && cb != skip && cb != skip2 && alive[cb as usize] != 0 {
            let (qx, qy) = if axis == 1 { (cx - sx - p.gx0, cy - p.gy0) } else { (cx - p.gx0, cy - sy - p.gy0) };
            let from_box = qx >= 0 && qx < p.gw && qy >= 0 && qy < p.gh && {
                let q = (qy * p.gw + qx) as usize;
                p.grid[q] == cb || p.cred[q] == cb
            };
            if !from_box {
                h = Some(if axis == 1 { (t_in, -(sx as f64), 0.0, cb) } else { (t_in, 0.0, -(sy as f64), cb) });
            }
        }
        if o >= 0 && o != s && alive[o as usize] != 0 {
            if let Some(h2) = circ(o as usize, t_in, t_out) {
                if h.map(|h| h2.0 < h.0).unwrap_or(true) {
                    h = Some(h2);
                }
            }
        }
        if h.is_some() {
            return h;
        }
        first = false;
        if tmx < tmy {
            t_in = tmx;
            tmx += tdx;
            cx += sx;
            axis = 1;
        } else {
            t_in = tmy;
            tmy += tdy;
            cy += sy;
            axis = 2;
        }
    }
    None
}

pub fn alive_of(p: &Pack) -> Vec<u8> {
    (0..p.n).map(|i| ((p.kind[i] == 1 || p.kind[i] == 2) && (p.res[i] == 0 || p.held[i] > 0)) as u8).collect()
}

/// harvest_sim.first_hits: names ('wall', 'bottom', or `type#id`) of the first `count` things the first worker hits.
pub fn first_hits(field: &Field, crew: &[Worker], launch: LaunchXY, stock: Option<&Stock>, count: usize) -> Vec<String> {
    let p = pack(field, &crew[..crew.len().min(1)], stock, 0.0, 1.0);
    let mut alive = alive_of(&p);
    let mut x = launch.0;
    let mut y = p.player_y;
    let an = (launch.1[0].powi(2) + launch.1[1].powi(2)).sqrt();
    let mut dx = launch.1[0] / an;
    let mut dy = launch.1[1] / an;
    let mut out = Vec::new();
    for _ in 0..count {
        let h = match raycast_pack(&p, &alive, x, y, dx, dy, 1e9) {
            Some(h) => h,
            None => break,
        };
        let (th, nx, ny, s) = h;
        out.push(if s == BOTTOM {
            "bottom".to_string()
        } else if s < 0 {
            "wall".to_string()
        } else {
            field.name[s as usize].clone()
        });
        if s >= 0 && p.res[s as usize] != 0 && p.held[s as usize] <= 1 {
            alive[s as usize] = 0;
        }
        let hx = x + dx * th;
        let hy = y + dy * th;
        let d2 = dx * nx + dy * ny;
        dx -= 2.0 * d2 * nx;
        dy -= 2.0 * d2 * ny;
        let rn = (dx * dx + dy * dy).sqrt();
        dx /= rn;
        dy /= rn;
        x = hx + dx * SKIN;
        y = hy + dy * SKIN;
    }
    out
}

/// harvest_sim.simulate's dict for one traced harvest (paths for the overlay).
pub struct HarvestRun {
    pub bounces: Vec<i32>,
    pub took: Vec<i32>,
    pub bp: Vec<i32>,
    pub gold: i64,
    pub wall_bounces: i64,
    pub clock_start: f64,
    pub duration: f64,
    pub collected: IndexMap<String, f64>,
    pub workers: Vec<Value>,
    /// units each tile held at launch, build points each scaffold still needed, each worker's starting speed
    pub held: Vec<i32>,
    pub need: Vec<i32>,
    pub speed: Vec<f64>,
    /// units each tile regrew during the run (a pack with the town ticking in flight); empty without the tick
    pub regrown: Vec<i32>,
}

#[allow(clippy::too_many_arguments)]
pub fn simulate(
    field: &Field,
    crew: &[Worker],
    launch: LaunchXY,
    stock: Option<&Stock>,
    seed: u64,
    trace: bool,
    clock_extra: f64,
    speed_mult: f64,
    events: Option<&mut Vec<RunEvent>>,
) -> HarvestRun {
    let p = pack(field, crew, stock, clock_extra, speed_mult);
    let mut sc = RunScratch::default();
    let r = run_full(&p, launch.0, launch.1[0], launch.1[1], seed, trace, None, &mut sc, None, events);
    let held = p.held.clone();
    harvest_run_of(field, crew, &p, held, r)
}

/// A run's result as simulate returns it (the harvest view's and the replay's shape): `p` the pack it ran on, `held` the
/// units each tile held at its launch.
pub fn harvest_run_of(field: &Field, crew: &[Worker], p: &Pack, held: Vec<i32>, r: RunResult) -> HarvestRun {
    let regrown = r.regrown.clone();
    let mut collected: IndexMap<String, f64> = IndexMap::new();
    for i in 0..field.n {
        if r.took[i] != 0 {
            *collected.entry(field.res[i].clone().unwrap_or_default()).or_insert(0.0) += r.took[i] as f64;
        }
    }
    let workers = crew
        .iter()
        .enumerate()
        .map(|(k, w)| {
            let e = r.ends[k];
            let mut tk = serde_json::Map::new();
            for c in 1..=4 {
                if r.wt[k * 5 + c] != 0 {
                    tk.insert(rname(c as i32).into(), Value::from(r.wt[k * 5 + c]));
                }
            }
            json!({"char": w.ch, "end": if e < 0.0 { "returned" } else { "clock" }, "tEnd": e.abs(), "bounces": r.wb[k],
                   "took": tk, "path": r.paths.as_ref().map(|p| p[k].clone())})
        })
        .collect();
    HarvestRun {
        bounces: r.bounces,
        took: r.took,
        bp: r.bp,
        gold: r.gold,
        wall_bounces: r.wall_bounces,
        clock_start: p.clock0,
        duration: r.duration,
        collected,
        workers,
        held,
        regrown,
        need: p.need.clone(),
        speed: p.w_speed.clone(),
    }
}

#[cfg(test)]
mod frame_dt_tests {
    use super::*;

    /// The frames between a run's launches (its trace log's kind-0 events) at a fixed frame time, with the game's
    /// _physicsTime from pt0 (FieldOpts.physics_t0) or counted from 0.
    fn launch_gaps(hz: f64, pt0: Option<f64>) -> Option<Vec<i64>> {
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::score::build_start;
        use std::sync::Arc;
        let repo = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let g = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")).ok()?;
        let sv = std::fs::read_to_string(repo.join("data/fixtures/bench/town-0230.json")).ok()?;
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
        let o = ScoreOpts::default();
        let ctx = ctx_for(gd.clone(), town.clone(), &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        let l = st.start.clone();
        let crew = crew_from_save(&town, &[], None);
        let (ce, sm) = town_bonuses(&gd, &l, None);
        let dt = fixed_frame_dt(hz).unwrap();
        let fo = FieldOpts { frame_dt: Some(dt), fps: Some(1.0 / dt), frame_jitter: Some(0.0), frame_double: Some(0.0),
                             frame_triple: Some(0.0), exact_f32: true, physics_t0: pt0, ..ctx.field_opts() };
        let p = pack(&Field::new(&gd, &l, &st.tiles, &town, None, &fo), &crew, None, ce, sm);
        let mut sc = RunScratch { log: Some(Vec::new()), ..Default::default() };
        let xr = crate::sim::launch_range(&st.tiles);
        let t = radians(70.0);
        run_full(&p, (xr.0 + xr.1) / 2.0, cos(t), sin(t), 1, false, None, &mut sc, None, None);
        let ts: Vec<f64> = sc.log.unwrap().iter().filter(|e| e.kind == 0).map(|e| e.t).collect();
        Some(ts.windows(2).map(|w| ((w[1] - w[0]) / dt).round() as i64).collect())
    }

    #[test]
    fn launch_gaps_follow_the_games_f32_physics_time() {
        // 1/240 s: 72 frames make 0.30000001 s. Counted from 0 the gap is 72 frames; from the game's _physicsTime of his
        // 15:10 harvest (11.4795 s at the first launch) the f32 sum makes it 73, as the game's memory trace shows
        // (data/fixtures/harvests/n-20261204-1510: 0.30416203 s between launches)
        let Some(zero) = launch_gaps(240.0, None) else { return };
        assert!(zero.len() >= 3 && zero.iter().all(|&g| g == 72), "{zero:?}");
        let game = launch_gaps(240.0, Some(11.4795074)).unwrap();
        assert!(game.iter().all(|&g| g == 73), "{game:?}");
        // an exact rate (helper/fixeddt.py exact_rate: 172 fps for a 240 Hz monitor) has the same gap at any session time
        let a = launch_gaps(172.0, None).unwrap();
        for t0 in [11.4795074, 3600.25, 28000.5] {
            assert_eq!(launch_gaps(172.0, Some(t0)).unwrap(), a, "172 fps from {t0} s");
        }
        assert!(a.iter().all(|&g| g == 52), "{a:?}");
    }

    #[test]
    fn fast_frame_is_two_exact_passes_with_no_debt_and_a_safe_launch_gap() {
        let dt = fast_frame_dt();
        assert_eq!(dt, (5644800.0f64 * (1.0 / CAPTURE_RATE)) as f32 as f64);
        assert_eq!(dt, 0.04f32 as f64);
        // TimeMgr.MyUpdate in f32: debt 0 + dt; fixed step f32 1/60; n = floor((double)(debt / step)), at most 3
        let (debt, step) = (dt as f32, FIXED_STEP as f32);
        assert!(debt >= step);
        let n = ((debt / step) as f64).floor() as i64;
        assert_eq!(n, 2);
        let pass = debt / n as f32;
        assert_eq!(pass, 0.02f32);
        assert_eq!(debt - pass - pass, 0.0, "no time debt carried to the next frame");
        // the engine's own split (simulate_run) agrees
        assert_eq!(((dt / FIXED_STEP).floor() as i64).min(MAX_PASSES), 2);
        assert_eq!(dt / 2.0, 0.02f32 as f64);
        // launch gap: frame 7 is 0.02 s short of 0.3 s, frame 8 0.02 s past it (in f32 accumulation from any start
        // under 2^14 s of physics time, a drift of at most 16 x half an ulp, 0.008 s)
        assert!(7.0 * dt < LAUNCH_GAP - 0.019 && 8.0 * dt > LAUNCH_GAP + 0.019);
        let mut worst = 0.0f64;
        for start in [0.0f32, 1.0, 100.0, 1000.0, 4000.0, 16000.0] {
            let mut t = start;
            let mut k = 0;
            while t - start < 0.3f32 {
                t += pass;
                t += pass;
                k += 1;
            }
            assert_eq!(k, 8, "launch frame from physics time {start}");
            worst = worst.max(((t - start) as f64 - 8.0 * dt).abs());
        }
        assert!(worst < 0.019, "{worst}");
    }

    #[test]
    fn fixed_frame_dt_is_the_games_count() {
        // the helper's values (helper/fixeddt_test.py test_count_rounding)
        assert_eq!(fixed_frame_dt(240.0), Some((588000.0f64 * (1.0 / CAPTURE_RATE)) as f32 as f64));
        assert_eq!(fixed_frame_dt(240.0), Some((1.0f64 / 240.0) as f32 as f64));
        assert_eq!(fixed_frame_dt(165.0), Some((855273.0f64 * (1.0 / CAPTURE_RATE)) as f32 as f64));
        assert_eq!(fixed_frame_dt(144.0), Some((980000.0f64 * (1.0 / CAPTURE_RATE)) as f32 as f64));
        assert_eq!(fixed_frame_dt(60.0), Some((1.0f64 / 60.0) as f32 as f64));
        // 141120000 / 1024 = 137812.5: half to even, as the helper's round()
        assert_eq!(fixed_frame_dt(1024.0), Some((137812.0f64 * (1.0 / CAPTURE_RATE)) as f32 as f64));
        for bad in [0.0, 0.5, -60.0, f64::NAN, f64::INFINITY] {
            assert_eq!(fixed_frame_dt(bad), None, "{bad}");
        }
    }
}

#[cfg(test)]
mod clock_scale_tests {
    use super::*;
    use crate::layout::{ctx_for, ScoreOpts};
    use crate::score::build_start;
    use std::sync::Arc;

    /// The bench town of 02:30 packed for one exact run (fixed 1/172 s frame time, f32 physics, no jitter) with
    /// FieldOpts.clock_scale `scale`; with `tick` the town's idle tick runs in the harvest too (the save's timers, a fixed
    /// phase). Returns the pack and the launch x (the bottom row's middle). None: a fixture is missing.
    fn packed(scale: Option<f64>, tick: bool) -> Option<(Pack, f64)> {
        let repo = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let g = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")).ok()?;
        let sv = std::fs::read_to_string(repo.join("data/fixtures/bench/town-0230.json")).ok()?;
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
        let o = ScoreOpts::default();
        let ctx = ctx_for(gd.clone(), town.clone(), &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        let l = st.start.clone();
        let crew = crew_from_save(&town, &[], None);
        let (ce, sm) = town_bonuses(&gd, &l, None);
        let dt = fixed_frame_dt(172.0).unwrap();
        let fo = FieldOpts { frame_dt: Some(dt), fps: Some(1.0 / dt), frame_jitter: Some(0.0), frame_double: Some(0.0),
                             frame_triple: Some(0.0), exact_f32: true, clock_scale: scale, ..ctx.field_opts() };
        let mut p = pack(&Field::new(&gd, &l, &st.tiles, &town, None, &fo), &crew, None, ce, sm);
        if tick {
            let plan = crate::towntick::idle_plan(&gd, &l, &town, None, &Default::default());
            let timer = crate::towntick::TownTimers::from_save(&plan, &l, &town).timer;
            p.tick = Some(Arc::new(TickPack { plan, timer, phase: Some(0.25), prev_dt: p.dt, pre_ticks: 0 }));
        }
        let xr = crate::sim::launch_range(&st.tiles);
        Some((p, (xr.0 + xr.1) / 2.0))
    }

    #[test]
    fn clock_scale_halves_only_the_clock() {
        let Some((one, _)) = packed(None, false) else { return };
        let (unit, _) = packed(Some(1.0), false).unwrap();
        let (half, _) = packed(Some(0.5), false).unwrap();
        assert!(one.clock0 > 0.0);
        assert_eq!(unit.clock0, one.clock0, "clock_scale 1 is the game's clock");
        assert_eq!(half.clock0, one.clock0 * 0.5, "clock_scale 0.5: half the clock, exactly");
        assert_eq!((half.nw, &half.w_speed, &half.held), (one.nw, &one.w_speed, &one.held));
        assert_eq!((&half.need, &half.w_pierce, half.dt, half.town_mult), (&one.need, &one.w_pierce, one.dt, one.town_mult));
        // a scale that is not a positive finite number is the game's clock
        for bad in [0.0, -0.5, f64::NAN, f64::INFINITY] {
            assert_eq!(packed(Some(bad), false).unwrap().0.clock0, one.clock0, "clock_scale {bad}");
        }
        // the context's default (ScoreCtx.clock_scale 1) packs the game's clock
        assert_eq!(unit.clock0, one.clock0);
    }

    /// A harvest on the game's clock is the short-clock harvest and then more of the same flight: the same launch on half
    /// the clock ends no later, and takes no more from any building and adds no more build points to any, than on the
    /// whole clock (without and with the town's idle tick).
    #[test]
    fn half_clock_harvest_is_a_prefix_of_the_full_one() {
        for tick in [false, true] {
            let Some((full, lx)) = packed(None, tick) else { return };
            let (half, _) = packed(Some(0.5), tick).unwrap();
            for deg in [55.0, 70.0, 101.0] {
                let t = radians(deg);
                let run = |p: &Pack| run_full(p, lx, cos(t), sin(t), 1, false, None, &mut RunScratch::default(), None, None);
                let (a, b) = (run(&half), run(&full));
                let what = format!("tick {tick}, aim {deg} deg");
                assert!(a.duration <= b.duration, "{what}: half-clock run ends at {} s, full at {} s", a.duration, b.duration);
                assert!(a.duration < b.duration, "{what}: the half clock ended no sooner ({} s)", a.duration);
                for i in 0..full.n {
                    assert!(a.took[i] <= b.took[i], "{what}: building {i} took {} on half the clock, {} on all of it", a.took[i], b.took[i]);
                    assert!(a.bp[i] <= b.bp[i], "{what}: building {i} {} build points on half the clock, {} on all of it", a.bp[i], b.bp[i]);
                }
                eprintln!("{what}: duration {:.2} / {:.2} s, took {} / {}, bp {} / {}", a.duration, b.duration,
                          a.took.iter().sum::<i32>(), b.took.iter().sum::<i32>(), a.bp.iter().sum::<i32>(), b.bp.iter().sum::<i32>());
            }
        }
    }
}

#[cfg(test)]
mod bp_until_tests {
    use super::*;
    use crate::layout::{ctx_for, ScoreOpts};
    use crate::score::build_start;
    use std::sync::Arc;

    const FIXTURE: &str = "data/fixtures/bench/town-1741-reference.json";

    /// The score's own one exact run of the bench town's start (helper aim; sim::path_info's pack, stock and launch) with
    /// ScoreCtx.bp_until `until`: the pack, the stock and the launch. None: a fixture is missing.
    fn packed(until: Option<f64>) -> Option<(Pack, Vec<i32>, (f64, f64, f64))> {
        let repo = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let g = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")).ok()?;
        let sv = std::fs::read_to_string(repo.join(FIXTURE)).ok()?;
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
        let o = ScoreOpts { aim: Some(AimMode::Scripted), ..ScoreOpts::default() };
        let mut ctx = ctx_for(gd.clone(), town.clone(), &o);
        if let Some(u) = until {
            ctx.bp_until = u;
        }
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        let (l, tiles, launch) = (&st.start, &st.tiles, ctx.launch.clone());
        let bmask = crate::sim::stage_mask(l, false);
        let stage = crate::sim::stage_of(l, &bmask);
        let field = crate::sim::field_for(&ctx, l, tiles, &stage, &launch);
        let crew = crate::sim::stage_crew(&ctx, l, &bmask, &launch);
        let (ce, sm) = town_bonuses(&gd, l, Some(&stage));
        let stock = sample_stock(&crate::sim::stock_model(&ctx, l, tiles, false), None);
        let p = crate::sim::tick_pack(&ctx, l, &stage, &field, &crew, ce, sm, false).unwrap_or_else(|| pack(&field, &crew, None, ce, sm));
        let held: Vec<i32> = (0..field.n).map(|i| stock.get(&i).map(|v| v.trunc().max(0.0) as i32).unwrap_or(p.held[i])).collect();
        let (lx, [ax, ay]) = crate::sim::score_launches(&ctx, &launch, Some(1))[0];
        Some((p, held, (lx, ax, ay)))
    }

    /// bp_until 1 (or unset, or out of range) packs no cut: the run is the run as before, point for point. A small bp_until
    /// changes nothing in the flight (bounces, takes, gold, end) and counts exactly the build points the run's own
    /// timeline gives by bp_until x the clock: never more than the whole run, and fewer where points come later.
    #[test]
    fn bp_until_counts_only_the_early_points() {
        let Some((full, held, (lx, ax, ay))) = packed(None) else { return };
        assert_eq!(full.bp_cut, f64::INFINITY, "the default: every point counts");
        for same in [Some(1.0), Some(1.5), Some(f64::NAN), Some(-0.2)] {
            assert_eq!(packed(same).unwrap().0.bp_cut, f64::INFINITY, "bp_until {same:?}");
        }
        let run = |p: &Pack, ev: Option<&mut Vec<RunEvent>>| run_full(p, lx, ax, ay, 0, false, Some(&held), &mut RunScratch::default(), None, ev);
        let mut ev: Vec<RunEvent> = Vec::new();
        let a = run(&full, Some(&mut ev));
        let one = run(&packed(Some(1.0)).unwrap().0, None);
        assert_eq!((&one.bp, &one.took, one.gold, one.duration), (&a.bp, &a.took, a.gold, a.duration), "bp_until 1 is the run");
        let mut fewer = 0;
        for until in [0.02, 0.1, 0.4] {
            let (early, h2, _) = packed(Some(until)).unwrap();
            assert_eq!((early.clock0, &h2), (full.clock0, &held), "the clock and the stock are the game's");
            assert_eq!(early.bp_cut, until * full.clock0);
            let b = run(&early, None);
            let what = format!("bp_until {until}");
            assert_eq!((&b.bounces, &b.took, b.gold, b.duration, &b.ends), (&a.bounces, &a.took, a.gold, a.duration, &a.ends), "{what}: the flight");
            let mut want = vec![0i32; full.n];
            for &(te, _, s, k, amt) in &ev {
                if k == 2 && te <= early.bp_cut {
                    want[s as usize] += amt as i32;
                }
            }
            assert_eq!(b.bp, want, "{what}: the points given by {} s", early.bp_cut);
            for i in 0..full.n {
                assert!(b.bp[i] <= a.bp[i], "{what}: building {i} {} early points, {} in the whole run", b.bp[i], a.bp[i]);
            }
            let (sa, sb) = (a.bp.iter().sum::<i32>(), b.bp.iter().sum::<i32>());
            fewer += (sb < sa) as usize;
            eprintln!("{what}: cut {:.2} of {:.2} s, build points {sb} of {sa}", early.bp_cut, a.duration);
        }
        assert!(fewer > 0, "the fixture gives no build point late: the test shows nothing");
    }

    /// The score: bp_until 1 scores as the default context, and a score made with a small bp_until is never served from the
    /// cache to the default (sim.rs harvest cache key), nor the other way round.
    #[test]
    fn bp_until_score_and_cache() {
        let repo = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (Ok(g), Ok(sv)) = (std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")), std::fs::read_to_string(repo.join(FIXTURE))) else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
        let o = ScoreOpts { aim: Some(AimMode::Scripted), ..ScoreOpts::default() };
        let mut ctx = ctx_for(gd.clone(), town.clone(), &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        let ln = ctx.launch.clone();
        let score = |c: &crate::score::ScoreCtx| crate::score::total_score(c, &st.start, &st.tiles, &st.base, &ln).0;
        let s0 = score(&ctx);
        ctx.bp_until = 1.0;
        assert_eq!(score(&ctx), s0, "bp_until 1 is the default");
        ctx.bp_until = 0.02;
        let s_early = score(&ctx);
        ctx.bp_until = 1.0;
        assert_eq!(score(&ctx), s0, "back on 1: the default's score, not the early one's");
        // a fresh context on the early setting scores as the one that switched (no cached default score was reused)
        let mut c2 = ctx_for(gd.clone(), town.clone(), &o);
        c2.bp_until = 0.02;
        assert_eq!(score(&c2), s_early);
        eprintln!("score: every point {s0}, the first 2 % of the clock's points {s_early}");
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// UnityRand against UnityPlayer.dll's own code (emulated, helper/rngread_test.py's vectors): InitState(2026),
    /// value x3, RandomRangeInt(1, 3) x3, RandomRangeInt(1, 5) x3, then the state.
    #[test]
    fn unity_rand_is_the_games() {
        let mut s = [2026u32, 0, 0, 0];
        for i in 1..4 {
            s[i] = s[i - 1].wrapping_mul(0x6C07_8965).wrapping_add(1);
        }
        let mut u = UnityRand::new(s);
        let v: Vec<f32> = (0..3).map(|_| u.value()).collect();
        assert_eq!(v, vec![0.3136804401874542f32, 0.23894992470741272, 0.8843806982040405]);
        let r: Vec<i32> = [3, 3, 3, 5, 5, 5].iter().map(|&b| u.range_int(1, b)).collect();
        assert_eq!(r, vec![1, 2, 1, 1, 3, 1]);
        for _ in 0..3 {
            u.next(); // Range(-0.25, 0.25): one draw each
        }
        assert_eq!(u.s, [2282707756, 2258883016, 3478777617, 1149612671]);
        assert_eq!(u.draws, 12);
    }

    /// The score's trap check (layout.trap_runs): a run whose worker passed the limit is left out of the means only when
    /// it lifts them; a trapped run below the others stays in; with no trapped run (or all trapped) the means are
    /// aggregate_runs' exactly.
    #[test]
    fn trap_lift_left_out() {
        let res = vec![Some("kWheat".to_string()), Some("kStone".to_string())];
        let run = |w: i32, s: i32, wb: i32| RunCore { bounces: vec![1, 1], took: vec![w, s], bp: vec![0, 0], gold: 0, max_wb: wb, wedge: vec![], slow: vec![], town: None };
        let rule = TrapRule { limit: 1500, w_took: vec![1.0, 2.0], w_bp: 1.0, w_gold: 1.0 };
        let (a, b, t) = (run(10, 1, 200), run(12, 1, 300), run(40, 5, 2400));
        let all = aggregate_runs_trap(&res, 2, &[&a, &b, &t], Some(&rule));
        assert_eq!((all.trapped, all.runs, all.collected["kWheat"]), (1, 2, 11.0));
        let low = run(0, 0, 2400);
        let kept = aggregate_runs_trap(&res, 2, &[&a, &b, &low], Some(&rule));
        assert_eq!((kept.trapped, kept.runs), (0, 3));
        let off = aggregate_runs_trap(&res, 2, &[&a, &b, &t], None);
        assert_eq!((off.trapped, off.runs), (0, 3));
        let plain = aggregate_runs(&res, 2, [&a, &b].into_iter());
        let clean = aggregate_runs_trap(&res, 2, &[&a, &b], Some(&rule));
        assert_eq!(plain.collected, clean.collected);
        let only = aggregate_runs_trap(&res, 2, &[&t], Some(&rule));
        assert_eq!((only.trapped, only.runs), (0, 1));
    }

    /// rot_edges against the face tilts measured on the 3 Dec traces (sim-trace-4): the Hovel #86 (rot 1, box 1x3 at
    /// (16, 4)) bottom face normal x in [-4.242, -4.224]e-7, the Single Family Home #34 (rot 3, L of cells (12,2),
    /// (13,1), (13,2)) top face in [-1.136, -1.04]e-7 with its +x faces exact; every normal outward, straight runs whole.
    #[test]
    fn rotated_edges_match_the_game() {
        let hov = rot_edges(&[(16, 4), (16, 5), (16, 6)], (16.0 * TILE, 5.0 * TILE), 1);
        let hov: FxHashMap<_, _> = hov.into_iter().collect();
        assert_eq!(hov.len(), 8);
        let bottom = hov[&(16, 4, 2)];
        assert!((-4.242e-7..=-4.224e-7).contains(&bottom[2]), "{:e}", bottom[2]);
        // one straight run per side: the three -x faces share their start vertex
        assert_eq!(hov[&(16, 4, 0)][..2], hov[&(16, 6, 0)][..2]);
        let sfh = rot_edges(&[(12, 2), (13, 1), (13, 2)], (12.5 * TILE, 1.5 * TILE), 3);
        let sfh: FxHashMap<_, _> = sfh.into_iter().collect();
        let top = sfh[&(13, 2, 3)];
        assert!((-1.136e-7..=-1.04e-7).contains(&top[2]), "{:e}", top[2]);
        assert_eq!(sfh[&(13, 1, 1)][3], 0.0);
        for (r, cells) in [(1, vec![(0, 0), (1, 0), (1, 1)]), (2, vec![(0, 0), (1, 0), (1, 1)]), (3, vec![(0, 0), (0, 1), (0, 2)])] {
            for ((_, _, face), e) in rot_edges(&cells, (1.0, 1.0), r) {
                let (wx, wy) = [(-1.0, 0.0), (1.0, 0.0), (0.0, -1.0), (0.0, 1.0)][face as usize];
                assert!(e[2] * wx + e[3] * wy > 0.999, "rot {r} face {face}: normal {:?} not outward", &e[2..]);
            }
        }
    }

    /// Collider audit over the game's whole building catalogue (data/buildings.json, read from BuildingInfo: 125 types,
    /// resource tiles such as the Grand Tree, Granite Slab and Dense Wheat included). The game has one building collider
    /// (the ColWrapper prefab of BuildingObj), whose shape RefreshCollider sets from the type alone, the same for a scaffold,
    /// an upgrading and a finished building. For every type: the engine's game data has the catalogue's collider type,
    /// tile size and InnerGrid; a box covers its whole footprint and a polygon its outline (colliders_cover_the_games_outlines);
    /// a circle (Boulder, Gatherer's Hut, Log Cabin, Guild Hall) is square, radius tile width x 0.5625 centred on the tile
    /// box at every rotation, and also stands in the cells its InnerGrid leaves out where it reaches them.
    #[test]
    fn every_catalogue_type_has_the_games_collider() {
        use std::path::PathBuf;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gd = GameData::from_json_str(&std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")).unwrap()).unwrap();
        let cat: serde_json::Map<String, Value> =
            serde_json::from_str(&std::fs::read_to_string(repo.join("data/buildings.json")).unwrap()).unwrap();
        assert_eq!(cat.len(), 125, "the game's catalogue changed size: audit the new types");
        assert_eq!(gd.buildings.len(), cat.len(), "every catalogue type in the engine's game data");
        let truthy_json_value = |v: &Value| -> bool { v.as_bool().unwrap_or(false) || v.as_i64().is_some_and(|n| n != 0) };
        let mut circles = Vec::new();
        for (ty, c) in cat.iter() {
            let def = gd.def(ty);
            let ts: Vec<i64> = c["tile_size"].as_array().unwrap().iter().map(|v| v.as_i64().unwrap()).collect();
            assert_eq!(def.collider, c["collider_type"].as_i64(), "{ty}: collider type");
            assert_eq!(def.tile_size.map(|t| t.to_vec()), Some(ts.clone()), "{ty}: tile size");
            let grid = |v: &Value| -> Option<Vec<Vec<bool>>> {
                v.as_array().map(|g| g.iter().map(|col| col.as_array().unwrap().iter().map(truthy_json_value).collect()).collect())
            };
            let mine = def.inner_grid.as_ref().map(|g| g.iter().map(|col| col.iter().map(truthy_json_value).collect()).collect());
            assert_eq!(mine, grid(&c["inner_grid"]), "{ty}: InnerGrid");
            if def.collider != Some(2) {
                continue;
            }
            circles.push(ty.clone());
            assert_eq!(ts[0], ts[1], "{ty}: a circle on a non-square tile box (the radius rule takes the width)");
            for rot in 0..4 {
                let b = Bld { id: 1, ty: ty.clone(), x: 20, y: 0, rot, lvl: 0, state: "kScaffold".into(), planned: false };
                let (cx, cy) = centre(&gd, &b);
                let r = circle_radius(&gd, &b, false);
                assert_eq!(r, ts[0] as f64 * 0.5625, "{ty} rot {rot}: radius");
                let (x0, y0) = (20.0 * TILE - HALF, -HALF);
                assert!((cx - (x0 + ts[0] as f64 * HALF)).abs() < 1e-12 && (cy - (y0 + ts[1] as f64 * HALF)).abs() < 1e-12, "{ty} rot {rot}: centre");
                let own = crate::geometry::cells_of(&gd, &b).len() as i64;
                let over = circle_overlay_cells(&gd, &b, (cx, cy, r)).len() as i64;
                if own < ts[0] * ts[1] {
                    assert_eq!(own + over, ts[0] * ts[1], "{ty} rot {rot}: the circle also stands in the cells its grid leaves out");
                }
            }
        }
        circles.sort();
        assert_eq!(circles, ["kBoulder", "kGuildHall", "kIdleLauncher", "kLogCabin"]);
    }

    /// Collider audit (5 Dec, harvest job 1c0dee): every polygon building's convex pieces cover exactly the game's own
    /// outline (BuildingInfo.PolyColPoints, data/poly_col_points.json) at every rotation, and so does every
    /// position-dependent piece set (POLY_EXC, row 0 included): the pieces' areas add up to the outline's area, each piece
    /// is convex, and each piece lies inside the outline's box. A polygon type without pieces is one convex shape (its
    /// outline is a rectangle or a HULLS shape); every box type with gaps in its InnerGrid fills them (box_extra_cells).
    #[test]
    fn colliders_cover_the_games_outlines() {
        use crate::polypieces::{EXC_SETS, POLY_EXC, POLY_PIECES};
        use std::path::PathBuf;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gd = GameData::from_json_str(&std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")).unwrap()).unwrap();
        let pts: serde_json::Map<String, Value> =
            serde_json::from_str(&std::fs::read_to_string(repo.join("data/poly_col_points.json")).unwrap()).unwrap();
        let area = |p: &[(f64, f64)]| -> f64 {
            (0..p.len()).map(|i| { let (a, b) = (p[i], p[(i + 1) % p.len()]); a.0 * b.1 - b.0 * a.1 }).sum::<f64>() / 2.0
        };
        let convex = |p: &[(f64, f64)]| -> bool {
            let n = p.len();
            let cr: Vec<f64> = (0..n).map(|i| {
                let (a, b, c) = (p[i], p[(i + 1) % n], p[(i + 2) % n]);
                (b.0 - a.0) * (c.1 - b.1) - (b.1 - a.1) * (c.0 - b.0)
            }).collect();
            cr.iter().all(|&c| c >= -1e-9) || cr.iter().all(|&c| c <= 1e-9)
        };
        let mut checked = 0;
        let mut polys = 0;
        for (ty, def) in gd.buildings.iter() {
            let fp = gd.footprint(ty, 0);
            if def.collider == Some(0) {
                for r in 0..4 {
                    let b = Bld { id: 1, ty: ty.clone(), x: 20, y: 0, rot: r, lvl: 0, state: "kNormal".into(), planned: false };
                    let n = crate::geometry::cells_of(&gd, &b).len() + box_extra_cells(&gd, &b).len();
                    assert_eq!(n as i64, fp.w * fp.h, "{ty} rot {r}: a box collider covers its whole footprint");
                }
                continue;
            }
            if def.collider != Some(1) {
                continue;
            }
            polys += 1;
            let Some(outline) = pts.get(ty.as_str()).and_then(|v| v.as_array()) else { panic!("{ty}: no PolyColPoints") };
            let outline: Vec<(f64, f64)> =
                outline.iter().map(|q| (q[0].as_f64().unwrap(), q[1].as_f64().unwrap())).collect();
            let want = area(&outline).abs();
            let Some((_, per_rot)) = POLY_PIECES.iter().find(|(t, _)| *t == ty.as_str()) else {
                // one convex shape: an off-grid hull, or a full rectangle (cells = the footprint)
                let hull = HULLS.iter().any(|(t, _)| *t == ty.as_str());
                assert!(hull || convex(&outline), "{ty}: no pieces, not a hull, and its outline is not convex");
                continue;
            };
            let (w, h) = (fp.w as f64, fp.h as f64);
            let mut sets: Vec<(String, usize, &[&[(i8, i8)]])> = (0..4).map(|r| (format!("rot {r}"), r, per_rot[r])).collect();
            for e in POLY_EXC.iter().filter(|e| e.0 == ty.as_str()) {
                sets.push((format!("exception rot {} at ({}, {}..{})", e.1, e.2, e.3, e.4), e.1 as usize, EXC_SETS[e.5 as usize]));
            }
            for (what, r, set) in sets {
                let (rw, rh) = if r % 2 == 1 { (h, w) } else { (w, h) };
                let mut sum = 0.0;
                for piece in set.iter() {
                    let p: Vec<(f64, f64)> = piece.iter().map(|&(u, v)| (u as f64, v as f64)).collect();
                    assert!(convex(&p), "{ty} {what}: a piece is not convex: {p:?}");
                    assert!(p.iter().all(|&(u, v)| (0.0..=rw).contains(&u) && (0.0..=rh).contains(&v)), "{ty} {what}: a piece leaves the footprint");
                    sum += area(&p).abs();
                }
                assert!((sum - want).abs() < 1e-9, "{ty} {what}: pieces cover {sum} tiles, the game's outline {want}");
                checked += 1;
            }
        }
        assert!(polys > 50 && checked > 4 * 40, "audited {polys} polygon types, {checked} piece sets");
    }

    /// A box collider fills its whole footprint (box_extra_cells): the Exorcist (3x2, a 3x3 placeholder InnerGrid that
    /// keeps 4 cells) at rot 3 at (9, 8), as in 5 Dec cycles 79 and 80, also has its corners (9, 8) and (9, 10); a full
    /// box type has none to add, nor does a polygon.
    #[test]
    fn box_colliders_fill_their_footprint() {
        use std::path::PathBuf;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let b = |ty: &str, x: i64, y: i64, rot: i64| Bld { id: 1, ty: ty.into(), x, y, rot, lvl: 0, state: "kNormal".into(), planned: false };
        let mut extra = box_extra_cells(&gd, &b("kExorcist", 9, 8, 3));
        extra.sort();
        assert_eq!(extra, vec![(9, 8), (9, 10)]);
        assert!(box_extra_cells(&gd, &b("kIdleStoneMine", 17, 9, 0)).is_empty());
        assert!(box_extra_cells(&gd, &b("kStoneDomain", 12, 5, 1)).is_empty());
    }

    /// A rotated circle collider's radius (circle_radius32) against the game: the Guild Hall #50 (rot 3, radius 1.125)
    /// of n-20261203-0640, workers 1 and 2's first hits on it. The ball's f32 state before each hit (as the replay has
    /// it, bit-exact to that point) gives the game's outgoing aim bits with the radius 2 ulps up (Unity's lossy scale
    /// 1.0000002 of the rotated ColWrapper) and not with 1.125 itself. Rot 0 and rot 2 keep the radius as it is.
    #[test]
    fn launch_speed_matches_the_game() {
        // the B lines' speeds after the first bounce (launch + 0.2 in f32): 6.7, 8 and, for a +40 % worker under a 30 %
        // Road Keeper, 9.299999 (n-20261203-1620 worker 3), which 9.1 + 0.2 = 9.3 is not
        for (mult, game) in [(1.0, 6.7f32), (1.2, 8.0), (1.4, 9.299999)] {
            assert_eq!(launch_speed32(1.3, mult) as f32 + ACCEL as f32, game, "+{mult}");
        }
        assert_ne!((BASE_SPEED * 1.3 * 1.4) as f32 + ACCEL as f32, 9.299999f32);
    }

    #[test]
    fn scene_walls_in_f32() {
        // chunk (1, 0) and (2, 0) bought: the covers of (0, 0) and (1, 1) are the left wall and the top
        let mut tiles = Tiles::default();
        for x in 8..24 {
            for y in 0..6 {
                tiles.insert(tkey(x, y));
            }
        }
        let w = scene_walls32(&tiles);
        assert!(w.iter().any(|b| b.2 as f32 == 8.43f32), "the cover of chunk (0, 0)");
        // level2's Chunk_Base_Cover_Placed_*: y centre 9.459, half 3.375, in f32 one ulp under 6.084
        assert!(w.iter().any(|b| b.1 == (9.459f32 - 3.375f32) as f64 && (b.1 as f32) < 6.084f32), "{w:?}");
        for (a, b) in scene_walls(&tiles).iter().zip(&w) {
            assert!((a.0 - b.0).abs() < 1e-5 && (a.1 - b.1).abs() < 1e-5 && (a.2 - b.2).abs() < 1e-5 && (a.3 - b.3).abs() < 1e-5);
        }
    }

    #[test]
    fn bounce_speed_bonus_matches_the_game() {
        // Haunted House (+30 %), then the bounce's +0.2: speeds before and after, from the traces
        for (a, b) in [(12.899994f32, 16.969992f32), (8.699998, 11.509996), (9.0999975, 12.029996)] {
            assert_eq!(mult32(1.3) * a + 0.2f32, b, "{a}");
        }
    }

    #[test]
    fn board_wall_normal_matches_the_game() {
        // m0346's bounces off TopWall (bottom face y 33.025): the aims before and after, from the trace
        let (nx, ny) = wall_normal32(0.0, -1.0, (36.4f32 - 3.375f32) as f64);
        for (i, o) in [
            ((0.5404462f32, 0.84137857f32), (0.540446341f32, -0.8413785f32)),
            ((0.140503794, 0.990080178), (0.140503824, -0.9900802)),
            ((-0.51267767, 0.858581185), (-0.5126778, -0.8585811)),
        ] {
            let r = reflect32(0.0, 0.0, i.0, i.1, 1.0, i.0, i.1, 0.5, nx as f32, ny as f32);
            assert_eq!((r.2, r.3), o);
        }
        // the two lengths: edge x (1 / length) in f32; a cover's is exactly 1
        for (len, want) in [(119.25f32, 0.999_999_94f32), (124.2, 0.999_999_94), (9.0, 1.0), (6.75, 1.0), (106.6, 1.0)] {
            assert_eq!(len * (1.0 / len), want, "{len}");
        }
        assert_eq!(wall_normal32(1.0, 0.0, 8.43f32 as f64), (1.0, 0.0));
    }

    #[test]
    fn rotated_circle_radius_matches_the_game() {
        let r3 = circle_radius32(1.125, 3);
        assert_eq!(r3.to_bits(), 1.125f32.to_bits() + 2);
        assert_eq!(circle_radius32(1.125, 1), r3);
        assert_eq!(circle_radius32(1.125, 2), 1.125);
        assert_eq!(circle_radius32(1.125, 0), 1.125);
        assert_eq!(circle_radius32(0.5625, 4), 0.5625);
        // (x, y, aim x, aim y, dist, centre x, centre y) bits, then the game's outgoing aim bits
        let cases: [([u32; 7], [u32; 2]); 2] = [
            ([1097898096, 1065752260, 3208548298, 1059779063, 1032802444, 1096876032, 1071120384], [0x3f69c8e4, 0xbed09f0a]),
            ([1098017762, 1068480446, 3208766785, 3207014265, 1021605619, 1096876032, 1071120384], [0x3e8a49f2, 0xbf767c44]),
        ];
        let out = |v: &[u32; 7], r: f32| {
            let [x3, y3, ax, ay, d3, cx, cy] = v.map(f32::from_bits);
            let (ux, uy) = cast_dir32(ax, ay);
            let (p2x, p2y) = (x3 + ux * d3, y3 + uy * d3);
            let (f, nx, ny) = circle_cast32(x3, y3, p2x - x3, p2y - y3, cx, cy, r).expect("hit");
            let (_, _, ox, oy, _) = reflect32(x3, y3, ax, ay, d3, p2x, p2y, f, nx, ny);
            [ox.to_bits(), oy.to_bits()]
        };
        for (v, game) in cases {
            assert_eq!(out(&v, r3), game);
            assert_ne!(out(&v, 1.125), game);
        }
    }

    /// harvest_sim.py's selftest: Villa wheat at 25/h under a home drawing 24/h regrows 0.535 units between harvests
    /// (1.87/h). The fractional stock cap is rounded stochastically, the same 64 draws as Python and TypeScript.
    #[test]
    fn fractional_stock_cap() {
        let frac = (25.0 - 24.0) / 1.87;
        let model: Vec<StockParam> = vec![(5, frac, 25.0, 0.0), (6, 3.0, 10.0, 0.0), (7, 9.0, 40.0, 20.0)];
        let got: String = (0..64)
            .map(|k| {
                let mut r = PyRandom::from_i64(k + 1);
                let s = sample_stock(&model, Some(&mut r));
                assert_eq!(s[&6], 3.0);
                format!("{}", s[&5] as i64)
            })
            .collect();
        assert_eq!(got, "0100110001010010101101110110110011101100010001010101110101001101");
        let mid = sample_stock(&model, None);
        assert_eq!((mid[&5], mid[&6], mid[&7]), (1.0, 3.0, 1.0));
    }

    #[test]
    fn scripted_aim_lands_exactly() {
        // memory traces of 3 Dec: x exactly LastHarvestX, the angle within 0.046 degrees (spread +-0.05)
        let sp = AimMode::Scripted.spec();
        assert_eq!((sp.deg, sp.x, sp.dist), (0.05, 0.0, Dist::Uniform));
        assert_eq!(AimMode::Human.spec(), AimSpec { deg: 6.0, x: 0.5 * TILE, dist: Dist::Uniform });
        let a0 = 25.0f64.to_radians();
        let ls = aim_launches((18.98, [a0.cos(), a0.sin()]), 8, sp, 0, true);
        assert_eq!(ls.len(), 8);
        for (x, [ax, ay]) in ls {
            assert_eq!(x, 18.98);
            assert!((ay.atan2(ax) - a0).to_degrees().abs() <= 0.05 + 1e-12);
        }
    }

    /// The flight cast (free_flight) changes nothing: on every bench and pro town, at random launches, with the 1x1
    /// buildings shuffled about, a run that skips rays equals the run that casts one per frame, and it read at least
    /// what that run read (a superset only makes reuse.rs reuse a run less often).
    #[test]
    fn flight_cast_is_exact() {
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::score::build_start;
        use std::path::PathBuf;
        use std::sync::Arc;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let mut saves: Vec<PathBuf> = ["bench", "pro"]
            .iter()
            .flat_map(|d| std::fs::read_dir(repo.join("data/fixtures").join(d)).into_iter().flatten().flatten().map(|e| e.path()))
            .filter(|p| p.extension().is_some_and(|e| e == "json"))
            .collect();
        saves.sort();
        let (mut runs, mut extra, mut read) = (0, 0usize, 0usize);
        for sp in &saves {
            let town = Arc::new(Town::from_value(serde_json::from_str(&std::fs::read_to_string(sp).unwrap()).unwrap()).unwrap());
            let o = ScoreOpts::default();
            let ctx = ctx_for(gd.clone(), town.clone(), &o);
            let st = build_start(&ctx, &o.start_opts()).unwrap();
            let mut l = st.start.clone();
            let crew = crew_from_save(&town, &[], None);
            let (ce, sm) = town_bonuses(&gd, &l, None);
            let xr = crate::sim::launch_range(&st.tiles);
            let mut rnd = PyRandom::from_i64(7);
            let ones: Vec<usize> = (0..l.len()).filter(|&i| cells_of(&gd, &l[i]).len() == 1).collect();
            for shuffle in 0..4 {
                if shuffle > 0 {
                    let mut pos: Vec<(i64, i64, i64)> = ones.iter().map(|&i| (l[i].x, l[i].y, l[i].rot)).collect();
                    rnd.shuffle(&mut pos);
                    for (&i, q) in ones.iter().zip(pos) {
                        (l[i].x, l[i].y, l[i].rot) = q;
                    }
                }
                // the search's f64 movement, and the game's f32 (PackBuilder moving the buildings in both)
                for exact_f32 in [false, true] {
                let fo = FieldOpts { exact_f32, ..ctx.field_opts() };
                let field = Field::new(&gd, &l, &st.tiles, &town, None, &fo);
                let p = pack(&field, &crew, None, ce, sm);
                let fl = FieldOpts { frame_dt: Some(1.0 / 240.0), fps: Some(240.0), frame_jitter: Some(0.0), frame_double: Some(0.0), frame_triple: Some(0.0), ..fo.clone() };
                let pl = pack(&Field::new(&gd, &l, &st.tiles, &town, None, &fl), &crew, None, ce, sm);
                // the Fast harvest's frame (1/25 s: two 0.02 s passes a frame; 5 Dec, untested there before)
                let ff = FieldOpts { frame_dt: Some(fast_frame_dt()), fps: Some(FAST_FRAME_HZ), ..fl.clone() };
                let pf = pack(&Field::new(&gd, &l, &st.tiles, &town, None, &ff), &crew, None, ce, sm);
                let (mut a, mut b) = (RunScratch::default(), RunScratch { no_fly: true, ..Default::default() });
                for k in 0..6u64 {
                    let x = rnd.uniform(xr.0, xr.1);
                    let t = radians(rnd.uniform(20.0, 160.0));
                    let (mut sa, mut sb) = (Seen::new(&p), Seen::new(&p));
                    let ra = run_full(&p, x, cos(t), sin(t), k, true, None, &mut a, Some(&mut sa), None);
                    let rb = run_full(&p, x, cos(t), sin(t), k, true, None, &mut b, Some(&mut sb), None);
                    assert_eq!(format!("{ra:?}"), format!("{rb:?}"), "{} launch x {x} at {t}", sp.display());
                    for (u, v) in [(&sa.ray, &sb.ray), (&sa.pick, &sb.pick), (&sa.shape, &sb.shape)] {
                        for (q, w) in u.iter().zip(v.iter()) {
                            assert!(q >= w, "{}: a cell the full run read is not marked", sp.display());
                            extra += (q > w) as usize;
                            read += *w as usize;
                        }
                    }
                    runs += 1;
                    // fixed frame times: lazy flights == every ball moved every pass == no flights
                    let (mut d, mut e) = (RunScratch { no_lazy: true, ..Default::default() }, RunScratch::default());
                    let (mut sd, mut se) = (Seen::new(&p), Seen::new(&p));
                    let re = run_full(&pl, x, cos(t), sin(t), k, false, None, &mut e, Some(&mut se), None);
                    let rd = run_full(&pl, x, cos(t), sin(t), k, false, None, &mut d, Some(&mut sd), None);
                    let rf = run_full(&pl, x, cos(t), sin(t), k, false, None, &mut b, None, None);
                    assert_eq!(format!("{re:?}"), format!("{rd:?}"), "{} lazy, launch x {x} at {t}", sp.display());
                    assert_eq!(format!("{re:?}"), format!("{rf:?}"), "{} lazy against no flights, launch x {x} at {t}", sp.display());
                    let (mut g1, mut g2, mut g3) = (RunScratch::default(), RunScratch { no_lazy: true, ..Default::default() },
                                                    RunScratch { no_fly: true, ..Default::default() });
                    let f1 = run_full(&pf, x, cos(t), sin(t), k, false, None, &mut g1, None, None);
                    let f2 = run_full(&pf, x, cos(t), sin(t), k, false, None, &mut g2, None, None);
                    let f3 = run_full(&pf, x, cos(t), sin(t), k, false, None, &mut g3, None, None);
                    assert_eq!(format!("{f1:?}"), format!("{f2:?}"), "{} 25 Hz lazy, launch x {x} at {t}", sp.display());
                    assert_eq!(format!("{f1:?}"), format!("{f3:?}"), "{} 25 Hz lazy against no flights, launch x {x} at {t}", sp.display());
                }
                }
            }
        }
        eprintln!("flight cast: {runs} harvests on {} towns identical; {extra} extra cells marked over {read}", saves.len());
        assert!(runs > 100 || saves.is_empty());
    }

    #[test]
    fn ifloor_is_floor() {
        for v in [0.0, -0.0, 0.5, -0.5, 1.0, -1.0, -1.0000001, 41.999999999, 1e15, -1e15, 1e300, -1e300, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(ifloor(v), v.floor() as i64, "{v}");
        }
    }

    /// A box's extra cells (box_extra_cells) in PackBuilder::build and build_ray as in a fresh Field: an Exorcist at rot 3
    /// put with a Boulder in its corner (as #302 and #5 of 5 Dec cycles 79 and 80) takes the Boulder's cell in both.
    #[test]
    fn box_is_credited_on_its_outline_over_a_cell_in_its_gap() {
        // n-20261205-1934: the Iron Fortress #51 (plus shape at (12, 1)) has its cell (13, 1) in the gap of the Exorcist
        // #302's box (3x2 at (13, 0)). The cell stays the Fortress's (a ball standing in both ignores both), and a hit on
        // its faces on the Exorcist's outline is the Exorcist's, as the game counts it
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::score::build_start;
        use std::path::PathBuf;
        use std::sync::Arc;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let Ok(sv) = std::fs::read_to_string(repo.join("data/fixtures/harvests/n-20261205-1934/before.json")) else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
        let o = ScoreOpts::default();
        let ctx = ctx_for(gd.clone(), town.clone(), &o);
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        let l = st.start.clone();
        let at = |id: i64| l.iter().position(|b| b.id == id).unwrap() as i32;
        let (fort, exo) = (at(51), at(302));
        let fo = FieldOpts { exact_f32: true, ..ctx.field_opts() };
        let field = Field::new(&gd, &l, &st.tiles, &town, None, &fo);
        assert_eq!(field.cells.get(&tkey(13, 1)).copied(), Some(fort));
        assert_eq!(field.cred.get(&tkey(13, 1)).copied(), Some(exo));
        let crew = crew_from_save(&town, &[], None);
        let (ce, sm) = town_bonuses(&gd, &l, None);
        let q = pack(&field, &crew, None, ce, sm);
        // entering (13, 1) from the left, from (12, 1) (the Ball House's): the Exorcist's left face
        assert_eq!(credit_of(&q, fort, 13, 1, 1, 1, 0), exo);
        // entering it from below, from the Exorcist's own (13, 0): a face inside the box (a ray that started in the
        // box, which Box2D then ignores), the Fortress's
        assert_eq!(credit_of(&q, fort, 13, 1, 2, 0, 1), fort);
        let alive = alive_of(&q);
        let h = raycast_pack(&q, &alive, 13.556, 0.9, 1.0, 0.0, 5.0).unwrap();
        assert_eq!(h.3, exo, "{h:?}");
        let mut pb = PackBuilder::new(&gd, &field, &l, &crew, ce, sm);
        let b = pb.build(&gd, &l);
        assert_eq!((&b.grid, &b.cred), (&q.grid, &q.cred), "build");
        let mut p = q.clone();
        pb.build_ray(&gd, &l, &mut p);
        assert_eq!((&p.grid, &p.cred), (&q.grid, &q.cred), "build_ray");
    }

    /// A ray that starts inside one box stops on another box that reaches into the first one's cell (Box2D ignores only
    /// the colliders that hold the ray's origin). 8 Dec 04:57 (n-20261208-0457), 39.2 s: worker 0 pierced Granite Slab
    /// #156 and stood inside the Clinic #13 (cells 21..22 x 9..10) at (23.259, 11.534), heading (0.482, -0.876). The
    /// Exorcist #302's box (cells 20..21 x 7..9: it covers its grid gaps) reaches into the Clinic's cell (21, 9). The
    /// game's ball bounced on the Exorcist's top face there (y = 10.6875; its next sample stood at (23.798, 10.820),
    /// heading up); the run flew on through the Clinic to the Lab's top (y = 9.5625).
    #[test]
    fn a_ray_inside_one_box_stops_on_another_box_reaching_into_it() {
        let repo = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let read = |f: &str| std::fs::read_to_string(repo.join(f)).unwrap();
        let gd = GameData::from_json_str(&read("web/app/src/data/gamedata.json")).unwrap();
        let town = Town::from_json_str(&read("data/fixtures/harvests/n-20261208-0457/before.json")).unwrap();
        let l = crate::geometry::town_from_save(&town, &[]);
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let field = Field::new(&gd, &l, &tiles, &town, None, &FieldOpts { staff: Some(Default::default()), exact_f32: true, ..Default::default() });
        let crew = crew_from_save(&town, &[], None);
        let p = pack(&field, &crew, None, 0.0, 1.0);
        let alive = alive_of(&p);
        let at = |id: i64| l.iter().position(|b| b.id == id).unwrap() as i32;
        let (clinic, exorcist, lab) = (at(13), at(302), at(306));
        let (dx, dy) = (0.48218509554862976, -0.8760693669319153);
        // from inside the Clinic's upper row: the Exorcist's top face, its normal up
        let h = raycast_pack(&p, &alive, 23.259035110473633, 11.534326553344727, dx, dy, 5.0).expect("a hit");
        assert_eq!((h.3, h.1, h.2), (exorcist, 0.0, 1.0), "{h:?}");
        assert!((11.534326553344727 + dy * h.0 - 10.6875).abs() < 1e-9, "{h:?}");
        // from inside both boxes (the shared cell): neither stops the ray; the Lab below does
        let h = raycast_pack(&p, &alive, 23.9, 10.3, dx, dy, 5.0).expect("a hit");
        assert_eq!(h.3, lab, "{h:?}");
        // from inside the Exorcist alone (its own cell 20, 8), up through its cell (20, 9) and right into the shared
        // cell: the Clinic's left face there (x = 23.0625), as before
        let h = raycast_pack(&p, &alive, 22.6, 9.3, 0.6, 0.8, 5.0).expect("a hit");
        assert_eq!((h.3, h.1, h.2), (clinic, -1.0, 0.0), "{h:?}");
        assert!((22.6 + 0.6 * h.0 - 23.0625).abs() < 1e-9, "{h:?}");
        // from outside both, down onto the Exorcist's own cell (20, 9): its top face, as before
        let h = raycast_pack(&p, &alive, 22.2, 11.2, 0.8, -0.6, 5.0).expect("a hit");
        assert_eq!((h.3, h.1, h.2), (exorcist, 0.0, 1.0), "{h:?}");
    }

    /// A ray that starts exactly on the floor's face going down passes the floor, as one that starts on a board wall's
    /// face passes the wall (wall_hit): the floor is a box (the scene's BottomCollider), Box2D's polygon RayCast finds no
    /// entry face from a point on a face (numerator 0) and TestPoint calls the point inside, and the game runs with
    /// "queries start in colliders" off. From above the face the floor stops the ray as before.
    #[test]
    fn a_ray_from_the_floors_face_going_down_passes_the_floor() {
        let repo = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let read = |f: &str| std::fs::read_to_string(repo.join(f)).unwrap();
        let gd = GameData::from_json_str(&read("web/app/src/data/gamedata.json")).unwrap();
        let town = Town::from_json_str(&read("data/fixtures/harvests/n-20261208-0457/before.json")).unwrap();
        let l = crate::geometry::town_from_save(&town, &[]);
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        let field = Field::new(&gd, &l, &tiles, &town, None, &FieldOpts { staff: Some(Default::default()), exact_f32: true, ..Default::default() });
        let crew = crew_from_save(&town, &[], None);
        let p = pack(&field, &crew, None, 0.0, 1.0);
        let alive = alive_of(&p);
        assert_eq!(p.bottom_top, BOTTOM_Y);
        // a column where nothing but the floor is below a point 0.3 above it
        let x = (0..40)
            .map(|c| c as f64 * 1.125)
            .find(|&x| matches!(raycast_pack(&p, &alive, x, BOTTOM_Y + 0.3, 0.0, -1.0, 5.0), Some((t, _, _, BOTTOM)) if (t - 0.3).abs() < 1e-12))
            .expect("a column with the bare floor below");
        let h = raycast_pack(&p, &alive, x, BOTTOM_Y + 0.3, 0.0, -1.0, 5.0).unwrap();
        assert_eq!((h.1, h.2, h.3), (0.0, 1.0, BOTTOM), "{h:?}");
        // the smallest step above the face: still the floor, at that distance
        let above = f64::from_bits(BOTTOM_Y.to_bits() - 1); // (BOTTOM_Y is negative: one bit less is one step up)
        assert!(above > BOTTOM_Y);
        assert!(matches!(raycast_pack(&p, &alive, x, above, 0.0, -1.0, 5.0), Some((_, _, _, BOTTOM))));
        // exactly on the face, going down: the floor does not stop it
        let on = raycast_pack(&p, &alive, x, BOTTOM_Y, 0.0, -1.0, 5.0);
        assert!(!matches!(on, Some((_, _, _, BOTTOM))), "{on:?}");
        let on = raycast_pack(&p, &alive, x, BOTTOM_Y, 0.6, -0.8, 5.0);
        assert!(!matches!(on, Some((_, _, _, BOTTOM))), "{on:?}");
        // and going up from the face it never did
        let up = raycast_pack(&p, &alive, x, BOTTOM_Y, 0.0, 1.0, 0.2);
        assert!(!matches!(up, Some((_, _, _, BOTTOM))), "{up:?}");
    }

    /// The board's bottom side walls (BOT_WALLS, scene level2 BotWall_Left / BotWall_Right) stand below the floor at
    /// x 17.53 and 26.53. The 8 Dec "Fruitless Endeavor" (a player's town: chunk (1, 0) not bought, (2, 0) bought, a
    /// 1x1 square building at (16, 0), launch x 17.6513 at 129 degrees as written and read back bit for bit): every worker
    /// met BotWall_Left's face, bounced into the building's underside and dropped out, 0 gathered, the harvest over
    /// after the launches. The engine without the face sent them to the chunk (1, 0) cover at x 17.43 and up the slot
    /// beside column 16 for a full harvest. Here the same shape on a committed town (save-3dec-0230 moved one chunk
    /// column right, every building but one taken out): the face is hit, the whole crew is out within half a second of
    /// its own launch; a launcher inside the box (x below 17.53) is not stopped by it, and from above the floor
    /// still takes the box's top.
    #[test]
    fn bottom_side_walls_stop_a_sideways_launch_below_the_floor() {
        use crate::layout::{harvest_view, ScoreOpts};
        use crate::town::Layout;
        use crate::town::Launch;
        use std::sync::Arc;
        let repo = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let read = |f: &str| std::fs::read_to_string(repo.join(f)).unwrap();
        let gd = Arc::new(GameData::from_json_str(&read("web/app/src/data/gamedata.json")).unwrap());
        let mut v: Value = serde_json::from_str(&read("data/fixtures/save-3dec-0230.json")).unwrap();
        for c in v["chunks"].as_array_mut().unwrap() {
            let (cx, cy) = (c["cx"].as_i64().unwrap(), c["cy"].as_i64().unwrap());
            c["purchased"] = json!((2..=3).contains(&cx) && cy <= 2);
        }
        let mut b = v["buildings"][0].clone();
        for (k, x) in [("type", json!("kBattlefieldIdol")), ("x", json!(16)), ("y", json!(0)), ("w", json!(1)), ("h", json!(1)),
                       ("rotation", json!(0)), ("cells", json!([[16, 0]])), ("world", json!([18.0, 0.0])), ("state", json!("kNormal")),
                       ("worker_char", Value::Null)] {
            b[k] = x;
        }
        v["buildings"] = json!([b]);
        let town = Arc::new(Town::from_value(v).unwrap());
        let tiles = crate::geometry::owned_tiles(&town, &[]);
        assert_eq!(tiles.iter().map(|&k| tx(k)).min(), Some(16));
        // the walls: BotWall_Left's inner face at its f32 17.5300007, BotWall_Right's at 26.529999
        let w32 = scene_walls32(&tiles);
        assert!(w32.contains(&(-9.469999313354492, -7.5, 17.530000686645508, BOTTOM_Y)), "{w32:?}");
        assert!(w32.contains(&(26.529998779296875, -7.5, 53.529998779296875, BOTTOM_Y)), "{w32:?}");
        let (x0, aim) = (17.6512508392334, [-0.6293203830718994, 0.7771459817886353]);
        let l = crate::geometry::town_from_save(&town, &[]);
        let field = Field::new(&gd, &l, &tiles, &town, None, &FieldOpts { staff: Some(Default::default()), exact_f32: true, ..Default::default() });
        let crew = crew_from_save(&town, &[], None);
        let p = pack(&field, &crew, None, 0.0, 1.0);
        let alive = alive_of(&p);
        // from the launcher (outside BotWall_Left): its face, normal (1, 0), 0.12 to the left, at y -0.694
        let h = raycast_pack(&p, &alive, x0, field.player_y, aim[0], aim[1], 5.0).expect("a hit");
        assert_eq!((h.1, h.2, h.3), (1.0, 0.0, WALL), "{h:?}");
        assert!((x0 + aim[0] * h.0 - 17.530000686645508).abs() < 1e-9, "{h:?}");
        assert!((field.player_y + aim[1] * h.0 + 0.6940).abs() < 1e-4, "{h:?}");
        // from inside it (x 17.50): the box does not stop the ray, the cover's underside does (x < 17.43, y -0.666)
        let h = raycast_pack(&p, &alive, 17.5, field.player_y, aim[0], aim[1], 5.0).expect("a hit");
        assert_eq!((h.1, h.2, h.3), (0.0, -1.0, WALL), "{h:?}");
        // from above the floor straight down at x 17.48 (over BotWall_Left's top): the floor, as before
        let h = raycast_pack(&p, &alive, 17.48, BOTTOM_Y + 0.3, 0.0, -1.0, 5.0).expect("a hit");
        assert_eq!((h.1, h.2, h.3), (0.0, 1.0, BOTTOM), "{h:?}");
        // the whole crew at that launch, the game's own run (f32, 1/256 s): every worker out within 0.5 s of its launch
        let launch = Launch { x: x0, aim, order: None, staff: None };
        let o = ScoreOpts { launch: Some(launch.clone()), save_launch: Some(launch), aim: Some(AimMode::Scripted),
                            frame_dt: Some(0.00390625), ..Default::default() };
        let layout: Layout = town.buildings.iter().map(|b| (b.id, (b.x, b.y, b.rotation))).collect();
        let view = harvest_view(gd, town.clone(), &layout, &o, false).unwrap();
        let paths = view["paths"].as_array().unwrap();
        assert!(!paths.is_empty());
        for w in paths {
            let pts = w["points"].as_array().unwrap();
            let (t0, t1) = (pts[0][2].as_f64().unwrap(), pts.last().unwrap()[2].as_f64().unwrap());
            assert!(w["end"] == "returned" && t1 - t0 < 0.5, "{} {} after {:.2} s: {:?}", w["char"], w["end"], t1 - t0, &pts[..pts.len().min(4)]);
        }
    }

    #[test]
    fn pack_builder_box_cover() {
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::score::build_start;
        use std::path::PathBuf;
        use std::sync::Arc;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let mut tested = 0;
        for name in ["town-1522", "town-1819", "demo"] {
            let Ok(sv) = std::fs::read_to_string(repo.join(format!("data/fixtures/bench/{name}.json"))) else { return };
            let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
            let o = ScoreOpts::default();
            let ctx = ctx_for(gd.clone(), town.clone(), &o);
            let st = build_start(&ctx, &o.start_opts()).unwrap();
            let mut l = st.start.clone();
            let crew = crew_from_save(&town, &[], None);
            let fo = FieldOpts { exact_f32: true, ..ctx.field_opts() };
            let f0 = Field::new(&gd, &l, &st.tiles, &town, None, &fo);
            let kind_at = |x: i64, y: i64| f0.cells.get(&tkey(x, y)).copied();
            let ex_at = |x: i64, y: i64| Bld { id: 999_999, ty: "kExorcist".into(), x, y, rot: 3, lvl: 0, state: "kNormal".into(), planned: false };
            // an Exorcist at rot 3 at (x, y): its own cells free, its corner (x, y + 2) a circle (a Boulder) if one fits
            let fits = |x: i64, y: i64, circle: bool| {
                let ex = ex_at(x, y);
                let own_free = cells_of(&gd, &ex).iter().all(|&(a, b)| kind_at(a, b).is_none());
                let c = kind_at(x, y + 2);
                let corner_ok = if circle {
                    c.is_some_and(|j| j >= 0 && f0.kind[j as usize] == Some(Kind::Circ))
                } else {
                    c.is_none() && kind_at(x, y).is_none()
                };
                own_free && corner_ok
            };
            let spot = [true, false].into_iter().find_map(|circle| {
                (2..24).flat_map(|x| (2..24).map(move |y| (x, y))).find(|&(x, y)| fits(x, y, circle)).map(|(x, y)| (ex_at(x, y), (x, y + 2)))
            });
            let Some((ex, corner)) = spot else { continue };
            let (wx, wy) = (ex.x, ex.y);
            l.push(ex);
            let (ce, sm) = town_bonuses(&gd, &l, None);
            let field = Field::new(&gd, &l, &st.tiles, &town, None, &fo);
            assert_eq!(field.cells.get(&tkey(corner.0, corner.1)).copied(), Some((l.len() - 1) as i32), "{name}");
            let mut pb = PackBuilder::new(&gd, &field, &l, &crew, ce, sm);
            let q = pack(&field, &crew, None, ce, sm);
            assert_eq!(pb.build(&gd, &l).grid, q.grid, "{name}: build");
            let mut p = q.clone();
            pb.build_ray(&gd, &l, &mut p);
            assert_eq!(p.grid, q.grid, "{name}: build_ray");
            // a Wishing Well (one hull piece) moved by the search: build_ray and ray_moved carry its piece along (dda
            // tests it there), as build does
            let mut l2 = l.clone();
            l2.push(Bld { id: 999_998, ty: "kWishingWell".into(), x: wx, y: wy, rot: 0, lvl: 0, state: "kNormal".into(), planned: false });
            l2.retain(|b| b.id != 999_999);
            let (ce2, sm2) = town_bonuses(&gd, &l2, None);
            let f2 = Field::new(&gd, &l2, &st.tiles, &town, None, &fo);
            let mut pb2 = PackBuilder::new(&gd, &f2, &l2, &crew, ce2, sm2);
            let q2 = pack(&f2, &crew, None, ce2, sm2);
            let w = l2.len() - 1;
            l2[w].x += 1;
            let want = building_pieces(&gd, &l2[w]).unwrap()[0].v32.clone();
            let mut p2 = q2.clone();
            pb2.build_ray(&gd, &l2, &mut p2);
            assert_eq!(hull_of(&p2, w).unwrap()[0].v32, want, "{name}: build_ray hull");
            let mut p3 = q2.clone();
            let mut rc = RayCover::default();
            l2[w].x -= 1;
            pb2.ray_full(&gd, &l2, &mut p3, &mut rc);
            l2[w].x += 1;
            pb2.ray_moved(&gd, &l2, &mut p3, &mut rc, &[w]);
            assert_eq!(hull_of(&p3, w).unwrap()[0].v32, want, "{name}: ray_moved hull");
            tested += 1;
        }
        assert!(tested > 0, "no bench town has room for the Exorcist");
    }

    /// PackBuilder in f32 (exact_f32): after every movable building swapped places or turned, build() gives the pack a
    /// new Field gives: the rotated buildings' edges and the rotated circles' radii too.
    #[test]
    fn pack_builder_f32() {
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::score::build_start;
        use std::path::PathBuf;
        use std::sync::Arc;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        for name in ["town-1522", "town-1819", "demo"] {
            let Ok(sv) = std::fs::read_to_string(repo.join(format!("data/fixtures/bench/{name}.json"))) else { return };
            let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
            let o = ScoreOpts::default();
            let ctx = ctx_for(gd.clone(), town.clone(), &o);
            let st = build_start(&ctx, &o.start_opts()).unwrap();
            let mut l = st.start.clone();
            let crew = crew_from_save(&town, &[], None);
            let (ce, sm) = town_bonuses(&gd, &l, None);
            let fo = FieldOpts { exact_f32: true, ..ctx.field_opts() };
            let mut pb = PackBuilder::new(&gd, &Field::new(&gd, &l, &st.tiles, &town, None, &fo), &l, &crew, ce, sm);
            // (a partial circle too: the Guild Hall's and the Ball House's overlay cells)
            let turned: Vec<usize> = (0..l.len())
                .filter(|&i| cells_of(&gd, &l[i]).len() == 1 || l[i].rot == 2 || partial_circle(&gd, &l[i].ty))
                .collect();
            for (k, &i) in turned.iter().enumerate() {
                let mut b = l[i].clone();
                b.rot = if cells_of(&gd, &l[i]).len() == 1 || partial_circle(&gd, &l[i].ty) { (k % 4) as i64 } else { 0 };
                // (a partial circle's cells turn with it: only where they are free, as in a search)
                let cs = cells_of(&gd, &b);
                if (0..l.len()).all(|j| j == i || cells_of(&gd, &l[j]).iter().all(|c| !cs.contains(c))) {
                    l[i] = b;
                }
            }
            let p = pb.build(&gd, &l);
            let q = pack(&Field::new(&gd, &l, &st.tiles, &town, None, &fo), &crew, None, ce, sm);
            assert!(!q.redge.is_empty());
            assert_eq!((&p.cr, &p.cx, &p.cy), (&q.cr, &q.cx, &q.cy), "{name}");
            assert_eq!(p.grid, q.grid, "{name}: grid");
            let ov: Vec<_> = (0..p.ov.len()).filter(|&c| p.ov[c] != q.ov[c]).map(|c| (c, p.ov[c], q.ov[c], p.grid[c])).collect();
            assert!(ov.is_empty(), "{name}: overlay cells (cell, built, fresh, grid) {ov:?}");
            let sorted = |p: &Pack| {
                let mut v: Vec<_> = p.redge.iter().map(|(k, e)| (*k, e.map(f32::to_bits))).collect();
                v.sort();
                v
            };
            assert_eq!(sorted(&p), sorted(&q), "{name}");
        }
    }

    /// Deterministic scoring (ScoreCtx.deterministic): scripted aim is one harvest at the exact aim on the score (the
    /// check keeps its 64 runs), the same whatever the run seed; a Gold Mine's hits count their mean (the sampled gold averages to it);
    /// human aim keeps its runs and spread.
    #[test]
    fn deterministic_scoring() {
        use crate::layout::{ctx_for, ScoreOpts};
        use crate::score::build_start;
        use crate::sim::{aim_spec_of, score_runs, with_aim, with_runs};
        use std::path::PathBuf;
        use std::sync::Arc;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let (Ok(g), Ok(sv)) = (
            std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")),
            std::fs::read_to_string(repo.join("data/fixtures/bench/town-1819.json")),
        ) else {
            return;
        };
        let gd = Arc::new(GameData::from_json_str(&g).unwrap());
        let town = Arc::new(Town::from_value(serde_json::from_str(&sv).unwrap()).unwrap());
        // helper aim scores one exact run by default (score::one_run_default); oneRun false spreads its 8 runs
        assert!(ctx_for(gd.clone(), town.clone(), &ScoreOpts { aim: Some(AimMode::Scripted), ..Default::default() }).det());
        let o = ScoreOpts { aim: Some(AimMode::Scripted), one_run: Some(false), ..Default::default() };
        let mut ctx = ctx_for(gd.clone(), town.clone(), &o);
        let runs8 = score_runs(&ctx);
        ctx.deterministic = true;
        assert!(runs8 > 1 && score_runs(&ctx) == 1);
        // helper aim (4 Dec): the check too is the one exact run; hand aim keeps its 64
        with_runs(&ctx, Some(64), None, || {
            assert!(score_runs(&ctx) == 1 && ctx.det() && aim_spec_of(&ctx, None).deg == 0.0 && ctx.field_opts().expected);
            with_aim(&ctx, AimMode::Human, None, || assert!(score_runs(&ctx) == 64 && !ctx.det() && !ctx.field_opts().expected));
        });
        assert!(ctx.field_opts().exact_f32);
        assert_eq!((aim_spec_of(&ctx, None).deg, aim_spec_of(&ctx, None).x), (0.0, 0.0));
        with_aim(&ctx, AimMode::Human, None, || {
            assert!(score_runs(&ctx) > 1 && aim_spec_of(&ctx, None).deg == HUMAN_AIM_DEG && !ctx.det());
            assert_eq!(ctx.field_opts().frame_jitter, Some(ctx.frame_jitter));
        });
        let st = build_start(&ctx, &o.start_opts()).unwrap();
        let l = &st.start;
        let crew = crew_from_save(&town, &[], None);
        let (ce, sm) = town_bonuses(&gd, l, None);
        let mut p = pack(&Field::new(&gd, l, &st.tiles, &town, None, &ctx.field_opts()), &crew, None, ce, sm);
        assert!(p.expected && p.jit == 0.0 && p.fdbl == 0.0 && p.ftri == 0.0);
        let (x, t) = (ctx.launch.x, ctx.launch.aim);
        let a = run(&p, x, t[0], t[1], 1, false, None);
        let b = run(&p, x, t[0], t[1], 99, false, None);
        assert_eq!(format!("{a:?}"), format!("{b:?}"));
        // the dice move no worker: the same harvest with rolls differs in gold only, and averages to the expected gold
        p.expected = false;
        let rolls: Vec<RunResult> = (0..400).map(|s| run(&p, x, t[0], t[1], s, false, None)).collect();
        assert!(a.gold > 0 && rolls.iter().all(|r| r.bounces == a.bounces && r.took == a.took && r.bp == a.bp));
        let mean = rolls.iter().map(|r| r.gold as f64).sum::<f64>() / rolls.len() as f64;
        assert!((mean - a.gold as f64).abs() < 0.02 * a.gold as f64, "expected {} rolled {mean}", a.gold);
    }

    /// Unity splits a concave PolygonCollider2D into libtess2's convex pieces (polypieces.rs). Cozy Home #23 of 4 Dec c69 /
    /// c70 (rot 0, the upside-down T at (9, 26)): four pieces covering its four cells. A ball pushed inside the stem's
    /// upper-left half hits the stem's diagonal, the edge of the lower-right piece, with that piece's outward normal
    /// (-1, 1) / sqrt 2, as the game did; the piece holding the ray's start is skipped. The Adventurer's Guild at rot 3 has
    /// its 5-cell column as one rectangle (Unity tessellates the turned points: c71 w9 b2336 hits its side x = 10.5).
    #[test]
    fn polygon_pieces_cozy_home_and_guild() {
        use std::path::PathBuf;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let b = |ty: &str, x: i64, y: i64, rot: i64| Bld { id: 1, ty: ty.into(), x, y, rot, lvl: 0, state: "kNormal".into(), planned: false };
        let cozy = building_pieces(&gd, &b("kCozyHome", 9, 26, 0)).expect("Cozy Home is split");
        assert_eq!(cozy.len(), 4);
        let area: f64 = cozy
            .iter()
            .map(|pc| {
                let v = &pc.v64;
                (0..v.len()).map(|i| v[i][0] * v[(i + 1) % v.len()][1] - v[(i + 1) % v.len()][0] * v[i][1]).sum::<f64>() / 2.0
            })
            .sum();
        assert!((area - 4.0 * TILE * TILE).abs() < 1e-9, "pieces cover {area}");
        let (dx, dy) = (1.0 / 1.04f64.sqrt(), -0.2 / 1.04f64.sqrt());
        for exact in [true, false] {
            let (t, _, e, (nx, ny)) = piece_hit(&cozy, 10.70, 29.70, dx, dy, 2.0, exact).expect("an inner edge");
            assert!((t - 0.833_333 * 1.04f64.sqrt()).abs() < 1e-4, "hit at {t}");
            assert!((nx + std::f64::consts::FRAC_1_SQRT_2).abs() < 1e-6 && (ny - std::f64::consts::FRAC_1_SQRT_2).abs() < 1e-6);
            assert!((e[2] as f64 - nx).abs() < 1e-6);
        }
        assert!(building_pieces(&gd, &b("kForest", 9, 26, 0)).is_none());
        // rot 3: one piece is the whole column x = 10 (cells (10, 6)-(10, 10)), so x = 10.5 cells is an edge
        let guild = building_pieces(&gd, &b("kAdventurersGuild", 10, 6, 3)).expect("the Guild is split");
        let col = guild.iter().any(|pc| {
            let xs: Vec<f64> = pc.v64.iter().map(|v| v[0]).collect();
            let ys: Vec<f64> = pc.v64.iter().map(|v| v[1]).collect();
            pc.v64.len() == 4
                && xs.iter().all(|&x| (x - 9.5 * TILE).abs() < 1e-9 || (x - 10.5 * TILE).abs() < 1e-9)
                && ys.iter().cloned().fold(f64::MAX, f64::min) == 5.5 * TILE
                && ys.iter().cloned().fold(f64::MIN, f64::max) == 10.5 * TILE
        });
        assert!(col, "rot 3 Guild pieces: {:?}", guild.iter().map(|p| &p.v64).collect::<Vec<_>>());
        // the Guild at rot 1, cell (4, 5): Unity's TransformPoints leaves ulp terms that change libtess2's pieces there
        // (UnityPlayer.dll's own TransformPoints and tessTesselate, emulated: 5 pieces, one a triangle at the notch)
        assert!(poly_exception("kAdventurersGuild", 1, 4, 5).is_some());
        assert!(poly_exception("kAdventurersGuild", 3, 10, 6).is_none());
        let g = building_pieces(&gd, &b("kAdventurersGuild", 4, 5, 1)).unwrap();
        assert_eq!(g.len(), 5);
    }

    /// A split polygon's face takes the normal of the piece edge under it (building_edges): the Stone Domain #135 of
    /// n-20261204-1510 (rot 1 at (12, 5), an H on its side) has its bottom row as one 3-tile piece, so the notch tops at
    /// y = 5.5 cells are that piece's top edge. The game's normal there, from its out-aim bits at four workers' bounces
    /// with reflect32 (workers 6, 8, 9, 12), is x in [1.393e-7, 1.465e-7], y exactly 1: one ulp of rise over 3.375, not
    /// over the outline's own 1.125 (4.24e-7 at (14, 5), the replay's miss). The outer top face (y = 8.5) is unchanged.
    #[test]
    fn wishing_well_is_a_hexagon() {
        // 5 Dec cycle 80 (n-20261205-0138) worker 13, bounce 179: Wishing Well #309 at (5, 11) rot 0. The ball comes in
        // along the game's aim after bounce 178 and leaves along its aim after 179 (bits from the memory trace); before
        // this the replay met the cell's square top face and left at (0.2262, 0.9741).
        use std::path::PathBuf;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let b = Bld { id: 309, ty: "kWishingWell".into(), x: 5, y: 11, rot: 0, lvl: 0, state: "kNormal".into(), planned: false };
        let pcs = building_pieces(&gd, &b).expect("a hull");
        assert_eq!(pcs.len(), 1);
        assert_eq!(pcs[0].v32.len(), 6);
        // the top-left edge: (5.625, 12.9375) -> (5.0625, 12.7125), normal (-0.2, 0.5) normalised
        let e = pcs[0].v32.iter().find(|e| e[2] < 0.0 && e[3] > 0.0).copied().unwrap();
        assert_eq!((e[0], e[1]), (5.625, 12.9375));
        assert!((e[2] + 0.371_390_7).abs() < 1e-6 && (e[3] - 0.928_476_7).abs() < 1e-6, "{e:?}");
        // the ray from the game's sample after bounce 178 (2.831288, 23.4919128) along its aim
        let (x, y, ax, ay) = (2.831288f32, 23.4919128f32, 0.226174474f32, -0.9740868f32);
        let (t, _, edge, _) = piece_hit(&pcs, x as f64, y as f64, ax as f64, ay as f64, 20.0, true).expect("hits the hexagon");
        assert_eq!(edge, e);
        let (hx, hy) = (x as f64 + ax as f64 * t, y as f64 + ay as f64 * t);
        assert!((hx - 5.311).abs() < 2e-3 && (hy - 12.812).abs() < 2e-3, "hit ({hx}, {hy})");
        let (cx, cy) = cast_dir32(ax, ay);
        let f = (t / 20.0) as f32;
        let (_, _, ox, oy, _) = reflect32(x, y, ax, ay, 20.0, x + cx * 20.0, y + cy * 20.0, f, e[2], e[3]);
        assert_eq!((ox, oy), (-0.5080035, 0.861355));
    }

    #[test]
    fn crystal_octagons_cut_their_corners() {
        use std::f64::consts::{FRAC_1_SQRT_2, SQRT_2};
        use std::path::PathBuf;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        for rot in 0..4 {
            let b = Bld { id: 1, ty: "kCrystalCavern".into(), x: 4, y: 6, rot, lvl: 0, state: "kNormal".into(), planned: false };
            let pcs = building_pieces(&gd, &b).expect("a hull");
            assert_eq!(pcs[0].v64.len(), 8);
            // centred on the 3x3 footprint's centre (4 + 1, 6 + 1) x 1.125, corners cut 0.6 tiles
            let (cx, cy) = (5.0 * TILE, 7.0 * TILE);
            for v in &pcs[0].v64 {
                let (u, w) = ((v[0] - cx).abs(), (v[1] - cy).abs());
                assert!(((u - 1.5 * TILE).abs() < 1e-6 && (w - 0.9 * TILE).abs() < 1e-6)
                    || ((u - 0.9 * TILE).abs() < 1e-6 && (w - 1.5 * TILE).abs() < 1e-6), "rot {rot}: {v:?}");
            }
            // a ray at the corner's diagonal from outside the footprint meets the cut face, not the cell corner
            let (t, _, _, n) = piece_hit(&pcs, cx + 3.0, cy + 3.0, -FRAC_1_SQRT_2, -FRAC_1_SQRT_2, 10.0, false).unwrap();
            assert!((n.0 - FRAC_1_SQRT_2).abs() < 1e-9 && (n.1 - FRAC_1_SQRT_2).abs() < 1e-9, "rot {rot}: {n:?}");
            assert!(t > (3.0 - 1.5 * TILE) * SQRT_2 + 1e-3, "rot {rot}: {t}");
        }
    }

    #[test]
    fn split_polygon_faces_take_their_piece_edge() {
        use std::path::PathBuf;
        let repo = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..");
        let Ok(g) = std::fs::read_to_string(repo.join("web/app/src/data/gamedata.json")) else { return };
        let gd = GameData::from_json_str(&g).unwrap();
        let b = Bld { id: 135, ty: "kStoneDomain".into(), x: 12, y: 5, rot: 1, lvl: 0, state: "kNormal".into(), planned: false };
        let e: FxHashMap<_, _> = building_edges(&gd, &b).into_iter().collect();
        for cell in [(12, 5), (14, 5)] {
            let n = e[&(cell.0, cell.1, 3)];
            assert!((1.393e-7..=1.465e-7).contains(&n[2]) && n[3] == 1.0, "notch top {cell:?}: {n:?}");
        }
        let outline: FxHashMap<_, _> = rot_edges(&cells_of(&gd, &b), centre(&gd, &b), 1).into_iter().collect();
        assert_eq!(e[&(13, 8, 3)], outline[&(13, 8, 3)]);
        // the outline's own 1-tile runs: (12, 5) flat (both ends round alike), (14, 5) one ulp over 1.125 (the replay's
        // 4.24e-7 before this): neither is the game's
        assert_eq!(outline[&(12, 5, 3)][2], 0.0);
        assert!((4.2e-7..=4.3e-7).contains(&outline[&(14, 5, 3)][2]), "{:?}", outline[&(14, 5, 3)]);
    }
}
