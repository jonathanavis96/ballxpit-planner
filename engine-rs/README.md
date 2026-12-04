# engine-rs: the town engine in Rust, native and WebAssembly

One implementation of the BALL x PIT town engine (save reader and writer, geometry, economy model, FastScore, harvest
simulator, aim ensembles and scores, annealing search, aim report, pocket check, helper launch, harvest cadence),
first ported from `tools/`' Python, which was deleted on 4 Dec (git history). It is the only engine: the web app runs it as
WebAssembly, the Python tools ask `bxp` (`bxp sim`, `bxp anneal`), and `tools/no_python_sim.py` keeps Python from growing one.

| crate | what |
|---|---|
| `engine/` (`bxp-engine`) | the library. No I/O; `parallel` feature adds rayon. |
| `cli/` (`bxp`) | the command line: the same commands, files, text and JSON as the Python tools' parity fixtures, plus `bench` and `anneal` (every seed's search for `tools/layout.py`) and `sim` (single layouts and harvests for the Python tools). |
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
python3 tools/parity_check.py               # save reader / writer, geometry, upgrades: the Python that stays
python3 tools/trace_check.py exact --fast --check   # recorded harvests replayed bounce for bounce
node engine-rs/wasm/js/check.mjs             # the WASM build reads, writes and runs every view on the saves
```

Toolchain (installed in user space for this work, 2026-12-02): rustup with stable Rust and the `wasm32-unknown-unknown`
target, and `wasm-bindgen-cli` 0.2.108 (`cargo install`). No wasm-pack.

## Reproducible numbers

- Floats: `fdlibm.rs` is the same fdlibm `sin`, `cos`, `atan2` as `tools/fdlibm.py`, so trig is bit-identical on every platform
  (no `f64::sin`). Python's `round`, `repr`, `%g` and `random` (Mersenne Twister, `gauss`, `uniform`) are in `py.rs`, so a seed
  is the same search everywhere.
- The harvest loop (`harvest.rs`) reuses its scratch buffers (no allocation per bounce).

## What is in it (2 Dec)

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
harvest cadence (`cadence.rs`). `layout.py` orchestrates: starts, the final pick's order, reports, the save writer.

## Rust is the only engine (3 Dec)

The web app and every Python tool run on it; nothing in Python simulates, scores or searches (4 Dec).

Build, one line: `tools/build_engine.sh` (native `bxp`, plus `wasm/pkg-node` and `wasm/pkg-web` when the wasm32 target
and `wasm-bindgen-cli` are installed; `--native` for `bxp` only). The web build (`npm run build`) builds `pkg-web` itself
(`web/app/scripts/ensure-wasm.mjs`).

- `tools/layout.py` (and `layout_now.py`, which runs it): every seed's whole search runs in ONE `bxp anneal` process
  (`cli/src/anneal.rs`, protocol 2): `--jobs` rayon threads, one scoring context per seed, so a seed and `--iters` give
  the same plan on 1 thread or 16 (`layout.py selftest`: `selftest_rust_loop`). The request carries layout.py's
  scoring options, base, tiles, budget and per seed its start, launch and aim; bxp streams JSON lines on stdout
  (`start`, `progress` every 10 s, `done`, `result`, `error`, `log`, `end`), which layout.py prints as its usual
  `[seed N] ...` lines, so a killed or timed-out run keeps the seeds already done. Python keeps the starts
  (`mixed_starts`), the final pick (`screen_seeds`: every seed's bests assessed at once on every core, a seed stops at
  its first acceptable one, which gives the serial screen's pick; it ends `--pick-seconds` after the budget), the
  reports and the save writer.
- layout.py asks `bxp caps` first: a bxp that is not built, too old, or without a scoring rule the run uses (`engine/src/caps.rs`
  `RULES`) ends the run with the reason. Benchmarks only: `LAYOUT_RUST_RULES_GAP=1` searches despite missing rules (the plan's
  `engine_rules_gap` names them).
- `bxp sim` (`cli/src/simserver.rs`): a line server; one request per line for harvests of one town (`runs`, with event logs) or for
  a layout (`score`: `what` = score, total, relations, values, pick_staff, best_launch, helper_launch, hut_aim).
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
