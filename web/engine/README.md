# web/engine

The BALL x PIT town engine in TypeScript: strict, ES modules, **no runtime dependencies**, so it runs in a browser,
a Web Worker and Node. It ports the Python tools in `tools/` and is checked against them (`tools/parity_check.py`).
The API is the one in `docs/contracts.md` section 1.

| Module | Port of | Does |
|---|---|---|
| `src/odin.ts` | `tools/odin.py` | Sirenix Odin binary reader, same tree; optional offsets of fixed-size values |
| `src/decode.ts` | `tools/decode_save.py` | `readSave(bytes)`: the save as `data/save.json`; `launchOf` / `readSaveWithLaunch`: the last launch |
| `src/writer.ts` | `tools/save_layout.py` | `writeSave(original, plan)`, `checkPlan`: positions patched in place, re-parsed and verified, `PlanRefused` with the Python reasons |
| `src/geometry.ts` | `tools/layout.py` | roles, footprints, rotations, `inRange` (the game's range rule), owned tiles, `validate`, `firstHit` (launch ray), `playfield`, `exposed`, `placeFree` |
| `src/upgrades.ts` | `tools/upgrades_available.py` | `classify()`, the contract's `upgrades()` rows with what the next level gives |
| `src/economy.ts` | `tools/economy.py` | `buildModel`, `evaluate` (resources per hour, harvest burst, XP/h, build points/h, value), `deriveValues` + `shoppingList` (gold-equivalent values from the save), house ability tiers |
| `src/score.ts` | `tools/layout.py` | `sources`, `relations` (metric table, reach lists, economy), `totalScore`, `values`, `buildStart` (scaffolds, reserved house blueprints, extra chunks, start-from), the `W` / `MOVE_COST` / `STAGE2_WEIGHT` constants, over a `ScoreCtx` (layout.py's SAVE, CONF and caches) |
| `src/fastscore.ts` | `layout.FastScore` | the incremental score the search uses (equal to `totalScore` after every move) |
| `src/layout.ts` | `layout.py` main | the contract's `score`, `relations`, `search` (search, then the planned-building phase); `fastcheck` |
| `src/search.ts`, `src/rng.ts` | `tools/layout.py` | `anneal()`: the annealing search loop (moves, schedule, acceptance; time and iteration budgets, no early stop, progress callback, cancel, the 3-run screen) over a pluggable incremental `Scorer`; `Rng`: the one seeded PRNG (Python's `random.Random`: MT19937 with CPython's seeding and draw algorithms, so a seed is the same search as in `layout.py`) |
| `src/harvest.ts` | `tools/harvest_sim.py` | the harvest simulator: `Field`, `crewFromSave`, `townBonuses`, `pack`, `run` (= `run_py`, the reference loop; `harvest_core.c` is the same loop in C), `aimLaunches` / `AIM_MODES`, `jitterLaunches`, `sampleStock`, `ensembleStock`, `stockFromSave`, `firstHits`, `simulate` (traced worker paths); `PyRandom` (CPython's Mersenne Twister: the aim spread and the sampled tile stock), splitmix64 Gold Mine rolls |
| `src/reuse.ts` | `layout.StageHarvest` | the search's simulated harvests reused run by run: a run is reused when no changed cell is among the cells it examined or looked up and the buildings it read hold the same stock (exact; `notes/search-speed.md`) |
| `src/sim.ts` | `tools/layout.py` | the simulated-harvest score layer: `harvestFn` (economy.evaluate's harvest callback, cached), aim modes (`aimSpecOf`, `aimSet`, `withAim`), `stageCrew`, wheat-touch penalty, the search's launch moves (`launchRange`, `fullLaunch`, `launchMove`), Gold Mine staff (`pickStaff`, `assignStaff`), `bestLaunch` (--launch-only), `harvestCheck`, `harvestValue`, `aimSensitivity`, `aimLandmark`, `aimReport`, `launchExact`, `launchInfo` |
| `src/fdlibm.ts` | `tools/fdlibm.py` | `sin`, `cos`, `atan2` from fdlibm with + - * / only: every launch angle goes through them on both sides, so launches are bit-identical (glibc and the JS engines differ in the last bit for a few per cent of arguments, and the harvest is chaotic) |
| `src/bits.ts` | - | bit sets over building indices (Python ints there) as Uint32Array words |
| `src/py.ts` | - | Python behaviour the ports rely on: `round` (ties to even), `round(x, n)`, CPython 3.12 `math.hypot` bit for bit, `f"{x:.Nf}"` / `{x:g}` formatting |
| `data/gamedata.json` | `tools/build_web_data.py` | the game data the engine and UI need (game version 1.308), about 180 KB |

The score is the town's value in **gold equivalents per hour** (tools/economy.py: resources per hour from the
steady-state production model x values derived from the save, XP/h of active XP auras, build points on exposed
scaffolds), minus 0.2 per moved building, plus half the same value with planned buildings built. Since 2 Dec the
harvest is **simulated** (harvestModel 'sim', the default): each evaluation runs 12 harvests from launches spread by
the aim mode (human: +-6 degrees and +-half a tile; scripted: +-0.5 degrees, the helper) with tile stock sampled from
the idle model, and the harvest burst, build points and Gold Mine gold come from those runs; the structural terms
are 0 then. Every result reports both aim scores (`scores.human`, `scores.scripted`); values are always derived under
human aim at the save's own launch. With 'reach' the old proxy and its structural terms come back. House abilities count only while their resident is at the level that turns them on
(`lookaheadLevels` values the ones a few levels away, discounted). notes/economy-model.md has the model.

Not ported (not needed by the web app): layout.py's `sequence()` / `replay_check()` (the in-game move list; the save
writer makes it unnecessary) and the PNG/text renderings.

## Use

```ts
import { loadGameData, readSave, readSaveWithLaunch, writeSave, upgrades, validate, layoutOf, score, search } from "@ballxpit/engine";

const gd = loadGameData(await (await fetch("gamedata.json")).json());
const town = readSave(new Uint8Array(await file.arrayBuffer()));   // data/save.json shape
const rows = upgrades(gd, town);
const problems = validate(gd, town, layoutOf(town));               // [] for a valid layout
const { bytes, changes } = writeSave(original, { final: [{ id: 14, pos: [22, 10, 0] }] });  // throws PlanRefused

const { town, launch } = readSaveWithLaunch(bytes);                 // the launch the score aims along
const s = score(gd, town, layoutOf(town), { launch: launch ?? undefined, lookaheadLevels: 1 });
s.total; s.metrics;                                                // gold eq./h; rows {key, label, value, points}
const r = search(gd, town, null, { seed: 1, seconds: 60, launch: launch ?? undefined },
  (p) => postMessage(p));       // {iters, best, current, elapsedMs, phase, harvests, changed} (see below)
r.layout; r.planned; r.score;                                       // writeSave(bytes, {final: ...}) applies it
r.score.scores;                                                     // { human, scripted } gold eq./h
r.launch; r.launchExact; r.aim;                                     // the tuned launch, exactly, and how to aim by eye

const hv = harvestView(gd, town, layout, { launch });               // one traced harvest: worker paths (world units),
hv.paths; hv.traced.buildings; hv.check.human.gold;                 // per-building bounces, gold per harvest
const av = aimView(gd, town, layout, { launch });                   // both scores, launch_exact, landmark, sensitivity
const lo = launchOnly(gd, town, null, { launch });                  // layout.py --launch-only
```

`ScoreOpts` are layout.py's options: `scaffold`, `planned` (types placed first, ids 2000 + k, moved by the search),
`extraChunks`, `noReserve`, `lookaheadLevels`, `harvestsPerHour`, `values` (e.g. `{ kStone: 20, xp: 0.2 }`),
`startFrom` (a plan whose final positions become the start and the base), `launch` (`{x, aim, order?}`, world units),
`saveLaunch` (the save's own launch, where values are derived), `harvestModel`, `harvestRuns`, `aim`, `aimDeg`,
`aimXTiles`, `aimDist`, `staff` (planned Gold Mine id -> char), `staffTypes` (`--staff TYPE=CHAR`), `wheatTouch`. The search runs its whole budget (`iters` and/or
`seconds`; no early stop) and can be cancelled with `signal.aborted`.

Search progress (about every 250 ms, and once at the end of each phase): `iters` layouts tried, `best` and `current`
scores, `elapsedMs` (from the start of that phase), `phase` (1 the layout, 2 placing planned buildings), `harvests`
single harvests simulated in that phase (counted in `harvest.run`, the one place a harvest is simulated; `simCount` is
exported), and `changed`, the ids of the buildings the best layout so far has moved or turned from the save. The
counters do not change any result: the parity checks still pass.

## Commands (from `web/`)

    npm install
    npm test                                   # typecheck + vitest
    npm run build                              # dist/ (tsc)
    npx tsx engine/cli.ts decode ../data/raw/save/meta1.yankai --out /tmp/save.json

`cli.ts` (run from the repo root with `web/node_modules/.bin/tsx web/engine/cli.ts`) has `decode`, `write`,
`check`, `upgrades`, `roles` and `geom`, reading the same files and printing the same text as the Python tools,
and for scoring:

    cli.ts report [--json] [--lookahead N] [--harvests-per-hour H] [--goal build] [--value kStone=20]   # = economy.py report
    cli.ts score [--layout data/layout-moves-econ.json] [--json]                          # layout.py --report's table
    cli.ts search --iters 200000 --seed 1 --bench                                         # trial moves/s, best score
    cli.ts search --seconds 100 --seed 1 --out /tmp/plan.json                             # a plan for `write`
    cli.ts fastcheck --moves 3000                                                         # FastScore == full score
    cli.ts aim [--layout PLAN] [--json]                                                   # both aim scores, launch_exact, aim report
    cli.ts launch-only [--json] [--step-tiles 0.25 --step-deg 5]                          # layout.py --launch-only
    cli.ts paths [--layout PLAN] [--json]                                                 # one traced harvest: worker paths
    cli.ts harvest --fixture FILE                                                         # the parity check's simulator cases

They take layout.py's options (`--scaffold`, `--plan`, `--no-reserve`, `--extra-chunk`, `--start-from`, ...).

## Parity with the Python tools

    python3 tools/parity_check.py               # all sections; work files in data/raw/parity/
    python3 tools/parity_check.py score search  # just these

| Section | What is compared |
|---|---|
| reader, writer, geometry, upgrades | see part 1: decode JSON, byte-identical writes and refusals, ranges / rays / harvest area, upgrade rows |
| report | `economy.py report` text and `--json` (with the simulated harvest) == `cli.ts report`, 4 option sets |
| harvest | the simulator on 57 cases (3 saves; own layouts, the gmwb-1235 plans with the planned Gold Mine staffed and built, random layouts; save / sampled / full stock), 399 harvests with random 40-bit seeds: per-building bounces, units taken, build points, Gold Mine gold, wall bounces, duration, per-worker results, the aim spreads, first hits and `ensemble_stock` means are bit-identical with `run_py` (and `harvest_core.c` == `run_py`) |
| score | random valid layouts, 500 per aim mode plus 50 per other option set (Gold Mine + boulders planned with --wheat-touch 25 in both aim modes; the reach model; scaffolds; lookahead 1; planned buildings; custom values; all of them + an extra chunk): `total_score`, both stages' 41 metrics, the simulated harvest per building, reach lists, derived values, start layouts. Every float is bit-identical. |
| fastscore | TS FastScore (with run reuse) == TS full score after each of 600 random valid moves (30 % undone), 7 configurations incl. a staffed planned Gold Mine in scripted aim and the reach model |
| reuse | Python plays 300 search-like steps per configuration (moves, launch moves, screened and full evaluations, accepts, undos) on FastScore; `cli.ts reuse` replays them: totals equal and the same runs reused at every step. The harvest section also compares each run's seen sets (cells examined, pickup cells, buildings read). |
| aim | `aim_report` (landmark text, angle window, sensitivity tables, markdown), `launch_exact`, both aim scores, `harvest_check` (64 runs per aim mode) and `best_launch`: identical |
| search | `layout.search` (`--jobs 1`, simulated harvest, launch tuned) vs `cli.ts search`, seeds x {save, scrambled start}: best scores and trial moves/s. The PRNG is Python's, so TS best == Python best seed for seed, and the TS mean is at least the Python mean minus 2 standard errors. 2 Dec, 10 seeds x 3,000 moves: save start TS 131.40 vs Python 132.53, scrambled TS 135.40 vs 136.13 (TS at least as good on 6 and 4 of 10 seeds). |

Since 2 Dec (evening) the search reuses simulated runs a move cannot change and screens trials on 3 of the 12 runs
(`notes/search-speed.md`; `--no-reuse`, `--no-screen`, `--screen-z` in both). In scripted aim the score is one
harvest at the exact launch. Speed of the simulated harvest (2 Dec, a 12-core desktop): Node 0.62-0.92 ms per harvest, the C core 0.32-0.37 ms, the
Python loop 13-15 ms (`parity_check.py harvest` prints all three). A scored trial move simulates 12 harvests per
stage, so the search runs about 400-700 trial moves/s in Node and 550-850/s in Python with the C core (most trials
are cheap: rejected before scoring, or an undo that hits the harvest cache). With the reach model (no simulation)
Node does about 329,000 trial moves/s against Python's 66,000/s.

The tests in `test/` run without the git-ignored save copies (they skip those cases); `parity_check.py` needs them.
Python details the port keeps on purpose: `round()` ties to even (tile positions), `round(x, 3)` on the exact binary
value (launch-lane x), CPython's `hypot` (V8's `Math.hypot` differs in the last bit for about a third of inputs,
which would move the launch ray), Python 3.12's `sum()` of floats (Neumaier-compensated; `src/py.ts pySum`),
CPython's Mersenne Twister for `random.Random(seed)` (`PyRandom`), and `tools/odin.py`'s reading of a primitive
array inside a plain array by element size. Launch angles use fdlibm on both sides (`tools/fdlibm.py`,
`src/fdlibm.ts`): the harvest is chaotic, so a launch 1 ulp off ends somewhere else after a few dozen bounces.

Regenerate the data bundle after a game update (after `tools/extract_gamedata.py`):

    python3 tools/build_web_data.py
