/**
 * Types shared by the engine, the web app and the helper (docs/contracts.md section 1).
 * Shapes follow the Python tools they port, so JSON from either side is interchangeable.
 */

export type ResourceMap = Record<string, number>;

/** One building type in web/engine/data/gamedata.json (written by tools/build_web_data.py). */
export interface BuildingDef {
  name: string | null;
  cat: string | null;
  in_game: boolean | null;
  tile_size: [number, number] | null;
  /** grid[x][y], y = 0 the top row as drawn in the editor; null = every cell of the bounding box. */
  inner_grid: (number | boolean)[][] | null;
  /** 0 box, 1 shaped (per cell), 2 point. */
  collider: number | null;
  /** World units (3 tiles = 3.375), constant or per stored level. */
  range: number | number[] | null;
  flags: string[];
  resource: string | null;
  workstation: string | null;
  fertilizer_tgt: string | null;
  stat_bonus: string | null;
  stat_scaling: string | null;
  /** The building's own extra localisation strings joined with spaces (read by the role rules). */
  ability_text: string;
  scaffold_bounces: number | null;
  build_cost: ResourceMap;
  base_upgrade_cost: ResourceMap;
  /** Cost of upgrading from stored level i (index i), when the building has its own table. */
  upgrade_cost: ResourceMap[] | null;
  can_upgrade: boolean | boolean[] | null;
  /** Build points (worker bounces) an upgrade from stored level i needs. */
  upgrade_pts: number | number[] | null;
  max_per_town: number | null;
  /** TaskTgtSecs: harvest / regrowth timer in seconds, constant or per stored level. */
  task_secs: number | number[] | null;
  /** GetResourceCapacity: what a resource tile holds when full, constant or per stored level. */
  capacity: number | number[] | null;
  /** InstStatBonusAmt: the ability's number (e.g. 25 = 25 %), constant or per tier / level. */
  bonus_amt: number | number[] | null;
  /** GetBabyWorkerBounceLimit: worker bounces a Gold Mine / house effect counts per harvest, constant or per level. */
  bounce_limit: number | number[] | null;
  /** The ability text template (data/buildings.json upgrade_desc), shown in the economy report. */
  upgrade_desc: string | null;
  houses_char: string | null;
  /** The unit each description number has in the game's own templates ({time: "min"}); absent = no unit stated. */
  units?: Record<string, "min" | "s" | "h" | "%" | "tiles">;
  /** Per stored level: the description numbers and the card text with them filled in. */
  levels: { params: Record<string, string>; text: string[] }[];
}

export interface CharacterDef {
  name: string | null;
  in_game: boolean | null;
  house: string | null;
  dlc: number | null;
  harvest_upgrade_levels: number[] | null;
}

export interface GameData {
  game: string;
  game_version: string;
  generated_by: string;
  notes: string;
  rules: { tile: number; chunk: [number, number]; chunks: [number, number]; house_ability_levels: number[]; max_char_level: number };
  enums: {
    building_type: string[];
    char_type: string[];
    level_type: string[];
    resources: string[];
    harvest_upgrade: string[];
    building_cat: string[];
    stat: string[];
    building_state: string[];
    char_state: string[];
    base_tile: string[];
  };
  buildings: Record<string, BuildingDef>;
  characters: Record<string, CharacterDef>;
  harvest_upgrades: Record<string, { name: string | null; desc: string | null; in_game: boolean | null }>;
}

/** One building of data/save.json (decode_save.py). Keys whose value is null, {} or [] are left out, as there. */
export interface TownBuilding {
  id: number;
  type: string | number;
  name?: string;
  cat?: string;
  x: number;
  y: number;
  w: number;
  h: number;
  world: [number, number];
  rotation: number;
  upgrade_lvl?: number;
  upgrade_pts?: number;
  state?: string | number;
  scaffold_bounces_needed?: number;
  resources_spent?: ResourceMap;
  held_resources?: ResourceMap;
  worker_char: string | number | null;
  cur_task_secs?: number;
  num_bounces_this_harvest?: number;
  launcher_aim?: unknown;
  launcher_hit_buildings?: unknown;
  cells: [number, number][];
}

export interface TownChar {
  type: string | number;
  name: string | null;
  unlocked: boolean | null;
  lvl: number | null;
  cur_xp: number | null;
  num_battles: number | null;
  state: string | number | null;
  worker_building_id: number | null;
  worker_building_type: string | number | null;
  harvest_upgrades: Record<string, number>;
  bonus_stats: Record<string, number>;
  num_times_rerolled: number | null;
}

/** The save's last launch: LastHarvestX (world units) and LastHarvestAim (unit vector, y away from the lift). */
export interface Launch {
  x: number;
  aim: [number, number];
  /** Worker launch order (char types); default the save's CharWorkerOrder. */
  order?: string[];
}

/** data/save.json, as tools/decode_save.py writes it. */
export interface Town {
  source: string;
  version: unknown;
  cur_day: unknown;
  resources: ResourceMap;
  total_resources_ever: ResourceMap;
  idle_resources_pending: ResourceMap;
  market_resources: ResourceMap;
  elevator_lvl: unknown;
  elevator_dlc_lvl: unknown;
  war_room_level: unknown;
  last_level: unknown;
  last_char: unknown;
  char_unlock_order: unknown[];
  char_worker_order: unknown[];
  did_harvest_today: unknown;
  num_harvests: unknown;
  stats: Record<string, unknown>;
  chunks: { cx: number; cy: number; purchased: boolean; stone_road_tiles: number }[];
  buildings: TownBuilding[];
  cell_overlaps: Record<string, number[]>;
  chars: TownChar[];
  blueprints: { type: string | number; name: string | null; has: boolean | null; seen_in_build_menu: boolean | null }[];
  level_data: Record<string, unknown>[];
  unparsed_top_level_keys: string[];
  /** Not written by decode_save.py; tools/layout.py reads it when present (else the raw save). */
  last_harvest?: Launch;
}

export type Rot = 0 | 1 | 2 | 3;

/** Bottom-left tile and clockwise rotation per building id. */
export type Layout = Record<number, { x: number; y: number; rot: Rot }>;

export interface Plan {
  final: { id: number; pos: [number, number, number]; planned?: boolean; type?: string }[];
}

export interface Problem {
  id: number;
  kind: "off-land" | "overlap" | "rotation" | "unknown-type" | "duplicate-id";
  message: string;
}

export interface Change {
  id: number;
  type: string;
  from: [number, number, number];
  to: [number, number, number];
}

export interface WriteResult {
  bytes: Uint8Array;
  changes: Change[];
  nBuildings: number;
}

export interface PlanCheck {
  ok: boolean;
  changes: Change[];
  nBuildings: number;
  /** The refusal, worded as tools/save_layout.py words it. */
  reason?: string;
}

export type UpgradeState = "afford" | "short" | "busy" | "max" | "none";

export interface UpgradeRow {
  id: number;
  type: string;
  name: string;
  /** Shown level (stored level + 1). */
  level: number;
  /** Highest shown level reachable with resources, or null when the building has no resource upgrades. */
  maxLevel: number | null;
  state: UpgradeState;
  /** For 'busy': the building's state (kScaffold, kUpgrading). */
  buildingState: string;
  x: number;
  y: number;
  label: string;
  cost: ResourceMap | null;
  shortBy: ResourceMap | null;
  /** Build points (worker bounces) the upgrade needs, when known. */
  buildPoints: number | null;
  /** What the next level gives, from the game's description numbers ("" when unknown). */
  nextEffect: string;
  /** The numbers that change, e.g. {param: "time", from: "6", to: "5"}. */
  nextChanges: { param: string; from: string | null; to: string | null }[];
}

export type AimMode = "human" | "scripted";

export interface ScoreOpts {
  scaffold?: number[];
  /** Building types to plan (layout.py --plan): placed first (ids 2000 + k), scored as stage 2, moved by the search. */
  planned?: string[];
  extraChunks?: [number, number][];
  noReserve?: boolean;
  /** Value house abilities this many resident levels away, discounted (layout.py --lookahead). */
  lookaheadLevels?: number;
  /** Harvests per hour of play (layout.py --harvests-per-hour, default 0.5; layout.py's command line estimates it from
   * the save's history, harvest_cadence, which the engine does not). */
  harvestsPerHour?: number;
  /** What the player is saving for (layout.py --goal: build, stone, gold, balanced): its value x goalWeight (4). */
  goal?: "build" | "mixed" | "resources" | "balanced" | "stone" | "gold";
  goalWeight?: number;
  /** Build first (layout.py --site-min-bp, its default 8): build points each scaffold / upgrade in progress should get
   * per simulated harvest; the score loses site_penalty per site x the share it misses. Engine default 0 (off). */
  siteMinBp?: number;
  /** Value overrides in gold equivalents, e.g. { kStone: 20, xp: 0.2 } (layout.py --value). */
  values?: Record<string, number>;
  /** Final positions of an earlier plan become the starting town and the base (layout.py --start-from). */
  startFrom?: Plan;
  /** The launch to score against (x, aim, optional worker order); default town.last_harvest, else layout.py's fallback. */
  launch?: Launch;
  /** The save's own last launch (values are derived at it); default town.last_harvest, else `launch`. */
  saveLaunch?: Launch;
  /** 'sim' (default): simulate the harvest (src/harvest.ts); 'reach': the old proxy (layout.py --harvest-model). */
  harvestModel?: "sim" | "reach";
  /** Simulated harvests per evaluation (default 12). */
  harvestRuns?: number;
  /** Which aim the score assumes (layout.py --aim): 'human' (default; +-6 degrees, +-half a tile) or 'scripted' (the helper). */
  aim?: AimMode;
  /** Human aim spread overrides (--aim-deg, --aim-x-tiles, --aim-dist). */
  aimDeg?: number;
  aimXTiles?: number;
  aimDist?: "uniform" | "normal";
  /** Who works a planned Gold Mine: building id -> char type (the planned ids are 2000 + k). */
  staff?: Record<number, string>;
  /** layout.py --staff TYPE=CHAR: e.g. { kGoldMine: "kRecaller" }; without it the search picks the cheapest idle character. */
  staffTypes?: Record<string, string>;
  /** --wheat-touch: gold equivalents per hour off per wheat field no simulated harvest touches (default 0). */
  wheatTouch?: number;
  /** --no-reuse: simulate every run of every trial again (benchmarks). */
  noReuse?: boolean;
  /** --no-screen: score every trial on all the score's runs. */
  noScreen?: boolean;
  /** --screen-z: screen margin in RMS screen errors (default 2). */
  screenZ?: number;
  /** --px-per-tile: screen pixels per tile in the harvest view, for the aim report's cursor error (default 78). */
  pxPerTile?: number;
}

/** One row of the metric table (layout.py --report keys, with summary_md's labels where it has one). */
export interface MetricRow {
  key: string;
  label: string;
  value: unknown;
  /** Gold equivalents per hour this row adds to the total (the v_* rows), else 0. */
  points: number;
}

/** One building's share of the simulated harvest (means per harvest over the evaluation's launches). */
export interface HarvestBuilding {
  id: number;
  type: string;
  /** Bounces on it (wheat fields: pickup touches). */
  bounces: number;
  /** Units taken from it (resource tiles). */
  took: number;
  /** Build points it received (scaffolds, upgrades). */
  bp: number;
  /** The resource it holds (kWheat, kWood, kStone, kGem) or null. */
  res: string | null;
}

/** The simulated harvest of one stage, as the score saw it (layout.relations()['harvest']). */
export interface HarvestSummary {
  /** Mean units per harvest by resource (kWheat, kWood, kStone, kGem). */
  collected: Record<string, number>;
  gold: number;
  bp: number;
  runs: number;
  /** Only buildings with a bounce, a take or build points. */
  buildings: HarvestBuilding[];
  wheatUntouched: number;
  /** Ids of dead resource tiles: wheat, wood or stone the harvest barely touches and no harvester has in range. */
  deadTiles: number[];
}

/** layout.launch_exact: the launch at full precision for the helper. */
export interface LaunchExact {
  x_world: number;
  aim: [number, number];
  /** Degrees from +x, counterclockwise, y up; 1 tile = 1.125 world units. */
  angle_deg: number;
  player_y_world: number;
  order: string[];
}

/** layout.aim_report: how to aim by eye, and how much an aim error costs. */
export interface AimReport {
  landmark: { stand: string; target: string; angle_deg: number; window_deg: [number, number]; then: string[] };
  /** The instruction for a person ("Stand at x ..., Aim ... degrees ..."). */
  text: string;
  /** [degrees off, value of one harvest in gold equivalents] for -8..+8 (scripted precision around the turned aim). */
  offset_value: [number, number][];
  /** [human spread +- degrees (2, 4, 6, 8), mean value of one harvest]. */
  spread_value: [number, number][];
  /** layout.py's "## Aim" markdown section. */
  markdown: string;
}

export interface ScoreResult {
  /** Gold equivalents per hour: value now - 0.2 per moved building + 0.5 x value with planned buildings built. */
  total: number;
  metrics: MetricRow[];
  /** relations()['metrics'] of layout.py, now and (when planned buildings exist) with them built. */
  stage1: Record<string, unknown>;
  stage2: Record<string, unknown> | null;
  moved: number[];
  /** The aim mode `total` was scored in. */
  aimMode?: AimMode;
  /** The total in both aim modes (simulated harvest only); scores[aimMode] === total. */
  scores?: { human: number; scripted: number };
  /** The launch scored (worker order filled in). */
  launch?: Launch;
  /** The simulated harvest per stage (the score's own runs). */
  harvest?: { stage1: HarvestSummary | null; stage2: HarvestSummary | null };
}

export interface SearchOpts extends ScoreOpts {
  seed: number;
  seconds?: number;
  iters?: number;
  /** Budget of the stage-2 search that places planned buildings (layout.py --plan-seconds, default 30 s). */
  planSeconds?: number;
  planIters?: number;
  startFromEdits?: boolean;
  signal?: { aborted: boolean };
  /** Tune the launch x, angle and worker order with the layout (default true with the simulated harvest). */
  tuneLaunch?: boolean;
  /** Add the aim report (landmark, sensitivity; about 0.5 s) to the result (default true). */
  aimReport?: boolean;
  /**
   * Wall-clock end of the main search, on the engine's clock (performance.now() ms): it stops there whatever
   * `seconds` says, and its cooling schedule runs from its own start to this time. The web app sets it so a search
   * ends on its budget however long the set-up before it took.
   */
  deadline?: number;
  /** The same for the stage-2 search that places planned buildings. */
  planDeadline?: number;
}

export interface SearchProgress {
  iters: number;
  best: number;
  current: number;
  elapsedMs: number;
  /** 1 for the main search, 2 for the planned-building placement. */
  phase?: number;
  /** single harvests simulated so far by this search (scripted aim: about one per layout tried; by hand: a spread) */
  harvests?: number;
  /** ids of the buildings the best layout so far has moved or turned from the save */
  changed?: number[];
}

export interface SearchResult {
  layout: Layout;
  /** Planned buildings (reserved house blueprints, ScoreOpts.planned) with their proposed positions. */
  planned: { id: number; type: string; x: number; y: number; rot: Rot }[];
  score: ScoreResult;
  iters: number;
  movesPerSec: number;
  /** The best launch found with the layout (simulated harvest). */
  launch?: Launch;
  launchExact?: LaunchExact;
  aim?: AimReport | null;
  /** Who staffs each planned Gold Mine (building id -> char type). */
  staff?: Record<number, string>;
}
