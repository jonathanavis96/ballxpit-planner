//! `bxp reach`: each harvester's tiles of its resource in range (engine/src/reach.rs, the rule of mineedge, 8 Dec).
//!
//!   bxp reach [--save S] [--layout PLAN] [--frame-dt D --aim scripted]   every Farm, Lumberyard, Stone Mine and
//!                                       harvesting house: tiles of its resource in range, cells from a wall
//!   bxp reach --fix [--out PLAN.json]    the search's start fix of it (reach::fix_start), and the same after
//!   --edge-safe                          the search's edge-safe start first
//!   --json for the numbers. Also the ring rule's violations (a tile of another resource in a harvester's range).

use super::{has, load_town, opt, plan_layout, score_opts};
use bxp_engine::layout as lay;
use bxp_engine::reach;
use serde_json::json;

pub fn cmd_reach(args: &[String]) -> i32 {
    let gd = super::game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let ctx = lay::ctx_for(gd.clone(), town, &o);
    let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
    let mut l = b.l.clone();
    // --edge-safe: the search's edge-safe start first (seeds::edge_safe at the rule's depth), as every helper-aim seed starts
    if has(args, "--edge-safe") {
        let n = bxp_engine::seeds::edge_safe(&ctx, &mut l, &b.tiles, &ctx.launch, &[]);
        if !has(args, "--json") {
            println!("edge-safe start ({} cells deep): {n} pierced tiles moved", ctx.edge_depth);
        }
    }
    let mk = reach::marks(&ctx, &l, &ctx.launch, ctx.edge_hard && ctx.det());
    let rep = reach::report(&gd, &l, &b.tiles, &mk);
    let ring = reach::ring_report(&gd, &l, &mk);
    let mut out = json!({"before": rep, "ringBefore": ring, "edgeDepth": ctx.edge_depth, "det": ctx.det()});
    if !has(args, "--json") {
        println!("{}", reach::text(&rep));
        println!("ring rule: {} tiles of another resource in a harvester's range", ring["violations"]);
        println!("ring spacing: {}", reach::shared_text(&gd, &l, &b.tiles, &mk));
    }
    out["sharedBefore"] = reach::shared_report(&gd, &l, &b.tiles, &mk).1;
    if has(args, "--fix") {
        let f = reach::fix_start_edge(&ctx, &mut l, &b.tiles, &ctx.launch, &[], &mut |_| true);
        let after = reach::report(&gd, &l, &b.tiles, &mk);
        out["ringAfter"] = reach::ring_report(&gd, &l, &mk);
        out["sharedAfter"] = reach::shared_report(&gd, &l, &b.tiles, &mk).1;
        out["fix"] = json!({"before": f.before, "left": f.left, "ring": {"before": f.ring.before, "left": f.ring.left, "trades": f.ring.trades},
                            "space": {"before": f.space.before, "left": f.space.left, "moved": f.space.moved.iter().map(|m| json!({"id": m.0, "from": m.1, "to": m.2, "inRange": m.3})).collect::<Vec<_>>()}, "moved": f.moved.iter().map(|m| json!({"id": m.0, "from": m.1, "to": m.2, "inRange": m.3, "traded": m.4})).collect::<Vec<_>>(),
                            "after": after, "valid": bxp_engine::geometry::is_valid(&gd, &l, &b.tiles)});
        if !has(args, "--json") {
            println!("{}", f.text());
            println!("{}", reach::text(&after));
            println!("ring rule after: {} tiles of another resource in a harvester's range", reach::ring_count(&gd, &l, &mk));
            if reach::ring_count(&gd, &l, &mk) > 0 {
                println!("ring rule: {}", reach::ring_left_why(&gd, &l, &b.tiles, &mk, ctx.edge_depth));
            }
            println!("ring spacing after: {}", reach::shared_text(&gd, &l, &b.tiles, &mk));
        }
        if let Some(p) = opt(args, "--out") {
            let fin: Vec<serde_json::Value> = l.iter().filter(|b| !b.planned).map(|b| json!({"id": b.id, "pos": [b.x, b.y, b.rot.rem_euclid(4)]})).collect();
            std::fs::write(p, serde_json::to_string(&json!({"final": fin})).unwrap()).unwrap();
        }
    }
    if has(args, "--json") {
        println!("{}", out);
    }
    0
}
