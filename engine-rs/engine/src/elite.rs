//! THE ELITE ARCHIVE (layout.py ELITE, #348; onecopy, 8 Dec: in the engine, so the helper's and the website's search can
//! keep one too, from the same code). Every kind of start's best layout (its lineage: what the search that found it started
//! from), kept across searches of one town in a small JSON file the caller stores (layout.py data/elite/<town>.json; the
//! engine never touches files). Its entries are candidates of the final pick, and the best ones start some seeds (the zoned
//! ones: the rebuilds that need the most maturing).
//!
//! An entry: {"kind", "value", "label", "save_tag", "aim_mode", "frame_dt", "updated", "final": [{"id", "type", "pos": [x,
//! y, rot], "planned"}], "launch_exact": {"x_world", "aim", "order"}, "staffing": {id: character}} (layout.py's format, so the
//! files written before stay readable).

use crate::fdlibm::{atan2, cos, radians, sin};
use crate::gamedata::GameData;
use crate::geometry::{cells_of, is_valid, place_free, tkey, Bld, Tiles};
use crate::score::ScoreCtx;
use crate::sim::{AIM_MAX_DEG, AIM_MIN_DEG};
use crate::town::{Launch, Staff, Town};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};

/// Entries kept (one per kind, the best first): layout.py ELITE_MAX.
pub const MAX: usize = 8;
/// An entry whose built buildings are less than this share of the save's is another town's (layout.py ELITE_MIN_OVERLAP).
pub const MIN_OVERLAP: f64 = 0.8;

/// The kind of a search's start from its origin text (layout.py START_KINDS / start_kind): the lineage an entry is kept
/// under. The texts are the engine's own (layout::search's seedOrigin) and layout.py's earlier ones.
pub fn lineage_of(origin: &str) -> &'static str {
    const KINDS: &[(&str, &str)] = &[
        ("elite ", "elite"),
        ("round 2: ", "round 2"),
        ("Well + Fortress", "well + fortress"),
        ("beside an unbought plot", "gap"),
        ("funnel", "funnel"),
        ("top block", "top block"),
        ("zoned", "zoned"),
        ("polished", "polish"),
        ("district", "district"),
        ("Iron Fortress", "fortress"),
        ("harvester-pack", "pack"),
        ("pack", "pack"),
        ("earlier plan", "earlier plan"),
        ("random", "fresh (random)"),
        ("strategy", "strategy"),
        ("the save", "current layout"),
    ];
    KINDS.iter().find(|(k, _)| origin.contains(k)).map(|(_, v)| *v).unwrap_or("other")
}

/// An entry's layout on this town (layout.py elite_repair): (layout, note) or the reason it does not fit. A town that
/// changed since (a building bought, sold or upgraded) is repaired rather than refused: a building of the start the entry
/// has (same id and type) takes the entry's position when it fits; one it does not have, or whose position no longer fits,
/// keeps its spot in the start if free, else the first free one; the entry's buildings the start does not have are dropped.
pub fn repair(gd: &GameData, start: &[Bld], entry: &Value, tiles: &Tiles) -> Result<(Vec<Bld>, Option<String>), String> {
    let fin: HashMap<i64, &Value> = entry
        .get("final")
        .and_then(|f| f.as_array())
        .map(|a| a.iter().filter_map(|f| Some((f.get("id")?.as_i64()?, f))).collect())
        .unwrap_or_default();
    let ty_of = |f: &Value| f.get("type").and_then(|t| t.as_str()).unwrap_or("").to_string();
    let planned_of = |f: &Value| f.get("planned").and_then(|p| p.as_bool()).unwrap_or(false);
    let built: Vec<&Bld> = start.iter().filter(|b| !b.planned).collect();
    let same = built.iter().filter(|b| fin.get(&b.id).is_some_and(|f| ty_of(f) == b.ty && !planned_of(f))).count();
    if built.is_empty() || (same as f64) < MIN_OVERLAP * built.len() as f64 {
        return Err(format!("another town ({same} of this save's {} buildings in it)", built.len()));
    }
    let fits = |b: &Bld, occ: &HashSet<i64>| cells_of(gd, b).iter().all(|&(x, y)| tiles.contains(&tkey(x, y)) && !occ.contains(&tkey(x, y)));
    let mut l: Vec<Bld> = Vec::new();
    let mut loose: Vec<Bld> = Vec::new();
    let mut occ: HashSet<i64> = HashSet::new();
    for b in start {
        let mut c = b.clone();
        if let Some(f) = fin.get(&b.id).filter(|f| ty_of(f) == b.ty) {
            let p = f.get("pos").and_then(|p| p.as_array());
            let g = |i: usize| p.and_then(|p| p.get(i)).and_then(|v| v.as_f64()).unwrap_or(0.0) as i64;
            c.x = g(0);
            c.y = g(1);
            c.rot = g(2);
            if fits(&c, &occ) {
                occ.extend(cells_of(gd, &c).iter().map(|&(x, y)| tkey(x, y)));
                l.push(c);
                continue;
            }
        }
        loose.push(b.clone());
    }
    let n_loose = loose.len();
    for mut c in loose {
        if !fits(&c, &occ) {
            let Some(p) = place_free(gd, &l, tiles, &c.ty, c.id) else {
                return Err(format!("no room for {} #{}", gd.def(&c.ty).name.clone().unwrap_or_else(|| c.ty.clone()), c.id));
            };
            c.x = p.x;
            c.y = p.y;
            c.rot = p.rot;
        }
        occ.extend(cells_of(gd, &c).iter().map(|&(x, y)| tkey(x, y)));
        l.push(c);
    }
    let order: HashMap<i64, usize> = start.iter().enumerate().map(|(i, b)| (b.id, i)).collect();
    l.sort_by_key(|b| order[&b.id]);
    if !is_valid(gd, &l, tiles) {
        return Err("does not fit".into());
    }
    Ok((l, (n_loose > 0).then(|| format!("{n_loose} building(s) put back"))))
}

/// The save's worker of each building (layout.py worker_map): id -> character, None for nobody.
fn workers(town: &Town) -> BTreeMap<i64, Option<String>> {
    town.buildings.iter().map(|b| (b.id, crate::staffing::worker_of(town, b.id))).collect()
}

/// A plan's staffing as a launch's staff (what differs from the save), None when it has none or it does not fit this save
/// any more: a building or character gone, a character the game cannot send, one in two places (layout.py plan_staff).
pub fn plan_staff(town: &Town, plan: &Value) -> Option<Staff> {
    let st = plan.get("staffing").and_then(|s| s.as_object())?;
    let before = workers(town);
    let mut out: Staff = BTreeMap::new();
    for (k, c) in st {
        let bid: i64 = k.parse().ok()?;
        let had = before.get(&bid)?;
        let c = c.as_str().filter(|s| !s.is_empty()).map(String::from);
        if let Some(ch) = &c {
            let tc = town.chars.iter().find(|t| &t.ty == ch)?;
            if ch == "kInfluencer" || !crate::sim::available_char(town, tc) || !(tc.state_is("kIdle") || tc.state_is("kWorking")) {
                return None;
            }
        }
        if *had != c {
            out.insert(bid, c);
        }
    }
    let mut after = before.clone();
    after.extend(out.clone());
    let who: Vec<&String> = after.values().flatten().collect();
    let uniq: HashSet<&&String> = who.iter().collect();
    (!out.is_empty() && uniq.len() == who.len()).then_some(out)
}

/// An earlier plan's (or entry's) launch on this town (layout.py plan_launch + start_launch): its launch_exact (else its
/// rounded launch, else `cur`), the worker order its characters that are in the save's order first and the save's others
/// after them, the aim into 20-160 degrees, the x where a search in this aim mode starts (sim::start_launch_range), and its
/// staffing when it still fits (plan_staff).
pub fn launch_of(ctx: &ScoreCtx, tiles: &Tiles, plan: &Value, cur: &Launch) -> Launch {
    let le = plan.get("launch_exact").or_else(|| plan.get("launch")).cloned().unwrap_or(json!({}));
    let x = le.get("x_world").and_then(|v| v.as_f64());
    let aim = le.get("aim").and_then(|a| a.as_array()).and_then(|a| Some([a.first()?.as_f64()?, a.get(1)?.as_f64()?]));
    let (x, mut aim) = match (x, aim) {
        (Some(x), Some(a)) => (x, a),
        _ => (cur.x, cur.aim),
    };
    let save_order = &ctx.town.char_worker_order;
    let mut order: Vec<String> = le
        .get("order")
        .and_then(|o| o.as_array())
        .map(|o| o.iter().filter_map(|c| c.as_str()).filter(|c| save_order.iter().any(|s| s == c)).map(String::from).collect())
        .unwrap_or_default();
    for c in save_order {
        if !order.contains(c) {
            order.push(c.clone());
        }
    }
    let a = atan2(aim[1], aim[0]);
    if !(radians(AIM_MIN_DEG) <= a && a <= radians(AIM_MAX_DEG)) {
        let c = a.max(radians(AIM_MIN_DEG)).min(radians(AIM_MAX_DEG));
        aim = [cos(c), sin(c)];
    }
    let ln = Launch { x, aim, order: Some(order), staff: None };
    let ln = crate::sim::reachable_launch(&crate::sim::full_launch(&ctx.town, &ln), crate::sim::start_launch_range(ctx, tiles));
    Launch { staff: plan_staff(&ctx.town, plan), ..ln }
}

/// Which seeds start from the archive's best entries (layout.py elite_seed_plan): the zoned seeds of the one search's list
/// (the rebuilds that need the most maturing; 7 Dec, his save at 172 Hz: zoned chains never gave the pick at 12,000 moves),
/// at most `n` of them (default half the seeds), never a hand-aim seed. Returns their places in `seeds`, in order: the
/// first takes the best entry, the next the second best, and so on.
pub fn seed_plan(seeds: &[crate::onesearch::Seed], n: Option<usize>) -> Vec<usize> {
    let n = n.unwrap_or(seeds.len() / 2);
    (0..seeds.len()).filter(|&k| matches!(seeds[k].kind, crate::onesearch::Kind::Zone(_)) && !seeds[k].hand).take(n).collect()
}

/// One candidate for the archive: its lineage, its value as the pick ranks it (the one exact run in helper aim, the check
/// without a trapped worker's lift by hand), whether it keeps every rule and fires, its layout and launch.
pub struct Row<'a> {
    pub kind: String,
    pub value: f64,
    pub ok: bool,
    pub label: String,
    pub layout: &'a [Bld],
    pub launch: &'a Launch,
}

/// The archive after a search (layout.py elite_update): every kind's best acceptable row (this search's and the archive's
/// own, scored alike) becomes that kind's entry; the best MAX kinds are kept, best first. Empty: nothing to keep (the
/// caller leaves its file as it is).
pub fn update(town: &Town, rows: &[Row], save_tag: &str, aim_mode: &str, frame_dt: Option<f64>, now: &str) -> Vec<Value> {
    let mut best: BTreeMap<&str, &Row> = BTreeMap::new();
    for r in rows {
        if r.kind.is_empty() || !r.ok || !r.value.is_finite() {
            continue;
        }
        if best.get(r.kind.as_str()).is_none_or(|b| r.value > b.value) {
            best.insert(r.kind.as_str(), r);
        }
    }
    let mut v: Vec<&Row> = best.into_values().collect();
    v.sort_by(|a, b| b.value.partial_cmp(&a.value).unwrap_or(std::cmp::Ordering::Equal));
    let save_workers = workers(town);
    v.into_iter()
        .take(MAX)
        .map(|r| {
            let ln = crate::sim::full_launch(town, r.launch);
            let mut staffing: BTreeMap<String, String> = BTreeMap::new();
            for (id, c) in save_workers.iter().chain(r.launch.staff.iter().flatten()) {
                match c {
                    Some(c) if !c.is_empty() => {
                        staffing.insert(id.to_string(), c.clone());
                    }
                    _ => {
                        staffing.remove(&id.to_string());
                    }
                }
            }
            json!({"kind": r.kind, "value": r.value, "label": r.label, "save_tag": save_tag, "aim_mode": aim_mode,
                   "frame_dt": frame_dt, "updated": now,
                   "final": r.layout.iter().map(|b| json!({"id": b.id, "type": b.ty, "pos": [b.x, b.y, b.rot], "planned": b.planned})).collect::<Vec<_>>(),
                   "launch_exact": {"x_world": ln.x, "aim": ln.aim, "order": ln.order.clone().unwrap_or_default()},
                   "staffing": staffing})
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lineages() {
        assert_eq!(lineage_of("elite zoned: data/elite/town.json"), "elite");
        assert_eq!(lineage_of("zoned 0 (engine-rs; the save if it does not fit)"), "zoned");
        assert_eq!(lineage_of("the save, polished (local moves at temperature 5 down to 0.3; polish seed 0)"), "polish");
        assert_eq!(lineage_of("the save"), "current layout");
        assert_eq!(lineage_of("something new"), "other");
    }
}
