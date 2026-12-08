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

/// BuildingMgr.GetHarvestRefreshLen(): world seconds from one harvest until the next is allowed (read from the game's
/// code, verified live 3 Dec 06:22). WorldTimeMgr.AddWorldSeconds clears DidHarvestToday once WorldTime -
/// LastHarvestWorldTime >= this (checked every second in town); BuildingMgr.OnSaveLoaded credits the gap g = min(real
/// seconds since the save, 86400) of world time on load in 125 steps of max(1, g / 125) s, at most g (helper/harvest.py
/// idle_credit: 244 s earn 125 s), or whole from 7,500 s with a Worker's Guild (towntick::idle_harvest_pass), and runs
/// the same check; OnWorkersClicked tests only that bool and
/// PassDay has no call site, so there is no per-day cap. Offline time therefore never banks more than one harvest.
pub const HARVEST_REFRESH_SECS: f64 = 600.0;

/// The most harvests an hour of play allows: 3600 / HARVEST_REFRESH_SECS.
pub const MAX_HARVESTS_PER_HOUR: f64 = 3600.0 / HARVEST_REFRESH_SECS;

/// Harvests per hour for a player who starts a harvest every `cycle_s` seconds when allowed:
/// 3600 / max(HARVEST_REFRESH_SECS, cycle_s) (the game refuses a harvest sooner than the refresh length).
/// None for a cycle that is not a positive finite number.
pub fn harvests_per_hour_of_cycle(cycle_s: f64) -> Option<f64> {
    if cycle_s.is_finite() && cycle_s > 0.0 {
        Some(3600.0 / py_max(HARVEST_REFRESH_SECS, cycle_s))
    } else {
        None
    }
}

#[derive(Clone, Debug)]
pub struct EconOpts {
    /// Harvests per hour of play (the economy's clock: regrowth between harvests, gold per run, the rules' per-harvest
    /// terms). Not once a day: at most MAX_HARVESTS_PER_HOUR (HARVEST_REFRESH_SECS). The caller measures it from the
    /// player's saves (layout.harvest_cadence) or, for the scripted helper loop, gives the cycle time instead
    /// (score::CtxOpts::harvest_cycle_s, harvests_per_hour_of_cycle). Default 0.5 (economy.py's).
    pub harvests_per_hour: f64,
    pub lookahead_levels: f64,
    pub lookahead_discount: f64,
    pub planned_house_weight: f64,
    pub bp_per_harvest: f64,
    pub fortress_bounces: f64,
    pub surplus_floor: f64,
    pub harvest_model: HarvestModel,
    pub harvest_runs: usize,
    /// ... in scripted aim (save-written launches: x exact, +-0.05 degree; harvest::SCRIPTED_AIM_DEG).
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
    /// Resource-tile rule: a tile that needs a bounce must be hit in at least this share of the simulated harvests
    /// (economy.py dead_min_hit); a tile out of every harvester's range passes when bounced that reliably (bounce path).
    pub dead_min_hit: f64,
    /// Resource-tile rule (tile_rule): a wheat field, forest or boulder no harvester in range drains must get at least
    /// this many harvest bounces (wheat: touches) on average, and one the town has a harvester for must be in a
    /// harvester's range ...
    pub dead_min_bounces: f64,
    /// ... gold equivalents per hour off per tile out of range + x the bounce share missed.
    pub dead_penalty: f64,
    /// A scaffold harvester (Farm, Lumberyard) covers its range for tile_rule once the harvest finishes it within this
    /// many harvests (site_finish x this >= 1).
    pub site_range_harvests: f64,
    /// Rules of 3 Dec (economy.py: all 0; layout.py's command line turns them on, layout.RULE_DEFAULTS).
    /// FORTRESS HUB: per build site out of the active Iron Fortress's range ...
    pub fort_site_penalty: f64,
    /// ... and x the value of the points the Fortress could still hand each site in its range ...
    pub fort_hub_weight: f64,
    /// ... beyond this harvest's, capped at this many a harvest.
    pub fort_site_potential: f64,
    /// WALLS THAT EARN: per simulated bounce (per harvest, x harvests per hour) on an inert building.
    pub inert_bounce_penalty: f64,
    /// Opt-in (site_jobless): per scaffold harvester finished within site_range_harvests with nothing to harvest.
    pub site_job_penalty: f64,
    /// COMPACT (layout.py rule_terms): per free owned cell no all-free 2 x 2 block covers.
    pub frag_penalty: f64,
    /// Market for the value floor: "save" (the save's own, built), "none", or a shown level 1-3.
    pub market: String,
    /// Share of the next unit's sell price the floor uses.
    pub market_sell_share: f64,
    /// The price the floor uses: "cycle" (the default, 5 Dec: what a unit brings stockpiled and sold in one big order
    /// whenever the price is back: market_cycle; Buy next and the search), "next" (what the next unit sells for, the
    /// save's MarketResources) or "sustained" (what selling the town's daily income pays a unit, day after day:
    /// market_sustained; Buy next's from 4 Dec to 5 Dec).
    pub market_basis: String,
    /// Harvests a game day for the "sustained" Market price (None: the save's lifetime NumHarvests / CurDay). The caller
    /// measures recent play from the player's saves (recent_harvests_per_day), 4 Dec director.
    pub harvests_per_day: Option<f64>,
    /// What the resource values weigh (derive_values): "next" (the shopping list) or "plan" (the full plan: every
    /// owned building maxed, every blueprint not owned built and raised; plan_values).
    pub value_basis: String,
    /// Plan values: the smooth max's power, a whole number.
    pub plan_p: f64,
    /// TRAPS (layout.TRAP_BOUNCES; 0: off): a simulated harvest in which a worker passes this many bounces (walls
    /// included) has a worker wedged for the rest of the harvest (the game has no anti-stuck rule). When such runs
    /// lift the mean value of the score's runs, the score's harvest is the mean of the other runs (harvest::TrapRule;
    /// the final pick's check_pick does the same on the check's runs).
    pub trap_bounces: f64,
    /// COVER SLOTS (layout.cover_slots; 0: off): per building cell flush with an unbought chunk's cover (column 8i,
    /// the chunk to the left not bought and not the start chunk), this share of an hour of the stage's simulated
    /// harvests off (cover_slots, cover_slot_penalty).
    pub cover_slot_share: f64,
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
            dead_penalty: 0.0,
            site_range_harvests: 2.0,
            fort_site_penalty: 0.0,
            fort_hub_weight: 0.0,
            fort_site_potential: 30.0,
            inert_bounce_penalty: 0.0,
            site_job_penalty: 0.0,
            frag_penalty: 0.0,
            market: "save".into(),
            market_sell_share: 1.0,
            market_basis: "cycle".into(),
            harvests_per_day: None,
            value_basis: "next".into(),
            plan_p: 4.0,
            trap_bounces: 0.0,
            cover_slot_share: 0.0,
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
    /// The tile rule's settings, the rules of 3 Dec and the Market (economy.DEFAULT_OPTS keys of the same names).
    pub rules: RuleOpts,
}

/// economy.DEFAULT_OPTS overrides for the resource-tile rule, the rules of 3 Dec and the Market floor.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct RuleOpts {
    pub dead_penalty: Option<f64>,
    pub dead_min_bounces: Option<f64>,
    pub dead_min_hit: Option<f64>,
    pub site_range_harvests: Option<f64>,
    pub fort_site_penalty: Option<f64>,
    pub fort_hub_weight: Option<f64>,
    pub fort_site_potential: Option<f64>,
    pub inert_bounce_penalty: Option<f64>,
    pub site_job_penalty: Option<f64>,
    pub frag_penalty: Option<f64>,
    pub market: Option<String>,
    pub market_sell_share: Option<f64>,
    pub market_basis: Option<String>,
    pub value_basis: Option<String>,
    pub plan_p: Option<f64>,
    pub trap_bounces: Option<f64>,
    pub cover_slot_share: Option<f64>,
    /// EconOpts::harvests_per_day (not a command-line rule key: Buy next's option).
    pub harvests_per_day: Option<f64>,
}

impl RuleOpts {
    /// The keys economy.DEFAULT_OPTS / layout.py's CONF opts give them (numbers; market a string or a level).
    pub fn from_json(o: &serde_json::Value) -> RuleOpts {
        let f = |k: &str| o.get(k).and_then(|x| x.as_f64());
        RuleOpts {
            dead_penalty: f("dead_penalty"),
            dead_min_bounces: f("dead_min_bounces"),
            dead_min_hit: f("dead_min_hit"),
            site_range_harvests: f("site_range_harvests"),
            fort_site_penalty: f("fort_site_penalty"),
            fort_hub_weight: f("fort_hub_weight"),
            fort_site_potential: f("fort_site_potential"),
            inert_bounce_penalty: f("inert_bounce_penalty"),
            site_job_penalty: f("site_job_penalty"),
            frag_penalty: f("frag_penalty"),
            market: o.get("market").and_then(|x| match x {
                serde_json::Value::String(s) => Some(s.clone()),
                serde_json::Value::Number(n) => Some(n.to_string()),
                serde_json::Value::Null => Some("none".into()),
                _ => None,
            }),
            market_sell_share: f("market_sell_share"),
            market_basis: o.get("market_basis").and_then(|x| x.as_str()).map(|x| x.to_string()),
            value_basis: o.get("value_basis").and_then(|x| x.as_str()).map(|x| x.to_string()),
            plan_p: f("plan_p"),
            trap_bounces: f("trap_bounces"),
            cover_slot_share: f("cover_slot_share"),
            harvests_per_day: None,
        }
    }

    /// Set one option by its economy key (the command line's --KEY V, dashes for underscores); false if unknown.
    pub fn set(&mut self, key: &str, v: &str) -> bool {
        let x = || v.trim().parse::<f64>().ok();
        match key {
            "dead_penalty" => self.dead_penalty = x(),
            "dead_min_bounces" => self.dead_min_bounces = x(),
            "dead_min_hit" => self.dead_min_hit = x(),
            "site_range_harvests" => self.site_range_harvests = x(),
            "fort_site_penalty" => self.fort_site_penalty = x(),
            "fort_hub_weight" => self.fort_hub_weight = x(),
            "fort_site_potential" => self.fort_site_potential = x(),
            "inert_bounce_penalty" => self.inert_bounce_penalty = x(),
            "site_job_penalty" => self.site_job_penalty = x(),
            "frag_penalty" => self.frag_penalty = x(),
            "market" => self.market = Some(v.to_string()),
            "market_sell_share" => self.market_sell_share = x(),
            "market_basis" => self.market_basis = Some(v.to_string()),
            "value_basis" => self.value_basis = Some(v.to_string()),
            "plan_p" => self.plan_p = x(),
            "trap_bounces" => self.trap_bounces = x(),
            "cover_slot_share" => self.cover_slot_share = x(),
            _ => return false,
        }
        true
    }

    pub const KEYS: [&'static str; 17] = [
        "dead_penalty", "dead_min_bounces", "dead_min_hit", "site_range_harvests", "fort_site_penalty", "fort_hub_weight",
        "fort_site_potential", "inert_bounce_penalty", "site_job_penalty", "frag_penalty", "market", "market_sell_share",
        "market_basis", "value_basis", "plan_p",
        "trap_bounces", "cover_slot_share",
    ];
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
    let r = &o.rules;
    for (dst, src) in [
        (&mut d.dead_penalty, r.dead_penalty),
        (&mut d.dead_min_bounces, r.dead_min_bounces),
        (&mut d.dead_min_hit, r.dead_min_hit),
        (&mut d.site_range_harvests, r.site_range_harvests),
        (&mut d.fort_site_penalty, r.fort_site_penalty),
        (&mut d.fort_hub_weight, r.fort_hub_weight),
        (&mut d.fort_site_potential, r.fort_site_potential),
        (&mut d.inert_bounce_penalty, r.inert_bounce_penalty),
        (&mut d.site_job_penalty, r.site_job_penalty),
        (&mut d.frag_penalty, r.frag_penalty),
        (&mut d.market_sell_share, r.market_sell_share),
        (&mut d.plan_p, r.plan_p),
        (&mut d.trap_bounces, r.trap_bounces),
        (&mut d.cover_slot_share, r.cover_slot_share),
    ] {
        if let Some(v) = src {
            *dst = v;
        }
    }
    if let Some(m) = &r.market {
        d.market = m.clone();
    }
    if let Some(m) = &r.value_basis {
        d.value_basis = m.clone();
    }
    if let Some(m) = &r.market_basis {
        d.market_basis = m.clone();
    }
    if let Some(h) = r.harvests_per_day.filter(|h| h.is_finite() && *h > 0.0) {
        d.harvests_per_day = Some(h);
    }
    d
}

/// Python truthiness of an option value (0 and NaN-free zero are false).
pub fn on(x: f64) -> bool {
    x != 0.0 && !x.is_nan()
}

impl EconOpts {
    /// layout.RULE_KEYS: any of the rules of 3 Dec on (rule_terms is 0 otherwise).
    pub fn rules_on(&self) -> bool {
        on(self.fort_site_penalty) || on(self.fort_hub_weight) || on(self.inert_bounce_penalty) || on(self.frag_penalty)
    }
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
    /// A workstation scaffold with no worker: the harvester it is once built and staffed (weight 1; site_future).
    pub harv_built: Option<(i32, f64, Option<f64>, f64)>,
    /// An active Iron Fortress (scaffold aura, built): bonus build points per bounce it hands each site in range.
    pub fort_bonus: Option<f64>,
    /// Its bounce does nothing (not a resource tile, build site, staffed Gold Mine, active Haunted House / Monastery /
    /// Brick House or launch-lane house): WALLS THAT EARN.
    pub inert: bool,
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
    /// economy.build_model bp_left: build points each build site still needs (0: not a site).
    pub bp_left: Vec<f64>,
    /// Some building has harv_built (site_future and the tile rule's scaffold harvesters have work to do).
    pub any_harv_built: bool,
}

pub fn building_model(
    gd: &GameData,
    b: &Bld,
    levels: &IndexMap<String, Option<f64>>,
    opts: &EconOpts,
    ro: &Roles,
    workers: &HashMap<i64, serde_json::Value>,
    staff: &std::collections::BTreeMap<i64, String>,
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
            if w == 0.0 && b.state == "kScaffold" {
                // a scaffold harvests nothing until built; then the player staffs it, as a planned one (site_future)
                out.harv_built = Some((res_idx(Some(res)), (b.lvl + 1) as f64, at(&d.task_secs, b.lvl), 1.0));
            }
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
    if ro.aura == Some(Aura::Scaffold) && w_house >= 1.0 && b.state != "kScaffold" {
        out.fort_bonus = at(&d.bonus_amt, t1); // as harvest_sim's 'fort' effect
    }
    let staffed = b.planned
        || workers.get(&b.id).map(truthy).unwrap_or(false)
        || staff.get(&b.id).map(|c| !c.is_empty()).unwrap_or(false);
    let effect = out.tile.is_some()
        || needs_bp(&b.state)
        || (b.ty == "kGoldMine" && staffed)
        || (matches!(b.ty.as_str(), "kHauntedHouse" | "kMonastery" | "kBrickHouse") && w_house >= 1.0)
        || (ro.launch && w_house > 0.0);
    out.inert = !effect;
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
pub fn build_model(
    gd: &GameData,
    l: &[Bld],
    town: &Town,
    opts: &EconOptsPartial,
    staff: &std::collections::BTreeMap<i64, String>,
    src: Vec<(usize, SrcKind)>,
) -> Model {
    let o = opts_with(opts);
    let workers: HashMap<i64, serde_json::Value> = town.buildings.iter().map(|sb| (sb.id, sb.worker_char.clone())).collect();
    let by_id: HashMap<i64, &TownBuilding> = town.buildings.iter().map(|sb| (sb.id, sb)).collect();
    let unlocked = char_levels(town);
    let pt = town.stats.get("PlayTime").and_then(|v| v.as_f64()).filter(|v| *v != 0.0).unwrap_or(0.0);
    let hours = pt / 3600.0;
    let kills = town.stats.get("NumKills").and_then(|v| v.as_f64()).filter(|v| *v != 0.0).unwrap_or(0.0);
    let kills_h = if hours != 0.0 { kills / hours } else { 0.0 };
    let xp_char_h = kills_h / (unlocked.len().max(1) as f64);
    let bm: Vec<BModel> = l.iter().map(|b| building_model(gd, b, &unlocked, &o, gd.roles(&b.ty), &workers, staff)).collect();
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
    let bp_left_v: Vec<f64> =
        l.iter().map(|b| if needs_bp(&b.state) { bp_left(gd, b, by_id.get(&b.id).copied()) } else { 0.0 }).collect();
    let any_harv_built = bm.iter().any(|m| m.harv_built.is_some());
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
        bp_left: bp_left_v,
        any_harv_built,
    }
}

/// economy.site_finish: share (0..1) of the build points site i still needs that one harvest gives it (the simulated
/// harvest's bp_by, or without one bp_per_harvest when the harvest area reaches it); 1 when it needs none.
pub fn site_finish(m: &Model, i: usize, hv: Option<&Ensemble>, reached: &[u32]) -> f64 {
    let left = m.bp_left[i];
    if left <= 0.0 {
        return 1.0;
    }
    let got = match hv {
        Some(h) => h.bp_by[i],
        None => {
            if bit(reached, i) {
                m.bp[i]
            } else {
                0.0
            }
        }
    };
    py_min(1.0, got / left)
}

/// Python's min(a, b): b when b < a, else a.
#[inline]
fn py_min(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

/// Python's max(a, b): b when b > a, else a.
#[inline]
fn py_max(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// economy.site_harvesters: (source, finish) for the stage's scaffold harvesters (harv_built), in active order.
pub fn site_harvesters(m: &Model, ks: &[usize], hv: Option<&Ensemble>, reached: &[u32]) -> Vec<(usize, f64)> {
    let mut out = Vec::new();
    if !m.any_harv_built {
        return out;
    }
    for &k in ks {
        let i = m.src[k].0;
        if m.src_code[k] == 0 && m.b[i].harv_built.is_some() {
            out.push((k, site_finish(m, i, hv, reached)));
        }
    }
    out
}

/// economy.site_future: resources per hour (RES order) the stage's scaffold harvesters add once built, weighted by
/// site_finish. tile_gd[t] = (regrowth per hour, draw per hour now) of the tiles built (evaluate's loop; NaN: none).
/// per: filled with (layout index, units per hour it adds once built, unweighted) per scaffold harvester.
#[allow(clippy::too_many_arguments)]
pub fn site_future(
    m: &Model,
    ks: &[usize],
    hk: &[Mask],
    built: &[u32],
    tile_gd: &[(f64, f64)],
    hv: Option<&Ensemble>,
    reached: &[u32],
    mut per: Option<&mut Vec<(usize, f64)>>,
) -> [f64; 5] {
    let mut out = [0.0f64; 5];
    let sh = site_harvesters(m, ks, hv, reached);
    if sh.is_empty() {
        return out;
    }
    let mut extra: HashMap<usize, f64> = HashMap::new();
    for (k, fw) in sh {
        let i = m.src[k].0;
        let slot = per.as_mut().map(|p| {
            p.push((i, 0.0));
            p.len() - 1
        });
        if fw <= 0.0 && slot.is_none() {
            continue;
        }
        let (hres, s, secs, hw) = m.b[i].harv_built.unwrap();
        let secs = match secs {
            Some(x) if x != 0.0 && !x.is_nan() => x,
            _ => continue,
        };
        let d = hw * s * 3600.0 / secs;
        let h = &hk[k];
        for (wd, &word) in h.iter().enumerate() {
            let mut x = word & built.get(wd).copied().unwrap_or(0);
            while x != 0 {
                let t = wd * 32 + x.trailing_zeros() as usize;
                x &= x - 1;
                let gd = match tile_gd.get(t) {
                    Some(g) if !g.0.is_nan() => *g,
                    _ => continue,
                };
                if m.b[t].tile.map(|tt| tt.0) != Some(hres) {
                    continue;
                }
                let (g, draw0) = gd;
                let draw = draw0 + extra.get(&t).copied().unwrap_or(0.0);
                let add = py_min(g, draw + d) - py_min(g, draw);
                if fw > 0.0 && hres >= 0 {
                    out[hres as usize] += fw * add;
                }
                if let (Some(p), Some(q)) = (per.as_mut(), slot) {
                    p[q].1 += add;
                }
                if fw > 0.0 {
                    *extra.entry(t).or_insert(0.0) += d;
                }
            }
        }
    }
    out
}

/// economy.fortress_hub: (potential, sites out) for the active Iron Fortress of this stage (FORTRESS HUB): potential
/// = build points per harvest the Fortress could still hand the sites in its range beyond this harvest's (per site
/// min(its bounces x bonus, the points the site still needs) - the site's own points this harvest; until 3 Dec
/// the flat fort_site_potential, which no longer counts); out = the build sites built in
/// the stage out of its range. (0, []) without a simulated harvest or an active Fortress.
pub fn fortress_hub(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], hv: Option<&Ensemble>) -> (f64, Vec<usize>) {
    let hv = match hv {
        Some(h) => h,
        None => return (0.0, Vec::new()),
    };
    for &k in ks {
        let i = m.src[k].0;
        let bonus = match m.b[i].fort_bonus {
            Some(b) if m.src[k].1 == SrcKind::AuraScaffold && on(b) => b,
            _ => continue,
        };
        let give = hv.bounces[i] * bonus;
        let mut pot = 0.0;
        let mut out = Vec::new();
        for (j, &left) in m.bp_left.iter().enumerate() {
            if left <= 0.0 || j == i || !bit(built, j) {
                continue;
            }
            if bit(&hk[k], j) {
                // 3 Dec: a site takes no more than it still needs (left), not the flat fort_site_potential
                pot += py_max(0.0, py_min(give, left) - hv.bp_by[j]);
            } else {
                out.push(j);
            }
        }
        return (pot, out);
    }
    (0.0, Vec::new())
}

/// economy.earning_fortress: the layout index of the active Iron Fortress of this stage when a build site is in its
/// range, else None.
pub fn earning_fortress(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32]) -> Option<usize> {
    for &k in ks {
        let i = m.src[k].0;
        if m.src[k].1 == SrcKind::AuraScaffold && m.b[i].fort_bonus.map(on).unwrap_or(false) {
            let any = m.bp_left.iter().enumerate().any(|(j, &left)| left > 0.0 && j != i && bit(built, j) && bit(&hk[k], j));
            return if any { Some(i) } else { None };
        }
    }
    None
}

/// economy.fortress_idle: the active Iron Fortress's bounces per harvest that give no build point (3 Dec
/// "it burns up until the site is being built with the number of hits required and then it stops"): a bounce
/// gives +bonus to every site in its range that still needs points, so the Fortress earns for as many bounces as the
/// in-range site needing the most points takes (max over them of left / bonus) and the rest are idle; with no site in
/// range every bounce is idle. An estimate from the harvest's means (direct bounces on a site, which bring its end
/// sooner, are not taken off: it errs towards fewer idle bounces); the plan's fortress report counts them per run in
/// time order. (layout index of the Fortress, idle bounces) or None without an active Fortress or a simulated harvest.
pub fn fortress_idle(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], hv: Option<&Ensemble>) -> Option<(usize, f64)> {
    let hv = hv?;
    for &k in ks {
        let i = m.src[k].0;
        let bonus = match m.b[i].fort_bonus {
            Some(b) if m.src[k].1 == SrcKind::AuraScaffold && on(b) => b,
            _ => continue,
        };
        let mut useful: f64 = 0.0;
        for (j, &left) in m.bp_left.iter().enumerate() {
            if left > 0.0 && j != i && bit(built, j) && bit(&hk[k], j) {
                useful = useful.max(left / bonus);
            }
        }
        return Some((i, py_max(0.0, hv.bounces[i] - useful)));
    }
    None
}

/// economy.inert_bounces: the simulated harvest's mean bounces per harvest on the inert buildings built in this
/// stage (WALLS THAT EARN), and the active Iron Fortress's idle ones (fortress_idle: no site in range, or every site
/// in range finished); 0 without a harvest. ks / hk: the stage's active sources and their target masks.
pub fn inert_bounces(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], hv: Option<&Ensemble>) -> f64 {
    let hv = match hv {
        Some(h) => h,
        None => return 0.0,
    };
    let mut s = 0.0;
    for (i, b) in m.b.iter().enumerate() {
        if b.inert && bit(built, i) {
            // --wedge (Ensemble.slow): an inert bounce costs worker time, which a bounce at speed v takes v0 / v of
            // (v0 the launch speed); hits inside a wedge (up to 10 a frame, wedge.rs) cost none
            s += match hv.slow.get(i) {
                Some(w) => *w,
                None => hv.bounces[i],
            };
        }
    }
    if let Some((i, idle)) = fortress_idle(m, ks, hk, built, Some(hv)) {
        if bit(built, i) && hv.bounces[i] > 0.0 {
            // the idle share of its bounces, at their wedge-weighted cost when the runs counted it
            s += idle * hv.slow.get(i).map(|w| w / hv.bounces[i]).unwrap_or(1.0);
        }
    }
    s
}

/// economy.site_jobless: the scaffold harvesters the harvest finishes within site_range_harvests that have nothing to
/// harvest once built (site_future adds 0 for them): layout indices.
pub fn site_jobless(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], info: &EconInfo, reached: &[u32]) -> Vec<usize> {
    let nh = m.opts.site_range_harvests;
    let hv = info.harvest.as_deref();
    let mut per = Vec::new();
    site_future(m, ks, hk, built, &info.tile_gd, hv, reached, Some(&mut per));
    let fin: HashMap<usize, f64> = site_harvesters(m, ks, hv, reached).into_iter().map(|(k, fw)| (m.src[k].0, fw)).collect();
    // per is a dict in Python: a layout index once, at its first position, with its last value
    let mut seen: Vec<(usize, f64)> = Vec::new();
    for (i, add) in per {
        match seen.iter_mut().find(|e| e.0 == i) {
            Some(e) => e.1 = add,
            None => seen.push((i, add)),
        }
    }
    seen.into_iter().filter(|&(i, add)| add <= 1e-12 && on(nh) && fin[&i] * nh >= 1.0 - 1e-9).map(|(i, _)| i).collect()
}

/// economy.site_job_penalty: site_job_penalty x len(site_jobless) (0 when the option is 0, the default).
pub fn site_job_penalty(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], info: &EconInfo, reached: &[u32]) -> f64 {
    let w = m.opts.site_job_penalty;
    if !on(w) {
        return 0.0;
    }
    w * site_jobless(m, ks, hk, built, info, reached).len() as f64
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
    /// economy.site_future: what scaffold harvesters add once built, weighted (in the value, not in hourly).
    pub site_h: [f64; 5],
    /// (regrowth per hour, draw per hour now) per layout index of the tiles built (NaN: not a tile built); empty when
    /// the model has no scaffold harvester (site_future and site_jobless then have nothing to do).
    pub tile_gd: Vec<(f64, f64)>,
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
            "harvest": self.harvest.as_ref().map(|h| h.to_json()), "site_h": m(&self.site_h),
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
    let mut tile_gd: Vec<(f64, f64)> = if m.any_harv_built { vec![(f64::NAN, f64::NAN); m.n] } else { Vec::new() };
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
        if !tile_gd.is_empty() {
            tile_gd[t] = (g, draw);
        }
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
    let site_h = if tile_gd.is_empty() { [0.0; 5] } else { site_future(m, ks, hk, built, &tile_gd, hv.as_deref(), reached, None) };
    let value = v.map(|v| {
        let mut val = 0.0;
        for r in 0..5 {
            val += v.res[r] * (hourly[r] + burst[r] * hph);
        }
        val += v.xp * xp_h + v.stat * stat + v.bp * bp_h;
        for r in 0..5 {
            val += v.res[r] * site_h[r];
        }
        val
    });
    if !want_info && !detail {
        return (value, EconInfo { harvest: hv, site_h, tile_gd, ..Default::default() });
    }
    let mut info = EconInfo { hourly, burst, xp_h, gold_h, stat, bp_h, harvest: hv, site_h, tile_gd, per_src: None, per_tile: None };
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
    /// Shown level of the Market the floor uses (None: no floor).
    pub market_lvl: Option<i64>,
    /// {resource: gold the next unit sells for} (market_sell), RES order of MARKET_SELLABLE.
    pub market_sell: IndexMap<String, f64>,
    /// The resources the floor raised.
    pub raised: Vec<String>,
    /// The resource whose Market buy price raised V[gold] (market_bounds), if any.
    pub gold_by: Option<String>,
    /// market_basis "sustained": {resource: (units a day the town makes, the day's orders that pay the most for them)}
    /// behind market_sell (empty otherwise).
    pub market_daily: IndexMap<String, (f64, Vec<i64>)>,
    /// market_basis "cycle": {resource: the best stockpile-and-sell policy behind market_sell} (empty otherwise).
    pub market_cycles: IndexMap<String, MarketCycle>,
    /// value_basis "plan": the full plan the values were weighed on (None otherwise, or when nothing is left to plan).
    pub plan: Option<PlanInfo>,
}

pub const PLAN_RES: [&str; 4] = ["kGold", "kWheat", "kWood", "kStone"];
/// economy.PLAN_OWNED_CAP / PLAN_BLUEPRINT_LEVELS: levels counted for an owned building (to its max) and for a
/// blueprint not owned yet (built, then raised this many levels at most).
pub const PLAN_OWNED_CAP: i64 = 30;
pub const PLAN_BLUEPRINT_LEVELS: i64 = 10;

/// The full plan derive_values weighed (economy.py derive_values' info["plan"]).
#[derive(Clone, Debug)]
pub struct PlanInfo {
    pub demand: IndexMap<String, f64>,
    pub stock: IndexMap<String, f64>,
    pub income_h: IndexMap<String, f64>,
    pub hours: IndexMap<String, f64>,
    pub plan_h: f64,
    pub weights: IndexMap<String, f64>,
    pub p: i64,
    pub used: bool,
    /// Gold a unit costs at the save's Market (GetBuyCost: wheat / wood / stone 18 / 45 / 180 at level 3); empty
    /// without one. The plan's hours count gold buying these (plan_hours_buy).
    pub buy: IndexMap<String, f64>,
    /// The resources gold buys at the end of the plan (plan_hours_buy: they and gold finish together); empty when every
    /// resource's own income covers it first.
    pub pooled: Vec<String>,
}

/// economy.plan_demand: {resource: amount} the full plan needs: every owned building raised to its max level, and
/// every blueprint the save does not own yet (in the game) built and raised PLAN_BLUEPRINT_LEVELS levels (or to its
/// max).
pub fn plan_demand(gd: &GameData, town: &Town) -> IndexMap<String, f64> {
    use crate::upgrades::{can_upgrade, next_cost};
    let mut d: IndexMap<String, f64> = PLAN_RES.iter().map(|r| (r.to_string(), 0.0)).collect();
    let ups = |d: &mut IndexMap<String, f64>, t: &str, mut lvl: i64, cap: i64| {
        let def = gd.buildings.get(t);
        while lvl < cap && can_upgrade(def, lvl) == Some(true) {
            for (k, v) in &next_cost(def, lvl) {
                if let Some(x) = d.get_mut(k.as_str()) {
                    *x += v;
                }
            }
            lvl += 1;
        }
    };
    for b in &town.buildings {
        if gd.buildings.contains_key(b.ty.as_str()) {
            ups(&mut d, &b.ty, b.upgrade_lvl, PLAN_OWNED_CAP);
        }
    }
    for bp in &town.blueprints {
        let t = bp.ty.as_str();
        if truthy(&bp.has) || !gd.buildings.contains_key(t) || gd.def(t).in_game != Some(true) {
            continue;
        }
        for (k, v) in &gd.def(t).build_cost {
            if let Some(x) = d.get_mut(k.as_str()) {
                *x += v;
            }
        }
        ups(&mut d, t, 0, PLAN_BLUEPRINT_LEVELS);
    }
    d
}

/// economy.plan_hours: (hours until the full plan, {resource: hours it holds the plan up}), each resource from its own
/// income only (plan_hours_buy with no Market).
pub fn plan_hours(
    demand: &IndexMap<String, f64>,
    stock: &IndexMap<String, f64>,
    income: &IndexMap<String, f64>,
    net_cost: Option<&IndexMap<String, f64>>,
) -> (f64, IndexMap<String, f64>) {
    let (t, hs, _) = plan_hours_buy(demand, stock, income, net_cost, &IndexMap::new());
    (t, hs)
}

/// Gold a unit of each resource costs at a Market of shown level `lvl` (market_buy_price, GetBuyCost); empty without a
/// Market. What plan_hours_buy lets gold buy.
pub fn plan_buy_prices(lvl: Option<i64>) -> IndexMap<String, f64> {
    match lvl {
        Some(l) => MARKET_SELLABLE.iter().map(|r| (r.to_string(), market_buy_price(r, l) as f64)).filter(|(_, b)| *b > 0.0).collect(),
        None => IndexMap::new(),
    }
}

/// The full plan's hours when gold may buy resources at the Market (`buy`: {resource: gold a unit}, plan_buy_prices;
/// the maintainer via the director, 5 Dec: "the plan's shortage counts gold buying at the Market"). Returns (hours until the
/// plan, {resource: hours it holds the plan up}, the resources gold buys).
///
/// Gold's spare (its stock and income past its own part of the plan) buys what a resource's own income has not made
/// by then, at the Market's price: the plan is done at the first T where
///     sum over bought r of price_r x max(0, left_r - income_r x T)  <=  income_gold x T - left_gold
/// (left = demand - stock + net cost; gold's may be negative: stock beyond its part is spare). The resources still
/// short at that T are bought with gold, so they and gold finish together: their hours (and gold's) are T. Every other
/// resource keeps its own hours (income only), and so does every one when nothing is bought.
pub fn plan_hours_buy(
    demand: &IndexMap<String, f64>,
    stock: &IndexMap<String, f64>,
    income: &IndexMap<String, f64>,
    net_cost: Option<&IndexMap<String, f64>>,
    buy: &IndexMap<String, f64>,
) -> (f64, IndexMap<String, f64>, Vec<String>) {
    let left_of = |r: &str| demand.get(r).copied().unwrap_or(0.0) - stock.get(r).copied().unwrap_or(0.0) + net_cost.and_then(|c| c.get(r)).copied().unwrap_or(0.0);
    let inc_of = |r: &str| income.get(r).copied().unwrap_or(0.0);
    let own = |r: &str| {
        let (left, inc) = (left_of(r).max(0.0), inc_of(r));
        if inc > 0.0 {
            left / inc
        } else if left > 0.0 {
            f64::INFINITY
        } else {
            0.0
        }
    };
    let mut hs: IndexMap<String, f64> = PLAN_RES.iter().map(|r| (r.to_string(), own(r))).collect();
    let t_own = hs.values().copied().fold(f64::NEG_INFINITY, f64::max);
    let bought: Vec<&str> = PLAN_RES.iter().copied().filter(|r| *r != "kGold" && buy.get(*r).is_some_and(|b| *b > 0.0)).collect();
    let (lg, ig) = (left_of("kGold"), inc_of("kGold"));
    // what is still short at T, in gold, less gold's spare at T (<= 0: the plan is done by T)
    let short_at = |t: f64| -> f64 {
        let need: f64 = bought.iter().map(|r| buy[*r] * (left_of(r) - inc_of(r) * t).max(0.0)).sum();
        need - (ig * t - lg)
    };
    let others = PLAN_RES.iter().copied().filter(|r| *r != "kGold" && !bought.contains(r)).map(own).fold(0.0, f64::max);
    if bought.is_empty() || !(ig >= 0.0) {
        return (t_own, hs, Vec::new());
    }
    // the first T it holds: short_at falls as T grows (gold's income in, the resources' own income out)
    let mut hi = if t_own.is_finite() { t_own } else { 1.0 };
    while short_at(hi) > 0.0 {
        hi *= 2.0;
        if hi > 1e12 {
            return (t_own, hs, Vec::new());
        }
    }
    let mut lo = 0.0;
    if short_at(0.0) <= 0.0 {
        hi = 0.0;
    }
    for _ in 0..100 {
        if hi - lo <= 1e-9 * hi.max(1.0) {
            break;
        }
        let mid = 0.5 * (lo + hi);
        if short_at(mid) > 0.0 {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    let t_star = hi;
    let pooled: Vec<String> = bought.iter().filter(|r| left_of(r) - inc_of(r) * t_star > 1e-9 * left_of(r).abs().max(1.0)).map(|r| r.to_string()).collect();
    if pooled.is_empty() {
        return (t_own, hs, Vec::new());
    }
    for r in &pooled {
        hs.insert(r.clone(), t_star);
    }
    hs.insert("kGold".into(), t_star);
    let t = t_star.max(others);
    (t, hs, pooled)
}

/// How many units of `r` the stock can sell now, at `gold_each` gold a unit, and the full plan still needs none of them
/// (the maintainer via the director, 5 Dec: he sold 13,000 wheat at 4 that the plan then buys back at 18; the Market box sells
/// only the true surplus after the plan's needs).
///
/// Selling q units: stock[r] - q, gold + q x gold_each. While r's own income still makes what the plan needs of it by
/// the plan's end T(q) (plan_hours_buy), the sale costs the plan nothing (its gold buys what is short sooner). Once r
/// is short at T(q), gold buys it back at the Market's buy price, more than it sold for. The surplus is the largest q
/// for which r is not short at T(q), at most the stock: none for a resource gold buys at the end of the plan (pooled).
/// A plan that never ends (some resource with no income and none to buy) keeps the whole demand: only the stock past it.
pub fn plan_sell_surplus(
    demand: &IndexMap<String, f64>,
    stock: &IndexMap<String, f64>,
    income: &IndexMap<String, f64>,
    buy: &IndexMap<String, f64>,
    r: &str,
    gold_each: f64,
) -> f64 {
    let have = stock.get(r).copied().unwrap_or(0.0).max(0.0);
    let need = demand.get(r).copied().unwrap_or(0.0);
    let inc = income.get(r).copied().unwrap_or(0.0);
    let (t0, _, _) = plan_hours_buy(demand, stock, income, None, buy);
    if !t0.is_finite() {
        return (have - need).clamp(0.0, have);
    }
    // r's own hours after selling q, and whether r is still covered by its own income at the plan's end then
    let fine = |q: f64| -> bool {
        let mut s = stock.clone();
        *s.entry(r.to_string()).or_insert(0.0) -= q;
        *s.entry("kGold".to_string()).or_insert(0.0) += q * gold_each;
        let (t, _, pooled) = plan_hours_buy(demand, &s, income, None, buy);
        let left = need - (have - q);
        let own = if left <= 0.0 {
            0.0
        } else if inc > 0.0 {
            left / inc
        } else {
            f64::INFINITY
        };
        !pooled.iter().any(|x| x == r) && own <= t * (1.0 + 1e-9) + 1e-9
    };
    if !fine(0.0) {
        return 0.0;
    }
    if fine(have) {
        return have;
    }
    // whole units: fine(lo), not fine(hi)
    let (mut lo, mut hi) = (0.0, have.ceil());
    while hi - lo > 1.0 {
        let mid = (0.5 * (lo + hi)).floor();
        if fine(mid) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    lo
}

fn ipow(x: f64, n: i64) -> f64 {
    let mut out = 1.0;
    for _ in 0..n {
        out *= x;
    }
    out
}

/// economy.plan_values: ({resource: weight / income}, {resource: weight}, T_max), weight = (hours / T_max)^(p-1);
/// None when nothing holds the plan up or a short resource has no income.
#[allow(clippy::type_complexity)]
///
/// With a Market (`buy`, plan_hours_buy), the resources gold buys at the end of the plan and gold are one pool: a unit
/// of such a resource saves its price in gold, so its value is price x gold's, and gold's is the pool's weight over the
/// pool's income in gold (gold's + price x each resource's). That is the Market's ceiling exactly (market_bounds:
/// never above what gold buys it for).
pub fn plan_values(
    demand: &IndexMap<String, f64>,
    stock: &IndexMap<String, f64>,
    income: &IndexMap<String, f64>,
    p: f64,
    buy: &IndexMap<String, f64>,
) -> (Option<(IndexMap<String, f64>, IndexMap<String, f64>)>, f64) {
    let (t, hs, pooled) = plan_hours_buy(demand, stock, income, None, buy);
    if t == 0.0 || t.is_infinite() || t.is_nan() {
        return (None, t);
    }
    let n = ((p as i64) - 1).max(0);
    let mut w = IndexMap::new();
    let mut lam = IndexMap::new();
    let inc_of = |r: &str| income.get(r).copied().unwrap_or(0.0);
    let pool_inc = inc_of("kGold") + pooled.iter().map(|r| buy[r.as_str()] * inc_of(r)).sum::<f64>();
    for r in PLAN_RES {
        let wr = ipow(hs[r] / t, n);
        let inc = inc_of(r);
        let l = if !pooled.is_empty() && (r == "kGold" || pooled.iter().any(|x| x == r)) {
            let price = if r == "kGold" { 1.0 } else { buy[r] };
            if pool_inc > 0.0 {
                wr * price / pool_inc
            } else {
                0.0
            }
        } else if inc > 0.0 {
            wr / inc
        } else {
            0.0
        };
        lam.insert(r.to_string(), l);
        w.insert(r.to_string(), wr);
    }
    (Some((lam, w)), t)
}

// ---------------------------------------------------------------- Market (economy.py, read from the game's code 3 Dec)

pub const MARKET_TYPE: &str = "kMarket";
/// BuildingUtl SellCosts (static int[5], global-metadata.dat 0x7fcee4): gold, wheat, wood, stone, gem.
pub const MARKET_SELL_COSTS: [(&str, i64); 5] = [("kGold", 1), ("kWheat", 20), ("kWood", 50), ("kStone", 200), ("kGem", 1)];
/// What the floor raises (gold is gold; the Market trades no crystal).
pub const MARKET_SELLABLE: [&str; 3] = ["kWheat", "kWood", "kStone"];
pub const MARKET_MAX_LVL: i64 = 3;

/// economy.market_level: shown level (1-3) of the Market the value floor uses, or None ("save": the save's own if
/// built, any state but kScaffold; "none"; or a shown level 1-3, a what-if). Err for a level outside 1-3.
pub fn market_level(town: &Town, opts: &EconOpts) -> Result<Option<i64>, String> {
    let m = opts.market.as_str();
    if m.is_empty() || m == "none" || m == "0" {
        return Ok(None);
    }
    if m != "save" {
        let lv: i64 = m.trim().parse::<f64>().ok().filter(|x| x.fract() == 0.0).map(|x| x as i64).ok_or_else(|| format!("market level {}: 1-{}, 'save' or 'none'", m, MARKET_MAX_LVL))?;
        if !(1..=MARKET_MAX_LVL).contains(&lv) {
            return Err(format!("market level {}: 1-{}, 'save' or 'none'", m, MARKET_MAX_LVL));
        }
        return Ok(Some(lv));
    }
    Ok(town.buildings.iter().filter(|b| b.ty == MARKET_TYPE && b.state != "kScaffold").map(|b| b.upgrade_lvl + 1).max())
}

#[inline]
fn f32r(x: f64) -> f64 {
    x as f32 as f64
}

/// Python's round(x) to an integer (half to even), as Mathf.RoundToInt.
fn round_even(x: f64) -> i64 {
    py_round(x) as i64
}

/// economy.market_price: gold one unit of rt sells for (BuildingUtl.GetSellCost) at a Market of shown level lvl when
/// MarketResources[rt] = sold: float32 arithmetic and Mathf.RoundToInt (half to even) as the game does it.
pub fn market_price(rt: &str, lvl: i64, sold: f64) -> i64 {
    let cost = MARKET_SELL_COSTS.iter().find(|(r, _)| *r == rt).map(|x| x.1).unwrap_or(0) as f64;
    let base = round_even(f32r(f32r(f32r(0.05) * (lvl - 1) as f64 + f32r(0.1)) * cost));
    if sold <= 1.0 {
        return base;
    }
    let log_base = f32r(1.1); // GetSellCost passes the float 1.1 to Math.Log(double, double)
    let f = f32r(f32r(1.0) - f32r(f32r(sold.ln() / log_base.ln()) * f32r(0.01)));
    round_even(f32r(f * base as f64)).max(1)
}

/// Gold one unit of rt costs to buy at a Market of shown level lvl: BuildingUtl.GetBuyCost (read from the
/// decompiled game code, 3 Dec game-code audit) = (20 - MarketLvl) x SellCosts[rt] / 20 in int arithmetic, MarketLvl =
/// the Market's UpgradeLvl (shown level - 1): wheat / wood / stone 20 / 50 / 200 at level 1, 19 / 47 / 190 at level 2,
/// 18 / 45 / 180 at level 3. (economy.py's MARKET_BUY is the wiki's 18 / 45 / 180 at every level; the floor uses
/// neither: it values what selling pays.)
pub fn market_buy_price(rt: &str, lvl: i64) -> i64 {
    let cost = MARKET_SELL_COSTS.iter().find(|(r, _)| *r == rt).map(|x| x.1).unwrap_or(0);
    (20 - (lvl - 1)) * cost / 20
}

/// economy.market_sell: {resource: gold the next unit sells for} at a Market of shown level lvl with the save's
/// MarketResources `sold`, x market_sell_share (no Market: empty).
pub fn market_sell(lvl: Option<i64>, opts: &EconOpts, sold: &serde_json::Value) -> IndexMap<String, f64> {
    let lvl = match lvl {
        Some(l) => l,
        None => return IndexMap::new(),
    };
    let k = opts.market_sell_share;
    MARKET_SELLABLE
        .iter()
        .map(|r| {
            let n = sold.get(*r).and_then(|x| x.as_f64()).unwrap_or(0.0);
            (r.to_string(), market_price(r, lvl, n) as f64 * k)
        })
        .collect()
}

/// economy.market_floor: raise each sellable resource's value to what selling it pays (price x V[gold]); returns the
/// resources it raised.
pub fn market_floor(v: &mut Values, sell: &IndexMap<String, f64>) -> Vec<String> {
    let mut raised = Vec::new();
    let g = v.get("kGold").copied().unwrap_or(f64::NAN);
    for (r, p) in sell {
        let f = p * g;
        if v.get(r).copied().unwrap_or(0.0) < f {
            v.insert(r.clone(), f);
            raised.push(r.clone());
        }
    }
    raised
}

/// MarketUI's order sizes (1, 5, 10, 25, 100; x100 while Shift is held): one order sells at ONE price, the price before
/// it (MarketUI.SelectItem), so the biggest order the stock allows pays the most a unit.
pub const MARKET_ORDERS: [i64; 9] = [1, 5, 10, 25, 100, 500, 1000, 2500, 10000];
/// Build points the Market's upgrades take (stored level 0 -> 1, 1 -> 2), as the game shows them (4 Dec, his Market):
/// data/buildings.json has no upgrade_pts for kMarket.
pub const MARKET_UPGRADE_BP: [f64; 2] = [5.0, 15.0];

/// One sale of qty units at a Market of shown level lvl with MarketResources[rt] = sold (MarketUI.SelectItem): (gold
/// paid, MarketResources[rt] after it). economy.py market_order.
pub fn market_order(rt: &str, lvl: i64, sold: f64, qty: i64) -> (f64, f64) {
    ((market_price(rt, lvl, sold) * qty) as f64, sold + qty as f64)
}

/// The biggest order (MARKET_ORDERS) of at most `n` units, or None below one unit.
pub fn market_order_size(n: f64) -> Option<i64> {
    MARKET_ORDERS.iter().rev().copied().find(|q| (*q as f64) <= n)
}

/// The save's harvests a game day: NumHarvests / CurDay (None before the first day or harvest).
pub fn harvests_per_day(town: &Town) -> Option<f64> {
    let days = town.cur_day.as_f64().unwrap_or(0.0);
    let n = town.raw.get("num_harvests").and_then(|v| v.as_f64()).unwrap_or(0.0);
    if days > 0.0 && n > 0.0 {
        Some(n / days)
    } else {
        None
    }
}

/// Harvests a game day of recent play, from points (game day, harvests, seconds of play: Stats.PlayTime) of one game's
/// saves, in any order. A game day passes only when a run finishes (BuildingMgr.PassDay), so a player who harvests every
/// ~10 min between runs makes many a day, and the lifetime average (harvests_per_day) is history. The rate over the
/// saves of the last `window_s` seconds of play before the newest (from the oldest of them on an earlier day), or, when
/// no day passed in the window, from the last save of an earlier day; never less than the harvests made since the first
/// save of the newest day (all in today, which is not over). Points from another game (more days, harvests or play
/// than the newest) are left out. Some((rate, game days, harvests)) of the span used; without an earlier day, today so
/// far when it beats the lifetime average (harvests / game day), else None.
pub fn recent_harvests_per_day(points: &[(f64, f64, f64)], window_s: f64) -> Option<(f64, f64, f64)> {
    let ok = |p: &&(f64, f64, f64)| p.0.is_finite() && p.1.is_finite() && p.2.is_finite();
    let n = *points.iter().filter(ok).max_by(|a, b| a.2.total_cmp(&b.2))?;
    let mine: Vec<(f64, f64, f64)> = points.iter().filter(ok).copied().filter(|p| p.0 <= n.0 && p.1 <= n.1 && p.2 <= n.2).collect();
    let earlier = mine.iter().copied().filter(|p| p.0 < n.0);
    let first_today = mine.iter().copied().filter(|p| p.0 == n.0).min_by(|a, b| a.2.total_cmp(&b.2)).unwrap_or(n);
    let today = n.1 - first_today.1;
    // no earlier day seen yet (5 Dec: the page went live mid-day and fell back to the lifetime ~2.6 a day while he made
    // 30): today so far, when it is more than the lifetime average
    let prev = match earlier.clone().max_by(|a, b| a.2.total_cmp(&b.2)) {
        Some(p) => p,
        None => return if n.0 > 0.0 && today > n.1 / n.0 { Some((today, 1.0, today)) } else { None },
    };
    let o = earlier.filter(|p| p.2 >= n.2 - window_s).min_by(|a, b| a.2.total_cmp(&b.2)).unwrap_or(prev);
    let (days, harvests) = (n.0 - o.0, n.1 - o.1);
    if today > harvests / days {
        return Some((today, 1.0, today));
    }
    Some((harvests / days, days, harvests))
}

/// The most orders of a day market_sustained tries (MARKET_ORDERS sizes, the biggest first).
pub const MARKET_DAY_ORDERS: usize = 5;

/// What selling `daily` units of rt a day pays a unit at a Market of shown level lvl, day after day: the day's orders
/// (at most MARKET_DAY_ORDERS of the MARKET_ORDERS sizes, the biggest first, at most `daily` units in all) that pay the
/// most gold a day once MarketResources[rt] has settled (each order sells at the price before it and adds its units;
/// every day halves them: BuildingMgr.PassDay, rounded toward 0), that gold / `daily`; and those orders. None below one
/// unit a day. Selling more than the price can take pays less (10,000 at once drops stone to 1): the surplus over the
/// best orders earns nothing.
pub fn market_sustained(rt: &str, lvl: i64, daily: f64) -> Option<(f64, Vec<i64>)> {
    if !(daily >= 1.0) {
        return None;
    }
    let sizes: Vec<i64> = MARKET_ORDERS.iter().rev().copied().filter(|q| (*q as f64) <= daily).collect();
    // the day's gold once settled: MarketResources before the first order converges (halving) to a cycle
    let day_gold = |orders: &[i64]| -> f64 {
        let mut m: i64 = 0;
        let mut seen: Vec<i64> = Vec::new();
        for _ in 0..80 {
            if seen.contains(&m) {
                break;
            }
            seen.push(m);
            let mut x = m;
            for q in orders {
                x += q;
            }
            m = x / 2;
        }
        let mut g = 0.0;
        let mut x = m;
        for q in orders {
            g += (market_price(rt, lvl, x as f64) * q) as f64;
            x += q;
        }
        g
    };
    let mut best: (f64, Vec<i64>) = (0.0, Vec::new());
    let mut cur: Vec<i64> = Vec::new();
    fn walk(sizes: &[i64], from: usize, left: f64, cur: &mut Vec<i64>, best: &mut (f64, Vec<i64>), f: &dyn Fn(&[i64]) -> f64) {
        if !cur.is_empty() {
            let g = f(cur);
            if g > best.0 {
                *best = (g, cur.clone());
            }
        }
        if cur.len() >= MARKET_DAY_ORDERS {
            return;
        }
        for i in from..sizes.len() {
            let q = sizes[i];
            if (q as f64) <= left {
                cur.push(q);
                walk(sizes, i, left - q as f64, cur, best, f);
                cur.pop();
            }
        }
    }
    walk(&sizes, 0, daily, &mut cur, &mut best, &day_gold);
    Some((best.0 / daily, best.1))
}

/// How a surplus resource is best sold at the Market (market_cycle): one order of `size` units each time the price is
/// back to `at_price` or more, from a stock of what the town makes (`daily` units a game day).
#[derive(Clone, Debug, PartialEq)]
pub struct MarketCycle {
    /// Gold a unit of the income brings, in the long run (units never sold count as nothing).
    pub per_unit: f64,
    pub size: i64,
    pub at_price: i64,
    /// Share of the income sold (below 1: the stock grows; the Market cannot take more at that price).
    pub share: f64,
    /// Game days between sales, on average.
    pub every_days: f64,
}

/// Game days MARKET_CYCLE simulates, and the first of them it measures from (the stock and the sold count settled).
pub const MARKET_CYCLE_DAYS: usize = 600;
pub const MARKET_CYCLE_WARM: usize = 300;
/// Orders a game day the policies may place at most (a player clicks a few; it also bounds the work for a huge income).
pub const MARKET_CYCLE_ORDERS_A_DAY: usize = 20;

/// What a unit of surplus `rt` is worth sold the best way at a Market of shown level `lvl` with the town making `daily`
/// units a game day (the maintainer via the director, 5 Dec: "stone is worth far more than 3.8-8.1"). The game prices a whole
/// order at the price before it (MarketUI.SelectItem) and the units sold halve each game day (BuildingMgr.PassDay:
/// MarketResources /= 2), so the best play is to stockpile and sell in one big order when the price is back near its top.
/// Every policy "sell one order of S units (a MarketUI size) whenever the stock holds S and the price is at least T"
/// is run day by day (the day's income in, the sales, then the halving) for MARKET_CYCLE_DAYS game days; the one that
/// brings the most gold a unit of income in the settled part (from MARKET_CYCLE_WARM) gives the value (ties: the
/// bigger order, then the higher price).
/// None below one unit a game day or without a price.
pub fn market_cycle(rt: &str, lvl: i64, daily: f64) -> Option<MarketCycle> {
    if !(daily >= 1.0) || !daily.is_finite() {
        return None;
    }
    let top = market_price(rt, lvl, 0.0);
    if top < 1 {
        return None;
    }
    let mut best: Option<MarketCycle> = None;
    for &size in MARKET_ORDERS.iter().rev() {
        for t in (1..=top).rev() {
            let (mut stock, mut sold) = (0.0_f64, 0_i64);
            let (mut gold, mut units, mut sales) = (0.0, 0.0, 0usize);
            let mut stock_warm = 0.0;
            for day in 0..MARKET_CYCLE_DAYS {
                if day == MARKET_CYCLE_WARM {
                    stock_warm = stock;
                }
                stock += daily;
                let mut orders = 0;
                while stock >= size as f64 && orders < MARKET_CYCLE_ORDERS_A_DAY {
                    orders += 1;
                    let p = market_price(rt, lvl, sold as f64);
                    if p < t {
                        break;
                    }
                    if day >= MARKET_CYCLE_WARM {
                        gold += (p * size) as f64;
                        units += size as f64;
                        sales += 1;
                    }
                    stock -= size as f64;
                    sold += size;
                }
                sold /= 2;
            }
            let n = (MARKET_CYCLE_DAYS - MARKET_CYCLE_WARM) as f64;
            if units <= 0.0 {
                continue;
            }
            // the average price of what is sold x the share of the income sold in the long run: all of it while the stock
            // stays within one order (a window of whole sale periods or not), else what the growing stock leaves
            let grew = stock - stock_warm;
            let share = if grew <= size as f64 { 1.0 } else { units / (units + grew) };
            let per_unit = gold / units * share;
            if best.as_ref().map(|b| per_unit > b.per_unit + 1e-12).unwrap_or(true) {
                best = Some(MarketCycle { per_unit, size, at_price: t, share, every_days: size as f64 / daily / share });
            }
        }
    }
    best
}

/// Game days until the units sold (MarketResources) halve enough that `rt` sells for at least `at_price` again (0: it
/// does now; None: never, a price above the top).
pub fn market_days_until(rt: &str, lvl: i64, sold: f64, at_price: i64) -> Option<u32> {
    let mut s = sold.max(0.0) as i64;
    for d in 0..64 {
        if market_price(rt, lvl, s as f64) >= at_price {
            return Some(d);
        }
        s /= 2;
    }
    None
}


/// No arbitrage at the Market (shown level lvl): gold buys a unit of r for its buy price (GetBuyCost) and a unit sells
/// for `sell[r]` (GetSellCost x market_sell_share), so V[r] / V[gold] must lie between them. First V[gold] rises to
/// the most any resource is worth per gold of its buy price (gold that buys a short resource is worth what it buys),
/// then the floor raises what sells for more than it is worth. Returns (the resource whose buy price set V[gold], if
/// it rose; the resources the floor raised).
pub fn market_bounds(v: &mut Values, lvl: Option<i64>, sell: &IndexMap<String, f64>) -> (Option<String>, Vec<String>) {
    let mut by = None;
    if let Some(l) = lvl {
        let mut g = v.get("kGold").copied().unwrap_or(f64::NAN);
        for r in MARKET_SELLABLE {
            let b = market_buy_price(r, l) as f64;
            let x = v.get(r).copied().unwrap_or(0.0);
            if b > 0.0 && x / b > g {
                g = x / b;
                by = Some(r.to_string());
            }
        }
        if by.is_some() {
            v.insert("kGold".into(), g);
        }
    }
    (by, market_floor(v, sell))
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
    let mut plan = None;
    if opts.value_basis == "plan" {
        // needs-based (plan_values), on the same scale: the town's income is worth what the shopping-list values make it
        let inc: IndexMap<String, f64> = rows.iter().map(|r| (r.res.clone(), r.income_h)).collect();
        let dem = plan_demand(gd, town);
        let stock: IndexMap<String, f64> = PLAN_RES.iter().map(|r| (r.to_string(), have.get(*r).copied().unwrap_or(0.0))).collect();
        let pp = if opts.plan_p != 0.0 && !opts.plan_p.is_nan() { opts.plan_p } else { 4.0 };
        // gold buys at the save's Market (5 Dec, director): what the plan is short of counts gold's income too
        let buy = plan_buy_prices(market_level(town, opts).unwrap_or(None));
        let (pv, t) = plan_values(&dem, &stock, &inc, pp, &buy);
        let (_, hs, pooled) = plan_hours_buy(&dem, &stock, &inc, None, &buy);
        let used = pv.is_some();
        let mut weights = IndexMap::new();
        if let Some((lam, w)) = pv {
            let mut num = 0.0;
            let mut den = 0.0;
            for r in PLAN_RES {
                num += inc[r] * v[r];
                den += inc[r] * lam[r];
            }
            let k = num / den;
            for r in PLAN_RES {
                v.insert(r.to_string(), lam[r] * k);
            }
            weights = w;
        }
        plan = Some(PlanInfo { demand: dem, stock, income_h: inc, hours: hs, plan_h: t, weights, p: pp as i64, used, buy, pooled });
    }
    let gk = opts.goal.keys();
    for k in gk {
        if let Some(x) = v.get_mut(*k) {
            *x *= opts.goal_weight;
        }
    }
    // the Market floor, after the goal weight: a unit sells for gold, worth V[gold] whatever the goal. An invalid
    // --market level is refused by the caller's option parsing (economy.py raises); here it means no floor.
    let market_lvl = market_level(town, opts).unwrap_or(None);
    let null = serde_json::Value::Null;
    let sold = town.raw.get("market_resources").unwrap_or(&null);
    let mut market_sell = market_sell(market_lvl, opts, sold);
    let mut market_daily = IndexMap::new();
    let mut market_cycles = IndexMap::new();
    if let (Some(lvl), "cycle") = (market_lvl, opts.market_basis.as_str()) {
        // stockpile and sell in one big order when the price is back (market_cycle), the town's income a game day as
        // for "sustained" below; without harvests a game day, the next unit's price (the floor as "next")
        let hpd = opts.harvests_per_day.or_else(|| harvests_per_day(town));
        if let (Some(h), true) = (hpd, opts.harvests_per_hour > 0.0) {
            for row in rows.iter().filter(|r| MARKET_SELLABLE.contains(&r.res.as_str())) {
                let daily = row.income_h / opts.harvests_per_hour * h;
                if let Some(c) = market_cycle(&row.res, lvl, daily) {
                    market_sell.insert(row.res.clone(), c.per_unit * opts.market_sell_share);
                    market_daily.insert(row.res.clone(), (daily, vec![c.size]));
                    market_cycles.insert(row.res.clone(), c);
                }
            }
        }
    }
    if let (Some(lvl), "sustained") = (market_lvl, opts.market_basis.as_str()) {
        // the income a game day: a harvest's (rows' income_h / harvests_per_hour) x the save's harvests a game day
        // (NumHarvests / CurDay). The price recovers only when a game day passes (BuildingMgr.PassDay, VA 0x1804BAD90:
        // MarketResources /= 2, CurDay + 1), never with real or world time, so a closed game sells nothing back; and
        // closed, nothing is gathered without a Worker's Guild (kIdleManagement: offline idle at 50 %, not counted)
        let hpd = opts.harvests_per_day.or_else(|| harvests_per_day(town));
        if let (Some(h), true) = (hpd, opts.harvests_per_hour > 0.0) {
            for row in rows.iter().filter(|r| MARKET_SELLABLE.contains(&r.res.as_str())) {
                let daily = row.income_h / opts.harvests_per_hour * h;
                if let Some((price, orders)) = market_sustained(&row.res, lvl, daily) {
                    market_sell.insert(row.res.clone(), price * opts.market_sell_share);
                    market_daily.insert(row.res.clone(), (daily, orders));
                }
            }
        }
    }
    let (gold_by, raised) = market_bounds(&mut v, market_lvl, &market_sell);
    for row in rows.iter_mut() {
        row.value = v[&row.res];
    }
    for (k, x) in overrides {
        v.insert(k.clone(), *x);
    }
    let goal_weight = if gk.is_empty() { 1.0 } else { opts.goal_weight };
    (v, ValuesWhy { rows, items, run_gold_h, goal: opts.goal, goal_weight, market_lvl, market_sell, raised, gold_by, market_daily, market_cycles, plan })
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

/// BUILD FIRST, ALL OF IT (7 Dec: "the layout must still get those sites fully built (all 5,700 of 5,700)"):
/// with the build goal, every build point a site still needs and the harvest does not give it costs this many gold
/// equivalents per harvest (x harvests per hour), about 31 times what a build point is worth to the build goal (8 x 4),
/// so the search finishes its sites before it trades a point for anything else. On his town of 7 Dec the search traded
/// 164 of the six statues' 5,700 points for production; the soft target (site_min_bp, 8 a harvest) never minded.
pub const BUILD_FULL_W: f64 = 1000.0;

/// Build points the stage's build sites still need after this harvest (sum over sites of points left - points got).
pub fn bp_short(m: &Model, built: &[u32], bp_by: Option<&[f64]>) -> f64 {
    let Some(hv) = bp_by else { return 0.0 };
    let mut s = 0.0;
    for (i, &left) in m.bp_left.iter().enumerate() {
        if left > 0.0 && bit(built, i) {
            s += (left - hv.get(i).copied().unwrap_or(0.0)).max(0.0);
        }
    }
    s
}

/// layout.site_penalty: site_penalty x site_shortfall (0 unless site_min_bp > 0), and with the build goal BUILD_FULL_W
/// per build point the harvest itself leaves short (bp_short of bp_own: a Gatherer's Hut's points left out, as the
/// replay shows the harvest) per harvest.
pub fn site_penalty(m: &Model, built: &[u32], bp_by: Option<&[f64]>, bp_own: Option<&[f64]>) -> f64 {
    if m.opts.site_min_bp != 0.0 && !m.opts.site_min_bp.is_nan() {
        let full = if m.opts.goal == Goal::Build { BUILD_FULL_W * m.opts.harvests_per_hour * bp_short(m, built, bp_own) } else { 0.0 };
        m.opts.site_penalty * site_shortfall(m, built, bp_by).0 + full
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
///           (wheat: touch it) at least dead_min_bounces times on average and in at least dead_min_hit of its runs;
///           without a simulated harvest, it must border the harvest area (`reached`);
///   bounce path: a tile out of every harvester's range passes when hv bounces it that reliably (dead_min_bounces on
///           average, dead_min_hit of the runs);
///   a scaffold harvester (site_harvesters) counts for the range and the drain once the harvest finishes it within
///           site_range_harvests harvests.
/// ks / hk: the active sources as evaluate(); hv: the simulated harvest.
/// share = 1 if out of range + the share of dead_min_bounces it misses when it needs a bounce (+ the hit step).
pub fn tile_rule(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], hv: Option<&Ensemble>, reached: &[u32]) -> Vec<TileRuleRow> {
    let thr = m.opts.dead_min_bounces;
    let thr_hit = m.opts.dead_min_hit;
    let bm = &m.b;
    let src = &m.src;
    let code = &m.src_code;
    let mut harv: Vec<(usize, (i32, f64, Option<f64>, f64))> = Vec::new();
    let mut have: Vec<i32> = Vec::new();
    for &k in ks {
        if code[k] > 1 {
            continue;
        }
        let hm = bm[src[k].0].harv.unwrap();
        let (hres, _, secs, hw) = hm;
        if hw > 0.0 && secs.is_some_and(|x| x != 0.0 && !x.is_nan()) {
            harv.push((k, hm));
            if !have.contains(&hres) {
                have.push(hres);
            }
        }
    }
    let nh = m.opts.site_range_harvests;
    if on(nh) {
        for (k, fw) in site_harvesters(m, ks, hv, reached) {
            let hm = bm[src[k].0].harv_built.unwrap();
            if hm.2.is_some_and(|x| x != 0.0 && !x.is_nan()) && fw * nh >= 1.0 - 1e-9 {
                harv.push((k, hm));
                if !have.contains(&hm.0) {
                    have.push(hm.0);
                }
            }
        }
    }
    let hit = hv.map(|h| &h.hit[..]).filter(|h| !h.is_empty());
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
        for &(k, (hres, s, secs, hw)) in &harv {
            if !bit(&hk[k], t) {
                continue;
            }
            if hres == res {
                inr = true;
                draw += (hw * s * 3600.0) / secs.unwrap();
            }
        }
        let mut range_ok = inr || !have.contains(&res);
        let need = draw < g;
        let mut share = if range_ok { 0.0 } else { 1.0 };
        let mut b: Option<f64> = None;
        if let Some(h) = hv {
            let bt = h.bounces[t];
            b = Some(bt);
            if need && bt < thr {
                share += (thr - bt) / thr;
            }
            if let Some(ht) = hit {
                if need && on(thr_hit) && ht[t] < thr_hit {
                    share += 0.5 + 0.5 * (thr_hit - ht[t]) / thr_hit; // a step: hit just below still costs
                }
            }
        } else if need && !bit(reached, t) {
            share += 1.0;
        }
        if let Some(bt) = b {
            if !range_ok && bt >= thr && (!on(thr_hit) || hit.map(|ht| ht[t] >= thr_hit).unwrap_or(true)) {
                range_ok = true; // in the bounce path: bounced reliably (3 Dec)
                share -= 1.0;
            }
        }
        out.push((t, range_ok, need, b, share));
    }
    out
}

/// economy.dead_tiles: the tiles that break tile_rule, (tile index, share).
pub fn dead_tiles(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], hv: Option<&Ensemble>, reached: &[u32]) -> Vec<(usize, f64)> {
    tile_rule(m, ks, hk, built, hv, reached).into_iter().filter(|r| r.4 > 0.0).map(|r| (r.0, r.4)).collect()
}

/// economy.dead_penalty: dead_penalty x the summed shares of dead_tiles (0 when dead_penalty is 0).
pub fn dead_penalty(m: &Model, ks: &[usize], hk: &[Mask], built: &[u32], hv: Option<&Ensemble>, reached: &[u32]) -> f64 {
    let w = m.opts.dead_penalty;
    if w == 0.0 || w.is_nan() {
        return 0.0;
    }
    let mut s = 0.0;
    for (_, share) in dead_tiles(m, ks, hk, built, hv, reached) {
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

#[cfg(test)]
mod upgrade_tgt_tests {
    use super::bp_left;
    use crate::gamedata::GameData;
    use crate::geometry::Bld;

    /// BuildingInst.GetUpgradeTgt is base x (2 x min(level, 10) + 1) (emulated for levels 0-21, tools/native_values.py
    /// UPGRADE_TGT_LVLS): a statue at level 9 needs 950 points and at level 10 or more 1,050. The game's memory trace of
    /// 7 Dec 12:56 (data/fixtures/harvests/n-20261207-1256): Wagon Factory #539 (level 9) complete from 949 points,
    /// Capitolium #540 (level 10) from 1,049. The table used to end at level 9, so his six statues (levels 11-15) needed
    /// 5,700 here and 6,300 in the game.
    #[test]
    fn a_statue_past_level_ten_needs_1050() {
        let gd = GameData::from_json_str(include_str!("../../../web/app/src/data/gamedata.json")).unwrap();
        let need = |ty: &str, lvl: i64| {
            bp_left(&gd, &Bld { id: 1, ty: ty.into(), x: 0, y: 0, rot: 0, lvl, state: "kUpgrading".into(), planned: false }, None)
        };
        assert_eq!([0, 8, 9, 10, 11, 15, 40].map(|l| need("kSpeedStatue", l)), [50.0, 850.0, 950.0, 1050.0, 1050.0, 1050.0, 1050.0]);
        for ty in ["kStrengthStatue", "kEnduranceStatue", "kDexterityStatue", "kIntelligenceStatue", "kLeadershipStatue"] {
            assert_eq!(need(ty, 15), 1050.0, "{ty}");
        }
        // every table ends at the level the game's value stops growing: 11 entries, the last two a step apart
        for (ty, d) in gd.buildings.iter() {
            if let Some(crate::gamedata::NumOrList::List(l)) = &d.upgrade_pts {
                assert_eq!(l.len(), 11, "{ty}");
                assert_eq!(l[10] - l[9], l[9] - l[8], "{ty}");
            }
        }
    }
}

#[cfg(test)]
mod market_tests {
    use super::*;

    fn sell(lvl: i64, share: f64, sold: serde_json::Value) -> Vec<f64> {
        let o = opts_with(&EconOptsPartial { rules: RuleOpts { market_sell_share: Some(share), ..Default::default() }, ..Default::default() });
        market_sell(Some(lvl), &o, &sold).values().copied().collect()
    }

    #[test]
    fn sell_price_as_the_game_code() {
        // economy.py selftest: (0.1 + 0.05 x upgrade_lvl) x SellCosts 20/50/200
        assert_eq!(sell(1, 1.0, serde_json::json!({})), vec![2.0, 5.0, 20.0]);
        assert_eq!(sell(2, 1.0, serde_json::json!({})), vec![3.0, 8.0, 30.0]);
        assert_eq!(sell(3, 1.0, serde_json::json!({})), vec![4.0, 10.0, 40.0]);
        assert_eq!(sell(3, 0.5, serde_json::json!({})), vec![2.0, 5.0, 20.0]);
        assert_eq!(sell(3, 1.0, serde_json::json!({"kStone": 2500})), vec![4.0, 10.0, 7.0]);
        // one Shift order of 10,000 stone at level 3 pays 400,000, then 1 a unit; two orders of 2,500: 100,000 + 17,500
        assert_eq!(market_price("kStone", 3, 0.0) * 10000, 400000);
        assert_eq!(market_price("kStone", 3, 10000.0), 1);
        assert_eq!((market_price("kStone", 3, 0.0) * 2500, market_price("kStone", 3, 2500.0) * 2500), (100000, 17500));
    }

    #[test]
    fn a_unit_sells_for_what_selling_the_daily_income_pays() {
        // one order: MarketResources settles at the order's size (halved each day, the order added), so 1,000 stone
        // a day at level 3 sells at GetSellCost(1,000) = 11, not the 40 of a Market nobody sold to
        assert_eq!(market_price("kStone", 3, 1000.0), 11);
        let (p, o) = market_sustained("kStone", 3, 1000.0).unwrap();
        assert_eq!(o, vec![1000]);
        assert!((p - 11.0).abs() < 1e-9, "{}", p);
        // more a day than the price can take: the best orders pay, the rest earns nothing; never above 40, and less a
        // unit the more there is
        let (p40k, o40k) = market_sustained("kStone", 3, 40000.0).unwrap();
        let (p1k5, _) = market_sustained("kStone", 3, 1500.0).unwrap();
        assert!(o40k.iter().sum::<i64>() <= 40000 && p40k < p1k5 && p1k5 < 40.0, "{} {:?} {}", p40k, o40k, p1k5);
        assert_eq!(market_sustained("kStone", 3, 0.5), None);
        // a little a day sells near the full price
        let (p1, o1) = market_sustained("kStone", 3, 1.0).unwrap();
        assert_eq!((p1, o1), (40.0, vec![1]));
    }

    #[test]
    fn harvests_per_hour_follow_the_refresh_length() {
        assert_eq!(harvests_per_hour_of_cycle(60.0), Some(6.0)); // faster than the refresh: capped at 600 s
        assert_eq!(harvests_per_hour_of_cycle(600.0), Some(6.0));
        assert_eq!(harvests_per_hour_of_cycle(900.0), Some(4.0));
        assert_eq!(harvests_per_hour_of_cycle(3600.0), Some(1.0));
        assert_eq!(harvests_per_hour_of_cycle(0.0), None);
        assert_eq!(MAX_HARVESTS_PER_HOUR, 6.0);
    }

    #[test]
    fn buy_price_as_get_buy_cost() {
        let buy = |lvl| MARKET_SELLABLE.iter().map(|r| market_buy_price(r, lvl)).collect::<Vec<_>>();
        assert_eq!(buy(1), vec![20, 50, 200]);
        assert_eq!(buy(2), vec![19, 47, 190]);
        assert_eq!(buy(3), vec![18, 45, 180]);
    }

    #[test]
    fn floor_raises_below_price_only() {
        let mut v: Values = [("kGold", 1.0), ("kWheat", 0.25), ("kWood", 12.0), ("kStone", 9.6), ("kGem", 0.0)]
            .iter()
            .map(|(k, x)| (k.to_string(), *x))
            .collect();
        let o = opts_with(&Default::default());
        let raised = market_floor(&mut v, &market_sell(Some(3), &o, &serde_json::Value::Null));
        assert_eq!(raised, vec!["kWheat".to_string(), "kStone".to_string()]);
        assert_eq!((v["kWheat"], v["kWood"], v["kStone"], v["kGold"]), (4.0, 12.0, 40.0, 1.0));
        assert!(market_sell(None, &o, &serde_json::Value::Null).is_empty());
    }

    fn vals(x: [f64; 4]) -> Values {
        ["kGold", "kWheat", "kWood", "kStone"].iter().zip(x).map(|(k, v)| (k.to_string(), v)).collect()
    }

    #[test]
    fn bounds_keep_values_between_sell_and_buy() {
        // values by need with gold far from short (4 Dec, his save): wheat 38, wood 47, stone 1.6, gold 0.065 a unit
        let o = opts_with(&Default::default());
        let sell = market_sell(Some(1), &o, &serde_json::Value::Null);
        let mut v = vals([0.065, 38.0, 47.0, 1.6]);
        let (by, raised) = market_bounds(&mut v, Some(1), &sell);
        // gold buys wheat for 20: a gold is worth 38 / 20; stone sells for 20 gold, so no less than 20 x 1.9
        assert_eq!(by.as_deref(), Some("kWheat"));
        assert!((v["kGold"] - 1.9).abs() < 1e-12);
        assert_eq!(raised, vec!["kStone".to_string()]);
        assert!((v["kStone"] - 38.0).abs() < 1e-9);
        assert_eq!((v["kWheat"], v["kWood"]), (38.0, 47.0));
        for r in MARKET_SELLABLE {
            let per_gold = v[r] / v["kGold"];
            assert!(per_gold >= sell[r] - 1e-9 && per_gold <= market_buy_price(r, 1) as f64 + 1e-9, "{r} {per_gold}");
        }
        // gold short (the shopping list): nothing above its buy price, gold stays 1, the floor alone acts
        let mut v = vals([1.0, 0.25, 12.0, 9.6]);
        let (by, raised) = market_bounds(&mut v, Some(3), &market_sell(Some(3), &o, &serde_json::Value::Null));
        assert_eq!((by, raised.len()), (None, 2));
        assert_eq!((v["kGold"], v["kWheat"], v["kStone"]), (1.0, 4.0, 40.0));
        // no Market: nothing moves
        let mut v = vals([0.065, 38.0, 47.0, 1.6]);
        assert_eq!(market_bounds(&mut v, None, &IndexMap::new()), (None, vec![]));
        assert_eq!(v["kGold"], 0.065);
    }

    #[test]
    fn a_surplus_is_worth_its_best_stockpile_and_sell_cycle() {
        // 5 Dec (director): stockpile and sell in one big order when the price is back; stone at a level-3 Market
        // (top 40). A small income waits for the full price: every unit brings 40
        let c = market_cycle("kStone", 3, 200.0).unwrap();
        assert_eq!((c.per_unit, c.size, c.at_price), (40.0, 10000, 40));
        assert!((c.share - 1.0).abs() < 0.01 && c.every_days > 40.0, "{c:?}");
        // his income (~1,160 stone a game day, 5 Dec): about 27 a unit, far above selling the day's income at the
        // depressed price (market_sustained) and never above the top price
        let daily = 1161.0;
        let c = market_cycle("kStone", 3, daily).unwrap();
        let (sus, _) = market_sustained("kStone", 3, daily).unwrap();
        assert!(c.per_unit > 2.0 * sus && c.per_unit > 20.0 && c.per_unit <= 40.0, "cycle {c:?}, sustained {sus}");
        assert_eq!(c.size, 10000);
        // more income never makes a unit worth more (the Market takes the same orders)
        let mut last = f64::INFINITY;
        for d in [50.0, 200.0, 600.0, 1161.0, 2000.0, 3000.0, 6000.0] {
            let x = market_cycle("kStone", 3, d).unwrap().per_unit;
            assert!(x <= last + 1e-9, "{d}: {x} after {last}");
            last = x;
        }
        assert!(market_cycle("kStone", 3, 0.5).is_none());
        // wheat's top at level 3 is 4 (GetSellCost x 20)
        assert!(market_cycle("kWheat", 3, 1000.0).unwrap().per_unit <= 4.0);
    }

    #[test]
    fn the_price_comes_back_as_the_sold_count_halves() {
        // after one order of 10,000 stone the price is 1; each game day halves the count: back to 25 when it is at most
        // 39 (10,000 / 2^8), to the full 40 at 1 (13 days)
        assert_eq!(market_price("kStone", 3, 10000.0), 1);
        assert_eq!(market_days_until("kStone", 3, 0.0, 40), Some(0));
        let d25 = market_days_until("kStone", 3, 10000.0, 25).unwrap();
        assert!(market_price("kStone", 3, (10000 >> d25) as f64) >= 25 && market_price("kStone", 3, (10000 >> (d25 - 1)) as f64) < 25);
        let d40 = market_days_until("kStone", 3, 10000.0, 40).unwrap();
        assert_eq!(d40, 13, "10,000 >> 13 = 1: the full price");
        assert_eq!(market_days_until("kStone", 3, 0.0, 41), None);
    }

    #[test]
    fn one_order_sells_at_the_price_before_it() {
        // level 1: 2,500 stone at 20 = 50,000; the next unit then sells for 4 (MarketUI.SelectItem, GetSellCost)
        assert_eq!(market_order("kStone", 1, 0.0, 2500), (50000.0, 2500.0));
        assert_eq!(market_price("kStone", 1, 2500.0), 4);
        assert_eq!(market_order("kStone", 3, 0.0, 10000), (400000.0, 10000.0));
        assert_eq!(market_order_size(11280.0), Some(10000));
        assert_eq!(market_order_size(9999.0), Some(2500));
        assert_eq!(market_order_size(0.5), None);
    }

    #[test]
    fn recent_harvests_per_day_from_saves() {
        let h = 3600.0;
        // his saves of 3-4 Dec (game day, harvests, hours of play): the last 12 h of play span days 39 -> 50, 44 harvests
        let pts = [(34.0, 72.0, 30.73 * h), (39.0, 81.0, 35.44 * h), (42.0, 85.0, 36.63 * h), (42.0, 115.0, 43.44 * h),
                   (43.0, 118.0, 44.27 * h), (50.0, 124.0, 46.92 * h), (50.0, 125.0, 47.09 * h)];
        assert_eq!(recent_harvests_per_day(&pts, 12.0 * h), Some((4.0, 11.0, 44.0)));
        // no day passed in the window: from the last save of an earlier day
        assert_eq!(recent_harvests_per_day(&pts[..4], 2.0 * h), Some((30.0, 1.0, 30.0)));
        // today already holds more than the window's rate: at least today's
        let day = [(40.0, 78.0, 0.5 * h), (41.0, 80.0, 1.0 * h), (42.0, 81.0, 2.0 * h), (42.0, 90.0, 3.0 * h), (42.0, 120.0, 9.0 * h)];
        assert_eq!(recent_harvests_per_day(&day, 12.0 * h), Some((39.0, 1.0, 39.0)));
        // one day only (the page went live mid-day): today so far when it beats the lifetime 120 / 42, else None
        assert_eq!(recent_harvests_per_day(&day[2..], 12.0 * h), Some((39.0, 1.0, 39.0)));
        assert_eq!(recent_harvests_per_day(&[(42.0, 115.0, 2.0 * h), (42.0, 116.0, 3.0 * h)], 12.0 * h), None);
        assert_eq!(recent_harvests_per_day(&[(42.0, 120.0, 9.0 * h)], 12.0 * h), None);
        // another game's save (more harvests) left out
        assert_eq!(recent_harvests_per_day(&[(10.0, 500.0, 1.0), (42.0, 120.0, 9.0 * h)], 12.0 * h), None);
        assert_eq!(recent_harvests_per_day(&[], 12.0 * h), None);
    }
}

/// The Upgrades sheet's "Gold per run to plan with" slider (web/app/src/lib/buynext.ts goldRange until 4 Dec): the
/// save's average gold per run (total gold ever / battles, rounded), and the gold a run can bring with the Gold Mines that
/// have a worker, from none of their gold (min) to every paying hit at its best roll (max). A hit pays 1 to the mine's
/// bonus (notes/harvest-model.md), at most the mine's bounce limit (harvest.rs Effect::Mine, 100 when unset).
/// Returns (average, min, max, mines).
pub fn gold_range(gd: &GameData, town: &Town) -> (f64, f64, f64, usize) {
    let js_round = |x: f64| (x + 0.5).floor();
    let runs = town.stats.get("NumBattlesPlayed").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let total = town.total_resources_ever.get("kGold").copied().unwrap_or(0.0);
    let average = if runs > 0.0 { js_round(total / runs) } else { 0.0 };
    let staffed: std::collections::HashSet<i64> =
        town.chars.iter().filter(|c| truthy(&c.unlocked)).filter_map(|c| c.worker_building_id).collect();
    let (mut mean, mut best, mut mines) = (0.0, 0.0, 0usize);
    for b in &town.buildings {
        if b.ty != "kGoldMine" || b.state != "kNormal" || !staffed.contains(&b.id) {
            continue;
        }
        let d = gd.def(&b.ty);
        let bonus = at(&d.bonus_amt, b.upgrade_lvl).unwrap_or(0.0);
        let hits = at(&d.bounce_limit, b.upgrade_lvl).filter(|x| *x != 0.0 && !x.is_nan()).unwrap_or(100.0);
        mean += hits * (1.0 + bonus) / 2.0;
        best += hits * bonus;
        mines += 1;
    }
    if mines == 0 {
        return (average, 0.0, (2.0 * average).max(1.0), 0);
    }
    let min = js_round((average - mean).max(0.0));
    (average, min, js_round(min + best).max(average + 1.0), mines)
}

#[cfg(test)]
mod plan_buy_tests {
    use super::*;

    fn m(v: [f64; 4]) -> IndexMap<String, f64> {
        PLAN_RES.iter().zip(v).map(|(r, x)| (r.to_string(), x)).collect()
    }

    /// His live save of 5 Dec 13:31 in round numbers: the plan's demand, his stock, his income an hour (gold with runs).
    fn live() -> (IndexMap<String, f64>, IndexMap<String, f64>, IndexMap<String, f64>) {
        (m([236800.0, 56730.0, 36615.0, 36915.0]), m([323638.0, 8676.0, 6473.0, 16415.0]), m([31947.75, 760.0, 248.94, 1902.5]))
    }

    /// The Market's ceiling (market_bounds): V[gold] raised to the most any resource is worth per gold of its buy price.
    fn bounded(lam: &IndexMap<String, f64>, lvl: i64) -> Values {
        let mut v: Values = lam.iter().map(|(k, x)| (k.clone(), *x)).collect();
        market_bounds(&mut v, Some(lvl), &IndexMap::new());
        v
    }

    #[test]
    fn buy_prices_are_get_buy_cost() {
        assert_eq!(plan_buy_prices(Some(3)), m([0.0, 18.0, 45.0, 180.0]).into_iter().filter(|(k, _)| k != "kGold").collect::<IndexMap<String, f64>>());
        assert!(plan_buy_prices(None).is_empty());
    }

    #[test]
    fn gold_buying_wood_lowers_its_hours_short() {
        let (d, s, i) = live();
        let (t0, h0) = plan_hours(&d, &s, &i, None);
        let (t1, h1, pooled) = plan_hours_buy(&d, &s, &i, None, &plan_buy_prices(Some(3)));
        // wood alone: (36,615 - 6,473) / 248.94 = 121 h; gold (its 86,838 spare + 31,948/h) buys the rest at 45
        assert!((h0["kWood"] - 121.08).abs() < 0.1, "{}", h0["kWood"]);
        assert_eq!(t0, h0["kWood"]);
        assert!(h1["kWood"] < 0.5 * h0["kWood"], "wood {} -> {}", h0["kWood"], h1["kWood"]);
        assert!(pooled.contains(&"kWood".to_string()));
        // the plan is done when gold has bought what wood and wheat lack: everything short at T* costs no more than
        // gold's spare at T*, and a little earlier it costs more
        let buy = plan_buy_prices(Some(3));
        let short = |t: f64| -> f64 {
            ["kWheat", "kWood", "kStone"].iter().map(|r| buy[*r] * (d[*r] - s[*r] - i[*r] * t).max(0.0)).sum::<f64>() - (i["kGold"] * t - (d["kGold"] - s["kGold"]))
        };
        assert!(short(t1) <= 1e-3 && short(t1 * 0.99) > 0.0, "T* {t1}");
        assert_eq!(h1["kGold"], t1);
        // stone's own income covers it long before: its hours are its own
        assert_eq!(h1["kStone"], h0["kStone"]);
        // no Market: as before
        assert_eq!(plan_hours_buy(&d, &s, &i, None, &IndexMap::new()).1, h0);
    }

    #[test]
    fn the_ceiling_holds() {
        let (d, s, i) = live();
        let buy = plan_buy_prices(Some(3));
        let (pv, _) = plan_values(&d, &s, &i, 4.0, &buy);
        let v = bounded(&pv.unwrap().0, 3);
        for r in ["kWheat", "kWood", "kStone"] {
            assert!(v[r] / v["kGold"] <= buy[r] + 1e-9, "{r}: {} gold a unit, buys for {}", v[r] / v["kGold"], buy[r]);
        }
        // wood is bought at the end of the plan: one more unit saves exactly its price in gold
        assert!((v["kWood"] / v["kGold"] - 45.0).abs() < 1e-9);
        // without the Market in the hours, wood's weight / its own income would put it far above 45: the ceiling cut it
        let (pv0, _) = plan_values(&d, &s, &i, 4.0, &IndexMap::new());
        let l0 = pv0.unwrap().0;
        assert!(l0["kWood"] / l0["kGold"].max(1e-300) > 45.0);
    }

    #[test]
    fn the_market_never_sells_what_the_plan_buys_back() {
        // 5 Dec ~13:00: 18,375 wheat in stock, the Market box said "sell 10,000 at 4"; the plan buys wheat with gold at 18
        let (d, mut s, i) = live();
        s.insert("kWheat".into(), 18375.0);
        let buy = plan_buy_prices(Some(3));
        assert!(plan_hours_buy(&d, &s, &i, None, &buy).2.contains(&"kWheat".to_string()));
        assert_eq!(plan_sell_surplus(&d, &s, &i, &buy, "kWheat", 4.0), 0.0);
        assert_eq!(plan_sell_surplus(&d, &s, &i, &buy, "kWood", 9.0), 0.0);
    }

    #[test]
    fn stone_sells_only_what_its_income_replaces_by_the_plans_end() {
        // stone's own income makes what the plan needs long before the plan ends: its whole stock is surplus
        let (d, s, i) = live();
        let buy = plan_buy_prices(Some(3));
        assert_eq!(plan_sell_surplus(&d, &s, &i, &buy, "kStone", 40.0), s["kStone"]);
        // 900 stone/h (its own hours 23 h, the plan 31 h): only part of it; selling that much leaves the plan's end no later, and selling more
        // makes it later (gold then buys stone back at 180)
        let mut i2 = i.clone();
        i2.insert("kStone".into(), 900.0);
        let q = plan_sell_surplus(&d, &s, &i2, &buy, "kStone", 40.0);
        assert!(q > 0.0 && q < s["kStone"], "surplus {q}");
        let t_after = |q: f64| {
            let mut s2 = s.clone();
            *s2.get_mut("kStone").unwrap() -= q;
            *s2.get_mut("kGold").unwrap() += 40.0 * q;
            plan_hours_buy(&d, &s2, &i2, None, &buy).0
        };
        assert!(t_after(q) <= t_after(0.0) + 1e-6, "{} -> {}", t_after(0.0), t_after(q));
        assert!(t_after(q + 2000.0) > t_after(q) + 1e-6);
    }

    #[test]
    fn a_met_plan_sells_the_stock_past_its_demand() {
        let (d, _, i) = live();
        let s = m([300000.0, 60000.0, 40000.0, 40000.0]);
        let buy = plan_buy_prices(Some(3));
        assert_eq!(plan_hours_buy(&d, &s, &i, None, &buy).0, 0.0);
        assert_eq!(plan_sell_surplus(&d, &s, &i, &buy, "kWheat", 4.0), 60000.0 - 56730.0);
    }

    #[test]
    fn wood_value_falls_as_wood_stops_being_short() {
        // more wood income (the town after more Forests): wood's worth in gold never rises, and once its own income
        // covers it before gold would have to buy it, it leaves the pool and falls below the Market price
        let (d, s, mut i) = live();
        let buy = plan_buy_prices(Some(3));
        let mut last = f64::INFINITY;
        let mut left_pool = false;
        for k in 0..40 {
            i.insert("kWood".into(), 248.94 + 50.0 * k as f64);
            let (pv, _) = plan_values(&d, &s, &i, 4.0, &buy);
            let v = bounded(&pv.unwrap().0, 3);
            let x = v["kWood"] / v["kGold"];
            assert!(x <= last + 1e-9, "wood income {}: {} after {}", i["kWood"], x, last);
            last = x;
            left_pool |= x < 45.0 - 1e-6;
        }
        assert!(left_pool, "wood still at the Market price with {} wood/h", i["kWood"]);
    }
}
