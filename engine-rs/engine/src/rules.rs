//! the reference layout rules of 3 Dec (tools/layout.py rule_terms, frag_cells, RULE_KEYS) and the game's red aim preview
//! (layout.preview_red, layout.FirstBounce): the scoring side lives here, economy.rs has the per-stage terms
//! (fortress_hub, inert_bounces, site_future, site_jobless).
//!
//! Since 3 Dec (director) this engine is the reference: Python's economy.py / layout.py are frozen after this port.

use crate::bits::bit;
use crate::economy::{fortress_hub, inert_bounces, EconOpts, Model};
use crate::geometry::{tkey, tx, ty, Bld, Occ, Tiles};
use crate::harvest::{alive_of, raycast_pack, Ensemble, Field, FieldOpts, PackBuilder};
use crate::score::ScoreCtx;
use crate::town::Launch;

/// layout.RULE_DEFAULTS: the command line's defaults of the rules of 3 Dec (economy's are 0, so a bare configuration
/// and the older parity fixtures score as before): fortress hub at the tile rule's strength (400 per site out of
/// range, the potential at its full build-point value), 1 gold equivalent per inert bounce, 30 per free cell no
/// 2 x 2 building fits.
pub const RULE_DEFAULTS: [(&str, f64); 4] =
    [("fort_site_penalty", 400.0), ("fort_hub_weight", 1.0), ("inert_bounce_penalty", 1.0), ("frag_penalty", 30.0)];

/// layout.frag_cells (COMPACT): the free owned tiles (not in occ) that no all-free 2 x 2 block covers.
pub fn frag_cells(occ: &Occ, tiles: &Tiles) -> i64 {
    let free = |k: i64| tiles.contains(&k) && !occ.contains_key(&k);
    let mut cov: rustc_hash::FxHashSet<i64> = Default::default();
    for &k in tiles {
        if occ.contains_key(&k) {
            continue;
        }
        let (x, y) = (tx(k), ty(k));
        let sq = [tkey(x, y), tkey(x + 1, y), tkey(x, y + 1), tkey(x + 1, y + 1)];
        if sq.iter().all(|&c| free(c)) {
            cov.extend(sq);
        }
    }
    tiles.iter().filter(|&&k| !occ.contains_key(&k) && !cov.contains(&k)).count() as i64
}

/// layout.cover_slots (COVER SLOTS): the building cells (of the buildings with their bit in `built`) flush with an
/// unbought chunk's cover: column 8i (i >= 1) with the chunk to the left not bought (its cell (x - 1, y) not owned) and
/// not the start chunk (2, 0). The cover's right face (x = 9i - 0.57, harvest::COVER) sits 0.0075 left of the
/// column's cells (9i - 0.5625): a worker sliding up from the bottom row can wedge between the cover and ANY building
/// there for the rest of the harvest. Measured (bxp traps, the 10 traced harvests h04-h13 and n-20261203-0917, 400
/// runs each at the recorded launch, scripted aim): every slot trap pinched a worker at x = 8.43 against a building in
/// column 8, the game's own at 0917 against Schoolhouse #15 at (8, 16) in a fully built column. Sorted (x, y).
pub fn cover_slots(gd: &crate::gamedata::GameData, l: &[Bld], built: &[u32], tiles: &Tiles) -> Vec<(i64, i64)> {
    let mut out = Vec::new();
    for (i, b) in l.iter().enumerate() {
        if !bit(built, i) {
            continue;
        }
        for (x, y) in crate::geometry::cells_of(gd, b) {
            if x >= 8 && x % 8 == 0 && !tiles.contains(&tkey(x - 1, y)) && (x / 8 - 1, y.div_euclid(6)) != (2, 0) {
                out.push((x, y));
            }
        }
    }
    out.sort();
    out
}

/// The cover-slot penalty of a stage (gold equivalents per hour): cover_slots x opts cover_slot_share x the value of
/// one simulated harvest of the stage (hv; units taken, build points and gold at their values, as layout.trap_runs) x
/// harvests per hour. 0 with the share off or no simulated harvest. Returns (penalty, slots).
pub fn cover_slot_penalty(
    gd: &crate::gamedata::GameData,
    o: &EconOpts,
    l: &[Bld],
    built: &[u32],
    tiles: &Tiles,
    hv: Option<&Ensemble>,
    v: &crate::economy::PreparedValues,
) -> (f64, usize) {
    if !(o.cover_slot_share > 0.0) {
        return (0.0, 0);
    }
    let n = cover_slots(gd, l, built, tiles).len();
    let Some(h) = hv else { return (0.0, n) };
    let mut val = v.bp * h.bp + v.res[0] * h.gold;
    for (r, u) in &h.collected {
        if let Some(k) = crate::economy::RES.iter().position(|q| q == r) {
            if k > 0 {
                val += v.res[k] * u;
            }
        }
    }
    (n as f64 * o.cover_slot_share * val.max(0.0) * o.harvests_per_hour, n)
}

/// The parts of rule_terms for one stage (gold equivalents per hour) and what they count.
#[derive(Clone, Debug, Default)]
pub struct RuleParts {
    pub fort_out: f64,
    pub fort_hub: f64,
    pub inert: f64,
    pub frag: f64,
    pub fort_potential: f64,
    pub fort_sites_out: Vec<usize>,
    pub inert_bounces: f64,
    pub frag_cells: i64,
}

/// layout.rule_terms: (penalty, parts) of the rules of 3 Dec for one stage: fortress hub (fort_site_penalty per site
/// out of the Fortress's range, minus fort_hub_weight x the value of its potential build points), walls that earn
/// (inert_bounce_penalty per inert bounce per harvest) and compact (frag_penalty per free cell no 2 x 2 block covers).
/// None when every weight is 0. `frag`: frag_cells of the stage (only read when the rules are on). v_bp: V["bp"].
pub fn rule_terms(
    m: &Model,
    ks: &[usize],
    hk: &[crate::bits::Mask],
    built: &[u32],
    hv: Option<&Ensemble>,
    frag: &mut dyn FnMut() -> i64,
    v_bp: f64,
) -> Option<(f64, RuleParts)> {
    let o: &EconOpts = &m.opts;
    if !o.rules_on() {
        return None;
    }
    let hph = o.harvests_per_hour;
    let (pot, out) = fortress_hub(m, ks, hk, built, hv);
    let inert = inert_bounces(m, ks, hk, built, hv);
    let fc = frag();
    let p = RuleParts {
        fort_out: o.fort_site_penalty * out.len() as f64,
        fort_hub: o.fort_hub_weight * v_bp * pot * hph,
        inert: o.inert_bounce_penalty * inert * hph,
        frag: o.frag_penalty * fc as f64,
        fort_potential: pot,
        fort_sites_out: out,
        inert_bounces: inert,
        frag_cells: fc,
    };
    Some((p.fort_out - p.fort_hub + p.inert + p.frag, p))
}

/// layout.PREVIEW_RED_Y: BallPreview.SetAimDirWorker turns the aim preview red (the launch disabled) when the first hit
/// is below this world y on a face looking straight down.
pub const PREVIEW_RED_Y: f64 = -0.5;

/// layout.preview_red: whether the game's aim preview is red and the launch disabled: the first raycast hit is below
/// world y -0.5 (the flat bottom face of a row-0 box building, right at the launcher) on a face whose normal looks
/// straight down (normal y < 0, |normal x| <= 0.1).
pub fn preview_red(hit_y: f64, nx: f64, ny: f64) -> bool {
    hit_y < PREVIEW_RED_Y && ny < 0.0 && nx.abs() <= 0.1
}

/// How far along a ray from the launcher (y0, direction y dy) a first hit can still turn the preview red: past the
/// point where it reaches y PREVIEW_RED_Y, plus a whole tile of margin (so no rounding of the hit's y can matter and
/// raycast_pack's 1e-9 tolerance at a cell's edge is far inside). A ray that does not climb, or barely (dy at most
/// 0.001: no launch the game allows, aim 20-160 degrees), gets the whole length.
pub fn red_reach(y0: f64, dy: f64) -> f64 {
    if dy > 1e-3 {
        ((PREVIEW_RED_Y - y0) / dy).max(0.0) + crate::decode::TILE
    } else {
        1e9
    }
}

/// layout.FirstBounce: what the first worker bounces on first at a launch's exact aim, for layouts of the same
/// buildings at other positions (harvest_sim.raycast_pack on the stage's grid: walls, the bottom edge, circles as
/// circles; every resource tile holding something).
pub struct FirstBounce {
    pb: PackBuilder,
    alive: Vec<u8>,
    /// The ray pack (PackBuilder::build_ray) and the positions it was last refreshed for (best_launch and the
    /// search's re-aim ask for many launches on one layout).
    ray: crate::harvest::Pack,
    last: Option<Vec<(i64, i64, i64)>>,
    /// The ray pack's cell cover (PackBuilder::ray_moved repaints only the buildings that moved) and the moved list.
    cover: crate::harvest::RayCover,
    moved: Vec<usize>,
    /// Tiles from the launcher to the first collision at the last launch looked at (inf: none).
    pub last_leg: f64,
    /// The last launch looked at is disabled by the game (red preview).
    pub last_red: bool,
}

impl FirstBounce {
    /// For layout l's buildings in stage bmask (the buildings not planned when None).
    pub fn new(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, bmask: Option<&[u32]>) -> FirstBounce {
        let stage: Vec<bool> = match bmask {
            Some(m) => (0..l.len()).map(|i| bit(m, i)).collect(),
            None => l.iter().map(|b| !b.planned).collect(),
        };
        let field = Field::new(&ctx.gd, l, tiles, &ctx.town, Some(stage), &FieldOpts { staff: Some(ctx.staff.borrow().clone()), ..Default::default() });
        let pb = PackBuilder::new(&ctx.gd, &field, l, &[], 0.0, 1.0);
        let alive = alive_of(&pb.p0);
        let ray = pb.p0.clone();
        FirstBounce { pb, alive, ray, last: None, cover: Default::default(), moved: Vec::new(), last_leg: f64::INFINITY, last_red: false }
    }

    /// Brings the ray pack to layout l: nothing when no building moved since the last call, else only the moved
    /// buildings repainted (PackBuilder::ray_moved: the same grid as a full build_ray).
    fn refresh(&mut self, gd: &crate::GameData, l: &[Bld]) {
        match self.last.as_mut() {
            Some(q) if q.len() == l.len() => {
                self.moved.clear();
                for (i, (a, b)) in q.iter_mut().zip(l).enumerate() {
                    let p = (b.x, b.y, b.rot);
                    if *a != p {
                        *a = p;
                        self.moved.push(i);
                    }
                }
                if !self.moved.is_empty() {
                    self.pb.ray_moved(gd, l, &mut self.ray, &mut self.cover, &self.moved);
                }
            }
            _ => {
                self.pb.ray_full(gd, l, &mut self.ray, &mut self.cover);
                self.last = Some(l.iter().map(|b| (b.x, b.y, b.rot)).collect());
            }
        }
    }

    /// The first thing hit at the exact launch on layout l: layout index, harvest WALL / BOTTOM, or None.
    pub fn of(&mut self, gd: &crate::GameData, l: &[Bld], launch: &Launch) -> Option<i32> {
        self.refresh(gd, l);
        let p = &self.ray;
        let (ax, ay) = (launch.aim[0], launch.aim[1]);
        let an = (ax * ax + ay * ay).sqrt();
        let h = raycast_pack(p, &self.alive, launch.x, p.player_y, ax / an, ay / an, 1e9);
        self.last_leg = match h {
            None => f64::INFINITY,
            Some(h) => h.0 / crate::decode::TILE,
        };
        self.last_red = h.map(|h| preview_red(p.player_y + ay / an * h.0, h.1, h.2)).unwrap_or(false);
        h.map(|h| h.3)
    }

    /// FirstBounce.ok without --first-hit / --min-first-leg (Python only): the game lets the launch go (no red
    /// preview). Sets last_red (not last_leg). Exactly of()'s answer, from a ray cast only as far as a hit could still
    /// be red (red_reach): a red first hit is below y -0.5, so the full ray's first hit, when it is red, is the short
    /// ray's first hit too, and when the full ray's first hit is beyond that reach the short ray finds nothing red
    /// (raycast_pack returns the first hit in cell order, and a shorter ray only drops candidates past its end).
    pub fn ok(&mut self, gd: &crate::GameData, l: &[Bld], launch: &Launch) -> bool {
        self.refresh(gd, l);
        let p = &self.ray;
        let (ax, ay) = (launch.aim[0], launch.aim[1]);
        let an = (ax * ax + ay * ay).sqrt();
        let (dx, dy) = (ax / an, ay / an);
        let h = raycast_pack(p, &self.alive, launch.x, p.player_y, dx, dy, red_reach(p.player_y, dy));
        self.last_red = h.map(|h| preview_red(p.player_y + ay / an * h.0, h.1, h.2)).unwrap_or(false);
        !self.last_red
    }
}

/// The game's launch rule for the layout search (search::AnnealOpts launch_rule): FirstBounce.ok on layouts of l's
/// buildings (the ones not planned: the same check as layout.pick_final's), so the search never keeps a state whose
/// launch the game disables (a red aim preview). layout.py's search rows were dropped by the pick for it (town-1819,
/// 3 Dec: 63 of 93 and 66 of 145 candidates, the best rows among them).
pub fn launch_rule(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, fixed: Option<Launch>) -> crate::search::LaunchRule {
    let mut fb = FirstBounce::new(ctx, l, tiles, None);
    crate::search::LaunchRule { ok: Box::new(move |gd, l, ln| fb.ok(gd, l, ln)), fixed }
}

/// How many of the wedge lock's launches that fire the launch gate weighs (layout::wedge_holds) before it leaves the wedge.
const LOCK_TRIES: usize = 8;

/// The search's launch gate (layout::search, on its pick and again before its plan goes out): None when the game fires
/// `launch` on layout l (FirstBounce.ok); else the nearest launch it fires and the log line that says so: with a wedge
/// lock, the nearest of the lock's own launches the game fires (zones::WedgeLock::allowed_near), then the nearest on
/// search::nearest_legal's grid over the aim range; Err (the reason, for the player) when no launch on that grid fires.
pub fn firing_launch(
    ctx: &ScoreCtx,
    l: &[Bld],
    tiles: &Tiles,
    launch: &Launch,
    lock: Option<&crate::zones::WedgeLock>,
) -> Result<Option<(Launch, String)>, String> {
    use crate::fdlibm::{atan2, degrees};
    let gd = ctx.gd.clone();
    let mut fb = FirstBounce::new(ctx, l, tiles, None);
    if fb.ok(&gd, l, launch) {
        return Ok(None);
    }
    let deg = |ln: &Launch| degrees(atan2(ln.aim[1], ln.aim[0]));
    let why = |near: &Launch, how: &str| {
        format!(
            "launch gate: the pick's launch (x {:.4}, {:.3} degrees) would draw the game's aim preview red (its first hit a face \
             looking straight down right at the launcher): re-aimed to {how}, x {:.4}, {:.3} degrees",
            launch.x,
            deg(launch),
            near.x,
            deg(near)
        )
    };
    if let Some(k) = lock {
        // (a launch of the lock that fires AND still gets the crew to top speed on this layout (layout::wedge_holds), as
        // every other step under the lock asks; the nearest few that fire only: each check is a short flight)
        let near = k.allowed_near(launch).into_iter().filter(|c| fb.ok(&gd, l, c)).take(LOCK_TRIES).find(|c| crate::layout::wedge_holds(ctx, l, tiles, c, k));
        if let Some(near) = near {
            let w = why(&near, "the nearest launch of its wedge lock the game fires");
            return Ok(Some((near, w)));
        }
    }
    let xr = crate::sim::aim_launch_range(ctx, tiles);
    let mut ok: crate::search::LaunchOk = Box::new(move |gd, l, ln| fb.ok(gd, l, ln));
    match crate::search::nearest_legal(&gd, l, launch, xr, &mut ok) {
        Some(near) => {
            let how = if lock.is_some() { "the nearest launch the game fires (none of its wedge lock's fires)" } else { "the nearest launch the game fires" };
            let w = why(&near, how);
            Ok(Some((near, w)))
        }
        None => Err(format!(
            "no launch the game fires on the planned layout: every launch from x {:.2} to {:.2} tiles at {}-{} degrees would draw \
             the game's aim preview red (its first hit a face looking straight down right at the launcher), and the game does not \
             launch then; nothing planned",
            xr.0 / crate::decode::TILE,
            xr.1 / crate::decode::TILE,
            crate::sim::AIM_MIN_DEG,
            crate::sim::AIM_MAX_DEG
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn preview_red_as_layout_py() {
        // selftest_red_preview's synthetic cases
        assert!(preview_red(-0.6, 0.0, -1.0));
        assert!(!preview_red(-0.4, 0.0, -1.0));
        assert!(!preview_red(-0.6, 0.2, -0.98));
        assert!(!preview_red(-0.6, 0.0, 1.0));
    }

    /// PackBuilder::build_ray (FirstBounce's ray pack) leaves what raycast_pack reads (grid, ov, the circles'
    /// centres) exactly as build() does, after buildings swap places (the pre-harvest-5 town, each pair swapped in
    /// turn), so FirstBounce's answers are unchanged by it.
    #[test]
    fn build_ray_matches_build() {
        use crate::geometry::{owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap();
        let gd = GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap();
        let town = Town::from_json_str(&repo("data/fixtures/save-2dec-pre-harvest5.json")).unwrap();
        let tiles = owned_tiles(&town, &[]);
        let l = town_from_save(&town, &[]);
        let field = Field::new(&gd, &l, &tiles, &town, None, &FieldOpts::default());
        let mut pb = PackBuilder::new(&gd, &field, &l, &[], 0.0, 1.0);
        let mut ray = pb.p0.clone();
        let n = l.len();
        let mut checked = 0;
        for k in 0..n.min(12) {
            let mut l2 = l.clone();
            let j = (k * 7 + 3) % n;
            let (a, b) = ((l2[k].x, l2[k].y), (l2[j].x, l2[j].y));
            l2[k].x = b.0;
            l2[k].y = b.1;
            l2[j].x = a.0;
            l2[j].y = a.1;
            let full = pb.build(&gd, &l2);
            pb.build_ray(&gd, &l2, &mut ray);
            assert_eq!(full.grid, ray.grid, "grid after swapping {k} and {j}");
            assert_eq!(full.ov, ray.ov, "ov after swapping {k} and {j}");
            assert_eq!(full.cx, ray.cx);
            assert_eq!(full.cy, ray.cy);
            checked += 1;
        }
        assert!(checked > 0);
    }

    /// The ray pack FirstBounce keeps move by move (PackBuilder::ray_moved) is build_ray's after every move of a long
    /// walk (shifts, turns, swaps and jumps onto other buildings, so cells get shared and freed again), and ok() (the
    /// red check cast only as far as red can be) answers exactly as of()'s full ray on every launch of a sweep.
    #[test]
    fn incremental_ray_and_short_red_check_match_the_full_ones() {
        use crate::geometry::{owned_tiles, town_from_save};
        use crate::town::Town;
        use crate::GameData;
        let repo = |p: &str| std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap();
        let gd = GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap();
        let (mut reds, mut oks, mut shared_seen) = (0, 0, 0);
        for fx in ["data/fixtures/save-2dec-pre-harvest5.json", "data/fixtures/bench/town-1613.json", "data/fixtures/pro/phoenicys.json"] {
            let town = Town::from_json_str(&repo(fx)).unwrap();
            let tiles = owned_tiles(&town, &[]);
            let l0 = town_from_save(&town, &[]);
            let field = Field::new(&gd, &l0, &tiles, &town, None, &FieldOpts::default());
            let mut pb = PackBuilder::new(&gd, &field, &l0, &[], 0.0, 1.0);
            let mut full = pb.p0.clone();
            let mut inc = pb.p0.clone();
            let mut cover = crate::harvest::RayCover::default();
            pb.ray_full(&gd, &l0, &mut inc, &mut cover);
            let mut fb_inc = FirstBounce { pb: PackBuilder::new(&gd, &field, &l0, &[], 0.0, 1.0), alive: alive_of(&pb.p0), ray: pb.p0.clone(), last: None, cover: Default::default(), moved: Vec::new(), last_leg: f64::INFINITY, last_red: false };
            let mut fb_full = FirstBounce { pb: PackBuilder::new(&gd, &field, &l0, &[], 0.0, 1.0), alive: alive_of(&pb.p0), ray: pb.p0.clone(), last: None, cover: Default::default(), moved: Vec::new(), last_leg: f64::INFINITY, last_red: false };
            let p0 = pb.p0.clone();
            let (xlo, xhi) = (p0.gx0 as f64 * crate::decode::TILE, (p0.gx0 + p0.gw) as f64 * crate::decode::TILE);
            let mut l = l0.clone();
            let n = l.len();
            let mut rng: u64 = 0x9E3779B97F4A7C15;
            let mut next = |m: u64| {
                rng ^= rng << 13;
                rng ^= rng >> 7;
                rng ^= rng << 17;
                rng % m
            };
            for step in 0..400 {
                let k = next(n as u64) as usize;
                let mut moved = vec![k];
                match next(4) {
                    0 => {
                        l[k].x += next(5) as i64 - 2;
                        l[k].y += next(5) as i64 - 2;
                    }
                    1 => l[k].rot = (l[k].rot + 1).rem_euclid(4),
                    2 => {
                        let j = next(n as u64) as usize;
                        if j != k {
                            let (a, b) = ((l[k].x, l[k].y), (l[j].x, l[j].y));
                            (l[k].x, l[k].y, l[j].x, l[j].y) = (b.0, b.1, a.0, a.1);
                            moved.push(j);
                        }
                    }
                    _ => {
                        // onto another building's spot (shared cells), or back to where it started
                        let j = next(n as u64) as usize;
                        let src = if next(2) == 0 { &l0[k] } else { &l[j] };
                        (l[k].x, l[k].y) = (src.x, src.y);
                    }
                }
                moved.sort();
                moved.dedup();
                pb.build_ray(&gd, &l, &mut full);
                pb.ray_moved(&gd, &l, &mut inc, &mut cover, &moved);
                assert_eq!(full.grid, inc.grid, "{fx}: grid after step {step}");
                assert_eq!(full.ov, inc.ov, "{fx}: ov after step {step}");
                assert_eq!(full.cx, inc.cx, "{fx}: cx after step {step}");
                assert_eq!(full.cy, inc.cy, "{fx}: cy after step {step}");
                if cover.shared > 0 {
                    shared_seen += 1;
                }
                if step % 8 == 0 {
                    for xi in 0..=24 {
                        let x = xlo + (xhi - xlo) * xi as f64 / 24.0;
                        for deg in (20..=160).step_by(4) {
                            let a = (deg as f64).to_radians();
                            let ln = Launch { x, aim: [a.cos(), a.sin()], order: None, staff: None };
                            let ok = fb_inc.ok(&gd, &l, &ln);
                            fb_full.last = None; // a full build_ray every time: the reference
                            fb_full.of(&gd, &l, &ln);
                            assert_eq!(ok, !fb_full.last_red, "{fx}: step {step}, x {x}, {deg} degrees");
                            if ok {
                                oks += 1;
                            } else {
                                reds += 1;
                            }
                        }
                    }
                }
            }
        }
        assert!(reds > 0 && oks > 0 && shared_seen > 0, "reds {reds} oks {oks} shared {shared_seen}");
    }

    #[test]
    fn frag_cells_counts_cells_outside_free_2x2_blocks() {
        let mut tiles = Tiles::default();
        for x in 0..3 {
            for y in 0..2 {
                tiles.insert(tkey(x, y));
            }
        }
        let mut occ = Occ::default();
        assert_eq!(frag_cells(&occ, &tiles), 0); // 3 x 2 free: two overlapping 2 x 2 blocks cover all
        occ.insert(tkey(1, 0), 0);
        assert_eq!(frag_cells(&occ, &tiles), 5); // no free 2 x 2 block left
        occ.clear();
        occ.insert(tkey(2, 1), 0);
        assert_eq!(frag_cells(&occ, &tiles), 1); // (2, 0) alone
    }

    fn fixture_towns() -> (crate::GameData, Vec<(String, crate::town::Town)>) {
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gd = crate::GameData::from_json_str(&std::fs::read_to_string(root.join("web/app/src/data/gamedata.json")).unwrap()).unwrap();
        let mut files = vec![];
        for d in ["data/fixtures", "data/fixtures/bench", "data/fixtures/pro"] {
            for e in std::fs::read_dir(root.join(d)).unwrap() {
                let p = e.unwrap().path();
                if p.extension().is_some_and(|x| x == "json") {
                    files.push(p);
                }
            }
        }
        files.sort();
        let towns = files
            .iter()
            .filter_map(|f| Some((f.display().to_string(), crate::town::Town::from_json_str(&std::fs::read_to_string(f).ok()?).ok()?)))
            .collect();
        (gd, towns)
    }

    fn fb_of(gd: &crate::GameData, town: &crate::town::Town) -> (FirstBounce, Vec<Bld>, Tiles) {
        use crate::geometry::{owned_tiles, town_from_save};
        let tiles = owned_tiles(town, &[]);
        let l = town_from_save(town, &[]);
        let stage: Vec<bool> = l.iter().map(|b| !b.planned).collect();
        let field = Field::new(gd, &l, &tiles, town, Some(stage), &FieldOpts { staff: Some(Default::default()), ..Default::default() });
        let pb = PackBuilder::new(gd, &field, &l, &[], 0.0, 1.0);
        let fb = FirstBounce { alive: alive_of(&pb.p0), ray: pb.p0.clone(), pb, last: None, cover: Default::default(), moved: Vec::new(), last_leg: f64::INFINITY, last_red: false };
        (fb, l, tiles)
    }

    fn launch_at(x: f64, deg: f64) -> Launch {
        use crate::fdlibm::{cos, radians, sin};
        Launch { x, aim: [cos(radians(deg)), sin(radians(deg))], order: None, staff: None }
    }

    /// Every launch the search allows (FirstBounce.ok) draws white in the game's preview (preview::PreviewTown, bxp preview:
    /// the helper's check before a harvest) on every fixture town, with the tiles as its save has them and with every
    /// resource tile emptied (8 Dec, bug report 20261208-202214-harvest-5ae21c: a search planned a launch the helper
    /// then refused as red).
    #[test]
    fn allowed_launches_draw_white_whatever_the_tiles_hold() {
        use crate::preview::PreviewTown;
        let (gd, towns) = fixture_towns();
        assert!(towns.len() >= 20, "{} fixture towns", towns.len());
        let (mut n, mut red_seen) = (0usize, 0usize);
        for (name, town) in towns {
            let (mut fb, l, tiles) = fb_of(&gd, &town);
            let mut empty = town.clone();
            for b in empty.buildings.iter_mut() {
                b.held_resources = Some(Default::default());
            }
            let (pt, pe) = (PreviewTown::new(&gd, &town), PreviewTown::new(&gd, &empty));
            let (xlo, xhi) = crate::sim::launch_range(&tiles);
            for xi in 0..=60 {
                let x = xlo + (xhi - xlo) * xi as f64 / 60.0;
                for deg in (20..=160).step_by(2) {
                    let ok = fb.ok(&gd, &l, &launch_at(x, deg as f64));
                    let (r1, r2) = (pt.preview(x, deg as f64).red, pe.preview(x, deg as f64).red);
                    assert!(!ok || (!r1 && !r2), "{name}: x {x}, {deg} degrees allowed but red (save's tiles {r1}, empty tiles {r2})");
                    red_seen += (r1 || r2) as usize;
                    n += 1;
                }
            }
        }
        assert!(red_seen > 0 && n > red_seen, "{red_seen} red of {n}");
    }

    /// The launch gate (firing_launch, layout::search's last step): a launch the game draws red on the demo town is
    /// re-aimed to the nearest one it fires (which bxp preview, the helper's check, draws white) and the log line says
    /// so; a launch it fires is left as it is.
    #[test]
    fn firing_launch_reaims_a_red_launch_and_keeps_a_white_one() {
        use crate::geometry::{owned_tiles, town_from_save};
        use crate::preview::PreviewTown;
        use crate::score::{make_ctx, CtxOpts};
        use std::sync::Arc;
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
        let gd = Arc::new(crate::GameData::from_json_str(&std::fs::read_to_string(root.join("web/app/src/data/gamedata.json")).unwrap()).unwrap());
        let town = Arc::new(crate::town::Town::from_json_str(&std::fs::read_to_string(root.join("data/fixtures/save-2dec-pre-harvest5.json")).unwrap()).unwrap());
        let ctx = make_ctx(gd.clone(), town.clone(), &CtxOpts { staff: Some(Default::default()), ..Default::default() });
        let (l, tiles) = (town_from_save(&town, &[]), owned_tiles(&town, &[]));
        let pt = PreviewTown::new(&gd, &town);
        // layout.selftest_red_preview's launch: red in this town (preview::tests::red_and_white_launches)
        let red = launch_at(16.93125, 20.0);
        assert!(pt.preview(red.x, 20.0).red);
        let (near, why) = firing_launch(&ctx, &l, &tiles, &red, None).unwrap().expect("re-aimed");
        assert!(why.starts_with("launch gate:"), "{why}");
        let nd = crate::fdlibm::degrees(crate::fdlibm::atan2(near.aim[1], near.aim[0]));
        assert!(!pt.preview(near.x, nd).red, "re-aimed x {}, {nd} degrees is red", near.x);
        assert!((near.x - red.x).abs() <= 2.0 * crate::decode::TILE, "re-aimed nearby: x {}", near.x);
        assert!(firing_launch(&ctx, &l, &tiles, &near, None).unwrap().is_none(), "the re-aimed launch passes the gate");
        let white = launch_at(16.93125, 90.0);
        assert!(!pt.preview(white.x, 90.0).red);
        assert!(firing_launch(&ctx, &l, &tiles, &white, None).unwrap().is_none());
    }

}
