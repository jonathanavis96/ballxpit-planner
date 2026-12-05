//! Who to play next: every character ranked by what its next unlock adds to the town, per XP it takes to get there.
//!
//! A run's XP goes to the character played (kills), about the same for anyone, so the best character to play is the one
//! whose next unlock is worth most per XP. Each character's next unlocks (the game's levels, notes/game-data.md):
//! - a harvest upgrade at its harvest-upgrade levels (stored 2, 5, 9 for most): the level-up page
//!   (GameCharInfoUI._SwitchPage) lists every type 0..20 the character can take (CharMetaInst.CanAddHarvestUpgrade, the
//!   same rule as a re-roll's pick: buynext/reroll.rs pool, once-only types it holds left out), shuffles them with a
//!   System.Random seeded by CharMetaInst.GetSeed(level) and shows the first LEVEL_UP_OFFERS (its HarvestBtns). The seed
//!   is the game's, not modelled here, so any LEVEL_UP_OFFERS of them count as equally likely. Its worth is the expected
//!   best of them: every type scored added once, then E[max of LEVEL_UP_OFFERS drawn];
//! - its house's ability, on at stored level 3 and stronger at 6 and 8, where the house stands built: scored as Buy
//!   next's "level" row scores it (buynext.rs score_level: the resident at the level, the house's UpgradeLvl with it).
//!
//! Every score is Buy next's check at the save's values, on the town's own layout and launch, as the re-roll advice
//! scores (buynext/reroll.rs Scorer). Two targets per character: its next unlock, and its next house tier when that comes
//! later (with the upgrades picked on the way); the better value per XP ranks it. Characters whose next unlocks add
//! nothing the score sees come after, nearest unlock first; those with nothing left to unlock come last.

use super::reroll::{pool, Scorer, ONCE};
use super::{apply_layout, fit_grid, fit_launch, par_map, BuyNextOpts, Fixed};
use crate::decode::default_launch;
use crate::economy::{tier_of, HOUSE_TIER_LVLS};
use crate::gamedata::{at, Aura, GameData};
use crate::geometry::{in_range, town_from_save};
use crate::sim::full_launch;
use crate::town::{truthy, Town};
use serde::{Deserialize, Serialize};
use std::sync::Arc;

/// A gain below this share of the town's score counts as nothing (as the re-roll advice's MIN_GAIN_PCT).
pub const MIN_GAIN_PCT: f64 = 0.1;
/// Harvest upgrades a level-up offers (the wiki's "choose 1 of 2, character-specific offers", notes/research.md; the
/// character-specific part is the seeded shuffle, GameCharInfoUI._SwitchPage: the candidates are CanAddHarvestUpgrade's,
/// as a re-roll's). Its HarvestBtns count could not be read from the scene (UnityPy stops before it).
pub const LEVEL_UP_OFFERS: usize = 2;
/// Harvest-upgrade levels when the game data has none for a character (stored levels).
const DEFAULT_UPGRADE_LVLS: [i64; 3] = [2, 5, 9];

#[derive(Clone, Debug, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Unlock {
    /// the level the game shows (stored + 1)
    pub shown: i64,
    /// harvest-upgrade picks it brings (on the way included)
    pub upgrades: usize,
    /// the house's ability tier it brings (1 = switches on), when its house stands built
    pub house_tier: Option<i64>,
    /// the house's type when the character has one (built or not)
    pub house: Option<String>,
    pub xp_left: f64,
    /// the bonus XP share this character's runs earn (run_xp_bonus: its house in a Veteran's Hut's range): its runs reach
    /// the unlock after xp_left / (1 + this) XP of play, which the ranking uses
    #[serde(default)]
    pub xp_bonus: f64,
    /// what it adds to the town's check value (per hour), expected for the upgrade picks
    pub gain_h: f64,
    pub gain_pct: f64,
    /// of gain_h, the gold an hour its house adds during runs (runs::run_house_gold: the Laboratory's a completed
    /// level, the Sheriff's Office's a N kills, the Mausoleum's a death), in gold
    #[serde(default)]
    pub run_gold_h: f64,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct PlayRow {
    pub char: String,
    pub name: String,
    /// 1 = play this one next
    pub rank: usize,
    /// "value": its unlock adds to the town; "later": nothing the score sees yet; "done": nothing left to unlock
    pub tier: String,
    /// the unlock it is ranked by (None when nothing is left)
    pub target: Option<Unlock>,
    /// gain per 1000 XP (the ranking key of the "value" tier)
    pub per_kxp: f64,
    pub scores: usize,
    /// whether the character goes out on the town's harvest (harvest::crew_from_save: in the workers' order, idle or at
    /// work, not the False Messiah): its harvest upgrades act only then
    #[serde(default = "yes")]
    pub harvests: bool,
}

fn yes() -> bool {
    true
}

#[derive(Clone, Debug, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct PlayOut {
    pub aim: String,
    pub base: f64,
    pub rows: Vec<PlayRow>,
    pub ms: f64,
    /// launches each score is the best of (1: today's launch; more in helper aim: fit_grid, a re-plan's launch fit)
    pub fit: usize,
    /// the save's run statistics the per-run house gold is valued with
    pub runs: crate::runs::RunStats,
}

/// XP from stored level `lvl` with `cur` XP to stored level `to` (the game's table; None past its end).
pub fn xp_to(table: &[f64], lvl: i64, cur: f64, to: i64) -> Option<f64> {
    let mut need = -cur;
    for l in lvl..to {
        need += *table.get(l as usize)?;
    }
    Some(need.max(0.0))
}

/// The share of bonus XP a run of `char_ty` earns from a house XP aura (the Veteran's Hut), as the game applies it:
/// UpgradeMgr.CalculateStats (VA 0x1804EB213..0x1804EB36A) takes the first Veteran's Hut
/// (BuildingMgr.BuildingsByType[kVeteranHut][0]) and the played character's house (the first of its type) and, when
/// VeteranHut.IsInRange(house), adds GetStatBonusAmt / 100 to UpgradeMgr.BonusCharXP; GameOverUI.CalculateXPEarned
/// multiplies the run's XP by 1 + BonusCharXP. IsInRange has no self check, so The Embedded, who lives in the Hut, gets
/// it too. The bonus is the resident's ability tier's (0 until it is on), as the economy model reads it.
pub fn run_xp_bonus(gd: &GameData, town: &Town, char_ty: &str) -> f64 {
    let Some(house) = gd.characters.get(char_ty).and_then(|d| d.house.clone()).filter(|h| !h.is_empty()) else { return 0.0 };
    let l = town_from_save(town, &[]);
    let Some(hb) = l.iter().find(|b| b.ty == house) else { return 0.0 };
    let mut out = 0.0;
    for t in gd.buildings.keys() {
        if gd.roles(t).aura != Some(Aura::House) {
            continue;
        }
        let Some(hut) = l.iter().find(|b| &b.ty == t) else { continue };
        let resident = gd.def(t).houses_char.clone().unwrap_or_default();
        let lvl = town.chars.iter().find(|c| c.ty == resident && truthy(&c.unlocked)).and_then(|c| c.lvl);
        let tier = tier_of(lvl);
        if tier >= 1 && in_range(gd, hut, hb) {
            out += at(&gd.def(t).bonus_amt, tier - 1).unwrap_or(0.0) / 100.0;
        }
    }
    out
}

/// NG+ level of the level the save last played (`LastLevel`'s `LevelData[].NGPlusLvl`; 0 when the save does not say).
pub fn last_ng_plus(town: &Town) -> i64 {
    let last = town.raw.get("last_level").and_then(|v| v.as_str());
    town.raw
        .get("level_data")
        .and_then(|v| v.as_array())
        .and_then(|a| a.iter().find(|l| l.get("level").and_then(|x| x.as_str()) == last))
        .and_then(|l| l.get("NGPlusLvl"))
        .and_then(|x| x.as_i64())
        .unwrap_or(0)
}

/// The share of extra XP of play run_xp_bonus brings: GameOverUI.CalculateXPEarned pays kills x ((1 + BonusCharXP) x
/// XPMult + 2 x CurNGPlusLvl), so the bonus scales only the XPMult term. At NG+ 0 (the level the save last played) the
/// share is the bonus itself; at NG+ it is bonus x XPMult / (XPMult + 2 x NG+), and the levels' XPMult is not
/// extracted, so it counts as none there rather than overstated.
pub fn play_xp_bonus(gd: &GameData, town: &Town, char_ty: &str) -> f64 {
    if last_ng_plus(town) > 0 {
        return 0.0;
    }
    run_xp_bonus(gd, town, char_ty)
}

/// E[max] of `k` different items drawn at random from `gains` (any k equally likely); all of them when there are no more
/// than k: the i-th best (from 0) is the best of a draw in C(m-1-i, k-1) of the C(m, k) draws.
pub fn best_of(gains: &[f64], k: usize) -> f64 {
    let m = gains.len();
    if m == 0 || k == 0 {
        return 0.0;
    }
    let mut g = gains.to_vec();
    g.sort_by(|a, b| b.total_cmp(a));
    if m <= k {
        return g[0];
    }
    let choose = |n: usize, r: usize| -> f64 { (0..r).fold(1.0, |acc, i| acc * (n - i) as f64 / (i + 1) as f64) };
    let all = choose(m, k);
    g.iter().enumerate().take(m - k + 1).map(|(i, v)| v * choose(m - 1 - i, k - 1)).sum::<f64>() / all
}

/// Characters ranked by their next unlock's worth per XP (opts: Buy next's; layout and launch as the page has them).
/// `only`: score these characters alone (the site splits them over its workers; it ranks the merged rows with `rank`).
pub fn play_order(gd: Arc<GameData>, town: &Town, opts: &BuyNextOpts, only: Option<&[String]>, progress: &mut dyn FnMut(usize, usize, &str)) -> PlayOut {
    let t0 = crate::search::now_ms();
    let f = Fixed::new(gd.clone(), town, opts);
    let mut t = match &opts.layout {
        Some(l) => apply_layout(&gd, town, l),
        None => town.clone(),
    };
    if opts.launch.is_some() {
        t.last_harvest = opts.launch.clone();
    }
    let launch = fit_launch(&t, &full_launch(&t, &t.last_harvest.clone().unwrap_or_else(default_launch)));
    let base = Arc::new(t);
    // helper aim: one exact harvest a score is chaotic (a small change moves its paths, so most upgrades score about 0
    // or below on today's launch); every score is then the best of the launch grid a re-plan chooses among (fit_grid),
    // the town's own as well, so an unlock's worth is what a re-plan makes of it. Hand aim: the check's spread of
    // harvests on today's launch, as before.
    let fit = Scorer::one_run(&f);
    let grid: Vec<crate::town::Launch> = if fit { fit_grid(&f, &base, &launch) } else { vec![launch.clone()] };
    // (a grid of one is still the fitted launch, which may not be today's: the red-preview check can leave one)
    let score_of = |s: &mut Scorer, t: Town| -> f64 {
        if fit {
            s.score_fit(t, &grid).0
        } else {
            s.score(t).0
        }
    };
    let b0 = score_of(&mut Scorer::new(&f, &base, &launch), base.as_ref().clone());
    let rs = crate::runs::run_stats(&base);
    let gold0 = crate::runs::run_house_gold_h(&gd, &base, &rs);
    let pl = pool(&gd, &base);
    let raw_chars = base.raw.get("chars").and_then(|c| c.as_array()).cloned().unwrap_or_default();
    let cur_xp = |ty: &str| {
        raw_chars
            .iter()
            .find(|c| c.get("type").and_then(|x| x.as_str()) == Some(ty))
            .and_then(|c| c.get("cur_xp"))
            .and_then(|x| x.as_f64())
            .unwrap_or(0.0)
    };
    let who: Vec<usize> = base
        .chars
        .iter()
        .enumerate()
        .filter(|(_, c)| truthy(&c.unlocked) && gd.characters.get(&c.ty).and_then(|d| d.in_game).unwrap_or(false))
        .filter(|(_, c)| only.map(|o| o.contains(&c.ty)).unwrap_or(true))
        .map(|(i, _)| i)
        .collect();
    // who goes out on a harvest: the crew, and a Gatherer's Hut's worker (its own runs, harvest upgrades and all)
    let mut crew: Vec<String> = crate::harvest::crew_from_save(&base, &[], None).into_iter().map(|w| w.ch).collect();
    for c in &base.chars {
        let wb = c.worker_building_id.and_then(|id| base.buildings.iter().find(|b| b.id == id));
        if c.state_is("kWorking") && wb.is_some_and(|b| b.ty == crate::gatherer::HUT) {
            crew.push(c.ty.clone());
        }
    }
    let pct_of = |g: f64| if b0.abs() > 0.0 { 100.0 * g / b0.abs() } else { 0.0 };
    let total = who.len();
    let mut rows = Vec::with_capacity(total);
    for (k, &ci) in who.iter().enumerate() {
        let c = &base.chars[ci];
        let name = c.name.clone().unwrap_or_else(|| c.ty.trim_start_matches('k').to_string());
        progress(k, total, &name);
        let d = gd.characters.get(&c.ty);
        let table: Vec<f64> = d.and_then(|d| d.xp_to_next.clone()).unwrap_or_default();
        let up_lvls: Vec<i64> = d.and_then(|d| d.harvest_upgrade_levels.clone()).unwrap_or_else(|| DEFAULT_UPGRADE_LVLS.to_vec());
        let lvl = c.lvl.unwrap_or(0.0) as i64;
        let xp = cur_xp(&c.ty);
        let house = d.and_then(|d| d.house.clone()).filter(|h| !h.is_empty());
        let xp_bonus = play_xp_bonus(&gd, &base, &c.ty);
        let built = house.as_ref().and_then(|h| base.buildings.iter().find(|b| &b.ty == h && b.state == "kNormal")).map(|b| b.id);
        let max_lvl = gd.rules.max_char_level - 1;
        let next_up = up_lvls.iter().copied().filter(|l| *l > lvl).min();
        let next_tier = house.as_ref().and_then(|_| HOUSE_TIER_LVLS.iter().map(|l| *l as i64).find(|l| *l > lvl));
        let m1 = [next_up, next_tier].into_iter().flatten().filter(|l| *l <= max_lvl).min();
        let Some(m1) = m1 else {
            rows.push(PlayRow { char: c.ty.clone(), name, rank: 0, tier: "done".into(), target: None, per_kxp: 0.0, scores: 0, harvests: crew.contains(&c.ty) });
            continue;
        };
        let mut scores = 0usize;
        // the expected worth of one harvest-upgrade pick: each type it can take scored added once
        let mut up_gain = 0.0;
        if up_lvls.iter().any(|l| *l > lvl && *l <= next_tier.unwrap_or(m1).max(m1)) {
            let cand: Vec<&str> = pl.iter().copied().filter(|ty| !(ONCE.contains(ty) && c.upg(ty) > 0.0)).collect();
            scores += cand.len() * grid.len();
            let per = cand.len().div_ceil(threads().clamp(1, cand.len().max(1))).max(1);
            let chunks: Vec<&[&str]> = cand.chunks(per).collect();
            let gains: Vec<f64> = par_map(chunks, |ch| {
                let mut s = Scorer::new(&f, &base, &launch);
                ch.iter()
                    .map(|ty| {
                        let mut t = base.as_ref().clone();
                        *t.chars[ci].harvest_upgrades.entry(ty.to_string()).or_insert(0.0) += 1.0;
                        score_of(&mut s, t) - b0
                    })
                    .collect::<Vec<_>>()
            })
            .into_iter()
            .flatten()
            .collect();
            up_gain = best_of(&gains, LEVEL_UP_OFFERS);
        }
        // the house's next tier at level `to`, its house built: the resident at that level, the house's UpgradeLvl with it
        let mut house_gold = std::collections::HashMap::new();
        let mut house_gain = |to: i64| -> f64 {
            let Some(hid) = built else { return 0.0 };
            let mut t = base.as_ref().clone();
            t.chars[ci].lvl = Some(to as f64);
            let tier = tier_of(Some(to as f64));
            if let Some(hb) = t.buildings.iter_mut().find(|b| b.id == hid) {
                hb.upgrade_lvl = hb.upgrade_lvl.max(tier - 1);
            }
            scores += grid.len();
            house_gold.insert(to, crate::runs::run_house_gold_h(&gd, &t, &rs) - gold0);
            let ta = Arc::new(t);
            score_of(&mut Scorer::new(&f, &ta, &launch), ta.as_ref().clone()) - b0
        };
        let ups_to = |to: i64| up_lvls.iter().filter(|l| **l > lvl && **l <= to).count();
        let unlock_at = |to: i64, gain: f64| -> Option<Unlock> {
            let left = xp_to(&table, lvl, xp, to)?;
            let tier = if built.is_some() && HOUSE_TIER_LVLS.iter().any(|l| *l as i64 == to) { Some(tier_of(Some(to as f64))) } else { None };
            Some(Unlock { shown: to + 1, upgrades: ups_to(to), house_tier: tier, house: house.clone(), xp_left: left, xp_bonus, gain_h: gain, gain_pct: pct_of(gain), run_gold_h: 0.0 })
        };
        let g1 = ups_to(m1) as f64 * up_gain + if next_tier == Some(m1) { house_gain(m1) } else { 0.0 };
        let mut best = unlock_at(m1, g1);
        if let (Some(nt), Some(_)) = (next_tier, built) {
            if nt > m1 && nt <= max_lvl {
                let g2 = ups_to(nt) as f64 * up_gain + house_gain(nt);
                if let Some(u2) = unlock_at(nt, g2) {
                    let per = |u: &Unlock| u.gain_h / play_xp(u);
                    if best.as_ref().map(|b| per(&u2) > per(b)).unwrap_or(true) {
                        best = Some(u2);
                    }
                }
            }
        }
        if let Some(u) = best.as_mut().filter(|u| u.house_tier.is_some()) {
            u.run_gold_h = house_gold.get(&(u.shown - 1)).copied().unwrap_or(0.0);
        }
        let (tier, per_kxp) = match &best {
            Some(u) if u.gain_pct >= MIN_GAIN_PCT => ("value", 1000.0 * u.gain_h / play_xp(u)),
            Some(_) => ("later", 0.0),
            None => ("done", 0.0),
        };
        rows.push(PlayRow { char: c.ty.clone(), name, rank: 0, tier: tier.into(), target: best, per_kxp, scores, harvests: crew.contains(&c.ty) });
    }
    progress(total, total, "");
    rank(&mut rows);
    PlayOut { aim: opts.aim.as_str().into(), base: b0, rows, ms: crate::search::now_ms() - t0, fit: grid.len(), runs: rs }
}

/// XP of play (the runs' XP before their bonus) an unlock takes: xp_left / (1 + xp_bonus), at least 1.
pub fn play_xp(u: &Unlock) -> f64 {
    (u.xp_left / (1.0 + u.xp_bonus.max(0.0))).max(1.0)
}

/// The order: worth per XP first (most first), then the unlocks the score does not see yet (nearest first), then the
/// characters with nothing left; ties by name. Numbers the rows from 1. The site calls it again on merged rows.
pub fn rank(rows: &mut [PlayRow]) {
    let tier = |r: &PlayRow| match r.tier.as_str() {
        "value" => 0,
        "later" => 1,
        _ => 2,
    };
    let left = |r: &PlayRow| r.target.as_ref().map(play_xp).unwrap_or(f64::INFINITY);
    rows.sort_by(|a, b| {
        tier(a)
            .cmp(&tier(b))
            .then(b.per_kxp.total_cmp(&a.per_kxp))
            .then(left(a).total_cmp(&left(b)))
            .then(a.name.cmp(&b.name))
    });
    for (i, r) in rows.iter_mut().enumerate() {
        r.rank = i + 1;
    }
}

fn threads() -> usize {
    #[cfg(feature = "parallel")]
    {
        rayon::current_num_threads()
    }
    #[cfg(not(feature = "parallel"))]
    {
        1
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn repo(p: &str) -> String {
        std::fs::read_to_string(format!("{}/../../{}", env!("CARGO_MANIFEST_DIR"), p)).unwrap()
    }

    #[test]
    fn best_of_is_the_expected_best_offer() {
        assert_eq!(best_of(&[], 2), 0.0);
        assert_eq!(best_of(&[3.0], 2), 3.0);
        assert_eq!(best_of(&[1.0, 5.0], 2), 5.0);
        // pairs of {0, 1, 2}: (0,1)->1, (0,2)->2, (1,2)->2: 5/3
        assert!((best_of(&[0.0, 2.0, 1.0], 2) - 5.0 / 3.0).abs() < 1e-12);
        // one offer: the mean; three of {0, 1, 2, 3}: 3 in 3 of 4 draws, else 2: 11/4
        assert!((best_of(&[0.0, 2.0, 1.0], 1) - 1.0).abs() < 1e-12);
        assert!((best_of(&[0.0, 3.0, 1.0, 2.0], 3) - 11.0 / 4.0).abs() < 1e-12);
    }

    #[test]
    fn xp_to_sums_the_table() {
        let t = [400.0, 457.0, 615.0];
        assert_eq!(xp_to(&t, 0, 100.0, 2), Some(757.0));
        assert_eq!(xp_to(&t, 1, 0.0, 1), Some(0.0));
        assert_eq!(xp_to(&t, 2, 0.0, 4), None);
    }

    #[test]
    fn veteran_hut_bonus_as_the_game_applies_it() {
        // demo town: Veteran's Hut at (12,4) upright, The Embedded at stored level 4 (tier 1: +20 %)
        let gd = GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap();
        let mut town = Town::from_value(serde_json::from_str(&repo("data/fixtures/bench/demo.json")).unwrap()).unwrap();
        // The Embedded lives in the Hut: IsInRange has no self check, so its runs get the bonus too
        assert!((run_xp_bonus(&gd, &town, "kEmbedded") - 0.20).abs() < 1e-12);
        // a house moved next to the Hut gets it; far away it does not
        let other = town.buildings.iter().position(|b| b.ty != "kVeteranHut" && gd.def(&b.ty).cat.as_deref() == Some("kHousing") && gd.def(&b.ty).houses_char.is_some()).unwrap();
        let resident = gd.def(&town.buildings[other].ty).houses_char.clone().unwrap();
        let hut = town.buildings.iter().find(|b| b.ty == "kVeteranHut").map(|b| (b.x, b.y)).unwrap();
        (town.buildings[other].x, town.buildings[other].y) = (hut.0 + 1, hut.1);
        assert!((run_xp_bonus(&gd, &town, &resident) - 0.20).abs() < 1e-12);
        (town.buildings[other].x, town.buildings[other].y) = (hut.0 + 20, hut.1 + 20);
        assert_eq!(run_xp_bonus(&gd, &town, &resident), 0.0);
        // the ability is off below stored level 3: no bonus for anyone
        let e = town.chars.iter().position(|c| c.ty == "kEmbedded").unwrap();
        town.chars[e].lvl = Some(2.0);
        assert_eq!(run_xp_bonus(&gd, &town, "kEmbedded"), 0.0);
        // at NG+ the bonus scales only part of a run's XP (XPMult not extracted): counted as none
        town.chars[e].lvl = Some(4.0);
        assert!((play_xp_bonus(&gd, &town, "kEmbedded") - 0.20).abs() < 1e-12);
        let last = town.raw.get("last_level").and_then(|v| v.as_str()).unwrap_or("kGraveyard").to_string();
        let raw = Arc::make_mut(&mut town.raw).as_object_mut().unwrap();
        raw.insert("last_level".into(), serde_json::json!(last));
        raw.insert("level_data".into(), serde_json::json!([{"level": last, "NGPlusLvl": 1}]));
        assert_eq!(last_ng_plus(&town), 1);
        assert_eq!(play_xp_bonus(&gd, &town, "kEmbedded"), 0.0);
        assert!((run_xp_bonus(&gd, &town, "kEmbedded") - 0.20).abs() < 1e-12);
        // the ranking counts XP of play: 1000 XP left at +25 % is 800 runs' XP
        let u = Unlock { shown: 5, upgrades: 0, house_tier: None, house: None, xp_left: 1000.0, xp_bonus: 0.25, gain_h: 1.0, gain_pct: 1.0, run_gold_h: 0.0 };
        assert!((play_xp(&u) - 800.0).abs() < 1e-9);
    }

    #[test]
    fn demo_town_is_ranked() {
        // the demo town: every playable character gets one row, numbered 1..n, worth per XP first; a character the
        // score sees an unlock for has a positive gain and the XP to reach it from the save's XP
        use crate::harvest::AimMode;
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let town = Town::from_value(serde_json::from_str(&repo("data/fixtures/bench/demo.json")).unwrap()).unwrap();
        let opts = BuyNextOpts { aim: AimMode::Scripted, harvests_per_hour: 2.0, fast: true, dead_penalty: Some(0.0), ..Default::default() };
        let out = play_order(gd.clone(), &town, &opts, None, &mut |_, _, _| {});
        let n = town.chars.iter().filter(|c| truthy(&c.unlocked) && gd.characters.get(&c.ty).and_then(|d| d.in_game).unwrap_or(false)).count();
        assert_eq!(out.rows.len(), n);
        assert_eq!(out.rows.iter().map(|r| r.rank).collect::<Vec<_>>(), (1..=n).collect::<Vec<_>>());
        let first_later = out.rows.iter().position(|r| r.tier != "value").unwrap_or(n);
        assert!(out.rows[..first_later].iter().all(|r| r.tier == "value"));
        assert!(out.rows[first_later..].iter().all(|r| r.tier != "value"));
        assert!(out.rows.windows(2).take(first_later.saturating_sub(1)).all(|w| w[0].per_kxp >= w[1].per_kxp));
        for r in &out.rows {
            if r.tier == "value" {
                let u = r.target.as_ref().unwrap();
                assert!(u.gain_h > 0.0 && u.xp_left >= 0.0, "{}: {:?}", r.name, u);
            }
        }
        // split over two calls and ranked again, the same order (the site's workers)
        let names: Vec<String> = out.rows.iter().map(|r| r.char.clone()).collect();
        let (a, b) = names.split_at(n / 2);
        let mut merged = play_order(gd.clone(), &town, &opts, Some(a), &mut |_, _, _| {}).rows;
        merged.extend(play_order(gd, &town, &opts, Some(b), &mut |_, _, _| {}).rows);
        rank(&mut merged);
        assert_eq!(merged.iter().map(|r| r.char.clone()).collect::<Vec<_>>(), names);
    }

    #[test]
    fn a_row_says_whether_its_character_goes_out_on_the_harvest() {
        // the crew (harvest::crew_from_save): in the workers' order, idle or at work; taken out of the order, it is not
        use crate::harvest::AimMode;
        let gd = Arc::new(GameData::from_json_str(&repo("web/app/src/data/gamedata.json")).unwrap());
        let mut town = Town::from_value(serde_json::from_str(&repo("data/fixtures/bench/demo.json")).unwrap()).unwrap();
        let opts = BuyNextOpts { aim: AimMode::Human, harvests_per_hour: 2.0, fast: true, dead_penalty: Some(0.0), ..Default::default() };
        let crew: Vec<String> = crate::harvest::crew_from_save(&town, &[], None).into_iter().map(|w| w.ch).collect();
        let who = crew.first().cloned().expect("the demo town has a crew");
        let only = [who.clone()];
        let row = |t: &Town| play_order(gd.clone(), t, &opts, Some(&only), &mut |_, _, _| {}).rows.remove(0);
        assert!(row(&town).harvests);
        town.char_worker_order.retain(|c| c != &who);
        assert!(!row(&town).harvests, "{who} left the workers' order");
    }
}
