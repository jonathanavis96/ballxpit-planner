//! ROUNDS (layout.py run_rounds / rounds_preset / rounds_handover / ROUND_PLAN, 7 Dec; notes/search-rounds.md), now the
//! engine's, so the website's and the helper's search run them by themselves (Director, 8 Dec: the maintainer's ask).
//!
//! A search of LONG_SECONDS or more (helper aim: one exact run with the aim written) runs in two rounds inside its budget.
//! Round 1: the seeds that rebuild the town (zoned, funnel, top block: `rebuilds`) search SHARE of the budget on CLOCK of the
//! harvest clock (it rewards a crew that is fast early and a town cleared early); every other seed searches its whole
//! budget beside both rounds, as it would without rounds. The hand-over: each round-1 search's kept bests and its best get
//! their one exact run on the game's clock and the red-preview check (layout::search with SearchOpts.handover:
//! `handover_of`); the best one the game fires, then the best of another seed, TOP in all (`tops`). Round 2: as many seeds
//! as round 1 had start from those layouts on the game's clock (PLAN), seed numbers SEED_STEP on. The final pick is the
//! usual one (keep::pick_json) over every search's result, both rounds' and the others'.
//!
//! Measured (layout.py, his 7 Dec save, five seeds at 20 minutes): 633,752 against 622,842 for one round (+1.8 %); shorter
//! searches gained nothing, so "auto" runs them from LONG_SECONDS of budget only.

use crate::geometry::{Bld, Tiles};
use crate::onesearch::{Kind, Seed};
use crate::score::{total_score, ScoreCtx};
use crate::town::Launch;
use crate::GameData;
use serde_json::{json, Map, Value};

/// "auto" runs the rounds from this budget (s) on (layout.py ROUNDS_LONG_SECONDS).
pub const LONG_SECONDS: f64 = 1200.0;
/// Round 1's share of the budget, and the share of the harvest clock its rebuild seeds search on (ROUND_PRESETS long).
pub const SHARE: f64 = 0.5;
pub const CLOCK: f64 = 0.5;
/// The hand-over's layouts: the best one, and the best of another seed (ROUND_TOP).
pub const TOP: usize = 2;
/// A round-2 seed's number: its round-1 seed + this (ROUND_SEED).
pub const SEED_STEP: i64 = 1000;
/// Round 2's polish temperatures (layout.py POLISH_TEMP).
pub const POLISH_TEMP: (f64, f64) = (5.0, 0.3);
/// Round 2's starts, seed by seed in turn: (which of the hand-over's layouts, at the polish temperature, the wedge pocket
/// put in). From the leader at the usual temperature gave the best restarts (his save, 28 of them at 12,000 moves: mean
/// 582,654; at low temperature 584,387; with the pocket 572,590), and 2 of 8 picks came from the second line (ROUND_PLAN).
pub const PLAN: [(usize, bool, bool); 8] =
    [(0, false, false), (0, true, false), (1, false, false), (0, false, true), (0, false, false), (1, true, false), (0, true, false), (1, false, true)];

/// The seed kinds that rebuild the town: round 1's seeds.
pub fn rebuilds(k: Kind) -> bool {
    matches!(k, Kind::Zone(_) | Kind::Funnel(_) | Kind::TopFree(_))
}

/// What a search does about rounds: on, and which of its seeds (their places k) relay through both rounds and which search
/// the whole budget beside them; off, and why (every seed then searches as without rounds).
#[derive(Clone, Debug, PartialEq)]
pub struct Plan {
    pub on: bool,
    pub why: String,
    pub relay: Vec<usize>,
    pub cont: Vec<usize>,
}

/// The rounds a search runs (layout.py rounds_preset with ROUNDS "auto"/"long"/"off"). `mode`: "auto" (from LONG_SECONDS of
/// time budget, never with a fixed number of moves), "long" (always, when it can), "off". `one_run`: helper aim's one exact
/// run (the aim written). `skip`: places whose seeds start elsewhere (elite archive starts: never round-1 seeds).
pub fn plan(mode: &str, one_run: bool, seconds: Option<f64>, iters: Option<u64>, planned: bool, seeds: &[Seed], skip: &[usize]) -> Plan {
    let off = |why: &str| Plan { on: false, why: format!("rounds: off ({why})"), relay: vec![], cont: (0..seeds.len()).collect() };
    if mode == "off" {
        return off("switched off");
    }
    if !one_run {
        return off("only in helper aim, scored on one exact run");
    }
    if planned {
        return off("not with planned buildings to place");
    }
    if mode != "long" {
        if iters.is_some_and(|i| i > 0) {
            return off("a fixed number of moves");
        }
        if seconds.unwrap_or(0.0) < LONG_SECONDS {
            return off(&format!("a budget under {:.0} minutes", LONG_SECONDS / 60.0));
        }
    }
    let relay: Vec<usize> = (0..seeds.len()).filter(|k| rebuilds(seeds[*k].kind) && !seeds[*k].hand && !skip.contains(k)).collect();
    if relay.len() < 2 {
        return off("fewer than two seeds rebuild the town");
    }
    let cont: Vec<usize> = (0..seeds.len()).filter(|k| !relay.contains(k)).collect();
    let why = format!(
        "rounds: on ({} of {} searches rebuild the town on {CLOCK} of the harvest clock for {SHARE} of the budget, then as many \
         start again from round 1's two best layouts on the game's clock; the other {} search the whole budget beside them)",
        relay.len(),
        seeds.len(),
        cont.len()
    );
    Plan { on: true, why, relay, cont }
}

/// Round 1's and round 2's shares of a fixed number of moves (layout.py: round(iters * share), Python's half to even).
pub fn iters_split(iters: u64) -> (u64, u64) {
    let it1 = ((iters as f64) * SHARE).round_ties_even().max(1.0) as u64;
    (it1, iters.saturating_sub(it1).max(1))
}

/// A search's hand-over row (SearchOpts.handover): among `cands` (its kept bests, then its best; each layout and launch
/// once), the best one exact run on the game's clock that the game fires (no red aim preview). JSON {"layout": {id: {x,
/// y, rot}}, "launch", "oneRun", "scored"}; None when every candidate is red.
pub fn handover_of(gd: &GameData, ctx: &ScoreCtx, cands: &[(Vec<Bld>, Launch)], tiles: &Tiles, base: &[Bld]) -> Option<Value> {
    let pos = |l: &[Bld]| l.iter().map(|b| (b.id, b.x, b.y, b.rot)).collect::<Vec<_>>();
    let mut seen: Vec<(Vec<(i64, i64, i64, i64)>, &Launch)> = Vec::new();
    let mut best: Option<(f64, &Vec<Bld>, &Launch)> = None;
    let mut scored = 0usize;
    for (l, ln) in cands {
        let key = pos(l);
        if seen.iter().any(|(k, s)| *k == key && *s == ln) {
            continue;
        }
        seen.push((key, ln));
        scored += 1;
        let red = !crate::rules::FirstBounce::new(ctx, l, tiles, None).ok(gd, l, ln);
        if red {
            continue;
        }
        let v = total_score(ctx, l, tiles, base, ln).0;
        if best.as_ref().is_none_or(|(b, _, _)| v > *b) {
            best = Some((v, l, ln));
        }
    }
    let (v, l, ln) = best?;
    Some(json!({"layout": layout_json(l), "launch": ln, "oneRun": v, "scored": scored}))
}

/// A layout as the page's Layout ({id: {x, y, rot}}), the planned buildings left out.
pub fn layout_json(l: &[Bld]) -> Value {
    Value::Object(l.iter().filter(|b| !b.planned).map(|b| (b.id.to_string(), json!({"x": b.x, "y": b.y, "rot": b.rot.rem_euclid(4)}))).collect::<Map<String, Value>>())
}

/// One round-2 search: in round 1's place `k` (its i-th relay seed), seed number `seed`, from a hand-over layout.
#[derive(Clone, Debug)]
pub struct Round2 {
    pub k: usize,
    pub seed: i64,
    pub layout: Value,
    pub launch: Value,
    pub polish: bool,
    pub pocket: bool,
    pub origin: String,
}

/// The hand-over's layouts (layout.py rounds_handover): `rows` are round 1's (seed number, hand-over row) in relay order; the
/// best one exact run first, then the best of each other seed, TOP in all, as (seed, row).
pub fn tops(rows: &[(i64, Option<Value>)]) -> Vec<(i64, Value)> {
    let mut v: Vec<(i64, Value)> = rows.iter().filter_map(|(s, r)| r.clone().map(|r| (*s, r))).collect();
    // (stable: the first seed wins a tie, as Python's sorted)
    v.sort_by(|a, b| {
        let f = |r: &Value| r["oneRun"].as_f64().unwrap_or(f64::NEG_INFINITY);
        f(&b.1).partial_cmp(&f(&a.1)).unwrap_or(std::cmp::Ordering::Equal)
    });
    v.truncate(TOP);
    v
}

/// Round 2's searches (layout.py run_rounds): relay seed i (place k, seed number s) starts from hand-over layout PLAN[i]
/// as seed s + SEED_STEP. Empty when round 1 handed over nothing.
pub fn round2(relay: &[(usize, i64)], tops: &[(i64, Value)]) -> Vec<Round2> {
    if tops.is_empty() {
        return vec![];
    }
    relay
        .iter()
        .enumerate()
        .map(|(i, &(k, s))| {
            let (which, polish, pocket) = PLAN[i % PLAN.len()];
            let (sd1, row) = &tops[which.min(tops.len() - 1)];
            let mut origin = format!("round 2: seed {sd1}'s layout ({:.1})", row["oneRun"].as_f64().unwrap_or(f64::NAN));
            if polish {
                origin += &format!(", at temperature {} down to {}", POLISH_TEMP.0, POLISH_TEMP.1);
            }
            Round2 { k, seed: s + SEED_STEP, layout: row["layout"].clone(), launch: row["launch"].clone(), polish, pocket, origin }
        })
        .collect()
}

/// The hand-over's log line (layout.py's).
pub fn handover_note(n: usize, tops: &[(i64, Value)]) -> String {
    format!(
        "rounds: hand-over: {n} round-1 searches' layouts scored on the one exact run on the game's clock; round 2 starts from {}",
        if tops.is_empty() { "nothing (no layout the game fires)".to_string() } else { tops.iter().map(|(s, r)| format!("seed {s}'s ({:.1})", r["oneRun"].as_f64().unwrap_or(f64::NAN))).collect::<Vec<_>>().join(", ") }
    )
}

/// The page's and the helper's rounds (wasm `roundsPlan`, `roundsNext`; `bxp one-search` runs the same): the request's
/// options patched for each search. plan_json: the request's options (its "rounds": "auto" | "long" | "off", default auto;
/// "budgetSeconds", else "seconds") with the town's seed list `seeds` -> {"on", "why", "relay", "cont", "round1": {k: opts
/// patch}, "share", "iters2"}.
pub fn plan_json(base: &Value, seeds: &[Seed], skip: &[usize]) -> Value {
    let mode = base.get("rounds").and_then(|v| v.as_str()).unwrap_or("auto");
    let one_run = base.get("aim").and_then(|v| v.as_str()) == Some("scripted");
    let planned = base.get("planned").and_then(|p| p.as_array()).is_some_and(|a| !a.is_empty());
    let iters = base.get("iters").and_then(|v| v.as_u64()).filter(|v| *v > 0);
    // the budget asked for (the request's budgetSeconds; else its seconds, the page's own budget): auto goes by it
    let secs = base.get("budgetSeconds").or(base.get("seconds")).and_then(|v| v.as_f64());
    let p = plan(mode, one_run, secs, iters, planned, seeds, skip);
    let mut r1 = Map::new();
    for &k in &p.relay {
        let mut o = json!({"clockScale": CLOCK, "handover": true});
        if let Some(i) = iters {
            o["iters"] = json!(iters_split(i).0);
        }
        r1.insert(k.to_string(), o);
    }
    json!({"on": p.on, "why": p.why, "relay": p.relay, "cont": p.cont, "round1": r1, "share": SHARE,
           "iters2": iters.map(|i| iters_split(i).1)})
}

/// next_json: {"relay": [{"k", "seed", "handover"}], "opts"} (round 1's results, in relay order) -> {"note", "round2": [{"k",
/// "seed", "start" (the layout), "opts": {seed, ownStart, launch, t0?, t1?, pocket?, iters?}}]}.
pub fn next_json(req: &Value) -> Value {
    let rel: Vec<(usize, i64, Option<Value>)> = req["relay"]
        .as_array()
        .map(|a| {
            a.iter()
                .map(|r| (r["k"].as_u64().unwrap_or(0) as usize, r["seed"].as_i64().unwrap_or(0), r.get("handover").filter(|h| h.is_object()).cloned()))
                .collect()
        })
        .unwrap_or_default();
    let rows: Vec<(i64, Option<Value>)> = rel.iter().map(|(_, s, h)| (*s, h.clone())).collect();
    let t = tops(&rows);
    let iters2 = req.get("opts").and_then(|o| o.get("iters")).and_then(|v| v.as_u64()).filter(|v| *v > 0).map(|i| iters_split(i).1);
    let r2: Vec<Value> = round2(&rel.iter().map(|(k, s, _)| (*k, *s)).collect::<Vec<_>>(), &t)
        .into_iter()
        .map(|r| {
            let mut o = json!({"seed": r.seed, "ownStart": r.origin, "launch": r.launch});
            if r.polish {
                o["t0"] = json!(POLISH_TEMP.0);
                o["t1"] = json!(POLISH_TEMP.1);
            }
            if r.pocket {
                o["pocket"] = json!(true);
            }
            if let Some(i) = iters2 {
                o["iters"] = json!(i);
            }
            json!({"k": r.k, "seed": r.seed, "start": r.layout, "opts": o})
        })
        .collect();
    json!({"note": handover_note(rel.len(), &t), "round2": r2})
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seeds(kinds: &[Kind]) -> Vec<Seed> {
        kinds.iter().map(|&kind| Seed { kind, hand: false, pocket: false }).collect()
    }

    /// layout.py rounds_preset: auto is long from 20 minutes of budget, never with --iters; two rebuild seeds needed.
    #[test]
    fn plan_as_layout_py() {
        let s = seeds(&[Kind::Save, Kind::Zone(0), Kind::Funnel(0), Kind::Polish(0), Kind::TopFree(0)]);
        assert!(!plan("auto", true, Some(120.0), None, false, &s, &[]).on);
        assert!(!plan("auto", true, Some(LONG_SECONDS), Some(500_000), false, &s, &[]).on);
        let p = plan("auto", true, Some(LONG_SECONDS), None, false, &s, &[]);
        assert!(p.on, "{}", p.why);
        assert_eq!((p.relay.clone(), p.cont.clone()), (vec![1, 2, 4], vec![0, 3]));
        assert!(plan("long", true, Some(60.0), Some(400), false, &s, &[]).on, "long runs whatever the budget");
        assert!(!plan("long", false, Some(LONG_SECONDS), None, false, &s, &[]).on, "hand aim: off");
        assert!(!plan("long", true, None, Some(400), true, &s, &[]).on, "planned buildings: off");
        assert!(!plan("off", true, Some(LONG_SECONDS), None, false, &s, &[]).on);
        assert!(!plan("long", true, None, Some(400), false, &s, &[1, 2]).on, "elite-seeded places do not relay");
        assert_eq!(iters_split(12_000), (6_000, 6_000));
        assert_eq!(iters_split(5), (2, 3), "Python's round(2.5) is 2");
    }

    /// layout.py rounds_handover + ROUND_PLAN: the best one run, then the best of another seed; seeds + 1000; PLAN in turn.
    #[test]
    fn handover_and_round2() {
        let row = |v: f64| Some(json!({"layout": {}, "launch": {"x": v, "aim": [0.0, 1.0]}, "oneRun": v}));
        let rows = vec![(3, row(10.0)), (4, None), (5, row(30.0)), (6, row(20.0))];
        let t = tops(&rows);
        assert_eq!(t.iter().map(|(s, _)| *s).collect::<Vec<_>>(), vec![5, 6]);
        let r = round2(&[(1, 3), (2, 4), (4, 5), (6, 6)], &t);
        assert_eq!(r.iter().map(|x| (x.k, x.seed)).collect::<Vec<_>>(), vec![(1, 1003), (2, 1004), (4, 1005), (6, 1006)]);
        assert_eq!(r.iter().map(|x| (x.origin.starts_with("round 2: seed 5's"), x.polish, x.pocket)).collect::<Vec<_>>(),
                   vec![(true, false, false), (true, true, false), (false, false, false), (true, false, true)]);
        assert!(round2(&[(1, 3)], &[]).is_empty(), "nothing handed over: no round 2");
        let only = tops(&[(3, row(10.0)), (4, None)]);
        assert_eq!(round2(&[(1, 3), (2, 4), (3, 7)], &only).iter().map(|x| x.origin.starts_with("round 2: seed 3's")).collect::<Vec<_>>(), vec![true; 3]);
    }
}
