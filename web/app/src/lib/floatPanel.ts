// Where a floating panel sits (components/LiveView.tsx): its place and width in the window, kept in this browser, and
// always inside the window, whatever size that has become since.
export interface Place { x: number; y: number; w: number }
export interface Size { w: number; h: number }

export const MIN_W = 240;
/** the panel stays this far from the window's edges */
export const EDGE = 8;

/** `p` moved (and narrowed) so the whole panel is inside the window. `tall(w)` is its height at width w; a window too
 *  low for it narrows the panel until it fits, as far as MIN_W, then keeps its top edge (the bar to drag) in view. */
export function clampPlace(p: Place, win: Size, tall: (w: number) => number): Place {
  let w = Math.max(Math.min(MIN_W, win.w - 2 * EDGE), Math.min(p.w, win.w - 2 * EDGE));
  while (w > MIN_W && tall(w) > win.h - 2 * EDGE) w = Math.max(MIN_W, w - 16);
  const x = Math.max(EDGE, Math.min(p.x, win.w - EDGE - w));
  const y = Math.max(EDGE, Math.min(p.y, win.h - EDGE - tall(w)));
  return { x: Math.round(x), y: Math.round(y), w: Math.round(w) };
}

/** The place kept under `key`, or null when there is none (or it cannot be read). */
export function readPlace(key: string): Place | null {
  try {
    const v = JSON.parse(localStorage.getItem(key) ?? 'null') as Place | null;
    return v && [v.x, v.y, v.w].every((n) => typeof n === 'number' && Number.isFinite(n)) ? { x: v.x, y: v.y, w: v.w } : null;
  } catch { return null; }
}
export function keepPlace(key: string, p: Place) {
  try { localStorage.setItem(key, JSON.stringify(p)); } catch { /* storage full or off: it is only not remembered */ }
}
