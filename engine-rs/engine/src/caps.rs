//! What `bxp anneal` can score, for tools/layout.py's engine choice (`bxp caps`; layout.rust_engine_problem).
//!
//! layout.py names each scoring rule it has beyond the score engine-rs was proven identical on (tools/parity_check.py)
//! and asks `bxp caps` which of them engine-rs implements: a run that needs a rule missing here searches in Python and
//! says which rule. The port of a rule adds its name here in the same change as the rule (with parity_check 0 FAIL);
//! nothing else in layout.py changes, and its searches then run on Rust by themselves.

/// The request / result protocol of `bxp anneal` (2: several seeds per process, JSON-lines events on stdout).
pub const PROTOCOL: u32 = 2;

/// The rules of layout.RUST_RULES that engine-rs implements, by layout.py's names:
///
/// | name | layout.py's rule |
/// |---|---|
/// | `economy-3dec` | economy.DEFAULT_OPTS of 3 Dec (tile rule penalty 400, dead_min_hit, site_range_harvests, ...) |
/// | `tile-rule-3dec` | the bounce-path resource-tile rule (economy.tile_rule as of 3 Dec) |
/// | `tile-rule-opts` | --dead-penalty / --dead-min-bounces overrides honoured |
/// | `site-jobs` | build sites for their job (opts site_job_penalty) |
/// | `fortress-hub` | Iron Fortress hub (fort_site_penalty, fort_hub_weight) |
/// | `walls-earn` | walls that earn (inert_bounce_penalty) |
/// | `compact` | compact (frag_penalty) |
/// | `market-floor` | the Market value floor (economy.market_floor) |
/// | `red-preview` | launches the game previews red are never chosen (FirstBounce, preview_red) |
/// | `red-preview-search` | the search itself never keeps a red-preview launch (search::AnnealOpts launch_rule) |
/// | `pocket-guard` | a new best that traps a worker is not kept (opts pocket_guard) |
/// | `cover-traps` | the score's trap check and cover slots (opts trap_bounces, cover_slot_share; rules::cover_slots) |
/// | `gatherer-hut` | the Gatherer's Hut mini-harvest (tools/gatherer_hut.py's relations layer; gatherer.rs) |
/// | `staffing` | the launch may carry who works the Gold Mines, and the search changes it (opts staffing; staffing.rs) |
/// Every rule since rust-search-2 (3 Dec): the rules of 3 Dec in #59 (parity_check --engines rust 0 FAIL), the
/// Gatherer's Hut after them.
pub const RULES: &[&str] = &[
    "economy-3dec",
    "tile-rule-3dec",
    "tile-rule-opts",
    "site-jobs",
    "fortress-hub",
    "walls-earn",
    "compact",
    "market-floor",
    "red-preview",
    "red-preview-search",
    "pocket-guard",
    "cover-traps",
    "gatherer-hut",
    "staffing",
];
