// The local helper (docs/contracts.md section 2): reads and writes the save on the player's own PC.
// The real one answers on 127.0.0.1:8766. Until helper/ lands, a mock with the same answers runs in the page
// when the token is "demo" (or the URL has ?helper=demo), so the screens can be built and tried.

import type { Plan } from '../engine/types';
import { engine } from '../engine';

// Shapes as the helper returns them (docs/contracts.md section 2 and its additions, helper/README.md).
export interface HelperStatus {
  version: string; mode: 'local' | 'remote' | 'fake'; game_running: boolean; save_path: string;
  /** epoch seconds */
  save_mtime: number; save_sha1: string;
  /** null when the cloud check is turned off in the helper's config */
  cloud_synced: boolean | null; backups: number;
  /** id of the running job, or null */
  job: string | null;
  /** the player's frame rate for the simulator (helper/framerate.py resolve): fps and frame-time jitter measured from
   *  the game's memory, else from its settings and the monitor; fps null: unknown. Absent: an older helper. */
  frame_rate?: HelperFrameRate | null;
}
export interface HelperFrameRate { fps: number | null; jitter: number | null; double?: number | null; triple?: number | null; source: 'memory' | 'settings' | 'unknown' | string }
export interface JobStep { name: string; ok: boolean | null; detail: string }
export interface Job {
  id: string; kind: 'apply' | 'restore'; status: 'running' | 'done' | 'failed'; steps: JobStep[]; log: string[];
  result?: {
    backup?: string; moved?: unknown[]; written?: boolean; restored?: string; pre_restore_backup?: string;
    /** the job replaced at least one save file (a restore that failed part way included) */
    save_changed?: boolean; restored_files?: string[]; [k: string]: unknown;
  };
  created?: number; finished?: number | null; screenshot?: boolean;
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
  check(plan: Plan): Promise<CheckResult>;
  /** starts a job; resolves to its id. A job already running answers 409 with its id: HelperBusy. */
  apply(plan: Plan, relaunch: boolean): Promise<string>;
  job(id: string): Promise<Job>;
  /** the PNG the helper took after pressing Continue, as an object URL */
  screenshot(id: string): Promise<string>;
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
  /** Whether the helper can show the game window live, and how often at most. */
  liveInfo(): Promise<LiveInfo>;
  /** One picture of the game window now, at most `width` pixels wide. HelperError 'other' when there is no window. */
  liveFrame(width: number): Promise<Blob>;
}

export interface AssetManifest {
  available: boolean; reason: string | null; unity?: string | null; format?: number;
  buildings: Record<string, { prefab: string }>; textures?: string[];
}
export interface LiveInfo { available: boolean; reason: string | null; mode?: string | null; max_fps: number; window?: number[] | null }

export const HELPER_URL = 'http://127.0.0.1:8766';

export class HelperError extends Error {
  constructor(msg: string, readonly code: 'offline' | 'token' | 'origin' | 'busy' | 'unreachable' | 'other', readonly job?: string) { super(msg); }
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
    } catch {
      throw new HelperError('The helper is not answering on this PC (127.0.0.1:8766). Is it running?', 'offline');
    }
    if (r.ok) return r;
    const body = (await r.json().catch(() => ({}))) as { error?: string; job?: string };
    const why = body.error ?? `answer ${r.status}`;
    if (r.status === 401) throw new HelperError('The helper refused the token. Copy it again from the helper window.', 'token');
    if (r.status === 403) throw new HelperError(`The helper does not accept requests from this page (${why}).`, 'origin');
    if (r.status === 409) throw new HelperError(`The helper is busy with another job (${why}).`, 'busy', body.job);
    if (r.status === 502) throw new HelperError(`The helper cannot reach the game PC (${why}).`, 'unreachable');
    throw new HelperError(`The helper said: ${why}`, 'other');
  }
  const json = async <T>(path: string, init?: RequestInit) => (await req(path, init)).json() as Promise<T>;
  const post = <T>(path: string, body: unknown) =>
    json<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  return {
    mock: false,
    status: () => json('/api/status'),
    save: async () => new Uint8Array(await (await req('/api/save')).arrayBuffer()),
    check: (plan) => post('/api/check', { plan }),
    apply: async (plan, relaunch) => (await post<{ job: string }>('/api/apply', { plan, relaunch })).job,
    job: (id) => json(`/api/job/${encodeURIComponent(id)}`),
    screenshot: async (id) => URL.createObjectURL(await (await req(`/api/job/${encodeURIComponent(id)}/screenshot`)).blob()),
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
    assets: () => json('/api/assets'),
    model: async (type, lvl) => {
      if (!/^k[A-Za-z0-9]{1,40}$/.test(type)) throw new HelperError('bad building type', 'other');
      return (await req(`/api/assets/model/${type}.glb${lvl ? `?lvl=${lvl}` : ''}`)).arrayBuffer();
    },
    texture: async (name) => {
      if (!/^[A-Za-z0-9_.-]{1,80}$/.test(name)) throw new HelperError('bad texture name', 'other');
      return (await req(`/api/assets/texture/${name}.png`)).blob();
    },
    liveInfo: () => json('/api/live'),
    liveFrame: async (width) => (await req(`/api/live/frame?w=${Math.round(width)}`)).blob(),
  };
}

// ---- mock: answers shaped exactly like the contract, with made-up times, clearly labelled in the UI ----

const APPLY_STEPS = [
  ['Close the game normally', 'Balls.exe closed after its own save'],
  ['Wait for Steam Cloud to match the file on disk', 'cloud copy matches the save on disk'],
  ['Back up the whole save folder', 'save-backups\\{ts}\\ (3 files, hashes match)'],
  ['Write the new layout into meta1.yankai', 'only building positions changed; re-read and checked'],
  ['Start the game and press Continue', 'game started; Continue clicked'],
  ['Check the town loaded', 'the town shows the new layout'],
];

export function mockHelper(bytes: () => Uint8Array | null): Helper {
  const jobs = new Map<string, { t0: number; kind: 'apply' | 'restore'; steps: string[][] }>();
  const files = ['meta1.yankai', 'meta1_backup.yankai', 'saveslotinfo.balls', 'SHA1SUMS.txt', 'plan.json'];
  const backups: Backup[] = [
    { id: '20261202-111602', time: '2026-12-02T11:16:02', files, note: 'before layout write', verified: true },
    { id: '20261202-043110', time: '2026-12-02T04:31:10', files, note: 'before layout write', verified: true },
  ];
  const pad = (n: number) => String(n).padStart(2, '0');
  const local = (d = new Date()) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const ts = () => local().replace(/[-:]/g, '').replace('T', '-');
  const start = (kind: 'apply' | 'restore', steps: string[][]) => {
    const id = `${ts()}-${kind}-${Math.random().toString(16).slice(2, 8)}`;
    jobs.set(id, { t0: Date.now(), kind, steps });
    return id;
  };
  return {
    mock: true,
    status: async () => ({ version: 'demo', mode: 'local', game_running: true, save_path: 'C:\\Users\\you\\AppData\\LocalLow\\Kenny Sun\\BALL x PIT\\meta1.yankai',
      save_mtime: 1796203124, save_sha1: 'demo', cloud_synced: true, backups: backups.length, job: null }),
    save: async () => { const b = bytes(); if (!b) throw new HelperError('No save in the demo yet.', 'other'); return b; },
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
    job: async (id) => {
      const j = jobs.get(id);
      if (!j) throw new HelperError('No such job.', 'other');
      const done = Math.min(j.steps.length, Math.floor((Date.now() - j.t0) / 900));
      const steps = j.steps.map(([name, detail], i) => ({ name, ok: i < done ? true : null, detail: i < done ? detail : '' }));
      const finished = done >= j.steps.length;
      return { id, kind: j.kind, status: finished ? 'done' : 'running', steps, screenshot: false,
        log: steps.filter((x) => x.ok).map((x) => `${x.name}: ${x.detail}`), result: finished ? { written: j.kind === 'apply' } : undefined };
    },
    screenshot: async () => { throw new HelperError('The demo helper takes no screenshots.', 'other'); },
    backups: async () => backups,
    restore: async (bid) => start('restore', [['Close the game normally', 'Balls.exe closed'], [`Put backup ${bid} back`, '3 files copied, hashes match'],
      ['Start the game', 'game started; Continue clicked']]),
    characterArt: async () => ({}), // the demo has no game install: the page keeps its own portraits
    assets: async () => ({ available: false, reason: 'the demo has no game install', buildings: {} }),
    model: async () => { throw new HelperError('The demo has no game models.', 'other'); },
    texture: async () => { throw new HelperError('The demo has no game textures.', 'other'); },
    liveInfo: async () => ({ available: false, reason: 'the demo has no game to watch', max_fps: 0 }),
    liveFrame: async () => { throw new HelperError('The demo has no game to watch.', 'other'); },
  };
}
