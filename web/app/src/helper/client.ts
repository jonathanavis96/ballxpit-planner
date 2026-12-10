// The local helper (docs/contracts.md section 2): reads and writes the save on the player's own PC.
// The real one answers on 127.0.0.1:8766. Until helper/ lands, a mock with the same answers runs in the page
// when the token is "demo" (or the URL has ?helper=demo), so the screens can be built and tried.

import type { Plan } from '../engine/types';
import { engine } from '../engine';
import type { NativeSearch } from '../engine/local';
import type { BuyRequest } from '../lib/autobuy';
import { buyCheckOf, BUY_STEPS, mockStock } from '../lib/autobuyDemo';
import demoForecast from '../data/demo-forecast.json';

// the demo town's own launch (its save's LastHarvestX / LastHarvestAim, as the helper prints it: x, atan2 of the aim)
const DEMO_LAUNCH = { x: demoForecast.launch[0] as number,
  deg: (Math.atan2((demoForecast.launch[1] as number[])[1], (demoForecast.launch[1] as number[])[0]) * 180) / Math.PI };

// Shapes as the helper returns them (docs/contracts.md section 2 and its additions, helper/README.md).
export interface HelperStatus {
  version: string; mode: 'local' | 'remote' | 'fake'; game_running: boolean; save_path: string;
  /** epoch seconds */
  save_mtime: number; save_sha1: string;
  /** null when the cloud check is turned off in the helper's config */
  cloud_synced: boolean | null; backups: number;
  /** id of the running job, or null */
  job: string | null;
  /** GET /api/cpu answers (the PC's CPU use). Absent: an older helper, never asked. */
  cpu?: boolean;
  /** GET /api/save/stamp answers (the save's size and write time, cheap): the page watches the save with it. Absent: an
   *  older helper, whose status save_sha1 is watched instead. */
  save_stamp?: boolean;
  /** GET /api/harvests answers: the player's harvests in real time (helper/harvestlog.py). Absent: an older helper. */
  harvests?: boolean;
  /** Find a better layout runs on this helper, natively on every core (POST /api/search, helper/search.py). Absent or
   *  false: an older helper, or one whose engine cannot; the page searches in WebAssembly. */
  search?: boolean;
  /** that search runs the engine's rounds (engine-rs rounds.rs; a start can go beside the searches it runs). Absent: an
   *  older helper, whose searches run without rounds. */
  search_rounds?: boolean;
  /** the player's frame rate for the simulator (helper/framerate.py resolve): fps and frame-time jitter measured from
   *  the game's memory, else from its settings and the monitor; fps null: unknown. Absent: an older helper. */
  frame_rate?: HelperFrameRate | null;
  /** the fixed frame time (helper/fixeddt.py): a harvest from this helper can have it, the switch, and the site's frame rate
   *  as it was last sent. Absent: an older helper. */
  fixed_frame?: FixedFrameStatus;
  /** the panel on top of the game is on or off (helper/overlay.py); absent: this helper has no switch for it */
  overlay?: boolean;
  /** POST /api/paneltest answers: the panel test (helper/paneltest.py). Absent: an older helper. */
  panel_test?: boolean;
  /** which game controls this helper offers (helper/control.py capabilities); absent: an older helper, Harvest now only */
  controls?: HelperControls;
  /** the helper .exe's self-update (helper/update.py Updater.status). Absent: a helper from before it. */
  update?: HelperUpdate | null;
}
export interface HelperControls {
  /** New layout + harvest: the helper can search a layout itself (a source checkout, not the packaged helper) */
  new_layout: boolean;
  /** the helper's own auto-harvest can run on its PC (helper/autoharvest_player.py): its switch and status
   *  (GET/POST /api/autoharvest) */
  auto_harvest: boolean;
  /** GET /api/job/<id>/video serves a harvest's recording */
  video?: boolean;
  /** GET /api/job/<id>/report serves a job's bug report (a zip: its record, log and frames) */
  report?: boolean;
  /** a harvest's options may ask for its recording (record: true): the game's monitor recorded, the read-only memory
   *  trace kept and the replay check made, also on a player's own PC. Absent: an older helper, which records only in
   *  the two-PC setup */
  record?: boolean;
  /** the helper presses Escape (the game's pause menu) when a run is finished */
  done_escape?: boolean;
  /** Buy next's purchases with the player's own resources (POST /api/buy/check, /api/buy) */
  buy?: boolean;
}
/** One step of the helper's own check of a purchase list, on the save on disk (POST /api/buy/check). */
export interface BuyCheckStep {
  kind: 'upgrade' | 'build' | 'land' | string; id?: number; type?: string; place?: number[]; chunk?: number[]; level?: number;
  to?: number[]; cost: Record<string, number>; stock_after: Record<string, number>;
  /** The request's purchase (1-based) this step belongs to: a tile built to level 3 is a build and two upgrades. */
  item?: number;
}
export type BuyCheck =
  | { ok: true; steps: BuyCheckStep[]; cost: Record<string, number>; stock_before: Record<string, number>; stock_after: Record<string, number> }
  | { ok: false; refused: string };
/** The self-update as the helper reports it. `active` false: a run from source, which never updates itself. */
export interface HelperUpdate {
  version: string; active: boolean; auto: boolean; phase: 'idle' | 'checking' | 'downloading' | 'ready' | 'restarting' | string;
  /** the newest version the site's signed manifest names; `available` only when newer and not failed before */
  latest: string | null; available: string | null;
  /** the available version is downloaded and checked: it installs when no job runs */
  staged: boolean;
  /** epoch seconds of the last check */
  checked_at: number | null;
  /** this version came in by an update, from `from` */
  updated: { from: string; to: string; at: number } | null;
  /** a version that did not pass its start check; the helper went back to the one before */
  failed: { version: string; at: number; why: string } | null;
  error: string | null;
}
/** `fast`: the Fast harvest setting (config fast_harvest; absent: an older helper, which has none). */
export interface FixedFrameStatus { available: boolean; on: boolean; fps: number | null; fast?: boolean; fast_hz?: number;
  /** the rate the helper picks (helper/jobs.py frame_choice): the highest exact rate at or below the monitor's refresh rate */
  rate?: { fps: number; dt?: number; source?: string; why?: string; refresh_hz?: number | null; safe_secs?: number | null } | null;
  /** the rate the game held through recent harvests (framerate.held): information only */
  held_fps?: number | null }
export interface HelperFrameRate { fps: number | null; jitter: number | null; double?: number | null; triple?: number | null; source: 'memory' | 'settings' | 'unknown' | string }
/** `at`: seconds from the job's start to the step's end; `secs`: how long the step took (helper/jobs.py Job._stamp). */
/** plain: what happened in words a player understands, shown first (the helper's own words, detail, under it) */
export interface JobStep { name: string; ok: boolean | null; detail: string; plain?: string; at?: number; secs?: number }
/** One resource in the harvest job's forecast (tools/harvest_sim.forecast: 64 seeded runs). */
export interface ForecastRange { median: number; p10: number; p90: number }
export interface Job {
  /** 'now': New layout + harvest (search, write, harvest: helper/now.py); 'buy': Buy next's purchases */
  id: string; kind: 'apply' | 'restore' | 'harvest' | 'now' | 'buy'; status: 'running' | 'done' | 'failed'; steps: JobStep[]; log: string[];
  result?: {
    backup?: string; moved?: unknown[]; written?: boolean; restored?: string; pre_restore_backup?: string;
    /** the screen agent did not start (an antivirus, usually): what the player is told, with the folder to allow */
    game_reader?: string;
    /** the job replaced at least one save file (a restore that failed part way included) */
    save_changed?: boolean; restored_files?: string[];
    /** harvest: the simulator's forecast from the save before the launch, at the launch the game recorded */
    forecast?: { gold?: ForecastRange; stone?: ForecastRange; wheat?: ForecastRange; wood?: ForecastRange; [k: string]: unknown };
    /** harvest: resources gathered, the save after minus the save before (kGold, kStone, kWheat, kWood, ...). That
     *  includes what the town earned before the launch (While You Were Gone): not the harvest alone */
    gathered?: Record<string, number>;
    /** harvest: the harvest's own gains, the game's counter (BaseMgr.ResourcesGathered) read as the summary closed
     *  (kGold, kWheat, kWood, kStone, kGem; helper v0.2.53 on) */
    harvest_gathered?: Record<string, number>;
    /** harvest: units the town's idle harvesters (e.g. the Lumberyard) sent after the harvest ended, which landed in the
     *  game's counter while the summary was open (same keys as harvest_gathered, only non-zero amounts; absent when
     *  nothing landed later). Not in harvest_gathered and not part of the forecast. */
    harvest_gathered_later?: Record<string, number>;
    /** harvest: diagnostic record of how the helper read the game's counter (the site only needs the type) */
    harvest_counter?: { how: string; standstill_s: number; settled_after_s: number; last_after_s: number; watched_s: number;
      at_end: Record<string, number> | null; total: Record<string, number>; changes: number[][] };
    /** harvest: the launch the game recorded, against the plan's */
    recorded_launch?: { x_world: number; angle_deg: number; dx_tiles: number; dangle: number };
    /** harvest: the recording, as a path on the helper's PC (relative to its folder) or a URL */
    recording?: string; recording_trimmed?: string; downloads?: string;
    /** harvest asked to be recorded (options.record): how much of it the simulator replays bounce for bounce, from its
     *  memory trace (helper/replaycheck.py: trace_check exact), or why that was not made */
    replay?: { exact?: number; game?: number; pct?: number | null; error?: string;
      /** the replay's gold on the game's own Gold Mine rolls (rolls "generator": read from the random generator's
       *  draws in the memory trace, notes/gold-exact.md), next to the game's */
      gold?: { replay?: number; game?: number | null; rolls?: string; known?: number; hits?: number } };
    /** harvest: every step's time, also when it failed */
    timings?: { step: string; secs: number | null; at: number | null }[];
    [k: string]: unknown;
  };
  created?: number; finished?: number | null; screenshot?: boolean;
  /** the helper's own stages and where it is (helper/steps.py, v0.2.12 on; seconds); an older helper sends neither */
  plan?: { id: string; text: string; secs: number }[];
  now?: { id: string; text: string; since?: number; n?: number | null; of?: number; left?: number | null } | null;
}
export interface Backup { id: string; time: string; files: string[]; note: string; verified?: boolean }
export interface CheckResult {
  ok: boolean; save_sha1?: string; n_buildings?: number; refused?: string;
  moved?: { id: number; type: string; from: number[]; to: number[] }[];
}

export interface Helper {
  readonly mock: boolean;
  status(): Promise<HelperStatus>;
  save(): Promise<Uint8Array>;
  /** GET /api/save/stamp: a text that changes whenever the game writes the save (null: no save); only when the status
   *  says save_stamp */
  saveStamp?(): Promise<string | null>;
  /** GET /api/harvests: [write time in epoch s, harvests] of the saves it has seen, by time; only when the status says
   *  harvests */
  harvests?(): Promise<[number, number][]>;
  check(plan: Plan): Promise<CheckResult>;
  /** starts a job; resolves to its id. A job already running answers 409 with its id: HelperBusy. */
  apply(plan: Plan, relaunch: boolean): Promise<string>;
  job(id: string): Promise<Job>;
  /** the PNG the helper took after pressing Continue, as an object URL */
  screenshot(id: string): Promise<string>;
  /** The whole harvest (POST /api/harvest, helper/harvest.py): write the layout, launch and worker order when the save
   *  needs them, start the game, Continue, harvest mode, aim, check, launch, read the save back. Resolves to the job's
   *  id; a plan without launch_exact, or one the helper refuses outright, rejects before anything is touched. */
  harvest(plan: Plan, options: HarvestOptions): Promise<string>;
  /** New layout + harvest (POST /api/newlayout, helper/control.py): the game saved and closed, a layout searched on
   *  that save, written, the game started and harvested. Resolves to the job's id (kind 'now'). Only when
   *  status().controls.new_layout. */
  newLayout(options: { dry_run?: boolean }): Promise<string>;
  /** The auto-harvest switch and what it is doing (GET /api/autoharvest, helper/autoharvest_player.py). OFF unless the
   *  player turns it on; status().controls.auto_harvest says whether it can run on that helper. Older helpers answer
   *  404: HelperError 'other'. */
  autoHarvest(): Promise<AutoHarvestStatus>;
  /** Turn it on or off (POST /api/autoharvest); the helper keeps the choice. HelperError 'busy' (409) when it cannot
   *  run on that helper (its message says why). */
  setAutoHarvest(on: boolean): Promise<AutoHarvestStatus>;
  /** The helper's own check of a purchase list on the save on disk (POST /api/buy/check): the steps, their costs and
   *  the stock before and after, or why not. Only when status().controls.buy. */
  buyCheck?(req: BuyRequest): Promise<BuyCheck>;
  /** Buy the list in order with the player's own resources (POST /api/buy): resolves to the job's id (kind 'buy'). */
  buy?(req: BuyRequest): Promise<string>;
  /** Show the panel on top of the game or not (POST /api/overlay); offered only when the status carries `overlay`. */
  setOverlay?(on: boolean): Promise<{ overlay: boolean }>;
  /** The panel test (POST /api/paneltest, helper/paneltest.py): numbered panels over the game; resolves to the job's
   *  id (kind 'paneltest'). Offered only when the status carries `panel_test`. */
  panelTest?(): Promise<string>;
  /** The player's answer to the panel test (POST /api/paneltest/answer): the numbers seen, kept in the job's record. */
  panelTestAnswer?(job: string, saw: number[]): Promise<unknown>;
  /** The fixed frame time's switch and the site's frame rate (POST /api/fixedframe, either); offered with `fixed_frame`. */
  setFixedFrame?(change: { on?: boolean; fps?: number | null; fast?: boolean }): Promise<FixedFrameStatus>;
  /** A harvest's recording as an object URL (GET /api/job/<id>/video, with the token); revoke it when done. */
  video(id: string): Promise<string>;
  /** A job's bug report (GET /api/job/<id>/report): a zip of its record, log and frames, user folder names taken out;
   *  the save files the job kept only when `save` is true. */
  report?(id: string, save: boolean): Promise<Blob>;
  backups(): Promise<Backup[]>;
  restore(id: string, relaunch: boolean): Promise<string>;
  /** The game's own character art, read by the helper from the install on its PC: character type -> object URL of a
   *  PNG. Empty when the game is not on that PC or its files hold nothing readable; nothing is stored or uploaded. */
  characterArt(): Promise<Record<string, string>>;
  /** The game's own building models, read by the helper from the install on its PC (helper/gamemodels.py): which
   *  building types have one. `available: false` (with a reason) when the game is not on that PC. */
  assets(): Promise<AssetManifest>;
  /** One building as binary glTF; lvl is the level the game shows (1-5), null for the model as the prefab has it. */
  model(type: string, lvl: number | null): Promise<ArrayBuffer>;
  /** A texture a model's material names (extras.texture), as a PNG blob. */
  texture(name: string): Promise<Blob>;
  /** The town's ground, pit and chunk covers from the game's town scene, as binary glTF (helper/gamescene.py). */
  scene(): Promise<ArrayBuffer>;
  /** Whether the helper can show the game window live, and how often at most. */
  liveInfo(): Promise<LiveInfo>;
  /** One picture of the game window now, at most `width` pixels wide. HelperError 'other' when there is no window. */
  liveFrame(width: number): Promise<Blob>;
  /** This PC's whole-machine CPU use over the last second or so (GET /api/cpu, helper/cpu.py). null when this helper
   *  has no such route (an older one answers 404) or cannot read it; never throws. */
  cpu(): Promise<HostCpu | null>;
  /** Find a better layout on this PC, natively (status.search): absent on the demo helper. */
  search?: NativeSearch;
  /** The self-update: switch automatic updates on or off, or install the available version now (between jobs; the
   *  helper restarts, which takes a few seconds). Resolves to the new update status. */
  update(change: { auto?: boolean; install?: boolean; check?: boolean }): Promise<HelperUpdate>;
}

/** GET /api/cpu: the helper PC's CPU use, whole machine, percent since the last call. */
export interface HostCpu { percent: number; cores: number; at: number }

/** GET /api/autoharvest (helper/autoharvest_player.py status()). */
export interface AutoHarvestStatus {
  on: boolean;
  supported: boolean;
  why_unsupported?: string | null;
  /** off, on, waiting, not in front, you are here, not ready, busy, harvested, harvest failed, no save, unsupported */
  reason?: string;
  detail?: string;
  last_tick?: string | null;
  next_look_at?: string | null;
  harvest_due_at?: string | null;
  last_harvest?: { at: string; job: string; status: string; gathered?: Record<string, number> | null } | null;
  fail_streak?: number;
  away_secs?: number;
}

/** The options the page sends with a harvest (helper/harvest.py DEFAULTS; the helper ignores any others). */
export interface HarvestOptions {
  /** write the plan's building positions too when the town differs (one button: always) */
  apply_layout?: boolean;
  /** the save already holds the plan and the game is closed: start it */
  launch_if_closed?: boolean;
  /** aim and check, never click to launch */
  dry_run?: boolean;
  /** run a plan its own search marked NOT ACCEPTABLE (the helper refuses it without this: HelperError 'refused') */
  force?: boolean;
  /** harvest at a fixed frame time, the one the page simulates at (fps: its frame rate); left out: the helper's own switch */
  fixed_frame?: boolean;
  /** the fast harvest (1/25 s of game time a frame, FAST_HZ): the page simulates at it; left out: the helper's own setting */
  fast?: boolean;
  fps?: number;
  /** record this harvest (the Record this harvest switch): the video of the game's monitor, the memory trace and the
   *  replay check; left out: the helper's own default (a player's PC: not recorded) */
  record?: boolean;
}
/** One button: the layout, launch and order are written when needed, and a closed game is started. */
export const HARVEST_NOW: HarvestOptions = { apply_layout: true, launch_if_closed: true };
/** The only options the page ever sends. Never model_aim (launch without a readable preview: the page launches only
 *  after the helper's aim check passed), any_order or mem_trace (the read-only memory trace comes with record, the
 *  player's own Record this harvest switch, or the helper's own choice: BXP_MEM_TRACE=1). */
const HARVEST_KEYS = ['apply_layout', 'launch_if_closed', 'dry_run', 'force', 'fixed_frame', 'fast', 'record'] as const;
export function harvestBody(plan: Plan, options: HarvestOptions): { plan: Plan; options: HarvestOptions } {
  const o: HarvestOptions = {};
  for (const k of HARVEST_KEYS) if (typeof options[k] === 'boolean') o[k] = options[k];
  if (typeof options.fps === 'number' && options.fps > 0) o.fps = options.fps;
  return { plan, options: o };
}

export interface AssetManifest {
  available: boolean; reason: string | null; unity?: string | null; format?: number;
  buildings: Record<string, { prefab: string }>; textures?: string[];
  /** the game's town scene can be served (GET /api/assets/scene.glb) */
  scene?: boolean;
  /** not available for now (the game PC busy with a job, or away): ask again in this many seconds */
  retry_s?: number | null;
}
export interface LiveInfo { available: boolean; reason: string | null; mode?: string | null; max_fps: number; window?: number[] | null }

export const HELPER_URL = 'http://127.0.0.1:8766';
/** The game's art is read out of big files, over the network in the two-PC setup; a helper this slow is stuck. */
const ART_TIMEOUT_MS = 120_000;
/** The questions asked over and over (a job's progress, the live picture): one that hangs is given up and asked again,
 *  so a stuck helper never holds the page's connections (a browser allows six to one address). */
const POLL_TIMEOUT_MS = 30_000;
/** The status: in the two-PC setup a round trip over the network, which can be slow while the game PC works. */
const STATUS_TIMEOUT_MS = 60_000;

export class HelperError extends Error {
  constructor(msg: string, readonly code: 'offline' | 'token' | 'origin' | 'busy' | 'unreachable' | 'refused' | 'slow' | 'other', readonly job?: string) { super(msg); }
}

/** The helper's address on this PC: the default port, or the one a pairing link named. */
export const helperBase = (port?: number | null) => (port && port !== 8766 ? `http://127.0.0.1:${port}` : HELPER_URL);

/** `#pair=<code>[&port=<n>]`, the link the helper opens on a double-click; null for any other fragment. */
export function readPairLink(hash: string): { code: string; port: number | null } | null {
  const m = /^#\/?pair=([A-Za-z0-9_-]{8,128})(?:&port=(\d{2,5}))?$/.exec(hash);
  if (!m) return null;
  const port = m[2] ? Number(m[2]) : null;
  return { code: m[1], port: port && port > 0 && port < 65536 ? port : null };
}

/** Swap a one-time pairing code for the helper's token (POST /api/pair). The code works once, for a few minutes. */
export async function pairHelper(code: string, base = HELPER_URL): Promise<string> {
  let r: Response;
  try {
    r = await fetch(`${base}/api/pair`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code }) });
  } catch {
    throw new HelperError('The helper is not answering on this PC. Is its window still open?', 'offline');
  }
  const body = (await r.json().catch(() => ({}))) as { token?: string; error?: string };
  if (r.ok && body.token) return body.token;
  if (r.status === 401) throw new HelperError('That link from the helper was already used or has expired. Press O in the helper window to open a fresh one.', 'token');
  if (r.status === 403) throw new HelperError(`The helper does not accept requests from this page (${body.error ?? r.status}).`, 'origin');
  throw new HelperError(`The helper said: ${body.error ?? `answer ${r.status}`}`, 'other');
}

export function realHelper(token: string, base = HELPER_URL): Helper {
  async function req(path: string, init: RequestInit = {}): Promise<Response> {
    let r: Response;
    try {
      r = await fetch(base + path, { ...init, headers: { ...(init.headers ?? {}), 'X-Helper-Token': token } });
    } catch (e) {
      if ((e as Error).name === 'TimeoutError') throw new HelperError('The helper is slow to answer: no answer in time.', 'slow');
      throw new HelperError('The helper is not answering on this PC. Start it (double-click ballxpit-helper.exe), then try again.', 'offline');
    }
    if (r.ok) return r;
    const body = (await r.json().catch(() => ({}))) as { error?: string; job?: string; refused?: string };
    const why = body.error ?? `answer ${r.status}`;
    // a plan its own search marked NOT ACCEPTABLE (helper/harvest.py validate): the page may offer "run anyway";
    // refused "hard_rule" (build-first / unlock-first failed) falls through to 'other': force cannot override it
    if (r.status === 400 && body.refused === 'not_acceptable') throw new HelperError(why, 'refused');
    if (r.status === 401) throw new HelperError('The helper refused the token. Copy it again from the helper window.', 'token');
    if (r.status === 403) throw new HelperError(`The helper does not accept requests from this page (${why}).`, 'origin');
    if (r.status === 409 && !body.job && /^the game is in use/i.test(why)) throw new HelperError(`Not started: ${why}. Try again when it is free.`, 'busy');
    if (r.status === 409) throw new HelperError(`The helper is busy with another job (${why}).`, 'busy', body.job);
    if (r.status === 502) throw new HelperError(`The helper cannot reach the game PC (${why}).`, 'unreachable');
    throw new HelperError(`The helper said: ${why}`, 'other');
  }
  const json = async <T>(path: string, init?: RequestInit): Promise<T> => {
    const r = await req(path, init);
    try { return await (r.json() as Promise<T>); } catch (e) {
      if ((e as Error).name === 'TimeoutError') throw new HelperError('The helper is slow to answer: its answer stopped half way.', 'slow');
      throw e;
    }
  };
  const post = <T>(path: string, body: unknown) =>
    json<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  return {
    mock: false,
    status: () => json('/api/status', { signal: AbortSignal.timeout(STATUS_TIMEOUT_MS) }),
    save: async () => new Uint8Array(await (await req('/api/save')).arrayBuffer()),
    saveStamp: async () => (await json<{ stamp?: string | null }>('/api/save/stamp', { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) })).stamp ?? null,
    harvests: async () => (await json<{ points?: [number, number][] }>('/api/harvests', { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) })).points ?? [],
    check: (plan) => post('/api/check', { plan }),
    apply: async (plan, relaunch) => (await post<{ job: string }>('/api/apply', { plan, relaunch })).job,
    job: (id) => json(`/api/job/${encodeURIComponent(id)}`, { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) }),
    screenshot: async (id) => URL.createObjectURL(await (await req(`/api/job/${encodeURIComponent(id)}/screenshot`)).blob()),
    harvest: async (plan, options) => (await post<{ job: string }>('/api/harvest', harvestBody(plan, options))).job,
    newLayout: async (options) => (await post<{ job: string }>('/api/newlayout', { options: { dry_run: options.dry_run === true } })).job,
    cpu: async () => {
      try {
        const c = await json<Partial<HostCpu>>('/api/cpu', { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) });
        return typeof c.percent === 'number' && isFinite(c.percent) ? { percent: c.percent, cores: c.cores ?? 0, at: c.at ?? 0 } : null;
      } catch { return null; }
    },
    search: {
      start: async (town, runs, beside) => (await post<{ id: string }>('/api/search', { town, runs, ...(beside ? { beside: true } : {}) })).id,
      poll: (id, since) => json(`/api/search/${encodeURIComponent(id)}?since=${since.join(',')}`, { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) }),
      stop: async (id, soft) => { await post(`/api/search/${encodeURIComponent(id)}/stop`, { soft: !!soft }); },
    },
    autoHarvest: () => json('/api/autoharvest', { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) }),
    setAutoHarvest: (on) => post('/api/autoharvest', { on }),
    buyCheck: (req) => post('/api/buy/check', req),
    buy: async (req) => (await post<{ job: string }>('/api/buy', req)).job,
    setOverlay: (on) => post('/api/overlay', { on }),
    panelTest: async () => (await post<{ job: string }>('/api/paneltest', {})).job,
    panelTestAnswer: (job, saw) => post('/api/paneltest/answer', { job, saw, none: saw.length === 0 }),
    setFixedFrame: (change) => post('/api/fixedframe', change),
    video: async (id) => URL.createObjectURL(await (await req(`/api/job/${encodeURIComponent(id)}/video`)).blob()),
    report: async (id, save) => (await req(`/api/job/${encodeURIComponent(id)}/report${save ? '?save=1' : ''}`)).blob(),
    backups: () => json('/api/backups'),
    restore: async (id, relaunch) => (await post<{ job: string }>('/api/restore', { id, relaunch })).job,
    characterArt: async () => {
      const m = await json<{ available: boolean; characters: Record<string, unknown> }>('/api/art/characters');
      const types = Object.keys(m.characters ?? {}).filter((t) => /^k[A-Za-z0-9]{1,40}$/.test(t));
      const got = await Promise.all(types.map(async (t) => {
        try {
          const b = await (await req(`/api/art/character/${t}.png`)).blob();
          return b.type === 'image/png' ? [t, URL.createObjectURL(b)] as const : null;
        } catch { return null; }
      }));
      return Object.fromEntries(got.filter((x) => x !== null));
    },
    assets: () => json('/api/assets', { signal: AbortSignal.timeout(ART_TIMEOUT_MS) }),
    model: async (type, lvl) => {
      if (!/^k[A-Za-z0-9]{1,40}$/.test(type)) throw new HelperError('bad building type', 'other');
      // lvl 0 is a resource tile's harvested stage: sent like any other
      return (await req(`/api/assets/model/${type}.glb${lvl != null ? `?lvl=${lvl}` : ''}`, { signal: AbortSignal.timeout(ART_TIMEOUT_MS) })).arrayBuffer();
    },
    texture: async (name) => {
      if (!/^[A-Za-z0-9_.-]{1,80}$/.test(name)) throw new HelperError('bad texture name', 'other');
      return (await req(`/api/assets/texture/${name}.png`, { signal: AbortSignal.timeout(ART_TIMEOUT_MS) })).blob();
    },
    scene: async () => (await req('/api/assets/scene.glb', { signal: AbortSignal.timeout(ART_TIMEOUT_MS) })).arrayBuffer(),
    liveInfo: () => json('/api/live', { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) }),
    liveFrame: async (width) => (await req(`/api/live/frame?w=${Math.round(width)}`, { signal: AbortSignal.timeout(POLL_TIMEOUT_MS) })).blob(),
    update: (change) => post('/api/update', change),
  };
}

// ---- mock: answers shaped exactly like the contract, with made-up times, clearly labelled in the UI ----

const APPLY_STEPS = [
  ['quit the game', 'Balls.exe closed after its own save'],
  ['Steam Auto-Cloud in sync', 'cloud copy matches the save on disk'],
  ['back up the save folder', 'save-backups\\{ts}\\ (3 files, hashes match)'],
  ['write the save', 'only building positions changed; re-read and checked'],
  ['main menu', 'game started; Continue clicked'],
  ['town loaded', 'the town shows the new layout'],
];

// the harvest job's steps as helper/harvest.py names them, with simulated times (ms): the demo runs them about 10x
// faster than the game does
const HARVEST_STEPS: [string, string, number][] = [
  ['read the save', `launch in the save: x ${DEMO_LAUNCH.x.toFixed(4)}, ${DEMO_LAUNCH.deg.toFixed(3)} degrees; {n} plan positions, {moved} differ from the town`, 500],
  ['quit the game', 'Balls.exe closed after its own save', 1100],
  ['Steam Auto-Cloud in sync', 'meta1.yankai = cloud cache', 700],
  ['back up the save folder', 'save-backups\\{ts}\\ (3 files, hashes match)', 600],
  ['write the save', 'positions, launch and worker order written; re-read and checked', 600],
  ['launch the game', 'game started', 1500],
  ['click Continue', 'Continue clicked', 900],
  ['town loaded', 'the town shows the new layout', 700],
  ['harvest mode', 'Harvest button clicked; harvest mode open', 600],
  ['camera', 'standard view, fitted from the wheat fields', 700],
  ['worker order', 'the game loaded the plan\'s worker order', 400],
  ['aim', 'preview read back: the launcher and the angle where the plan has them', 800],
  ['launch', 'clicked without moving the cursor', 300],
  ['summary', 'A Bountiful Harvest: closed', 2400],
  ['save after the harvest', 'the game recorded the plan\'s launch', 900],
];
// what the demo's harvest "gathers": engine-rs's forecast of the demo town at its launch and one of the same runs
// (data/demo-forecast.json, tools/demo_forecast.py: bxp forecast; never made up)
const DEMO_FORECAST = demoForecast.forecast;
const DEMO_GATHERED = demoForecast.gathered;
// New layout + harvest (helper/now.py with a search): the steps before the harvest's own
const NEW_LAYOUT_STEPS: [string, string, number][] = [
  ['game window', 'running, window on the game monitor', 300],
  ['save and quit', 'saved through the pause menu; Balls.exe closed', 1400],
  ['copy the save', 'meta1.yankai copied', 400],
  ['search', '120 s budget, goal build, scripted aim: done (simulated)', 2600],
  ...HARVEST_STEPS.filter(([n]) => n !== 'quit the game' && n !== 'read the save'),
];

/** `fallback`: the save the simulated helper hands out before one is open here (the sample town), so Harvest now on the
 *  start page opens a town as the real helper's would. */
export function mockHelper(bytes: () => Uint8Array | null, fallback?: () => Promise<Uint8Array>): Helper {
  const jobs = new Map<string, { t0: number; kind: Job['kind']; steps: string[][]; ms?: number[] }>();
  const files = ['meta1.yankai', 'meta1_backup.yankai', 'saveslotinfo.balls', 'SHA1SUMS.txt', 'plan.json'];
  const backups: Backup[] = [
    { id: '20261202-111602', time: '2026-12-02T11:16:02', files, note: 'before layout write', verified: true },
    { id: '20261202-043110', time: '2026-12-02T04:31:10', files, note: 'before layout write', verified: true },
  ];
  let auto: AutoHarvestStatus = { on: false, supported: true, reason: 'off', detail: 'switched off', away_secs: 600 };
  const pad = (n: number) => String(n).padStart(2, '0');
  const local = (d = new Date()) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const ts = () => local().replace(/[-:]/g, '').replace('T', '-');
  const start = (kind: Job['kind'], steps: string[][], ms?: number[]) => {
    const id = `${ts()}-${kind}-${Math.random().toString(16).slice(2, 8)}`;
    jobs.set(id, { t0: Date.now(), kind, steps, ms });
    return id;
  };
  // the demo PC's fixed frame time, only with ?fixedframe in the address (screenshots and checks of the Fast harvest
  // switch; the demo itself stays as it was): on, the helper's pick 172 Hz, the Fast harvest off until switched (in memory)
  const withFrame = typeof location !== 'undefined' && new URLSearchParams(location.search).has('fixedframe');
  const frame: FixedFrameStatus = { available: true, on: true, fps: 172, fast: false, fast_hz: 25,
    rate: { fps: 172, dt: 0.005813952535390854, source: 'refresh', refresh_hz: 175 } };
  return {
    mock: true,
    status: async () => ({ version: 'demo', mode: 'local', game_running: true, cpu: true, save_path: 'C:\\Users\\you\\AppData\\LocalLow\\Kenny Sun\\BALL x PIT\\meta1.yankai',
      save_mtime: 1796203124, save_sha1: 'demo', cloud_synced: true, backups: backups.length, job: null,
      controls: { new_layout: true, auto_harvest: true, video: false, buy: true }, ...(withFrame ? { fixed_frame: { ...frame } } : {}) }),
    setFixedFrame: async (change) => {
      if (change.fast !== undefined) frame.fast = change.fast;
      if (change.on !== undefined) frame.on = change.on;
      return { ...frame };
    },
    // a plausible busy PC while a search runs: wanders around 70-95 %
    cpu: async () => ({ percent: Math.round((82 + 12 * Math.sin(Date.now() / 1700) + 4 * Math.sin(Date.now() / 530)) * 10) / 10, cores: 8, at: Date.now() / 1000 }),
    save: async () => { const b = bytes() ?? (fallback ? await fallback() : null); if (!b) throw new HelperError('No save in the demo yet.', 'other'); return b; },
    check: async (plan) => {
      // the demo answers what the real helper would: the save writer's own check, on the save loaded here
      const b = bytes();
      if (!b) return { ok: false, refused: 'no save loaded in the demo' };
      const c = await engine.checkPlan(b, plan);
      return { ok: c.ok, refused: c.refused, save_sha1: 'demo', n_buildings: plan.final.filter((f) => !f.planned).length, moved: c.changes };
    },
    apply: async () => {
      const id = ts();
      backups.unshift({ id, time: local(), files, note: 'before layout write', verified: true });
      return start('apply', APPLY_STEPS.map(([n, d]) => [n, d.replace('{ts}', id)]));
    },
    harvest: async (plan) => {
      if (!plan.launch_exact) throw new HelperError("The helper said: plan has no 'launch_exact' to write", 'other');
      const b = bytes();
      const c = b ? await engine.checkPlan(b, plan) : null;
      if (c && !c.ok) throw new HelperError(`The helper said: ${c.refused}`, 'other');
      const id = ts();
      backups.unshift({ id, time: local(), files, note: 'before layout write', verified: true });
      const n = plan.final.filter((f) => !f.planned).length;
      return start('harvest', HARVEST_STEPS.map(([name, d]) => [name, d.replace('{ts}', id).replace('{n}', String(n)).replace('{moved}', String(c?.changes.length ?? 0))]),
        HARVEST_STEPS.map((x) => x[2]));
    },
    buyCheck: async (req) => buyCheckOf(req, mockStock()),
    buy: async (req) => {
      const c = buyCheckOf(req, mockStock());
      if (!c.ok) throw new HelperError(`The helper said: ${c.refused}`, 'other');
      const steps = BUY_STEPS(req);
      return start('buy', steps, steps.map(() => 900));
    },
    newLayout: async () => start('now', NEW_LAYOUT_STEPS.map(([n, d]) => [n, d]), NEW_LAYOUT_STEPS.map((x) => x[2])),
    video: async () => { throw new HelperError('The demo records no video.', 'other'); },
    job: async (id) => {
      const j = jobs.get(id);
      if (!j) throw new HelperError('No such job.', 'other');
      const ms = j.ms ?? j.steps.map(() => 900);
      const ends = ms.map((_, i) => ms.slice(0, i + 1).reduce((a, x) => a + x, 0));
      const now = Date.now() - j.t0;
      const done = ends.filter((e) => e <= now).length;
      const steps: JobStep[] = j.steps.map(([name, detail], i) => (i < done
        ? { name, ok: true, detail, at: ends[i] / 1000, secs: ms[i] / 1000 } : { name, ok: null, detail: '' }));
      const finished = done >= j.steps.length;
      const result: Job['result'] = !finished ? undefined : j.kind === 'harvest' || j.kind === 'now'
        ? { written: true, save_changed: true, forecast: DEMO_FORECAST, gathered: DEMO_GATHERED,
          timings: steps.map((x) => ({ step: x.name, secs: x.secs ?? null, at: x.at ?? null })) }
        : { written: j.kind === 'apply' };
      return { id, kind: j.kind, status: finished ? 'done' : 'running', steps, screenshot: false, created: j.t0 / 1000,
        finished: finished ? (j.t0 + ends[ends.length - 1]) / 1000 : null,
        log: steps.filter((x) => x.ok).map((x) => `${x.name}: ${x.detail}`), result };
    },
    screenshot: async () => { throw new HelperError('The demo helper takes no screenshots.', 'other'); },
    backups: async () => backups,
    restore: async (bid) => start('restore', [['quit the game', 'Balls.exe closed'], ['back up the save folder', 'the save as it was, 3 files'], ['restore', `backup ${bid}: 3 files copied, hashes match`],
      ['main menu', 'game started; Continue clicked'], ['town loaded', 'the town shows']]),
    characterArt: async () => ({}), // the demo has no game install: the page keeps its own portraits
    assets: async () => ({ available: false, reason: 'the demo has no game install', buildings: {} }),
    model: async () => { throw new HelperError('The demo has no game models.', 'other'); },
    texture: async () => { throw new HelperError('The demo has no game textures.', 'other'); },
    scene: async () => { throw new HelperError('The demo has no game scene.', 'other'); },
    liveInfo: async () => ({ available: false, reason: 'the demo has no game to watch', max_fps: 0 }),
    liveFrame: async () => { throw new HelperError('The demo has no game to watch.', 'other'); },
    autoHarvest: async () => ({ ...auto }),
    setAutoHarvest: async (on) => {
      auto = { ...auto, on, reason: on ? 'you are here' : 'off',
        detail: on ? 'The demo player is always at the PC: it would harvest 10 minutes after the last key or mouse move.' : 'switched off' };
      return { ...auto };
    },
    update: async () => { throw new HelperError('The demo helper does not update.', 'other'); },
  };
}

/** The self-update in one line for the page, or null when there is nothing to say (an older helper, a run from source). */
export function updateLine(u: HelperUpdate | null | undefined): string | null {
  if (!u || !u.active) return null;
  const off = u.auto ? '' : ' Automatic updates are off.';
  if (u.phase === 'restarting') return `Helper v${u.version}: restarting as v${u.available}…`;
  if (u.phase === 'downloading') return `Helper v${u.version}: downloading v${u.available}…`;
  if (u.available) {
    return u.staged && u.auto ? `Helper v${u.version}: v${u.available} is downloaded and installs when no job runs (a restart of a few seconds).`
      : `Helper v${u.version}: update available, v${u.available}.${off}`;
  }
  if (u.failed) return `Helper v${u.version}: v${u.failed.version} did not start, so the helper went back to v${u.version}.${off}`;
  if (u.updated) return `Helper v${u.version}: updated to v${u.updated.to} (from v${u.updated.from}).${off}`;
  return `Helper v${u.version}${u.checked_at ? ', up to date' : ''}.${off}`;
}

/** "Helper updated to vX" once per version and browser: the version to announce, or null. `seen`: the version this
 *  browser was told about last. Only an update of the last day is news. */
export function updateNews(u: HelperUpdate | null | undefined, seen: string | null, now = Date.now()): string | null {
  const up = u?.active ? u.updated : null;
  if (!up || up.to !== u!.version || up.to === seen) return null;
  return now / 1000 - up.at < 86400 ? up.to : null;
}
