// Shapes from docs/contracts.md section 1 (the engine), plus the view the app draws. The adapter
// (./adapter.ts) and the in-browser engine (./local.ts, engine-rs in WebAssembly) both return these.

export type Rot = 0 | 1 | 2 | 3;
export type Res = 'kGold' | 'kWheat' | 'kWood' | 'kStone';
export type Cost = Partial<Record<Res, number>>;
export type Cell = [number, number];

export interface Pos { x: number; y: number; rot: Rot }
/** buildingId -> bottom-left tile and clockwise rotation, as decode_save.py reports it. */
export type Layout = Record<number, Pos>;

/** A building the player means to build: placed on the map but not in the save. */
export interface PlannedBuilding extends Pos { id: number; type: string }

export interface Plan {
  final: { id: number; pos: [number, number, number]; planned?: boolean; type?: string }[];
  /** the launch to harvest from when it is not the save's own (layout.py plan keys; the save writer ignores them) */
  launch?: { x_world: number; aim: [number, number]; order?: string[] };
  launch_exact?: LaunchExact;
  /** who staffs each planned Gold Mine (building id -> char type) */
  staff?: Record<number, string>;
  /** who works each building of the save (building id -> char type, null: nobody); the helper writes it */
  staffing?: Staffing;
  staffing_changes?: StaffingChange[];
  /** each Gatherer's Hut's direction in degrees (building id -> degrees); the helper writes it (LauncherAimDir) */
  hut_aim?: HutAim;
  /** the characters launched, in launch order, after the staffing */
  crew?: string[];
}

/** Building id -> the character working it (CharType name), null for nobody. A building not named keeps its worker. */
export type Staffing = Record<string, string | null>;
export interface StaffingChange { id: number; type: string; name: string; from: string | null; to: string | null }
/** The search's choice of who works where and who launches, in launch order (absent: the engine does not choose). */
export interface StaffPlan { staffing?: Staffing; staffingChanges?: StaffingChange[]; crew?: string[]; hutAim?: HutAim; hutChoice?: HutChoice[] }

/** Gatherer's Hut building id -> the direction it is scored at and the plan writes (degrees; a search result's `hutAim`). */
export type HutAim = Record<string, number>;
/** How the search chose one hut's direction (engine-rs layout.rs choose_hut_dirs): `from` the save's (null: it holds none),
 *  `to` the one chosen, in degrees (null: a hut never aimed that got no time: nothing is written); fromPick / toPick the
 *  pick's score with each (null: not scored); `first` the first pass, on the pick, when a second one ran on the final
 *  layout, finalFromPick that layout's score before the second pass. */
export interface HutChoice {
  id: number; char?: string; from: number | null; to: number | null; fromPick?: number | null; toPick?: number | null;
  screened?: number; tried?: number;
  first?: { to: number | null; toPick?: number | null; tried?: number }; finalFromPick?: number | null;
}

/** The staffing fields `o` has, and only those (an engine or an older plan may give none). */
export function staffPlanOf(o: StaffPlan | null | undefined): StaffPlan {
  return {
    ...(o?.staffing && Object.keys(o.staffing).length ? { staffing: o.staffing } : {}),
    ...(o?.staffingChanges ? { staffingChanges: o.staffingChanges } : {}),
    ...(o?.crew?.length ? { crew: o.crew } : {}),
    ...hutPlanOf(o),
  };
}

/** The Gatherer's Hut fields `o` has (a search's pick in helper aim, when the town has a staffed built hut), and only those. */
export function hutPlanOf(o: Pick<StaffPlan, 'hutAim' | 'hutChoice'> | null | undefined): Pick<StaffPlan, 'hutAim' | 'hutChoice'> {
  return {
    ...(o?.hutAim && Object.keys(o.hutAim).length ? { hutAim: o.hutAim } : {}),
    ...(o?.hutChoice?.length ? { hutChoice: o.hutChoice } : {}),
  };
}

export interface ScoreOpts {
  /** One-run scoring at the coming harvest's stock: the save's town ticked this many seconds on (offlineSecs of them
   *  with the game closed; engine-rs towntick::set_launch_secs, layout.py --launch-secs). Unset: each tile's median.
   *  The search sets it from the save's clock in helper aim (launchAt.ts). */
  launchSecs?: number;
  offlineSecs?: number;
  /** The player's game frame rate and frame-time jitter (each frame lasts (1 / fps) x (1 + frameJitter x u), u in
   *  [-1, 1)) for every simulated harvest: bounce paths depend on it. Unset: the engine's defaults (state.simFps sets
   *  fps from the helper's report or this screen's measured rate). */
  fps?: number;
  frameJitter?: number;
  /** The shares of frames lasting 2x and 3x the frame time (a missed VSync), each in [0, 1). Unset: the engine's
   *  measured defaults (0.082 / 0.001, a 240 Hz VSync player). */
  frameDouble?: number;
  frameTriple?: number;
  /** Every frame exactly this long (seconds): a harvest at a fixed frame time (wasm frameDtForRate). Unset: fps. */
  frameDt?: number | null;
  /** Score each layout on one exact harvest (scripted aim with frameDt only; local.ts sets it on some of a run's searches). */
  oneRun?: boolean;
  scaffold?: number[];
  planned?: string[];
  extraChunks?: [number, number][];
  noReserve?: boolean;
  /** economy model (tools/economy.py): value abilities this many levels away, discounted; 0 = only active ones */
  lookaheadLevels?: number;
  harvestsPerHour?: number;
  /** value overrides per unit: kGold, kWheat, kWood, kStone, xp, bp, stat */
  values?: Record<string, number>;
  // ---- simulated harvest (engine-rs harvest.rs; ignored by the Python adapter) ----
  /** Which aim the score assumes: 'human' (default: a player aiming by eye, +-6 degrees, +-half a tile) or
   *  'scripted' (the helper launches at the exact planned angle). Both scores are always reported (Evaluation.sim.scores). */
  aim?: AimMode;
  /** The launch to score, in WORLD units (x_world, aim vector, optional worker order); default the save's last launch.
   *  Pass a search result's `sim.launch` to score a proposal at the launch it was found with. */
  launch?: WorldLaunch;
  /** Gold equivalents per hour off per wheat field no simulated harvest touches (layout.py --wheat-touch; default 0). */
  wheatTouch?: number;
  /** Who works a planned Gold Mine, by type: { kGoldMine: 'kRecaller' } (default: the idle character whose absence
   *  costs the harvest least). */
  staffTypes?: Record<string, string>;
  /** Simulated harvests per evaluation (default 12). */
  harvestRuns?: number;
  /** Who works each planned Gold Mine, by building id (a search result's evaluation.sim.staff); wins over staffTypes. */
  staff?: Record<number, string>;
  /** Who works each building of the save, as a search chose it (SearchResult.staffing): scored instead of the save's. */
  staffing?: Staffing;
  /** Each Gatherer's Hut's direction in degrees by building id, as a search chose it (SearchResult.hutAim): scored instead of the save's. */
  hutAim?: HutAim;
  /** What the player picked before the search (layout.py --goal): 'build' (construction first, the default: build
   *  points x4, every build site must get 8 points per harvest), 'mixed' (the derived values; every site reached),
   *  'resources' (resources first: gold and stone x4; every site reached). */
  goal?: PlayerGoal;
  /** harvestView only: also return the traced harvest's timeline (traced.events, stock, need, speed) for the replay,
   *  with the tiles holding what the save records ('save') or the economy model's mean ('model'). With 'save' and the
   *  coming harvest's time known (launchSecs, one exact run) the engine flies the scored run itself, at that launch's
   *  stock, and says so (traced.stockFrom 'launch'). */
  replayStock?: 'save' | 'model';
}

export type PlayerGoal = 'build' | 'mixed' | 'resources';

export type AimMode = 'human' | 'scripted';

/** A launch in world units (1 tile = 1.125; tile column c has its centre at x = c x 1.125; y up from the lift). */
export interface WorldLaunch { x: number; aim: [number, number]; order?: string[] }

/** The launch at full precision, for the helper (layout.launch_exact). */
export interface LaunchExact {
  x_world: number; aim: [number, number];
  /** degrees from +x, counterclockwise, y up */
  angle_deg: number; player_y_world: number; order: string[];
}
/** The launch as a player sets it (rounded; layout.launch_info). */
export interface LaunchInfo { x_world: number; x_tile: number; aim: [number, number]; angle_deg: number; order: string[] }

/** How to aim by eye and what an aim error costs (layout.aim_report). */
export interface AimReport {
  landmark: { stand: string; target: string; angle_deg: number; window_deg: [number, number]; then: string[] };
  /** the instruction for a person: "Stand at x ..., Aim ... degrees ... first touches ..." */
  text: string;
  /** [degrees off (-8..+8), value of one harvest in gold equivalents] with the aim turned by that much */
  offset_value: [number, number][];
  /** [human spread +- degrees (2, 4, 6, 8), mean value of one harvest] */
  spread_value: [number, number][];
  /** layout.py's "## Aim" section as markdown */
  markdown: string;
}

/** One building's share of the simulated harvest (means per harvest). */
export interface HarvestBuilding {
  id: number; type: string;
  /** bounces on it (wheat fields: pickup touches) */
  bounces: number;
  /** units taken from it (resource tiles) */
  took: number;
  /** build points it got (scaffolds, upgrades) */
  bp: number;
  res: string | null;
}
/** The simulated harvest of one stage as the score used it (means over its launches). */
export interface HarvestSummary {
  /** units per harvest by resource (kWheat, kWood, kStone, kGem) */
  collected: Record<string, number>;
  /** Gold Mine gold per harvest */
  gold: number;
  /** build points per harvest */
  bp: number;
  runs: number;
  /** buildings with a bounce, a take or build points */
  buildings: HarvestBuilding[];
  wheatUntouched: number;
  /** ids of dead resource tiles (no harvest bounces, no harvester in range): the search avoids them */
  deadTiles: number[];
}

/** The simulated-harvest side of an evaluation (only with the in-browser engine). */
export interface SimInfo extends StaffPlan {
  /** the aim mode score.total is in */
  aimMode: AimMode;
  /** this layout's total in both aim modes (scores[aimMode] === score.total) */
  scores: { human: number; scripted: number };
  /** the save's own layout in both aim modes (save.total === saveScores[aimMode]) */
  saveScores: { human: number; scripted: number };
  /** the launch scored, worker order filled in (world units) */
  launch: WorldLaunch;
  launchExact: LaunchExact;
  launchInfo: LaunchInfo;
  /** the simulated harvest now (stage 1) and with planned buildings built (stage 2, null without any) */
  harvest: { stage1: HarvestSummary | null; stage2: HarvestSummary | null };
  /** who staffs each planned Gold Mine (building id -> char type) */
  staff: Record<number, string>;
}

/** A simulated worker's path. Points in MAP units, like MapInfo.launch.x (tile column c spans [c, c + 1]): x and y
 *  are world / 1.125 + 0.5; t in seconds. */
export interface WorkerPath {
  char: string;
  points: [number, number, number][];
  bounces: number;
  end: 'returned' | 'clock';
  took: Record<string, number>;
}

/** 64 independent simulated harvests (layout.harvest_check, seed 7). */
export interface HarvestCheck {
  /** units per harvest by resource name (wheat, wood, stone, crystal) */
  collected: Record<string, number>;
  bp: number;
  gold: number;
  /** per building id */
  bounces: Record<number, number>;
  took: Record<number, number>;
  /** share of the runs each resource tile, scaffold or effect building was bounced on, by "Name#id" */
  hit: Record<string, number>;
  unreached_wheat: string[];
  planned: string[];
  runs: number;
}

/** What the harvest overlays draw for one layout. */
export type SearchWhere = 'helper' | 'browser';

/** Which engine ran a call (local.ts workers): engine-rs in WebAssembly, the only one. */
export interface RanOn {
  engine?: 'rust';
}

export interface HarvestViewResult extends RanOn {
  launch: WorldLaunch;
  /** map units, like WorkerPath points */
  launchFrom: [number, number];
  /** one traced harvest at exactly that launch (tiles holding what the idle model leaves on average) */
  paths: WorkerPath[];
  traced: { buildings: { id: number; type: string; bounces: number; took: number; bp: number }[];
    collected: Record<string, number>; gold: number; wallBounces: number; clockStart: number; duration: number;
    /** with opts.replayStock: [t, worker, building id or 'wall' / 'bottom', kind (0 bounce, 1 take, 2 build points,
     *  3 gold), amount (speed after a bounce)] in time order */
    events?: [number, number, number | 'wall' | 'bottom', 0 | 1 | 2 | 3, number][];
    /** with opts.replayStock: by building id, units held at launch, capacity and resource; build points still needed */
    stock?: Record<number, { held: number; cap: number; res: string }>; need?: Record<number, number>;
    /** with opts.replayStock: each worker's speed at launch (world units / s) */
    speed?: number[]; stockFrom?: 'model' | 'save' | 'launch';
    /** by resource, what every built tile of it held at launch, reached or not, plus what it regrew in flight when the
     *  run is the scored one (the town ticking); a plain traced harvest regrows nothing */
    available?: Record<string, number> };
  /** the score's own harvest (its launches in the aim mode), now and with planned buildings built */
  mean: { stage1: HarvestSummary | null; stage2: HarvestSummary | null };
  /** 64 independent harvests in each aim mode: per-building bounces, hit shares, gold per harvest */
  check: { human: HarvestCheck; scripted: HarvestCheck };
}

/** Both aim scores, the exact launch, the landmark instruction and the sensitivity tables. */
export interface AimViewResult {
  aimMode: AimMode;
  scores: { human: number; scripted: number };
  launch: WorldLaunch;
  launchExact: LaunchExact;
  launchInfo: LaunchInfo;
  aim: AimReport;
  /** The helper's own best launch near this one (layout.helper_launch): the helper launches at the exact planned angle, so it need not use the
   *  launch tuned for aiming by hand. score: the total in scripted aim there (never below scores.human); given: at
   *  this launch (scores.scripted). Absent from engines that do not report it. */
  helper?: { launch: WorldLaunch; launchExact: LaunchExact; launchInfo: LaunchInfo; score: number; given: number };
}

/** layout.py --launch-only: the best launch for the layout as it stands (no moves). */
export interface BestLaunchResult {
  aimMode: AimMode;
  asSaved: LaunchInfo;
  best: LaunchInfo;
  launch: WorldLaunch;
  launchExact: LaunchExact;
  /** gold equivalents of one harvest */
  valuePerHarvest: { asSaved: number; best: number };
  checkAsSaved: HarvestCheck;
  checkBest: HarvestCheck;
  aim: AimReport;
}

/** How the economy model values each unit, and why (economy.derive_values). Null with the older weighted score. */
export interface EconInfo {
  values: Record<string, number>;
  rows: { res: string; need: number; have: number; short: number; share: number; income_h: number; value: number }[];
  /** the Upgrades sheet's Gold per run slider: the save's average and what a run can bring with the staffed Gold Mines
   *  (engine-rs economy.rs gold_range) */
  gold_range?: { average: number; min: number; max: number; mines: number };
  /** harvests_per_hour: the default rate, estimated from the save (layout.harvest_cadence: its lifetime average) or 0.5;
   *  harvests_per_hour_from says which, with the save's harvests and hours of play it came from */
  opts: { lookahead_levels: number | null; harvests_per_hour: number | null; harvests_per_hour_from?: 'history' | 'lifetime' | 'default';
    /** engine-rs's words for where the rate came from (harvest_cadence's source) */
    harvests_per_hour_source?: string;
    harvests_in_save?: number; play_hours?: number };
}

export interface Metric {
  key: string;
  label: string;
  value: number | string;
  points: number;
  /** app view: rate (per hour), part (of the value), structure (layout shape), scored (older weighted score),
   *  reference (reported, not scored) */
  group?: 'rate' | 'part' | 'structure' | 'scored' | 'reference';
  /** gold equivalents per unit, for rate rows */
  unitValue?: number | null;
}
/** A layout rule the town breaks, in plain words: the search takes `points` off its score for it (rule penalties steer
 *  the search; they are not part of what the town makes). */
export interface RuleProblem { key: 'sites' | 'tiles' | 'wheat'; count: number; points: number; text: string }
/** total: the search's score (the value with the layout rules' penalties and the cost of moves taken off, plus planned
 *  buildings' value when there are any). town: what the town makes, in gold equivalents per hour (resources + XP +
 *  build points, no penalties); absent from the older weighted score. rules: the layout rules it breaks. */
export interface ScoreResult { total: number; metrics: Metric[]; town?: number; rules?: RuleProblem[] }

/** The decoded save: the same shape as data/save.json (tools/decode_save.py). Only what the app reads is typed. */
export interface Town {
  cur_day: number;
  num_harvests: number;
  resources: Record<string, number>;
  total_resources_ever: Record<string, number>;
  char_worker_order: string[];
  char_unlock_order: string[];
  stats: Record<string, number>;
  chunks: { cx: number; cy: number; purchased: boolean }[];
  buildings: SaveBuilding[];
  chars: SaveChar[];
  blueprints: { type: string; name: string | null; has: boolean; seen_in_build_menu: boolean }[];
  level_data: { level: string; DidComplete?: boolean }[];
  /** the save's own last launch (LastHarvestX / LastHarvestAim; engine core.ts sets it when the save is read) */
  last_harvest?: { x: number; aim: [number, number] };
  /** when the game wrote the save (engine-rs decode.rs saved_of, as layout_now.py's save.json): launchAt.ts */
  saved?: { seconds_since_2040: number | null; world_time: number | null; last_harvest_world_time: number | null };
}
export interface SaveBuilding {
  id: number; type: string; name: string; x: number; y: number; rotation: number;
  upgrade_lvl: number; upgrade_pts: number; state: string; scaffold_bounces_needed: number;
  worker_char: string | null; cells: Cell[];
  /** a Gatherer's Hut's stored direction: its LauncherAimDir vector, [x, y] or { $items: [x, y] } (0, 0: none) */
  launcher_aim?: unknown;
}
export interface SaveChar {
  type: string; name: string; unlocked: boolean; lvl: number; cur_xp: number; state: string;
  worker_building_id: number | null; worker_building_type: string | null; num_battles?: number | null;
  harvest_upgrades: Record<string, number>;
}

// ---- what the map draws ----

export type Role = 'resource' | 'workstation' | 'house' | 'aura' | 'wall' | 'scaffold';

export interface Footprint { cells: Cell[]; w: number; h: number }
export interface TypeDef { name: string; cat: string | null; fp: Footprint[]; roles: Record<string, unknown> }

/** One building as drawn: position, footprint cells, role, level, state and its card text. */
export interface BuildingView {
  id: number; type: string; name: string; x: number; y: number; rot: Rot; w: number; h: number;
  lvl: number; state: string; planned: boolean; role: Role; cells: Cell[]; card: string[];
}

/** Everything about the town that does not change while editing. */
export interface MapInfo {
  grid: [number, number];
  tiles: Cell[];
  chunks: { cx: number; cy: number; owned: boolean }[];
  launch: { x: number; aim: [number, number] };
  defs: Record<string, TypeDef>;
  plannable: { type: string; name: string; cat: string | null }[];
  buildings: BuildingView[];
}

export interface RangeBox {
  id: number; kind: 'harvest' | 'regrow' | 'aura'; sub: string | null;
  box: [number, number, number, number]; reach: number[]; centre: [number, number];
}
export interface Ray { from: [number, number]; to: [number, number]; hit: number | string | null; path: Cell[]; alt?: boolean }

/** Contract `Relations`: what the overlays draw. */
export interface Relations {
  ranges: RangeBox[];
  rays: Ray[];
  /** resource buildings no harvester reaches */
  uncovered: number[];
  moved: number[];
  problems: string[];
}

/** Score of one layout, with the save's own numbers alongside for the comparison table. */
export interface Evaluation extends RanOn {
  score: ScoreResult;
  save: ScoreResult;
  /** layout.py info values (first hit, launch x ...), not scored */
  info: { key: string; label: string; now: unknown; save: unknown }[];
  relations: Relations;
  buildings: BuildingView[];
  valid: boolean;
  /** true when the score is the economy model's value per hour */
  econ: boolean;
  /** engine-rs's income per hour between harvests (buildings with a worker, on their own), per resource */
  hourly?: Record<string, number>;
  /** the simulated harvest: both aim scores, the launch, per-building bounces and gold (in-browser engine only) */
  sim?: SimInfo;
}

export interface SearchOpts extends ScoreOpts { seed: number; seconds?: number; iters?: number; startFromEdits?: boolean; jobs?: number }
export interface SearchProgress {
  iters: number; best: number; current: number; elapsedMs: number; budgetMs: number;
  /** searches running side by side (Web Workers, or layout.py processes through the adapter) */
  searches?: number; lines?: string[];
  /** logical cores the browser reports (the searches run one per core, less one) */
  cores?: number;
  /** single harvests simulated so far, all searches together (scripted aim: about one per layout; by hand: a spread) */
  harvests?: number;
  /** building ids the best layout so far has moved or turned from the save */
  changed?: number[];
  /** 1 while searching the layout, 2 while placing planned buildings, 3 while a search checks its best layout */
  phase?: number;
  /** true once every search has stopped and the best layout is being scored for the result */
  finishing?: boolean;
  /** true after Stop: the searches are ended and the best layout found so far is being scored */
  stopping?: boolean;
  /** the best layout of all the searches so far (what Stop keeps) */
  found?: FoundLayout | null;
  /** where the searches run: the helper's native engine on this PC (bxp web-search, helper/search.py), or this browser's
   *  WebAssembly in Web Workers */
  where?: SearchWhere;
  /** helper aim: how this search compares with the same search aiming by hand, measured on this computer */
  hand?: HandRate;
  /** how many of the searches score each layout on one exact harvest (helper aim with a fixed frame time) */
  oneRun?: number;
}
/** The layouts tried with the helper aiming against the same search (same save, start, seed and cooling) aiming by hand,
 *  run beside it for its first `secs` seconds: measured on this computer, never estimated. */
export interface HandRate {
  /** layouts tried for each one the hand-aim search tried in the same time */
  times: number;
  /** layouts the hand-aim search tried in that time on one core, and this run's searches each on a core on average */
  byHand: number; byHelper: number;
  secs: number;
}

/** A layout a search has found so far, with the launch and Gold Mine staff it was scored at. */
export interface FoundLayout extends StaffPlan {
  layout: Layout; planned: PlannedBuilding[]; launch?: WorldLaunch; staff?: Record<number, string>;
  /** the search's own score of it */
  total: number;
}

/** AbortSignal reason of a search that is stopped but keeps the best layout found so far (Stop, leaving Optimise): the
 *  search resolves with it, scored. Any other reason drops it (another save loaded, a new search). */
export const KEEP_BEST = 'keep-best';

/** Where a search's wall time went (engine-rs in Web Workers), measured on the page. */
export interface SearchTiming {
  /** the time asked for (main search, plus the planned-building search when there is one) */
  budgetMs: number;
  /** from the click to the result */
  elapsedMs: number;
  /** until every search worker was ready (0 when they were started earlier, on opening Optimise) */
  startupMs: number;
  /** until the last search worker answered */
  searchMs: number;
  /** scoring the best layout for the result, after the searches */
  finishMs: number;
}
export interface SearchResult extends StaffPlan {
  layout: Layout; planned: PlannedBuilding[];
  /** the engine's line on the rounds (rounds.rs): "rounds: on (...)" with the hand-over, or off and why */
  rounds?: string;
  /** scored at the launch the search found (evaluation.sim.launch) */
  evaluation: Evaluation; iters: number; movesPerSec: number;
  /** the in-browser engine: the best search's launch, its exact form and the aim report (landmark, sensitivity) */
  launch?: WorldLaunch; launchExact?: LaunchExact; aim?: AimReport | null;
  /** the best score of each search (one per seed / Web Worker) */
  /** engine: 'rust' (engine-rs in WebAssembly, the only engine) */
  /** origin: what that search started from (the current layout, a zoned layout from scratch, ...) */
  searches?: { seed: number; best: number; iters: number; engine?: 'rust'; origin?: string }[];
  /** where the wall time went (in-browser engine only) */
  timing?: SearchTiming;
  /** Stop came before the time was up: the best layout found until then */
  stopped?: boolean;
  /** helper aim: this search against the same one aiming by hand (SearchProgress.hand) */
  hand?: HandRate;
  /** where the searches ran (SearchProgress.where) */
  where?: SearchWhere;
  /** what the layout leaves unbuilt by its check (engine-rs keep.rs): build sites never reached, character unlocks not
   *  finished in one harvest; the result and Apply say so in one line (leavesLine) */
  leaves?: Leaves;
  /** what the layout leaves stranded after the tidy pass (harvesters with none of their resource in range, tiles nothing
   *  reaches), with the reason: engine-rs tidy.rs faults_json's text, 'none' when nothing; the result says it in one line */
  faults?: string;
  /** the frame rate its harvests were simulated at (state.ts scoredRateNow, at the search's start): a result scored at
   *  25 Hz (Fast harvest) and shown after the switch went off, or the other way round, says so (trapdrop, 7 Dec) */
  scoredAt?: ScoredRate;
}

/** The rate a search simulated its harvests at: the Fast harvest's 25 Hz, else the fixed exact rate, else the player's. */
export interface ScoredRate { fps: number; dt?: number; fast: boolean }

/** Build sites a layout's check leaves unreached and character unlocks it leaves unfinished, by building name. */
export interface Leaves { sites: string[]; unlocks: string[] }

/** One plain line for what a layout leaves unbuilt ("Leaves 2 sites unbuilt: University, Diplomacy Hall"), or null. */
export function leavesLine(l: Leaves | null | undefined): string | null {
  if (!l) return null;
  const parts: string[] = [];
  if (l.sites.length) parts.push(`Leaves ${l.sites.length} ${l.sites.length === 1 ? 'site' : 'sites'} unbuilt: ${l.sites.join(', ')}`);
  const open = l.unlocks.filter((n) => !l.sites.includes(n));
  if (open.length) parts.push(`${open.join(', ')} not finished in one harvest`);
  return parts.length ? parts.join('; ') : null;
}

export interface Change { id: number; type: string; from: [number, number, number]; to: [number, number, number] }
export interface WriteResult { bytes: Uint8Array; changes: Change[] }
export interface PlanCheck { ok: boolean; changes: Change[]; refused?: string }

export type UpgradeState = 'afford' | 'short' | 'busy' | 'max' | 'none';
export interface UpgradeRow {
  id: number; type: string; name: string; level: number; maxLevel: number; state: UpgradeState;
  cost: Cost; shortBy: Cost; nextEffect: string;
}

/** Buy next (tools/buy_next.py, engine-rs buynext.rs): the ranked purchases, their order and, per ranked row,
 *  the town before and after it (what the detail view draws). */
export type { BuyNextOut, BuyRow, BuyStep } from './engine-types';
import type { BuyNextOut } from './engine-types';
export interface BuySide {
  /** gold equivalents per hour (the score) */
  value: number;
  /** resources per hour of play (production + harvests), gold without the runs' gold */
  rates: Partial<Record<Res, number>>;
  /** one simulated harvest (means over the aim mode's runs): units, gold, build points */
  harvest: { collected: Record<string, number>; gold: number; bp: number } | null;
  launch: { x: number; aim: [number, number] };
}
export interface BuyDetail {
  key: string;
  /** New buildings (a harvester bundle adds several). */
  added: { id: number; type: string; cells: Cell[] }[];
  moves: { id: number; type: string; name: string; from: Cell[]; to: Cell[] }[];
  /** Buildings dismantled (a replacement may take several). */
  removed: { id: number; type: string; cells: Cell[] }[];
  /** Buildings a level up (a bundle may upgrade several). */
  upgraded: number[];
  chunk: [number, number] | null;
  before: BuySide;
  after: BuySide;
  /** its moves in the game's order (engine-rs order.rs step_order), null without moves */
  order?: BuyOrder | null;
}
/** A purchase's moves in the game's order (engine-rs order.rs step_order): parking steps lift a blocker aside. */
export type BuyOrder = NonNullable<import('./engine-types').BuyStep['order']>;
export interface BuyNextView {
  out: import('./engine-types').BuyNextOut;
  details: Record<string, BuyDetail>;
  /** The base every purchase is weighed on, when it is a re-layout of the town: its buildings' cells by id. */
  baseCells: Record<number, Cell[]> | null;
  /** Stop came before the end: the ranking until then, no order */
  stopped?: boolean;
  /** purchases left out because their simulation took too long, and ones ranked by their rough score because the
   *  closer look took too long */
  skipped?: string[]; unchecked?: string[];
}
/** goldPerRun: the Upgrades sheet's "Gold per run" setting (null: the save's average, total gold ever / battles). */
export interface BuyNextRequest { aim: AimMode; harvestsPerHour: number; harvestsPerHourSource: string; goldPerRun?: number | null; steps?: number;
  /** the game's frame rate, frame-time jitter and doubled / tripled frame shares to simulate at (ScoreOpts) */
  fps?: number; frameJitter?: number; frameDouble?: number; frameTriple?: number; frameDt?: number;
  /** the page's layout ([id, x, y, rotation]) and launch, where they are not the save's */
  layout?: [number, number, number, number][]; launch?: WorldLaunch;
  /** harvests a game day of recent play for the Market's price (lib/saveHistory), and the words for it */
  harvestsPerDay?: number; harvestsPerDaySource?: string }
/** The parts of a Buy next run, in order. */
export type BuyPhase = 'base' | 'score' | 'deep' | 'relaid' | 'order';
export interface BuyNextProgress {
  phase: BuyPhase;
  /** this part's steps done, of all (score: purchases) */
  done: number; total: number;
  /** the purchase scored last */
  what: string;
  elapsedMs: number;
  /** about how long is left of the whole run (null: not known yet), and the share of it done (0..1) */
  leftMs: number | null; frac: number;
  /** the ranking so far, best first (sent when it changed) */
  soFar?: BuyNextOut;
  /** purchases left out because their simulation took too long */
  skipped: string[];
  /** workers simulating, of those started */
  workers: number;
}

export class PlanRefused extends Error {}

/** The engine as the app uses it: async, so the HTTP adapter and Web Workers fit the same shape. */
/** One move of a layout's order: building `id` from (x, y, turn) to (x, y, turn). parking: out of the way for now. */
export interface MoveStep { step: number; id: number; name: string; from: [number, number, number]; to: [number, number, number]; turns: number; parking: boolean }
/** ok false: no order the game can follow was found in the time; the steps are the order that overlaps least. */
export interface MoveOrder { ok: boolean; steps: MoveStep[]; error?: string;
  /** no order the game can follow has fewer moves (engine-rs order.rs: it meets the lower bound) */
  shortest?: boolean }

export interface AppEngine {
  /** What runs the numbers, for the footer ("Engine: ..."): after a load or a call, the engine that actually ran. */
  readonly name: string;
  load(bytes: Uint8Array): Promise<{ town: Town; map: MapInfo; econ: EconInfo | null }>;
  econ(opts: ScoreOpts): Promise<EconInfo | null>;
  evaluate(layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts): Promise<Evaluation>;
  /** The searches run until their time is up, or `signal` aborts: with the reason KEEP_BEST the best layout found so far
   *  is scored and returned (an AbortError when there is none yet), else it rejects with an AbortError at once. */
  search(start: Layout, planned: PlannedBuilding[], opts: SearchOpts,
         onProgress: (p: SearchProgress) => void, signal: AbortSignal): Promise<SearchResult>;
  writeSave(original: Uint8Array, plan: Plan): Promise<WriteResult>;
  checkPlan(original: Uint8Array, plan: Plan): Promise<PlanCheck>;
  upgrades(town: Town): Promise<UpgradeRow[]>;
  /** Buy next on the loaded save, on every core but one: a first ranking of everything in seconds, then the best of it
   *  checked closely. `signal` aborts it: with the reason KEEP_BEST it resolves at once with the ranking so far, else it
   *  rejects with an AbortError. Needs the in-browser engine (the Python adapter rejects it). */
  buyNext(req: BuyNextRequest, onProgress: (p: BuyNextProgress) => void, signal: AbortSignal): Promise<BuyNextView>;
  /** The Guild Hall re-rolls worth making per character, on a worker of its own (Buy next's request). `signal` aborts
   *  it (an AbortError). Needs the in-browser engine. */
  reroll(req: BuyNextRequest, onProgress: (p: RerollProgress) => void, signal: AbortSignal): Promise<RerollOut>;
  /** Who to play next on the loaded save, ranked by the engine (engine-rs buynext/play.rs). */
  playOrder(req: BuyNextRequest & { chars?: string[] }, onProgress: (p: RerollProgress) => void, signal: AbortSignal): Promise<PlayOut>;
  /** Worker paths of one traced harvest, per-building bounces and gold per harvest (both aim modes). buildAll: with the
   *  planned buildings built. Needs the in-browser engine (the Python adapter rejects it). */
  harvestView(layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts, buildAll?: boolean): Promise<HarvestViewResult>;
  /** Both aim scores, launch_exact, the landmark instruction and the sensitivity tables (about 0.5 s). */
  aimView(layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts): Promise<AimViewResult>;
  /** The best launch x, angle and worker order for the layout as it stands (layout.py --launch-only; a few seconds). */
  bestLaunch(layout: Layout, opts: ScoreOpts): Promise<BestLaunchResult>;
  /** The order of moves from the save to a layout (engine-rs order.rs), in a worker with a time limit; `signal` ends it. */
  moveOrder(layout: Layout, signal: AbortSignal): Promise<MoveOrder>;
  /** Start the search workers ahead of a search (opening Optimise), so the search's budget is all search. */
  warm?(): void;
}

/** One character's best Guild Hall re-roll (engine-rs buynext/reroll.rs RerollRow). */
export interface RerollRow {
  char: string; name: string;
  /** picks a re-roll gives (its upgrade levels) */
  slots: number;
  now: Record<string, number>; best: Record<string, number>;
  value: number; gainH: number; gainPct: number; ratesDelta: Record<string, number>;
  /** gold for the next re-roll; chance one re-roll lands `best`; re-rolls and gold that takes on average */
  cost: number; chance: number; expRerolls: number; expCost: number;
  /** hours the gain takes to earn expCost back */
  paybackH: number;
  /** big enough to advise (1 % of the score or more); smaller gains are about the simulated harvest's own noise */
  worth: boolean;
  /** the stopping rule: re-roll until the upgrades gain minGainPct or more; `outcomes` outcomes reach it, all holding
   *  `need`, and needExact: they are every outcome holding it ("until it has <need>"). `best`: where it most often ends. */
  need: Record<string, number>; needExact: boolean; outcomes: number; minGainPct: number;
  /** what to take at every pick, priority order (of the two offered, the one earlier here); the chance and gold are for it */
  guide: string[];
  /** how many of `guide`'s first types the card names (the rest change its chance and gain by under 5 %); absent from an
   *  older engine; shownEnough false: those are not enough, the guide's order goes on */
  shown?: number; shownEnough?: boolean;
  /** the outcomes reaching the rule, when at most 3 (biggest gain first) */
  set: Record<string, number>[];
  tried: number;
  alts: [Record<string, number>, number, number][];
  /** the biggest gain (re-rolling until the best outcome itself), when it is another rule */
  top: RerollChoice | null;
}
/** One stopping rule (engine-rs buynext/reroll.rs RerollChoice). */
export interface RerollChoice {
  guide: string[]; shown?: number; shownEnough?: boolean; set: Record<string, number>[]; best: Record<string, number>; need: Record<string, number>; needExact: boolean; outcomes: number;
  minGainPct: number; gainH: number; gainPct: number; chance: number; expRerolls: number; expCost: number; paybackH: number;
}
export interface RerollOut {
  /** a Guild Hall stands in the town */
  unlocked: boolean;
  aim: AimMode; base: number;
  rows: RerollRow[];
  /** characters whose upgrades are best as they are */
  keep: string[];
  pool: string[]; unvalued: string[]; ms: number;
}
export interface RerollProgress { done: number; total: number; what: string }

/** A character's next unlock (engine-rs buynext/play.rs Unlock): the level shown, the harvest-upgrade picks it brings
 *  (on the way included), the house ability tier (1 = switches on) where its house stands built, the XP to it from the
 *  save, and what it adds to the town's score per hour (expected, for the picks). */
export interface PlayUnlock { shown: number; upgrades: number; houseTier: number | null; house: string | null; xpLeft: number; gainH: number; gainPct: number;
  /** of gainH, the gold an hour its house adds during runs (engine-rs runs.rs: the Laboratory, Sheriff's Office, Mausoleum) */
  runGoldH?: number;
  /** the bonus XP share its runs earn (its house in the Veteran's Hut's range; engine-rs buynext/play.rs run_xp_bonus):
   *  the ranking divides xpLeft by 1 + this */
  xpBonus?: number }
/** One row of who to play next, ranked by the engine: worth per XP ("value"), unlocks the score does not see yet
 *  ("later"), nothing left ("done"). */
export interface PlayRow { char: string; name: string; rank: number; tier: 'value' | 'later' | 'done'; target: PlayUnlock | null; perKxp: number; scores: number;
  /** whether it goes out on the harvest (in the workers' order, idle or at work, or a Gatherer's Hut's worker): its
   *  harvest upgrades act only then (missing from an older engine: true) */
  harvests?: boolean }
export interface PlayOut { aim: AimMode; base: number; rows: PlayRow[]; ms: number;
  /** launches each score is the best of (more than 1 in helper aim: a re-plan's launch fit) */
  fit?: number }
