// What a player can reach by hand when launching a harvest, from the game's code (notes/harvest-aim.md, "What a player
// can reach"): BallMgr.ClampAimDir keeps the aim within 20-160 degrees, and BasePlayer.ClampPlayerPos keeps the launcher
// one tile inside the lift's chunk whatever land is owned. The helper writes the launch into the save, so it can stand
// anywhere on the bottom row.

export const AIM_MIN_DEG = 20;
export const AIM_MAX_DEG = 160;
/** World x the launcher can be walked to (engine-rs sim::WALK_X). */
export const WALK_X: [number, number] = [18.5625, 25.3125];

/** A launch's x on the map's own axis (tile edges), where the marker is drawn: the engine's x_tile counts tile centres. */
export const mapX = (xTile: number) => xTile + 0.5;

/** The aim as a player reads it off the screen, which shows no number: which way the line leans and how far. */
export function aimLean(deg: number): string {
  const off = Math.abs(90 - deg);
  if (off < 0.5) return 'straight up';
  return `leaning ${deg < 90 ? 'right' : 'left'}, ${off.toFixed(1)}° from straight up`;
}

/** Why a launch cannot be set by hand, in plain words, or null when it can. */
export function outOfReach(xWorld: number, deg: number): string | null {
  const eps = 1e-3;
  if (deg < AIM_MIN_DEG - eps || deg > AIM_MAX_DEG + eps) {
    return `The game only lets you aim between ${AIM_MIN_DEG}° and ${AIM_MAX_DEG}°, so this ${deg.toFixed(1)}° aim cannot be set.`;
  }
  if (xWorld < WALK_X[0] - eps || xWorld > WALK_X[1] + eps) {
    return 'This spot is too far from the lift to walk to: only the helper can launch from here. Search again with “By hand” for one you can reach.';
  }
  return null;
}
