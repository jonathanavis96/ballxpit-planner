# The engine seam

`index.ts` picks the engine in one line. Since 2 Dec it is `./local`: web/engine (the TypeScript port of tools/, checked
against the Python tools bit for bit by `tools/parity_check.py`) running in this browser, in Web Workers, with no
adapter and no network. Since 3 Dec the search, the score and the harvest view in those workers run on engine-rs in
WebAssembly (the same numbers, `parity_check --engines ts,rust`), falling back to web/engine when it cannot load
(`flags.ts`, `rust.ts`; engine-rs/README.md). `./adapter` (the Python adapter, `python3 web/app/adapter/adapter.py`) still works if the
line is switched back; it rejects the three new views.

| File | Does |
|---|---|
| `types.ts` | `AppEngine` and every shape the app sees |
| `local.ts` | `AppEngine` over the workers; `writeSave` / `checkPlan` / `upgrades` run on the page |
| `engine.worker.ts` | the worker: one service worker (load, evaluate, econ, views), one per search seed |
| `core.ts` | what the worker computes: the adapter's shapes (planner.py `state_payload` / `score_payload` + adapter `with_points`), built on web/engine, plus the simulated harvest |
| `flags.ts` / `rust.ts` | the engine the workers run on: engine-rs in WebAssembly by default (search, evaluate, harvest view), web/engine when it cannot load or a call fails; the footer's "Engine:" text |
| `adapter.ts` | the Python adapter, unchanged apart from the three new methods (rejected) |

Vite resolves `@ballxpit/engine` to `web/engine/index.ts` (alias in `vite.config.ts`, `paths` in `tsconfig.json`), so
`npm run build` needs no separate engine build. `scripts/engine-check.mjs` drives the built site end to end.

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

## For the views built on it

- After "Use this layout", score the editor with the proposal's launch and staff, or the town shows a lower number
  than the proposal did: pass `launch: proposal.launch, staff: proposal.evaluation.sim.staff` in `ScoreOpts`
  (today `state.ts scoreOpts()` passes neither, so the editor scores at the save's launch).
- In 'sim' mode the structural rows (`has_entry`, `launch_*`, `wall_exposed`, `empty_in_field`) are reported with
  `group: 'reference'` and no points, because the simulated score does not count them.
