//! The one search's seeds (Director, 4 Dec 21:5x: one seed list for the website's and helper's search and layout.py): the
//! starts and moves layout.py's search had, ordered by how often each kind of start won (kinds()), cut at the run's number
//! of searches, which is the machine's cores. layout.py asks for this list (`bxp sim` ask "one_search_seeds"); the
//! website's search (layout.rs search, SearchOpts.mix / mix_base) takes its k-th entry. Measured 4 Dec 21:4x: the earlier
//! literal list (one search per core plus 9 extra seeds) lost up to 9 % at the same wall time on 6 cores.

/// What one seed starts from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    /// harvester-pack recipe v (clusters.rs PACK_RECIPES: on an Iron Fortress cluster or on the save), else the save
    Pack(usize),
    /// the v-th Iron Fortress cluster (clusters.rs fortress_start), else the save
    Cluster(usize),
    /// the save's own layout
    Save,
    /// a random layout (clusters.rs random_start)
    Random,
    /// the v-th Iron Fortress hub (seeds.rs strategy_start Hub), else the save
    Hub(usize),
    /// zoned, funnel, top-block starts (zones.rs), with ruin-and-recreate and block moves
    Zone(usize),
    Funnel(usize),
    TopFree(usize),
    /// the save annealed at a low temperature (POLISH_T0 down to the default end)
    Polish(usize),
    /// the Iron Fortress among its build sites and the Wishing Well's wedge pocket beside it (zones.rs wellfort_start),
    /// only in a town that has both (Facts.wellfort)
    WellFort(usize),
    /// the launch into the slot beside an unbought plot (zones.rs gap_start), only in a town with one (Facts.gap)
    Gap(usize),
    /// strategy seeds (seeds.rs strategy_start, STRATEGY_SEEDS): the Gold Mines into dead-end pockets by the piece table
    Pocket(usize),
    /// ... the stone boulders onto the bounce area's wall, the harvesters packed
    Stone(usize),
    /// ... every piece where the piece table values it most
    Table(usize),
}

impl Kind {
    /// layout.py's name for the kind (`bxp sim` ask "one_search_seeds") and its variant.
    pub fn name(self) -> (&'static str, usize) {
        use Kind::*;
        match self {
            Pack(v) => ("pack", v),
            Cluster(v) => ("cluster", v),
            Save => ("save", 0),
            Random => ("random", 0),
            Hub(v) => ("hub", v),
            Zone(v) => ("zone", v),
            Funnel(v) => ("funnel", v),
            TopFree(v) => ("topfree", v),
            Polish(v) => ("polish", v),
            WellFort(v) => ("wellfort", v),
            Gap(v) => ("gap", v),
            Pocket(v) => ("pocket", v),
            Stone(v) => ("stone", v),
            Table(v) => ("table", v),
        }
    }

    /// The kind a name gives (Kind::name), variant 0.
    pub fn named(name: &str) -> Option<Kind> {
        use Kind::*;
        Some(match name {
            "pack" => Pack(0),
            "cluster" => Cluster(0),
            "save" => Save,
            "random" => Random,
            "hub" => Hub(0),
            "zone" => Zone(0),
            "funnel" => Funnel(0),
            "topfree" => TopFree(0),
            "polish" => Polish(0),
            "wellfort" => WellFort(0),
            "gap" => Gap(0),
            "pocket" => Pocket(0),
            "stone" => Stone(0),
            "table" => Table(0),
            _ => return None,
        })
    }
}

/// What a town offers the starts that only some towns can use (facts()); without them (Facts::default()) the list is the
/// one every town had before 7 Dec.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Facts {
    /// one-run scoring, a Wishing Well, an active Iron Fortress and a build site (zones.rs wellfort_start can run)
    pub wellfort: bool,
    /// one-run scoring and a slot beside an unbought plot at the launch line (zones.rs gap_columns)
    pub gap: bool,
}

/// The facts of a town's layout `l` on `tiles` under `ctx`'s scoring.
pub fn facts(ctx: &crate::score::ScoreCtx, l: &[crate::geometry::Bld], tiles: &crate::geometry::Tiles) -> Facts {
    if !ctx.det() {
        return Facts::default();
    }
    let gd = &*ctx.gd;
    let well = l.iter().any(|b| !b.planned && crate::geometry::cells_of(gd, b).len() == 1 && crate::harvest::HULLS.iter().any(|(t, _)| *t == b.ty));
    let wellfort = well
        && crate::seeds::fortress_of(ctx, l).is_some()
        && l.iter().any(|b| !b.planned && crate::economy::needs_bp(&b.state) && b.ty != "kBrickHouse");
    Facts { wellfort, gap: !crate::zones::gap_columns(tiles).is_empty() }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Seed {
    pub kind: Kind,
    /// searched in hand aim (its best is still judged in the run's aim)
    pub hand: bool,
    /// its start gets the Wishing Well's wedge pocket (zones.rs pocket_start: the Well into the bottom row and the launch
    /// into the wedge under it; one-run scoring only, a town without a Well is unchanged): POCKET_ALL
    pub pocket: bool,
}

/// Every seed searched in helper aim starts with the wedge pocket (layout.py --pocket-seeds all as the default; the site's
/// search the same). On (7 Dec 20:5x, the maintainer: the wedge in every search): on his live save at his 1/25 s frames,
/// --pocket-seeds all against main, 8 paired searches at 12,000 moves: +572 (+0.25 %), se 3,801 (1.64 %), 4 of 8 better
/// (tools/ab.py, look 1). Measured: notes/search-starts-7dec.md.
pub const POCKET_ALL: bool = true;

/// WEDGE LOCK (zones::lock_any; 7 Dec: "lock the wedge"): every helper-aim search keeps the town's wedge (the
/// Wishing Well's, else a gap wedge beside an unbought plot) and the launch in it for the whole search; a town with
/// neither searches as before. On (8 Dec, director: ship it; his town at 25 and 172 Hz, the whole crew at top speed by
/// 6.2 / 5.5 s). layout.py --lock-wedge on|off overrides; the site's and the helper's search use this. The 16-pair A/Bs
/// decide whether it stays on for everyone (notes/wedge-lock.md).
pub const LOCK_WEDGE: bool = true;

/// The kinds of start, each with its win rate (wins per seed it ran as: notes/start-order.md, tools/start_tally.py over
/// ~/.local/state/bxp/start-kinds.jsonl, 307 searches to 4 Dec 23:5x) and its variants in turn. zoned 134 wins in 277
/// seeds, funnel 63/290, top block 27/162, fortress 27/173, current layout 28/204, pack 2/22, polish 14/252, random 0/80.
/// Win rates of the starts added on 7 Dec (notes/search-starts-7dec.md). The gap start never won (forced first on three
/// towns with an unbought plot, 4 seeds each at 12,000 moves: 10 of 12 picks lower, -0.8 % on average): rate 0, so it is
/// an option (layout.py --force-start gap), not in the list. A kind of rate 0 is left out of the list.
/// The Well + Fortress start, forced first on his 7 Dec save (8 seeds): at 1/172 s frames it gave the pick in 6 of 16
/// searches (12,000 moves: +7,893, se 9,720; 60,000: +3,251, se 4,750), but his harvests run at 1/25 s (the helper's Fast
/// harvest), and there it lost: 1 of 8 picks better, -10,642 (se 4,485) at 12,000 moves. Rate 0: an option only
/// (layout.py --force-start wellfort), not in the list.
pub const WELLFORT_RATE: f64 = 0.0;

/// STRATEGY SEEDS (seeds.rs seed_starts' rotation, layout.py --strategy-seeds before 8 Dec): the run's k-th seed starts
/// from STRATEGY_ROTATION[k % 6], the k / 6-th variant of its kind (the Iron Fortress hub, the Gold Mine pocket, compact
/// stone, the piece table, the save, a random layout), instead of the win-rate list (kinds_for). One list for layout.py
/// (`bxp sim` ask "one_search_seeds"), the helper's and the website's search (layout.rs search, SearchOpts.mix); ScoreOpts
/// strategySeeds overrides it (layout.py `--one-search-opt strategySeeds=true`, A/B tests). OFF: his town -0.19 % and the
/// 12 towns -16 % at whole-search level (8 Dec; no zoned starts, which some towns need): notes/search-options-off.md.
pub const STRATEGY_SEEDS: bool = false;

/// The strategy seeds' kinds in turn (seeds.rs ROTATION).
pub const STRATEGY_ROTATION: [&str; 6] = ["hub", "pocket", "stone", "table", "save", "random"];
pub const GAP_RATE: f64 = 0.0;

pub fn kinds(scripted: bool) -> Vec<(f64, Vec<Seed>)> {
    kinds_for(scripted, Facts::default())
}

/// kinds() with the starts only some towns can use, each listed where its rate puts it (after the kinds of the same rate).
pub fn kinds_for(scripted: bool, facts: Facts) -> Vec<(f64, Vec<Seed>)> {
    use Kind::*;
    let s = |k| Seed { kind: k, hand: false, pocket: false };
    // No hand-aim seed in a helper-aim search (8 Dec, the maintainer: "why would we keep a hand aim in the helper?"): its slot
    // goes to the next exact-aim seed by win rate (locked when the town has a wedge). A hand-aim search keeps its own list.
    let _ = scripted;
    let current = vec![s(Save)];
    let mut ks = vec![
        (134.0 / 277.0, vec![s(Zone(0)), s(Zone(1)), s(Zone(2)), s(Zone(3))]),
        (63.0 / 290.0, vec![s(Funnel(0)), s(Funnel(1))]),
        (27.0 / 162.0, vec![s(TopFree(0)), s(TopFree(1))]),
        (27.0 / 173.0, vec![s(Pack(0)), s(Cluster(0)), s(Hub(0)), s(Pack(1)), s(Cluster(1)), s(Hub(1)), s(Pack(3)), s(Pack(5))]),
        (28.0 / 204.0, current),
        (2.0 / 22.0, vec![s(Pack(2)), s(Pack(4))]),
        (14.0 / 252.0, vec![s(Polish(0)), s(Polish(1))]),
        (0.0, vec![s(Random)]),
    ];
    // (inserted after kind 0, whose list never runs out, so the D'Hondt order below stays the same for the others)
    let mut extra: Vec<(f64, Vec<Seed>)> = Vec::new();
    if facts.wellfort && WELLFORT_RATE > 0.0 {
        extra.push((WELLFORT_RATE, vec![s(WellFort(0))])); // one seed, as measured (variant 1: --force-start only)
    }
    if facts.gap && GAP_RATE > 0.0 {
        extra.push((GAP_RATE, vec![s(Gap(0)), s(Gap(1))]));
    }
    for e in extra {
        let at = ks.iter().skip(1).position(|k| k.0 < e.0).map(|p| p + 1).unwrap_or(ks.len());
        ks.insert(at, e);
    }
    ks
}

/// The n seeds of a run with n searches (n = the cores; director, 4 Dec 23:5x, A1): seeds go to the kinds in proportion
/// to their win rates, each next seed to the kind whose rate / (its seeds so far + 1) is highest (D'Hondt; a tie goes to
/// the kind listed first), that kind's next variant. Zoned has no last variant (Zone(4), Zone(5), ...); a kind out of
/// variants drops out. The list for n is the first n of the list for any larger n.
pub fn seeds(n: usize, scripted: bool) -> Vec<Seed> {
    seeds_for(n, scripted, Facts::default(), None)
}

/// seeds() for a town with `facts`; `force` (layout.py --force-start, a comparison run) puts that kind's first variant
/// first, ahead of the list (which then loses its last seed). A forced kind the town cannot use is still asked for: its
/// start says why it does not fit and the seed starts from the save.
pub fn seeds_for(n: usize, scripted: bool, facts: Facts, force: Option<Kind>) -> Vec<Seed> {
    seeds_with(n, scripted, facts, force, STRATEGY_SEEDS)
}

/// seeds_for() with the list chosen: `strategy` the strategy seeds (STRATEGY_SEEDS), else the win-rate list.
pub fn seeds_with(n: usize, scripted: bool, facts: Facts, force: Option<Kind>, strategy: bool) -> Vec<Seed> {
    let mut out = if strategy { strategy_list(n) } else { seeds_list(n, scripted, facts) };
    if let Some(k) = force {
        out.retain(|x| x.kind != k || x.hand);
        out.insert(0, Seed { kind: k, hand: false, pocket: false });
        out.truncate(n.max(1));
    }
    for x in out.iter_mut() {
        x.pocket = POCKET_ALL && scripted && !x.hand;
    }
    out
}

/// The strategy seeds' first n (STRATEGY_SEEDS): seed k takes STRATEGY_ROTATION[k % 6], variant k / 6 (as seeds.rs
/// seed_starts numbers a strategy's variants), so a run's list is the start of a longer run's.
fn strategy_list(n: usize) -> Vec<Seed> {
    (0..n.max(1))
        .map(|k| {
            let v = k / STRATEGY_ROTATION.len();
            let kind = match STRATEGY_ROTATION[k % STRATEGY_ROTATION.len()] {
                "hub" => Kind::Hub(v),
                "pocket" => Kind::Pocket(v),
                "stone" => Kind::Stone(v),
                "table" => Kind::Table(v),
                "save" => Kind::Save,
                _ => Kind::Random,
            };
            Seed { kind, hand: false, pocket: false }
        })
        .collect()
}

fn seeds_list(n: usize, scripted: bool, facts: Facts) -> Vec<Seed> {
    let ks = kinds_for(scripted, facts);
    let mut used = vec![0usize; ks.len()];
    let mut out = Vec::with_capacity(n.max(1));
    while out.len() < n.max(1) {
        let mut best: Option<(usize, f64)> = None;
        for (k, (rate, vars)) in ks.iter().enumerate() {
            let open = k == 0 || used[k] < vars.len();
            if !open {
                continue;
            }
            let q = rate / (used[k] + 1) as f64;
            if best.is_none_or(|(_, b)| q > b) {
                best = Some((k, q));
            }
        }
        let k = best.map(|(k, _)| k).unwrap_or(0);
        let sd = ks[k].1.get(used[k]).copied().unwrap_or(Seed { kind: Kind::Zone(used[k]), hand: false, pocket: false });
        used[k] += 1;
        out.push(sd);
    }
    out
}

/// Whether a kind uses ruin-and-recreate and block moves (layout.py: the zoned, funnel and top-block seeds).
pub fn ruins(k: Kind) -> bool {
    matches!(k, Kind::Zone(_) | Kind::Funnel(_) | Kind::TopFree(_) | Kind::WellFort(_) | Kind::Gap(_))
}

/// The names of the kinds that get ruin-and-recreate and block moves (ruins), for layout.py (bxp anneal's caps
/// "ruin_kinds"): it passes them on and keeps no table of its own.
pub fn ruin_kind_names() -> Vec<&'static str> {
    ["pack", "cluster", "save", "random", "hub", "zone", "funnel", "topfree", "polish", "wellfort", "gap", "pocket", "stone", "table"]
        .into_iter()
        .filter(|n| Kind::named(n).is_some_and(ruins))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use Kind::*;

    /// the win-rate list (kinds_for), whatever STRATEGY_SEEDS says
    fn seeds(n: usize, scripted: bool) -> Vec<Seed> {
        seeds_with(n, scripted, Facts::default(), None, false)
    }
    fn seeds_for(n: usize, scripted: bool, facts: Facts, force: Option<Kind>) -> Vec<Seed> {
        seeds_with(n, scripted, facts, force, false)
    }

    #[test]
    fn strategy_seeds_in_turn() {
        let s: Vec<Kind> = seeds_with(13, true, Facts::default(), None, true).iter().map(|x| x.kind).collect();
        assert_eq!(s, vec![Hub(0), Pocket(0), Stone(0), Table(0), Save, Random, Hub(1), Pocket(1), Stone(1), Table(1), Save, Random, Hub(2)]);
        // every seed in helper aim gets the wedge pocket, as in the win-rate list
        assert!(seeds_with(6, true, Facts::default(), None, true).iter().all(|x| x.pocket && !x.hand));
        assert_eq!(seeds_with(40, true, Facts { wellfort: true, gap: true }, None, true)[..9], seeds_with(9, true, Facts::default(), None, true)[..]);
        // forced first, the same length
        let g = seeds_with(6, true, Facts::default(), Some(Zone(0)), true);
        assert_eq!(g[0].kind, Zone(0));
        assert_eq!(g.len(), 6);
        // the default list is the one STRATEGY_SEEDS names
        assert_eq!(super::seeds_for(8, true, Facts::default(), None), seeds_with(8, true, Facts::default(), None, STRATEGY_SEEDS));
        for k in [Pocket(0), Stone(0), Table(0)] {
            assert_eq!(Kind::named(k.name().0), Some(k));
            assert!(!ruins(k));
        }
    }

    #[test]
    fn seeds_in_proportion_to_win_rates() {
        let s: Vec<Kind> = seeds(8, true).iter().map(|x| x.kind).collect();
        assert_eq!(s, vec![Zone(0), Zone(1), Funnel(0), TopFree(0), Zone(2), Pack(0), Save, Zone(3)]);
        let s16 = seeds(16, true);
        assert_eq!(s16.iter().map(|x| x.kind).collect::<Vec<_>>()[8..15], [Funnel(1), Zone(4), Pack(2), TopFree(1), Zone(5), Cluster(0), Zone(6)]);
        // no hand-aim seed in a helper-aim search (8 Dec): the list is the hand-aim search's, all exact aim
        assert!(s16.iter().all(|x| !x.hand));
        assert_eq!(s16.iter().map(|x| x.kind).collect::<Vec<_>>(), seeds(16, false).iter().map(|x| x.kind).collect::<Vec<_>>());
        assert_eq!(seeds(1, true).len(), 1);
        // the list for n is the start of the list for a larger n
        assert_eq!(seeds(40, true)[..23], seeds(23, true)[..]);
        // no seed twice
        let all = seeds(40, true);
        let mut k: Vec<String> = all.iter().map(|x| format!("{:?}{}", x.kind, x.hand)).collect();
        k.sort();
        k.dedup();
        assert_eq!(k.len(), 40);
        // a town without a Wishing Well + Fortress or an unbought plot keeps that list exactly
        assert_eq!(seeds_for(40, true, Facts::default(), None), all);
    }

    #[test]
    fn town_starts_only_where_they_fit_and_forced_first() {
        let f = Facts { wellfort: true, gap: true };
        let s: Vec<Kind> = seeds_for(8, true, f, None).iter().map(|x| x.kind).collect();
        assert_eq!(s.contains(&WellFort(0)), WELLFORT_RATE > 0.0, "{s:?}");
        assert_eq!(seeds_for(40, true, f, None).iter().any(|x| x.kind == Gap(0)), GAP_RATE > 0.0);
        assert!(!seeds_for(40, true, Facts::default(), None).iter().any(|x| matches!(x.kind, WellFort(_) | Gap(_))));
        // the other kinds keep their order among themselves
        let rest: Vec<Kind> = seeds_for(12, true, f, None).iter().map(|x| x.kind).filter(|k| !matches!(k, WellFort(_) | Gap(_))).collect();
        let plain: Vec<Kind> = seeds(12, true).iter().map(|x| x.kind).collect();
        assert_eq!(rest[..], plain[..rest.len()]);
        // forced: first, the rest as the town's list without it, the same length
        let g = seeds_for(8, true, Facts::default(), Some(Gap(0)));
        assert_eq!(g[0].kind, Gap(0));
        assert_eq!(g.len(), 8);
        assert_eq!(g[1..], seeds(7, true)[..]);
        let w = seeds_for(8, true, f, Some(WellFort(0)));
        assert_eq!(w.iter().filter(|x| x.kind == WellFort(0)).count(), 1);
        assert_eq!(w[0].kind, WellFort(0));
        for k in [WellFort(0), Gap(0), Zone(0), Save] {
            assert_eq!(Kind::named(k.name().0), Some(k));
        }
    }
}
