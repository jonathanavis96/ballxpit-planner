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
        FirstBounce { pb, alive, ray, last: None, last_leg: f64::INFINITY, last_red: false }
    }

    /// The first thing hit at the exact launch on layout l: layout index, harvest WALL / BOTTOM, or None.
    pub fn of(&mut self, gd: &crate::GameData, l: &[Bld], launch: &Launch) -> Option<i32> {
        let same = self.last.as_ref().is_some_and(|q| q.len() == l.len() && q.iter().zip(l).all(|(a, b)| *a == (b.x, b.y, b.rot)));
        if !same {
            self.pb.build_ray(gd, l, &mut self.ray);
            self.last = Some(l.iter().map(|b| (b.x, b.y, b.rot)).collect());
        }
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
    /// preview).
    pub fn ok(&mut self, gd: &crate::GameData, l: &[Bld], launch: &Launch) -> bool {
        self.of(gd, l, launch);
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
}
