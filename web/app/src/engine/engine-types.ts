// The engine's data shapes as the app reads them: the game-data bundle (src/data/gamedata.json, tools/build_web_data.py),
// the decoded save (engine-rs decode.rs, tools/decode_save.py's shape) and what engine-rs (WebAssembly) returns. Types only:
// every number is computed by engine-rs (the Python tools ask it too).


export type ResourceMap = Record<string, number>;

/** One building type in web/app/src/data/gamedata.json (written by tools/build_web_data.py). */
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

/** A building on the town grid (layout.Bld). */
/** One search's result (engine-rs layout::search, the WebAssembly wrapper's search). */
export interface SearchRun extends SearchResult {
  buildings: Bld[];
  /** what this search started from (with mix), and how the check ranks its layout (keep.rs Assess::rank) */
  seedOrigin?: string;
  rank?: [number, number, number];
  /** Trial moves and time of the main search (without the planned-building phase). */
  main: { iters: number; elapsedMs: number; score: number };
}

export interface Bld {
  id: number;
  type: string;
  x: number;
  y: number;
  rot: number;
  lvl: number;
  state: string;
  planned: boolean;
}

export interface HarvestCadence {
  /** harvests per hour of play */
  rate: number;
  /** how it was estimated (layout.harvest_cadence's text) */
  source: string;
  /** "history" (the recent pace against an older save), "lifetime" (num_harvests / PlayTime) or "default" */
  from: "history" | "lifetime" | "default";
}

export interface WorkerPath {
  char: string;
  /** [x, y, t] in world units and seconds: the launch point, every bounce, the end. Tile (cx, cy) has its centre at (cx, cy) x 1.125. */
  points: [number, number, number][];
  bounces: number;
  end: "returned" | "clock";
  took: Record<string, number>;
}

export interface HarvestView {
  /** The launch simulated (exact; worker order filled in). */
  launch: Launch;
  /** One traced harvest at exactly that launch, tiles holding what the economy model leaves in them on average. */
  paths: WorkerPath[];
  /** That harvest per building (bounces, units taken, build points) and its totals. */
  traced: { buildings: { id: number; type: string; bounces: number; took: number; bp: number }[]; collected: Record<string, number>;
    gold: number; wallBounces: number; clockStart: number; duration: number;
    /** The replay's timeline (only with `replay`): every bounce, take, build point and coin as
     *  [t, worker, building id (or "wall" / "bottom"), kind 0 bounce / 1 take / 2 build points / 3 gold, amount or speed]. */
    events?: [number, number, number | "wall" | "bottom", 0 | 1 | 2 | 3, number][];
    /** At launch, by building id: units held and capacity (resource tiles), build points still needed (scaffolds). */
    stock?: Record<number, { held: number; cap: number; res: string }>; need?: Record<number, number>;
    /** Each worker's speed at launch (world units per second). */
    speed?: number[];
    /** Where the traced harvest's tile stock came from. */
    stockFrom?: "model" | "save" | "launch";
    /** By resource: what every built tile of it held at launch, reached or not, plus what it regrew in flight when the
     *  run is the scored one (stockFrom 'launch': the town ticks); a plain traced harvest regrows nothing. */
    available?: Record<string, number> };
  /** The score's own harvest (means over its harvest_runs launches in the aim mode), per stage. */
  mean: { stage1: HarvestSummary | null; stage2: HarvestSummary | null };
  /** 64 independent harvests in each aim mode (layout.harvest_check, seed 7): per building bounces, hit shares, gold. */
  check: { human: HarvestCheck; scripted: HarvestCheck };
  /** Player y in world units (the launch point's y). */
  playerY: number;
}

export interface HarvestCheck {
  /** Mean units per harvest by resource name (wheat, wood, stone, crystal). */
  collected: Record<string, number>;
  bp: number;
  gold: number;
  /** Mean bounces per layout index (wheat fields: pickup touches). */
  bounces: number[];
  took: number[];
  /** Share of the runs each resource tile, scaffold or effect building was bounced on, by "Name#id". */
  hit: Record<string, number>;
  unreached_wheat: string[];
  planned: string[];
  runs: number;
}

export interface Move { id: number; type: string; name: string; from: [number, number, number]; to: [number, number, number] }

export interface RelayoutInfo {
  iters: number; now_value: number; now_trapped: number; now_dead: number;
  tried: { seed: number; value: number; trapped: number; dead: number; why: string | null }[];
  used: boolean; gain_h: number; why?: string; seed?: number; value?: number; trapped?: number; dead?: number; moves?: Move[];
  launch?: [number, [number, number]]; rates_delta?: Record<string, number>;
}

export interface Harvester { id: number; name: string; level: number; res: string; tiles: number; regrow_h: number; draw_h: number; saturated: boolean; text: string;
  /** Saturated: the bundle that pays back soonest (null: none gains), when any was scored. */
  bundle?: { key: string; label: string; gain_h: number; payback_h: number | null } | null }

/** One N of a "Buy N" row (buynext.rs StackStep). */
export interface StackStep {
  n: number;
  cost: ResourceMap;
  gain_h: number;
  payback_h: number | null;
  afford_now: boolean;
  afford_harvests: number | null;
}

export interface BuyRow {
  key: string;
  kind: "upgrade" | "build" | "land" | "bundle" | "replace" | "level" | "stack";
  type: string | null;
  name: string;
  label?: string;
  id?: number;
  level?: number;
  at?: [number, number];
  chunk?: [number, number] | null;
  cost: ResourceMap;
  cost_ge?: number;
  unlock?: boolean;
  build_points?: number | null;
  staff?: string | null;
  staff_loss_h?: number;
  staff_table?: [string, number][];
  place?: [number, number, number];
  moves?: Move[];
  dismantled?: { id: number; type: string } | null;
  spots?: number;
  bounces?: number | null;
  value?: number;
  gain_h?: number;
  /** Re-laid with the purchase (buynext.rs relaid): the gain on today's layout; gain_h is then the gain after it. */
  gain_now_h?: number;
  /** A replacement: what upgrading the same tiles one level would bring instead. */
  upgrade_gain_h?: number;
  /** The first pass only: a rough gain (32 simulated harvests), ranked after the rows checked closely. */
  rough?: boolean;
  /** Buildings the re-layout with the purchase moved (0: none better found). */
  relaid_moves?: number;
  /** Re-laid with the purchase: what moving those buildings brings without it (never part of gain_h). */
  relayout_alone_h?: number;
  /** The gain on the runs the spot was picked with (biased up by the pick; gain_h is the independent check's). */
  screen_gain_h?: number;
  rates_delta?: Record<string, number>;
  payback_h?: number | null;
  launch?: [number, [number, number]];
  trapped?: number | null;
  afford_now?: boolean;
  afford_harvests?: number | null;
  wait_h?: number | null;
  short?: Record<string, number>;
  why?: string;
  skip?: string;
  /** Not valued by the economy model (combat and stat buildings): listed with its card text, never scored. */
  unvalued?: boolean;
  /** The card text of the level it builds or reaches (cards.card_text). */
  text?: string[];
  /** A harvester bundle: tiles added (0: its tiles in range upgraded), their spots, what it is made of. */
  tiles_added?: number;
  places?: [number, number, number, number][];
  parts?: string[];
  upgraded?: number[];
  tile_type?: string;
  /** A group of upgrades (key "upgrades:<type>:<lvl>"): its buildings in order, how many, where; cost is each one's.
   *  "Upgrade all" (key "upgrade-all:<type>:<lvl>"): every one of that type and level, cost and gain all of them. */
  ids?: number[];
  count?: number;
  /** "Upgrade all" the stock does not pay for whole: how many of its count it pays for now. "Buy N": how many of the
   *  kind the stock pays for (at most the spots it fits). */
  afford_count?: number;
  /** "Buy N" of one resource tile kind (key "stack:<type>"): each N it was scored at (a town of its own, by the check);
   *  the row's own cost, gain and `count` are its default N's, `places` every spot in order (the first N are bought). */
  series?: StackStep[];
  ats?: [number, number][];
  /** Values by need: the full plan's hours after this purchase (its cost paid from the stock), and the hours it saves. */
  plan_h?: number;
  plan_saved_h?: number | null;
  /** A replacement: the tiles it dismantles, what the game refunds for them, their type and level, where the new tiles go. */
  dismantles?: number[];
  /** A swap: the harvester whose reach its group is. */
  reach?: number;
  refund?: ResourceMap;
  from_type?: string;
  from_level?: number;
  where?: string;
  /** A plot bought and filled: what is built on it, in order (the first: the plot with it alone). */
  fill?: { type: string; name: string; at: [number, number, number]; gain_h: number; cost: ResourceMap }[];
  fill_types?: string[];
  /** Land: the bare plot's gain (more room, a bigger harvest area). */
  bare_gain_h?: number | null;
}

/** The full plan the values by need were weighed on (every owned building maxed, every blueprint not owned built and raised). */
export interface BuyPlan {
  demand: Record<string, number>; stock: Record<string, number>; income_h: Record<string, number>;
  /** Hours of income each resource is short of the plan. */
  hours: Record<string, number | null>; weights: Record<string, number>; p: number;
  /** null: never (a resource it is short of has no income). */
  plan_h_now: number | null; plan_h: number | null;
  /** Gold a unit costs at the save's Market (empty without one), and the resources gold buys to finish the plan
   *  (economy.rs plan_hours_buy: their hours count gold's income). Absent from an older engine. */
  buy?: Record<string, number>; pooled?: string[];
}

export interface BuyStep {
  step: number; key: string; label: string; cost: ResourceMap; gain_h: number; payback_h: number | null; wait_h: number;
  harvests: number | null; at_h: number; why: string; stock_after: Record<string, number>; value_after: number;
  place: [number, number, number] | null; places: [number, number, number, number][] | null; moves: Move[] | null; staff: string | null;
  chunk: [number, number] | null;
  /** A replacement step: the tiles it takes down on the town after the steps before it (null: none / an older engine). */
  dismantles?: number[] | null;
  /** A land step: its fill re-scored after the steps before it (each plot bought raises the next one's price). */
  fill?: { type: string; name: string; at: [number, number, number]; gain_h: number; cost: ResourceMap }[] | null;
  /** The row as the order re-scored it after the steps before it: what this step buys (newer engines). */
  row?: BuyRow | null;
  /** Its moves in the game's order on the town before it (engine-rs order.rs step_order: removals gone, bought land owned,
   *  a blocker parked and put down later), replay-checked. */
  order?: { ok: boolean; steps: { step: number; id: number; from: [number, number, number]; to: [number, number, number]; turns: number; parking: boolean }[]; error: string | null; shortest?: boolean } | null;
  /** The other candidates scored at this step (the town after the steps before it). */
  also: { key: string; label: string; gain_h: number; payback_h: number | null; wait_h: number | null }[];
}

/** Before / after of one candidate, for the app's detail view. */
export interface BuyResult {
  /** The town of the row: its buildings (id, type, name, cells, upgrade_lvl). */
  town: Town;
  launch: Launch;
  value: number;
  rates: Record<string, number>;
  /** The independent check (64 harvests, seed 7) of the same town and launch: what gains are measured with. */
  check?: number;
  checkRates?: Record<string, number>;
  /** That check's harvest: units collected by resource, gold, build points. */
  harvest?: { collected: Record<string, number>; gold: number; bp: number } | null;
}

export interface MarketSale {
  res: string; qty: number; have: number; keep: number; worth: number;
  /** What `keep` is kept for: what you buy next (the shopping list), or the full plan (more of it: buynext.rs
   *  plan_sell_surplus, only the true surplus past the plan is sold). */
  keep_for?: 'next' | 'plan';
  price_now: number; gold_now: number; price_max: number; gold_max: number; price_after: number; pays: boolean;
}

export interface MarketKept { res: string; have: number; keep: number; plan_needs: number; buy: number | null; sell: number; gold_buys: boolean }

export interface MarketWait {
  res: string; size: number; at_price: number; price_now: number; spare: number; price_days: number | null;
  stock_days: number | null; days: number | null; hours: number | null; per_unit: number; every_days: number | null; share: number;
}

export interface MarketAdvice {
  level: number; max_level: number; id: number;
  upgrades: { to: number; cost: Record<string, number>; bp: number; harvests: number | null }[];
  upgrade_gold: number; upgrade_bp: number; hits_per_harvest: number; upgrade_harvests: number | null;
  upgrade_first: boolean; upgrade_adds: number; gold_by: string | null; sales: MarketSale[];
  /** Resources the full plan keeps that the shopping list alone would have sold: how many it keeps, how many more the
   *  plan needs than the stock, gold a unit buys at / sells for, and whether gold buys it for the plan. */
  kept?: MarketKept[];
  /** Per resource, the units kept for what you buy next and the full plan (the sales above leave them): "Sell all
   *  stone" sells only the stock past it. */
  keep?: Record<string, number>;
  /** The best way to sell a surplus when it is not now (buynext.rs market_advice, economy.rs market_cycle): one order of
   *  `size` when the price is back to `at_price` and the spare stock holds it; `days` game days from now (`hours` of
   *  play), each unit then bringing `per_unit` gold. */
  waits?: MarketWait[];
  /** What a unit is counted as (economy.rs market_sustained): per resource, the town's income a day, the day's orders
   *  that pay the most for it, and the gold a unit of it then earns. */
  daily?: Record<string, { units: number; orders: number[]; price: number | null }>;
  /** The save's harvests a game day (NumHarvests / CurDay) behind `daily`: the Market recovers only when a game day
   *  passes (a finished run), never while the game is closed. */
  harvests_a_day?: number | null; days?: number | null; harvests?: number | null;
  /** "recent" (the page's recent saves, harvests_a_day_source says which) or "lifetime" (harvests / days) */
  harvests_a_day_from?: 'recent' | 'lifetime'; harvests_a_day_source?: string | null;
}

/** The longest stuck stretch of the pocket check (buynext.rs TrapInfo): the worker (character type), from when and for
 *  how long (seconds of harvest clock), what it bounced on (building ids; walls apart), in which of `runs` harvests. */
export interface TrapInfo { ch: string; t0: number; secs: number; ids: number[]; walls: boolean; run: number; runs: number }

export interface BuyNextOut {
  aim: string; goal: string; harvests_per_hour: number; harvests_per_hour_source: string;
  values: Record<string, number>; market: boolean; stock: Record<string, number>; income_h: Record<string, number>;
  run_gold_h: number;
  base: { value: number; rates: Record<string, number>; launch: [number, [number, number]]; trapped: number };
  /** The town as it stands (the base is its re-layout when one is used). */
  now: { value: number; rates: Record<string, number>; launch: [number, [number, number]]; trapped: number; trap?: TrapInfo };
  /** The pocket check's harvests behind `trapped`: 1 in helper aim (the one exact harvest), 12 with hand aim. */
  pocket_runs?: number;
  /** Hand aim, while the rows past the first answer are checked closely: how many are done of how many. */
  rest?: { done: number; total: number; /** a checked row's key -> the rough row's it stands for, where the check changed it */ was?: Record<string, string> };
  relayout: RelayoutInfo | null;
  rows: BuyRow[]; dismantle: BuyRow[]; unvalued: BuyRow[]; unranked: BuyRow[]; order: BuyStep[];
  /** Each house's next ability tier (its resident's level; not bought), by gain. */
  levels?: BuyRow[];
  /** Per harvester of the town now: saturated (its tiles drawn as fast as they regrow) or not. */
  harvesters: Harvester[];
  seconds: number;
  /** Resource values: "plan" (by need) or "next" (the shopping list's); the plan they were weighed on, or null. */
  values_basis?: string;
  plan?: BuyPlan | null;
  /** Gold a unit of each resource is worth by the values (values / values.kGold): the engine's, never worked out here. */
  values_gold?: Record<string, number>;
  /** The Market (null: none built): its upgrades to the max level and the sales that pay. Shown, never pressed. */
  market_advice?: MarketAdvice | null;
  /** Not in the Python JSON: the towns behind the rows (by key) and the town now, for before/after views. */
  results?: Record<string, BuyResult>;
  /** The base every row is scored on (its re-layout when one is used): baseResult.town. */
  baseTown?: Town;
  /** The town as it stands (baseResult is the base: its re-layout when one is used). */
  nowTown?: Town;
  baseResult?: BuyResult;
}
