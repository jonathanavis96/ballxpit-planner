//! The search's optional seed source: strategy seeds (engine-rs/engine/src/seeds.rs, `seeds::seed_starts`) choose
//! each seed's start layout and launch before its annealing loop. Off by default at run time (ScoreOpts
//! `strategy_seeds`, `bxp search --strategy-seeds`, `bxp anneal`'s request `strategy_seeds`, layout.py
//! --strategy-seeds); at build time the cargo feature `strategy-seeds` is on by default (seeds.rs is on main, #50), and
//! a build with `--no-default-features` says so at the call; each search then starts where it would have.
//! `bxp caps` reports `strategy_seeds`.

use crate::geometry::{Bld, Tiles};
use crate::score::ScoreCtx;
use crate::town::Launch;

/// One seed's start from the seed source (seeds::SeedStart, by value).
#[derive(Clone, Debug)]
pub struct SeedStartOut {
    pub seed: u32,
    pub layout: Vec<Bld>,
    pub launch: Launch,
    /// where the start came from, for the plan's per-seed rows ("strategy: ...")
    pub origin: String,
}

/// Whether this build has the seed source (cargo feature `strategy-seeds`).
pub const AVAILABLE: bool = cfg!(feature = "strategy-seeds");

/// Default time for seeds::seed_starts' table, in ms.
pub const TABLE_MS: f64 = 3000.0;

/// seeds::seed_starts for `seeds` (one start per seed, in order); Err when this build has no seed source.
#[allow(clippy::too_many_arguments)]
#[cfg(feature = "strategy-seeds")]
pub fn strategy_starts(
    ctx: &ScoreCtx,
    start: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    launch: &Launch,
    seeds: &[u32],
    table_ms: f64,
    table_trials: usize,
    log: &mut dyn FnMut(String),
) -> Result<Vec<SeedStartOut>, String> {
    let ss = crate::seeds::seed_starts(ctx, start, tiles, base, launch, seeds, table_ms, table_trials, log);
    if ss.len() != seeds.len() {
        return Err(format!("seeds::seed_starts gave {} starts for {} seeds", ss.len(), seeds.len()));
    }
    Ok(ss.into_iter().map(|s| SeedStartOut { seed: s.seed, layout: s.layout, launch: s.launch, origin: s.origin }).collect())
}

/// seeds::seed_starts for `seeds` (one start per seed, in order); Err when this build has no seed source.
#[allow(clippy::too_many_arguments)]
#[cfg(not(feature = "strategy-seeds"))]
pub fn strategy_starts(
    _ctx: &ScoreCtx,
    _start: &[Bld],
    _tiles: &Tiles,
    _base: &[Bld],
    _launch: &Launch,
    _seeds: &[u32],
    _table_ms: f64,
    _table_trials: usize,
    _log: &mut dyn FnMut(String),
) -> Result<Vec<SeedStartOut>, String> {
    Err("this bxp is built without strategy seeds (cargo feature strategy-seeds, engine-rs/engine/src/seeds.rs)".into())
}

/// seeds::named_starts: a start for each (seed, strategy name, its own variant if given) of a request (None: that strategy does not fit, or an
/// unknown name); Err when this build has no seed source.
#[allow(clippy::too_many_arguments)]
#[cfg(feature = "strategy-seeds")]
pub fn named_starts(
    ctx: &ScoreCtx,
    start: &[Bld],
    tiles: &Tiles,
    base: &[Bld],
    launch: &Launch,
    named: &[(u32, String, Option<usize>)],
    table_seed: Option<u32>,
    table_ms: f64,
    table_trials: usize,
    log: &mut dyn FnMut(String),
) -> Result<Vec<Option<SeedStartOut>>, String> {
    let mut kinds = Vec::new();
    let mut at = Vec::new();
    let given: Vec<(u32, usize)> = named.iter().filter_map(|(seed, _, v)| v.map(|v| (*seed, v))).collect();
    for (k, (seed, name, _)) in named.iter().enumerate() {
        match crate::seeds::strategy_named(name) {
            Some(s) => {
                kinds.push((*seed, s));
                at.push(k);
            }
            None => log(format!("seed {}: no strategy {:?} (hub, pocket, stone, table, zone); it starts from the request's start", seed, name)),
        }
    }
    let ss = crate::seeds::named_starts(ctx, start, tiles, base, launch, &kinds, &given, table_seed, table_ms, table_trials, log);
    let mut out: Vec<Option<SeedStartOut>> = vec![None; named.len()];
    for (k, s) in at.into_iter().zip(ss) {
        out[k] = s.map(|s| SeedStartOut { seed: s.seed, layout: s.layout, launch: s.launch, origin: s.origin });
    }
    Ok(out)
}

/// seeds::named_starts: Err, this build has no seed source.
#[allow(clippy::too_many_arguments)]
#[cfg(not(feature = "strategy-seeds"))]
pub fn named_starts(
    _ctx: &ScoreCtx,
    _start: &[Bld],
    _tiles: &Tiles,
    _base: &[Bld],
    _launch: &Launch,
    _named: &[(u32, String, Option<usize>)],
    _table_seed: Option<u32>,
    _table_ms: f64,
    _table_trials: usize,
    _log: &mut dyn FnMut(String),
) -> Result<Vec<Option<SeedStartOut>>, String> {
    Err("this bxp is built without strategy seeds (cargo feature strategy-seeds, engine-rs/engine/src/seeds.rs)".into())
}
