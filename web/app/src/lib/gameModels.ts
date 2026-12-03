// The game's real building models, when the player's helper is connected and the game is installed on that PC: the
// helper reads the meshes and the texture atlas from the player's own game files (helper/gamemodels.py) and serves
// them only to this paired page. Nothing is stored here beyond this visit; without the helper (or on a public build
// with no helper) the 3D view draws its own models. The page always says which of the two it draws, and why.
import { computed, effect, signal } from '@preact/signals';
import type { BuildingView } from '../engine';
import type { AssetManifest } from '../helper/client';
import { artHelper, type ArtHelper } from '../state';
import { shownLevel } from './scene';

/** What the 3D view asks for: GLB bytes of a building at a level, or a texture by name. */
export interface ModelSource {
  /** building types the game has a model for */
  types: Set<string>;
  model(type: string, lvl: number | null): Promise<ArrayBuffer>;
  texture(name: string): Promise<Blob>;
  /** the town's ground, pit and chunk covers (null: this helper has none) */
  scene: (() => Promise<ArrayBuffer>) | null;
}

/** null: no game models (no helper, the game not on the helper's PC, or not asked yet) */
export const gameModels = signal<ModelSource | null>(null);
/** why there are none, when the helper said so (or did not answer) */
export const gameModelsReason = signal<string | null>(null);
/** The player's choice, for this visit only: the game's models are drawn whenever they are there. An "off" kept for
 *  good (localStorage, until 4 Dec 2026) left people with the planner's blocks and no idea why. */
export const useGameModels = signal<boolean>(sessionStorage.getItem('gameArt') !== 'off');
effect(() => { sessionStorage.setItem('gameArt', useGameModels.value ? 'on' : 'off'); });
localStorage.removeItem('gameModels');

/** What the 3D view can draw: 'none' no helper, 'asking', 'ready' the game's models, 'missing' the helper has none. */
export const gameArt = computed<'none' | 'asking' | 'ready' | 'missing'>(() => {
  if (!artHelper.value) return 'none';
  if (gameModels.value) return 'ready';
  return gameModelsReason.value == null ? 'asking' : 'missing';   // asked again meanwhile: the reason stays up
});

let asked: ArtHelper | null = null;
let retry: ReturnType<typeof setTimeout> | undefined;   // the next ask (one at a time)
let turn = 0;
let fails = 0;                                          // asks in a row the helper did not answer
let waits = 0;                                          // answers in a row that said "later": asked ever more rarely
const FAIL_RETRY_MS = [3_000, 10_000, 30_000, 60_000, 120_000];

/** The models through a helper; each answer kept for this visit, so a building drawn twice is fetched once. */
export function sourceFor(h: ArtHelper, m: AssetManifest): ModelSource {
  const models = new Map<string, Promise<ArrayBuffer>>();
  const textures = new Map<string, Promise<Blob>>();
  let scene: Promise<ArrayBuffer> | null = null;
  return {
    types: new Set(Object.keys(m.buildings ?? {})),
    model(type, lvl) {
      const k = `${type}:${lvl ?? 0}`;
      let p = models.get(k);
      if (!p) { p = h.model(type, lvl); models.set(k, p); p.catch(() => models.delete(k)); }
      return p;
    },
    texture(name) {
      let p = textures.get(name);
      if (!p) { p = h.texture(name); textures.set(name, p); p.catch(() => textures.delete(name)); }
      return p;
    },
    scene: m.scene ? () => {
      if (!scene) { const p = h.scene(); scene = p; p.catch(() => { if (scene === p) scene = null; }); }
      return scene;
    } : null,
  };
}

/** Ask the connected helper once per connection (the 3D view calls this when it opens); asks again by itself when the
 *  helper could not answer, or said when to. */
export function loadGameModels() {
  const h = artHelper.value;
  if (!h || asked === h) return;
  clearTimeout(retry);
  asked = h;
  const n = ++turn;                                     // a late answer to an earlier ask is dropped
  const again = (ms: number) => {
    clearTimeout(retry);
    retry = setTimeout(() => {
      if (asked !== h) return;
      if (document.hidden) { again(ms); return; }      // a page nobody looks at leaves the helper alone
      asked = null;
      loadGameModels();
    }, ms);
  };
  h.assets().then((m) => {
    if (asked !== h || n !== turn) return;
    fails = 0;
    const ok = m.available && Object.keys(m.buildings ?? {}).length > 0;
    gameModelsReason.value = ok ? null : m.reason ?? 'no building models found in the game\'s files';
    gameModels.value = ok ? sourceFor(h, m) : null;
    // the game PC was busy (a job running) or away, or the game was not found yet: the helper says when to ask again
    if (!ok && m.retry_s) again(m.retry_s * 1000 * Math.min(8, 2 ** Math.max(0, waits++ - 2)));
    if (ok) waits = 0;
  }).catch((e) => {
    if (asked !== h || n !== turn) return;
    gameModelsReason.value = (e as Error).message || 'the helper did not answer';
    // after the last of these the next 3D view that opens asks again
    if (fails < FAIL_RETRY_MS.length) again(FAIL_RETRY_MS[fails++]);
    else { asked = null; fails = 0; }
  });
}

/** The player asks for another try (the helper was updated, the game installed). */
export function retryGameModels() {
  if (gameModels.value) return;
  asked = null;
  fails = waits = 0;
  loadGameModels();
}

// a forgotten or replaced helper: back to our own models
effect(() => {
  if (artHelper.value !== asked && asked) {
    clearTimeout(retry);
    asked = null;
    fails = waits = 0;
    gameModels.value = null;
    gameModelsReason.value = null;
  }
});

/** The texture names a GLB's JSON chunk gives its materials and effects. */
export function glbTextures(buf: ArrayBuffer): string[] {
  try {
    const v = new DataView(buf);
    if (v.getUint32(0, true) !== 0x46546c67 || v.getUint32(16, true) !== 0x4e4f534a) return [];
    const doc = JSON.parse(new TextDecoder().decode(new Uint8Array(buf, 20, v.getUint32(12, true)))) as {
      materials?: { extras?: { texture?: string } }[]; extras?: { effects?: { texture?: string | null }[] };
    };
    const names = [...(doc.materials ?? []).map((m) => m.extras?.texture), ...(doc.extras?.effects ?? []).map((f) => f.texture)];
    return [...new Set(names.filter((n): n is string => !!n))];
  } catch { return []; }
}

/** Fetch what the town's 3D view will draw before it is opened, so it opens in the game's look: the first time, the
 *  helper takes several seconds to read it all out of the game's files. Two requests at a time (the helper is one
 *  small program with other things to do). Stops when `live` says so or the helper fails. */
export async function prefetchTown(src: ModelSource, buildings: BuildingView[], live: () => boolean) {
  const todo = [...new Map(buildings.filter((b) => src.types.has(b.type)).map((b) => [`${b.type}:${shownLevel(b)}`, b])).values()]
    .map((b) => () => src.model(b.type, shownLevel(b)));
  const get = src.scene;
  if (get) todo.push(get);
  const seen = new Set<string>();
  let failed = 0;
  const work = async () => {
    for (let f = todo.shift(); f && live() && failed < 3; f = todo.shift()) {
      try {
        for (const t of glbTextures(await f())) if (!seen.has(t) && live()) { seen.add(t); await src.texture(t); }
      } catch { failed++; }
    }
  };
  await Promise.all([work(), work()]);
}
