# Contracts between the engine, the web app and the helper

Three pieces are built in parallel (steps 1-3 of the web plan). This file is the agreement between them. Change it
only together with every side that uses it, and say so in your report.

## 1. Engine (`engine-rs/`, Rust; in the browser as WebAssembly)

Until 3 Dec this was the TypeScript engine `web/engine/`; it is removed, and `engine-rs/wasm/js/engine.mjs` gives the
same names over the WebAssembly build (the game data is passed once to `createEngine` / `loadEngine` instead of as
the `gd` argument). Shapes follow the Python tools they port, so JSON from either side is interchangeable.

```ts
loadGameData(json: unknown): GameData                       // web/app/src/data/gamedata.json
readSave(bytes: Uint8Array): Town                           // same shape as data/save.json (decode_save.py)
layoutOf(town: Town): Layout                                 // the save's own positions
validate(gd: GameData, town: Town, layout: Layout): Problem[] // overlaps, off-land cells, bad rotations
score(gd: GameData, town: Town, layout: Layout, opts?: ScoreOpts): ScoreResult
relations(gd: GameData, town: Town, layout: Layout, opts?: ScoreOpts): Relations
search(gd: GameData, town: Town, start: Layout, opts: SearchOpts,
       onProgress?: (p: SearchProgress) => void): SearchResult   // runs inside a Web Worker; no early stop
writeSave(original: Uint8Array, plan: Plan): WriteResult        // byte-identical to tools/save_layout.py write
checkPlan(original: Uint8Array, plan: Plan): PlanCheck          // save_layout.py check
upgrades(gd: GameData, town: Town): UpgradeRow[]                // upgrades_available.classify() + next-level effect
```

- `Layout`: `{ [buildingId: number]: { x: number; y: number; rot: 0|1|2|3 } }` (bottom-left tile, rotation clockwise
  as `decode_save.py` reports it).
- `Plan`: `{ final: { id: number; pos: [x, y, rot]; planned?: boolean }[] }`, the `final` list of
  `data/layout-moves*.json`. Buildings not listed keep their position.
- `ScoreOpts`: `{ scaffold?: number[]; planned?: string[]; extraChunks?: [number, number][]; noReserve?: boolean;
  lookaheadLevels?: number; harvestsPerHour?: number; values?: { [key: string]: number } }`
  (the `--scaffold`, `--plan`, `--extra-chunk`, `--no-reserve`, `--lookahead`, `--harvests-per-hour`, `--value`
  options of `layout.py`; the last three added 2 Dec with `tools/economy.py`, all optional).
- `ScoreResult`: `{ total: number; metrics: { key: string; label: string; value: number | string; points: number }[] }`
  with the same keys as `layout.py --report`. Since `tools/economy.py` (2 Dec) `total` is the town's value in gold
  equivalents per hour, and the metrics include `wheat_h`, `wood_h`, `stone_h`, `gold_h` (resources per hour,
  idle harvesters + harvests), `xp_h`, `bp_h`, `value` and its parts `v_production`, `v_xp`, `v_bp`, `v_structure`.
  The engine ports `economy.evaluate` and `economy.build_model` as they are (plain data, no Python-only tricks).
  The engine also returns `stage1` / `stage2` (layout.py's full metric dicts, stage 2 with planned buildings built,
  or null) and `moved` (ids); `points` is the row's share of `total` for the `v_*` rows, else 0.
- `Relations`: everything the overlays draw: per building its role, range square, the tiles it covers, the houses or
  stat buildings in its aura, the launch line points and the first building hit, uncovered resource tiles.
- **Harvest simulation (2 Dec, `tools/harvest_sim.py`, `tools/harvest_core.c`).** Since this change the harvest is
  simulated, not guessed from reach. `ScoreOpts` gains optional `harvestModel: 'sim' | 'reach'` (default `'sim'`),
  `harvestRuns` (default 8), `launch: { x: number; aim: [number, number]; order?: string[] }` (default: the save's
  `LastHarvestX`, `LastHarvestAim` and `CharWorkerOrder`) and `staff: { [buildingId: number]: string }` (who works
  a planned Gold Mine). `economy.evaluate(M, active, reached, built, V, detail, harvest)` takes a `harvest`
  callback: `harvest(stockParams) -> { collected: {res: units}, bp: number, gold: number }`, where
  `stockParams = { [tileIndex]: [capacity, regrowthPerHour, takesPerHourIfDrained or 0] }` comes out of evaluate's
  tile loop. In `'sim'` mode `reached`, `bp_per_harvest` and the Iron Fortress constant are not used and the
  structural terms are 0 (only the move cost stays). New metric keys: `harvest` (`{wheat, wood, stone, gold,
  build_pts}` per harvest) and `launch_used`; `Relations.harvest` holds the per-building mean bounces (`bounces`,
  wheat fields: pickup touches), `took` and `bp_by` for overlays. The search state includes the launch (x, angle)
  and the worker order; `SearchResult` gains `launch`. Port `harvest_sim.pack` + `run_py` (the reference loop;
  `harvest_core.c` is the same loop in C and must stay bit-identical), `jitter_launches`, `sample_stock`,
  `ensemble_stock`. Optional `ScoreOpts.wheatTouch` (default 0): that many gold equivalents per hour off a stage's
  value for each built wheat field whose mean harvest `bounces` is 0 (never touched); new metric keys
  `wheat_untouched` and `v_wheat_penalty`. It is applied outside `economy.evaluate`, in layout.py's score, in the
  full and the incremental score alike.
  **Aim modes (2 Dec).** `ScoreOpts.aim: 'human' | 'scripted'` (default `'human'` in the web app;
  `'scripted'` when the helper is connected and aims for the player). Every evaluation simulates `harvestRuns`
  (now 12) launches spread around the launch being scored by `harvest_sim.aim_launches(launch, runs, spec, seed=0,
  stratified=true)`: angle offsets at the mid-points of equal strata (uniform +-deg, or normal with sd deg) and x
  offsets in seeded shuffled strata. Specs (`harvest_sim.AIM_MODES`): human `{deg: 6, x: 0.5625, dist: 'uniform'}`
  (overridable: `aimDeg`, `aimXTiles`, `aimDist`), scripted `{deg: 0.5, x: 0.1}`. Resource values are always derived
  under the default human aim, so both modes share one value scale. Every result reports both: `scores: {human,
  scripted}` and `aim_mode` (the one searched); `launch_exact: {x_world, aim, angle_deg, player_y_world, order}` at
  full precision for the helper (angle: degrees from the +x axis, counterclockwise; y up; tile = 1.125 units; the
  player stands at (x_world, player_y_world)); `aim: {landmark: {stand, target, angle_deg, window_deg, then}, text,
  offset_value: [[deg, value per harvest]...], spread_value: [[deg, value]...]}`. The game itself remembers the
  launch: MetaSaveData.LastHarvestX and LastHarvestAim are written at each launch and restored on the next.
  Determinism: seeds are fixed (0 in the search, 7 in the independent check); gold rolls use
  splitmix64, not `Math.random`.
  **In the engine (2 Dec, part 3; engine-rs since 3 Dec).** `harvest.rs` and `sim.rs` implement all of this bit for
  bit (`tools/parity_check.py harvest score aim`). Two Python details are part of the contract: launch angles use
  fdlibm `sin`/`cos`/`atan2` on both sides (`tools/fdlibm.py`, `fdlibm.rs`), and the aim spread and sampled
  stock use CPython's Mersenne Twister (`PyRandom`). `ScoreOpts` also takes `saveLaunch` (the save's own launch:
  values are derived there, whatever `launch` is scored), `staffTypes` (`--staff TYPE=CHAR`) and `harvestRuns`;
  `launch` carries an optional `order`. `ScoreResult` gains `aimMode`, `scores: {human, scripted}`, `launch` and
  `harvest: {stage1, stage2}` (per building: `{id, type, bounces, took, bp, res}`, plus `collected`, `gold`, `bp`,
  `runs`, `wheatUntouched`). `SearchResult` gains `launch`, `launchExact`, `aim` (the aim report) and `staff`;
  `SearchOpts` gains `tuneLaunch` and `aimReport`. New entry points: `harvestView` (one traced harvest at the exact
  launch with worker paths, the score's per-building means, and `harvest_check` in both aim modes), `aimView` (both
  scores, `launch_exact`, `launch_info`, the aim report) and `launchOnly` (layout.py `--launch-only`).
  Planned buildings (`ScoreOpts.planned`) are now placed first, as layout.py's `build_start` does (ids 2000 + k,
  before reserved houses; types with no room get ids 2100 + k after the main search).
- `SearchOpts`: `{ seed: number; seconds?: number; iters?: number; startFromEdits?: boolean } & ScoreOpts`.
  `SearchProgress`: `{ iters: number; best: number; current: number; elapsedMs: number }`.
  `SearchResult`: `{ layout: Layout; score: ScoreResult; iters: number; movesPerSec: number; launch?: Launch }`, plus `planned`
  (`{ id, type, x, y, rot }[]`: reserved house blueprints and `ScoreOpts.planned` types where the search put them).
  `SearchOpts` may also carry `planSeconds` / `planIters` (the planned-building phase) and `signal` (cancel).
  `ScoreOpts` may also carry `startFrom` (a Plan: layout.py `--start-from`) and `launch`.
- `WriteResult`: `{ bytes: Uint8Array; changes: { id: number; type: string; from: [x, y, rot]; to: [x, y, rot] }[] }`;
  it throws a `PlanRefused` error with the same reasons as the Python writer.
- `UpgradeRow`: `{ id; type; name; level; maxLevel; state: 'afford'|'short'|'busy'|'max'|'none'; cost; shortBy;
  nextEffect: string }`.

## 2. Helper (`helper/`, Python 3 stdlib only, runs on the user's PC)

A small local HTTP service that does what a website cannot: read and write the save on disk, back it up, close and
start the game. It serves the same JSON to the hosted site and to a locally served copy of the web app.

- Binds `127.0.0.1:8766` only. Every request must carry `X-Helper-Token: <token>`; the token is printed when the
  helper starts and kept in its config, and the user pastes it into the web app once (stored in the browser). Without
  it the helper answers 401, so no other website can drive the game.
- CORS: allow the origins `https://ballxpit.alldonesites.com` and `http://localhost:*` / `http://127.0.0.1:*`; answer
  preflights including `Access-Control-Allow-Private-Network: true` (Chrome's private network access).
- Config file `helper/config.json` (git-ignored; `helper/config.example.json` committed):
  `{ "mode": "local" | "remote", "ssh_host": null, "remote_work_dir": "ballxpit-helper", "save_dir": null, "steam_userdata": null, "token": "..." }`.
  `local`: the game runs on this PC (Windows Python, or WSL reaching `/mnt/c`). `remote`: the game PC is reached with
  `ssh ssh_host` (or `$BALLXPIT_SSH_HOST`): a scheduled task `/it` for anything on the desktop, scratch files only in
  `%USERPROFILE%\<remote_work_dir>`, every task deleted after use.

Endpoints (JSON unless noted; long actions return `{ "job": id }` and are polled):

| Method and path | Does |
|---|---|
| `GET /api/status` | `{ version, mode, game_running, save_path, save_mtime, cloud_synced, backups: n }` |
| `GET /api/save` | the current `meta1.yankai` bytes (`application/octet-stream`), fresh from disk |
| `POST /api/check` `{ plan }` | runs `save_layout.py check` on a fresh copy; returns the change list or the refusal |
| `POST /api/apply` `{ plan, relaunch: true }` | job: quit the game normally, wait for Steam Auto-Cloud to match, back up the whole save folder, write with `save_layout.py`, verify, relaunch, click Continue, confirm the town loaded |
| `GET /api/job/<id>` | `{ status: running|done|failed, steps: [{ name, ok, detail }], log: [...] }` |
| `GET /api/backups` | `[{ id, time, files, note }]` |
| `POST /api/restore` `{ id }` | job: quit the game, put that backup back, relaunch |
| `POST /api/harvest` `{ plan, options? }` | job (`helper/harvest.py`): write the plan's `launch_exact` into `LastHarvestX` / `LastHarvestAim` (through the apply job, only when the save does not hold it), open harvest mode, check the camera and the worker order, put the cursor on the aim ray's far point, read the preview line back (launcher x within 0.1 tile, angle within max(0.5, 2.5 sigma) degrees), click, close the summary, read the recorded launch and the resources gathered. `options`: `mode` (`save` / `keys`), `dry_run`, `apply_layout` (not with `keys`: 400), `any_order`, `record`. A plan placing a building the save does not hold fails the job at its first step, before anything is touched. Frames stay in the job folder |

The helper never accepts save bytes from the page: it builds the new save itself from a fresh copy with
`tools/save_layout.py`, so a bug in the browser cannot write a broken file.

Additions made when the helper was built (2 December, `web-helper`; all optional for the app, nothing above
changed). Shapes as returned, with real examples in `helper/README.md`:

- `GET /api/status` also returns `save_sha1` and `job` (the id of a running job, or `null`).
- Game controls in the site's top bar (3 December, `harvest-button`; `helper/control.py`):
  - `GET /api/status` also returns `controls`: `{ new_layout, auto_harvest, video }`, which of the controls below this
    helper offers (`new_layout` only where it can search: a source checkout, not the packaged helper; `auto_harvest`
    only where the helper's own auto-harvest can run: `helper/autoharvest_player.py` supported). The site shows every
    control and says why one is not offered.
  - `POST /api/newlayout` `{ options: { dry_run } }`: job of kind `now` (`helper/now.py` with a search, as
    `scripts/br-now.sh --search`): pause-menu save and quit, search a layout on that save, write it, start the game,
    harvest. 400 where `new_layout` is false.
  - `GET /api/autoharvest`: the helper's auto-harvest (`helper/autoharvest_player.py`): `{ on, supported,
    why_unsupported, reason, detail, last_tick, next_look_at, harvest_due_at, last_harvest, fail_streak, recent,
    away_secs }` (on the maintainer's the dev PC helper also `where: "devpc"`, `kill_switch_file`, `timer_active`, ...).
    `POST /api/autoharvest` `{ on }` switches it (kept in `config.json` as `auto_harvest`; on the dev PC it also removes
    or writes the kill-switch file `~/.config/bxp/autoharvest-off`) and answers the status; 409 where it cannot run
    here, 404 where the helper has none. The top bar's switch and the Apply sheet's panel both use it.
  - `GET /api/job/<id>` has `plan` (`[{id, text, secs}]`: what this kind of job does, in order, with the usual seconds)
    and `now` (`{id, text, since, n, of, left}` while it runs, else null): the activity in the words the player reads
    (helper/steps.py). A step that was not needed is passed over.
  - `GET /api/status` has `fixed_frame` `{available, on, fps}` (absent: an older helper): the fixed frame time of a harvest the
    helper aims (helper/fixeddt.py), its switch and the site's frame rate as last sent. `POST /api/fixedframe`
    `{"on": bool, "fps": 20..1000 | null}` (either) changes them, answering the same object. `POST /api/harvest` options take
    `fixed_frame` (bool) and `fps` for that harvest; the job's `result.fixed_dt_choice.mismatch` says when the rate differs
    from the helper's own, `result.fixed_dt_skipped` why it ran without.
  - `GET /api/status` has `overlay` (bool; absent: this helper shows no panel on the game); `POST /api/overlay
    {"on": bool}` switches it, answers `{"overlay": bool}`. `controls.done_escape`: every job (harvest, newlayout, apply,
    buy, restore, the auto-harvests; a failed one too) ends with the game left running in its town, never paused, so a
    player away keeps earning (since 4 Dec 16:1x; it used to press Esc, the pause menu): a pause menu left open is closed with Esc (through the screen
    agent's guard only), then the game's memory confirms the town with its clock moving (the lit town on the screen
    where no memory is read); `result.done_signal` is `running` or says what was found (body / options
    `done_escape: false` switches the check off).
  - `GET /api/job/<id>/video`: the job's trimmed recording (`video/mp4`, Range requests), only a file in `recordings/`.
  - On the maintainer's PC (`~/.cache/ballxpit/` exists) every job the web service starts also takes `~/bin/bxp-game`'s lock
    without waiting: while the accuracy loop, the auto-harvest or a worker has the game, a job is refused with 409
    `{ error: "the game is in use: <holder>" }` (no `job`). The command line paths do not take it (bxp-game does).
- `GET /api/status` also returns `frame_rate`: `{ fps, jitter, double, triple, source, vsync, refresh_hz, common, ... }`, the player's
  frame rate for the harvest simulator (helper/framerate.py; the game steps a harvest once per rendered frame).
  `source` is `memory` (measured from the game's own frame times by a memory-traced harvest or a mem-probe, with
  `measured_at`), `settings` (the game's VSync setting and the monitor's refresh rate from the registry) or `unknown`
  (`fps: null`: ask the player for their refresh rate, `common` lists the usual ones). Pass `fps` and `jitter` to the
  engine as ScoreOpts `fps` / `frameJitter` (`bxp --fps / --frame-jitter`); left out, the engine uses its default
  (`DEFAULT_FPS` / `DEFAULT_FRAME_JITTER`). `jitter` is in the engine's unit, the half-width of a uniform spread of the
  frame time (a measured standard deviation over the mean, times sqrt 3), of the frames that are not doubled. `double` /
  `triple` are the shares of frames that last 2x / 3x the frame time (missed vsyncs; 0.082 / 0.001 measured at 240 Hz
  with VSync on): pass them as ScoreOpts `frameDouble` / `frameTriple` (`bxp --frame-double / --frame-triple`).
  `cloud_synced` is `null` when the cloud check is turned off in the config.
- `GET /api/save` sends the header `X-Save-Sha1` (exposed to CORS).
- `POST /api/check` returns `{ ok: true, save_sha1, n_buildings, moved: [{ id, type, from: [x, y, rot],
  to: [x, y, rot] }] }` or `{ ok: false, refused: "<why>", save_sha1? }`.
- `POST /api/apply` and `POST /api/restore` answer `202 { job }`; `409 { error, job }` while another job runs;
  `400 { error }` for a bad plan or an unknown backup id. `POST /api/restore` takes `{ id, relaunch?: true }`.
- `GET /api/job/<id>` also returns `id`, `kind` (`apply`|`restore`), `result` (`backup`, `moved`, `old_sha1`,
  `new_sha1`, `written`, `menu`, `save_sha1_after_load`; restore: `restored`, `pre_restore_backup`), `created`,
  `finished` (epoch seconds) and `screenshot` (bool). A failed job has its failing step last with `ok: false`;
  `result.written` tells whether the save was already replaced.
- `GET /api/job/<id>/screenshot`: the PNG taken after Continue (or when the menu never showed).
- `GET /api/backups`: newest first; `time` is ISO local time, `files` the list of save-folder file names, plus
  `verified` (the backup has `SHA1SUMS.txt`).
- Errors are `{ error }` with 401 (token), 403 (origin or host), 404, 409, 400, 502 (game PC unreachable).
- `python3 -m helper fake` serves a pretend game PC (token `fake-token`) for developing the app without a game.

Additions for the one-click helper (2 December, `site-helper`; optional for the app, nothing above changed):

- A double-click on `ballxpit-helper.exe` opens `<site>#pair=<code>` (`&port=<n>` when not 8766). The page reads the
  fragment, clears it (`history.replaceState`) and calls `POST /api/pair { code }` without a token: `200 { token,
  version }`, or `401` (code unknown, used or older than 5 minutes), `403` (no or foreign `Origin`). A code works
  once; the page then uses the token as before and stores it.
- `POST /api/hello { challenge }` then `POST /api/pair/new { nonce, proof }`: how a second start of the helper gets
  a fresh code from the one already running, without sending the token to whatever holds the port. `hello` answers
  `{ nonce, proof: HMAC-SHA256(token, "helper|" + challenge) }`; the caller checks it, then sends
  `proof: HMAC-SHA256(token, "client|" + nonce)` and gets `{ code }` (`401` otherwise; a nonce works once, for 60 s).
  Both refuse any request with an `Origin` (`403`): they are not for pages.

Additions for the self-updating .exe (3 December, `helper-update`; optional for the app, nothing above changed):

- `GET /api/status` also returns `update` (also alone at `GET /api/update`): `{ version, active, auto, phase,
  latest, available, staged, checked_at, updated: { from, to, at } | null, failed: { version, at, why } | null,
  error }`. `active` is false for a run from source (only the packaged .exe updates itself). `available` is a newer
  version from the site's signed manifest that has not failed before; `staged` means it is downloaded and checked and
  installs the next time no job runs (`phase` goes `restarting`, the helper is gone for a few seconds and comes back on
  the same port with the same token).
- `POST /api/update { auto?: bool, check?: true, install?: true }`: `auto` switches automatic updates on or off (kept
  in config.json as `auto_update`, default on); `check` looks for one now; `install` downloads and installs the
  available version between jobs even with `auto` off (`409` when there is none, or for a run from source). Answers
  the `update` object.
- The manifest is `https://ballxpit.alldonesites.com/download/helper.json` (`update_url` in the config overrides it):
  `{ version, url, sha256, size, published, signature }`, `signature` = base64 Ed25519 over
  `"ballxpit-helper update v1\nversion=<v>\nsha256=<hex>\nsize=<n>\n"`, made by the release workflow with the
  Actions secret `HELPER_UPDATE_SIGNING_KEY` (packaging/sign_manifest.py) and checked against the key built into the
  helper (helper/update.py `PUBLIC_KEYS`).

## 3. Web app (`web/app/`)

- Works with **no helper**: the user drops in `meta1.yankai`, edits and optimises in the browser, and downloads the new
  save plus their original as a backup, with plain instructions.
- When the helper answers `/api/status` with a valid token, the app shows Refresh from game, Send to game and Restore,
  and uses the helper's jobs instead of the download.
- The app runs the engine above in Web Workers (`web/app/src/engine/local.ts`); the adapter over `tools/planner.py`
  (`web/app/adapter/`) implements the same interface for local work, so the switch is one import.
