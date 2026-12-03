# engine-rs: the town engine in Rust, native and WebAssembly

One implementation of the BALL x PIT town engine (save reader and writer, geometry, economy model, FastScore, harvest
simulator, aim ensembles and scores, annealing search, aim report, pocket check, helper launch, harvest cadence),
ported from `tools/` (Python + `harvest_core.c`) and proven identical to it by `tools/parity_check.py`. It is the only
engine: the web app runs it as WebAssembly (the TypeScript port `web/engine` was removed on 3 Dec).

| crate | what |
|---|---|
| `engine/` (`bxp-engine`) | the library. No I/O; `parallel` feature adds rayon. |
| `cli/` (`bxp`) | the command line: the same commands, files, text and JSON as the Python tools' parity fixtures, plus `bench` and `anneal` (one search for `tools/layout.py --engine rust`). `tools/parity_check.py` runs it against Python. |
| `wasm/` (`bxp-wasm`) | wasm-bindgen bindings: the contract API of `docs/contracts.md` section 1 (`wasm/js/engine.mjs`: `readSaveWithLaunch`, `writeSave`, `checkPlan`, `upgrades`, `validate`, `layoutOf`, `score`, `relations`, `harvestView`, `aimView`, `launchOnly`, `search`) and the web app's per-view calls (`src/app.rs`, used by `web/app/src/engine/core.ts`); `node.mjs` / `web.mjs` load it. |

The game data both read is `web/app/src/data/gamedata.json` (`tools/build_web_data.py`).

## Build and test

```sh
tools/build_engine.sh                      # one line: target/release/bxp + wasm/pkg-node + wasm/pkg-web
cd engine-rs
cargo test --release                       # unit tests (fdlibm, Python numerics, RNG, odin round trip, ...)
cargo build --release -p bxp-cli           # target/release/bxp
bash wasm/build.sh                         # wasm/pkg-node and wasm/pkg-web (wasm32-unknown-unknown + wasm-bindgen 0.2.108)
cd ..
python3 tools/parity_check.py               # every section, Rust == Python
node engine-rs/wasm/js/check.mjs             # the WASM build reads, writes and runs every view on the saves
python3 tools/bench_engines.py --out data/raw/parity/bench.md
```

Toolchain (installed in user space for this work, 2026-12-02): rustup with stable Rust and the `wasm32-unknown-unknown`
target, and `wasm-bindgen-cli` 0.2.108 (`cargo install`). No wasm-pack.

## How it stays identical

- Floats: the same operation order as Python; `fdlibm.rs` is the same fdlibm `sin`, `cos`, `atan2` Python
  uses (`tools/fdlibm.py`), so trig is bit-identical on every platform (no `f64::sin`). Python's `round`, `repr`, `%g` and `random`
  (Mersenne Twister, `gauss`, `uniform`) are reproduced in `py.rs`.
- The harvest loop (`harvest.rs`) is the packed loop of `harvest_core.c`: same packing, same event order, scratch
  buffers reused (no allocation per bounce).
- The search uses Python's PRNG (`random.Random`: MT19937 and CPython's draw algorithms) and move order, so a
  Python and a Rust search with the same seed and iteration budget follow the same trajectory (parity_check's
  `search [rust == python]` checks it seed for seed).

## What is in it (2 Dec)

Everything the Python tools do as of 2 Dec, bit for bit:

- the harvest simulator: frame-time steps (230 fps, +-10 % jitter from a splitmix64 stream salted off the run seed),
  the bottom wall as the plane y -0.5, circle colliders reaching cells beyond their footprint (`circle_overlay_cells`,
  the pack's `ov` grid), buildings completing mid-harvest (`effect1`, a Road Keeper (`kCobbler`) speeding up later
  launches), scaffold target 5, what each run read (`Seen`) and its timeline (`RunEvent`, the web app's replay);
- run-by-run reuse of simulated harvests (`reuse.rs`, `StageHarvest`), `PackBuilder` and `StockDraws`;
- the search's screen (3 of the score's runs first, `search::Screen`), scripted aim as 8 runs over +-0.05 deg
  with x exact (`harvest::SCRIPTED_AIM_DEG`: save-written launches land exactly, memory traces of 3 Dec), the launch clamped to 20-160 deg;
- goals (`--goal build|mixed|resources|...`, `--goal-weight`), build first (`--site-min-bp`, the site penalty) and
  character unlocks first, Gold Mine staffing for every unstaffed mine (`available_char`), the far-point cursor target
  in the aim report.

Since 3 Dec also the pocket check (`pocket.rs`, `bxp pocket`), the helper's own launch (`helper.rs`) and the
harvest cadence (`cadence.rs`). Python-only: the final pick among each search's last bests and the earlier plans,
`--first-hit`, `project_stock` / `forecast` / replay. `layout.py` (Rust by default) keeps those in Python and hands
every seed's search to `bxp anneal` (below).

## Rust is the only engine (3 Dec)

The web app runs on Rust (WebAssembly) only; the TypeScript engine `web/engine` is gone. The Python simulator and
scoring are frozen after the 3 Dec ports: new rules go into Rust, and Python stays as glue (save decode and writer,
remote search jobs, the helper), as `parity_check`'s reference for what it already has, and as layout.py's loud
fallback search.

Build, one line: `tools/build_engine.sh` (native `bxp`, plus `wasm/pkg-node` and `wasm/pkg-web` when the wasm32 target
and `wasm-bindgen-cli` are installed; `--native` for `bxp` only). The web build (`npm run build`) builds `pkg-web` itself
(`web/app/scripts/ensure-wasm.mjs`).

- `tools/layout.py` (and `layout_now.py`, which runs it): `DEFAULT_ENGINE = "rust"` (director, 3 Dec: Rust is the only
  engine; Python's simulator and rules are frozen). Every seed's whole search runs in ONE `bxp anneal` process
  (`cli/src/anneal.rs`, protocol 2): `--jobs` rayon threads, one scoring context per seed, so a seed and `--iters` give
  the same plan on 1 thread or 16 (`layout.py selftest`: `selftest_rust_loop`). The request carries layout.py's
  scoring options, base, tiles, budget and per seed its start, launch and aim; bxp streams JSON lines on stdout
  (`start`, `progress` every 10 s, `done`, `result`, `error`, `log`, `end`), which layout.py prints as its usual
  `[seed N] ...` lines, so a killed or timed-out run keeps the seeds already done. Python keeps the starts
  (`mixed_starts`), the final pick (`screen_seeds`: every seed's bests assessed at once on every core, a seed stops at
  its first acceptable one, which gives the serial screen's pick; it ends `--pick-seconds` after the budget), the
  reports and the save writer.
- Engine choice: layout.py asks `bxp caps` (`{"protocol", "rules", "multi_seed", "strategy_seeds"}`) and searches in
  Python only when bxp is not built or too old, the run needs a Python-only option (`--first-hit`, `--min-first-leg`,
  a frame rate when `bxp caps` has no `frame_rate`) or a scoring rule it uses is not in `engine/src/caps.rs` `RULES` yet
  (layout.py `_rules_needed`; since the 3 Dec port every rule is there but `gatherer-hut`, a Gatherer's Hut's
  mini-harvest, so only a layout with a Hut searches in Python). The pocket guard (`pocket-guard`) runs inside the Rust
  search (`pocket::guard_traps`); a run on Rust scores scripted aim at engine-rs's spread in Python too (the final pick,
  the pocket check, the reports: layout.use_rust_spread). That fallback is loud
  (a `FALLBACK` banner on stderr, `search engine: python (FALLBACK from rust: ...)`). A rule's port adds its name to
  `RULES` with the rule; nothing in layout.py changes. Benchmarks only: `LAYOUT_RUST_RULES_GAP=1` searches on Rust
  despite missing rules (the plan's `engine_rules_gap` names them).
- Frame rate: the harvest takes one step per rendered frame, at the player's monitor refresh rate with VSync on
  (notes/frame-rate.md). `layout.py --fps` / `--frame-jitter` (the player's answer) or `--frame-rate FILE` (the
  helper's `/api/status` `frame_rate`) go into the request's opts `fps` / `frame_jitter`, which `bxp anneal` scores
  with (ScoreCtx.fps); unknown: engine-rs's `DEFAULT_FPS`. The plan records it (`frame_rate`).
- Calibrated gold band (sim-trace, 3 Dec: the simulator's gold spread is ~2.5x too narrow against five traced
  harvests): `engine/src/calib.rs` `GOLD_SPREAD_FACTOR` (2.7) and `gold_band`: median -/+ Z90 x 2.7 x sd, never below
  0, shown "calibrated". layout.py's harvest check (the plan summary, layout_now) uses the same (`gold_band`; its
  selftest checks both numbers agree); the website and Buy next take it from calib.rs.
- Seed source: `engine/src/seed_hook.rs` calls `seeds::seed_starts` (engine-rs/engine/src/seeds.rs) behind the cargo
  feature `strategy-seeds` (on by default); at run time `bxp search
  --strategy-seeds`, ScoreOpts `strategySeeds`, the anneal request's `strategy_seeds`, `layout.py --strategy-seeds`.
  Each seed then starts from its start and launch, and its origin is in the result and the plan's seed rows.
- Web app: the search workers and the service worker load `engine-rs/wasm` (`web/app/src/engine/engine.worker.ts`);
  every view (score, values, harvest and aim views, best launch, Buy next, the writer) runs on it. There is no
  fallback: the site needs `wasm/pkg-web` (`npm run build` builds it, `web/app/scripts/ensure-wasm.mjs`).
- `wasm/js/search-bench.mjs`: one search in Node on the WASM build, JSON out (`tools/bench_search.py`).

## Next

1. Port the final pick, so `bxp` can run layout.py's whole search.
2. Retire `harvest_core.c` and the Python harvest loop once nothing calls them; keep Python as parity_check's
   reference until then.
