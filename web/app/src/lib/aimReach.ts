// What a player can reach by hand when launching a harvest, from the game's code (notes/harvest-aim.md, "What a player
// can reach"): BallMgr.ClampAimDir keeps the aim within 20-160 degrees, and BasePlayer.ClampPlayerPos keeps a walked
// launcher one tile inside the lift's chunk whatever land is owned. The helper and the site's new save write the launch
// into the save: the game starts the harvest with the launcher there, anywhere on the bottom row, and it stays while the
// player aims (only a walked step clamps it), so the player only aims.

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

/** The spot cannot be walked to: outside the lift's chunk (only a launch written into the save stands there). */
export const pastWalk = (xWorld: number) => xWorld < WALK_X[0] - 1e-3 || xWorld > WALK_X[1] + 1e-3;

/** Why a launch cannot be set by hand, in plain words, or null when it can. `written`: the launch goes into the save
 *  (the helper, the site's new save), so the game puts the player at its spot and any spot on the bottom row will do. */
export function outOfReach(xWorld: number, deg: number, written = false): string | null {
  const eps = 1e-3;
  if (deg < AIM_MIN_DEG - eps || deg > AIM_MAX_DEG + eps) {
    return `The game only lets you aim between ${AIM_MIN_DEG}° and ${AIM_MAX_DEG}°, so this ${deg.toFixed(1)}° aim cannot be set.`;
  }
  if (!written && pastWalk(xWorld)) {
    return 'This spot is too far from the lift to walk to: use the new save (it puts you there) or the helper.';
  }
  return null;
}

/** The note for a written launch whose spot cannot be walked to, or null. */
export function writtenSpot(xWorld: number, written: boolean): string | null {
  return written && pastWalk(xWorld)
    ? 'The new save (Download new save, or the helper\'s harvest) puts you at the right spot. Do not walk: just aim (one step and the game moves you back toward the lift).'
    : null;
}

/** For a launch spot past the walkable x: the paths that do not write the launch (buildings moved by hand, the helper's
 *  send without harvesting) keep the save's old spot, and the player cannot walk to this one. */
export function walkWarning(xWorld: number): string | null {
  return pastWalk(xWorld)
    ? 'Moving the buildings by hand keeps your old launch spot, and this one is too far from the lift to walk to. Use the new save (or the helper\'s harvest): it puts you there.'
    : null;
}
