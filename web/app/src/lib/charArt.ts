// The game's real character art, when the player's helper is connected and the game is installed on that PC: the
// helper reads the sprites from the player's own game files and serves them only to this paired page. Kept as object
// URLs for this visit only; without the helper (or with the demo) the page draws its own portraits.
import { effect, signal } from '@preact/signals';
import type { Helper } from '../helper/client';
import { helper, helperStatus } from '../state';

/** character type -> object URL of the game's sprite */
export const charArt = signal<Record<string, string>>({});
let asked: Helper | null = null;

function drop() {
  for (const u of Object.values(charArt.value)) URL.revokeObjectURL(u);
  charArt.value = {};
  asked = null;
}

/** Ask the connected helper for the art once per connection (the Characters screen calls this). */
export function loadCharArt() {
  const h = helper.value;
  if (!h || h.mock || !helperStatus.value || asked === h) return;
  asked = h;
  h.characterArt().then((m) => { if (asked === h) charArt.value = m; else for (const u of Object.values(m)) URL.revokeObjectURL(u); })
    .catch(() => undefined);
}

// a disconnected or replaced helper: back to our own portraits
effect(() => {
  const h = helper.value;
  const on = !!helperStatus.value;
  if ((!on || h !== asked) && asked) drop();
});
