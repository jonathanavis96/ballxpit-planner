//! Commands for the web app's views (Buy next), kept out of main.rs.

use crate::{has, opt, opt_or, pf, pi, read_json};
use bxp_engine::economy::Goal;
use bxp_engine::harvest::AimMode;

pub fn cmd_buy_next(args: &[String]) -> i32 {
    use bxp_engine::buynext::{buy_next_text, run_batch, run_job, run_job_par, wire, BuyJob, BuyNextOpts, Relayout, RelayoutFound};
    let gd = crate::game_data();
    let (town, _) = crate::load_town(args);
    let h = match opt(args, "--harvests-per-hour") {
        Some(h) if !h.is_empty() => pf(h),
        _ => {
            eprintln!("buy-next needs --harvests-per-hour (tools/buy_next.py takes it from the save's history)");
            return 2;
        }
    };
    let relayout = if has(args, "--no-relayout") {
        Relayout::None
    } else if let Some(f) = opt(args, "--relayout") {
        let j = read_json(f);
        // null: none was searched (--relayout-out after --no-relayout), the town as it stands, as tools/buy_next.py reads it
        match if j.is_null() { Ok(None) } else { RelayoutFound::from_json(&j).map(Some) } {
            Ok(None) => Relayout::None,
            Ok(Some(r)) => Relayout::Found(r),
            Err(e) => {
                eprintln!("{}", e);
                return 2;
            }
        }
    } else {
        Relayout::Search
    };
    let opts = BuyNextOpts {
        aim: AimMode::parse(opt_or(args, "--aim", "human")).expect("--aim human|scripted"),
        harvests_per_hour: h,
        harvests_per_hour_source: opt(args, "--harvests-per-hour-source").filter(|s| !s.is_empty()).map(String::from),
        goal: Goal::parse(opt_or(args, "--goal", "mixed")).expect("--goal"),
        gold_per_run: opt(args, "--gold-per-run").filter(|s| !s.is_empty()).map(pf),
        relayout,
        steps: pi(opt_or(args, "--steps", "5")) as usize,
        fps: opt(args, "--fps").filter(|s| !s.is_empty()).map(pf),
        frame_jitter: opt(args, "--frame-jitter").filter(|s| !s.is_empty()).map(pf),
        frame_double: opt(args, "--frame-double").filter(|s| !s.is_empty()).map(pf),
        frame_triple: opt(args, "--frame-triple").filter(|s| !s.is_empty()).map(pf),
        frame_dt: opt(args, "--frame-dt").filter(|s| !s.is_empty()).map(pf).filter(|v: &f64| v.is_finite() && *v > 0.0),
        group: !has(args, "--no-group"),
        relaid: !has(args, "--no-relayout-with"),
        levels: !has(args, "--no-levels"),
        fast: has(args, "--fast"),
        values: opt_or(args, "--values", "plan").to_string(),
        replace: !has(args, "--no-replace"),
        stacks: !has(args, "--no-stacks"),
        trap_veto: has(args, "--trap-veto"),
        swaps: !has(args, "--no-swap"),
        dead_penalty: opt(args, "--dead-penalty").and_then(|v| v.parse().ok()),
        trap_bounces: opt_or(args, "--trap-bounces", "1500").parse().unwrap_or(bxp_engine::buynext::TRAP_BOUNCES),
        layout: None,
        launch: None,
        harvests_per_day: hpd_opt(args),
        harvests_per_day_source: opt(args, "--harvests-per-day-source").filter(|s| !s.is_empty()).map(String::from),
    };
    if opts.values != "plan" && opts.values != "next" {
        eprintln!("--values plan|next");
        return 2;
    }
    // --jobs N: threads the tasks run on (default: every core; the result is the same for any N). --wire: every batch
    // and result through the site's JSON wire both ways (a check that the Web Workers get the same result).
    let jobs = opt(args, "--jobs").filter(|s| !s.is_empty()).map(|s| pi(s).max(1) as usize).unwrap_or(0);
    let via_wire = has(args, "--wire");
    if jobs > 0 {
        bxp_engine::buynext::SEED_THREADS.store(false, std::sync::atomic::Ordering::Relaxed);
    }
    let base = std::sync::Arc::new(town.clone());
    let pool = rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap();
    eprintln!("  buy next on {} thread{}{}", pool.current_num_threads(), if pool.current_num_threads() != 1 { "s" } else { "" },
              if via_wire { " (through the task wire)" } else { "" });
    // several threads: the job's batches out at once run at once, and the candidates are scored on the town as it
    // stands while the re-layout is searched (--no-overlap: not); one thread: one batch after another
    let par = pool.current_num_threads() > 1;
    let overlap = par && !has(args, "--no-overlap");
    let runner = |f: &bxp_engine::buynext::Fixed, b: &bxp_engine::buynext::Batch| {
        if via_wire {
            wire::run_batch_wire(f, b, &base)
        } else {
            run_batch(f, b)
        }
    };
    let out = if par {
        run_job_par(BuyJob::new(gd, &town, &opts, overlap), Some(&pool), &runner, &mut |m| eprintln!("{}", m), &mut |_, _, _| {})
    } else {
        pool.install(|| {
            let job = BuyJob::new(gd, &town, &opts, false);
            run_job(job, &mut |f, b| runner(f, b), &mut |m| eprintln!("{}", m), &mut |_, _, _| {})
        })
    };
    if let Some(f) = opt(args, "--relayout-out") {
        // null when no re-layout was searched (--no-relayout), as tools/buy_next.py writes it
        let j = out.relayout_found.as_ref().map(|rl| rl.to_json()).unwrap_or(serde_json::Value::Null);
        std::fs::write(f, j.to_string()).expect("write --relayout-out");
    }
    let j = out.to_json().to_string();
    if let Some(f) = opt(args, "--out") {
        std::fs::write(f, &j).expect("write --out");
    }
    if has(args, "--json") {
        println!("{}", j);
    } else {
        println!("{}", buy_next_text(&out, pi(opt_or(args, "--top", "10")) as usize));
    }
    0
}

/// --harvests-per-day N: the Market's harvests a game day (economy::recent_harvests_per_day; default the save's lifetime).
fn hpd_opt(args: &[String]) -> Option<f64> {
    opt(args, "--harvests-per-day").filter(|s| !s.is_empty()).map(pf).filter(|v: &f64| v.is_finite() && *v > 0.0)
}

/// bxp harvests-a-day POINTS.json [--window-h 24]: harvests a game day of recent play (economy::recent_harvests_per_day)
/// from [[game day, harvests, unix seconds], ...] of one game's saves; prints {rate, days, harvests} or null.
pub fn cmd_harvests_a_day(args: &[String]) -> i32 {
    let f = match crate::positional(args).first() {
        Some(f) => f.clone(),
        None => {
            eprintln!("bxp harvests-a-day POINTS.json [--window-h 24]");
            return 2;
        }
    };
    let pts: Vec<(f64, f64, f64)> = serde_json::from_value(read_json(&f)).expect("[[day, harvests, seconds], ...]");
    let w = opt(args, "--window-h").filter(|s| !s.is_empty()).map(pf).unwrap_or(24.0);
    let r = bxp_engine::economy::recent_harvests_per_day(&pts, w * 3600.0);
    println!("{}", serde_json::json!(r.map(|(rate, days, harvests)| serde_json::json!({"rate": rate, "days": days, "harvests": harvests}))));
    0
}

/// bxp play --save SAVE --harvests-per-hour H [--aim human|scripted] [--frame-dt S] [--chars a,b] [--jobs N] [--out F]: who to
/// play next (buynext::play), as JSON (and a table on stderr): each character's next unlock, the XP to it, the engine's gain.
pub fn cmd_play(args: &[String]) -> i32 {
    use bxp_engine::buynext::{play::play_order, BuyNextOpts};
    let gd = crate::game_data();
    let (town, _) = crate::load_town(args);
    let d = BuyNextOpts::default();
    let opts = BuyNextOpts {
        aim: AimMode::parse(opt_or(args, "--aim", "human")).expect("--aim human|scripted"),
        harvests_per_hour: opt(args, "--harvests-per-hour").filter(|s| !s.is_empty()).map(pf).unwrap_or(d.harvests_per_hour),
        gold_per_run: opt(args, "--gold-per-run").filter(|s| !s.is_empty()).map(pf),
        frame_dt: opt(args, "--frame-dt").filter(|s| !s.is_empty()).map(pf).filter(|v: &f64| v.is_finite() && *v > 0.0),
        fast: true,
        dead_penalty: Some(0.0),
        harvests_per_day: hpd_opt(args),
        ..d
    };
    let only: Option<Vec<String>> = opt(args, "--chars").filter(|s| !s.is_empty()).map(|s| s.split(',').map(String::from).collect());
    let jobs = opt(args, "--jobs").filter(|s| !s.is_empty()).map(|s| pi(s).max(1) as usize).unwrap_or(0);
    let pool = rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap();
    let out = pool.install(|| play_order(gd, &town, &opts, only.as_deref(), &mut |k, n, what| if !what.is_empty() { eprintln!("  {}/{} {}", k + 1, n, what) }));
    eprintln!("play: aim {}, base {:.1}/h, {:.0} ms on {} threads", out.aim, out.base, out.ms, pool.current_num_threads());
    for r in &out.rows {
        match &r.target {
            Some(u) => eprintln!("  {:>2} {:<24} {:<6} to level {:>2}: {:>5.0} XP, {} upgrade(s), house tier {:?}: {:+.2}/h ({:+.3} %), {:.3}/h per 1000 XP",
                                 r.rank, r.name, r.tier, u.shown, u.xp_left, u.upgrades, u.house_tier, u.gain_h, u.gain_pct, r.per_kxp),
            None => eprintln!("  {:>2} {:<24} {}", r.rank, r.name, r.tier),
        }
    }
    let j = serde_json::to_string(&out).unwrap();
    if let Some(f) = opt(args, "--out") {
        std::fs::write(f, &j).expect("write --out");
    } else {
        println!("{}", j);
    }
    0
}

/// bxp reroll --save SAVE --harvests-per-hour H [--aim human|scripted] [--frame-dt S] [--chars a,b] [--jobs N] [--out F]: the Guild Hall
/// re-rolls worth making per character (buynext::reroll), as JSON (and a table on stderr).
pub fn cmd_reroll(args: &[String]) -> i32 {
    use bxp_engine::buynext::{reroll::reroll, BuyNextOpts};
    let gd = crate::game_data();
    let (town, _) = crate::load_town(args);
    let d = BuyNextOpts::default();
    let opts = BuyNextOpts {
        aim: AimMode::parse(opt_or(args, "--aim", "human")).expect("--aim human|scripted"),
        harvests_per_hour: opt(args, "--harvests-per-hour").filter(|s| !s.is_empty()).map(pf).unwrap_or(d.harvests_per_hour),
        gold_per_run: opt(args, "--gold-per-run").filter(|s| !s.is_empty()).map(pf),
        frame_dt: opt(args, "--frame-dt").filter(|s| !s.is_empty()).map(pf).filter(|v: &f64| v.is_finite() && *v > 0.0),
        fast: true,
        dead_penalty: Some(0.0),
        ..d
    };
    // --chars a,b: these characters alone (as one of the site's workers)
    let only: Option<Vec<String>> = opt(args, "--chars").filter(|s| !s.is_empty()).map(|s| s.split(',').map(String::from).collect());
    let jobs = opt(args, "--jobs").filter(|s| !s.is_empty()).map(|s| pi(s).max(1) as usize).unwrap_or(0);
    let pool = rayon::ThreadPoolBuilder::new().num_threads(jobs).build().unwrap();
    let out = pool.install(|| reroll(gd, &town, &opts, only.as_deref(), &mut |k, n, what| if !what.is_empty() { eprintln!("  {}/{} {}", k + 1, n, what) }));
    eprintln!("reroll: guild hall {}, aim {}, base {:.1}/h, {:.0} ms on {} threads", if out.unlocked { "built" } else { "missing" }, out.aim, out.base, out.ms, pool.current_num_threads());
    for r in &out.rows {
        eprintln!("  {:<20} {:?} -> until >= {:+.2} % ({} outcomes, need {:?}{}; take {:?}; mostly {:?})  {:+.1}/h ({:+.2} %)  cost {} g, chance {:.3}, ~{:.1} re-rolls, ~{:.0} g, pays back in {:.0} h  ({} tried; alts {:?})",
                  r.name, r.now, r.min_gain_pct, r.outcomes, r.need, if r.need_exact { " exactly" } else { "" }, r.guide, r.best, r.gain_h, r.gain_pct,
                  r.cost, r.chance, r.exp_rerolls, r.exp_cost, r.payback_h, r.tried, r.alts);
        if let Some(t) = &r.top {
            eprintln!("  {:<20} biggest gain {:?} {:+.2} %: chance {:.4}, ~{:.0} re-rolls, ~{:.0} g, pays back in {:.0} h", "", t.best, t.gain_pct, t.chance, t.exp_rerolls, t.exp_cost, t.payback_h);
        }
    }
    eprintln!("  keep: {:?}", out.keep);
    let j = serde_json::to_string(&out).unwrap();
    if let Some(f) = opt(args, "--out") {
        std::fs::write(f, &j).expect("write --out");
    } else {
        println!("{}", j);
    }
    0
}
