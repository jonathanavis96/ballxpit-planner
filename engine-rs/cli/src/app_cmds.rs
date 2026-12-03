//! Commands for the web app's views (Buy next), kept out of main.rs.

use crate::{has, opt, opt_or, pf, pi, read_json};
use bxp_engine::economy::Goal;
use bxp_engine::harvest::AimMode;

pub fn cmd_buy_next(args: &[String]) -> i32 {
    use bxp_engine::buynext::{buy_next, buy_next_text, BuyNextOpts, Relayout, RelayoutFound};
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
        match RelayoutFound::from_json(&read_json(f)) {
            Ok(r) => Relayout::Found(r),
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
        harvests_per_hour_source: None,
        goal: Goal::parse(opt_or(args, "--goal", "mixed")).expect("--goal"),
        gold_per_run: opt(args, "--gold-per-run").filter(|s| !s.is_empty()).map(pf),
        relayout,
        steps: pi(opt_or(args, "--steps", "5")) as usize,
        fps: opt(args, "--fps").filter(|s| !s.is_empty()).map(pf),
        frame_jitter: opt(args, "--frame-jitter").filter(|s| !s.is_empty()).map(pf),
        frame_double: opt(args, "--frame-double").filter(|s| !s.is_empty()).map(pf),
        frame_triple: opt(args, "--frame-triple").filter(|s| !s.is_empty()).map(pf),
    };
    let out = buy_next(gd, &town, &opts, &mut |m| eprintln!("{}", m), &mut |_, _, _| {});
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
