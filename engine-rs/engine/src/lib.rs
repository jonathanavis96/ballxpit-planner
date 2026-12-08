//! BALL x PIT town engine in Rust: one implementation of the save reader and writer, geometry, the economy model,
//! the harvest simulator, the aim ensembles and scores, the annealing search and the aim report, bit-identical with
//! the Python tools (tools/) and the TypeScript engine (web/engine/). Built natively (CLI `bxp`, threads with rayon)
//! and as WebAssembly (engine-rs/wasm).

// Index loops and explicit counters mirror the Python and TypeScript code line for line (parity is easier to review).
#![allow(clippy::needless_range_loop, clippy::explicit_counter_loop)]

pub mod bits;
pub mod cadence;
pub mod calib;
pub mod clusters;
pub mod caps;
pub mod decode;
pub mod economy;
pub mod elite;
pub mod enclosed;
pub mod fastscore;
pub mod finish;
pub mod rounds;
pub mod fdlibm;
pub mod gamedata;
pub mod gatherer;
pub mod keep;
pub mod geometry;
pub mod harvest;
pub mod held;
pub mod helper;
pub mod layout;
pub mod buynext;
pub mod odin;
pub mod onesearch;
pub mod order;
pub mod pocket;
pub mod polypieces;
pub mod preview;
pub mod py;
pub mod reach;
pub mod reuse;
pub mod rng;
pub mod rules;
pub mod runs;
pub mod score;
pub mod search;
pub mod seed_hook;
pub mod seeds;
pub mod sim;
pub mod staffing;
pub mod tidy;
pub mod town;
pub mod towntick;
pub mod upgrades;
pub mod wedge;
pub mod websearch;
pub mod writer;
pub mod zones;

pub use gamedata::GameData;
pub use town::{Launch, Town};
