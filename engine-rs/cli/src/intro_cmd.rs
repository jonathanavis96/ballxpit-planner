//! `bxp intro-search`: a layout and exact launch for the start page's AFTER scene (web/app/scripts/build-intro.ts) in
//! which the ONE harvest the page shows empties every resource tile it starts with stock and finishes every build site.
//! The shown harvest is the exact launch (no aim spread) on the tiles' typical (mean) stock, as build-intro.ts traces it
//! (replayStock 'model'), so the search scores exactly that harvest.
//!
//!   bxp intro-search --save TOWN.json --start PLAN.json --harvests-per-hour H [--seconds 600] [--seed 1]
//!                    [--margin 0.2] [--out BEST.json] [--temp0 300] [--temp1 2]
//!   bxp intro-search --save TOWN.json --start PLAN.json --harvests-per-hour H --eval    the start plan's numbers only
//!
//! TOWN.json is the town build-intro.ts loads (its --town-out: the novice town with the launch it shows BEFORE with);
//! PLAN.json a plan as tools/layout.py writes it (final, launch_exact). Score, lowest best: resource tiles with stock
//! left x 1000 + build sites unfinished x 1000 + units left + build points missing, plus 2000 for each of building
//! hits, stone and gold below (1 + margin) x BEFORE's (the intro's MARGIN), minus (gold + 10 x stone) / 5000, plus the
//! building bounces over 1500 / 2000 (among plans that clear everything: the bigger comparison, without a replay that bounces
//! thousands of times more for the page to load and play). Simulated annealing over moves of one
//! building to a free spot, swaps of two buildings with the same footprint size, and launch moves (x, angle, worker
//! order; never a launch the game disables). Every new best must trap no worker (pocket check, 12 harvests over the
//! human aim spread, as build-intro.ts and tools/layout.py check it) and keep tools/layout.py's resource-tile rule
//! (economy.tile_rule, on the check's 64 harvests; the cost adds 1500 per tile breaking it on the score's 12) before
//! it is kept. --out writes the best as a
//! plan (final, launch_exact) with its numbers; build-intro.ts --dry then checks every intro rule on it and
//! tools/layout.py's assess decides whether it is acceptable.

use super::{has, load_town, opt, opt_or, pf, pi, score_opts};
use bxp_engine::geometry::{cells_of, is_valid, size_of, tkey, tx, ty, Bld, Tiles};
use bxp_engine::harvest::{sample_stock, simulate, town_bonuses, AimMode, Field};
use bxp_engine::layout as lay;
use bxp_engine::pocket::{pocket_check, POCKET_SECS};
use bxp_engine::rng::Rng;
use bxp_engine::rules::FirstBounce;
use bxp_engine::score::{total_score, ScoreCtx};
use bxp_engine::sim::{full_launch, launch_range, stage_crew, stage_mask, stage_of, stock_model, with_runs, AIM_MAX_DEG, AIM_MIN_DEG, CHECK_RUNS};
use bxp_engine::town::Launch;
use serde_json::{json, Value};
use std::time::Instant;

/// What the shown harvest did.
#[derive(Clone, Debug, Default)]
pub struct Shown {
    /// resource tiles that start with stock, and those with stock left at the end
    pub tiles: usize,
    pub tiles_left: usize,
    pub units_left: i64,
    /// build sites (scaffolds, upgrades in progress) and those the harvest does not finish
    pub sites: usize,
    pub sites_left: usize,
    pub bp_missing: i64,
    pub bp: i64,
    pub stone: f64,
    pub gold: i64,
    pub bounces: i64,
    /// ids of what is left (for the report)
    pub left_ids: Vec<i64>,
    pub site_ids: Vec<i64>,
}

/// The shown harvest of layout l at launch ln, as lay::harvest_view_blds traces it with replay 'model'.
pub fn shown(ctx: &ScoreCtx, l: &[Bld], tiles: &Tiles, ln: &Launch) -> Shown {
    let gd = &*ctx.gd;
    let full = full_launch(&ctx.town, ln);
    let bmask = stage_mask(l, false);
    let stage = stage_of(l, &bmask);
    let field = Field::new(gd, l, tiles, &ctx.town_of(&full), Some(stage.clone()), &ctx.field_opts_of(&full));
    let crew = stage_crew(ctx, l, &bmask, &full);
    let (ce, sm) = town_bonuses(gd, l, Some(&stage));
    let stock = sample_stock(&stock_model(ctx, l, tiles, false), None);
    let h = simulate(&field, &crew, (full.x, full.aim), Some(&stock), 0, true, ce, sm, None);
    let mut s = Shown { gold: h.gold, ..Default::default() };
    for (i, b) in l.iter().enumerate() {
        if !stage[i] {
            continue;
        }
        if field.res[i].is_some() && h.held[i] > 0 {
            s.tiles += 1;
            let left = (h.held[i] - h.took[i]).max(0) as i64;
            if left > 0 {
                s.tiles_left += 1;
                s.units_left += left;
                s.left_ids.push(b.id);
            }
        }
        if h.need[i] > 0 {
            s.sites += 1;
            let miss = (h.need[i] - h.bp[i]).max(0) as i64;
            if miss > 0 {
                s.sites_left += 1;
                s.bp_missing += miss;
                s.site_ids.push(b.id);
            }
        }
        s.bp += h.bp[i] as i64;
        s.bounces += h.bounces[i] as i64;
    }
    s.stone = h.collected.get("kStone").copied().unwrap_or(0.0);
    s
}

/// Bounces on buildings the shown harvest may have before the cost holds them against it (the 3 Dec plan's: about
/// 900). Wall and floor bounces are not in `Shown::bounces`: the replay's own count is higher (kept plan: 1,434 here,
/// 1,979 path bounces in the page's replay).
const BOUNCES: f64 = 1500.0;

fn cost(s: &Shown, before: &Shown, margin: f64, dead: usize) -> f64 {
    let short = |a: f64, b: f64| if a >= (1.0 + margin) * b && a > b { 0.0 } else { 2000.0 + ((1.0 + margin) * b - a).max(0.0) * 10.0 };
    (s.tiles_left + s.sites_left) as f64 * 1000.0 + s.units_left as f64 + s.bp_missing as f64 + dead as f64 * 1500.0
        + short(s.bp as f64, before.bp as f64) + short(s.stone, before.stone) + short(s.gold as f64, before.gold as f64)
        // among plans that clear everything, the bigger comparison: more gold and stone (worth less than one unit left
        // on a tile), but not by bouncing on buildings more than BOUNCES times: every bounce is replay data the page loads
        - (s.gold as f64 + 10.0 * s.stone) / 5000.0 + (s.bounces as f64 - BOUNCES).max(0.0) / 2000.0
}

fn shown_json(s: &Shown) -> Value {
    json!({"tiles": s.tiles, "tiles_left": s.tiles_left, "units_left": s.units_left, "sites": s.sites,
           "sites_left": s.sites_left, "bp_missing": s.bp_missing, "bp": s.bp, "stone": s.stone, "gold": s.gold,
           "bounces": s.bounces, "left_ids": s.left_ids, "site_ids": s.site_ids})
}

fn launch_of_plan(p: &Value) -> Option<Launch> {
    let le = p.get("launch_exact")?;
    let x = le.get("x_world")?.as_f64()?;
    let a = le.get("aim")?.as_array()?;
    let order = le.get("order").and_then(|o| o.as_array()).map(|o| o.iter().filter_map(|s| s.as_str().map(String::from)).collect());
    Some(Launch { x, aim: [a.first()?.as_f64()?, a.get(1)?.as_f64()?], order, staff: None })
}

pub fn cmd_intro_search(args: &[String]) -> i32 {
    let gd = super::game_data();
    let (town, _) = load_town(args);
    let start_path = opt(args, "--start").expect("--start PLAN.json");
    let plan: Value = serde_json::from_str(&std::fs::read_to_string(start_path).expect("start plan")).expect("plan JSON");
    let launch0 = launch_of_plan(&plan).expect("the plan has no launch_exact");
    let mut o = score_opts(args, &town);
    let save_launch = o.launch.clone();
    o.aim = Some(AimMode::Human);
    o.launch = Some(launch0.clone());
    let ctx = lay::ctx_for(gd.clone(), town.clone(), &o);
    let layout: bxp_engine::town::Layout = bxp_engine::town::Plan::from_value(&plan)
        .expect("plan")
        .final_
        .iter()
        .map(|f| (f.id, (f.pos[0], f.pos[1], f.pos[2])))
        .collect();
    let b = lay::layout_blds(&ctx, Some(&layout), &o).expect("layout");
    let tiles = b.tiles.clone();
    let mut l = b.l.clone();
    if l.iter().any(|x| x.planned) {
        eprintln!("intro-search: the plan places buildings the save does not have; the intro shows built ones only");
        return 1;
    }
    // BEFORE: the town as loaded, at the launch it was saved with (build-intro.ts's BEFORE harvest)
    let before_l = lay::layout_blds(&ctx, None, &o).expect("before").l;
    let before = shown(&ctx, &before_l, &tiles, save_launch.as_ref().unwrap());
    let margin = pf(opt_or(args, "--margin", "0.2"));
    // tools/layout.py's resource-tile rule (economy.tile_rule): the wheat fields, forests and boulders that break it,
    // on the score's harvests (12 over the human aim spread, in the cost) or the check's (64, for a new best)
    let base = b.base.clone();
    let dead_of = |l: &[Bld], ln: &Launch, check: bool| -> usize {
        let f = || total_score(&ctx, l, &tiles, &base, ln).1.metrics.get("dead_tiles").and_then(|x| x.as_u64()).unwrap_or(0) as usize;
        if check { with_runs(&ctx, Some(CHECK_RUNS), None, f) } else { f() }
    };
    let pocket_ok = |l: &[Bld], ln: &Launch| -> bool {
        pocket_check(&ctx, l, &tiles, ln, 12, Some(AimMode::Human), POCKET_SECS, false, Some(1)).trapped == 0
    };
    // a new best must trap no worker and keep the tile rule on the check's harvests
    let keeps_rules = |l: &[Bld], ln: &Launch| pocket_ok(l, ln) && dead_of(l, ln, true) == 0;
    let mut ln = full_launch(&ctx.town, &launch0);
    let mut cur = shown(&ctx, &l, &tiles, &ln);
    let mut cur_c = cost(&cur, &before, margin, dead_of(&l, &ln, false));
    eprintln!("before: {}", shown_json(&before));
    eprintln!("start:  cost {:.0} (dead tiles: {} on the score's harvests, {} on the check's) {}", cur_c, dead_of(&l, &ln, false),
              dead_of(&l, &ln, true), shown_json(&cur));
    if has(args, "--eval") {
        println!("{}", json!({"before": shown_json(&before), "after": shown_json(&cur), "cost": cur_c,
                              "dead_check": dead_of(&l, &ln, true), "pocket_ok": pocket_ok(&l, &ln)}));
        return 0;
    }
    if !keeps_rules(&l, &ln) {
        eprintln!("intro-search: the start plan breaks a rule (pocket or tile rule); only bests that keep them are kept");
    }
    let seconds = pf(opt_or(args, "--seconds", "600"));
    let seed = pi(opt_or(args, "--seed", "1")) as u32;
    let mut rnd = Rng::new(seed);
    let xr = launch_range(&tiles);
    let tile_list: Vec<i64> = tiles.iter().copied().collect();
    let movable: Vec<usize> = (0..l.len()).filter(|&i| layout.contains_key(&l[i].id)).collect();
    if movable.is_empty() || tile_list.is_empty() {
        eprintln!("intro-search: the start plan's final layout matches no building of the town (or the town has no tiles)");
        return 1;
    }
    let mut best_l = l.clone();
    let mut best_ln = ln.clone();
    let mut best = cur.clone();
    let mut best_c = if keeps_rules(&l, &ln) { cur_c } else { f64::INFINITY };
    let t0 = Instant::now();
    let (mut iters, mut accepted, mut evals) = (0u64, 0u64, 0u64);
    let mut last_log = 0.0;
    // temperature: starts where a few units left are easily traded, ends near greedy
    let (temp0, temp1) = (pf(opt_or(args, "--temp0", "300")), pf(opt_or(args, "--temp1", "2")));
    loop {
        let el = t0.elapsed().as_secs_f64();
        if el >= seconds {
            break;
        }
        iters += 1;
        let frac = el / seconds;
        let temp = temp0 * (temp1 / temp0).powf(frac);
        let mut nl = l.clone();
        let mut nln = ln.clone();
        let v = rnd.random();
        if v < 0.35 {
            // launch: x, angle or order
            let w = rnd.random();
            let mut a = nln.aim[1].atan2(nln.aim[0]);
            if w < 0.4 {
                nln.x = (nln.x + rnd.uniform(-0.6, 0.6)).clamp(xr.0, xr.1);
            } else if w < 0.85 {
                a = (a + rnd.uniform(-3.0, 3.0).to_radians()).clamp(AIM_MIN_DEG.to_radians(), AIM_MAX_DEG.to_radians());
            } else {
                let ord = nln.order.get_or_insert_with(Vec::new);
                if ord.len() < 2 {
                    continue;
                }
                let (i, j) = rnd.sample2(ord.len().min(9));
                ord.swap(i, j);
            }
            nln.aim = [a.cos(), a.sin()];
        } else if v < 0.75 {
            // one building to another free spot (near or anywhere)
            let i = movable[rnd.index(movable.len())];
            let near = rnd.random() < 0.7;
            let (x, y) = if near {
                (nl[i].x + rnd.randint(-3, 3), nl[i].y + rnd.randint(-3, 3))
            } else {
                let k = tile_list[rnd.index(tile_list.len())];
                (tx(k), ty(k))
            };
            nl[i].x = x;
            nl[i].y = y;
            nl[i].rot = rnd.randint(0, 3);
            if !cells_of(&gd, &nl[i]).iter().all(|&(cx, cy)| tiles.contains(&tkey(cx, cy))) {
                continue;
            }
        } else {
            // two buildings with the same footprint size trade places
            let i = movable[rnd.index(movable.len())];
            let j = movable[rnd.index(movable.len())];
            if i == j || nl[i].ty == nl[j].ty {
                continue;
            }
            let (si, sj) = (size_of(&gd, &nl[i]), size_of(&gd, &nl[j]));
            let (ri, rj) = (nl[i].rot, nl[j].rot);
            let (xi, yi, xj, yj) = (nl[i].x, nl[i].y, nl[j].x, nl[j].y);
            if si == sj {
                nl[i].x = xj;
                nl[i].y = yj;
                nl[j].x = xi;
                nl[j].y = yi;
            } else if si == (sj.1, sj.0) {
                nl[i].x = xj;
                nl[i].y = yj;
                nl[i].rot = (ri + 1) % 4;
                nl[j].x = xi;
                nl[j].y = yi;
                nl[j].rot = (rj + 1) % 4;
            } else {
                continue;
            }
        }
        if !is_valid(&gd, &nl, &tiles) {
            continue;
        }
        let mut fb = FirstBounce::new(&ctx, &nl, &tiles, None);
        if !fb.ok(&gd, &nl, &nln) {
            continue;
        }
        evals += 1;
        let s = shown(&ctx, &nl, &tiles, &nln);
        // the score's harvests only when the shown one could be accepted (they cost about 12 shown harvests)
        // one Metropolis draw for both tests (c >= c0: a move the cheap cost already rejects is rejected by the full one)
        let r = rnd.random();
        let c0 = cost(&s, &before, margin, 0);
        if c0 > cur_c && r >= ((cur_c - c0) / temp).exp() {
            continue;
        }
        let c = cost(&s, &before, margin, dead_of(&nl, &nln, false));
        if c <= cur_c || r < ((cur_c - c) / temp).exp() {
            accepted += 1;
            l = nl;
            ln = nln;
            cur = s;
            cur_c = c;
            if cur_c < best_c && keeps_rules(&l, &ln) {
                best_c = cur_c;
                best = cur.clone();
                best_l = l.clone();
                best_ln = ln.clone();
                eprintln!("{:7.1} s  best cost {:.2}: tiles left {}/{}, sites left {}/{}, units left {}, bp {} stone {} gold {}",
                          el, best_c, best.tiles_left, best.tiles, best.sites_left, best.sites, best.units_left, best.bp, best.stone, best.gold);
            }
        }
        if el - last_log >= 30.0 {
            last_log = el;
            eprintln!("{:7.1} s  {} trials, {} evals, {} accepted, current {:.0}, best {:.0}, temp {:.1}", el, iters, evals, accepted, cur_c, best_c, temp);
        }
    }
    let secs = t0.elapsed().as_secs_f64();
    eprintln!("done: {} trials, {} evals ({:.0}/s), best cost {:.2}", iters, evals, evals as f64 / secs, best_c);
    if best_c.is_infinite() {
        eprintln!("intro-search: no plan found that keeps the pocket and tile rules; nothing written");
        return 1;
    }
    if let Some(out) = opt(args, "--out") {
        let fin: Vec<Value> = best_l
            .iter()
            .filter(|b| layout.contains_key(&b.id))
            .map(|b| json!({"id": b.id, "type": b.ty, "pos": [b.x, b.y, b.rot], "planned": false}))
            .collect();
        let a = best_ln.aim;
        let mut p = plan.clone();
        let po = p.as_object_mut().unwrap();
        po.insert("final".into(), Value::Array(fin));
        po.insert("launch_exact".into(), json!({"x_world": best_ln.x, "aim": [a[0], a[1]],
            "angle_deg": a[1].atan2(a[0]).to_degrees(), "player_y_world": plan["launch_exact"]["player_y_world"], "order": best_ln.order}));
        po.insert("intro_search".into(), json!({"tool": "bxp intro-search", "seed": seed, "seconds": seconds, "cost": best_c,
            "start": std::path::Path::new(start_path).file_name().map(|f| f.to_string_lossy().to_string()), "shown": shown_json(&best), "before": shown_json(&before), "evals": evals}));
        std::fs::write(out, serde_json::to_string_pretty(&p).unwrap()).unwrap();
        eprintln!("wrote {}", out);
    }
    println!("{}", json!({"cost": best_c, "shown": shown_json(&best), "before": shown_json(&before)}));
    0
}
