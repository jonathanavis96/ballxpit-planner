//! Per-run house abilities: the gold a house pays during a run (pit level), valued per hour of play for the economy's
//! check (Buy next, Who to play next). The harvest never sees them, so before this they scored 0.
//!
//! Read from the game's code (data/raw/cpp2il, 4 Dec):
//! - BuildingMgr.CalculateBonuses sets, for each built house whose resident has its ability (BuildingUtl.HasHousingUpgrade:
//!   the resident at stored level >= 3), from BuildingInst.GetStatBonusAmt = InfoStatBonusAmt[UpgradeLvl] (the house's
//!   UpgradeLvl = its tier - 1):
//!   - Laboratory (kLab, type 91): BonusCompletionGold += amt (100 / 150 / 200 ...);
//!   - Sheriff's Office (kSheriffOffice, 78): NumKillsPerBonusGold = amt (10 / 9 / 8 ...);
//!   - Mausoleum (kMausoleum, 84): BonusDeathGold += amt (50 / 75 / 100 ...);
//!   - BuildingMgr.NumRevives + 1 for a Necromancer (type 22) and for a Staff's Quarters (123, DLC) with its ability.
//! - GameMgr.MarkLevelComplete drops BonusCompletionGold with the level's completion gold (PickupMgr.DropGoldAnywhere):
//!   once per completed level.
//! - GridMgr.KillPiece drops one gold pickup when BattleSaveData.NumKills % NumKillsPerBonusGold == 0: kills / N a run.
//! - Player.Damage calls GridMgr.RunDeathBonus (BonusDeathGold) on every death, before it checks the revives left
//!   (BattleSaveData.NumRevives against BuildingMgr.NumRevives; then GameMgr.LoseGame): a run that ends in a death pays
//!   once per revive and once more.
//!
//! What a run brings is read from the save where it has it (RunStats); the rest is assumed and said so:
//! - kills a run = Stats.NumKills / NumBattlesPlayed (the save's own totals);
//! - levels completed a run = the save's completed runs / its attempts (LvlData: a level's attempts that completed =
//!   its characters with a completion (BestDifficultyByChar >= 1) / characters per attempt (NumAttemptsByChar summed /
//!   NumAttempts), at most its attempts). An estimate: a character completing a level twice counts once;
//! - deaths a run = (1 - that share) x (1 + revives): assumed, every run that completes no level ends in a death (an
//!   abandoned run counted as one), a completed run in none (an endless run after it dies once more, not counted);
//! - every gold pickup is collected.
//!
//! Runs an hour of play = NumBattlesPlayed / (Stats.PlayTime / 3600), the economy's hour (harvests_per_hour is per hour
//! of play); runs a game day = NumBattlesPlayed / CurDay (shown with it).

use crate::gamedata::{at, GameData};
use crate::town::{truthy, Town};
use serde::Serialize;
use serde_json::Value;

/// The houses whose ability pays gold during a run, and what it pays per.
pub const RUN_GOLD_HOUSES: [(&str, RunBasis); 3] =
    [("kLab", RunBasis::Completion), ("kSheriffOffice", RunBasis::Kills), ("kMausoleum", RunBasis::Death)];
/// Buildings that give one revive a battle (BuildingMgr.CalculateBonuses: NumRevives + 1): a Necromancer always, a
/// Staff's Quarters with its resident's ability.
pub const REVIVE_BUILDINGS: [(&str, bool); 2] = [("kNecromancer", false), ("kStaffsQuarters", true)];

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum RunBasis {
    /// amt gold per completed level
    Completion,
    /// 1 gold per amt kills
    Kills,
    /// amt gold per death
    Death,
}

/// What the save says about its runs.
#[derive(Clone, Debug, Default, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RunStats {
    pub runs: f64,
    pub days: f64,
    pub play_h: f64,
    pub kills_per_run: f64,
    /// levels completed a run (an estimate from LvlData)
    pub completed_share: f64,
    /// the LvlData attempts the share is taken over
    pub attempts: f64,
}

impl RunStats {
    /// Runs per hour of play (0 without a play time or a run).
    pub fn runs_per_hour(&self) -> f64 {
        if self.play_h > 0.0 && self.runs > 0.0 {
            self.runs / self.play_h
        } else {
            0.0
        }
    }
    /// Runs per game day (0 before the first day).
    pub fn runs_per_day(&self) -> f64 {
        if self.days > 0.0 {
            self.runs / self.days
        } else {
            0.0
        }
    }
}

fn num_list(v: Option<&Value>) -> Vec<f64> {
    let v = match v {
        Some(Value::Object(o)) => o.get("$array").or_else(|| o.get("$items")),
        x => x,
    };
    v.and_then(|x| x.as_array()).map(|a| a.iter().map(|x| x.as_f64().unwrap_or(0.0)).collect()).unwrap_or_default()
}

/// The save's run statistics.
pub fn run_stats(town: &Town) -> RunStats {
    let st = |k: &str| town.stats.get(k).and_then(|v| v.as_f64()).unwrap_or(0.0);
    let runs = st("NumBattlesPlayed");
    let (mut attempts, mut done) = (0.0, 0.0);
    if let Some(levels) = town.raw.get("level_data").and_then(|v| v.as_array()) {
        for l in levels {
            let att = l.get("NumAttempts").and_then(|v| v.as_f64()).unwrap_or(0.0);
            if att <= 0.0 {
                continue;
            }
            let chars = num_list(l.get("BestDifficultyByChar")).iter().filter(|d| **d >= 1.0).count() as f64;
            let per = (num_list(l.get("NumAttemptsByChar")).iter().sum::<f64>() / att).max(1.0);
            attempts += att;
            done += (chars / per).min(att);
        }
    }
    RunStats {
        runs,
        days: town.cur_day.as_f64().unwrap_or(0.0),
        play_h: st("PlayTime") / 3600.0,
        kills_per_run: if runs > 0.0 { st("NumKills") / runs } else { 0.0 },
        completed_share: if attempts > 0.0 { done / attempts } else { 0.0 },
        attempts,
    }
}

/// One house's gold a run.
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RunGoldRow {
    pub house: String,
    pub id: i64,
    pub char: String,
    /// the ability's amount (InfoStatBonusAmt[UpgradeLvl])
    pub amt: f64,
    pub basis: RunBasis,
    pub per_run: f64,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct RunGold {
    pub per_run: f64,
    pub deaths_per_run: f64,
    pub revives: f64,
    pub rows: Vec<RunGoldRow>,
}

/// The resident of house type `t` has its ability (stored level >= 3) in `town`, or None when `t` houses nobody.
fn ability_on(gd: &GameData, town: &Town, t: &str) -> Option<(String, bool)> {
    let ch = gd.bdef(t).and_then(|d| d.houses_char.clone()).filter(|c| !c.is_empty())?;
    let on = town.chars.iter().any(|c| c.ty == ch && truthy(&c.unlocked) && c.lvl.unwrap_or(0.0) >= 3.0);
    Some((ch, on))
}

/// The gold `town`'s houses pay a run, with the save's run statistics `rs` (built houses only, kNormal).
pub fn run_house_gold(gd: &GameData, town: &Town, rs: &RunStats) -> RunGold {
    let mut out = RunGold::default();
    for (t, needs_ability) in REVIVE_BUILDINGS {
        for _ in town.buildings.iter().filter(|b| b.ty == t && b.state == "kNormal") {
            if !needs_ability || ability_on(gd, town, t).map(|(_, on)| on).unwrap_or(false) {
                out.revives += 1.0;
            }
        }
    }
    out.deaths_per_run = (1.0 - rs.completed_share).max(0.0) * (1.0 + out.revives);
    for (t, basis) in RUN_GOLD_HOUSES {
        let Some((ch, on)) = ability_on(gd, town, t) else { continue };
        if !on {
            continue;
        }
        let d = gd.def(t);
        for b in town.buildings.iter().filter(|b| b.ty == t && b.state == "kNormal") {
            let amt = at(&d.bonus_amt, b.upgrade_lvl).unwrap_or(0.0);
            let per_run = match basis {
                RunBasis::Completion => amt * rs.completed_share,
                RunBasis::Kills if amt > 0.0 => rs.kills_per_run / amt,
                RunBasis::Kills => 0.0,
                RunBasis::Death => amt * out.deaths_per_run,
            };
            out.per_run += per_run;
            out.rows.push(RunGoldRow { house: t.into(), id: b.id, char: ch.clone(), amt, basis, per_run });
        }
    }
    out
}

/// Gold an hour of play `town`'s houses pay during runs.
pub fn run_house_gold_h(gd: &GameData, town: &Town, rs: &RunStats) -> f64 {
    run_house_gold(gd, town, rs).per_run * rs.runs_per_hour()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::town::{TownBuilding, TownChar};
    use indexmap::IndexMap;
    use serde_json::json;
    use std::sync::Arc;

    fn gd() -> GameData {
        GameData::from_json_str(&std::fs::read_to_string(format!("{}/../../web/app/src/data/gamedata.json", env!("CARGO_MANIFEST_DIR"))).unwrap())
            .unwrap()
    }

    fn bld(id: i64, t: &str, lvl: i64) -> TownBuilding {
        TownBuilding {
            id,
            ty: t.into(),
            type_is_str: true,
            name: None,
            x: 0,
            y: 0,
            rotation: 0,
            upgrade_lvl: lvl,
            upgrade_pts: None,
            state: "kNormal".into(),
            state_val: json!("kNormal"),
            scaffold_bounces_needed: None,
            held_resources: None,
            cur_task_secs: None,
            worker_char: Value::Null,
            resources_spent: None,
            launcher_aim: None,
            cells: vec![],
        }
    }
    fn ch(t: &str, lvl: f64) -> TownChar {
        TownChar {
            ty: t.into(),
            name: None,
            unlocked: json!(true),
            lvl: Some(lvl),
            num_battles: None,
            state: Value::Null,
            worker_building_id: None,
            harvest_upgrades: IndexMap::new(),
        }
    }
    fn town(buildings: Vec<TownBuilding>, chars: Vec<TownChar>) -> Town {
        let raw = json!({"level_data": [
            // 10 solo attempts, 4 characters completed: 4 completed runs
            {"level": "kGraveyard", "NumAttempts": 10, "NumAttemptsByChar": [6, 4], "BestDifficultyByChar": [1, 1, 1, 1, 0]},
            // 2 attempts in pairs (4 character attempts), 4 characters completed: 2 completed runs
            {"level": "kSnowy", "NumAttempts": 2, "NumAttemptsByChar": {"$array": [2, 2]}, "BestDifficultyByChar": [1, 1, 1, 1]},
            {"level": "kMoon", "NumAttempts": 0}
        ]});
        let stats = json!({"NumBattlesPlayed": 12, "NumKills": 10800, "PlayTime": 36000.0});
        Town {
            raw: Arc::new(raw),
            cur_day: json!(10),
            resources: IndexMap::new(),
            total_resources_ever: IndexMap::new(),
            stats: stats.as_object().unwrap().clone(),
            chunks: vec![],
            buildings,
            chars,
            blueprints: vec![],
            char_worker_order: vec![],
            last_harvest: None,
        }
    }

    #[test]
    fn run_stats_from_the_save() {
        let rs = run_stats(&town(vec![], vec![]));
        assert_eq!(rs.runs, 12.0);
        assert_eq!(rs.kills_per_run, 900.0);
        assert_eq!(rs.attempts, 12.0);
        assert!((rs.completed_share - 0.5).abs() < 1e-12, "{}", rs.completed_share);
        assert!((rs.runs_per_hour() - 1.2).abs() < 1e-12);
        assert!((rs.runs_per_day() - 1.2).abs() < 1e-12);
    }

    #[test]
    fn houses_pay_per_run_only_with_their_ability() {
        let g = gd();
        // Physicist at stored 2: no ability yet; Itchy Finger at 6 (tier 2, UpgradeLvl 1: 1 gold per 9 kills); Shade at 3
        // (tier 1: 50 a death) with a Necromancer's revive
        let t = town(
            vec![bld(1, "kLab", 0), bld(2, "kSheriffOffice", 1), bld(3, "kMausoleum", 0), bld(4, "kNecromancer", 2)],
            vec![ch("kPhysicist", 2.0), ch("kItchyFinger", 6.0), ch("kShade", 3.0)],
        );
        let rs = run_stats(&t);
        let r = run_house_gold(&g, &t, &rs);
        assert_eq!(r.revives, 1.0);
        assert!((r.deaths_per_run - 1.0).abs() < 1e-12); // (1 - 0.5) x 2
        assert_eq!(r.rows.len(), 2, "{:?}", r.rows);
        assert_eq!((r.rows[0].house.as_str(), r.rows[0].amt, r.rows[0].per_run), ("kSheriffOffice", 9.0, 100.0));
        assert_eq!((r.rows[1].house.as_str(), r.rows[1].amt, r.rows[1].per_run), ("kMausoleum", 50.0, 50.0));
        assert!((r.per_run - 150.0).abs() < 1e-9);
        // the Physicist at stored 3 switches the Laboratory on: 100 a completed level x 0.5
        let mut t2 = t.clone();
        t2.chars[0].lvl = Some(3.0);
        let r2 = run_house_gold(&g, &t2, &rs);
        assert!((r2.per_run - 200.0).abs() < 1e-9, "{:?}", r2);
        assert!((run_house_gold_h(&g, &t2, &rs) - 240.0).abs() < 1e-9);
        // and its tier 2 (UpgradeLvl 1) pays 150
        t2.buildings[0].upgrade_lvl = 1;
        assert!((run_house_gold(&g, &t2, &rs).per_run - 225.0).abs() < 1e-9);
        // a scaffold pays nothing
        t2.buildings[0].state = "kScaffold".into();
        assert!((run_house_gold(&g, &t2, &rs).per_run - 150.0).abs() < 1e-9);
    }
}
