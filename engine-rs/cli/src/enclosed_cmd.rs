//! `bxp enclosed`: the resource tiles inside the building cluster of a town (engine/src/enclosed.rs, the rule of 8 Dec).
//!
//!   bxp enclosed [--save S] [--layout PLAN]            the count, the tiles and a map (X: a resource tile inside the
//!                                                      cluster, .: one in the field, #: a building, o: a one-cell one)
//!   bxp enclosed --clear [--out PLAN.json]             the start the search would make of it (harvesters out in the
//!                                                      field, the block packed with no hole), its count and map
//!   --zone V                                           on the zoned start V of the town (zones::zone_start) instead
//!   --json for the numbers.

use super::{has, load_town, opt, plan_layout, score_opts};
use bxp_engine::enclosed;
use bxp_engine::geometry::{cells_of, tkey, Bld, Tiles};
use bxp_engine::layout as lay;
use serde_json::json;
use std::time::Instant;

fn map(gd: &bxp_engine::gamedata::GameData, l: &[Bld], tiles: &Tiles, inside: &[usize]) -> String {
    let (x0, y0, x1, y1) = bxp_engine::zones::bbox(tiles);
    let mut at: std::collections::HashMap<i64, usize> = Default::default();
    for (i, b) in l.iter().enumerate() {
        for (x, y) in cells_of(gd, b) {
            at.insert(tkey(x, y), i);
        }
    }
    let mut s = String::new();
    for y in (y0..=y1).rev() {
        s += &format!("{y:3} ");
        for x in x0..=x1 {
            let k = tkey(x, y);
            s.push(match at.get(&k) {
                _ if !tiles.contains(&k) => ' ',
                None => '_',
                Some(&i) if inside.contains(&i) => 'X',
                Some(&i) if gd.roles(&l[i].ty).has_resource => '.',
                Some(&i) if cells_of(gd, &l[i]).len() == 1 => 'o',
                Some(_) => '#',
            });
        }
        s.push('\n');
    }
    s
}

pub fn cmd_enclosed(args: &[String]) -> i32 {
    let gd = super::game_data();
    let (town, _) = load_town(args);
    let o = score_opts(args, &town);
    let ctx = lay::ctx_for(gd.clone(), town, &o);
    let b = lay::layout_blds(&ctx, plan_layout(args).as_ref(), &o).unwrap();
    let mut l = b.l.clone();
    if let Some(v) = opt(args, "--zone") {
        match bxp_engine::zones::zone_start(&ctx, &l, &b.tiles, &ctx.launch, v.parse().unwrap_or(0)) {
            Some((z, _, what)) => {
                eprintln!("{what}");
                l = z;
            }
            None => eprintln!("no zoned start {v} for this town"),
        }
    }
    let inside = enclosed::inside(&gd, &l, &b.tiles);
    let names = |l: &[Bld], v: &[usize]| -> Vec<String> { v.iter().map(|&i| format!("{} #{} ({},{})", gd.name_of(&l[i].ty), l[i].id, l[i].x, l[i].y)).collect() };
    let mut out = json!({"inside": inside.len(), "tiles": names(&l, &inside)});
    if !has(args, "--json") {
        println!("{} resource tiles inside the building cluster", inside.len());
        print!("{}", map(&gd, &l, &b.tiles, &inside));
    }
    if has(args, "--clear") {
        let t = Instant::now();
        let c = enclosed::clear_start(&ctx, &mut l, &b.tiles, &[], &mut |_| true);
        let secs = t.elapsed().as_secs_f64();
        let after = enclosed::inside(&gd, &l, &b.tiles);
        out["clear"] = json!({"before": c.before, "left": c.left, "harvestersOut": c.out, "moved": c.moved, "turned": c.turned, "fillers": c.fillers, "evicted": c.evicted,
                              "nodes": c.nodes, "seconds": secs, "tiles": names(&l, &after), "valid": bxp_engine::geometry::is_valid(&gd, &l, &b.tiles)});
        if !has(args, "--json") {
            println!("{} ({} placements tried, {:.3} s)", c.text(), c.nodes, secs);
            print!("{}", map(&gd, &l, &b.tiles, &after));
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
