//! The town economy of tools/economy.py (web/engine/src/economy.ts): `build_model`, `evaluate`, `rates_per_hour`,
//! `shopping_list`, `derive_values`, house ability tiers. Same loops in the same order, so the floats agree.

use crate::bits::{bit, nwords, popcount, popcount_and, set_bit, Mask};
use crate::gamedata::{at, Aura, GameData, HarvKind, Roles};
use crate::geometry::Bld;
use crate::harvest::Ensemble;
use crate::py::{py_round, py_sum};
use crate::town::{truthy, Town, TownBuilding};
use crate::upgrades::classify;
use indexmap::IndexMap;
use std::collections::HashMap;
use std::rc::Rc;

pub const RES: [&str; 5] = ["kGold", "kWheat", "kWood", "kStone", "kGem"];
pub fn res_name(r: &str) -> &'static str {
    match r {
        "kGold" => "gold",
        "kWheat" => "wheat",
        "kWood" => "wood",
        "kStone" => "stone",
        "kGem" => "crystal",
        _ => "?",
    }
}
pub fn res_idx(r: Option<&str>) -> i32 {
    match r {
        Some("kGold") => 0,
        Some("kWheat") => 1,
        Some("kWood") => 2,
        Some("kStone") => 3,
        Some("kGem") => 4,
        _ => -1,
    }
}
pub const HOUSE_TIER_LVLS: [f64; 3] = [3.0, 6.0, 8.0];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HarvestModel {
    Sim,
    Reach,
}
impl HarvestModel {
    pub fn parse(s: &str) -> Option<HarvestModel> {
        match s {
            "sim" => Some(HarvestModel::Sim),
            "reach" => Some(HarvestModel::Reach),
            _ => None,
        }
    }
    pub fn as_str(self) -> &'static str {
        match self {
            HarvestModel::Sim => "sim",
            HarvestModel::Reach => "reach",
        }
    }
}

#[derive(Clone, Debug)]
pub struct EconOpts {
    pub harvests_per_hour: f64,
    pub lookahead_levels: f64,
    pub lookahead_discount: f64,
    pub planned_house_weight: f64,
    pub bp_per_harvest: f64,
    pub fortress_bounces: f64,
    pub surplus_floor: f64,
    pub harvest_model: HarvestModel,
    pub harvest_runs: usize,
    /// ... in scripted aim (the helper's +-0.3 degree, +-0.03 tile error).
    pub scripted_runs: usize,
    /// What the player is saving for (GOALS): its value is multiplied by goal_weight.
    pub goal: Goal,
    pub goal_weight: f64,
    /// Build first: every build site needs min(this, points left) build points per simulated harvest (0: off).
    pub site_min_bp: f64,
    /// ... gold equivalents per hour off per site, x the share of that it misses.
    pub site_penalty: f64,
    /// A scaffold that unlocks a character: ALL its points in one harvest, penalty x this.
    pub unlock_site_weight: f64,
    /// Resource-tile rule: a tile no harvester takes from must be hit in at least this share of the simulated
    /// harvests (economy.py dead_min_hit; here only the search's repair move uses it, the tile rule is not ported).
    pub dead_min_hit: f64,
    /// Resource-tile rule (tile_rule): a wheat field, forest or boulder no harvester in range drains must get at least
    /// this many harvest bounces (wheat: touches) on average, and one the town has a harvester for must be in a
    /// harvester's range ...
    pub dead_min_bounces: f64,
    /// ... gold equivalents per hour off per tile out of range + x the bounce share missed.
    pub dead_penalty: f64,
}

/// economy.GOALS keys: what the player is saving for.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Goal {
    Build,
    Mixed,
    Resources,
    Balanced,
    Stone,
    Gold,
}

impl Goal {
    pub fn parse(s: &str) -> Option<Goal> {
        match s {
            "build" => Some(Goal::Build),
            "mixed" => Some(Goal::Mixed),
            "resources" => Some(Goal::Resources),
            "balanced" => Some(Goal::Balanced),
            "stone" => Some(Goal::Stone),
            "gold" => Some(Goal::Gold),
            _ => None,
        }
    }
    pub fn as_str(self) -> &'static str {
        match self {
            Goal::Build => "build",
            Goal::Mixed => "mixed",
            Goal::Resources => "resources",
            Goal::Balanced => "balanced",
            Goal::Stone => "stone",
            Goal::Gold => "gold",
        }
    }
    /// economy.GOALS: the value keys a goal multiplies by goal_weight (mixed / balanced: none).
    pub fn keys(self) -> &'static [&'static str] {
        match self {
            Goal::Build => &["bp"],
            Goal::Mixed | Goal::Balanced => &[],
            Goal::Resources => &["kGold", "kStone"],
            Goal::Stone => &["kStone"],
            Goal::Gold => &["kGold"],
        }
    }
    /// economy.GOAL_SITE_MIN_BP: build first for every goal: build points each build site must get per harvest.
    pub fn site_min_bp(self) -> f64 {
        match self {
            Goal::Build => 8.0,
            _ => 1.0,
        }
    }
}

impl Default for EconOpts {
    fn default() -> Self {
        EconOpts {
            harvests_per_hour: 0.5,
            lookahead_levels: 0.0,
            lookahead_discount: 0.5,
            planned_house_weight: 0.5,
            bp_per_harvest: 8.0,
            fortress_bounces: 1.0,
            surplus_floor: 0.1,
            harvest_model: HarvestModel::Sim,
            harvest_runs: 12,
            scripted_runs: 8,
            goal: Goal::Balanced,
            goal_weight: 4.0,
            site_min_bp: 0.0,
            site_penalty: 500.0,
            unlock_site_weight: 5.0,
            dead_min_hit: 0.875,
            dead_min_bounces: 0.25,
            dead_penalty: 200.0,
        }
    }
}

/// economy.DEFAULT_OPTS overrides.
#[derive(Clone, Debug, Default)]
pub struct EconOptsPartial {
    pub harvests_per_hour: Option<f64>,
    pub lookahead_levels: Option<f64>,
    pub harvest_model: Option<HarvestModel>,
    pub harvest_runs: Option<usize>,
    pub goal: Option<Goal>,
    pub goal_weight: Option<f64>,
    pub site_min_bp: Option<f64>,
}

pub fn opts_with(o: &EconOptsPartial) -> EconOpts {
    let mut d = EconOpts::default();
    if let Some(v) = o.harvests_per_hour {
        d.harvests_per_hour = v;
    }
    if let Some(v) = o.lookahead_levels {
        d.lookahead_levels = v;
    }
    if let Some(v) = o.harvest_model {
        d.harvest_model = v;
    }
    if let Some(v) = o.harvest_runs {
        d.harvest_runs = v;
    }
    if let Some(v) = o.goal {
        d.goal = v;
    }
    if let Some(v) = o.goal_weight {
        d.goal_weight = v;
    }
    if let Some(v) = o.site_min_bp {
        d.site_min_bp = v;
    }
    d
}

/// Values in gold equivalents (key order as the TS object: xp, bp, stat, then resources, then overrides).
pub type Values = IndexMap<String, f64>;

pub fn default_values() -> Values {
    let mut v = Values::new();
    v.insert("xp".into(), 0.1);
    v.insert("bp".into(), 2.0);
    v.insert("stat".into(), 5.0);
    v
}

/// {char type: stored level} for unlocked characters.
pub fn char_levels(town: &Town) -> IndexMap<String, Option<f64>> {
    let mut out = IndexMap::new();
    for c in &town.chars {
        if truthy(&c.unlocked) {
            out.insert(c.ty.clone(), c.lvl);
        }
    }
    out
}

pub fn tier_of(lvl: Option<f64>) -> i64 {
    let mut n = 0;
    for t in HOUSE_TIER_LVLS {
        if let Some(l) = lvl {
            if l >= t {
                n += 1;
            }
        }
    }
    n
}

#[derive(Clone, Debug)]
pub struct HouseInfo {
    pub ch: String,
    pub lvl: Option<f64>,
    pub tier: i64,
    pub away: f64,
    pub unlocked: bool,
}

/// (weight, tier, info) of the house ability of type t.
pub fn house_ability(gd: &GameData, t: &str, levels: &IndexMap<String, Option<f64>>, opts: &EconOpts) -> (f64, i64, Option<HouseInfo>) {
    let ch = match gd.bdef(t).and_then(|d| d.houses_char.clone()).filter(|s| !s.is_empty()) {
        Some(c) => c,
        None => return (0.0, 0, None),
    };
    let lv = levels.get(&ch).copied().flatten();
    let has = levels.contains_key(&ch) && lv.is_some();
    let lv = if has { lv } else { None };
    let tier = tier_of(lv);
    let away = if tier != 0 { 0.0 } else { HOUSE_TIER_LVLS[0] - lv.unwrap_or(0.0) };
    let info = HouseInfo { ch, lvl: lv, tier, away, unlocked: lv.is_some() };
    if tier != 0 {
        return (1.0, tier, Some(info));
    }
    if lv.is_some() && away <= opts.lookahead_levels {
        return (opts.lookahead_discount.powf(away), 1, Some(info));
    }
    (0.0, 0, Some(info))
}

/// Plain-data parameters of one building (economy.building_model). Resources are indices into RES.
#[derive(Clone, Debug, Default)]
pub struct BModel {
    pub house: Option<HouseInfo>,
    /// [resource, base timer s, capacity]
    pub tile: Option<(i32, Option<f64>, Option<f64>)>,
    /// [resource, takes up to, every s, weight]
    pub harv: Option<(i32, f64, Option<f64>, f64)>,
    /// [resource, bonus, weight]
    pub boost: Option<(i32, f64, f64)>,
    /// [bonus, weight]
    pub xp_aura: Option<(f64, f64)>,
    pub aura_w: Option<f64>,
    pub launch_w: Option<f64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SrcKind {
    Ws,
    House,
    Regrow,
    AuraHouse,
    AuraStat,
    AuraAny,
    AuraScaffold,
}
impl SrcKind {
    pub fn code(self) -> i8 {
        match self {
            SrcKind::Ws => 0,
            SrcKind::House => 1,
            SrcKind::Regrow => 2,
            SrcKind::AuraHouse => 3,
            SrcKind::AuraStat => 4,
            SrcKind::AuraAny => 5,
            SrcKind::AuraScaffold => 6,
        }
    }
    pub fn as_str(self) -> &'static str {
        match self {
            SrcKind::Ws => "ws",
            SrcKind::House => "house",
            SrcKind::Regrow => "regrow",
            SrcKind::AuraHouse => "aura_house",
            SrcKind::AuraStat => "aura_stat",
            SrcKind::AuraAny => "aura_any",
            SrcKind::AuraScaffold => "aura_scaffold",
        }
    }
    pub fn aura(a: Aura) -> SrcKind {
        match a {
            Aura::House => SrcKind::AuraHouse,
            Aura::Stat => SrcKind::AuraStat,
            Aura::Any => SrcKind::AuraAny,
            Aura::Scaffold => SrcKind::AuraScaffold,
        }
    }
}

#[derive(Clone, Debug)]
pub struct Model {
    pub n: usize,
    pub b: Vec<BModel>,
    pub tiles: Vec<usize>,
    pub src: Vec<(usize, SrcKind)>,
    pub src_code: Vec<i8>,
    pub xp_rate: Vec<f64>,
    pub bp: Vec<f64>,
    /// economy.build_model site_req: build points each build site should get per harvest (0: not a site / rule off).
    pub site_req: Vec<f64>,
    /// economy.build_model site_w: unlock_site_weight for a character-unlock site, else 1.
    pub site_w: Vec<f64>,
    pub bp_mask: Mask,
    pub opts: EconOpts,
    pub xp_char_h: f64,
    pub fortress_bp: f64,
}

pub fn building_model(
    gd: &GameData,
    b: &Bld,
    levels: &IndexMap<String, Option<f64>>,
    opts: &EconOpts,
    ro: &Roles,
    workers: &HashMap<i64, serde_json::Value>,
) -> BModel {
    let d = gd.def(&b.ty);
    let mut out = BModel::default();
    if ro.has_resource {
        out.tile = Some((res_idx(ro.resource.as_deref()), at(&d.task_secs, b.lvl), at(&d.capacity, b.lvl)));
    }
    let (w_house, tier, info) = house_ability(gd, &b.ty, levels, opts);
    out.house = info;
    if let Some((res, kind)) = &ro.harvest {
        let (w, lvl) = if *kind == HarvKind::Workstation {
            let w = if b.planned || workers.get(&b.id).map(truthy).unwrap_or(false) { 1.0 } else { 0.0 };
            (w, b.lvl)
        } else {
            (w_house, (tier - 1).max(0))
        };
        out.harv = Some((res_idx(Some(res)), (lvl + 1) as f64, at(&d.task_secs, lvl), w));
    }
    let t1 = (tier - 1).max(0);
    if ro.has_regrow {
        out.boost = Some((res_idx(ro.regrow.as_deref()), at(&d.bonus_amt, t1).unwrap_or(0.0) / 100.0, w_house));
    }
    match ro.aura {
        Some(Aura::House) => out.xp_aura = Some((at(&d.bonus_amt, t1).unwrap_or(0.0) / 100.0, w_house)),
        Some(_) => out.aura_w = Some(w_house),
        None => {}
    }
    if ro.launch {
        out.launch_w = Some(w_house);
    }
    out
}

/// economy.unlocks_char: a scaffold whose building houses a character (houses_char, kHousing).
pub fn unlocks_char(gd: &GameData, b: &Bld) -> bool {
    let d = gd.def(&b.ty);
    b.state == "kScaffold" && d.houses_char.as_deref().map(|s| !s.is_empty()).unwrap_or(false) && d.cat.as_deref() == Some("kHousing")
}

pub fn needs_bp(state: &str) -> bool {
    state == "kScaffold" || state == "kUpgrading"
}

/// Build points this building still needs (scaffold or upgrade in progress), else 0.
pub fn bp_left(gd: &GameData, b: &Bld, sb: Option<&TownBuilding>) -> f64 {
    let d = gd.def(&b.ty);
    let need = if b.state == "kScaffold" {
        let a = sb.and_then(|s| s.scaffold_bounces_needed).filter(|v| *v != 0.0 && !v.is_nan());
        // BuildingInst.GetUpgradeTgt 0x1804B26C0: NumScaffoldBounces, or 5 when the asset leaves it 0
        a.or(d.scaffold_bounces.filter(|v| *v != 0.0 && !v.is_nan())).unwrap_or(5.0)
    } else if b.state == "kUpgrading" {
        at(&d.upgrade_pts, b.lvl).filter(|v| *v != 0.0 && !v.is_nan()).unwrap_or(0.0)
    } else {
        return 0.0;
    };
    let have = match sb {
        Some(s) if s.state == b.state => s.upgrade_pts.unwrap_or(0.0),
        _ => 0.0,
    };
    (need - have).max(0.0)
}

/// economy.build_model: everything evaluate() needs about layout L, index-aligned with L.
pub fn build_model(gd: &GameData, l: &[Bld], town: &Town, opts: &EconOptsPartial, src: Vec<(usize, SrcKind)>) -> Model {
    let o = opts_with(opts);
    let workers: HashMap<i64, serde_json::Value> = town.buildings.iter().map(|sb| (sb.id, sb.worker_char.clone())).collect();
    let by_id: HashMap<i64, &TownBuilding> = town.buildings.iter().map(|sb| (sb.id, sb)).collect();
    let unlocked = char_levels(town);
    let pt = town.stats.get("PlayTime").and_then(|v| v.as_f64()).filter(|v| *v != 0.0).unwrap_or(0.0);
    let hours = pt / 3600.0;
    let kills = town.stats.get("NumKills").and_then(|v| v.as_f64()).filter(|v| *v != 0.0).unwrap_or(0.0);
    let kills_h = if hours != 0.0 { kills / hours } else { 0.0 };
    let xp_char_h = kills_h / (unlocked.len().max(1) as f64);
    let bm: Vec<BModel> = l.iter().map(|b| building_model(gd, b, &unlocked, &o, gd.roles(&b.ty), &workers)).collect();
    let xp_rate = l
        .iter()
        .enumerate()
        .map(|(i, b)| match &bm[i].house {
            Some(info) if gd.def(&b.ty).cat.as_deref() == Some("kHousing") => {
                xp_char_h * if info.unlocked { 1.0 } else { o.planned_house_weight }
            }
            _ => 0.0,
        })
        .collect();
    let bp: Vec<f64> = l
        .iter()
        .map(|b| if needs_bp(&b.state) { bp_left(gd, b, by_id.get(&b.id).copied()).min(o.bp_per_harvest) } else { 0.0 })
        .collect();
    // Character unlocks come first: a scaffold of a house that brings a character needs every point in ONE harvest.
    let unlock: Vec<bool> = l.iter().map(|b| unlocks_char(gd, b)).collect();
    let site_req: Vec<f64> = l
        .iter()
        .enumerate()
        .map(|(i, b)| {
            if needs_bp(&b.state) && o.site_min_bp != 0.0 && !o.site_min_bp.is_nan() {
                let left = bp_left(gd, b, by_id.get(&b.id).copied());
                if unlock[i] {
                    left
                } else {
                    left.min(o.site_min_bp)
                }
            } else {
                0.0
            }
        })
        .collect();
    let site_w: Vec<f64> = unlock.iter().map(|&u| if u { o.unlock_site_weight } else { 1.0 }).collect();
    let mut bp_mask = vec![0u32; nwords(l.len())];
    for (i, v) in bp.iter().enumerate() {
        if *v != 0.0 {
            set_bit(&mut bp_mask, i);
        }
    }
    let tiles = bm.iter().enumerate().filter(|(_, m)| m.tile.is_some()).map(|(i, _)| i).collect();
    let src_code = src.iter().map(|(_, k)| k.code()).collect();
    Model {
        n: l.len(),
        b: bm,
        tiles,
        src,
        src_code,
        xp_rate,
        bp,
        site_req,
        site_w,
        bp_mask,
        fortress_bp: 4.0 * o.fortress_bounces,
        opts: o,
        xp_char_h,
    }
}

/// Units per hour a tile regrows with its base timer tts0 (s), a booster of `bonus` at weight w.
pub fn regrow_per_h(tts0: Option<f64>, bonus: f64, w: f64) -> f64 {
    let t = match tts0 {
        Some(t) if t != 0.0 && !t.is_nan() && t > 0.0 => t,
        _ => return 0.0,
    };
    let g0 = 3600.0 / t;
    if w <= 0.0 || bonus <= 0.0 {
        return g0;
    }
    let g1 = 3600.0 / py_round(t / (1.0 + bonus)).max(1.0);
    g0 + w * (g1 - g0)
}

#[derive(Clone, Debug)]
pub struct TileDetail {
    pub i: usize,
    pub res: i32,
    pub regrow_h: f64,
    pub draw_h: f64,
    pub freq_h: f64,
    pub yield_h: f64,
    pub cap: Option<f64>,
    /// Stock at a harvest start at most (F1): cap, or for a tile its harvesters do not drain, min(cap, (g - draw) / hph).
    pub stock_cap: f64,
    pub boost: f64,
    pub reached: bool,
    pub stock: f64,
    pub takers: Vec<usize>,
}

#[derive(Clone, Debug, Default)]
pub struct EconInfo {
    pub hourly: [f64; 5],
    pub burst: [f64; 5],
    pub xp_h: f64,
    pub gold_h: f64,
    pub stat: f64,
    pub bp_h: f64,
    pub harvest: Option<Rc<Ensemble>>,
    pub per_src: Option<IndexMap<usize, f64>>,
    pub per_tile: Option<Vec<TileDetail>>,
}

impl EconInfo {
    /// The info without per_src / per_tile, as report --json prints it.
    pub fn to_json(&self) -> serde_json::Value {
        let m = |a: &[f64; 5]| serde_json::Value::Object(RES.iter().enumerate().map(|(i, r)| (r.to_string(), serde_json::Value::from(a[i]))).collect());
        serde_json::json!({
            "hourly": m(&self.hourly), "burst": m(&self.burst), "xp_h": self.xp_h, "gold_h": self.gold_h,
            "stat": self.stat, "bp_h": self.bp_h,
            "harvest": self.harvest.as_ref().map(|h| h.to_json()),
        })
    }
}

/// [tile index, stock cap (capacity; for a tile not drained, what grows in one harvest interval at most), regrowth per
/// hour, takes per hour when drained or 0].
pub type StockParam = (usize, f64, f64, f64);

pub struct PreparedValues {
    pub res: [f64; 5],
    pub xp: f64,
    pub stat: f64,
    pub bp: f64,
}

pub fn prepare_values(v: &Values) -> PreparedValues {
    let mut res = [0.0; 5];
    for (i, r) in RES.iter().enumerate() {
        res[i] = v.get(*r).copied().unwrap_or(0.0);
    }
    PreparedValues {
        res,
        xp: v.get("xp").copied().unwrap_or(f64::NAN),
        stat: v.get("stat").copied().unwrap_or(f64::NAN),
        bp: v.get("bp").copied().unwrap_or(f64::NAN),
    }
}

pub type HarvestFn<'a> = dyn FnMut(&[StockParam]) -> Rc<Ensemble> + 'a;

/// economy.evaluate: rates and value of one stage (see web/engine/src/economy.ts).
#[allow(clippy::too_many_arguments)]
pub fn evaluate(
    m: &Model,
    ks: &[usize],
    hk: &[Mask],
    reached: &[u32],
    built: &[u32],
    v: Option<&PreparedValues>,
    want_info: bool,
    detail: bool,
    harvest: Option<&mut HarvestFn>,
) -> (Option<f64>, EconInfo) {
    let bm = &m.b;
    let src = &m.src;
    let code = &m.src_code;
    let hph = m.opts.harvests_per_hour;
    let sim = m.opts.harvest_model == HarvestModel::Sim;
    let mut stock_params: Vec<StockParam> = Vec::new();
    let mut hourly = [0.0f64; 5];
    let mut burst = [0.0f64; 5];
    let mut per_src: IndexMap<usize, f64> = IndexMap::new();
    let mut per_tile: Vec<TileDetail> = Vec::new();
    let mut drained: Vec<usize> = Vec::new();
    for &t in &m.tiles {
        if !bit(built, t) {
            continue;
        }
        let (res, tts0, cap) = bm[t].tile.unwrap();
        let mut bonus = 0.0;
        let mut w = 0.0;
        for &k in ks {
            if code[k] != 2 || !bit(&hk[k], t) {
                continue;
            }
            let (bres, bb, bw) = bm[src[k].0].boost.unwrap();
            if bres == res && bw > 0.0 && bb * bw > bonus * w {
                bonus = bb;
                w = bw;
            }
        }
        let g = regrow_per_h(tts0, bonus, w);
        let mut draw = 0.0;
        let mut freq = 0.0;
        let mut takers: Vec<(usize, f64, f64)> = Vec::new();
        for &k in ks {
            if code[k] > 1 || !bit(&hk[k], t) {
                continue;
            }
            let (hres, s, secs, hw) = bm[src[k].0].harv.unwrap();
            if let Some(secs) = secs.filter(|x| *x != 0.0 && !x.is_nan()) {
                if hres == res && hw > 0.0 {
                    let d = (hw * s * 3600.0) / secs;
                    let f = (hw * 3600.0) / secs;
                    draw += d;
                    freq += f;
                    if detail {
                        takers.push((k, d, f));
                    }
                }
            }
        }
        let y = if draw < g { draw } else { g };
        if res >= 0 {
            hourly[res as usize] += y;
        }
        // drained: a harvest take is what the harvesters would have taken (F2), not extra
        if draw >= g {
            drained.push(t);
        }
        let capv = cap.unwrap_or(f64::NAN);
        // F1: a tile its harvesters do not drain grows at g - draw from the previous harvest on, at most to cap
        let top = if draw < g && hph > 0.0 { js_min(capv, (g - draw) / hph) } else { capv };
        let rch = bit(reached, t);
        let stock = if sim {
            stock_params.push((t, top, g, if draw >= g { freq } else { 0.0 }));
            0.0
        } else if rch {
            let s = if draw < g { top } else { capv.min(g / (2.0 * freq)) };
            if draw < g && res >= 0 {
                burst[res as usize] += s;
            }
            s
        } else {
            0.0
        };
        if detail {
            for (k, share) in split(&takers, y) {
                *per_src.entry(k).or_insert(0.0) += share;
            }
            per_tile.push(TileDetail {
                i: t,
                res,
                regrow_h: g,
                draw_h: draw,
                freq_h: freq,
                yield_h: y,
                cap,
                stock_cap: top,
                boost: bonus * w,
                reached: rch,
                stock,
                takers: takers.iter().map(|x| x.0).collect(),
            });
        }
    }
    let mut xp_h = 0.0;
    let mut gold_h = 0.0;
    let mut stat = 0.0;
    let mut bp_h = 0.0;
    for &k in ks {
        let c = code[k];
        if c < 3 {
            continue;
        }
        let i = src[k].0;
        let h = &hk[k];
        if c == 3 {
            let (b, w) = bm[i].xp_aura.unwrap();
            if w > 0.0 {
                let mut s = 0.0;
                for (wd, &word) in h.iter().enumerate() {
                    let mut x = word;
                    while x != 0 {
                        let tz = x.trailing_zeros() as usize;
                        s += m.xp_rate[wd * 32 + tz];
                        x &= x - 1;
                    }
                }
                xp_h += w * b * s;
            }
        } else if c == 5 {
            gold_h += bm[i].aura_w.unwrap() * 60.0 * popcount(h) as f64;
        } else if c == 4 {
            stat += bm[i].aura_w.unwrap() * popcount(h) as f64;
        } else if !sim {
            bp_h += bm[i].aura_w.unwrap() * m.fortress_bp * popcount_and(h, &m.bp_mask) as f64 * hph;
        }
    }
    hourly[0] += gold_h;
    let mut hv: Option<Rc<Ensemble>> = None;
    if sim {
        if let Some(hf) = harvest {
            let r = hf(&stock_params);
            for (res, u) in &r.collected {
                let ri = res_idx(Some(res));
                if ri >= 0 {
                    burst[ri as usize] += u;
                }
            }
            if !r.took.is_empty() {
                for &t in &drained {
                    let tk = r.took.get(t).copied().unwrap_or(0.0);
                    let tr = bm[t].tile.unwrap().0;
                    if tk != 0.0 && !tk.is_nan() && tr >= 0 {
                        burst[tr as usize] -= tk;
                    }
                }
            }
            burst[0] += r.gold;
            bp_h += r.bp * hph;
            hv = Some(r);
        }
    } else {
        let bpm = &m.bp_mask;
        for wd in 0..bpm.len() {
            let mut x = reached[wd] & built[wd] & bpm[wd];
            while x != 0 {
                let tz = x.trailing_zeros() as usize;
                bp_h += m.bp[wd * 32 + tz] * hph;
                x &= x - 1;
            }
        }
    }
    let value = v.map(|v| {
        let mut val = 0.0;
        for r in 0..5 {
            val += v.res[r] * (hourly[r] + burst[r] * hph);
        }
        val += v.xp * xp_h + v.stat * stat + v.bp * bp_h;
        val
    });
    if !want_info && !detail {
        return (value, EconInfo { harvest: hv, ..Default::default() });
    }
    let mut info = EconInfo { hourly, burst, xp_h, gold_h, stat, bp_h, harvest: hv, per_src: None, per_tile: None };
    if detail {
        info.per_src = Some(per_src);
        info.per_tile = Some(per_tile);
    }
    (value, info)
}

/// Math.min: NaN if either is NaN.
fn js_min(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        f64::NAN
    } else {
        a.min(b)
    }
}

/// Share of a tile's yield y per harvester: proportional to take frequency, capped at each one's draw.
pub fn split(takers: &[(usize, f64, f64)], y0: f64) -> IndexMap<usize, f64> {
    let mut out: IndexMap<usize, f64> = IndexMap::new();
    let mut y = y0;
    let mut left: Vec<usize> = (0..takers.len()).collect();
    while !left.is_empty() && y > 1e-12 {
        let f = py_sum(&left.iter().map(|&q| takers[q].2).collect::<Vec<_>>());
        let over: Vec<usize> = left.iter().copied().filter(|&q| (y * takers[q].2) / f >= takers[q].1).collect();
        if over.is_empty() {
            for &q in &left {
                let (k, _, fk) = takers[q];
                *out.entry(k).or_insert(0.0) += (y * fk) / f;
            }
            return out;
        }
        for &q in &over {
            let (k, d, _) = takers[q];
            *out.entry(k).or_insert(0.0) += d;
            y -= d;
        }
        left.retain(|q| !over.contains(q));
    }
    out
}

/// {resource: hourly + burst x harvests per hour}.
pub fn rates_per_hour(info: &EconInfo, hph: f64) -> IndexMap<String, f64> {
    RES.iter().enumerate().map(|(i, r)| (r.to_string(), info.hourly[i] + info.burst[i] * hph)).collect()
}

/// Resources the next purchases need, and the list of those purchases.
pub fn shopping_list(gd: &GameData, town: &Town) -> (IndexMap<String, f64>, Vec<String>) {
    let mut need: IndexMap<String, f64> = RES.iter().map(|r| (r.to_string(), 0.0)).collect();
    let rows = classify(town, gd);
    for key in ["afford", "short"] {
        for r in &rows[key] {
            if let Some(c) = &r.cost {
                for (k, v) in c {
                    *need.entry(k.clone()).or_insert(0.0) += v;
                }
            }
        }
    }
    let built: std::collections::HashSet<&str> = town.buildings.iter().map(|b| b.ty.as_str()).collect();
    let mut items: Vec<String> = rows["afford"].iter().chain(rows["short"].iter()).map(|r| r.label.clone()).collect();
    for bp in &town.blueprints {
        let t = bp.ty.as_str();
        if truthy(&bp.has) && gd.buildings.contains_key(t) && !built.contains(t) {
            for (k, v) in &gd.def(t).build_cost {
                *need.entry(k.clone()).or_insert(0.0) += v;
            }
            items.push(format!("build {}", gd.def(t).name.clone().unwrap_or_default()));
        }
    }
    (need, items)
}

#[derive(Clone, Debug)]
pub struct ValueRow {
    pub res: String,
    pub need: f64,
    pub have: f64,
    pub short: f64,
    pub share: f64,
    pub income_h: f64,
    pub value: f64,
}

#[derive(Clone, Debug)]
pub struct ValuesWhy {
    pub rows: Vec<ValueRow>,
    pub items: Vec<String>,
    pub run_gold_h: f64,
    pub goal: Goal,
    pub goal_weight: f64,
}

/// economy.derive_values: gold-equivalent value per unit of each resource, and the table that explains it.
pub fn derive_values(gd: &GameData, town: &Town, rates: &IndexMap<String, f64>, opts: &EconOpts, overrides: &Values) -> (Values, ValuesWhy) {
    let (need, items) = shopping_list(gd, town);
    let have = &town.resources;
    let battles = town.stats.get("NumBattlesPlayed").and_then(|v| v.as_f64()).filter(|v| *v != 0.0).unwrap_or(0.0);
    let run_gold_h = if battles != 0.0 {
        (town.total_resources_ever.get("kGold").copied().unwrap_or(f64::NAN) / battles) * opts.harvests_per_hour
    } else {
        0.0
    };
    let mut rows = Vec::new();
    let mut raw: IndexMap<&str, Option<f64>> = IndexMap::new();
    for r in ["kGold", "kWheat", "kWood", "kStone"] {
        let inc = rates.get(r).copied().unwrap_or(0.0) + if r == "kGold" { run_gold_h } else { 0.0 };
        let nr = need.get(r).copied().unwrap_or(0.0);
        let short = (nr - have.get(r).copied().unwrap_or(0.0)).max(0.0);
        let share = if nr != 0.0 { (short / nr).max(opts.surplus_floor) } else { opts.surplus_floor };
        raw.insert(r, if inc > 0.0 { Some(share / inc) } else { None });
        rows.push(ValueRow { res: r.into(), need: nr, have: have.get(r).copied().unwrap_or(0.0), short, share, income_h: inc, value: 0.0 });
    }
    let g = raw["kGold"];
    let mut v = default_values();
    let known: Vec<f64> = raw.values().filter_map(|x| *x).filter(|x| *x != 0.0 && !x.is_nan()).collect();
    for (r, rv) in &raw {
        let val = match rv {
            Some(x) => *x,
            None => {
                if known.is_empty() {
                    1.0
                } else {
                    known.iter().copied().fold(f64::NEG_INFINITY, f64::max)
                }
            }
        };
        let gg = g.filter(|x| *x != 0.0 && !x.is_nan());
        v.insert(r.to_string(), if let Some(gv) = gg { val / gv } else { 1.0 });
    }
    v.insert("kGem".into(), 0.0);
    let gk = opts.goal.keys();
    for k in gk {
        if let Some(x) = v.get_mut(*k) {
            *x *= opts.goal_weight;
        }
    }
    for row in rows.iter_mut() {
        row.value = v[&row.res];
    }
    for (k, x) in overrides {
        v.insert(k.clone(), *x);
    }
    let goal_weight = if gk.is_empty() { 1.0 } else { opts.goal_weight };
    (v, ValuesWhy { rows, items, run_gold_h, goal: opts.goal, goal_weight })
}

/// economy.site_shortfall: build first (opts site_min_bp > 0): (shortfall, sites short) of one stage's simulated
/// harvest. shortfall = sum over the stage's build sites of the share of site_req they miss; sites short = how many miss.
pub fn site_shortfall(m: &Model, built: &[u32], bp_by: Option<&[f64]>) -> (f64, usize) {
    let hv = match bp_by {
        Some(h) => h,
        None => return (0.0, 0),
    };
    let mut short = 0.0;
    let mut n = 0;
    for (i, &req) in m.site_req.iter().enumerate() {
        if req != 0.0 && !req.is_nan() && bit(built, i) {
            let got = hv[i];
            if got < req {
                short += (m.site_w[i] * (req - got)) / req;
                n += 1;
            }
        }
    }
    (short, n)
}

/// layout.site_penalty: site_penalty x site_shortfall (0 unless site_min_bp > 0).
pub fn site_penalty(m: &Model, built: &[u32], bp_by: Option<&[f64]>) -> f64 {
    if m.opts.site_min_bp != 0.0 && !m.opts.site_min_bp.is_nan() {
        m.opts.site_penalty * site_shortfall(m, built, bp_by).0
    } else {
        0.0
    }
}

/// Resource indices (RES) a dead tile can have: wheat, wood, stone (economy.DEAD_RES).
fn dead_res(r: i32) -> bool {
    r == 1 || r == 2 || r == 3
}

/// One row of tile_rule: (tile index, range ok, needs a bounce, bounces or None, share).
pub type TileRuleRow = (usize, bool, bool, Option<f64>, f64);

/// economy.tile_rule: the resource-tile rule for every wheat field, forest and boulder built in this stage.
///   range:  when the stage has a harvester of the tile's resource (weight > 0), the tile must be in range of one;
///   bounce: unless the harvesters in its range drain it (draw >= regrowth), the simulated harvest must bounce on it
///           (wheat: touch it) at least dead_min_bounces times on average; without a simulated harvest, it must border
///           the harvest area (`reached`).
/// ks / hk: the active sources as evaluate(); bounces: the simulated harvest's mean bounces per layout index.
/// share = 1 if out of range + the share of dead_min_bounces it misses when it needs a bounce.
pub fn tile_rule(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], bounces: Option<&[f64]>, reached: &[u32]) -> Vec<TileRuleRow> {
    let thr = m.opts.dead_min_bounces;
    let bm = &m.b;
    let src = &m.src;
    let code = &m.src_code;
    let mut harv: Vec<usize> = Vec::new();
    let mut have: Vec<i32> = Vec::new();
    for &k in ks {
        if code[k] > 1 {
            continue;
        }
        let (hres, _, secs, hw) = bm[src[k].0].harv.unwrap();
        if hw > 0.0 && secs.is_some_and(|x| x != 0.0 && !x.is_nan()) {
            harv.push(k);
            if !have.contains(&hres) {
                have.push(hres);
            }
        }
    }
    let mut out: Vec<TileRuleRow> = Vec::new();
    for &t in &m.tiles {
        if !bit(built, t) {
            continue;
        }
        let (res, tts0, _) = bm[t].tile.unwrap();
        if !dead_res(res) {
            continue;
        }
        let mut bonus = 0.0;
        let mut w = 0.0;
        for &k in ks {
            if code[k] != 2 || !bit(&hk[k], t) {
                continue;
            }
            let (bres, bb, bw) = bm[src[k].0].boost.unwrap();
            if bres == res && bw > 0.0 && bb * bw > bonus * w {
                bonus = bb;
                w = bw;
            }
        }
        let g = regrow_per_h(tts0, bonus, w);
        let mut draw = 0.0;
        let mut inr = false;
        for &k in &harv {
            if !bit(&hk[k], t) {
                continue;
            }
            let (hres, s, secs, hw) = bm[src[k].0].harv.unwrap();
            if hres == res {
                inr = true;
                draw += (hw * s * 3600.0) / secs.unwrap();
            }
        }
        let range_ok = inr || !have.contains(&res);
        let need = draw < g;
        let mut share = if range_ok { 0.0 } else { 1.0 };
        let mut b: Option<f64> = None;
        if let Some(bs) = bounces {
            let bt = bs[t];
            b = Some(bt);
            if need && bt < thr {
                share += (thr - bt) / thr;
            }
        } else if need && !bit(reached, t) {
            share += 1.0;
        }
        out.push((t, range_ok, need, b, share));
    }
    out
}

/// economy.dead_tiles: the tiles that break tile_rule, (tile index, share).
pub fn dead_tiles(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], bounces: Option<&[f64]>, reached: &[u32]) -> Vec<(usize, f64)> {
    tile_rule(m, ks, hk, built, bounces, reached).into_iter().filter(|r| r.4 > 0.0).map(|r| (r.0, r.4)).collect()
}

/// economy.dead_penalty: dead_penalty x the summed shares of dead_tiles (0 when dead_penalty is 0).
pub fn dead_penalty(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], bounces: Option<&[f64]>, reached: &[u32]) -> f64 {
    let w = m.opts.dead_penalty;
    if w == 0.0 || w.is_nan() {
        return 0.0;
    }
    let mut s = 0.0;
    for (_, share) in dead_tiles(m, ks, hk, built, bounces, reached) {
        s += share;
    }
    w * s
}

#[cfg(test)]
mod goal_tests {
    use super::{opts_with, EconOptsPartial, Goal};

    #[test]
    fn goals_as_economy_py() {
        for g in ["build", "mixed", "resources", "balanced", "stone", "gold"] {
            assert_eq!(Goal::parse(g).unwrap().as_str(), g);
        }
        assert_eq!(Goal::Build.keys(), &["bp"]);
        assert_eq!(Goal::Resources.keys(), &["kGold", "kStone"]);
        assert!(Goal::Mixed.keys().is_empty());
        assert_eq!(Goal::Build.site_min_bp(), 8.0);
        assert_eq!(Goal::Gold.site_min_bp(), 1.0);
        let o = opts_with(&EconOptsPartial { goal: Some(Goal::Stone), site_min_bp: Some(8.0), ..Default::default() });
        assert_eq!((o.goal, o.goal_weight, o.site_min_bp, o.scripted_runs), (Goal::Stone, 4.0, 8.0, 8));
    }
}
