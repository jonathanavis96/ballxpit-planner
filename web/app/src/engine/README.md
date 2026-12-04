# The engine seam

`index.ts` picks the engine in one line: `./local`, engine-rs (the Rust engine) compiled to WebAssembly, running in this browser in Web Workers, with
no adapter and no network. Since 3 Dec it is the only engine: web/engine (the TypeScript port) is gone, and there is no
fallback. `./adapter` (the Python adapter, `python3 web/app/adapter/adapter.py`) still works if the line is switched
back; it rejects the simulated-harvest views and Buy next.

| File | Does |
|---|---|
| `types.ts` | `AppEngine` and every shape the app sees |
| `engine-types.ts` | the game-data bundle, the decoded save and what engine-rs returns (types only) |
| `local.ts` | `AppEngine` over the workers; `writeSave` / `checkPlan` (engine-rs on the page, loaded on first use) and `upgrades` run on the page |
| `engine.worker.ts` | the worker: one service worker (load, evaluate, econ, views), one per search seed, one for Buy next |
| `core.ts` | what the worker computes: the adapter's shapes (planner.py `state_payload` / `score_payload` + adapter `with_points`) from engine-rs's calls (`engine-rs/wasm/src/app.rs`), plus the simulated harvest |
| `engine-wasm.d.ts` | the engine's JavaScript API (`engine-rs/wasm/js/engine.mjs`) |
| `adapter.ts` | the Python adapter, unchanged apart from the newer methods (rejected) |

Vite resolves `@ballxpit/engine-wasm` to `engine-rs/wasm/js/web.mjs` (Vitest: `node.mjs`); `npm run build`, `npm run dev`
and `npm test` build the WebAssembly package first when the Rust sources are newer (`scripts/ensure-wasm.mjs`: the
Rust toolchain with the wasm32-unknown-unknown target and wasm-bindgen-cli 0.2.108, engine-rs/README.md). The game data
is `src/data/gamedata.json` (`tools/build_web_data.py`). `scripts/engine-check.mjs` drives the built site end to end.

## What the simulated harvest adds (all optional fields; the old ones are unchanged)

`ScoreOpts`: `aim` (`'human'` default, `'scripted'` when the helper aims), `launch` (`{x, aim, order?}` in WORLD units),
`wheatTouch`, `staffTypes` (`{kGoldMine: 'kRecaller'}`), `staff` (planned Gold Mine id -> char), `harvestRuns`.

`Evaluation.sim` (every evaluate): `aimMode`; `scores {human, scripted}` (this layout) and `saveScores` (the save's
layout); `launch` (worker order filled in), `launchExact` (full precision for the helper), `launchInfo` (rounded);
`harvest {stage1, stage2}`: per building `{id, type, bounces, took, bp, res}`, `collected` units by resource, `gold`
(Gold Mine gold per harvest), `bp`, `runs`, `wheatUntouched`; `staff`.

`SearchResult`: `launch`, `launchExact`, `aim` (the aim report of the best layout), `searches` (best per seed).
`evaluation` is scored at the launch and staff the search found.

New methods:
- `harvestView(layout, planned, opts, buildAll?)`: `paths` (one traced harvest at the exact launch: per worker
  `points [x, y, t]` in MAP units like `MapInfo.launch.x`, `bounces`, `end`, `took`), `launchFrom` (map units),
  `traced` (that harvest per building, gold, duration), `mean` (the score's own per-building means), `check {human,
  scripted}` (64 independent harvests: bounces and units taken per building id, hit shares, untouched wheat, gold).
- `aimView(layout, planned, opts)`: `scores`, `launchExact`, `launchInfo`, `aim` = `{landmark {stand, target,
  angle_deg, window_deg, then}, text` (the instruction for a person)`, offset_value` (value of one harvest with the
  aim off by -8..+8 degrees)`, spread_value` (under human spreads of +-2..8 degrees)`, markdown}`.
- `bestLaunch(layout, opts)`: layout.py `--launch-only` (best x, angle and worker order; a few seconds).
- `playOrder(req, onProgress, signal)`: who to play next (engine-rs `buynext/play.rs`): every listed character's next
  unlock (the expected best of two harvest-upgrade offers, the house's next ability tier where it stands built) scored
  by Buy next's check, per XP to reach it, ranked by the engine (`rankPlay` ranks the rows merged from the workers).

## For the views built on it

- After "Use this layout", score the editor with the proposal's launch and staff, or the town shows a lower number
  than the proposal did: pass `launch: proposal.launch, staff: proposal.evaluation.sim.staff` in `ScoreOpts`
  (today `state.ts scoreOpts()` passes neither, so the editor scores at the save's launch).
- In 'sim' mode the structural rows (`has_entry`, `launch_*`, `wall_exposed`, `empty_in_field`) are reported with
  `group: 'reference'` and no points, because the simulated score does not count them.
