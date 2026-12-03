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
`--first-hit`, `--fps` / `--frame-jitter`, `project_stock` / `forecast` / replay. `layout.py --engine rust` keeps
those in Python and hands each search to `bxp anneal` (below).

## Rust is the only engine (3 Dec)

The web app runs on Rust (WebAssembly) only; the TypeScript engine `web/engine` is gone. The Python simulator and
scoring are frozen after the 3 Dec ports: new rules go into Rust, and Python stays as glue (save decode and writer,
remote search jobs, the helper) and as `parity_check`'s reference for what it already has.

Build, one line: `tools/build_engine.sh` (native `bxp`, plus `wasm/pkg-node` and `wasm/pkg-web` when the wasm32 target
and `wasm-bindgen-cli` are installed; `--native` for `bxp` only). The web build (`npm run build`) builds `pkg-web` itself
(`web/app/scripts/ensure-wasm.mjs`).

- `tools/layout.py` (and `layout_now.py`, which runs it; pass `--engine rust` through): `DEFAULT_ENGINE = "python"`.
  With `--engine rust` every search (each seed's, and the stage-2 placement) runs as `bxp anneal --request FILE --out
  FILE`: the request carries the start, base, tiles, launch and layout.py's scoring options; the result the best layout,
  its score and launch, the search's last 40 bests (for the final pick) and its counters. It prints `search engine: ...`
  at the start and `search engine used: ...` at the end, and writes `engine` in the plan JSON (`layout_now.py` prints
  it). When `bxp` is not built, or the run needs a Python-only option (`--first-hit`, `--fps`, `--frame-jitter`), it
  searches in Python + C and prints why (`search engine: python (... is not built ...)`). Test: `layout.py selftest`
  (`selftest_engine`: the default is python; `--engine rust` without `bxp` falls back to python).
- Web app: the search workers and the service worker load `engine-rs/wasm` (`web/app/src/engine/engine.worker.ts`);
  every view (score, values, harvest and aim views, best launch, Buy next, the writer) runs on it. There is no
  fallback: the site needs `wasm/pkg-web` (`npm run build` builds it, `web/app/scripts/ensure-wasm.mjs`).
- `wasm/js/search-bench.mjs`: one search in Node on the WASM build, JSON out (`tools/bench_search.py`).

## Next

1. Port the final pick, so `bxp` can run layout.py's whole search.
2. Retire `harvest_core.c` and the Python harvest loop once nothing calls them; keep Python as parity_check's
   reference until then.
