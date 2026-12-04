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
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Seed {
    pub kind: Kind,
    /// searched in hand aim (its best is still judged in the run's aim)
    pub hand: bool,
}

/// The kinds of start, each with its win rate (wins per seed it ran as: notes/start-order.md, tools/start_tally.py over
/// ~/.local/state/bxp/start-kinds.jsonl, 307 searches to 4 Dec 23:5x) and its variants in turn. zoned 134 wins in 277
/// seeds, funnel 63/290, top block 27/162, fortress 27/173, current layout 28/204, pack 2/22, polish 14/252, random 0/80.
pub fn kinds(scripted: bool) -> Vec<(f64, Vec<Seed>)> {
    use Kind::*;
    let s = |k| Seed { kind: k, hand: false };
    let mut current = vec![s(Save)];
    if scripted {
        current.push(Seed { kind: Save, hand: true });
    }
    vec![
        (134.0 / 277.0, vec![s(Zone(0)), s(Zone(1)), s(Zone(2)), s(Zone(3))]),
        (63.0 / 290.0, vec![s(Funnel(0)), s(Funnel(1))]),
        (27.0 / 162.0, vec![s(TopFree(0)), s(TopFree(1))]),
        (27.0 / 173.0, vec![s(Pack(0)), s(Cluster(0)), s(Hub(0)), s(Pack(1)), s(Cluster(1)), s(Hub(1)), s(Pack(3)), s(Pack(5))]),
        (28.0 / 204.0, current),
        (2.0 / 22.0, vec![s(Pack(2)), s(Pack(4))]),
        (14.0 / 252.0, vec![s(Polish(0)), s(Polish(1))]),
        (0.0, vec![s(Random)]),
    ]
}

/// The n seeds of a run with n searches (n = the cores; director, 4 Dec 23:5x, A1): seeds go to the kinds in proportion
/// to their win rates, each next seed to the kind whose rate / (its seeds so far + 1) is highest (D'Hondt; a tie goes to
/// the kind listed first), that kind's next variant. Zoned has no last variant (Zone(4), Zone(5), ...); a kind out of
/// variants drops out. The list for n is the first n of the list for any larger n.
pub fn seeds(n: usize, scripted: bool) -> Vec<Seed> {
    let ks = kinds(scripted);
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
        let sd = ks[k].1.get(used[k]).copied().unwrap_or(Seed { kind: Kind::Zone(used[k]), hand: false });
        used[k] += 1;
        out.push(sd);
    }
    out
}

/// Whether a kind uses ruin-and-recreate and block moves (layout.py: the zoned, funnel and top-block seeds).
pub fn ruins(k: Kind) -> bool {
    matches!(k, Kind::Zone(_) | Kind::Funnel(_) | Kind::TopFree(_))
}

#[cfg(test)]
mod tests {
    use super::*;
    use Kind::*;

    #[test]
    fn seeds_in_proportion_to_win_rates() {
        let s: Vec<Kind> = seeds(8, true).iter().map(|x| x.kind).collect();
        assert_eq!(s, vec![Zone(0), Zone(1), Funnel(0), TopFree(0), Zone(2), Pack(0), Save, Zone(3)]);
        let s16 = seeds(16, true);
        assert_eq!(s16.iter().map(|x| x.kind).collect::<Vec<_>>()[8..], [Funnel(1), Zone(4), Pack(2), TopFree(1), Zone(5), Cluster(0), Zone(6), Save]);
        assert!(s16[15].hand && !s16[6].hand);
        assert_eq!(s16.iter().filter(|x| x.hand).count(), 1);
        assert!(seeds(16, false).iter().all(|x| !x.hand));
        assert_eq!(seeds(1, true).len(), 1);
        // the list for n is the start of the list for a larger n
        assert_eq!(seeds(40, true)[..23], seeds(23, true)[..]);
        // no seed twice
        let all = seeds(40, true);
        let mut k: Vec<String> = all.iter().map(|x| format!("{:?}{}", x.kind, x.hand)).collect();
        k.sort();
        k.dedup();
        assert_eq!(k.len(), 40);
    }
}
