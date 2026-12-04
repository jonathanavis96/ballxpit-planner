//! The Iron Fortress cluster and harvester-pack starts of the one search (layout.py mixed_starts' "pack" seeds and their
//! fallback), in engine-rs: layout.py asks for them (`bxp sim` score requests "fortress_start" / "pack_starts") and the
//! website's search builds them itself (layout.rs Mix::Pack), so both run the same code. A line-for-line port of
//! layout.fortress_start, _fortress_arrange, _place_in_range, _replace_displaced, _free_spots, first_hit_launches,
//! pack_layout and pack_start as they stood on 4 Dec (origin/main 7f4a15c3); on 4 Dec 18:3x the Fortress cluster start
//! won the one search on the maintainer's save (306 of 306 build points in one harvest) and the website's search had none.
//!
//! Every tie breaks as Python's did (min over (key, (x, y, rot)), stable sorts), so layout.py's seeds start from the same
//! layouts as before the port (the regression benchmark's identity check).

use crate::decode::TILE;
use crate::economy::needs_bp;
use crate::fdlibm::{cos, radians, sin};
use crate::gamedata::GameData;
use crate::geometry::{cells_of, centre, in_range, is_valid, tkey, tx, ty, Bld, Tiles};
use crate::rules::FirstBounce;
use crate::score::{repair_info, total_score, ScoreCtx};
use crate::seeds::{fortress_of, harvesters_by_res};
use crate::sim::{full_launch, launch_range, reachable_launch, start_launch_range, AIM_MAX_DEG, AIM_MIN_DEG};
use crate::town::Launch;
use rustc_hash::{FxHashMap, FxHashSet};

/// cell key -> layout index
type Occ = FxHashMap<i64, usize>;

/// (layout, launch, origin text) of a start.
pub type Start = (Vec<Bld>, Launch, String);

fn keys(gd: &GameData, b: &Bld) -> Vec<i64> {
    cells_of(gd, b).into_iter().map(|(x, y)| tkey(x, y)).collect()
}

fn axes(tiles: &Tiles) -> (Vec<i64>, Vec<i64>) {
    let mut xs: Vec<i64> = tiles.iter().map(|&k| tx(k)).collect();
    let mut ys: Vec<i64> = tiles.iter().map(|&k| ty(k)).collect();
    xs.sort_unstable();
    xs.dedup();
    ys.sort_unstable();
    ys.dedup();
    (xs, ys)
}

fn at(b: &Bld, p: [i64; 3]) -> Bld {
    let mut q = b.clone();
    q.x = p[0];
    q.y = p[1];
    q.rot = p[2];
    q
}

fn set(b: &mut Bld, p: [i64; 3]) {
    b.x = p[0];
    b.y = p[1];
    b.rot = p[2];
}

fn d2(a: (f64, f64), b: (f64, f64)) -> f64 {
    // Python's (ax - bx) ** 2 + (ay - by) ** 2 (** 2 on a float is the correctly rounded square, as x * x)
    (a.0 - b.0) * (a.0 - b.0) + (a.1 - b.1) * (a.1 - b.1)
}

/// layout._free_spots: (x, y, rot) where b fits on free owned tiles (occ), rotation, then y, then x, optionally only where
/// ok(b there) holds.
fn free_spots(gd: &GameData, b: &Bld, tiles: &Tiles, occ: &Occ, ok: Option<&dyn Fn(&Bld) -> bool>) -> Vec<[i64; 3]> {
    let (xs, ys) = axes(tiles);
    let mut out = Vec::new();
    for &rot in &gd.def(&b.ty).distinct {
        for &y in &ys {
            for &x in &xs {
                let q = at(b, [x, y, rot]);
                if keys(gd, &q).iter().all(|k| tiles.contains(k) && !occ.contains_key(k)) && ok.map(|f| f(&q)).unwrap_or(true) {
                    out.push([x, y, rot]);
                }
            }
        }
    }
    out
}

/// A spot's key: Python's key(Bld there), a number ("near") or a pair ("rows"); a number n is (n, 0).
type Key<'a> = &'a dyn Fn(&Bld) -> (f64, f64);

fn lt(a: &((f64, f64), [i64; 3]), b: &((f64, f64), [i64; 3])) -> bool {
    // Python tuple order on (key, (x, y, rot)); NaN never occurs here
    a.0 .0 < b.0 .0 || (a.0 .0 == b.0 .0 && (a.0 .1 < b.0 .1 || (a.0 .1 == b.0 .1 && a.1 < b.1)))
}

/// layout._place_in_range: every building of `members` (in that order) into range of l[s]: one already in range stays;
/// another goes to the free spot in range with the smallest key, else to the spot in range whose cells hold the fewest
/// buildings outside `fixed` (those are displaced). occ, fixed and displaced are updated in place; each member placed
/// joins `fixed`. false, with the failing member back where it was (or still displaced), when a member has no spot.
#[allow(clippy::too_many_arguments)]
fn place_in_range(
    gd: &GameData,
    l: &mut [Bld],
    occ: &mut Occ,
    s: usize,
    members: &[usize],
    tiles: &Tiles,
    fixed: &mut FxHashSet<usize>,
    displaced: &mut Vec<usize>,
    key: Option<Key>,
) -> bool {
    let src = l[s].clone();
    let fc = centre(gd, &src);
    let near = |q: &Bld| (d2(centre(gd, q), fc), 0.0);
    let key: Key = key.unwrap_or(&near);
    let ok = |q: &Bld| in_range(gd, &src, q);
    for &i in members {
        if !displaced.contains(&i) && in_range(gd, &src, &l[i]) {
            fixed.insert(i);
            continue;
        }
        let was = displaced.contains(&i);
        if !was {
            for k in keys(gd, &l[i]) {
                occ.remove(&k);
            }
        } else {
            displaced.retain(|&j| j != i);
        }
        let b = l[i].clone();
        let spots = free_spots(gd, &b, tiles, occ, Some(&ok));
        let (best, hit): ([i64; 3], Vec<usize>) = if !spots.is_empty() {
            let mut best: Option<((f64, f64), [i64; 3])> = None;
            for p in spots {
                let k = (key(&at(&b, p)), p);
                if best.as_ref().map(|bk| lt(&k, bk)).unwrap_or(true) {
                    best = Some(k);
                }
            }
            (best.unwrap().1, Vec::new())
        } else {
            // displace others: the spot in range whose cells hold the fewest movable buildings
            let free_of_fixed: Occ = occ.iter().filter(|(_, j)| fixed.contains(j)).map(|(c, j)| (*c, *j)).collect();
            let mut best: Option<(usize, (f64, f64), [i64; 3], Vec<usize>)> = None;
            for p in free_spots(gd, &b, tiles, &free_of_fixed, Some(&ok)) {
                let q = at(&b, p);
                let mut hs: Vec<usize> = keys(gd, &q).iter().filter_map(|c| occ.get(c).copied()).collect();
                hs.sort_unstable();
                hs.dedup();
                let kq = key(&q);
                let better = match &best {
                    None => true,
                    Some((n, kb, pb, _)) => hs.len() < *n || (hs.len() == *n && lt(&(kq, p), &(*kb, *pb))),
                };
                if better {
                    best = Some((hs.len(), kq, p, hs));
                }
            }
            match best {
                Some((_, _, p, hs)) => (p, hs),
                None => {
                    if was {
                        displaced.push(i);
                    } else {
                        for k in keys(gd, &l[i]) {
                            occ.insert(k, i);
                        }
                    }
                    return false;
                }
            }
        };
        for j in hit {
            for k in keys(gd, &l[j]) {
                occ.remove(&k);
            }
            displaced.push(j);
        }
        set(&mut l[i], best);
        for k in keys(gd, &l[i]) {
            occ.insert(k, i);
        }
        fixed.insert(i);
    }
    true
}

/// layout._replace_displaced: every displaced building (largest first) to the free spot nearest where it was; false when
/// one does not fit.
fn replace_displaced(gd: &GameData, l: &mut [Bld], occ: &mut Occ, displaced: &mut Vec<usize>, tiles: &Tiles) -> bool {
    let mut order = displaced.clone();
    order.sort_by_key(|&k| std::cmp::Reverse(cells_of(gd, &l[k]).len())); // (stable, as Python's sort)
    for j in order {
        let b = l[j].clone();
        let o = centre(gd, &b);
        let spots = free_spots(gd, &b, tiles, occ, None);
        if spots.is_empty() {
            return false;
        }
        let mut best: Option<((f64, f64), [i64; 3])> = None;
        for p in spots {
            let k = ((d2(centre(gd, &at(&b, p)), o), 0.0), p);
            if best.as_ref().map(|bk| lt(&k, bk)).unwrap_or(true) {
                best = Some(k);
            }
        }
        set(&mut l[j], best.unwrap().1);
        for k in keys(gd, &l[j]) {
            occ.insert(k, j);
        }
    }
    displaced.clear();
    true
}

fn occ_all(gd: &GameData, l: &[Bld]) -> Occ {
    let mut occ = Occ::default();
    for (i, b) in l.iter().enumerate() {
        for k in keys(gd, b) {
            occ.insert(k, i);
        }
    }
    occ
}

/// layout._fortress_arrange: l with the Iron Fortress l[f] at pos and every build site of `sites` inside its range (a
/// site in range stays; another to the free spot in range nearest the Fortress, else the spot displacing the fewest
/// others, which then go to the free spot nearest where they were). (layout, sites in range) or None.
pub fn fortress_arrange(gd: &GameData, l: &[Bld], f: usize, pos: [i64; 3], sites: &[usize], tiles: &Tiles) -> Option<(Vec<Bld>, usize)> {
    let mut l = l.to_vec();
    let mut occ = occ_all(gd, &l);
    for k in keys(gd, &l[f]) {
        occ.remove(&k);
    }
    set(&mut l[f], pos);
    let fk = keys(gd, &l[f]);
    if !fk.iter().all(|k| tiles.contains(k)) {
        return None;
    }
    let mut fixed: FxHashSet<usize> = [f].into_iter().collect();
    let mut displaced: Vec<usize> = Vec::new();
    for k in &fk {
        if let Some(&j) = occ.get(k) {
            if !displaced.contains(&j) {
                displaced.push(j);
            }
        }
    }
    for j in displaced.clone() {
        for k in keys(gd, &l[j]) {
            occ.remove(&k);
        }
    }
    for &k in &fk {
        occ.insert(k, f);
    }
    let mut order = sites.to_vec();
    order.sort_by_key(|&k| std::cmp::Reverse(cells_of(gd, &l[k]).len()));
    if !place_in_range(gd, &mut l, &mut occ, f, &order, tiles, &mut fixed, &mut displaced, None) {
        return None;
    }
    if !replace_displaced(gd, &mut l, &mut occ, &mut displaced, tiles) || !is_valid(gd, &l, tiles) {
        return None;
    }
    let n = sites.iter().filter(|&&i| in_range(gd, &l[f], &l[i])).count();
    Some((l, n))
}

/// layout.first_hit_launches: every launch on a grid (x every step_tiles over the bottom row, aim 20-160 degrees every
/// step_deg; the launch's worker order) whose first bounce is a building of type `target`.
pub fn first_hit_launches(gd: &GameData, fb: &mut FirstBounce, l: &[Bld], tiles: &Tiles, launch: &Launch, step_tiles: f64, step_deg: f64, target: &str) -> Vec<Launch> {
    let xr = launch_range(tiles);
    let mut out = Vec::new();
    let n = ((AIM_MAX_DEG - AIM_MIN_DEG) / step_deg + 1e-9) as i64 + 1;
    let mut x = xr.0;
    while x <= xr.1 + 1e-9 {
        for k in 0..n {
            let a = radians(AIM_MIN_DEG + k as f64 * step_deg);
            let ln = Launch { x, aim: [cos(a), sin(a)], order: launch.order.clone(), staff: launch.staff.clone() };
            if let Some(h) = fb.of(gd, l, &ln) {
                if h >= 0 && l[h as usize].ty == target {
                    out.push(ln);
                }
            }
        }
        x += step_tiles * TILE;
    }
    out
}

/// Spots fortress_start tries (layout.fortress_start's `top`).
pub const FORT_TOP: usize = 6;
/// Launches per spot it scores at most (an even spread of the ones that first hit the Fortress).
pub const FORT_LAUNCHES: usize = 40;

/// layout.fortress_start: when the Iron Fortress's ability is active and the town has build sites, the Fortress near the
/// launch lane (spots in the bottom six rows, nearest the launch column first), every build site placed in its range
/// (fortress_arrange) and the launch that first hits the Fortress (0.5-tile, 2-degree grid) scoring best. Of the FORT_TOP
/// nearest spots that work, the variant-th best by the search's score. (layout, launch, origin) or None.
pub fn fortress_start(ctx: &ScoreCtx, start: &[Bld], tiles: &Tiles, base: &[Bld], launch: &Launch, variant: usize, log: &mut dyn FnMut(String)) -> Option<Start> {
    let gd = &*ctx.gd;
    let f = fortress_of(ctx, start)?;
    let sites: Vec<usize> = start.iter().enumerate().filter(|(i, b)| !b.planned && needs_bp(&b.state) && *i != f).map(|(i, _)| i).collect();
    if sites.is_empty() {
        return None;
    }
    let launch = full_launch(&ctx.town, launch);
    let mut fb = FirstBounce::new(ctx, start, tiles, None);
    let fort = &start[f];
    let lcol = launch.x / TILE;
    let (xs, ys) = axes(tiles);
    let mut cands: Vec<(f64, [i64; 3])> = Vec::new();
    for &rot in &gd.def(&fort.ty).distinct {
        for &y in ys.iter().take(6) {
            for &x in &xs {
                let q = at(fort, [x, y, rot]);
                if keys(gd, &q).iter().all(|k| tiles.contains(k)) {
                    let (cx, cy) = centre(gd, &q);
                    cands.push(((cx / TILE - lcol).abs() + 0.5 * cy / TILE, [x, y, rot]));
                }
            }
        }
    }
    cands.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal).then(a.1.cmp(&b.1)));
    let mut found: Vec<([i64; 3], Vec<Bld>, Vec<Launch>)> = Vec::new();
    for (_, pos) in cands {
        let Some((l, n)) = fortress_arrange(gd, start, f, pos, &sites, tiles) else { continue };
        if n < sites.len() {
            continue;
        }
        let lns = first_hit_launches(gd, &mut fb, &l, tiles, &launch, 0.5, 2.0, &fort.ty);
        if lns.is_empty() {
            continue;
        }
        found.push((pos, l, lns));
        if found.len() >= FORT_TOP {
            break;
        }
    }
    if found.is_empty() {
        log("fortress start: no spot near the launch lane takes every build site into range with a launch that first hits the Fortress".into());
        return None;
    }
    let mut scored: Vec<(f64, [i64; 3], Vec<Bld>, Launch)> = Vec::new();
    for (pos, l, mut lns) in found {
        if lns.len() > FORT_LAUNCHES {
            let m = lns.len() - 1;
            lns = (0..FORT_LAUNCHES).map(|k| lns[crate::py::py_round((k * m) as f64 / (FORT_LAUNCHES - 1) as f64) as usize].clone()).collect();
        }
        let mut best: Option<(Launch, f64)> = None;
        for ln in lns {
            let s = total_score(ctx, &l, tiles, base, &ln).0;
            if best.as_ref().map(|b| s > b.1).unwrap_or(true) {
                best = Some((ln, s));
            }
        }
        let (ln, s) = best.unwrap();
        scored.push((s, pos, l, ln));
    }
    scored.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal)); // stable: Python's key=-score
    let k = variant % scored.len();
    let (s, pos, l, ln) = scored.swap_remove(k);
    log(format!(
        "fortress start {}: Iron Fortress #{} at ({}, {}, {}), all {} build sites in its range, launch x {:.2}, {:.1} deg first hits it (score {:.1}; {} spots tried)",
        variant,
        fort.id,
        pos[0],
        pos[1],
        pos[2],
        sites.len(),
        ln.x,
        crate::fdlibm::degrees(crate::fdlibm::atan2(ln.aim[1], ln.aim[0])),
        s,
        scored.len() + 1
    ));
    let ln = reachable_launch(&full_launch(&ctx.town, &ln), start_launch_range(ctx, tiles));
    Some((l, ln, format!("Iron Fortress cluster {} (Fortress at {},{})", variant, pos[0], pos[1])))
}

/// layout.PACK_RECIPES: (base, mode, spot order) per pack variant; the base is "save" or the Fortress cluster variant.
pub const PACK_RECIPES: [(Option<usize>, &str, &str); 6] =
    [(Some(0), "all", "near"), (Some(1), "broken", "rows"), (None, "all", "rows"), (Some(0), "broken", "rows"), (None, "broken", "near"), (Some(1), "all", "near")];

/// The resource of a type, as layout.roles' "resource" (kWheat, kWood, kStone, ...).
fn resource_of(gd: &GameData, t: &str) -> Option<String> {
    gd.roles(t).resource.clone()
}

/// layout.pack_layout: l0 with its resource tiles packed round their harvesters. Harvesters and `fixed` stay. "broken":
/// only the tiles out of every harvester's range move, into range of the main harvester (the biggest draw), else of
/// another; "all": every tile not in its main harvester's range moves there while room can be made, the rest as
/// "broken". Spot order "near" (nearest the harvester's centre) or "rows" (its own rows first). (layout, tiles moved,
/// tiles still out of range) or None.
pub fn pack_layout(ctx: &ScoreCtx, l0: &[Bld], tiles: &Tiles, mode: &str, order: &str, fixed0: &[usize]) -> Option<(Vec<Bld>, usize, Vec<usize>)> {
    let gd = &*ctx.gd;
    let mut l = l0.to_vec();
    let mut occ = occ_all(gd, &l);
    let hb = harvesters_by_res(ctx, &l);
    let mut fixed: FxHashSet<usize> = fixed0.iter().copied().collect();
    for hs in hb.values() {
        fixed.extend(hs.iter().copied());
    }
    let mut displaced: Vec<usize> = Vec::new();
    let mut moved = 0usize;
    // Python's sorted(hb): the resource names in order
    let mut res: Vec<(String, Vec<usize>)> = hb.iter().map(|(r, hs)| (crate::economy::RES[*r as usize].to_string(), hs.clone())).collect();
    res.sort_by(|a, b| a.0.cmp(&b.0));
    for (rname, hs) in res {
        let ts: Vec<usize> = l
            .iter()
            .enumerate()
            .filter(|(t, b)| !b.planned && resource_of(gd, &b.ty).as_deref() == Some(rname.as_str()) && !fixed.contains(t))
            .map(|(t, _)| t)
            .collect();
        let keyf = |l: &[Bld], h: usize| -> Box<dyn Fn(&Bld) -> (f64, f64)> {
            let (hx, hy) = centre(gd, &l[h]);
            if order == "rows" {
                Box::new(move |q: &Bld| {
                    let (cx, cy) = centre(gd, q);
                    ((cy - hy).abs(), (cx - hx).abs())
                })
            } else {
                Box::new(move |q: &Bld| (d2(centre(gd, q), (hx, hy)), 0.0))
            }
        };
        if mode == "all" {
            for &t in &ts {
                if in_range(gd, &l[hs[0]], &l[t]) {
                    fixed.insert(t);
                }
            }
            for &t in &ts {
                if fixed.contains(&t) {
                    continue;
                }
                let before = l[t].pos();
                let k = keyf(&l, hs[0]);
                if place_in_range(gd, &mut l, &mut occ, hs[0], &[t], tiles, &mut fixed, &mut displaced, Some(&*k)) {
                    moved += (l[t].pos() != before) as usize;
                }
            }
        }
        for &t in &ts {
            if fixed.contains(&t) && !displaced.contains(&t) {
                continue;
            }
            if hs.iter().any(|&h| in_range(gd, &l[h], &l[t])) && !displaced.contains(&t) {
                fixed.insert(t);
                continue;
            }
            let before = l[t].pos();
            for &h in &hs {
                let k = keyf(&l, h);
                if place_in_range(gd, &mut l, &mut occ, h, &[t], tiles, &mut fixed, &mut displaced, Some(&*k)) {
                    moved += (l[t].pos() != before) as usize;
                    break;
                }
            }
        }
    }
    if !replace_displaced(gd, &mut l, &mut occ, &mut displaced, tiles) || !is_valid(gd, &l, tiles) {
        return None;
    }
    let left: Vec<usize> = repair_info(ctx, &l).pairs.into_iter().filter(|(t, hs)| !hs.iter().any(|&h| in_range(gd, &l[h], &l[*t]))).map(|(t, _)| t).collect();
    Some((l, moved, left))
}

/// The pack seeds of one search in turn (layout.mixed_starts' "pack" seeds, pack_start with its Fortress clusters
/// cached): next() is the next pack seed's start, None for the save.
pub struct PackSeq<'a> {
    ctx: &'a ScoreCtx,
    start: &'a [Bld],
    tiles: &'a Tiles,
    base: &'a [Bld],
    launch: Launch,
    forts: FxHashMap<usize, Option<Start>>,
    tried: FxHashSet<usize>,
    np: usize,
    /// Fortress clusters allowed (the Fortress's ability is active and the town has build sites; layout.py without a
    /// base turns them off).
    pub fort_ok: bool,
    has_pairs: bool,
}

impl<'a> PackSeq<'a> {
    pub fn new(ctx: &'a ScoreCtx, start: &'a [Bld], tiles: &'a Tiles, base: &'a [Bld], launch: &Launch) -> PackSeq<'a> {
        let fort_ok = fortress_of(ctx, start).is_some() && start.iter().any(|b| needs_bp(&b.state) && !b.planned);
        let has_pairs = !repair_info(ctx, start).pairs.is_empty();
        PackSeq { ctx, start, tiles, base, launch: launch.clone(), forts: FxHashMap::default(), tried: FxHashSet::default(), np: 0, fort_ok, has_pairs }
    }

    /// layout.fortress_start, cached by variant (pack_start's `forts`).
    pub fn fort(&mut self, v: usize, log: &mut dyn FnMut(String)) -> Option<Start> {
        if !self.forts.contains_key(&v) {
            let r = fortress_start(self.ctx, self.start, self.tiles, self.base, &self.launch, v, log);
            self.forts.insert(v, r);
        }
        self.forts[&v].clone()
    }

    /// layout.pack_start for one variant.
    pub fn pack(&mut self, variant: usize, log: &mut dyn FnMut(String)) -> Option<Start> {
        if !self.has_pairs {
            return None;
        }
        let gd = &*self.ctx.gd;
        let (bv, mode, order) = PACK_RECIPES[variant % PACK_RECIPES.len()];
        let (l0, ln, what, fixed): (Vec<Bld>, Launch, String, Vec<usize>) = match bv {
            None => {
                let ln = reachable_launch(&full_launch(&self.ctx.town, &self.launch), start_launch_range(self.ctx, self.tiles));
                (self.start.to_vec(), ln, "the save".to_string(), Vec::new())
            }
            Some(v) => {
                let (l0, ln, what) = self.fort(v, log)?;
                let f = fortress_of(self.ctx, &l0)?;
                let mut fixed: Vec<usize> = vec![f];
                for (i, b) in l0.iter().enumerate() {
                    if needs_bp(&b.state) && !b.planned && in_range(gd, &l0[f], b) && i != f {
                        fixed.push(i);
                    }
                }
                (l0, ln, what, fixed)
            }
        };
        let Some((l, moved, left)) = pack_layout(self.ctx, &l0, self.tiles, mode, order, &fixed) else {
            log(format!("pack start {}: no room to pack the resource tiles round their harvesters on {}", variant, what));
            return None;
        };
        log(format!(
            "pack start {}: {}, {} resource tiles packed round their harvesters ({}, {}){}",
            variant,
            what,
            moved,
            mode,
            order,
            if left.is_empty() {
                "; every tile in a harvester's range".to_string()
            } else {
                format!("; still out of range: {}", left.iter().map(|&t| format!("{} #{}", gd.def(&l[t].ty).name.clone().unwrap_or_default(), l[t].id)).collect::<Vec<_>>().join(", "))
            }
        ));
        let ln = reachable_launch(&full_launch(&self.ctx.town, &ln), start_launch_range(self.ctx, self.tiles));
        Some((l, ln, format!("harvester pack {} ({}, {}) on {}", variant, mode, order, what)))
    }

    /// The next pack seed's start (layout.mixed_starts' "pack" branch): the next recipe not tried whose base exists, else a
    /// Fortress cluster; None: the seed starts from the save.
    pub fn next(&mut self, log: &mut dyn FnMut(String)) -> Option<Start> {
        let n = PACK_RECIPES.len();
        let mut r = None;
        while r.is_none() && self.np < 2 * n {
            let v = self.np % n;
            self.np += 1;
            if self.tried.contains(&v) || (PACK_RECIPES[v].0.is_some() && !self.fort_ok) {
                continue;
            }
            self.tried.insert(v);
            r = self.pack(v, log);
        }
        if r.is_none() && self.fort_ok {
            let v = self.forts.len() % 2;
            r = self.fort(v, log);
        }
        r
    }
}

/// layout.scrambled: a random valid layout of start's buildings (each at a random free spot and rotation, in random
/// order; Python's random.Random(seed) draw for draw, rng.rs), or None if the town is too packed.
pub fn scrambled(gd: &GameData, start: &[Bld], tiles: &Tiles, seed: u64, tries: usize) -> Option<Vec<Bld>> {
    let mut rnd = crate::rng::Rng::from_u64(seed);
    let tl = sorted_tiles(tiles);
    for _ in 0..tries {
        let mut new = start.to_vec();
        let mut occ: FxHashSet<i64> = FxHashSet::default();
        let mut ok = true;
        for i in rnd.sample_all(new.len()) {
            let mut placed = false;
            for _ in 0..400 {
                let (x, y) = *rnd.choice(&tl);
                let rot = *rnd.choice(&gd.def(&new[i].ty).distinct);
                set(&mut new[i], [x, y, rot]);
                let cs = keys(gd, &new[i]);
                if cs.iter().all(|k| tiles.contains(k) && !occ.contains(k)) {
                    occ.extend(cs);
                    placed = true;
                    break;
                }
            }
            if !placed {
                ok = false;
                break;
            }
        }
        if ok && is_valid(gd, &new, tiles) {
            return Some(new);
        }
    }
    None
}

fn sorted_tiles(tiles: &Tiles) -> Vec<(i64, i64)> {
    let mut tl: Vec<(i64, i64)> = tiles.iter().map(|&k| (tx(k), ty(k))).collect();
    tl.sort_unstable();
    tl
}

/// layout.shuffled: a random valid layout reached from start by `swaps` random tries to swap two buildings' places (each
/// in any rotation that fits) or move one to a random free spot (Python's random.Random(seed), draw for draw).
pub fn shuffled_py(gd: &GameData, start: &[Bld], tiles: &Tiles, seed: u64, swaps: usize) -> Option<Vec<Bld>> {
    let mut rnd = crate::rng::Rng::from_u64(seed);
    let mut l = start.to_vec();
    let n = l.len();
    if n == 0 {
        return Some(l);
    }
    let tl = sorted_tiles(tiles);
    let mut occ: FxHashMap<i64, usize> = FxHashMap::default();
    for (i, b) in l.iter().enumerate() {
        for k in keys(gd, b) {
            occ.insert(k, i);
        }
    }
    let free = |gd: &GameData, b: &Bld, occ: &FxHashMap<i64, usize>| keys(gd, b).iter().all(|k| tiles.contains(k) && !occ.contains_key(k));
    for _ in 0..swaps {
        let a = rnd.index(n);
        if rnd.random() < 0.3 {
            let (x, y) = *rnd.choice(&tl);
            let old = l[a].pos();
            for k in keys(gd, &l[a]) {
                occ.remove(&k);
            }
            let rot = *rnd.choice(&gd.def(&l[a].ty).distinct);
            set(&mut l[a], [x, y, rot]);
            if !free(gd, &l[a], &occ) {
                set(&mut l[a], old);
            }
            for k in keys(gd, &l[a]) {
                occ.insert(k, a);
            }
            continue;
        }
        let b = rnd.index(n);
        if a == b {
            continue;
        }
        let (pa, pb) = (l[a].pos(), l[b].pos());
        for k in keys(gd, &l[a]).into_iter().chain(keys(gd, &l[b])) {
            occ.remove(&k);
        }
        let ra = *rnd.choice(&gd.def(&l[a].ty).distinct);
        set(&mut l[a], [pb[0], pb[1], ra]);
        let rb = *rnd.choice(&gd.def(&l[b].ty).distinct);
        set(&mut l[b], [pa[0], pa[1], rb]);
        let (ca, cb) = (keys(gd, &l[a]), keys(gd, &l[b]));
        if !(free(gd, &l[a], &occ) && free(gd, &l[b], &occ) && !ca.iter().any(|k| cb.contains(k))) {
            set(&mut l[a], pa);
            set(&mut l[b], pb);
        }
        for k in keys(gd, &l[a]) {
            occ.insert(k, a);
        }
        for k in keys(gd, &l[b]) {
            occ.insert(k, b);
        }
    }
    if is_valid(gd, &l, tiles) {
        Some(l)
    } else {
        None
    }
}

/// layout.mixed_starts' "random" seed: scrambled (10 tries), else 3000 random swaps of the save, else the save. Seed
/// 7919 x the search seed, as layout.py's. (layout, origin)
pub fn random_start(gd: &GameData, start: &[Bld], tiles: &Tiles, search_seed: u64) -> (Vec<Bld>, String) {
    if let Some(l) = scrambled(gd, start, tiles, 7919 * search_seed, 10) {
        return (l, "random layout".into());
    }
    match shuffled_py(gd, start, tiles, 7919 * search_seed, 3000) {
        Some(l) => (l, "random layout (3000 random swaps of the save)".into()),
        None => (start.to_vec(), "the save (no room for a random layout)".into()),
    }
}
