// The game's real building models, when the player's helper is connected and the game is installed on that PC: the
// helper reads the meshes and the texture atlas from the player's own game files (helper/gamemodels.py) and serves
// them only to this paired page. Nothing is stored here beyond this visit; without the helper (or with the demo, or
// on a public build with no helper) the 3D view draws its own models.
import { effect, signal } from '@preact/signals';
import type { AssetManifest, Helper } from '../helper/client';
import { helper, helperStatus } from '../state';

/** What the 3D view asks for: GLB bytes of a building at a level, or a texture by name. */
export interface ModelSource {
  /** building types the game has a model for */
  types: Set<string>;
  model(type: string, lvl: number | null): Promise<ArrayBuffer>;
  texture(name: string): Promise<Blob>;
  /** the town's ground, pit and chunk covers (null: this helper has none) */
  scene: (() => Promise<ArrayBuffer>) | null;
}

/** null: no game models (no helper, the demo, the game not on the helper's PC, or not asked yet) */
export const gameModels = signal<ModelSource | null>(null);
/** why there are none, when the helper said so */
export const gameModelsReason = signal<string | null>(null);
/** the user's choice: draw the game's models when they are there (on by default) */
export const useGameModels = signal<boolean>(localStorage.getItem('gameModels') !== 'off');
effect(() => { localStorage.setItem('gameModels', useGameModels.value ? 'on' : 'off'); });

let asked: Helper | null = null;
let retry: ReturnType<typeof setTimeout> | undefined;   // the next ask after a busy game PC (one at a time)

/** The models through a helper; each answer kept for this visit, so a building drawn twice is fetched once. */
export function sourceFor(h: Helper, m: AssetManifest): ModelSource {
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

/** Ask the connected helper once per connection (the 3D view calls this when it opens). */
export function loadGameModels() {
  const h = helper.value;
  if (!h || h.mock || !helperStatus.value || asked === h) return;
  asked = h;
  h.assets().then((m) => {
    if (asked !== h) return;
    gameModelsReason.value = m.available ? null : m.reason;
    gameModels.value = m.available && Object.keys(m.buildings ?? {}).length ? sourceFor(h, m) : null;
    // the game PC was busy (a job running) or away: the helper says when to ask again
    if (!m.available && m.retry_s) {
      clearTimeout(retry);
      retry = setTimeout(() => { if (asked === h) { asked = null; loadGameModels(); } }, m.retry_s * 1000);
    }
  }).catch(() => { if (asked === h) asked = null; });
}

// a disconnected or replaced helper: back to our own models
effect(() => {
  const h = helper.value;
  const on = !!helperStatus.value;
  if ((!on || h !== asked) && asked) {
    clearTimeout(retry);
    asked = null;
    gameModels.value = null;
    gameModelsReason.value = null;
  }
});
