/**
 * BALL x PIT town engine (docs/contracts.md section 1). Framework-free, no runtime dependencies: runs in a browser,
 * a Web Worker and Node. Load the game data first:
 *
 *   import { loadGameData, readSave, writeSave } from "@ballxpit/engine";
 *   const gd = loadGameData(await (await fetch("gamedata.json")).json());
 *   const town = readSave(bytes);
 */
export type * from "./types.js";
export { loadGameData, defaultGameData, footprintCells } from "./src/gamedata.js";
export { readSave, readSaveWithLaunch, decodeTree, launchOf, DEFAULT_LAUNCH, TILE } from "./src/decode.js";
export { parseOdin, OdinReader, OdinError, offsetsOf } from "./src/odin.js";
export type { OdinNode, OdinValue } from "./src/odin.js";
export { writeSave, checkPlan, loadPlan, loadLaunch, buildSave, PlanRefused, GRID_W, GRID_H } from "./src/writer.js";
export type { Launch as WriterLaunch, LaunchChange } from "./src/writer.js";  // types.ts has the engine-wide Launch
export {
  roles, bounces, footprint, rotateLocal, distinctRots, cellsOf, sizeOf, centre, rangeWorld, inRange, ownedTiles,
  townFromSave, layoutOf, applyLayout, validate, validateBlds, occupancy, firstHit, playfield, exposed, placeFree,
  tkey, tx, ty, CELL_HALF,
} from "./src/geometry.js";
export type { Bld, Roles, Footprint, RayHit } from "./src/geometry.js";
export { buyNext, buyNextText, chunkPrice, buyableChunks, pocketTrapped, ranked as rankedBuys } from "./src/buynext.js";
export type { BuyNextOpts, BuyNextOut, BuyRow, BuyStep, BuyResult, Move as BuyMove } from "./src/buynext.js";
export { upgrades, classify, upgradesText, nextCost, canUpgrade, maxLevel, nextLevelGives, mult } from "./src/upgrades.js";
export { pyRound, pyRoundTo, pyHypot, pySum } from "./src/py.js";
export { Rng } from "./src/rng.js";
export { anneal, fullScorer, partners } from "./src/search.js";
export { GOALS, GOAL_SITE_MIN_BP, harvestCadence } from "./src/economy.js";
export type { Goal, HarvestCadence } from "./src/economy.js";
export {
  score, relations, search, scoreBlds, layoutBlds, makeScorer, ctxFor, harvestView, harvestViewBlds, aimView, launchOnly,
} from "./src/layout.js";
export type { Relations, SourceOverlay, SearchRun, HarvestView, WorkerPath, AimView, LaunchOnlyResult } from "./src/layout.js";
export {
  Field, PyRandom, crewFromSave, townBonuses, pack, run as runHarvest, simulate, aimLaunches, jitterLaunches, aimSpec,
  sampleStock, stockFromSave, ensembleStock, firstHits, raycastPack, AIM_MODES, HARVEST_DEFAULTS,
} from "./src/harvest.js";
export type { Ensemble, HarvestRun, LaunchXY, AimSpec, Worker, Pack, RunResult, StockParams } from "./src/harvest.js";
export {
  simMode, aimSpecOf, aimSet, withAim, harvestFn, stageCrew, launchRange, fullLaunch, launchMove, stockModel, harvestValue,
  availableChar, pickStaff, assignStaff, bestLaunch, helperLaunch, HELPER_DX_TILES, HELPER_DEG, harvestCheck, turned, aimSensitivity, aimLandmark, aimReport, launchInfo, launchExact,
  P_LAUNCH,
} from "./src/sim.js";
export type { HarvestCheck, HelperLaunch, Landmark, LaunchInfo } from "./src/sim.js";
export { pocketSpans, pocketCheck, POCKET_BOX, POCKET_SECS } from "./src/pocket.js";
export type { PocketSpan, PocketCheck } from "./src/pocket.js";
export { sin as fdlibmSin, cos as fdlibmCos, atan2 as fdlibmAtan2 } from "./src/fdlibm.js";
export { FastScore } from "./src/fastscore.js";
export {
  W, MOVE_COST, STAGE2_WEIGHT, LABELS, makeCtx, sources, model, values, relations as layoutRelations, totalScore, moved,
  buildStart, structureValue, laneWeight,
} from "./src/score.js";
export type { ScoreCtx, Src, Rel, StartOpts } from "./src/score.js";
export {
  RES as ECON_RES, RES_NAME, DEFAULT_OPTS, DEFAULT_VALUES, buildModel, evaluate, deriveValues, shoppingList, ratesPerHour,
  houseAbility, charLevels, tierOf, regrowPerH, prepareValues,
} from "./src/economy.js";
export type { EconOpts, EconInfo, Model, Values, HouseInfo, ValuesWhy } from "./src/economy.js";
export type { Scorer, AnnealOpts, AnnealProgress, AnnealResult } from "./src/search.js";
